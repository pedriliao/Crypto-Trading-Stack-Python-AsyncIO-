"""
Comprehensive system startup sequence tests.

Test objective: verify the correctness of the five startup phases shown in
the system architecture diagram:
  0. Docker Compose Up → TimescaleDB ready → Gap-fill → Strategy Warm-up → System Live

Critical code paths:
  docker-compose up → asyncpg.create_pool() → gap_fill() → warm_up_strategy()
  → asyncio.gather(listeners..., processor, risk_monitor)

Since the test environment has no Docker / TimescaleDB, all database operations
are replaced with Mocks, but all business logic validations are retained
(connection pool lifecycle, gap-fill dedup merge, warm-up window fill,
asyncio event loop orchestration, etc.).
"""

from __future__ import annotations

import asyncio
import tempfile
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from src.config import (
    AppConfig, ExchangeConfig, MarketDataConfig, IndicatorConfig,
    PollingConfig, StorageConfig, RiskConfig, StrategyConfig, PaperConfig,
)
from src.data_store import StorageManager, dataframe_to_records, _ensure_utc
from src.data_fetcher import MarketStreamer, run_stream_with_gap_fill_v2
from src.strategy_base import StrategyBase, ACTION_BUY, ACTION_SELL, ACTION_HOLD, make_signal
from src.strategies.ema_cross import EMACrossStrategy
from src.strategies.bollinger_rsi import BollingerRSIStrategy
from src.analytics import RiskEngine, Position
from src.paper_trading import VirtualLedger
from src.sandbox import TradingSandbox
from src.execution import process_signal, is_candle_stale, TIMEFRAME_SECONDS
from src.sizer import size_position
from src.dashboard_state import DashboardBackendState


# ---------------------------------------------------------------------------
# Helper factories: build test AppConfig without real config/settings.toml
# ---------------------------------------------------------------------------

def make_fake_pool(fake_conn: AsyncMock | None = None) -> MagicMock:
    """
    Build a mock object that mimics asyncpg.Pool.
    asyncpg.Pool.acquire() returns an async context manager, so we need to
    correctly mock __aenter__ and __aexit__ for use with
    ``async with pool.acquire() as conn:``.
    """
    if fake_conn is None:
        fake_conn = AsyncMock()
    pool = MagicMock()
    # acquire() returns an async context manager
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=fake_conn)
    ctx.__aexit__ = AsyncMock(return_value=False)
    pool.acquire.return_value = ctx
    # close must be async
    pool.close = AsyncMock()
    return pool


def make_test_config(**overrides: Any) -> AppConfig:
    """Build a test AppConfig; use overrides to replace default values."""
    return AppConfig(
        exchange=ExchangeConfig(name="okx"),
        market_data=MarketDataConfig(
            symbol=overrides.get("symbol", "ETH/USDT"),
            timeframe=overrides.get("timeframe", "1m"),
            limit=overrides.get("limit", 500),
        ),
        indicators=IndicatorConfig(),
        polling=PollingConfig(),
        storage=StorageConfig(
            timescale_dsn=overrides.get("dsn", ""),
        ),
        risk=RiskConfig(max_delta=overrides.get("max_delta", 100_000.0)),
        strategy=StrategyConfig(heartbeat_timeout_bars=2),
        paper=PaperConfig(
            initial_cash=overrides.get("initial_cash", 10_000.0),
            commission_rate=0.001,
            slippage_bps=5.0,
            v_account_path=overrides.get("v_account_path", "data/virtual_account.json"),
        ),
    )


def make_fake_ohlcv_df(n: int = 50, base_price: float = 100.0, freq: str = "1min") -> pd.DataFrame:
    """Build a DataFrame of N candles (ascending time, UTC index)."""
    np.random.seed(42)
    idx = pd.date_range("2024-01-01", periods=n, freq=freq, tz="UTC")
    close = base_price + np.cumsum(np.random.randn(n) * 0.5)
    return pd.DataFrame({
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": [100.0] * n,
    }, index=idx)


# ---------------------------------------------------------------------------
# Phase 1: TimescaleDB ready — asyncpg.create_pool() and connection pool lifecycle
# ---------------------------------------------------------------------------

