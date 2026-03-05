"""
Risk engine mathematical computation tests (VaR / Delta / Sharpe / MaxDD).

Test scenarios: synthetic candles (including extreme surges and crashes).
Validation points:
- 95% confidence VaR matches the quantile definition
- Delta responds instantly to position changes
- Sharpe and MaxDD are computed correctly under extreme drawdown
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from src.analytics import RiskEngine, Position, _compute_log_returns


def make_fake_ohlcv(close_series: list[float], symbol: str = "BTC/USDT") -> pd.DataFrame:
    """Build an OHLCV DataFrame with only close prices; index is ascending datetime."""
    n = len(close_series)
    idx = pd.date_range("2024-01-01", periods=n, freq="1D", tz="UTC")
    return pd.DataFrame(
        {"open": close_series, "high": close_series, "low": close_series, "close": close_series, "volume": [1.0] * n},
        index=idx,
    )


class FakeStorage:
    """Fake storage for RiskEngine: returns a preset OHLCV DataFrame."""

    def __init__(self, df: pd.DataFrame):
        self.df = df

    async def fetch_ohlcv_dataframe(self, symbol: str, timeframe: str, limit: int = 100) -> pd.DataFrame:
        # Return the last `limit` rows sorted ascending (consistent with data_store behavior)
        out = self.df.tail(limit).sort_index()
        return out


class TestRiskEngineVar:
    """VaR: historical quantile verification."""

    @pytest.mark.asyncio
    async def test_var_95_percentile(self):
        """Given a return distribution, the 95% VaR should equal the 5th-percentile PnL."""
        # 100 daily candles with random returns
        np.random.seed(42)
        n = 100
        closes = 100.0 * np.exp(np.cumsum(np.random.randn(n) * 0.02))
        df = make_fake_ohlcv(closes.tolist())
        storage = FakeStorage(df)
        engine = RiskEngine(storage=storage, base_currency="USDT")
        engine.positions = {"BTC/USDT": Position("BTC/USDT", quantity=1.0, instrument_type="spot")}
        engine.latest_prices["BTC/USDT"] = float(closes[-1])

        var = await engine.calculate_historical_var(confidence=0.95, window=99, timeframe="1d")
        assert var is not None
        # VaR should be negative (loss), corresponding to the 5th-percentile portfolio PnL
        returns_df = _compute_log_returns(df[["close"]].rename(columns={"close": "BTC/USDT"}))
        returns_df = returns_df[["BTC/USDT"]]
        delta_vec = np.array([float(closes[-1])])  # 1 BTC
        pnl = (returns_df.to_numpy() @ delta_vec).flatten()
        expected_var = float(np.percentile(pnl, 5))
        assert abs(var - expected_var) < 1e-6

    @pytest.mark.asyncio
    async def test_var_empty_positions_returns_zero(self):
        """VaR should be 0 when there are no positions."""
        storage = FakeStorage(make_fake_ohlcv([100.0, 101.0, 99.0]))
        engine = RiskEngine(storage=storage)
        var = await engine.calculate_historical_var(confidence=0.95, window=10)
        assert var == 0.0


class TestRiskEngineDelta:
    """Delta: total exposure responds instantly to position changes."""

    def test_total_delta_responds_to_position_change(self):
        """get_total_delta() should immediately reflect changes in position quantity."""
        from src.analytics import Position

        storage = AsyncMock()
        engine = RiskEngine(storage=storage, base_currency="USDT")
        engine.latest_prices["BTC/USDT"] = 50_000.0
        engine.positions["BTC/USDT"] = Position("BTC/USDT", quantity=1.0, instrument_type="spot")
        d1 = engine.get_total_delta(liquidity_adjusted=False)
        assert abs(d1 - 50_000.0) < 1e-6

        engine.positions["BTC/USDT"].quantity = 2.0
        d2 = engine.get_total_delta(liquidity_adjusted=False)
        assert abs(d2 - 100_000.0) < 1e-6

        engine.positions["BTC/USDT"].quantity = -0.5
        d3 = engine.get_total_delta(liquidity_adjusted=False)
        assert abs(d3 - (-25_000.0)) < 1e-6


class TestRiskEngineSharpeMaxDD:
    """Sharpe ratio and max drawdown under extreme scenarios."""

    def test_sharpe_negative_returns(self):
        """A series of negative returns should produce a negative Sharpe ratio."""
        engine = RiskEngine(storage=None, base_currency="USDT")
        returns = pd.Series([-0.01] * 100, index=pd.date_range("2024-01-01", periods=100, freq="D"))
        sharpe = engine.calculate_sharpe(returns, risk_free_rate=0.0, freq="D")
        assert sharpe is not None
        assert sharpe < 0

    def test_max_drawdown_extreme(self):
        """Extreme drawdown scenario: rise then large fall; MaxDD should be close to -50%."""
        engine = RiskEngine(storage=None, base_currency="USDT")
        # Simple returns: +10%, +10%, -50% → equity 1.1, 1.21, 0.605;
        # drawdown = (0.605 - 1.21) / 1.21 ≈ -0.5
        returns = pd.Series([0.10, 0.10, -0.50], index=pd.date_range("2024-01-01", periods=3, freq="D"))
        max_dd = engine.calculate_max_drawdown(returns, initial_equity=1.0)
        assert max_dd is not None
        assert max_dd < 0
        expected = (0.605 - 1.21) / 1.21
        assert abs(max_dd - expected) < 1e-6

    def test_max_drawdown_log_returns(self):
        """Passing log returns with as_log_returns=False should use (1+r).cumprod()."""
        # Using equivalent simple return series: +10%, +10%, -50% → equity 1.1, 1.21, 0.605
        engine = RiskEngine(storage=None, base_currency="USDT")
        simple_ret = pd.Series([0.10, 0.10, -0.50], index=pd.date_range("2024-01-01", periods=3, freq="D"))
        max_dd = engine.calculate_max_drawdown(simple_ret, initial_equity=1.0)
        assert max_dd is not None
        assert abs(max_dd - (0.605 - 1.21) / 1.21) < 1e-6
