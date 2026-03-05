#!/usr/bin/env python3
"""
System Startup Orchestrator.

Executes the five phases described in the "System Startup Sequence" diagram in strict order:

  ┌───────────────┐    ┌──────────────────┐    ┌──────────────┐    ┌──────────────────┐    ┌───────────┐
  │ Docker Compose │ →  │ TimescaleDB Ready │ →  │  Gap-fill    │ →  │ Strategy Warm-up │ →  │  System   │
  │     Up         │    │ asyncpg pool      │    │ UPSERT idem. │    │  hot-start       │    │  LIVE     │
  └───────────────┘    └──────────────────┘    └──────────────┘    └──────────────────┘    └───────────┘

Critical code path:
  docker-compose up → asyncpg.create_pool() → gap_fill() → warm_up_strategy()
  → asyncio.gather(listeners..., processor, risk_monitor)

Usage (from the project root):
    # Full mode (requires Docker + TimescaleDB + network):
    .venv/bin/python scripts/startup_orchestrator.py

    # Demo mode (synthetic candles — no network or DB required):
    .venv/bin/python scripts/startup_orchestrator.py --demo

    # Skip Docker (DB already running):
    .venv/bin/python scripts/startup_orchestrator.py --skip-docker
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("startup_orchestrator")


# ==========================================================================
# Phase 0: Docker Compose Up — start TimescaleDB → Backend Engine → Frontend
# ==========================================================================

def stage_0_docker_compose_up(skip: bool = False) -> bool:
    """
    Phase 0: Container orchestration.

    Runs docker-compose up -d to start the TimescaleDB container (and any
    subsequent frontend containers). If skip=True, this step is bypassed
    (e.g., when the DB is already running).

    Returns:
        True if successfully started or skipped, False on failure.
    """
    if skip:
        logger.info("[Phase 0] Skipping Docker Compose (--skip-docker)")
        return True

    logger.info("[Phase 0] Starting Docker Compose ...")
    compose_file = ROOT / "docker-compose.yml"
    if not compose_file.exists():
        logger.warning("[Phase 0] docker-compose.yml not found — skipping container startup")
        return False

    try:
        result = subprocess.run(
            ["docker-compose", "up", "-d"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode == 0:
            logger.info("[Phase 0] Docker Compose started successfully")
            return True
        else:
            logger.error("[Phase 0] Docker Compose failed: %s", result.stderr)
            return False
    except FileNotFoundError:
        logger.warning("[Phase 0] docker-compose command not found — please install Docker Desktop")
        return False
    except subprocess.TimeoutExpired:
        logger.error("[Phase 0] Docker Compose timed out (120s)")
        return False


# ==========================================================================
# Phase 1: TimescaleDB Ready — pg_isready → Hypertable init → asyncpg pool
# ==========================================================================

async def stage_1_timescaledb_ready(
    dsn: str,
    *,
    max_wait_seconds: int = 60,
    init_sql_path: Path | None = None,
) -> Any:
    """
    Phase 1: Wait for TimescaleDB to be ready and create the asyncpg connection pool.

    Steps:
    1. Poll pg_isready in a loop (up to max_wait_seconds)
    2. If init_sql_path exists, run the SQL initializer (CREATE TABLE, Hypertable, indexes, etc.)
    3. Create asyncpg connection pool (min_size=1, max_size=4)

    Args:
        dsn: PostgreSQL/TimescaleDB connection string.
        max_wait_seconds: Maximum seconds to wait for DB readiness.
        init_sql_path: Optional path to the SQL init script (e.g., scripts/init.sql).

    Returns:
        A started StorageManager instance (connection pool ready), or None on failure.
    """
    from src.data_store import StorageManager

    logger.info("[Phase 1] Waiting for TimescaleDB (DSN: %s...)", dsn[:40])

    # Step 1.1: Wait for pg_isready
    start_time = time.time()
    while time.time() - start_time < max_wait_seconds:
        try:
            result = subprocess.run(
                ["pg_isready", "-d", dsn],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                logger.info("[Phase 1] pg_isready passed — TimescaleDB is ready")
                break
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        logger.debug("[Phase 1] Waiting for DB ... (elapsed %.0fs)", time.time() - start_time)
        await asyncio.sleep(2)
    else:
        logger.warning("[Phase 1] pg_isready timed out (%ds) — attempting direct connection ...", max_wait_seconds)

    # Step 1.2: Run SQL initializer (CREATE TABLE, Hypertable, UNIQUE CONSTRAINT, etc.)
    if init_sql_path and init_sql_path.exists():
        try:
            import asyncpg
            conn = await asyncpg.connect(dsn)
            sql = init_sql_path.read_text(encoding="utf-8")
            # Execute statements one at a time (split by semicolon, skip blank lines and comments)
            for statement in sql.split(";"):
                stmt = statement.strip()
                if stmt and not stmt.startswith("--"):
                    try:
                        await conn.execute(stmt)
                    except Exception as e:
                        # Duplicate Hypertable or UNIQUE CONSTRAINT creation errors can be ignored
                        logger.debug("[Phase 1] SQL statement note (ignorable): %s", e)
            await conn.close()
            logger.info("[Phase 1] init.sql executed (Hypertable, indexes ready)")
        except Exception as e:
            logger.warning("[Phase 1] init.sql execution failed: %s", e)

    # Step 1.3: Create asyncpg connection pool
    try:
        storage = StorageManager(dsn, batch_size=100, flush_interval=5, queue_maxsize=1000)
        await storage.start()
        logger.info("[Phase 1] asyncpg connection pool established (min=1, max=4), background worker started")
        return storage
    except Exception as e:
        logger.error("[Phase 1] Failed to create connection pool: %s", e)
        return None


# ==========================================================================
# Phase 2: Gap-fill — compare DB timestamps against live feed, fill gaps via REST
# ==========================================================================

async def stage_2_gap_fill(
    storage: Any,
    config: Any,
) -> int:
    """
    Phase 2: Disconnection gap-fill.

    Compares the last DB timestamp to the current time, fetches missing candles
    via REST API, and writes them via idempotent UPSERT (ON CONFLICT DO UPDATE).

    Args:
        storage: A started StorageManager instance.
        config: AppConfig containing market_data.symbol / timeframe.

    Returns:
        Number of candles filled; 0 if no fill needed or storage is None.
    """
    if storage is None:
        logger.info("[Phase 2] No storage manager — skipping gap-fill")
        return 0

    symbol = config.market_data.symbol
    timeframe = config.market_data.timeframe

    logger.info("[Phase 2] Starting gap-fill: %s %s", symbol, timeframe)

    # Step 2.1: Query the last timestamp in the DB
    last_ts = await storage.get_last_timestamp(symbol, timeframe)
    if last_ts is None:
        logger.info("[Phase 2] No historical data in DB (first run) — skipping gap-fill")
        return 0

    logger.info("[Phase 2] DB last timestamp: %s", last_ts)

    # Step 2.2: Fetch missing candles via REST API (ccxt)
    try:
        from src.data_fetcher import MarketDataClient
        from src.data_store import dataframe_to_records
        client = MarketDataClient(config)

        since_ms = int(last_ts.timestamp() * 1000) + 1
        fill_df = client.fetch_ohlcv(symbol=symbol, timeframe=timeframe, since=since_ms)

        if fill_df.empty:
            logger.info("[Phase 2] No gap to fill — DB is up to date")
            return 0

        # Step 2.3: Idempotent UPSERT write (ON CONFLICT DO UPDATE)
        records = dataframe_to_records(fill_df, symbol, timeframe)
        await storage.push_records(records)
        logger.info("[Phase 2] Gap-fill complete: %d candles written (idempotent UPSERT)", len(records))
        return len(records)

    except Exception as e:
        logger.warning("[Phase 2] Gap-fill failed (system will continue): %s", e)
        return 0


# ==========================================================================
# Phase 3: Strategy Warm-up — preload historical candles from DB to fill deque window
# ==========================================================================

async def stage_3_strategy_warm_up(
    storage: Any,
    strategies: list,
) -> int:
    """
    Phase 3: Strategy hot-start (warm-up).

    Preloads historical candles from the DB to fill each strategy's deque window
    (data_window), eliminating the cold-start blind spot — strategies can emit
    their first signal immediately after restart without waiting for N live candles.

    Args:
        storage: A StorageManager (or any object with fetch_ohlcv_dataframe).
        strategies: List of strategy instances, each requiring a warm_up(storage) method.

    Returns:
        Number of strategies successfully warmed up.
    """
    logger.info("[Phase 3] Starting strategy warm-up: %d strategies", len(strategies))
    warmed = 0

    for strategy in strategies:
        name = getattr(strategy, "name", "unknown")
        symbol = getattr(strategy, "symbol", "?")
        timeframe = getattr(strategy, "timeframe", "?")

        if not hasattr(strategy, "warm_up"):
            logger.warning("[Phase 3] Strategy %s has no warm_up method — skipping", name)
            continue

        try:
            ok = await strategy.warm_up(storage)
            if ok:
                window_len = len(getattr(strategy, "data_window", []))
                logger.info(
                    "[Phase 3] Strategy %s (%s %s) warmed up — window filled with %d candles",
                    name, symbol, timeframe, window_len,
                )
                warmed += 1
            else:
                logger.warning("[Phase 3] Strategy %s: no warm-up data (will cold-start)", name)
        except Exception as e:
            logger.warning("[Phase 3] Strategy %s warm-up error (will cold-start): %s", name, e)

    logger.info("[Phase 3] Warm-up complete: %d/%d strategies successful", warmed, len(strategies))
    return warmed


# ==========================================================================
# Phase 4: System Ready — AsyncIO event loop, WebSocket listeners, FastAPI up
# ==========================================================================

async def stage_4_system_ready(
    config: Any,
    storage: Any,
    streamer: Any,
    risk_engine: Any,
    ledger: Any,
    strategies: list,
    *,
    enable_api: bool = True,
    api_host: str = "0.0.0.0",
    api_port: int = 8000,
) -> None:
    """
    Phase 4: System ready — launch the AsyncIO event loop.

    Concurrently runs via asyncio.gather:
    - listeners: WebSocket candle ingestion (MarketStreamer)
    - processor: strategy signal processing + virtual fill
    - risk_monitor: heartbeat detection + daily report

    If enable_api=True, also starts FastAPI (uvicorn) in-process for dashboard connectivity.

    Args:
        config: AppConfig.
        storage: StorageManager (or None for no DB writes).
        streamer: MarketStreamer or DemoKlineStreamer.
        risk_engine: RiskEngine.
        ledger: VirtualLedger.
        strategies: List of strategy instances.
        enable_api: Whether to start the FastAPI service.
        api_host: API listening host.
        api_port: API listening port.
    """
    from src.sandbox import TradingSandbox
    from src.dashboard_state import DashboardBackendState

    logger.info("[Phase 4] System ready — initializing event loop ...")

    # Build DashboardBackendState (read by the API for real-time status)
    state = DashboardBackendState(
        risk_engine=risk_engine,
        ledger=ledger,
        config=config,
    )

    # Build the sandbox orchestrator
    sandbox = TradingSandbox(
        config=config,
        storage=storage,
        streamer=streamer,
        risk_engine=risk_engine,
        ledger=ledger,
        dashboard_state=state,
    )

    # Register strategies (Phase 3 already completed warm-up)
    for s in strategies:
        sandbox.strategies.append(s)

    # Sync initial positions
    risk_engine.sync_from_ledger(ledger)
    state.risk_engine_armed = True
    if storage is not None:
        state.db_active = True

    logger.info("[Phase 4] asyncio.gather launching: WebSocket listeners + strategy processor + risk monitor")

    if enable_api:
        # Mount FastAPI in the same process
        import uvicorn
        from src.api_server import app, mount_state
        mount_state(state)

        sandbox_task = asyncio.create_task(sandbox.run())
        server = uvicorn.Server(uvicorn.Config(app, host=api_host, port=api_port))

        try:
            logger.info(
                "[Phase 4] ✅ System LIVE! API: http://%s:%d  —  Ctrl+C to exit safely",
                api_host, api_port,
            )
            await server.serve()
        finally:
            sandbox_task.cancel()
            try:
                await sandbox_task
            except asyncio.CancelledError:
                pass
    else:
        logger.info("[Phase 4] ✅ System LIVE! (no-API mode)")
        await sandbox.run()


# ==========================================================================
# Main entry point: execute the five phases in sequence
# ==========================================================================

async def run_startup_sequence(
    *,
    skip_docker: bool = False,
    demo_mode: bool = False,
    enable_api: bool = True,
) -> None:
    """
    Execute the five startup phases in the order shown in the diagram.

    Flow:
    docker-compose up → asyncpg.create_pool() → gap_fill()
    → warm_up_strategy() → asyncio.gather(listeners..., processor, risk_monitor)
    """
    from src.config import load_config
    from src.analytics import RiskEngine
    from src.paper_trading import VirtualLedger
    from src.strategies.ema_cross import EMACrossStrategy

    logger.info("=" * 60)
    logger.info("  System Startup Sequence — BEGIN")
    logger.info("=" * 60)

    # Load configuration
    try:
        config = load_config()
    except FileNotFoundError as e:
        logger.error("Configuration file not found: %s", e)
        sys.exit(1)

    dsn = config.storage.timescale_dsn
    symbol = config.market_data.symbol
    timeframe = config.market_data.timeframe

    # ---- Phase 0: Docker Compose Up ----
    if dsn:
        stage_0_docker_compose_up(skip=skip_docker)
    else:
        logger.info("[Phase 0] No timescale_dsn configured — skipping Docker startup")

    # ---- Phase 1: TimescaleDB Ready ----
    storage = None
    if dsn:
        init_sql = ROOT / "scripts" / "init.sql"
        storage = await stage_1_timescaledb_ready(
            dsn,
            init_sql_path=init_sql if init_sql.exists() else None,
        )
    else:
        logger.info("[Phase 1] No DSN — running in memory-only mode (no DB writes, cold-start strategies)")
        # No DB: use a mock storage so strategies can cold-start
        from unittest.mock import AsyncMock
        import pandas as pd
        storage_mock = AsyncMock()
        async def _empty_fetch(symbol="", timeframe="", limit=100):
            return pd.DataFrame()
        storage_mock.fetch_ohlcv_dataframe = _empty_fetch
        storage = storage_mock

    # ---- Phase 2: Gap-fill ----
    if dsn and storage and not isinstance(storage, type(AsyncMock())):
        await stage_2_gap_fill(storage, config)
    else:
        logger.info("[Phase 2] Skipping gap-fill (no DB connection)")

    # ---- Phase 3: Strategy Warm-up ----
    strategy = EMACrossStrategy(
        symbol=symbol,
        timeframe=timeframe,
        window_size=100,
        fast_period=12,
        slow_period=26,
    )
    strategies = [strategy]
    await stage_3_strategy_warm_up(storage, strategies)

    # ---- Phase 4: System Ready ----
    # Market data stream: synthetic candles in demo mode, WebSocket in live mode
    if demo_mode:
        from src.demo_streamer import DemoKlineStreamer
        streamer = DemoKlineStreamer(config)
        logger.info("[Phase 4] Demo mode: synthetic candle stream")
    else:
        from src.data_fetcher import MarketStreamer
        streamer = MarketStreamer(config)
        logger.info("[Phase 4] Live mode: WebSocket candle stream")

    risk_engine = RiskEngine(storage=storage, base_currency="USDT")
    ledger = VirtualLedger(
        initial_balances=None,
        commission_rate=config.paper.commission_rate,
        save_path=config.paper.v_account_path,
        initial_cash=config.paper.initial_cash,
    )

    try:
        await stage_4_system_ready(
            config=config,
            storage=storage if dsn else None,
            streamer=streamer,
            risk_engine=risk_engine,
            ledger=ledger,
            strategies=strategies,
            enable_api=enable_api,
        )
    finally:
        # Graceful shutdown: close market data stream
        try:
            await streamer.close()
        except Exception:
            pass
        # Close storage manager
        if dsn and storage and hasattr(storage, "stop"):
            try:
                await storage.stop()
            except Exception:
                pass
        logger.info("System shut down cleanly.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Quantitative trading system startup orchestrator")
    parser.add_argument("--demo", action="store_true", help="Demo mode (synthetic candles)")
    parser.add_argument("--skip-docker", action="store_true", help="Skip Docker startup")
    parser.add_argument("--no-api", action="store_true", help="Do not start the FastAPI service")
    args = parser.parse_args()

    demo = args.demo or os.environ.get("DEMO_MODE", "").strip() in ("1", "true", "yes")

    asyncio.run(run_startup_sequence(
        skip_docker=args.skip_docker,
        demo_mode=demo,
        enable_api=not args.no_api,
    ))


if __name__ == "__main__":
    main()