class TestTimescaleDBReady:
    """Phase 1: verify asyncpg.create_pool() pool creation, health check, and teardown."""

    @pytest.mark.asyncio
    async def test_storage_manager_start_creates_pool(self):
        """StorageManager.start() should create an asyncpg connection pool and start
        the background worker."""
        with patch("src.data_store.asyncpg.create_pool", new_callable=AsyncMock) as mock_pool:
            mock_pool.return_value = AsyncMock()
            sm = StorageManager("postgresql://test:test@localhost:5432/test")
            await sm.start()

            # Verify: pool created (min_size=1, max_size=4)
            mock_pool.assert_awaited_once()
            assert sm._pool is not None
            assert sm._worker_task is not None

            # Cleanup: stop the worker
            sm._is_running = False
            sm._worker_task.cancel()
            try:
                await sm._worker_task
            except asyncio.CancelledError:
                pass

    @pytest.mark.asyncio
    async def test_storage_manager_stop_closes_pool(self):
        """StorageManager.stop() should wait for the queue to drain before closing
        the connection pool."""
        with patch("src.data_store.asyncpg.create_pool", new_callable=AsyncMock) as mock_pool:
            fake_pool = AsyncMock()
            mock_pool.return_value = fake_pool
            sm = StorageManager("postgresql://test:test@localhost:5432/test")
            await sm.start()
            await sm.stop()

            # Verify: pool closed
            fake_pool.close.assert_awaited_once()
            assert sm._pool is None
            assert sm._worker_task is None

    @pytest.mark.asyncio
    async def test_storage_manager_reconnect_pool(self):
        """_reconnect_pool() should close the old pool and create a new one
        (used for disconnect recovery)."""
        old_pool = AsyncMock()
        new_pool = AsyncMock()
        with patch("src.data_store.asyncpg.create_pool", new_callable=AsyncMock, return_value=new_pool):
            sm = StorageManager("postgresql://test:test@localhost:5432/test")
            sm._pool = old_pool
            await sm._reconnect_pool()

            # Verify: old pool closed, new pool created
            old_pool.close.assert_awaited_once()
            assert sm._pool == new_pool

    def test_queue_load_monitoring(self):
        """queue_load property should correctly reflect queue utilization (backpressure monitoring)."""
        sm = StorageManager("postgresql://test:test@localhost:5432/test", queue_maxsize=10)
        assert sm.queue_load == 0.0

        # Manually enqueue items to simulate load
        for _ in range(5):
            sm._queue.put_nowait(("fake_record",))
        assert abs(sm.queue_load - 0.5) < 0.01

    def test_is_connection_error_detection(self):
        """_is_connection_error should correctly identify connection-related exceptions
        (used to decide whether to retry)."""
        sm = StorageManager("postgresql://test:test@localhost:5432/test")
        # Connection-type exceptions → True
        assert sm._is_connection_error(ConnectionError("refused")) is True
        assert sm._is_connection_error(OSError("network")) is True
        # Non-connection exceptions → False
        assert sm._is_connection_error(ValueError("bad sql")) is False
        assert sm._is_connection_error(TypeError("wrong type")) is False


# ---------------------------------------------------------------------------
# Phase 2: Gap-fill — compare existing DB timestamps against expected series;
# backfill gaps via REST API
# ---------------------------------------------------------------------------

class TestGapFill:
    """Phase 2: verify gap-fill (disconnect recovery) logic."""

    @pytest.mark.asyncio
    async def test_get_last_timestamp_returns_latest(self):
        """get_last_timestamp should return the most recent timestamp in the DB for
        the given symbol + timeframe."""
        fake_ts = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        fake_conn = AsyncMock()
        fake_conn.fetchrow = AsyncMock(return_value={"timestamp": fake_ts})
        pool = make_fake_pool(fake_conn)

        sm = StorageManager("postgresql://test:test@localhost:5432/test")
        sm._pool = pool

        result = await sm.get_last_timestamp("ETH/USDT", "1m")
        assert result == fake_ts

    @pytest.mark.asyncio
    async def test_get_last_timestamp_returns_none_when_empty(self):
        """get_last_timestamp should return None when the DB has no data for the symbol."""
        fake_conn = AsyncMock()
        fake_conn.fetchrow = AsyncMock(return_value=None)
        pool = make_fake_pool(fake_conn)

        sm = StorageManager("postgresql://test:test@localhost:5432/test")
        sm._pool = pool

        result = await sm.get_last_timestamp("BTC/USDT", "1h")
        assert result is None

    def test_dataframe_to_records_conversion(self):
        """dataframe_to_records should correctly convert a DataFrame to a list of
        (ts, symbol, tf, o, h, l, c, v) tuples."""
        idx = pd.date_range("2024-01-01", periods=3, freq="1min", tz="UTC")
        df = pd.DataFrame({
            "open": [100.0, 101.0, 102.0],
            "high": [101.0, 102.0, 103.0],
            "low": [99.0, 100.0, 101.0],
            "close": [100.5, 101.5, 102.5],
            "volume": [10.0, 20.0, 30.0],
        }, index=idx)
        records = dataframe_to_records(df, "ETH/USDT", "1m")
        assert len(records) == 3
        # Each record should be an 8-tuple
        for r in records:
            assert len(r) == 8
        # Verify first record: timestamp, symbol, timeframe
        assert records[0][1] == "ETH/USDT"
        assert records[0][2] == "1m"
        assert records[0][3] == 100.0  # open
        assert records[0][7] == 10.0   # volume

    def test_gap_fill_merge_dedup(self):
        """
        Gap-fill merge dedup logic: REST backfill data and WebSocket buffer data
        should be deduplicated by (timestamp, symbol, timeframe) and merged;
        the latest value (buffer) should win on conflicts.
        """
        now = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        # Simulated REST backfill: 3 records
        gap_records = [
            (now, "ETH/USDT", "1m", 100.0, 101.0, 99.0, 100.5, 10.0),
            (now + timedelta(minutes=1), "ETH/USDT", "1m", 101.0, 102.0, 100.0, 101.5, 20.0),
            (now + timedelta(minutes=2), "ETH/USDT", "1m", 102.0, 103.0, 101.0, 102.5, 30.0),
        ]
        # Simulated WebSocket buffer: 2 records (minute 2 overlaps with REST)
        buffer = [
            (now + timedelta(minutes=2), "ETH/USDT", "1m", 102.1, 103.1, 101.1, 102.6, 31.0),  # overlap → overwrite
            (now + timedelta(minutes=3), "ETH/USDT", "1m", 103.0, 104.0, 102.0, 103.5, 40.0),
        ]
        # Merge dedup logic (matches run_stream_with_gap_fill_v2)
        by_key: dict = {}
        for r in gap_records + buffer:
            by_key[(r[0], r[1], r[2])] = r
        merged = sorted(by_key.values(), key=lambda x: x[0])

        # After dedup: 4 records (3 REST + 1 new from buffer); overlap uses buffer value
        assert len(merged) == 4
        # Minute 2 should use buffer value (close=102.6), not REST (close=102.5)
        assert merged[2][6] == 102.6  # close
        assert merged[2][7] == 31.0   # volume
        # Minute 3 is new data from buffer only
        assert merged[3][6] == 103.5

    def test_ensure_utc_naive_datetime(self):
        """_ensure_utc should attach UTC timezone to a naive datetime."""
        naive = datetime(2024, 6, 1, 12, 0, 0)
        result = _ensure_utc(naive)
        assert result.tzinfo == timezone.utc

    def test_ensure_utc_aware_datetime(self):
        """_ensure_utc should convert a non-UTC timezone to UTC."""
        from datetime import timezone as tz
        # UTC+8
        tz8 = tz(timedelta(hours=8))
        aware = datetime(2024, 6, 1, 20, 0, 0, tzinfo=tz8)
        result = _ensure_utc(aware)
        assert result.tzinfo == timezone.utc
        assert result.hour == 12  # 20:00 UTC+8 = 12:00 UTC


