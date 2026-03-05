"""
Execution layer (Day 12): risk gate pre-trade check and heartbeat monitoring.

- process_signal: runs the Sizer to compute amount (if zero), then runs the RiskEngine
  pre-trade check; submits the order only if the check passes.
- Heartbeat / dead man's switch: if no candle has been received for more than N timeframe
  periods, the data stream is considered stale and an alert is raised.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from src.strategy_base import ACTION_BUY, ACTION_SELL, ACTION_HOLD

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Risk gate: pre-trade check + order submission
# ---------------------------------------------------------------------------


async def process_signal(
    signal: dict[str, Any],
    risk_engine: Any,
    config_risk: Any,
    exchange_client_or_placeholder: Any = None,
    *,
    account_equity: float = 0.0,
    risk_pct: float = 0.01,
    sizer_enabled: bool = True,
) -> tuple[bool, str | None]:
    """
    Process a strategy signal: optionally compute amount via Sizer, then run the risk gate,
    and submit to the exchange if approved.

    Parameters:
        signal: Standard signal dict {"action", "symbol", "amount", "reason", ...},
                may include "stop_loss".
        risk_engine: RiskEngine instance; must expose get_total_delta() and latest_prices.
        config_risk: RiskConfig; must expose max_delta.
        exchange_client_or_placeholder: If a real exchange client, must implement create_order(signal);
                                        pass None for pre-check-only / paper trading mode.
        account_equity: Used by the Sizer to compute position size (only when sizer_enabled and amount == 0).
        risk_pct: Sizer risk fraction per trade.
        sizer_enabled: Whether to invoke the Sizer when amount <= 0.

    Returns:
        (passed, reject_reason):
            passed=True, reject_reason=None  → risk gate approved
            passed=False, reject_reason=str  → rejected; reason string for Dashboard display
    """
    action = signal.get("action", ACTION_HOLD)
    symbol = signal.get("symbol", "")
    amount = float(signal.get("amount", 0.0))

    if action == ACTION_HOLD:
        return (True, None)

    # If amount is zero and Sizer is enabled, compute position size using the fixed-risk model
    if sizer_enabled and amount <= 0 and account_equity > 0 and symbol:
        from src.sizer import size_position
        price = risk_engine.latest_prices.get(symbol, 0.0)
        if price > 0:
            amount = size_position(signal, account_equity, price, risk_pct=risk_pct)
            signal["amount"] = amount

    if amount <= 0:
        return (True, None)

    price = risk_engine.latest_prices.get(symbol, 0.0)
    if price <= 0:
        logger.warning("Risk gate skip: no price available for %s", symbol)
        return (False, f"No price available for {symbol}")

    order_value = amount * price
    current_delta = risk_engine.get_total_delta()

    if action == ACTION_BUY:
        new_delta = current_delta + order_value
    else:
        new_delta = current_delta - order_value

    if new_delta > config_risk.max_delta:
        reason = (
            f"New Delta ({new_delta:,.0f}) > Max Limit ({config_risk.max_delta:,.0f})"
        )
        logger.warning(
            "Risk gate rejected: current exposure %.2f + order value %.2f -> "
            "new exposure %.2f exceeds limit %.2f",
            current_delta, order_value, new_delta, config_risk.max_delta,
        )
        return (False, reason)

    if exchange_client_or_placeholder and hasattr(exchange_client_or_placeholder, "create_order"):
        try:
            await exchange_client_or_placeholder.create_order(signal)
        except Exception as e:
            logger.exception("Order submission failed: %s", e)
            return (False, str(e))
    return (True, None)


# ---------------------------------------------------------------------------
# Heartbeat and dead man's switch
# ---------------------------------------------------------------------------

# Mapping from timeframe string to bar duration in seconds
TIMEFRAME_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}


def is_candle_stale(
    last_candle_ts: float,
    timeframe: str,
    max_missing_bars: int = 2,
) -> bool:
    """
    Determine whether more than max_missing_bars candle periods have elapsed
    without receiving new data (indicating a stale / disconnected data stream).

    Parameters:
        last_candle_ts: Timestamp of the last received candle (time.time()).
        timeframe: Candle interval string, e.g. "1h".
        max_missing_bars: Number of periods allowed to be missing before flagging;
                          default is 2 (e.g. for a 1h strategy, alert after 2 hours with no data).

    Returns:
        True if the stream is stale and an alert or emergency close should be triggered.
    """
    bar_sec = TIMEFRAME_SECONDS.get(timeframe, 3600)
    return (time.time() - last_candle_ts) > (max_missing_bars * bar_sec)
