"""
Dual EMA golden-cross / death-cross trend-following strategy (Day 11 — Strategy B).

Logic: fast EMA crossing above the slow EMA is a golden cross (buy signal);
crossing below is a death cross (sell signal).
Best suited for trending markets; frequent false signals in choppy/ranging conditions —
should be combined with filters or position management in those environments.
"""

from __future__ import annotations

import pandas as pd

from src.strategy_base import StrategyBase, ACTION_BUY, ACTION_SELL, ACTION_HOLD, make_signal


def _ema(series: pd.Series, period: int) -> pd.Series:
    """
    Exponential Moving Average (EMA).

    Formula: EMA_t = Price_t * α + EMA_{t-1} * (1-α), where α = 2/(1+period).
    pandas ewm(span=period, adjust=False) implements exactly this definition.
    """
    return series.ewm(span=period, adjust=False).mean()


class EMACrossStrategy(StrategyBase):
    """
    Dual EMA golden-cross / death-cross: buy when the fast line crosses above the slow line,
    sell when it crosses below. Relies only on the close prices within data_window.
    """

    def __init__(
        self,
        symbol: str,
        timeframe: str,
        window_size: int = 100,
        fast_period: int = 12,
        slow_period: int = 26,
    ) -> None:
        """
        Parameters:
            fast_period: Fast EMA period, commonly 12.
            slow_period: Slow EMA period, commonly 26 (matches the MACD slow line for easy comparison).
        """
        super().__init__(name="EMACross", symbol=symbol, timeframe=timeframe, window_size=window_size)
        self.fast_period = fast_period
        self.slow_period = slow_period

    def on_candle(self) -> dict:
        """
        Compute fast and slow EMAs; emit a signal only when a crossover occurs between
        the previous candle and the current candle, to avoid repeated signals within a trend.
        """
        if len(self._data_window) < self.slow_period + 1:
            return make_signal(ACTION_HOLD, self.symbol, 0.0, "insufficient_data")

        close = pd.Series([r["close"] for r in self._data_window])
        fast = _ema(close, self.fast_period)
        slow = _ema(close, self.slow_period)

        # Compare last two bars: check whether a crossover occurred on the current bar
        f0, f1 = float(fast.iloc[-2]), float(fast.iloc[-1])
        s0, s1 = float(slow.iloc[-2]), float(slow.iloc[-1])

        if f0 <= s0 and f1 > s1:
            return make_signal(ACTION_BUY, self.symbol, 0.0, "ema_golden_cross")
        if f0 >= s0 and f1 < s1:
            return make_signal(ACTION_SELL, self.symbol, 0.0, "ema_death_cross")
        return make_signal(ACTION_HOLD, self.symbol, 0.0, "")