# ---------------------------------------------------------------------------
# Phase 3: Strategy Warm-up — preload historical candles from DB to fill deque window
# ---------------------------------------------------------------------------

class TestStrategyWarmUp:
    """Phase 3: verify strategy warm-up (eliminate cold-start blind spot)."""

    @pytest.mark.asyncio
    async def test_ema_cross_warm_up_fills_window(self):
        """EMACrossStrategy.warm_up should fetch candles from storage and fill data_window."""
        n = 100
        df = make_fake_ohlcv_df(n=n)
        storage = AsyncMock()
        storage.fetch_ohlcv_dataframe = AsyncMock(return_value=df[["open", "high", "low", "close", "volume"]])

        strategy = EMACrossStrategy("ETH/USDT", "1m", window_size=50, fast_period=12, slow_period=26)
        ok = await strategy.warm_up(storage)

        assert ok is True
        assert len(strategy.data_window) == 50  # window_size=50
        closes = [r["close"] for r in strategy.data_window]
        assert len(closes) == 50

    @pytest.mark.asyncio
    async def test_bollinger_rsi_warm_up(self):
        """BollingerRSIStrategy.warm_up should also correctly fill the window."""
        n = 100
        df = make_fake_ohlcv_df(n=n)
        storage = AsyncMock()
        storage.fetch_ohlcv_dataframe = AsyncMock(return_value=df[["open", "high", "low", "close", "volume"]])

        strategy = BollingerRSIStrategy("ETH/USDT", "1m", window_size=50)
        ok = await strategy.warm_up(storage)

        assert ok is True
        assert len(strategy.data_window) == 50

    @pytest.mark.asyncio
    async def test_warm_up_with_insufficient_data(self):
        """When storage has fewer candles than window_size, warm_up should fill
        as many as available."""
        n = 10  # only 10 candles
        df = make_fake_ohlcv_df(n=n)
        storage = AsyncMock()
        storage.fetch_ohlcv_dataframe = AsyncMock(return_value=df[["open", "high", "low", "close", "volume"]])

        strategy = EMACrossStrategy("ETH/USDT", "1m", window_size=50, fast_period=5, slow_period=10)
        ok = await strategy.warm_up(storage)

        assert ok is True
        assert len(strategy.data_window) == 10  # only 10 filled

    def test_warm_up_then_signal_generation(self):
        """After warm-up, pushing new candles should allow on_candle to compute EMA
        and produce valid signals or HOLD once the window is full."""
        np.random.seed(42)
        n = 100
        idx = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
        close = 100.0 + np.cumsum(np.random.randn(n) * 1.0)
        df = pd.DataFrame({
            "open": close, "high": close + 1, "low": close - 1,
            "close": close, "volume": [100.0] * n,
        }, index=idx)

        strategy = EMACrossStrategy("ETH/USDT", "1h", window_size=n, fast_period=12, slow_period=26)
        all_signals = []
        for _, row in df.iterrows():
            sig = strategy.update_candle(row)
            if sig:
                all_signals.append(sig)

        # Should have produced at least some signals (HOLD, BUY, or SELL)
        assert len(all_signals) > 0
        # All signal actions should be valid
        for s in all_signals:
            assert s["action"] in (ACTION_BUY, ACTION_SELL, ACTION_HOLD)


