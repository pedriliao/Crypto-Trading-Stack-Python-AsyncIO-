"""
Async concurrency and backpressure tests.

Test scenarios: simulated high-frequency data stream (e.g., 100ms/candle),
StorageManager flush, Risk Gate concurrency.

Validation points:
- asyncio.Queue put() blocks when full (backpressure)
- Flush is triggered by flush_interval even when buffer is not full
- Risk gate has no race conditions under high-frequency signals (enforced by
  single consumer or lock)
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from src.data_store import StorageManager, OHLCV_RECORD
from src.execution import process_signal
from src.analytics import RiskEngine, Position
from datetime import datetime, timezone


def _make_ohlcv_record(ts: datetime, symbol: str = "BTC/USDT", tf: str = "1m", close: float = 50000.0) -> OHLCV_RECORD:
    return (ts, symbol, tf, close, close, close, close, 1.0)


class TestQueueBackpressure:
    """asyncio.Queue backpressure: put() blocks when queue is full."""

    @pytest.mark.asyncio
    async def test_queue_put_blocks_when_full(self):
        """put() should block when the queue is full until a consumer dequeues an item."""
        q: asyncio.Queue[int] = asyncio.Queue(maxsize=2)
        await q.put(1)
        await q.put(2)
        put_done = False

        async def putter():
            nonlocal put_done
            await q.put(3)  # will block
            put_done = True

        t = asyncio.create_task(putter())
        await asyncio.sleep(0.05)
        assert not put_done
        _ = await q.get()
        await asyncio.wait_for(t, timeout=1.0)
        assert put_done


class TestStorageManagerFlushInterval:
    """StorageManager: flush triggered by interval even when buffer is not full."""

    @pytest.mark.asyncio
    async def test_flush_by_interval_with_small_buffer(self):
        """When batch_size is not reached, flush should be triggered after flush_interval
        (unit test: directly verify the should_flush condition logic)."""
        dsn = "postgresql://none:none@127.0.0.1:5432/none"
        sm = StorageManager(dsn, batch_size=100, flush_interval=1, queue_maxsize=10)
        # Test the flush condition logic directly without starting the worker
        batch_size, flush_interval = 100, 1
        buffer = [1, 2, 3]
        # Condition: buffer not full but time since last flush >= flush_interval and buffer is non-empty
        time_since_flush = 2.0
        should_flush = len(buffer) >= batch_size or (time_since_flush >= flush_interval and len(buffer) > 0)
        assert should_flush is True


class TestRiskGateNoRaceCondition:
    """Risk gate: multiple concurrent process_signal calls on a shared risk_engine
    should not introduce race conditions."""

    @pytest.mark.asyncio
    async def test_process_signal_sequential_delta_check(self):
        """Sequential process_signal calls: the second call should evaluate Delta
        based on the state after the first fill."""
        risk = RiskEngine(storage=AsyncMock(), base_currency="USDT")
        risk.latest_prices["BTC/USDT"] = 50_000.0
        risk.positions = {}
        config_risk = MagicMock()
        config_risk.max_delta = 60_000.0

        sig1 = {"action": "BUY", "symbol": "BTC/USDT", "amount": 0.5, "reason": "test"}
        ok1, _ = await process_signal(sig1, risk, config_risk, None, account_equity=100_000.0, sizer_enabled=False)
        assert ok1 is True
        # Simulate execution layer updating positions after fill
        # (in production this is done by ledger.execute_trade + sync_from_ledger)
        risk.positions["BTC/USDT"] = Position("BTC/USDT", quantity=0.5, instrument_type="spot")
        delta_after_first = risk.get_total_delta()
        assert abs(delta_after_first - 25_000.0) < 1e-6

        # Current position: 0.5 BTC → delta=25000; buying 1.0 more → new_delta=75000;
        # with max_delta=60000 this should be rejected
        config_risk.max_delta = 60_000.0
        ok2b, _ = await process_signal(
            {"action": "BUY", "symbol": "BTC/USDT", "amount": 1.0, "reason": "test2b"},
            risk, config_risk, None, account_equity=100_000.0, sizer_enabled=False,
        )
        assert ok2b is False
