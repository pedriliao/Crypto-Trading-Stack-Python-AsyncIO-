"""
Bollinger Bands + RSI mean-reversion strategy (Day 11 — Strategy A).

Logic: buy when price touches the lower band and RSI is oversold (< 30);
sell when price touches the upper band and RSI is overbought (> 70).
Best suited for ranging/choppy markets; prone to false breakouts in strong trends —
should be combined with risk controls and position sizing in those environments.
"""

from __future__ import annotations

import pandas as pd

from src.strategy_base import StrategyBase, ACTION_BUY, ACTION_SELL, ACTION_HOLD, make_signal


def _rsi(series: pd.Series, period: int = 14) -> float:
    """
    Compute the Relative Strength Index (RSI) and return the value for the most recent candle.

    Formula: RS = avg_gain / avg_loss, RSI = 100 - 100/(1+RS)
    where avg_gain / avg_loss are the mean of the past `period` up/down closes
    (Wilder smoothing can be applied via ewm).

    Parameters:
        series: Close price series in ascending time order.
        period: Lookback period, commonly 14.

    Returns:
        Float in [0, 100]; returns 50 (neutral) if there is insufficient data.
    """
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    # Avoid division by zero: replace 0 loss with NaN; RSI approaches 100 or 50 accordingly
    rs = gain / loss.replace(0, float("nan"))
    rsi = 100 - (100 / (1 + rs))
    return float(rsi.iloc[-1]) if len(rsi.dropna()) else 50.0


def _bollinger(series: pd.Series, period: int = 20, k: float = 2.0) -> tuple[float, float, float]:
    """
    Compute Bollinger Bands and return (lower, middle, upper) for the most recent candle.

    Formula:
        middle = close.rolling(period).mean()
        std    = close.rolling(period).std()
        upper  = middle + k * std
        lower  = middle - k * std

    Parameters:
        series: Close price series.
        period: Rolling window, commonly 20.
        k: Number of standard deviations, commonly 2.0.
    """
    mid = series.rolling(period).mean()
    std = series.rolling(period).std()
    upper = mid + k * std
    lower = mid - k * std
    return float(lower.iloc[-1]), float(mid.iloc[-1]), float(upper.iloc[-1])


class BollingerRSIStrategy(StrategyBase):
    """
    Bollinger Bands + RSI mean reversion: lower band + oversold → buy; upper band + overbought → sell.

    Relies only on the close prices within data_window; does not access the database or global history.
    """

    def __init__(
        self,
        symbol: str,
        timeframe: str,
        window_size: int = 100,
        bb_period: int = 20,
        bb_k: float = 2.0,
        rsi_period: int = 14,
        rsi_oversold: float = 30.0,
        rsi_overbought: float = 70.0,
    ) -> None:
        """
        Parameters:
            symbol, timeframe, window_size: see StrategyBase
            bb_period: Bollinger Bands rolling period
            bb_k: Number of standard deviations for the bands
            rsi_period: RSI lookback period
            rsi_oversold: Oversold threshold; buy signal when RSI < this value and price touches lower band
            rsi_overbought: Overbought threshold; sell signal when RSI > this value and price touches upper band
        """
        super().__init__(name="BollingerRSI", symbol=symbol, timeframe=timeframe, window_size=window_size)
        self.bb_period = bb_period
        self.bb_k = bb_k
        self.rsi_period = rsi_period
        self.rsi_oversold = rsi_oversold
        self.rsi_overbought = rsi_overbought

    def on_candle(self) -> dict:
        """
        Compute Bollinger Bands and RSI from the window's close prices.
        Check whether price is at the lower band + oversold (buy) or upper band + overbought (sell).
        Amount is left at 0 for the execution-layer Sizer to fill using the fixed-risk model.
        """
        min_bars = max(self.bb_period, self.rsi_period) + 1
        if len(self._data_window) < min_bars:
            return make_signal(ACTION_HOLD, self.symbol, 0.0, "insufficient_data")

        # Extract close prices from the deque in ascending order (oldest → newest)
        close = pd.Series([r["close"] for r in self._data_window])
        price = float(close.iloc[-1])
        lower, mid, upper = _bollinger(close, self.bb_period, self.bb_k)
        rsi = _rsi(close, self.rsi_period)

        if price <= lower and rsi < self.rsi_oversold:
            return make_signal(ACTION_BUY, self.symbol, 0.0, f"bb_lower_rsi_{rsi:.1f}")
        if price >= upper and rsi > self.rsi_overbought:
            return make_signal(ACTION_SELL, self.symbol, 0.0, f"bb_upper_rsi_{rsi:.1f}")
        return make_signal(ACTION_HOLD, self.symbol, 0.0, "")