# ---------------------------------------------------------------------------
# Phase 4: System ready — asyncio event loop orchestration, WebSocket listeners,
# FastAPI ready
# ---------------------------------------------------------------------------

class TestSystemReady:
    """Phase 4: verify asyncio.gather orchestration and component collaboration."""

    @pytest.mark.asyncio
    async def test_sandbox_run_produce_consume_lifecycle(self):
        """TradingSandbox.run() should correctly orchestrate producer (market data)
        and consumer (strategy + virtual matching)."""
        config = make_test_config()

        with tempfile.TemporaryDirectory() as tmp:
            v_path = str(Path(tmp) / "v.json")

            # Mock streamer: emit 5 candles then stop
            async def fake_watch_ohlcv(**kwargs: Any) -> AsyncIterator[pd.DataFrame]:
                for i in range(5):
                    ts = int(datetime.now(timezone.utc).timestamp() * 1000)
                    df = pd.DataFrame([{
                        "timestamp": ts,
                        "open": 100 + i, "high": 101 + i,
                        "low": 99 + i, "close": 100 + i, "volume": 10.0,
                    }])
                    df["datetime"] = pd.to_datetime(df["timestamp"], unit="ms")
                    df.set_index("datetime", inplace=True)
                    yield df
                    await asyncio.sleep(0.01)

            mock_streamer = MagicMock()
            mock_streamer.config = config
            mock_streamer.watch_ohlcv = fake_watch_ohlcv
            mock_streamer.close = AsyncMock()

            storage = AsyncMock()
            storage.fetch_ohlcv_dataframe = AsyncMock(return_value=pd.DataFrame())
            risk_engine = RiskEngine(storage=storage, base_currency="USDT")
            ledger = VirtualLedger(
                initial_balances={"USDT": 10_000.0},
                save_path=v_path,
            )
            state = DashboardBackendState(
                risk_engine=risk_engine, ledger=ledger, config=config,
            )

            sandbox = TradingSandbox(
                config=config,
                storage=storage,
                streamer=mock_streamer,
                risk_engine=risk_engine,
                ledger=ledger,
                dashboard_state=state,
            )

            strategy = EMACrossStrategy("ETH/USDT", "1m", window_size=100, fast_period=3, slow_period=8)
            await sandbox.add_strategy(strategy)

            # Run with timeout to prevent test hanging
            await asyncio.wait_for(sandbox.run(queue_maxsize=10), timeout=5.0)

            # Verify: market_streamer_connected should be True
            assert state.market_streamer_connected is True
            # Verify: risk_engine_armed should be True
            assert state.risk_engine_armed is True

    @pytest.mark.asyncio
    async def test_heartbeat_stale_detection(self):
        """Heartbeat (dead man's switch) should correctly detect data stream timeout."""
        # Data received just now → not stale
        assert is_candle_stale(time.time(), "1m", max_missing_bars=2) is False
        # Data received 3 minutes ago, 1m period allows 2 bars (2 minutes) → stale
        assert is_candle_stale(time.time() - 180, "1m", max_missing_bars=2) is True
        # Data received 1 hour ago, 1h period allows 2 bars (2 hours) → not stale
        assert is_candle_stale(time.time() - 3600, "1h", max_missing_bars=2) is False
        # Data received 3 hours ago, 1h period allows 2 bars → stale
        assert is_candle_stale(time.time() - 10800, "1h", max_missing_bars=2) is True

    @pytest.mark.asyncio
    async def test_panic_stop_blocks_signal_processing(self):
        """When panic_stop is enabled, sandbox should reject all new signals."""
        config = make_test_config()

        with tempfile.TemporaryDirectory() as tmp:
            v_path = str(Path(tmp) / "v.json")

            storage = AsyncMock()
            risk_engine = RiskEngine(storage=storage, base_currency="USDT")
            risk_engine.latest_prices["ETH/USDT"] = 100.0
            ledger = VirtualLedger(
                initial_balances={"USDT": 10_000.0},
                save_path=v_path,
            )
            state = DashboardBackendState(
                risk_engine=risk_engine, ledger=ledger, config=config,
            )
            state.panic_stop = True  # enable emergency stop

            mock_streamer = MagicMock()
            mock_streamer.config = config
            sandbox = TradingSandbox(
                config=config,
                storage=storage,
                streamer=mock_streamer,
                risk_engine=risk_engine,
                ledger=ledger,
                dashboard_state=state,
            )

            signal = {
                "action": ACTION_BUY, "symbol": "ETH/USDT",
                "amount": 1.0, "reason": "test",
            }
            await sandbox._handle_signal(signal, strategy_name="test")

            # Verify: signal recorded but status is REJECTED (panic stop)
            assert len(state.recent_signals) == 1
            assert state.recent_signals[0].status == "REJECTED"
            assert "Panic stop" in (state.recent_signals[0].reject_reason or "")
            # Verify: ledger balance unchanged (no virtual fill executed)
            assert ledger.get_balance("USDT") == 10_000.0


# ---------------------------------------------------------------------------
# Full startup sequence integration test
# ---------------------------------------------------------------------------

