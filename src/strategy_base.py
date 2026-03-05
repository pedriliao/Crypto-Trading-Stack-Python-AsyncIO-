"""
Strategy abstract base class and event-driven interface (Day 10).

Design principles:
- All strategies receive data only through update_candle / on_ticker;
  they never pull data actively, ensuring consistent behaviour between backtesting and live trading.
- Uses a fixed-length deque window to buffer candles, preventing look-ahead bias and memory growth.
- Supports warm_up(storage) to pre-fill the candle window from TimescaleDB on startup,
  so the system can emit signals immediately after a restart (high availability).
- current_position state lock: already LONG will not re-emit BUY;
  already SHORT will not re-emit SELL — prevents duplicate orders and fee blow-up.
- After a fill confirmation arrives from the execution layer, call set_position()
  to synchronise the true position state and avoid lag between signals and fills.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from typing import Any

import pandas as pd


# ---------------------------------------------------------------------------
# Signal action constants: shared by execution layer and risk gate
# ---------------------------------------------------------------------------
ACTION_BUY = "BUY"
ACTION_SELL = "SELL"
ACTION_HOLD = "HOLD"

# Internal position states (used for signal deduplication)
POSITION_FLAT = "FLAT"
POSITION_LONG = "LONG"
POSITION_SHORT = "SHORT"


def make_signal(
    action: str,
    symbol: str,
    amount: float = 0.0,
    reason: str = "",
    stop_loss: float | None = None,
) -> dict[str, Any]:
    """
    Build a standardised signal dict for uniform parsing by the execution and risk layers.

    Parameters:
        action: "BUY" | "SELL" | "HOLD"
        symbol: Trading pair, e.g. "BTC/USDT"
        amount: Suggested position size in base-asset units; may be 0 and left for the Sizer.
        reason: Human-readable reason, useful for logs and post-trade review.
        stop_loss: Optional stop-loss price, used by the fixed-risk Sizer.

    Returns:
        Dict containing at least action, symbol, amount, reason;
        includes "stop_loss" key if a stop-loss price was provided.
    """
    out: dict[str, Any] = {
        "action": action,
        "symbol": symbol,
        "amount": amount,
        "reason": reason,
    }
    if stop_loss is not None:
        out["stop_loss"] = stop_loss
    return out


class StrategyBase(ABC):
    """
    Strategy abstract base class: event-driven, consumes only the data_window candles;
    supports warm-up and signal deduplication.

    Subclasses must implement on_candle(); override on_ticker() for tick-level logic
    (e.g. precise stop-loss triggers).
    In production, call `await strategy.warm_up(storage)` before starting the data stream.
    """

    def __init__(
        self,
        name: str,
        symbol: str,
        timeframe: str,
        window_size: int = 100,
    ) -> None:
        """
        Parameters:
            name: Strategy name, used in logs and to distinguish multiple active strategies.
            symbol: Trading pair, e.g. "BTC/USDT".
            timeframe: Candle interval, e.g. "1h".
            window_size: Sliding window length (maximum number of candles retained);
                         must be at least as large as the longest indicator lookback period.
        """
        self.name = name
        self.symbol = symbol
        self.timeframe = timeframe
        # Double-ended queue: fixed maximum length; new candles appended on the right,
        # oldest candle automatically evicted from the left — prevents unbounded memory growth.
        self._data_window: deque = deque(maxlen=window_size)
        # Signal deduplication / state lock:
        # already LONG -> ignore subsequent BUY; already SHORT -> ignore subsequent SELL.
        self.current_position: str = POSITION_FLAT

    @property
    def data_window(self) -> deque:
        """Read-only window access for subclasses and debugging; external callers should not modify the contents."""
        return self._data_window

    def set_position(self, position: str) -> None:
        """
        Called by the execution layer after a fill confirmation arrives,
        to align the strategy's internal state with the actual position.

        Parameters:
            position: POSITION_FLAT | POSITION_LONG | POSITION_SHORT

        This prevents stale state from generating duplicate signals when
        an order is submitted but not yet confirmed.
        """
        if position in (POSITION_FLAT, POSITION_LONG, POSITION_SHORT):
            self.current_position = position

    async def warm_up(self, storage: Any) -> bool:
        """
        Warm-up: fetch the most recent window_size candles from StorageManager (TimescaleDB)
        and pre-fill data_window.

        Ensures the system can emit its first signal immediately after a restart,
        without waiting for window_size live candles to accumulate (high availability).

        storage must implement the async method:
            fetch_ohlcv_dataframe(symbol, timeframe, limit) -> pd.DataFrame

        Returns:
            True if at least some data was fetched and loaded into the window;
            False if storage is unavailable or returned no data (cold start).
        """
        if not storage or not hasattr(storage, "fetch_ohlcv_dataframe"):
            return False
        n = self._data_window.maxlen
        df = await storage.fetch_ohlcv_dataframe(self.symbol, self.timeframe, limit=n)
        if df is None or df.empty:
            return False
        self._data_window.clear()
        # Append rows in ascending time order, consistent with the live data stream
        for _, row in df.iterrows():
            self._data_window.append(row)
        return len(self._data_window) >= min(n, len(df))

    def update_candle(self, df_row: pd.Series) -> dict[str, Any] | None:
        """
        Called by the data engine (stream consumer): push one new candle into the strategy.

        Logic:
        1. Append df_row to data_window (oldest candle is auto-evicted when full).
        2. Call on_candle() only when the window is full (len >= maxlen),
           ensuring all required indicator history is available.
        3. Apply state-lock deduplication: BUY while LONG → HOLD; SELL while SHORT → HOLD.
        4. Update current_position on a BUY or SELL signal.

        Parameters:
            df_row: Single candle as pd.Series with columns open, high, low, close, volume.
                    If the stream delivers dicts, the caller should wrap them: pd.Series(row).

        Returns:
            Deduplicated signal dict, or None if the window is not yet full.
        """
        self._data_window.append(df_row)
        if len(self._data_window) < self._data_window.maxlen:
            return None
        raw = self.on_candle()
        action = raw.get("action", ACTION_HOLD)
        # Deduplication: prevent repeated orders in the same direction
        if action == ACTION_BUY and self.current_position == POSITION_LONG:
            return make_signal(ACTION_HOLD, self.symbol, 0.0, "dedup_already_long")
        if action == ACTION_SELL and self.current_position == POSITION_SHORT:
            return make_signal(ACTION_HOLD, self.symbol, 0.0, "dedup_already_short")
        if action == ACTION_BUY:
            self.current_position = POSITION_LONG
        elif action == ACTION_SELL:
            self.current_position = POSITION_SHORT
        return raw

    @abstractmethod
    def on_candle(self) -> dict[str, Any]:
        """
        Core strategy logic: compute indicators from data_window and produce a signal.

        Implementations must read only self._data_window — no direct database access,
        no look-ahead into future candles.
        The returned dict may include a stop_loss key for use by the Sizer.
        """
        pass

    def on_ticker(self, ticker: dict[str, Any]) -> dict[str, Any] | None:
        """
        Optional: ticker-level callback for high-frequency monitoring or precise stop-loss.

        Default implementation returns None (no signal).
        Subclasses may override, e.g. to emit a SELL when price drops below a stop-loss level.
        """
        return None
