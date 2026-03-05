"""
Frontend data bridge: lightweight FastAPI endpoints exposing RiskEngine, VirtualLedger,
and the signal feed.

Design goals (frontend upgrade, phase 1):
- /api/portfolio:  VirtualLedger balances, positions, total equity, fee totals.
- /api/risk:       RiskEngine real-time Delta, VaR (95%), per-symbol Delta exposure, liquidity metrics.
- /api/signals:    Most recent 10 strategy signals with risk gate status (APPROVED / REJECTED + reason).
- /api/equity:     Total Equity time-series for the frontend Plotly chart.
- /api/status:     Component health flags (market data feed, database, risk engine, latency ms).
- POST /api/panic: Emergency stop — sets panic_stop; the sandbox stops processing new orders.

Running (activate .venv first to avoid numpy segfaults — see docs/SEGFAULT_FIX.md):
- API only (no sandbox):
    uvicorn src.api_server:app --reload --host 0.0.0.0 --port 8000
  Uses a "standalone state" loaded from config and data/virtual_account.json.
  RiskEngine has no historical data so VaR may be None.
- With sandbox: see engineering_guides/DAY20_23_TRADING_TERMINAL_FRONTEND_GUIDE.md
  for mounting state from the same process.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _get_standalone_state() -> Any:
    """
    State for standalone API mode: load ledger and risk engine from the config file
    and the virtual account JSON. No sandbox, no live signal stream.
    Used for frontend development or for inspecting persisted account state only.
    """
    from src.config import load_config
    from src.paper_trading import VirtualLedger
    from src.analytics import RiskEngine
    from unittest.mock import AsyncMock
    from src.dashboard_state import DashboardBackendState

    try:
        config = load_config()
    except FileNotFoundError:
        config = None

    if not config:
        return None

    # Restore ledger from the persistence path (if it exists)
    ledger_path = getattr(config.paper, "v_account_path", "data/virtual_account.json")
    path = PROJECT_ROOT / ledger_path
    if path.exists():
        ledger = VirtualLedger(
            initial_balances=None,
            commission_rate=config.paper.commission_rate,
            save_path=str(path),
            initial_cash=config.paper.initial_cash,
        )
    else:
        ledger = VirtualLedger(
            initial_balances={"USDT": config.paper.initial_cash},
            commission_rate=config.paper.commission_rate,
            save_path=str(path),
        )

    # RiskEngine without real storage cannot compute VaR; Delta only
    storage = AsyncMock()
    risk_engine = RiskEngine(storage=storage, base_currency="USDT")
    risk_engine.sync_from_ledger(ledger)
    # Seed prices for non-USDT assets; default to 0 when no live feed is available
    for asset, qty in ledger.balances.items():
        if asset == "USDT" or qty <= 0:
            continue
        sym = f"{asset}/USDT"
        risk_engine.latest_prices.setdefault(sym, 0.0)

    state = DashboardBackendState(
        risk_engine=risk_engine,
        ledger=ledger,
        config=config,
    )
    state.risk_engine_armed = True
    state.db_active = False
    state.market_streamer_connected = False
    return state


# ---------------------------------------------------------------------------
# FastAPI application and dependency
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Trading Sandbox API",
    description="Virtual ledger and risk data bridge for the frontend dashboard",
    version="1.0.0",
)

# Allow cross-origin requests from Streamlit / React frontends
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_state(request: Request) -> Any:
    """
    Retrieve DashboardBackendState from app.state; fall back to standalone state
    if the sandbox has not mounted one.
    """
    if hasattr(request.app.state, "dashboard_state") and request.app.state.dashboard_state is not None:
        return request.app.state.dashboard_state
    if not hasattr(request.app.state, "_standalone_state"):
        request.app.state._standalone_state = _get_standalone_state()
    return request.app.state._standalone_state


# ---------------------------------------------------------------------------
# /api/portfolio: VirtualLedger balances, positions, total equity, fees
# ---------------------------------------------------------------------------


@app.get("/api/portfolio")
async def api_portfolio(request: Request):
    """
    Return the current virtual account state: multi-asset balances,
    total equity (USDT), cash utilization, and cumulative fees.

    Frontend use: asset allocation pie chart, cash utilization gauge, fee counter.
    """
    state = get_state(request)
    if state is None:
        return {
            "balances": {},
            "total_equity_usdt": 0.0,
            "cash_utilization": 0.0,
            "total_fees_usdt": 0.0,
            "error": "Config or ledger not loaded",
        }

    ledger = state.ledger
    prices = state.risk_engine.latest_prices
    total_equity = ledger.get_equity_usdt(prices)
    cash_util = ledger.get_cash_utilization(prices)
    total_fees = sum(r.fee for r in ledger.history)

    return {
        "balances": dict(ledger.balances),
        "total_equity_usdt": round(total_equity, 2),
        "cash_utilization": round(cash_util, 4),
        "total_fees_usdt": round(total_fees, 2),
    }


# ---------------------------------------------------------------------------
# /api/risk: Delta, VaR, Sharpe, per-symbol exposure, liquidity
# ---------------------------------------------------------------------------


@app.get("/api/risk")
async def api_risk(request: Request):
    """
    Return RiskEngine real-time risk metrics: total Delta, 95% VaR,
    per-symbol Delta exposure, and liquidity factors.

    Frontend use: VaR gauge, Delta bar chart, liquidity warnings.
    """
    state = get_state(request)
    if state is None:
        return {
            "total_delta": 0.0,
            "var_95": None,
            "max_delta_limit": 0.0,
            "delta_pct_of_limit": 0.0,
            "positions": [],
            "error": "Config or risk engine not loaded",
        }

    risk = state.risk_engine
    config_risk = state.config.risk
    total_delta = risk.get_total_delta(liquidity_adjusted=True)
    max_delta = getattr(config_risk, "max_delta", 100_000.0)
    delta_pct = (total_delta / max_delta * 100) if max_delta > 0 else 0.0

    # Per-symbol Delta exposure (for the bar chart)
    try:
        df = risk.get_positions_df(use_liquidity_adjustment=True)
        positions = []
        if not df.empty:
            for sym, row in df.iterrows():
                positions.append({
                    "symbol": sym,
                    "delta_base": round(float(row.get("delta_base", 0)), 2),
                    "delta_liq_adjusted": round(float(row.get("delta_liq_adjusted", 0)), 2),
                    "notional": round(float(row.get("notional", 0)), 2),
                    "liq_ratio": round(float(row.get("liq_ratio", 0)), 4),
                })
    except Exception:
        positions = []

    # Historical simulation VaR (may be slow or return None)
    var_95 = None
    try:
        var_95 = await risk.calculate_historical_var(confidence=0.95, window=90, timeframe="1d")
        if var_95 is not None:
            var_95 = round(float(var_95), 2)
    except Exception:
        pass

    return {
        "total_delta": round(total_delta, 2),
        "var_95": var_95,
        "max_delta_limit": max_delta,
        "delta_pct_of_limit": round(delta_pct, 2),
        "positions": positions,
    }


# ---------------------------------------------------------------------------
# /api/signals: most recent N strategy signals with risk gate status
# ---------------------------------------------------------------------------


@app.get("/api/signals")
async def api_signals(request: Request, limit: int = 10):
    """
    Return the most recent N strategy signals, including timestamp, strategy name,
    direction, risk gate status (APPROVED/REJECTED), and rejection reason.

    Frontend use: signal feed table with expandable rejection detail.
    """
    state = get_state(request)
    if state is None:
        return {"signals": [], "error": "State not loaded"}

    signals = state.get_recent_signals_list(n=min(limit, 50))
    return {"signals": signals}


# ---------------------------------------------------------------------------
# /api/equity: equity curve time-series
# ---------------------------------------------------------------------------


@app.get("/api/equity")
async def api_equity(request: Request):
    """
    Return the Total Equity time-series as a list of data points
    for the frontend Plotly equity curve chart.
    """
    state = get_state(request)
    if state is None:
        return {"series": [], "error": "State not loaded"}

    series = state.get_equity_series()
    return {"series": series}


# ---------------------------------------------------------------------------
# /api/status: market data feed, database, risk engine, latency
# ---------------------------------------------------------------------------


@app.get("/api/status")
async def api_status(request: Request):
    """
    Return the health status of each component, for the Dashboard status indicators and latency display.
    """
    state = get_state(request)
    if state is None:
        return {
            "market_streamer": "unknown",
            "database": "unknown",
            "risk_engine": "unknown",
            "latency_ms": None,
        }

    import time
    now = time.time()
    latency_ms = None
    if state.last_data_ts > 0:
        latency_ms = round((now - state.last_data_ts) * 1000)

    return {
        "market_streamer": "connected" if state.market_streamer_connected else "disconnected",
        "database": "active" if state.db_active else "inactive",
        "risk_engine": "armed" if state.risk_engine_armed else "disarmed",
        "latency_ms": latency_ms,
        "panic_stop": state.panic_stop,
    }


# ---------------------------------------------------------------------------
# POST /api/panic: emergency stop
# ---------------------------------------------------------------------------


@app.post("/api/panic")
async def api_panic(request: Request, payload: dict | None = None):
    """
    Emergency stop: set panic_stop to True; the sandbox will record signals
    but not execute any further virtual fills.
    Pass {"reset": true} to clear the emergency stop.
    """
    state = get_state(request)
    if state is None:
        return {"ok": False, "message": "No state available"}

    body = payload or {}
    if body.get("reset") is True:
        state.panic_stop = False
        return {"ok": True, "panic_stop": False, "message": "Panic stop cleared"}
    state.panic_stop = True
    return {"ok": True, "panic_stop": True, "message": "Panic stop triggered, halting new orders"}


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------


@app.get("/health")
async def health():
    return {"status": "ok"}


def mount_state(state: Any) -> None:
    """Mount an external DashboardBackendState onto app.state before starting uvicorn."""
    app.state.dashboard_state = state
