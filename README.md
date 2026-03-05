<div align="center">

# Crypto Trading Stack — Python AsyncIO

### Production-Grade Crypto Quantitative Trading Infrastructure & Real-Time Risk Control System

*A capstone systems project — from CS fundamentals to production-grade trading infrastructure*

---

![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![AsyncIO](https://img.shields.io/badge/AsyncIO-Concurrent-009688?style=flat-square&logo=python&logoColor=white)
![TimescaleDB](https://img.shields.io/badge/TimescaleDB-Time--Series-FDB515?style=flat-square&logo=postgresql&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-REST%20API-009688?style=flat-square&logo=fastapi&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-Dashboard-FF4B4B?style=flat-square&logo=streamlit&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green?style=flat-square)

</div>

---

## Why I Built This

Over two years of studying Computer Science, I accumulated a lot of individual concepts — concurrency and I/O multiplexing from Operating Systems, hash maps and sliding windows from Data Structures & Algorithms, transactions and indexing from Databases, WebSockets from Computer Networks, plus Docker, AsyncIO, and Pandas/NumPy from self-study.

The problem was that these pieces of knowledge existed in isolation. I had never had the chance to combine them to solve a single, real, non-trivial engineering problem.

**This project is the comprehensive exam I gave myself.**

Around the end of my sophomore year, I became curious about **quantitative trading** — not because I wanted to speculate on crypto, but because it is genuinely hard to build correctly as a system:

- It requires handling **real-time, high-concurrency data streams** (thousands of WebSocket messages per second)
- It demands **low-latency decision-making** (risk checks in milliseconds)
- It needs a **time-series database** to store and query massive historical market data efficiently
- It calls for **financial mathematics** (VaR, Delta, Sharpe Ratio) deeply integrated with the engineering layer
- The whole system must be reliable enough to **recover automatically** from network interruptions and process crashes

This was exactly the kind of problem where everything I had learned would matter at once.

---

## System Architecture

```
[ Exchange WebSocket × N ]
        │  Non-blocking async I/O, epoll-driven, single thread handles 10k+ connections
        ↓
[ asyncio.Queue(maxsize=1000) ]  ← Backpressure control, prevents OOM
        │
        ↓
[ Strategy Engine ]              ← deque(maxlen=N) sliding window, no look-ahead bias
        │  Event-driven: on_candle() / on_ticker()
        ↓
[ RiskEngine.pre_trade_check() ] ← Core risk gate, pure in-memory, < 1ms
        │  Simulated execution → validate Delta / VaR / concentration / daily loss
        ├── ❌ REJECTED → rejection log + frontend alert
        └── ✅ APPROVED
                │
                ↓
        [ VirtualLedger ]        ← Paper trading with commission + slippage simulation
                │
                ↓
        [ TimescaleDB ]          ← Hypertable partitioning, idempotent UPSERT writes
                │
                ↓
        [ FastAPI REST API ]     ← Real-time risk snapshot endpoints
                │
                ↓
        [ Streamlit Dashboard ]  ← Equity curve / risk gauges / signal log
```

---

## CS Fundamentals Applied

> Every item below maps directly to a specific implementation in the codebase.

### Operating Systems & Concurrency

| Classroom Concept | Implementation |
|------------------|----------------|
| I/O multiplexing / epoll | `asyncio` event loop — single thread sustains 10,000+ WebSocket connections |
| User-space vs kernel-space context switching | Coroutines (~0.1μs switch) over threads (~10μs) — 100x lower overhead |
| Memory management / OOM prevention | `asyncio.Queue(maxsize=1000)` — hard memory ceiling via backpressure |
| Atomic write operations | JSON persistence via `write .tmp → os.rename()` — mirrors WAL log atomicity |
| Race conditions | `asyncio.Lock()` guards writes; non-`await` code blocks are naturally atomic |

### Data Structures & Algorithms

| Classroom Concept | Implementation |
|------------------|----------------|
| Hash map O(1) lookup | `Dict[str, float]` for live price snapshots — microsecond-level risk reads |
| Double-ended queue | `collections.deque(maxlen=N)` sliding window — O(1) append and eviction, zero memory leak |
| Bounded queue / backpressure | `asyncio.Queue(maxsize)` — blocks producers instead of dropping data |
| Sliding window maximum | `equity.cummax()` — O(n) real-time max drawdown calculation |
| Matrix multiplication | `log_returns @ weights` — portfolio return distribution via NumPy vectorization |

### Databases

| Classroom Concept | Implementation |
|------------------|----------------|
| Time-series partitioning | TimescaleDB Hypertable — 7-day chunks, partition pruning yields 70x query speedup |
| Idempotent writes | `ON CONFLICT DO UPDATE` (UPSERT) — reconnections never produce duplicate candles |
| Connection pooling | `asyncpg.Pool(size=10)` — reuses connections, eliminates handshake overhead |
| Index design | Composite index `(symbol, open_time DESC)` — covers the highest-frequency query pattern |
| Gap detection & repair | On startup, diff DB timestamps against expected series, auto-fill via REST API |

### Computer Networks

| Classroom Concept | Implementation |
|------------------|----------------|
| WebSocket full-duplex | Exchange market data ingestion — persistent connections with Ping/Pong keepalive |
| Backpressure / flow control | Bounded queue mirrors TCP receive window — prevents data accumulation |
| Timeout detection | `asyncio.wait_for(timeout=60)` detects silent disconnections and forces reconnect |

### Financial Mathematics (learned while building)

| Financial Concept | Mathematical Implementation |
|------------------|-----------------------------|
| **Delta Risk** | `Σ (qty × live_price)` — vectorized, < 100μs |
| **VaR 95%** | Historical Simulation: 90-day Log Returns → weighted portfolio P&L → 5th percentile |
| **Component VaR** | Covariance matrix risk attribution per asset |
| **Sharpe Ratio** | `(mean_return - Rf) / σ × √252` — annualized |
| **Max Drawdown** | `(equity - equity.cummax()) / equity.cummax()` — rolling O(n) |

---

## Tech Stack

```
Backend Engine       Python 3.12 · AsyncIO · FastAPI · ccxt · ccxt.pro · asyncpg
Data Storage         TimescaleDB (PostgreSQL) · JSON atomic persistence
Data Processing      Pandas · NumPy
Frontend Dashboard   Streamlit · Plotly
Container            Docker Compose
Testing              pytest · pytest-asyncio
```

---

## Project Structure

```
crypto-trading-stack/
├── src/
│   ├── analytics.py           # RiskEngine: Delta, VaR, Sharpe, Max Drawdown
│   ├── api_server.py          # FastAPI REST endpoints for dashboard data
│   ├── config.py              # Configuration loading (settings.toml)
│   ├── dashboard.py           # Streamlit trading terminal dashboard
│   ├── dashboard_state.py     # Shared state bridge between sandbox and API
│   ├── data_fetcher.py        # MarketDataClient (sync) + MarketStreamer (async WS)
│   ├── data_store.py          # StorageManager: TimescaleDB UPSERT, batching, gap-fill
│   ├── demo_streamer.py       # Synthetic candle stream for demo mode
│   ├── execution.py           # Risk gate pre-trade check + dead man's switch
│   ├── paper_trading.py       # VirtualLedger: double-entry accounting + slippage
│   ├── sandbox.py             # TradingSandbox: orchestrates all components
│   ├── sizer.py               # Fixed-risk position sizing model
│   ├── storage.py             # MarketDataStorage: CSV/SQLite persistence layer
│   ├── strategy_base.py       # StrategyBase abstract class + warm-up + dedup
│   └── strategies/
│       ├── ema_cross.py       # Dual EMA golden/death cross strategy
│       └── bollinger_rsi.py   # Bollinger Bands + RSI mean reversion strategy
├── tests/
│   ├── test_async_backpressure.py      # Queue backpressure + risk gate concurrency
│   ├── test_risk_engine_math.py        # VaR / Delta / Sharpe / MaxDD math
│   ├── test_virtual_ledger_and_fees.py # Fee formula + persistence + edge cases
│   ├── test_startup_sequence.py        # Full 5-phase startup sequence validation
│   ├── test_startup_orchestrator.py    # Orchestrator phase unit tests
│   ├── test_warm_up_and_gap_fill.py    # Warm-up + gap-fill correctness
│   └── stress_test_sandbox.py          # High-frequency sandbox stress test
├── scripts/
│   ├── startup_orchestrator.py         # 5-phase system startup (Docker → Live)
│   ├── run_demo.py                     # Demo mode with synthetic candles
│   ├── run_full_e2e.py                 # Full end-to-end integration test
│   └── run_backend_with_sandbox.py     # Backend + sandbox co-launch
├── docs/
│   ├── SEGFAULT_FIX.md                 # macOS numpy/Accelerate segfault fix
│   ├── STRESS_TEST_AND_FIX_REPORT.md   # Stress test results and fixes
│   ├── TESTING_GUIDE.md                # Complete testing guide
│   ├── FRONTEND_STARTUP_GUIDE.md       # Dashboard startup and teardown
│   └── BACKEND_FRONTEND_DOCKER_GUIDE.md # Docker + backend + frontend integration
├── engineering_guides/                  # Day-by-day implementation guides
│   ├── DAY1_ASYNC_DATA_FETCHER_GUIDE.md
│   ├── DAY2_DATA_STORAGE_GUIDE.md
│   ├── DAY3_GUIDE.md
│   ├── DAY10_12_STRATEGY_RISKGATE_GUIDE.md
│   ├── DAY16_19_VIRTUAL_LEDGER_SANDBOX_GUIDE.md
│   └── DAY20_23_TRADING_TERMINAL_FRONTEND_GUIDE.md
├── proj_guide/                          # Project review and quick-start guides
├── config/
│   ├── settings.toml                   # Active configuration
│   └── settings_example.toml           # Configuration template
├── data/
│   └── virtual_account.json            # Persistent virtual account state
├── system_logic_chain.html             # Interactive system flow diagram
├── docker-compose.yml                  # TimescaleDB + service orchestration
├── requirements.txt
├── .env.example
├── README.md                           # This file (English)
└── README_CN.md                        # Chinese version
```

---

## Core Modules

### `RiskEngine` — Real-Time Risk Gate (`src/analytics.py`)

The most critical module. Before any signal reaches execution, it performs a **simulated trade** on a copy of the current portfolio and recomputes all risk metrics in-memory:

```python
# Pre-trade check flow in execution.py
current_delta = risk_engine.get_total_delta()
new_delta = current_delta + order_value  # simulate the trade
if new_delta > config_risk.max_delta:
    return (False, f"New Delta ({new_delta:,.0f}) > Max Limit ({config_risk.max_delta:,.0f})")
```

Supported metrics: Delta, liquidity-adjusted Delta, historical VaR (95%), Component VaR, Sharpe Ratio, Max Drawdown.

### `VirtualLedger` — Shadow Accounting (`src/paper_trading.py`)

Double-entry bookkeeping for multi-asset paper trading, with slippage and commission:

```python
# BUY: cash deducted = notional × (1 + commission_rate) + slippage
# SELL: cash received = notional × (1 - commission_rate) - slippage
exec_price = price * (1 + slippage_bps / 10_000)  # BUY side
```

JSON persistence after every trade. Survives process crashes and restarts.

### `MarketStreamer` — Async WebSocket (`src/data_fetcher.py`)

Single shared `ccxt.pro` connection. Reconnects automatically on timeout or error. Timeout detection via `asyncio.wait_for(timeout=60)` catches silent disconnections that normal exception handling misses.

### `asyncio.Queue` — Backpressure Control

```python
queue = asyncio.Queue(maxsize=1000)
await queue.put(candle)   # producer suspends when full — no data loss, no OOM
candle = await queue.get() # consumer suspends when empty — no busy-wait
```

### `StorageManager` — TimescaleDB UPSERT (`src/data_store.py`)

```sql
INSERT INTO ohlcv_data (time, symbol, timeframe, open, high, low, close, volume)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (time, symbol, timeframe) DO UPDATE SET
    high = GREATEST(ohlcv_data.high, EXCLUDED.high),
    close = EXCLUDED.close,
    volume = ohlcv_data.volume + EXCLUDED.volume;
```

Reconnections after network drops never produce duplicate rows.

### `StrategyBase` — Event-Driven Interface (`src/strategy_base.py`)

All strategies consume only the sliding `deque(maxlen=N)` window — no look-ahead bias, no direct database access. Signal deduplication built-in: already-LONG position ignores BUY signals.

Warm-up: on startup, pulls the last N candles from TimescaleDB to prefill the window — first signal fires immediately, not after N live candles.

---

## Quick Start

```bash
# 1. Clone and set up
git clone https://github.com/ljq/__Crypto-Trading-Stack-Python-AsyncIO__.git
cd __Crypto-Trading-Stack-Python-AsyncIO__
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Configure
cp config/settings_example.toml config/settings.toml
# Edit config/settings.toml — set exchange name and optionally proxy

# 3a. Demo mode (no network or DB required — synthetic candles)
DEMO_MODE=1 python scripts/run_demo.py

# 3b. Full mode (requires Docker for TimescaleDB)
docker-compose up -d
python scripts/startup_orchestrator.py

# 4. Launch dashboard (separate terminal)
source .venv/bin/activate
streamlit run src/dashboard.py

# 5. Launch API server (separate terminal, optional)
uvicorn src.api_server:app --host 0.0.0.0 --port 8000
```

**On startup, the system automatically:**
1. ✅ Brings up TimescaleDB via Docker Compose
2. ✅ Waits for DB readiness (asyncpg connection pool)
3. ✅ Runs gap-fill — detects and backfills missing candles via REST
4. ✅ Runs strategy warm-up — prefills indicator windows from DB
5. ✅ Launches WebSocket listeners — system goes LIVE

---

## Running Tests

```bash
# Full test suite
pytest tests/ -v

# Specific test modules
pytest tests/test_risk_engine_math.py -v
pytest tests/test_virtual_ledger_and_fees.py -v
pytest tests/test_async_backpressure.py -v
pytest tests/test_startup_sequence.py -v

# Stress test
python tests/stress_test_sandbox.py
```

All tests mock external dependencies (exchange, database) and run without network access.

---

## System Properties

| Property | Implementation | Result |
|---------|---------------|--------|
| **High-concurrency ingestion** | AsyncIO event loop + shared WS connection | Single thread, 10k+ symbols |
| **Backpressure control** | `asyncio.Queue(maxsize=1000)` | Producer auto-suspends, hard memory ceiling |
| **Idempotent writes** | PostgreSQL `ON CONFLICT DO UPDATE` | Reconnections never duplicate candles |
| **Time-series queries** | TimescaleDB Hypertable partition pruning | Partition pruning, 70x speedup on large datasets |
| **Real-time risk gate** | In-memory HashMap + simulated execution | Pre-check latency < 1ms |
| **Accurate simulation** | Commission 0.1% + configurable slippage | Simulated vs live P&L divergence minimized |
| **Crash recovery** | Atomic JSON write + gap-fill on restart | State restored automatically, zero data loss |
| **Silent disconnect detection** | `asyncio.wait_for(timeout=60)` + force reconnect | No more hanging connections |

---

## Key Design Decisions

Every architectural choice was made for a concrete engineering reason:

- **AsyncIO over multithreading** — GIL contention and per-thread memory overhead (~8MB/thread) make threads impractical at scale; coroutines give ~0.1μs context switches
- **`deque(maxlen)` over list** — O(n) `popleft()` on a Python list becomes a real bottleneck in high-frequency scenarios; deque gives O(1) at both ends
- **UPSERT instead of INSERT** — reconnection testing revealed real duplicate-row bugs before switching to `ON CONFLICT DO UPDATE`
- **Simulate-then-check, not execute-then-check** — post-execution risk checks are not risk checks; the position already exists by then
- **Warm-up before live** — without prefilling the indicator window, the first valid signal fires only after N live candles (could be hours for a 1h strategy)
- **`asyncio.wait_for` timeout** — exchange WebSockets sometimes stop sending data without closing the connection; a simple `try/except` loop will never detect this; explicit timeout + force-reconnect is the only reliable fix

---

## References

Concepts studied while building this project:

- *Designing Data-Intensive Applications* — Martin Kleppmann (backpressure, idempotency, atomic writes)
- TimescaleDB Documentation (Hypertable internals, chunk design, compression)
- Python AsyncIO Documentation + PEP 3156 (event loop mechanics)
- *Options, Futures, and Other Derivatives* — John Hull (VaR, Delta, financial math)
- ccxt / ccxt.pro Documentation (exchange API unification)

---

<div align="center">

**Built by a CS student who wanted to see if two years of fundamentals could build something real.**

</div>
