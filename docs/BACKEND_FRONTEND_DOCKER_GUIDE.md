# Connecting Frontend, Backend, and Docker: What Do You Need?

## 1. What Do You Need to Connect Frontend + Backend?

### Option A: Just want "frontend to show ledger / risk / K-line backtest"

**You already have everything — no extra setup required.**

- **Terminal 1**: `source .venv/bin/activate` → `uvicorn src.api_server:app --host 0.0.0.0 --port 8000`
- **Terminal 2**: `source .venv/bin/activate` → `streamlit run src/dashboard.py`
- The frontend requests the API and displays ledger, risk, etc. loaded from `data/virtual_account.json` and the config file. The K-line backtest does not need the API — it is computed locally and rendered directly.

### Option B: Want "strategy to auto-place virtual orders based on live market data + see signals/equity in real time"

**You need the backend-with-sandbox script (one script handles everything).**

- Use **`scripts/run_backend_with_sandbox.py`**: runs the **market data stream (WebSocket) + strategy + risk gate + virtual ledger** in one process, mounts state to FastAPI; the frontend remains unchanged — it still connects to `http://127.0.0.1:8000`.
  **Note**: run with `python scripts/run_backend_with_sandbox.py`, not `./scripts/...`, to avoid Permission denied.

- **Demo mode (recommended for first try)**: no WebSocket or proxy needed — synthetic candles, first virtual order visible in ~2–3 minutes.
  ```bash
  python scripts/run_backend_with_sandbox.py --demo
  ```
  Then open another terminal and run `streamlit run src/dashboard.py`. Refresh the "Strategy Signal Feed" panel to see APPROVED/REJECTED signals and virtual position changes.

- **Live market mode**:
  1. **Config file**: `config/settings.toml` (copy from `settings_example.toml`), set exchange, symbol, timeframe, etc.
  2. **Network**: must be able to reach the exchange WebSocket (OKX, etc.); configure a proxy in the config file if needed.
  3. **Two terminals**: one for `python scripts/run_backend_with_sandbox.py`, one for `streamlit run src/dashboard.py`.

Docker is **not required** for any of the above.

---

### Key Distinction: "Strategy Backtest" vs "Strategy Signal Feed" in the Frontend

- **K-line chart "Strategy Backtest"**: the frontend's `load_and_process_data` fetches **historical candles** via REST on each load/refresh, then runs `StrategyBacktester` (SMA 20/50) for **historical backtesting** and plots buy/sell markers. This is **completely independent** of live virtual order placement.
- **"Strategy Signal Feed"**: data comes from the **live strategy** running inside `TradingSandbox` (EMACross fast/slow EMA), which receives candles via WebSocket or demo mode, emits BUY/SELL signals through the risk gate → virtual fill. The frontend fetches and displays these via `/api/signals`.
- Therefore: seeing "Strategy Backtest" output ≠ the system is placing orders. Only when the "Strategy Signal Feed" has records **and** the virtual ledger/equity has changed is live virtual order placement confirmed active.

---

## 2. What Does Docker Do in This Project?

Docker in this project is **only used to run the database** — it does not run your Python frontend or backend.

- **`docker-compose.yml`** defines a single service: **TimescaleDB** (a time-series extension on PostgreSQL).
- Purpose: provides a consistent, portable environment for candle storage and queries. For example:
  - Writing live candle data to TimescaleDB
  - Strategy warm-up: pulling the last N candles from the database on startup instead of making a slow REST request to the exchange each time
- In other words: **Docker = running TimescaleDB locally in a container**. It has no direct relationship to whether the frontend, Streamlit, FastAPI, and sandbox are connected.
  Without Docker / without TimescaleDB, you can still fully wire frontend + backend + sandbox using `run_backend_with_sandbox.py` + Streamlit — the only difference is no "database warm-up" (strategies cold-start, requiring a few more live candles before the first signal fires).

---

## 3. Do You Need to Start Docker First?

**No.**

- **For "frontend + backend + sandbox" wiring and seeing live virtual orders in the dashboard**:
  Simply use **`.venv` + `run_backend_with_sandbox.py` + `streamlit run src/dashboard.py`** — **no Docker needed**.

- **When is Docker appropriate?**
  - When you need **TimescaleDB** (e.g., to store large amounts of candle data, enable strategy warm-up, or run analytics/backtests on stored data): run `docker compose up -d`, configure `TIMESCALE_DSN`, and you're set.
  - Or when you want to **deploy to a server** and need "same environment everywhere": that's a later step and unrelated to the current local wiring.

**Summary**:
- Wiring frontend + backend + sandbox: use **`run_backend_with_sandbox.py` + Streamlit** — Docker not required.
- Docker currently only manages TimescaleDB. **No need to start it just for local wiring**. Add it when you need the database or want to deploy.
