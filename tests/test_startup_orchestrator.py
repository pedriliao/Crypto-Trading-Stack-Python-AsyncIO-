"""
Unit tests for each phase of the startup orchestrator (startup_orchestrator.py).

Validation targets:
- Phase 0: Docker Compose Up (skip mode)
- Phase 1: TimescaleDB Ready (connection pool creation, init.sql execution)
- Phase 2: Gap-fill (REST fetch of missing candles + UPSERT write)
- Phase 3: Strategy Warm-up (deque window pre-fill)
- Phase 4: System Ready (asyncio.gather orchestration validation)
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest

# Ensure the project root is in sys.path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.startup_orchestrator import (
    stage_0_docker_compose_up,
    stage_2_gap_fill,
    stage_3_strategy_warm_up,
)
from src.config import (
    AppConfig, ExchangeConfig, MarketDataConfig, IndicatorConfig,
    PollingConfig, StorageConfig, RiskConfig, StrategyConfig, PaperConfig,
)
from src.strategies.ema_cross import EMACrossStrategy


def _make_config(**kw) -> AppConfig:
    """Build a test AppConfig."""
    return AppConfig(
        exchange=ExchangeConfig(name="okx"),
        market_data=MarketDataConfig(
            symbol=kw.get("symbol", "ETH/USDT"),
            timeframe=kw.get("timeframe", "1m"),
            limit=500,
        ),
        indicators=IndicatorConfig(),
        polling=PollingConfig(),
        storage=StorageConfig(),
        risk=RiskConfig(),
        strategy=StrategyConfig(),
        paper=PaperConfig(),
    )


# ---------------------------------------------------------------------------
# Phase 0: Docker Compose Up
# ---------------------------------------------------------------------------

class TestStage0DockerCompose:
    """Phase 0: Docker container orchestration."""

    def test_skip_docker_returns_true(self):
        """When skip=True, should return True immediately without running any Docker commands."""
        result = stage_0_docker_compose_up(skip=True)
        assert result is True

    def test_missing_compose_file_returns_false(self):
        """Should return False when docker-compose.yml does not exist."""
        # Simulate missing file by patching ROOT to a nonexistent directory
        with patch("scripts.startup_orchestrator.ROOT", Path("/tmp/nonexistent_dir")):
            result = stage_0_docker_compose_up(skip=False)
            assert result is False


# ---------------------------------------------------------------------------
# Phase 2: Gap-fill
# ---------------------------------------------------------------------------

class TestStage2GapFill:
    """Phase 2: Gap-fill for disconnection recovery."""

    @pytest.mark.asyncio
    async def test_gap_fill_skips_when_no_storage(self):
        """Gap-fill should return 0 immediately when storage is None."""
        config = _make_config()
        count = await stage_2_gap_fill(None, config)
        assert count == 0

    @pytest.mark.asyncio
    async def test_gap_fill_skips_when_no_history(self):
        """Should return 0 when DB has no historical data (first run, no gap to fill)."""
        config = _make_config()
        storage = AsyncMock()
        storage.get_last_timestamp = AsyncMock(return_value=None)

        count = await stage_2_gap_fill(storage, config)
        assert count == 0

    @pytest.mark.asyncio
    async def test_gap_fill_fetches_and_writes_records(self):
        """
        When DB has history but a gap exists, should fetch missing candles via REST
        and write them using push_records.
        """
        config = _make_config()
        storage = AsyncMock()
        last_ts = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        storage.get_last_timestamp = AsyncMock(return_value=last_ts)
        storage.push_records = AsyncMock()

        # Mock MarketDataClient.fetch_ohlcv returning 3 candles
        fake_df = pd.DataFrame({
            "open": [100, 101, 102],
            "high": [101, 102, 103],
            "low": [99, 100, 101],
            "close": [100.5, 101.5, 102.5],
            "volume": [10, 20, 30],
            "timestamp": [
                int((last_ts + timedelta(minutes=i+1)).timestamp() * 1000)
                for i in range(3)
            ],
        })
        fake_df["datetime"] = pd.to_datetime(fake_df["timestamp"], unit="ms", utc=True)
        fake_df.set_index("datetime", inplace=True)

        with patch("src.data_fetcher.MarketDataClient") as MockClient:
            mock_client = MagicMock()
            mock_client.fetch_ohlcv.return_value = fake_df
            MockClient.return_value = mock_client

            count = await stage_2_gap_fill(storage, config)

        assert count == 3
        storage.push_records.assert_awaited_once()


# ---------------------------------------------------------------------------
# Phase 3: Strategy Warm-up
# ---------------------------------------------------------------------------

class TestStage3WarmUp:
    """Phase 3: Strategy hot-start (warm-up)."""

    @pytest.mark.asyncio
    async def test_warm_up_fills_strategy_windows(self):
        """When DB has data, warm_up should fill the strategy's data_window."""
        n = 100
        idx = pd.date_range("2024-01-01", periods=n, freq="1min", tz="UTC")
        close = 100 + np.cumsum(np.random.randn(n) * 0.5)
        df = pd.DataFrame({
            "open": close, "high": close + 1, "low": close - 1,
            "close": close, "volume": [100.0] * n,
        }, index=idx)

        storage = AsyncMock()
        storage.fetch_ohlcv_dataframe = AsyncMock(
            return_value=df[["open", "high", "low", "close", "volume"]]
        )

        strategy = EMACrossStrategy("ETH/USDT", "1m", window_size=50)
        warmed = await stage_3_strategy_warm_up(storage, [strategy])

        assert warmed == 1
        assert len(strategy.data_window) == 50

    @pytest.mark.asyncio
    async def test_warm_up_cold_start_on_empty_db(self):
        """Should cold-start (return 0 successfully warmed) when DB has no data."""
        storage = AsyncMock()
        storage.fetch_ohlcv_dataframe = AsyncMock(return_value=pd.DataFrame())

        strategy = EMACrossStrategy("ETH/USDT", "1m", window_size=50)
        warmed = await stage_3_strategy_warm_up(storage, [strategy])

        assert warmed == 0
        assert len(strategy.data_window) == 0

    @pytest.mark.asyncio
    async def test_warm_up_multiple_strategies(self):
        """Multiple strategies should each warm up independently."""
        n = 100
        idx = pd.date_range("2024-01-01", periods=n, freq="1min", tz="UTC")
        close = 100 + np.cumsum(np.random.randn(n) * 0.5)
        df = pd.DataFrame({
            "open": close, "high": close + 1, "low": close - 1,
            "close": close, "volume": [100.0] * n,
        }, index=idx)

        storage = AsyncMock()
        storage.fetch_ohlcv_dataframe = AsyncMock(
            return_value=df[["open", "high", "low", "close", "volume"]]
        )

        s1 = EMACrossStrategy("ETH/USDT", "1m", window_size=30)
        s2 = EMACrossStrategy("BTC/USDT", "1h", window_size=50)
        warmed = await stage_3_strategy_warm_up(storage, [s1, s2])

        assert warmed == 2
        assert len(s1.data_window) == 30
        assert len(s2.data_window) == 50