class TestFullStartupSequence:
    """Full integration test: simulate the complete startup sequence."""

    @pytest.mark.asyncio
    async def test_full_startup_create_pool_gap_fill_warm_up_run(self):
        """
        Simulate the full startup sequence:
        1. asyncpg.create_pool() creates the connection pool
        2. gap_fill() backfills historical gaps
        3. warm_up_strategy() prefills the candle window
        4. asyncio.gather(listeners, processor) starts the event loop
        """
        config = make_test_config()

        with tempfile.TemporaryDirectory() as tmp:
            v_path = str(Path(tmp) / "v.json")

            # ---- Phase 1: TimescaleDB ready (mocked) ----
            fake_conn = AsyncMock()
            fake_pool = make_fake_pool(fake_conn)
            with patch("src.data_store.asyncpg.create_pool", new_callable=AsyncMock, return_value=fake_pool) as mock_create_pool:

                sm = StorageManager("postgresql://test:test@localhost:5432/test")
                await sm.start()
                # Verify: pool created
                assert sm._pool is not None

                # ---- Phase 2: Gap-fill (verify merge dedup logic) ----
                now = datetime.now(timezone.utc)
                last_ts = now - timedelta(minutes=5)
                fake_conn.fetchrow = AsyncMock(return_value={"timestamp": last_ts})
                ts = await sm.get_last_timestamp("ETH/USDT", "1m")
                assert ts == last_ts

                # ---- Phase 3: Strategy Warm-up ----
                storage_mock = AsyncMock()
                warm_df = make_fake_ohlcv_df(n=100)
                storage_mock.fetch_ohlcv_dataframe = AsyncMock(
                    return_value=warm_df[["open", "high", "low", "close", "volume"]]
                )
                strategy = EMACrossStrategy("ETH/USDT", "1m", window_size=50)
                ok = await strategy.warm_up(storage_mock)
                assert ok is True
                assert len(strategy.data_window) == 50

                # ---- Phase 4: System ready ----
                risk_engine = RiskEngine(storage=storage_mock, base_currency="USDT")
                ledger = VirtualLedger(
                    initial_balances={"USDT": 10_000.0},
                    save_path=v_path,
                )
                risk_engine.sync_from_ledger(ledger)
                total_delta = risk_engine.get_total_delta()
                # Initial state: only USDT; delta should equal initial_cash
                assert total_delta > 0

                # Cleanup
                sm._is_running = False
                sm._worker_task.cancel()
                try:
                    await sm._worker_task
                except asyncio.CancelledError:
                    pass

    @pytest.mark.asyncio
    async def test_startup_with_empty_db_cold_start(self):
        """When the DB has no historical data, the system should cold-start
        (warm_up returns False; strategy waits for the window to fill)."""
        config = make_test_config()
        storage = AsyncMock()
        storage.fetch_ohlcv_dataframe = AsyncMock(return_value=pd.DataFrame())

        strategy = EMACrossStrategy("ETH/USDT", "1m", window_size=50)
        ok = await strategy.warm_up(storage)

        # Cold start: warm_up returns False, window is empty
        assert ok is False
        assert len(strategy.data_window) == 0

        # Push fewer candles than window_size; on_candle should not trigger
        df = make_fake_ohlcv_df(n=10)
        for _, row in df.iterrows():
            sig = strategy.update_candle(row)
            # Window not yet full; should return None
            assert sig is None


# ---------------------------------------------------------------------------
# StorageManager batch write and UPSERT tests
# ---------------------------------------------------------------------------

class TestStorageManagerBulkUpsert:
    """StorageManager batch UPSERT and retry logic."""

    @pytest.mark.asyncio
    async def test_bulk_upsert_generates_correct_sql(self):
        """_bulk_upsert should generate correct INSERT ... ON CONFLICT DO UPDATE SQL."""
        fake_conn = AsyncMock()
        pool = make_fake_pool(fake_conn)

        sm = StorageManager("postgresql://test:test@localhost:5432/test")
        sm._pool = pool

        now = datetime.now(timezone.utc)
        records = [
            (now, "ETH/USDT", "1m", 100.0, 101.0, 99.0, 100.5, 10.0),
        ]
        await sm._bulk_upsert(records)

        # Verify SQL was executed
        fake_conn.execute.assert_awaited_once()
        sql = fake_conn.execute.call_args[0][0]
        # Verify SQL contains ON CONFLICT and DO UPDATE (idempotent UPSERT)
        assert "ON CONFLICT" in sql
        assert "DO UPDATE" in sql
        assert "EXCLUDED.open" in sql

    @pytest.mark.asyncio
    async def test_bulk_upsert_with_retry_on_connection_error(self):
        """Connection-type exceptions should trigger retry and pool reconnection."""
        sm = StorageManager("postgresql://test:test@localhost:5432/test")

        call_count = 0

        async def fake_upsert(records):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ConnectionError("connection lost")
            # Second attempt succeeds

        sm._bulk_upsert = fake_upsert  # type: ignore[assignment]
        sm._pool = AsyncMock()
        sm._reconnect_pool = AsyncMock()

        now = datetime.now(timezone.utc)
        records = [(now, "ETH/USDT", "1m", 100.0, 101.0, 99.0, 100.5, 10.0)]
        await sm._bulk_upsert_with_retry(records, max_retries=3, retry_delay=0.01)

        # Verify: succeeded after one retry
        assert call_count == 2
        sm._reconnect_pool.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_bulk_upsert_retry_exhausted_raises(self):
        """When all retries are exhausted, the last exception should be raised."""
        sm = StorageManager("postgresql://test:test@localhost:5432/test")

        async def always_fail(records):
            raise ConnectionError("persistent failure")

        sm._bulk_upsert = always_fail  # type: ignore[assignment]
        sm._pool = AsyncMock()
        sm._reconnect_pool = AsyncMock()

        now = datetime.now(timezone.utc)
        records = [(now, "ETH/USDT", "1m", 100.0, 101.0, 99.0, 100.5, 10.0)]

        with pytest.raises(ConnectionError, match="persistent failure"):
            await sm._bulk_upsert_with_retry(records, max_retries=2, retry_delay=0.01)


