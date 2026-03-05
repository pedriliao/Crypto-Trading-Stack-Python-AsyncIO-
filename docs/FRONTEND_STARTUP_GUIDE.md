# Frontend Startup and Shutdown Guide

## 1. How to Start the Frontend

The frontend is the **Streamlit dashboard** (`src/dashboard.py`). Follow these steps:

### Step 1: Start the Backend API First (optional but recommended)

In **Terminal 1**:

```bash
cd /path/to/your/project
source .venv/bin/activate
uvicorn src.api_server:app --host 0.0.0.0 --port 8000
```

When you see `Uvicorn running on http://0.0.0.0:8000`, the API is ready. **Keep this terminal open.**

### Step 2: Start the Frontend

In **Terminal 2**:

```bash
cd /path/to/your/project
source .venv/bin/activate
streamlit run src/dashboard.py
```

A browser tab will open automatically (or navigate manually to the URL shown in the terminal — usually `http://localhost:8501`).

- **Without the API**: the dashboard opens, but the Risk / Ledger / Signals / Equity panels show "Not connected" placeholders. The **K-line backtest panel** still works (fetches historical data from the exchange + runs a local backtest).
- **With the API**: the sidebar default API address is `http://127.0.0.1:8000`; the four panels pull live backend data.

---

## 2. How to Safely Shut Down the Frontend

1. **Stop the frontend (Streamlit)**
   - Press **`Ctrl + C`** in the terminal running `streamlit run src/dashboard.py` (Mac/Linux) or `Ctrl + Break` (some Windows setups).
   - Closing the browser tab does **not** stop the Streamlit process — you must `Ctrl+C` in the terminal.

2. **Stop the backend API**
   - Press **`Ctrl + C`** in the terminal running `uvicorn ...`.

Recommended order: stop the frontend first (Ctrl+C Streamlit), then stop the backend (Ctrl+C uvicorn), to avoid the frontend still polling when the backend is already down.

---

## 3. Is the Frontend Connected to the Sandbox? How to Wire Them Together?

**In API-only mode: no sandbox connection.**

- The **frontend** only communicates with the **backend API** via HTTP requests to `http://127.0.0.1:8000`.
- Running `uvicorn src.api_server:app` alone is **API-only mode**: it reads the ledger from a file, there is **no** market data stream or sandbox, so the frontend cannot show live strategy signals or virtual fills.

**To fully wire them together (Frontend ↔ API ↔ Sandbox live data):**

Use the project's **backend-with-sandbox script** — it runs the sandbox (market data + strategy + virtual fills) and the API **in one process**, so the frontend simply connects to that same API.

```bash
# Terminal 1: backend with sandbox (strategy auto-places virtual orders, state exposed via API)
source .venv/bin/activate
python scripts/run_backend_with_sandbox.py   # use python, not ./ to avoid Permission denied

# Terminal 2: frontend
source .venv/bin/activate
streamlit run src/dashboard.py
```

- At this point, the frontend and sandbox are **wired through the API**: the same `DashboardBackendState` is written by the sandbox and read by the API; the frontend polls the API for real-time risk, signals, and equity curve.
- To exit safely: press **Ctrl+C** in the `run_backend_with_sandbox.py` terminal — it will stop the API first, then cancel the sandbox and close the market data connection.

---

## 4. Does the System Place Orders Automatically?

**In API-only mode: no.**

- Running only `uvicorn src.api_server:app` provides no sandbox and no strategy — no virtual orders are placed automatically.

**With the backend-with-sandbox script: yes (virtual orders only).**

- After starting `python scripts/run_backend_with_sandbox.py`, the sandbox connects to the exchange WebSocket to receive candles, the strategy (e.g., EMACross) generates signals, and after risk-gate approval, the `VirtualLedger` executes virtual fills (no real orders are sent to the exchange). The frontend shows live signals and equity through the API.
- For strategy warm-up (preloading historical candles from the database), configure TimescaleDB and replace the `storage` mock with a real `StorageManager` in the script (see comments in `scripts/run_backend_with_sandbox.py`).
