# Quantitative Trading Sandbox — Testing Guide

> This document explains the purpose, coverage, usage, and expected results for every test file in the project.

---

## Table of Contents

- [1. Environment Setup](#1-environment-setup)
- [2. Quick Run](#2-quick-run)
- [3. Test File Overview](#3-test-file-overview)
- [4. Test File Details](#4-test-file-details)
  - [4.1 test_startup_sequence.py — Full Startup Sequence Tests (48)](#41-test_startup_sequencepy)
  - [4.2 test_startup_orchestrator.py — Orchestrator Phase Tests (8)](#42-test_startup_orchestratorpy)
  - [4.3 test_async_backpressure.py — Async Backpressure & Concurrency Tests (3)](#43-test_async_backpressurepy)
  - [4.4 test_risk_engine_math.py — Risk Engine Math Tests (6)](#44-test_risk_engine_mathpy)
  - [4.5 test_virtual_ledger_and_fees.py — Virtual Ledger & Fee Tests (6)](#45-test_virtual_ledger_and_feespy)
  - [4.6 test_warm_up_and_gap_fill.py — Strategy Warm-up & Gap Alignment Tests (5)](#46-test_warm_up_and_gap_fillpy)
- [5. E2E End-to-End Test](#5-e2e-end-to-end-test)
- [6. Running Tests by Module](#6-running-tests-by-module)
- [7. Test-to-Startup-Sequence Mapping](#7-test-to-startup-sequence-mapping)

---

## 1. Environment Setup

### 1.1 Install Dependencies

```bash
# Required dependencies
pip install asyncpg pytest pytest-asyncio fastapi httpx uvicorn

# Core project dependencies (if not already installed)
pip install numpy pandas ccxt toml
```

### 1.2 Directory Structure

```
crypto-trading-stack/
├── src/                          # Source code
│   ├── config.py                 # Configuration loading
│   ├── data_store.py             # TimescaleDB storage manager
│   ├── data_fetcher.py           # Market data (REST + WebSocket)
│   ├── strategy_base.py          # Strategy base class (deque window, signal dedup)
│   ├── strategies/               # Concrete strategies
│   │   ├── ema_cross.py          # EMA golden/death cross strategy
│   │   └── bollinger_rsi.py      # Bollinger Bands + RSI strategy
│   ├── analytics.py              # Risk engine (VaR, Delta, Sharpe, MaxDD)
│   ├── paper_trading.py          # Virtual ledger (commissions, slippage, persistence)
│   ├── execution.py              # Risk gate + signal execution
│   ├── sizer.py                  # Position sizer
│   ├── sandbox.py                # Sandbox orchestrator
│   ├── api_server.py             # FastAPI service
│   ├── dashboard_state.py        # Dashboard state manager
│   └── demo_streamer.py          # Demo candle generator
├── tests/                        # Tests
│   ├── test_startup_sequence.py      # ★ Full startup sequence tests (48)
│   ├── test_startup_orchestrator.py  # ★ Orchestrator phase tests (8)
│   ├── test_async_backpressure.py    # Async backpressure tests (3)
│   ├── test_risk_engine_math.py      # Risk engine math tests (6)
│   ├── test_virtual_ledger_and_fees.py  # Ledger fee tests (6)
│   └── test_warm_up_and_gap_fill.py     # Warm-up tests (5)
├── scripts/
│   ├── startup_orchestrator.py   # ★ Startup orchestrator (implements startup sequence diagram)
│   ├── run_full_e2e.py           # E2E end-to-end test
│   └── init.sql                  # Database initialization SQL
└── config/
    └── settings.toml             # Active configuration file
```

---

## 2. Quick Run

```bash
# Run from the project root

# ▸ Run all 76 unit tests
python -m pytest tests/ -v

# ▸ Run the E2E end-to-end test (with visible terminal output)
python scripts/run_full_e2e.py

# ▸ Run a specific test file
python -m pytest tests/test_startup_sequence.py -v

# ▸ Run a specific test class
python -m pytest tests/test_startup_sequence.py::TestTimescaleDBReady -v

# ▸ Run a specific test method
python -m pytest tests/test_startup_sequence.py::TestGapFill::test_gap_fill_merge_dedup -v

# ▸ Show verbose output (including print statements)
python -m pytest tests/ -v -s

# ▸ Run only previously failed tests
python -m pytest tests/ -v --lf
```

---

## 3. Test File Overview

| Test File | Count | Source Code | Coverage |
|---|---|---|---|
| `test_startup_sequence.py` | 48 | All source modules | Five startup phases + module integration |
| `test_startup_orchestrator.py` | 8 | `startup_orchestrator.py` | Orchestrator phase functions |
| `test_async_backpressure.py` | 3 | `data_store.py`, `execution.py` | asyncio queue backpressure, flushing, risk gate race condition |
| `test_risk_engine_math.py` | 6 | `analytics.py` | VaR, Delta, Sharpe, MaxDD math |
| `test_virtual_ledger_and_fees.py` | 6 | `paper_trading.py` | Commissions, over-buy/sell, JSON persistence |
| `test_warm_up_and_gap_fill.py` | 5 | `strategy_base.py`, `ema_cross.py` | warm_up hot-start consistency |
| **Total** | **76** | | |

---

## 4. Test File Details

---

### 4.1 `test_startup_sequence.py`

**Purpose**: Comprehensive tests for the system startup sequence, covering all 5 phases and core modules.

**Run command**:
```bash
python -m pytest tests/test_startup_sequence.py -v
```

#### Test Classes and Methods

##### ① `TestTimescaleDBReady` (5) — Phase 1: DB Connection Pool

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_storage_manager_start_creates_pool` | `StorageManager.start()` creates asyncpg pool | `asyncpg.create_pool()` called, `_pool` not None, worker started |
| `test_storage_manager_stop_closes_pool` | `StorageManager.stop()` closes pool | `pool.close()` called, `_pool` → None, `_worker_task` → None |
| `test_storage_manager_reconnect_pool` | `_reconnect_pool()` reconnects after disconnect | Old pool closed, new pool created and swapped in |
| `test_queue_load_monitoring` | `queue_load` backpressure property | 0.0 when empty, 0.5 after filling 50% capacity |
| `test_is_connection_error_detection` | `_is_connection_error` exception classification | `ConnectionError`/`OSError` → True, `ValueError`/`TypeError` → False |

**Source code**: `src/data_store.py` — `StorageManager` class

**Significance**: Validates the full asyncpg connection pool lifecycle (create → health check → reconnect → close), ensuring database layer reliability at startup and runtime.

---

##### ② `TestGapFill` (6) — Phase 2: Gap-fill

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_get_last_timestamp_returns_latest` | Query last DB timestamp | Correct SQL executed, returns `datetime` |
| `test_get_last_timestamp_returns_none_when_empty` | Returns None when DB is empty | First run doesn't raise, returns None |
| `test_dataframe_to_records_conversion` | DataFrame → record tuple conversion | 8-tuple format `(ts, symbol, tf, o, h, l, c, v)` correct |
| `test_gap_fill_merge_dedup` | REST fill + WebSocket buffer merge/dedup | Dedup by `(timestamp, symbol, timeframe)`, buffer overwrites REST, ascending time order |
| `test_ensure_utc_naive_datetime` | Naive datetime → UTC conversion | UTC timezone info added |
| `test_ensure_utc_aware_datetime` | Non-UTC timezone → UTC conversion | UTC+8 20:00 → UTC 12:00 |

**Source code**: `src/data_store.py` — `get_last_timestamp()`, `dataframe_to_records()`, `_ensure_utc()`

**Significance**: Validates gap-fill logic after a disconnection restart — the system compares the last DB timestamp to current time, fetches missing candles via REST, and writes them via idempotent UPSERT (`ON CONFLICT DO UPDATE`).

---

##### ③ `TestStrategyWarmUp` (4) — Phase 3: Strategy Warm-up

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_ema_cross_warm_up_fills_window` | EMA strategy prefills deque from DB | `warm_up()` returns True, `data_window` length == `window_size` |
| `test_bollinger_rsi_warm_up` | Bollinger+RSI strategy warm-up | Different strategy type also fills window correctly |
| `test_warm_up_with_insufficient_data` | DB has fewer rows than window_size | Fills with available data (10 < 50), no error |
| `test_warm_up_then_signal_generation` | Push new candle after warm-up | `on_candle()` emits BUY/SELL/HOLD when window is full |

**Source code**: `src/strategy_base.py` — `warm_up()`, `update_candle()`, `on_candle()`

**Significance**: Validates strategy hot-start — preloads historical candles into the `deque` window, eliminating the cold-start blind spot. After restart, the first signal fires immediately without waiting N live candles.

---

##### ④ `TestSystemReady` (3) — Phase 4: System Ready

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_sandbox_run_produce_consume_lifecycle` | `TradingSandbox.run()` producer/consumer orchestration | `asyncio.gather` runs correctly, `market_streamer_connected` is True |
| `test_heartbeat_stale_detection` | Heartbeat detection (dead man's switch) | 1m timeframe: stale after 3 min no data; 1h timeframe: fresh within 1 hour |
| `test_panic_stop_blocks_signal_processing` | Emergency stop mechanism | `panic_stop=True` causes signals to be REJECTED, ledger balance unchanged |

**Source code**: `src/sandbox.py`, `src/execution.py` — `is_candle_stale()`, `TradingSandbox`

**Significance**: Validates that `asyncio.gather(listeners, processor, risk_monitor)` event loop orchestration works correctly, and that heartbeat detection and emergency stop safety mechanisms are effective.

---

##### ⑤ `TestFullStartupSequence` (2) — Full Integration Tests

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_full_startup_create_pool_gap_fill_warm_up_run` | Simulates full startup sequence 1→2→3→4 | Pool creation → gap-fill timestamp query → strategy window filled → RiskEngine initialized |
| `test_startup_with_empty_db_cold_start` | Empty DB cold start | `warm_up()` returns False, window empty, insufficient candles don't trigger signals |

**Significance**: End-to-end simulation of the full startup flow from DB connection to strategy ready, validating correctness when all phases are chained together.

---

##### ⑥ `TestStorageManagerBulkUpsert` (3) — Bulk Write & Retry

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_bulk_upsert_generates_correct_sql` | UPSERT SQL generation | Contains `ON CONFLICT`, `DO UPDATE`, `EXCLUDED.open` |
| `test_bulk_upsert_with_retry_on_connection_error` | Auto-retry on connection error | 1st attempt fails → reconnect → 2nd attempt succeeds |
| `test_bulk_upsert_retry_exhausted_raises` | Raises after retries exhausted | `max_retries=2` all fail → raises `ConnectionError` |

**Source code**: `src/data_store.py` — `_bulk_upsert()`, `_bulk_upsert_with_retry()`

**Significance**: Validates the `INSERT ... ON CONFLICT DO UPDATE` (UPSERT) idempotent SQL format and the auto-retry + connection pool rebuild mechanism after a network disconnect.

---

##### ⑦ `TestAPIServer` (7) — FastAPI Endpoint Tests

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_health_endpoint` | `GET /health` | Returns 200 with `{"status": "ok"}` |
| `test_portfolio_endpoint_no_state` | `GET /api/portfolio` | Returns `balances`, `total_equity_usdt` fields |
| `test_risk_endpoint` | `GET /api/risk` | Returns `total_delta`, `max_delta_limit` fields |
| `test_signals_endpoint` | `GET /api/signals` | Returns `signals` list |
| `test_equity_endpoint` | `GET /api/equity` | Returns `series` equity curve |
| `test_status_endpoint` | `GET /api/status` | Returns `market_streamer`, `database` status |
| `test_panic_endpoint_set_and_reset` | `POST /api/panic` | Triggers and resets emergency stop |

**Source code**: `src/api_server.py`

**Significance**: Validates that all 6 REST API endpoints consumed by the frontend dashboard return the correct data format, and that the emergency stop POST endpoint works correctly.

---

##### ⑧ `TestSignalDedup` (2) — Signal Deduplication

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_dedup_already_long_blocks_buy` | BUY while already LONG | Converted to HOLD, reason contains `dedup_already_long` |
| `test_dedup_already_short_blocks_sell` | SELL while already SHORT | Converted to HOLD, reason contains `dedup_already_short` |

**Source code**: `src/strategy_base.py` — position state lock in `update_candle()`

**Significance**: Ensures strategies do not open duplicate positions in the same direction (e.g., no re-buying when already long), preventing capital waste and compounding risk.

---

##### ⑨ `TestSizer` (4) — Position Sizing

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_size_position_with_stop_loss` | Position sizing with explicit stop-loss | `amount = (equity × risk%) / abs(entry - stop_loss)` |
| `test_size_position_with_default_stop` | Default stop when none specified | `sl = entry × (1 - default_sl_pct)` |
| `test_size_position_hold_returns_zero` | HOLD signal → zero position | No trade |
| `test_size_position_sell_with_stop` | SELL signal position sizing | Stop loss above entry price |

**Source code**: `src/sizer.py` — `size_position()`

**Significance**: Validates the fixed-risk position sizing formula — computes the correct position size based on account equity, risk percentage, and stop-loss distance.

---

##### ⑩ `TestDashboardState` (4) — Dashboard State

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_append_signal_records` | Signal record append and cap | `deque(maxlen=50)` holds at most 50 records |
| `test_append_equity_snapshot` | Equity snapshot append and cap | Old data automatically evicted when cap exceeded |
| `test_get_recent_signals_list_serializable` | Signal list JSON serialization | Contains ISO timestamp, `json.dumps` succeeds |
| `test_get_equity_series_format` | Equity curve format | Matches frontend Plotly requirements: `{timestamp, total_equity}` |

**Source code**: `src/dashboard_state.py` — `DashboardBackendState`

**Significance**: Validates that the dashboard backend state manager produces data formats compatible with the Streamlit/Plotly frontend rendering requirements.

---

##### ⑪ `TestRiskGateIntegration` (3) — Risk Gate Integration

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_process_signal_with_sizer_integration` | Sizer auto-fills position size | `amount=0` with `sizer_enabled=True` auto-computes |
| `test_process_signal_reject_exceeds_max_delta` | Rejected when max_delta exceeded | Current exposure + new order > limit → returns `ok=False` |
| `test_process_signal_hold_always_passes` | HOLD signal skips risk check | Passes through without Delta check |

**Source code**: `src/execution.py` — `process_signal()`

**Significance**: Validates the risk gate pre-trade check logic — whether new exposure exceeds `max_delta`, and whether the sizer integration correctly auto-fills position sizes.

---

##### ⑫ Additional Helper Tests (5)

| Test Class | Count | Coverage |
|---|---|---|
| `TestDemoStreamer` | 1 | Demo mode candle stream produces DataFrames in the expected format |
| `TestVirtualLedgerSlippage` | 2 | BUY slippage raises execution price; SELL slippage lowers it |
| `TestRiskEngineSyncFromLedger` | 2 | `sync_from_ledger` maps ledger balances to RiskEngine positions; USDT price set to 1.0 |

---

### 4.2 `test_startup_orchestrator.py`

**Purpose**: Tests each phase function in `scripts/startup_orchestrator.py` in isolation.

**Run command**:
```bash
python -m pytest tests/test_startup_orchestrator.py -v
```

#### ① `TestStage0DockerCompose` (2) — Phase 0: Docker Orchestration

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_skip_docker_returns_true` | `skip=True` bypasses Docker | Returns True, no `docker-compose` invoked |
| `test_missing_compose_file_returns_false` | `docker-compose.yml` not found | Returns False (safe degradation) |

---

#### ② `TestStage2GapFill` (3) — Phase 2: Gap-fill

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_gap_fill_skips_when_no_storage` | `storage=None` | Returns 0 |
| `test_gap_fill_skips_when_no_history` | First run, no history | Returns 0 (no fill needed) |
| `test_gap_fill_fetches_and_writes_records` | Gap exists, REST fetch + write | Returns 3, `push_records` called |

---

#### ③ `TestStage3WarmUp` (3) — Phase 3: Strategy Warm-up

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_warm_up_fills_strategy_windows` | DB has data, fills deque | `warmed=1`, `data_window` length == `window_size` |
| `test_warm_up_cold_start_on_empty_db` | Empty DB cold start | `warmed=0`, window empty |
| `test_warm_up_multiple_strategies` | Multiple strategies warm up independently | `warmed=2`, each window correct |

**Significance**: Specifically validates the three independently testable phase functions in `startup_orchestrator.py`. Phase 1 (requires a real DB) and Phase 4 (requires a running asyncio event loop) are covered via mocks in `test_startup_sequence.py`.

---

### 4.3 `test_async_backpressure.py`

**Purpose**: Async concurrency and backpressure mechanism tests.

**Run command**:
```bash
python -m pytest tests/test_async_backpressure.py -v
```

| Test Class | Test Method | Tests | Key Assertions |
|---|---|---|---|
| `TestQueueBackpressure` | `test_queue_put_blocks_when_full` | `asyncio.Queue(maxsize=2)` blocks put when full | put is blocked until consumer removes an item |
| `TestStorageManagerFlushInterval` | `test_flush_by_interval_with_small_buffer` | Flush triggers even when buffer not full | `(elapsed >= flush_interval) and buffer non-empty` → triggers flush |
| `TestRiskGateNoRaceCondition` | `test_process_signal_sequential_delta_check` | Sequential Delta check in risk gate | After 1st passes delta=25000, 2nd exceeds limit and is rejected |

**Source code**: `src/data_store.py`, `src/execution.py`

**Significance**:
- **Backpressure**: validates that `asyncio.Queue(maxsize=N)` correctly suspends producers under high-frequency data streams, preventing OOM
- **Flushing**: validates that StorageManager triggers writes even when the buffer isn't full, once `flush_interval` has elapsed
- **Race condition**: validates that sequential Delta accumulation is consistent when processing multiple signals in order

---

### 4.4 `test_risk_engine_math.py`

**Purpose**: Stress tests for risk engine math.

**Run command**:
```bash
python -m pytest tests/test_risk_engine_math.py -v
```

| Test Class | Test Method | Tests | Key Assertions |
|---|---|---|---|
| `TestRiskEngineVar` | `test_var_95_percentile` | 95% confidence historical VaR | VaR == 5th percentile portfolio P&L (accurate to 1e-6) |
| | `test_var_empty_positions_returns_zero` | VaR with no positions | Returns 0.0 |
| `TestRiskEngineDelta` | `test_total_delta_responds_to_position_change` | Delta exposure | 1 BTC×50000=50000, 2 BTC=100000, -0.5 BTC=-25000 |
| `TestRiskEngineSharpeMaxDD` | `test_sharpe_negative_returns` | Sharpe with negative returns | Sharpe < 0 |
| | `test_max_drawdown_extreme` | Extreme drawdown MaxDD | +10%, +10%, -50% → equity 0.605, MaxDD ≈ -50% |
| | `test_max_drawdown_log_returns` | Log returns equivalence | Consistent with simple returns result |

**Source code**: `src/analytics.py` — `RiskEngine`, `_compute_log_returns()`

**Significance**: Uses synthetic extreme price sequences to validate the mathematical correctness of all four core risk metrics: VaR, Delta, Sharpe Ratio, and MaxDD.

---

### 4.5 `test_virtual_ledger_and_fees.py`

**Purpose**: Stress tests for virtual ledger and commission logic.

**Run command**:
```bash
python -m pytest tests/test_virtual_ledger_and_fees.py -v
```

| Test Method | Tests | Key Assertions |
|---|---|---|
| `test_fee_formula_buy` | BUY commission formula | `deducted = Notional × (1 + Fee)`, correct balance and position |
| `test_fee_formula_sell` | SELL commission formula | `received = Notional × (1 - Fee)`, correct balance |
| `test_over_buy_raises` | Insufficient funds for buy | Raises `ValueError("Insufficient virtual funds")`, balance unchanged |
| `test_over_sell_raises` | Insufficient position for sell | Raises `ValueError("Insufficient virtual position")`, position unchanged |
| `test_json_persistence_after_each_trade` | JSON persistence after each trade | File exists, balance correct, recoverable after restart |
| `test_complex_buy_then_sell_round_trip` | Full buy-then-sell cycle | Precise cash and position after both trades |

**Source code**: `src/paper_trading.py` — `VirtualLedger`, `TradeRecord`

**Significance**: Validates the virtual ledger's double-entry bookkeeping (debit/credit), commission formula, exception guards (insufficient funds/position), and JSON persistence/restore functionality.

---

### 4.6 `test_warm_up_and_gap_fill.py`

**Purpose**: Focused tests for strategy warm-up and gap alignment (separate from the startup sequence tests).

**Run command**:
```bash
python -m pytest tests/test_warm_up_and_gap_fill.py -v
```

| Test Class | Test Method | Tests | Key Assertions |
|---|---|---|---|
| `TestStrategyWarmUp` | `test_warm_up_fills_data_window` | Load candles from storage into deque | Window length == min(window_size, data count) |
| | `test_warm_up_empty_storage_returns_false` | No data in storage | Returns False, window empty |
| | `test_warm_up_no_fetch_interface_returns_false` | Storage missing fetch interface | Graceful degradation, returns False |
| | `test_indicators_after_warm_up_first_candle` | Signal on first candle after warm-up | Full window → `on_candle` computes EMA and emits signal |
| `TestWarmUpIndicatorConsistency` | `test_warm_up_then_one_candle_same_as_full_feed` | Warm-up vs cold-start consistency | Both methods produce the same signal action for the last candle |

**Source code**: `src/strategy_base.py` — `warm_up()`

**Significance**: Specifically validates **indicator calculation consistency** between warm-up and cold-start (feeding every candle from scratch) — the key test ensuring warm-up introduces no calculation bias.

---

## 5. E2E End-to-End Test

**File**: `scripts/run_full_e2e.py`

**Run command**:
```bash
python scripts/run_full_e2e.py
```

**Coverage (11 modules)**:

| # | Module | Tests |
|---|---|---|
| 1 | Configuration loading | Load `settings.toml`, validate exchange/symbol/risk params |
| 2 | Virtual ledger | Initialize → buy → sell → slippage → JSON persistence |
| 3 | Strategy warm-up | EMACross init → warm_up → push candle → signal |
| 4 | Risk engine | Delta exposure, Sharpe ratio, MaxDD, VaR stress comparison |
| 5 | Position sizing | Fixed-risk model BUY/SELL size computation |
| 6 | Execution layer | Risk gate pass/reject (Delta over limit) |
| 7 | Strategy backtest | SMA crossover signals → P&L backtest → cumulative NAV |
| 8 | Data fetching | REST latest price / candles (requires network, skippable) |
| 9 | Async backpressure | `asyncio.Queue(maxsize=5)` produce 50 → consume 50 |
| 10 | Storage integration | TimescaleDB write + read back (requires DSN, skippable) |
| 11 | API integration | FastAPI `/api/portfolio` + `/api/risk` endpoints |

**Output format**: Each step shows `[✓]` or `[✗]` for quick issue identification.

---

## 6. Running Tests by Module

Run tests precisely targeting the module you care about:

```bash
# Database connection pool only
python -m pytest tests/test_startup_sequence.py::TestTimescaleDBReady -v

# Gap-fill only
python -m pytest tests/test_startup_sequence.py::TestGapFill -v

# Strategy warm-up only
python -m pytest tests/test_startup_sequence.py::TestStrategyWarmUp tests/test_warm_up_and_gap_fill.py -v

# Risk gate only
python -m pytest tests/test_startup_sequence.py::TestRiskGateIntegration tests/test_async_backpressure.py::TestRiskGateNoRaceCondition -v

# Risk engine math only
python -m pytest tests/test_risk_engine_math.py -v

# Virtual ledger only
python -m pytest tests/test_virtual_ledger_and_fees.py tests/test_startup_sequence.py::TestVirtualLedgerSlippage -v

# API endpoints only
python -m pytest tests/test_startup_sequence.py::TestAPIServer -v

# Startup orchestrator only
python -m pytest tests/test_startup_orchestrator.py -v

# Signal dedup and position sizing only
python -m pytest tests/test_startup_sequence.py::TestSignalDedup tests/test_startup_sequence.py::TestSizer -v
```

---

## 7. Test-to-Startup-Sequence Mapping

The diagram below shows how each test file maps to the five startup phases:

```
  Startup Sequence Diagram                 Corresponding Tests
  ════════════════════════                 ═══════════════════

  ┌─────────────────┐
  │ Phase 0:         │  ──→  TestStage0DockerCompose (test_startup_orchestrator.py)
  │ Docker Compose   │        • skip mode
  │ Up               │        • compose file missing
  └────────┬────────┘
           │
  ┌────────▼────────┐
  │ Phase 1:         │  ──→  TestTimescaleDBReady (test_startup_sequence.py)
  │ TimescaleDB      │        • asyncpg.create_pool() create/close/reconnect
  │ Ready            │        • queue load monitoring
  │ asyncpg pool     │        • connection error classification
  └────────┬────────┘
           │
  ┌────────▼────────┐
  │ Phase 2:         │  ──→  TestGapFill (test_startup_sequence.py)
  │ Gap-fill         │  ──→  TestStage2GapFill (test_startup_orchestrator.py)
  │ REST + UPSERT    │  ──→  TestStorageManagerBulkUpsert (test_startup_sequence.py)
  │                  │        • timestamp query, merge/dedup, UPSERT SQL, retry
  └────────┬────────┘
           │
  ┌────────▼────────┐
  │ Phase 3:         │  ──→  TestStrategyWarmUp (test_startup_sequence.py)
  │ Strategy Warm-up │  ──→  TestStage3WarmUp (test_startup_orchestrator.py)
  │ deque prefill    │  ──→  TestStrategyWarmUp (test_warm_up_and_gap_fill.py)
  │                  │  ──→  TestWarmUpIndicatorConsistency (test_warm_up_and_gap_fill.py)
  │                  │        • EMA/Bollinger window fill, cold start, consistency
  └────────┬────────┘
           │
  ┌────────▼────────┐
  │ Phase 4:         │  ──→  TestSystemReady (test_startup_sequence.py)
  │ System Ready     │  ──→  TestFullStartupSequence (test_startup_sequence.py)
  │ asyncio.gather   │  ──→  TestAPIServer (test_startup_sequence.py)
  │ WebSocket        │  ──→  TestQueueBackpressure (test_async_backpressure.py)
  │ FastAPI          │        • Sandbox lifecycle, heartbeat, panic, API endpoints, backpressure
  └─────────────────┘

  ──── Cross-cutting Concerns ────

  Risk engine math    ──→  TestRiskEngineVar / TestRiskEngineDelta / TestRiskEngineSharpeMaxDD
  Virtual ledger      ──→  TestVirtualLedgerFeesAndPersistence / TestVirtualLedgerSlippage
  Signal dedup        ──→  TestSignalDedup
  Position sizing     ──→  TestSizer
  Risk gate           ──→  TestRiskGateIntegration / TestRiskGateNoRaceCondition
  Dashboard state     ──→  TestDashboardState
  RiskEngine sync     ──→  TestRiskEngineSyncFromLedger
  Demo mode           ──→  TestDemoStreamer
```

---

## Appendix: Frequently Asked Questions

### Q1: `ModuleNotFoundError: No module named 'asyncpg'`
```bash
pip install asyncpg
```

### Q2: `ModuleNotFoundError: No module named 'fastapi'`
```bash
pip install fastapi httpx
```

### Q3: `Unknown pytest.mark.asyncio` warning
```bash
pip install pytest-asyncio
```
The warning disappears after installation. It does not affect test execution.

### Q4: How do I see only failing tests?
```bash
python -m pytest tests/ -v --tb=short  # compact error output
python -m pytest tests/ -v --lf         # re-run only previously failed tests
python -m pytest tests/ -v -x           # stop at the first failure
```

### Q5: Storage integration test shows "skipped"?
Configure `timescale_dsn` in `config/settings.toml` and start Docker:
```toml
[storage]
timescale_dsn = "postgresql://user:pass@localhost:5432/trading"
```
Then run:
```bash
docker-compose up -d
```