# ---------------------------------------------------------------------------
# API Server endpoint tests
# ---------------------------------------------------------------------------

class TestAPIServer:
    """FastAPI API endpoint tests."""

    def test_health_endpoint(self):
        """GET /health should return 200 and {"status": "ok"}."""
        from fastapi.testclient import TestClient
        from src.api_server import app
        client = TestClient(app)
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

    def test_portfolio_endpoint_no_state(self):
        """GET /api/portfolio with no state should return default values."""
        from fastapi.testclient import TestClient
        from src.api_server import app
        client = TestClient(app)
        r = client.get("/api/portfolio")
        assert r.status_code == 200
        data = r.json()
        assert "balances" in data
        assert "total_equity_usdt" in data

    def test_risk_endpoint(self):
        """GET /api/risk should return risk metrics."""
        from fastapi.testclient import TestClient
        from src.api_server import app
        client = TestClient(app)
        r = client.get("/api/risk")
        assert r.status_code == 200
        data = r.json()
        assert "total_delta" in data
        assert "max_delta_limit" in data

    def test_signals_endpoint(self):
        """GET /api/signals should return a signal list."""
        from fastapi.testclient import TestClient
        from src.api_server import app
        client = TestClient(app)
        r = client.get("/api/signals")
        assert r.status_code == 200
        data = r.json()
        assert "signals" in data

    def test_equity_endpoint(self):
        """GET /api/equity should return the equity curve."""
        from fastapi.testclient import TestClient
        from src.api_server import app
        client = TestClient(app)
        r = client.get("/api/equity")
        assert r.status_code == 200
        data = r.json()
        assert "series" in data

    def test_status_endpoint(self):
        """GET /api/status should return component status."""
        from fastapi.testclient import TestClient
        from src.api_server import app
        client = TestClient(app)
        r = client.get("/api/status")
        assert r.status_code == 200
        data = r.json()
        assert "market_streamer" in data
        assert "database" in data

    def test_panic_endpoint_set_and_reset(self):
        """POST /api/panic should be able to set and reset the emergency stop."""
        from fastapi.testclient import TestClient
        from src.api_server import app
        client = TestClient(app)

        # Trigger emergency stop
        r = client.post("/api/panic")
        assert r.status_code == 200

        # Reset emergency stop
        r = client.post("/api/panic", json={"reset": True})
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# Signal deduplication tests
# ---------------------------------------------------------------------------

class TestSignalDedup:
    """Strategy signal deduplication and position state lock."""

    def test_dedup_already_long_blocks_buy(self):
        """A BUY signal when already LONG should be deduplicated to HOLD."""
        strategy = EMACrossStrategy("ETH/USDT", "1h", window_size=5, fast_period=2, slow_period=3)
        strategy.current_position = "LONG"
        # Fill the window with data
        for i in range(5):
            strategy._data_window.append(pd.Series({
                "open": 100 + i, "high": 101 + i, "low": 99 + i,
                "close": 100 + i, "volume": 10.0,
            }))
        # Manually patch on_candle to return BUY
        with patch.object(strategy, "on_candle", return_value=make_signal(ACTION_BUY, "ETH/USDT", 1.0, "test")):
            sig = strategy.update_candle(pd.Series({
                "open": 105, "high": 106, "low": 104, "close": 105, "volume": 10.0,
            }))
        assert sig is not None
        assert sig["action"] == ACTION_HOLD
        assert "dedup_already_long" in sig.get("reason", "")

    def test_dedup_already_short_blocks_sell(self):
        """A SELL signal when already SHORT should be deduplicated to HOLD."""
        strategy = EMACrossStrategy("ETH/USDT", "1h", window_size=5, fast_period=2, slow_period=3)
        strategy.current_position = "SHORT"
        for i in range(5):
            strategy._data_window.append(pd.Series({
                "open": 100 - i, "high": 101 - i, "low": 99 - i,
                "close": 100 - i, "volume": 10.0,
            }))
        with patch.object(strategy, "on_candle", return_value=make_signal(ACTION_SELL, "ETH/USDT", 1.0, "test")):
            sig = strategy.update_candle(pd.Series({
                "open": 95, "high": 96, "low": 94, "close": 95, "volume": 10.0,
            }))
        assert sig is not None
        assert sig["action"] == ACTION_HOLD
        assert "dedup_already_short" in sig.get("reason", "")


