#!/usr/bin/env python3
"""
Backend with sandbox: runs TradingSandbox (market data + strategy + virtual fills)
and FastAPI in a single process. The frontend polls the API for real-time risk,
ledger, signals, and equity curve data.

Usage (from the project root):
    .venv/bin/python scripts/run_backend_with_sandbox.py
Demo mode (no WebSocket or proxy needed — first trade visible in ~2–3 minutes):
    python scripts/run_backend_with_sandbox.py --demo
or: DEMO_MODE=1 python scripts/run_backend_with_sandbox.py

Then open a second terminal and start the frontend:
    streamlit run src/dashboard.py
To exit safely, press Ctrl+C in this terminal — it will stop the API first,
then cancel the sandbox and close the market data connection.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def _is_demo_mode() -> bool:
    return os.environ.get("DEMO_MODE", "").strip() in ("1", "true", "yes")


def _make_storage_mock():
    """Return empty query results when TimescaleDB is unavailable; strategies cold-start."""
    import pandas as pd
    m = AsyncMock()
    async def _fetch(symbol: str = "", timeframe: str = "", limit: int = 100):
        return pd.DataFrame()
    m.fetch_ohlcv_dataframe = _fetch
    return m


async def main() -> None:
    from src.config import load_config
    from src.api_server import app, mount_state
    from src.dashboard_state import DashboardBackendState
    from src.paper_trading import VirtualLedger
    from src.analytics import RiskEngine
    from src.sandbox import TradingSandbox
    from src.data_fetcher import MarketStreamer
    from src.strategies.ema_cross import EMACrossStrategy
    import uvicorn

    try:
        config = load_config()
    except FileNotFoundError as e:
        logger.error("Config not found — copy config/settings_example.toml to config/settings.toml: %s", e)
        sys.exit(1)

    # Storage: swap for a real StorageManager when TimescaleDB is available;
    # using a mock here allows the system to run without a DB.
    storage = _make_storage_mock()

    # Demo mode: replace WebSocket with a synthetic candle stream —
    # first trade visible in ~2–3 minutes, no proxy or network required.
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="Demo mode: synthetic candles for quick validation")
    args, _ = parser.parse_known_args()
    if args.demo or _is_demo_mode():
        from src.demo_streamer import DemoKlineStreamer
        streamer = DemoKlineStreamer(config)
        logger.info("Demo mode enabled (synthetic candles) — first trade visible in ~2–3 minutes")
    else:
        streamer = MarketStreamer(config)
    risk_engine = RiskEngine(storage=storage, base_currency="USDT")
    ledger = VirtualLedger(
        initial_balances=None,
        commission_rate=config.paper.commission_rate,
        save_path=config.paper.v_account_path,
        initial_cash=config.paper.initial_cash,
    )
    state = DashboardBackendState(risk_engine=risk_engine, ledger=ledger, config=config)

    sandbox = TradingSandbox(
        config=config,
        storage=storage,
        streamer=streamer,
        risk_engine=risk_engine,
        ledger=ledger,
        dashboard_state=state,
    )

    symbol = config.market_data.symbol
    timeframe = config.market_data.timeframe
    # Production parameters: fast=12, slow=26, window_size=100
    strategy = EMACrossStrategy(
        symbol=symbol, timeframe=timeframe, window_size=100,
        fast_period=12, slow_period=26,
    )
    await sandbox.add_strategy(strategy)

    mount_state(state)

    sandbox_task = asyncio.create_task(sandbox.run())
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=8000))

    try:
        logger.info("Backend (sandbox + API) started — API: http://0.0.0.0:8000  —  Ctrl+C to exit safely.")
        await server.serve()
    finally:
        sandbox_task.cancel()
        try:
            await sandbox_task
        except asyncio.CancelledError:
            pass
        try:
            await streamer.close()
        except Exception as e:
            logger.debug("Ignored error while closing market data connection: %s", e)
        logger.info("Sandbox and market data connection closed.")


if __name__ == "__main__":
    asyncio.run(main())
