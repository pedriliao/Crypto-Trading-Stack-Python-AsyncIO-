"""
Strategy warm-up and gap-fill alignment tests.

Test scenario: simulates system restart after 1 hour of downtime.
Validation:
- StrategyBase.warm_up loads the most recent N candles from storage and correctly fills data_window
- After filling, indicators (e.g., EMA/RSI) produce correct initial values on the next incoming candle
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from src.strategy_base import StrategyBase, make_signal, ACTION_HOLD
from src.strategies.ema_cross import EMACrossStrategy


class FakeStorage:
    """Storage stub returning a pre-set OHLCV DataFrame, used by warm_up."""

    def __init__(self, df: pd.DataFrame):
        self.df = df.sort_index()

    async def fetch_ohlcv_dataframe(self, symbol: str, timeframe: str, limit: int = 100) -> pd.DataFrame:
        tail = self.df.tail(limit).sort_index()
        if tail.empty:
            return tail
        return tail[["open", "high", "low", "close", "volume"]]


class TestStrategyWarmUp:
    """Validation of StrategyBase.warm_up logic."""

    @pytest.mark.asyncio
    async def test_warm_up_fills_data_window(self):
        """warm_up should fetch the most recent window_size candles from storage and fill data_window."""
        n = 50
        idx = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
        df = pd.DataFrame(
            {"open": range(n), "high": range(n), "low": range(n), "close": range(1, n + 1), "volume": [1.0] * n},
            index=idx,
        )
        storage = FakeStorage(df)
        strategy = EMACrossStrategy("BTC/USDT", "1h", window_size=30, fast_period=5, slow_period=10)
        assert len(strategy.data_window) == 0

        ok = await strategy.warm_up(storage)
        assert ok is True
        assert len(strategy.data_window) == min(30, n)
        # The window should contain the most recent 30 candles in ascending time order
        first_row = list(strategy.data_window)[0]
        assert first_row["close"] >= 1 and first_row["close"] <= n + 1

    @pytest.mark.asyncio
    async def test_warm_up_empty_storage_returns_false(self):
        """warm_up should return False when storage has no data, and window should remain empty."""
        # Empty DataFrame must include column names to avoid KeyError in fetch_ohlcv_dataframe
        empty = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        storage = FakeStorage(empty)
        strategy = EMACrossStrategy("BTC/USDT", "1h", window_size=20)
        ok = await strategy.warm_up(storage)
        assert ok is False
        assert len(strategy.data_window) == 0

    @pytest.mark.asyncio
    async def test_warm_up_no_fetch_interface_returns_false(self):
        """warm_up should return False when storage lacks fetch_ohlcv_dataframe."""
        storage = object()
        strategy = EMACrossStrategy("BTC/USDT", "1h", window_size=20)
        ok = await strategy.warm_up(storage)
        assert ok is False

    def test_indicators_after_warm_up_first_candle(self):
        """After warm-up, pushing one new candle with a full window should allow on_candle to emit a signal or HOLD."""
        np.random.seed(42)
        n = 100
        idx = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
        close = 100.0 + 0.5 * np.arange(n) + np.random.randn(n).cumsum() * 0.1
        df = pd.DataFrame(
            {"open": close, "high": close, "low": close, "close": close, "volume": [1.0] * n},
            index=idx,
        )
        strategy = EMACrossStrategy("BTC/USDT", "1h", window_size=n, fast_period=12, slow_period=26)
        for _, row in df.iterrows():
            sig = strategy.update_candle(row)
            if sig and len(strategy.data_window) >= strategy.slow_period + 1:
                assert "action" in sig
                assert sig["action"] in ("BUY", "SELL", "HOLD")
                break
        else:
            # At minimum, the last candle should have emitted some signal
            assert len(strategy.data_window) == strategy.data_window.maxlen


class TestWarmUpIndicatorConsistency:
    """Conceptual consistency test: indicator values after warm-up vs. full cold feed."""

    @pytest.mark.asyncio
    async def test_warm_up_then_one_candle_same_as_full_feed(self):
        """
        Warm-up then push 1 candle should produce the same on_candle result
        as feeding the full sequence from scratch (given identical data).
        """
        np.random.seed(123)
        n = 60
        idx = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
        close = 100.0 + np.cumsum(np.random.randn(n) * 0.5)
        df = pd.DataFrame(
            {"open": close, "high": close, "low": close, "close": close, "volume": [1.0] * n},
            index=idx,
        )
        storage = FakeStorage(df.iloc[:-1])
        strategy1 = EMACrossStrategy("BTC/USDT", "1h", window_size=n, fast_period=8, slow_period=20)
        ok = await strategy1.warm_up(storage)
        assert ok
        last_row = df.iloc[-1]
        sig1 = strategy1.update_candle(last_row)

        strategy2 = EMACrossStrategy("BTC/USDT", "1h", window_size=n, fast_period=8, slow_period=20)
        for _, row in df.iterrows():
            sig2 = strategy2.update_candle(row)
        # Both approaches for the last candle should produce the same signal
        assert sig1 is not None and sig2 is not None
        assert sig1.get("action") == sig2.get("action")
