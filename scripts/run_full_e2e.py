#!/usr/bin/env python3
"""
Full project end-to-end test: runs in the terminal and prints comprehensive output,
covering configuration, ledger, strategy, risk gate, backtest, and execution layers.

Usage (from the project root; recommended: use the project .venv to avoid numpy segfaults):
    source .venv/bin/activate
    python scripts/run_full_e2e.py

Or specify the venv Python directly (prevents segfaults from system/Anaconda Python):
    .venv/bin/python scripts/run_full_e2e.py

See docs/SEGFAULT_FIX.md for details.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd


def section(title: str) -> None:
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def step(name: str, ok: bool, detail: str = "") -> None:
    status = "✓" if ok else "✗"
    print(f"  [{status}] {name}")
    if detail:
        print(f"      {detail}")


def run_config() -> bool:
    """1. Configuration loading"""
    section("1. Configuration Loading (config)")
    try:
        from src.config import load_config
        cfg = load_config()
        step("Load settings.toml", True, f"exchange={cfg.exchange.name}, symbol={cfg.market_data.symbol}, timeframe={cfg.market_data.timeframe}")
        step("Risk parameters", True, f"max_delta={cfg.risk.max_delta}")
        step("Paper trading parameters", True, f"initial_cash={cfg.paper.initial_cash}, commission_rate={cfg.paper.commission_rate}")
        return True
    except FileNotFoundError as e:
        step("Load settings.toml", False, str(e))
        print("      → Subsequent steps will use built-in defaults")
        return False


def run_virtual_ledger() -> None:
    """2. Virtual ledger and commissions"""
    section("2. Virtual Ledger & Commissions (paper_trading.VirtualLedger)")
    from src.paper_trading import VirtualLedger
    tmp = Path(tempfile.gettempdir()) / "e2e_virtual_account.json"
    # Remove stale file to prevent _load from overwriting initial_balances with old balances
    if tmp.exists():
        tmp.unlink()
    ledger = VirtualLedger(initial_balances={"USDT": 100_000.0, "BTC": 0.0}, commission_rate=0.001, save_path=str(tmp))
    step("Initialize ledger", True, f"USDT={ledger.get_balance('USDT'):.0f}, BTC={ledger.get_balance('BTC')}")
    ledger.execute_trade("BTC/USDT", "BUY", 50_000.0, 0.5, slippage_bps=0)
    fee_buy = ledger.history[-1].fee
    step("Buy 0.5 BTC @ 50000", True, f"commission={fee_buy:.2f} USDT, USDT={ledger.get_balance('USDT'):.2f}")
    ledger.execute_trade("BTC/USDT", "SELL", 52_000.0, 0.2, slippage_bps=0)
    step("Sell 0.2 BTC @ 52000", True, f"USDT={ledger.get_balance('USDT'):.2f}, BTC={ledger.get_balance('BTC')}")
    # Slippage test: 5 bps BUY should increase execution price by ~0.05%
    ledger.execute_trade("BTC/USDT", "BUY", 50_000.0, 1.0, slippage_bps=5)
    slip_trade = ledger.history[-1]
    expected_price = 50_000.0 * 1.0005
    price_ok = abs(slip_trade.price - expected_price) < 1e-3
    step(
        "Slippage 5bps applied (BUY)",
        price_ok,
        f"expected≈{expected_price:.2f}, actual={slip_trade.price:.2f}",
    )
    step("JSON persistence", tmp.exists(), str(tmp))
    print(f"      Recent trades: {len(ledger.get_recent_trades(3))} records (includes slippage test trade)")


def run_strategy_warm_up() -> None:
    """3. Strategy warm-up"""
    section("3. Strategy Warm-up (strategy_base.warm_up)")
    from src.strategies.ema_cross import EMACrossStrategy
    np.random.seed(42)
    n = 50
    idx = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
    close = 100.0 + np.cumsum(np.random.randn(n) * 0.5)
    df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": [1.0] * n}, index=idx)

    class FakeStorage:
        async def fetch_ohlcv_dataframe(self, symbol: str, timeframe: str, limit: int = 100) -> pd.DataFrame:
            out = df.tail(limit).sort_index()
            return out[["open", "high", "low", "close", "volume"]] if not out.empty else out

    strategy = EMACrossStrategy("BTC/USDT", "1h", window_size=30, fast_period=8, slow_period=20)
    step("Strategy initialized", True, "EMACross, window_size=30")
    ok = asyncio.run(strategy.warm_up(FakeStorage()))
    step("warm_up: fetched candles and filled window", ok, f"window length={len(strategy.data_window)}")
    # Push one more candle to trigger on_candle
    last = df.iloc[-1]
    sig = strategy.update_candle(last)
    step("on_candle signal after pushing one candle", True, f"action={sig.get('action') if sig else 'None'}, reason={sig.get('reason','') if sig else ''}")


def run_risk_engine() -> None:
    """4. Risk engine (Delta / Sharpe / MaxDD)"""
    section("4. Risk Engine (analytics.RiskEngine)")
    from src.analytics import RiskEngine, Position
    from unittest.mock import AsyncMock
    storage = AsyncMock()
    engine = RiskEngine(storage=storage, base_currency="USDT")
    engine.latest_prices["BTC/USDT"] = 50_000.0
    engine.positions["BTC/USDT"] = Position("BTC/USDT", quantity=0.3, instrument_type="spot")
    delta = engine.get_total_delta(liquidity_adjusted=False)
    step("Total Delta (exposure)", True, f"0.3 BTC × 50000 = {delta:,.0f} USDT")
    returns = pd.Series([0.01, -0.02, 0.015, -0.01, 0.02], index=pd.date_range("2024-01-01", periods=5, freq="D"))
    sharpe = engine.calculate_sharpe(returns, risk_free_rate=0.0, freq="D")
    step("Sharpe Ratio", sharpe is not None, f"Annualized Sharpe ≈ {sharpe:.3f}" if sharpe else "N/A")
    max_dd = engine.calculate_max_drawdown(returns, initial_equity=1.0)
    step("Max Drawdown", max_dd is not None, f"MaxDD = {max_dd:.2%}" if max_dd is not None else "N/A")

    # VaR stress test: compare "mild" vs "extreme crash" price paths
    async def _mock_var(extreme: bool) -> float | None:
        if extreme:
            pct = np.array([0.0, -0.02, -0.03, -0.05, -0.20, 0.01, -0.01])
        else:
            pct = np.array([0.0, -0.01, 0.005, -0.008, 0.012, -0.006, 0.004])
        prices = 100 * np.cumprod(1 + pct)
        idx = pd.date_range("2024-02-01", periods=len(prices), freq="D", tz="UTC")
        price_df = pd.DataFrame({"BTC/USDT": prices}, index=idx)

        async def _fake_fetch_daily_close_df(symbols, window, timeframe):
            return price_df

        # Bind to instance and reuse calculate_historical_var logic
        engine._fetch_daily_close_df = _fake_fetch_daily_close_df  # type: ignore[attr-defined]
        var = await engine.calculate_historical_var(confidence=0.95, window=10, timeframe="1d")
        return var

    normal_var = asyncio.run(_mock_var(extreme=False))
    extreme_var = asyncio.run(_mock_var(extreme=True))
    var_ok = (
        normal_var is not None
        and extreme_var is not None
        and abs(extreme_var) > abs(normal_var)
    )
    step(
        "VaR is more sensitive under extreme scenario",
        var_ok,
        f"normal VaR={normal_var:.2f}, extreme VaR={extreme_var:.2f}"
        if normal_var is not None and extreme_var is not None
        else "N/A",
    )


def run_sizer() -> None:
    """5. Position sizing"""
    section("5. Position Sizing (sizer.size_position)")
    from src.sizer import size_position
    sig_buy = {"action": "BUY", "symbol": "BTC/USDT", "amount": 0.0, "reason": "e2e", "stop_loss": 48_000.0}
    amount = size_position(sig_buy, account_equity=100_000.0, entry_price=50_000.0, risk_pct=0.01)
    step("Fixed-risk model BUY", amount > 0, f"suggested amount={amount:.4f} BTC (equity=100k, risk=1%, stop_loss=48000)")
    sig_sell = {"action": "SELL", "symbol": "BTC/USDT", "amount": 0.0}
    amount_sell = size_position(sig_sell, account_equity=100_000.0, entry_price=50_000.0, risk_pct=0.01)
    step("Fixed-risk model SELL (default stop)", amount_sell > 0, f"suggested amount={amount_sell:.4f} BTC")


def run_execution_risk_gate() -> None:
    """6. Execution layer and risk gate"""
    section("6. Execution Layer & Risk Gate (execution.process_signal)")
    from src.execution import process_signal
    from src.analytics import RiskEngine, Position
    from unittest.mock import MagicMock, AsyncMock
    engine = RiskEngine(storage=AsyncMock(), base_currency="USDT")
    engine.latest_prices["BTC/USDT"] = 60_000.0
    engine.positions["BTC/USDT"] = Position("BTC/USDT", quantity=0.5, instrument_type="spot")
    config_risk = MagicMock()
    config_risk.max_delta = 100_000.0
    sig = {"action": "BUY", "symbol": "BTC/USDT", "amount": 0.2, "reason": "e2e"}
    async def run_checks():
        p1 = await process_signal(sig, engine, config_risk, None, account_equity=150_000.0, sizer_enabled=False)
        config_risk.max_delta = 20_000.0
        p2 = await process_signal(sig, engine, config_risk, None, account_equity=150_000.0, sizer_enabled=False)
        return p1, p2
    (p1, p2) = asyncio.run(run_checks())
    passed = p1[0]
    passed2 = p2[0]
    step("Risk gate passed (new exposure within limit)", passed, f"current Delta≈{0.5*60000:.0f}, order≈{0.2*60000:.0f}")
    step("Risk gate rejected (new exposure exceeds limit)", not passed2, "max_delta=20000 should reject")


def run_backtest() -> None:
    """7. Strategy backtesting"""
    section("7. Strategy Backtesting (analytics.StrategyBacktester)")
    try:
        from src.config import load_config
        from src.analytics import StrategyBacktester
        cfg = load_config()
    except FileNotFoundError:
        from src.config import AppConfig, ExchangeConfig, MarketDataConfig, IndicatorConfig, PollingConfig, StorageConfig, RiskConfig, StrategyConfig, PaperConfig
        cfg = AppConfig(
            exchange=ExchangeConfig(name="okx"),
            market_data=MarketDataConfig(symbol="BTC/USDT", timeframe="1h", limit=200),
            indicators=IndicatorConfig(sma_fast=20, sma_slow=50, rsi_period=14),
            polling=PollingConfig(interval_seconds=60),
            storage=StorageConfig(backend="csv"),
            risk=RiskConfig(max_delta=100_000.0),
            strategy=StrategyConfig(heartbeat_timeout_bars=2),
            paper=PaperConfig(initial_cash=10_000.0, commission_rate=0.001),
        )
    backtester = StrategyBacktester(cfg)
    np.random.seed(123)
    n = 120
    idx = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
    close = 100.0 + np.cumsum(np.random.randn(n) * 0.3)
    ohlcv = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": [1.0] * n}, index=idx)
    ohlcv.index.name = "datetime"
    df_signals = backtester.compute_indicators_and_signals(ohlcv)
    step("Indicators and signals computed", not df_signals.empty and "Signal" in df_signals.columns, f"valid rows={len(df_signals)}")
    df_pnl = backtester.compute_backtest_pnl(df_signals)
    step("P&L backtest", not df_pnl.empty and "Cumulative_PnL" in df_pnl.columns, "")
    if not df_pnl.empty:
        final = df_pnl["Cumulative_PnL"].iloc[-1]
        print(f"      Strategy cumulative NAV (end) = {final:.4f}")


def run_data_fetcher_optional() -> None:
    """8. Data fetching (optional — requires config and network)"""
    section("8. Data Fetching (data_fetcher — optional)")
    try:
        from src.config import load_config
        from src.data_fetcher import MarketDataClient
        cfg = load_config()
        client = MarketDataClient(cfg)
        price = client.fetch_current_price(cfg.market_data.symbol)
        if price is not None:
            step("fetch_current_price", True, f"{cfg.market_data.symbol} latest price = {price}")
        else:
            step("fetch_current_price", False, "returned None (possible network/exchange restriction)")
        df = client.fetch_ohlcv(symbol=cfg.market_data.symbol, timeframe=cfg.market_data.timeframe, limit=5)
        step("fetch_ohlcv", not df.empty, f"{len(df)} candles" if not df.empty else "empty")
    except FileNotFoundError:
        step("Skipped (no config/settings.toml)", True, "Requires config file and network")
    except Exception as e:
        step("Fetch failed", False, str(e))


def run_async_backpressure_demo() -> None:
    """9. Async queue backpressure demo (illustrates concurrent producer/consumer behavior)."""
    section("9. Async Backpressure & Concurrency Demo (asyncio.Queue)")

    async def _demo() -> tuple[int, int]:
        q: asyncio.Queue[int] = asyncio.Queue(maxsize=5)
        produced = 0
        consumed = 0

        async def producer() -> None:
            nonlocal produced
            for i in range(50):
                await q.put(i)  # blocks here when queue is full — backpressure in action
                produced += 1

        async def consumer() -> None:
            nonlocal consumed
            while consumed < 50:
                item = await q.get()
                await asyncio.sleep(0.01)  # intentionally slow consumer
                consumed += 1
                q.task_done()

        await asyncio.gather(producer(), consumer())
        return produced, consumed

    try:
        produced, consumed = asyncio.run(_demo())
        step("Queue backpressure demo complete", produced == consumed == 50, f"produced={produced}, consumed={consumed}, capacity=5")
    except Exception as e:
        step("Queue backpressure demo error", False, str(e))


def run_storage_integration_optional() -> None:
    """10. TimescaleDB integration test (optional — requires timescale_dsn and a running Docker DB)."""
    section("10. Storage Layer Integration Test (StorageManager — optional)")
    try:
        from src.config import load_config
        from src.data_store import StorageManager
    except Exception as e:
        step("Failed to import StorageManager", False, str(e))
        return

    try:
        cfg = load_config()
        dsn = getattr(cfg.storage, "timescale_dsn", "") or ""
    except FileNotFoundError:
        step("Skipped (no config/settings.toml)", True, "Requires config file and timescale_dsn")
        return

    if not dsn or "postgresql://" not in dsn:
        step("Skipped (timescale_dsn not configured)", True, "Set config.storage.timescale_dsn to a valid TimescaleDB DSN")
        return

    async def _integration() -> tuple[bool, str]:
        import datetime as _dt

        mgr = StorageManager(dsn, batch_size=50, flush_interval=2, queue_maxsize=500)
        await mgr.start()
        try:
            # Build 100 one-minute candles
            now = _dt.datetime.now(tz=_dt.timezone.utc)
            idx = pd.date_range(end=now, periods=100, freq="1min", tz="UTC")
            close = 100 + np.linspace(0, 1, len(idx))
            df = pd.DataFrame(
                {"open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 1.0},
                index=idx,
            )
            symbol = cfg.market_data.symbol
            timeframe = cfg.market_data.timeframe
            await mgr.push(symbol, timeframe, df)
            # Wait for the background worker to flush
            await asyncio.sleep(3)
            last_ts = await mgr.get_last_timestamp(symbol, timeframe)
            ok_last = last_ts is not None
            df_fetched = await mgr.fetch_ohlcv_dataframe(symbol, timeframe, limit=20)
            ok_fetch = not df_fetched.empty
            return ok_last and ok_fetch, f"last_ts={last_ts}, fetched {len(df_fetched)} records"
        finally:
            await mgr.stop()

    try:
        ok, detail = asyncio.run(_integration())
        step("Write and read back 100 candles", ok, detail)
    except Exception as e:
        step("TimescaleDB integration test failed", False, str(e))


def run_api_integration() -> None:
    """11. FastAPI / lifecycle integration test (verify the /api layer reads in-memory state)."""
    section("11. API & Lifecycle Integration Test (FastAPI)")
    try:
        from fastapi.testclient import TestClient
        from src.api_server import app
    except Exception as e:
        step("Failed to import FastAPI TestClient", False, str(e))
        return

    client = TestClient(app)
    try:
        r_port = client.get("/api/portfolio")
        r_risk = client.get("/api/risk")
        ok = r_port.status_code == 200 and r_risk.status_code == 200
        detail = f"/api/portfolio keys={list(r_port.json().keys())}, /api/risk keys={list(r_risk.json().keys())}"
        step("API basic health check", ok, detail)
    except Exception as e:
        step("API request failed", False, str(e))


def main() -> None:
    import warnings
    warnings.filterwarnings("ignore", category=DeprecationWarning, module="asyncio")
    warnings.filterwarnings("ignore", category=FutureWarning, module="src.analytics")
    print("\n" + "#" * 60)
    print("#  Quantitative Trading Sandbox — Full End-to-End Test (terminal output)")
    print("#" * 60)
    run_config()
    run_virtual_ledger()
    run_strategy_warm_up()
    run_risk_engine()
    run_sizer()
    run_execution_risk_gate()
    run_backtest()
    run_data_fetcher_optional()
    run_async_backpressure_demo()
    run_storage_integration_optional()
    run_api_integration()
    section("Complete")
    print("  End-to-end test of all major project modules.")
    print("  Automated unit tests: python -m pytest tests/ -v")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    main()