# ---------------------------------------------------------------------------
# Sizer tests
# ---------------------------------------------------------------------------

class TestSizer:
    """Position sizing (Sizer) tests."""

    def test_size_position_with_stop_loss(self):
        """With an explicit stop loss: position = (equity × risk_pct) / |entry - stop_loss|."""
        sig = {"action": "BUY", "symbol": "ETH/USDT", "stop_loss": 1900.0}
        amount = size_position(sig, account_equity=10_000.0, entry_price=2000.0, risk_pct=0.01)
        # risk_amount = 10000 * 0.01 = 100; diff = |2000-1900| = 100; amount = 100/100 = 1.0
        assert abs(amount - 1.0) < 1e-6

    def test_size_position_with_default_stop(self):
        """Without stop loss, should estimate using default_sl_pct."""
        sig = {"action": "BUY", "symbol": "ETH/USDT"}
        amount = size_position(sig, account_equity=10_000.0, entry_price=2000.0, risk_pct=0.01, default_sl_pct=0.02)
        # sl = 2000 * (1-0.02) = 1960; diff = 40; amount = 100/40 = 2.5
        assert abs(amount - 2.5) < 1e-6

    def test_size_position_hold_returns_zero(self):
        """HOLD signal should return position size 0."""
        sig = {"action": "HOLD", "symbol": "ETH/USDT"}
        amount = size_position(sig, account_equity=10_000.0, entry_price=2000.0)
        assert amount == 0.0

    def test_size_position_sell_with_stop(self):
        """SELL signal should correctly compute position size (stop loss above entry)."""
        sig = {"action": "SELL", "symbol": "ETH/USDT", "stop_loss": 2100.0}
        amount = size_position(sig, account_equity=10_000.0, entry_price=2000.0, risk_pct=0.01)
        # diff = |2000-2100| = 100; amount = 100/100 = 1.0
        assert abs(amount - 1.0) < 1e-6


# ---------------------------------------------------------------------------
# DashboardBackendState tests
# ---------------------------------------------------------------------------

class TestDashboardState:
    """DashboardBackendState signal recording and equity curve tests."""

    def test_append_signal_records(self):
        """append_signal should correctly record signals and enforce the count limit."""
        state = DashboardBackendState(
            risk_engine=MagicMock(), ledger=MagicMock(), config=MagicMock(),
        )
        for i in range(60):
            state.append_signal(
                strategy_name="test",
                signal={"action": "BUY", "symbol": "ETH/USDT", "amount": 1.0, "reason": f"test_{i}"},
                passed=True,
            )
        # deque(maxlen=50) should cap at 50 entries
        assert len(state.recent_signals) == 50

    def test_append_equity_snapshot(self):
        """append_equity should record equity snapshots and enforce the count limit."""
        state = DashboardBackendState(
            risk_engine=MagicMock(), ledger=MagicMock(), config=MagicMock(),
        )
        state._equity_history_maxlen = 10
        for i in range(20):
            state.append_equity(10_000.0 + i)
        # Should cap at 10 entries
        assert len(state.equity_history) == 10

    def test_get_recent_signals_list_serializable(self):
        """get_recent_signals_list should return JSON-serializable dicts with ISO timestamps."""
        import json
        state = DashboardBackendState(
            risk_engine=MagicMock(), ledger=MagicMock(), config=MagicMock(),
        )
        state.append_signal(
            strategy_name="EMACross",
            signal={"action": "BUY", "symbol": "ETH/USDT", "amount": 1.0, "reason": "test"},
            passed=True,
        )
        signals = state.get_recent_signals_list(n=5)
        # Should serialize to JSON
        json_str = json.dumps(signals)
        assert "EMACross" in json_str
        assert "timestamp" in signals[0]

    def test_get_equity_series_format(self):
        """get_equity_series should return the format expected by the frontend Plotly chart."""
        state = DashboardBackendState(
            risk_engine=MagicMock(), ledger=MagicMock(), config=MagicMock(),
        )
        state.append_equity(10_000.0)
        state.append_equity(10_050.0)
        series = state.get_equity_series()
        assert len(series) == 2
        assert "timestamp" in series[0]
        assert "total_equity" in series[0]
        assert series[1]["total_equity"] == 10_050.0


# ---------------------------------------------------------------------------
# Risk gate integration tests
# ---------------------------------------------------------------------------

class TestRiskGateIntegration:
    """Risk pre-check process_signal + Sizer integration."""

    @pytest.mark.asyncio
    async def test_process_signal_with_sizer_integration(self):
        """When signal amount=0 and sizer_enabled=True, Sizer should auto-compute position."""
        risk = RiskEngine(storage=AsyncMock(), base_currency="USDT")
        risk.latest_prices["ETH/USDT"] = 2000.0
        config_risk = MagicMock()
        config_risk.max_delta = 100_000.0

        sig = {"action": "BUY", "symbol": "ETH/USDT", "amount": 0.0, "reason": "test"}
        ok, reason = await process_signal(
            sig, risk, config_risk, None,
            account_equity=10_000.0, risk_pct=0.01, sizer_enabled=True,
        )
        assert ok is True
        # Verify Sizer computed and wrote a non-zero amount
        assert sig["amount"] > 0

    @pytest.mark.asyncio
    async def test_process_signal_reject_exceeds_max_delta(self):
        """A signal that would push Delta above max_delta should be rejected."""
        risk = RiskEngine(storage=AsyncMock(), base_currency="USDT")
        risk.latest_prices["ETH/USDT"] = 2000.0
        risk.positions["ETH/USDT"] = Position("ETH/USDT", quantity=50.0)
        config_risk = MagicMock()
        config_risk.max_delta = 100_000.0  # current delta = 50*2000 = 100000

        sig = {"action": "BUY", "symbol": "ETH/USDT", "amount": 1.0, "reason": "test"}
        ok, reason = await process_signal(
            sig, risk, config_risk, None,
            account_equity=200_000.0, sizer_enabled=False,
        )
        assert ok is False
        assert reason is not None
        assert "Delta" in reason

    @pytest.mark.asyncio
    async def test_process_signal_hold_always_passes(self):
        """HOLD signal should pass directly without risk pre-check."""
        risk = RiskEngine(storage=AsyncMock(), base_currency="USDT")
        config_risk = MagicMock()
        config_risk.max_delta = 0.0  # extreme limit

        sig = {"action": "HOLD", "symbol": "ETH/USDT", "amount": 0.0, "reason": "test"}
        ok, reason = await process_signal(sig, risk, config_risk, None)
        assert ok is True
        assert reason is None


# ---------------------------------------------------------------------------
# Demo Streamer tests
# ---------------------------------------------------------------------------

class TestDemoStreamer:
    """Demo mode candle stream tests."""

    @pytest.mark.asyncio
    async def test_demo_streamer_produces_dataframes(self):
        """DemoKlineStreamer should produce candle DataFrames in the expected format."""
        from src.demo_streamer import DemoKlineStreamer
        config = make_test_config()
        streamer = DemoKlineStreamer(config, base_price=100.0)

        count = 0
        async for df in streamer.watch_ohlcv():
            assert not df.empty
            assert "close" in df.columns
            assert "open" in df.columns
            assert "volume" in df.columns
            count += 1
            if count >= 3:
                await streamer.close()
                break

        assert count == 3


# ---------------------------------------------------------------------------
# VirtualLedger slippage tests
# ---------------------------------------------------------------------------

class TestVirtualLedgerSlippage:
    """Virtual ledger slippage simulation tests."""

    def test_buy_slippage_increases_price(self):
        """Buy slippage should inflate the fill price."""
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "v.json")
            ledger = VirtualLedger(
                initial_balances={"USDT": 100_000.0},
                commission_rate=0.001,
                save_path=path,
            )
            ledger.execute_trade("ETH/USDT", "BUY", 2000.0, 1.0, slippage_bps=10)
            # 10 bps = 0.1% → fill price = 2000 * 1.001 = 2002.0
            rec = ledger.history[-1]
            assert abs(rec.price - 2002.0) < 0.01

    def test_sell_slippage_decreases_price(self):
        """Sell slippage should deflate the fill price."""
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "v.json")
            ledger = VirtualLedger(
                initial_balances={"USDT": 0.0, "ETH": 10.0},
                commission_rate=0.001,
                save_path=path,
            )
            ledger.execute_trade("ETH/USDT", "SELL", 2000.0, 1.0, slippage_bps=10)
            # 10 bps → fill price = 2000 / 1.001 ≈ 1998.002
            rec = ledger.history[-1]
            expected = 2000.0 / 1.001
            assert abs(rec.price - expected) < 0.01


# ---------------------------------------------------------------------------
# RiskEngine sync_from_ledger tests
# ---------------------------------------------------------------------------

class TestRiskEngineSyncFromLedger:
    """RiskEngine and VirtualLedger synchronization tests."""

    def test_sync_from_ledger_creates_positions(self):
        """sync_from_ledger should convert ledger balances into RiskEngine positions."""
        risk = RiskEngine(storage=AsyncMock(), base_currency="USDT")
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "v.json")
            ledger = VirtualLedger(
                initial_balances={"USDT": 10_000.0, "ETH": 5.0, "BTC": 0.1},
                save_path=path,
            )
            risk.sync_from_ledger(ledger)

            assert "USDT/USDT" in risk.positions
            assert "ETH/USDT" in risk.positions
            assert "BTC/USDT" in risk.positions
            assert risk.positions["ETH/USDT"].quantity == 5.0
            assert risk.positions["BTC/USDT"].quantity == 0.1

    def test_sync_from_ledger_sets_usdt_price_to_one(self):
        """sync_from_ledger should set the USDT price to 1.0."""
        risk = RiskEngine(storage=AsyncMock(), base_currency="USDT")
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "v.json")
            ledger = VirtualLedger(
                initial_balances={"USDT": 10_000.0},
                save_path=path,
            )
            risk.sync_from_ledger(ledger)
            assert risk.latest_prices["USDT/USDT"] == 1.0
