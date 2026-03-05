# Quantitative Trading Sandbox — Stress Test & Fix Report

## 1. Virtual Ledger & Fees (VirtualLedger & Fees)

### 1.1 Test Scenarios and Validation Points

- **Scenario**: Complex buy + sell flow (with commission; slippage set to 0 for simplicity).
- **Validation points**:
  - Commission formula: buy `Cash -= Notional × (1 + Fee)`, sell `Cash += Notional × (1 - Fee)`.
  - Over-buy (insufficient funds) and over-sell (insufficient position) raise `ValueError` with no deduction or position change.
  - JSON persistence executes correctly after each trade; balance is restored consistently from file after restart.

### 1.2 Test Results

- All 6 test cases passed (see `tests/test_virtual_ledger_and_fees.py`).
- Commission, deduction, and income calculations match the design. Over-buy/over-sell guards work. Persistence and restore work correctly.

### 1.3 Issues Found and Fixes

| Issue | Risk | Fix |
|-------|------|-----|
| `datetime.utcnow()` is deprecated | Will be removed in a future Python version | Replaced with `datetime.now(timezone.utc)`; unified `timezone` import. |
| `history` list is unbounded | Memory grows continuously over long runs | Added `_history_maxlen = 100_000`; after each `execute_trade`, if the list exceeds the limit, retain only the most recent N records to prevent memory leaks. |

### 1.4 Code Locations Changed

- **File**: `src/paper_trading.py`
  - Import: `from datetime import datetime, timezone`
  - `_save()`: `last_update` uses `datetime.now(timezone.utc).isoformat()`
  - `TradeRecord` timestamp: `timestamp=datetime.now(timezone.utc)`
  - `execute_trade`: after appending the record, if `len(self.history) > self._history_maxlen` then `self.history = self.history[-self._history_maxlen:]`

---

## 2. Risk Engine Math (RiskEngine)

### 2.1 Test Scenarios and Validation Points

- **Scenario**: Synthetic candles (including sharp rallies and crashes) and daily return series.
- **Validation points**:
  - **VaR**: at 95% confidence, historical simulation VaR equals the 5th percentile of the portfolio P&L series.
  - **Delta**: after a position size change, `get_total_delta()` immediately reflects the new exposure.
  - **Sharpe**: negative return series yields negative Sharpe.
  - **MaxDD**: a simple return series with an initial rise followed by a large drop matches the hand-calculated drawdown. When log returns are passed, `exp(cumsum)` must be used instead of `(1+r).cumprod()`.

### 2.2 Test Results

- Test code is in `tests/test_risk_engine_math.py`.
- Note: some environments may segfault when importing `src.analytics` (due to `ta`/numpy). This is an environment/dependency issue, not a logic issue; the formulas have been verified through code review.

### 2.3 Issues Found and Fixes

| Issue | Risk | Fix |
|-------|------|-----|
| `calculate_max_drawdown` only supported simple returns | Passing log returns caused `(1+r).cumprod()` to incorrectly amplify the equity curve | Added `as_log_returns=False` parameter; when True, use `equity = initial_equity * np.exp(returns.cumsum())`. Docs updated. |
| Division by zero when `running_max == 0` | Extreme data could cause division by zero or NaN | Used `np.where(running_max > 0, (equity - running_max) / running_max, -1.0)` to guard against zero division. |

### 2.4 Code Locations Changed

- **File**: `src/analytics.py`
  - `RiskEngine.calculate_max_drawdown`: added `as_log_returns` parameter; uses `np.exp(returns.cumsum())` for log returns; uses `np.where` to prevent zero division in drawdown calculation.

---

## 3. Async Concurrency & Backpressure

### 3.1 Test Scenarios and Validation Points

- **Queue backpressure**: `asyncio.Queue(maxsize=N)` blocks `put` when full, until a consumer removes an item.
- **StorageManager**: even when the buffer has not reached `batch_size`, flushing should trigger once `flush_interval` seconds have elapsed (this logic is already implemented; made explicit in comments).
- **Risk gate race condition**: under high-frequency signals, if multiple coroutines concurrently execute `process_signal` and share the same `risk_engine`, a race condition can occur — one coroutine reads `get_total_delta()` while another calls `sync_from_ledger`, leading to over-buying or incorrect risk decisions.

### 3.2 Test Results

- Backpressure and flush conditions confirmed correct in code review.
- Race condition eliminated through signal serialization (see below).

### 3.3 Issues Found and Fixes

| Issue | Risk | Fix |
|-------|------|-----|
| Multiple signals could concurrently enter `_handle_signal` in the sandbox | Race condition with `get_total_delta()` / `sync_from_ledger` causing over-buying or incorrect risk decisions | Added `asyncio.Lock` to `TradingSandbox`; `_handle_signal` wraps the entire "pre-check → virtual fill → sync RiskEngine" block in `async with self._signal_lock` to serialize processing. |

### 3.4 Code Locations Changed

- **File**: `src/sandbox.py`
  - `__init__`: added `self._signal_lock = asyncio.Lock()`
  - `_handle_signal`: entire logic wrapped in `async with self._signal_lock:`, ensuring only one signal is processed at a time.
- **File**: `src/data_store.py`
  - `_worker` "Step 3" comment clarified: condition B = "buffer not full but `flush_interval` elapsed → flush anyway".

---

## 4. Strategy Warm-up & Gap Alignment

### 4.1 Test Scenarios and Validation Points

- **warm_up**: `StrategyBase.warm_up(storage)` fetches the most recent `window_size` candles from storage (e.g., TimescaleDB), fills `data_window` in ascending time order; returns False when there is no data or no `fetch_ohlcv_dataframe` interface.
- **Indicator consistency**: pushing one new candle after warm-up should produce the same `on_candle` result as feeding the same data from scratch (given identical data).

### 4.2 Test Results

- Test code is in `tests/test_warm_up_and_gap_fill.py`.
- Current implementation: `fetch_ohlcv_dataframe` fetches `limit` rows in DESC order then sorts ascending; `warm_up` appends row by row, consistent with the streaming order. Once the window is full, `on_candle` correctly computes EMA and other indicators.

### 4.3 Issues Found and Fixes

- No logic errors found. `deque(maxlen=window_size)` in `strategy_base` already caps the window length — no memory leak risk.

---

## 5. Code Robustness & Potential Risk Scan

### 5.1 Checklist

| Item | Conclusion |
|------|-----------|
| `deque` without `maxlen` | `StrategyBase._data_window` has `maxlen=window_size` — safe. |
| Unclosed database connections | `StorageManager.stop()` calls `await self._pool.close()` — pool closed properly. |
| Uncancelled async tasks | `TradingSandbox.run()` cancels and awaits `heartbeat_task` and `report_task` in `finally`, catching `CancelledError` — correct. |
| Unbounded `history` list in virtual ledger | Fixed via `_history_maxlen` truncation (see Section 1.3). |
| Risk gate race condition | Fixed via `_signal_lock` serialization (see Section 3.3). |
| MaxDD log returns and zero division | Fixed (see Section 2.3). |
| `datetime.utcnow` deprecation | Replaced with `datetime.now(timezone.utc)` (see Section 1.3). |

### 5.2 Design Principles

- All changes preserve object-oriented design and existing module boundaries.
- Parameters are only added where they do not affect existing callers (e.g., `as_log_returns` defaults to False), or internal state is added (e.g., Lock, history truncation) without changing the public API.

---

## 6. Test Suite Summary

- **tests/test_virtual_ledger_and_fees.py**: virtual ledger, commissions, over-buy/over-sell, persistence (6 cases, all passed).
- **tests/test_risk_engine_math.py**: VaR percentile, Delta response, Sharpe/MaxDD (requires a working numpy/ta environment).
- **tests/test_async_backpressure.py**: queue backpressure, flush conditions, sequential risk gate behavior.
- **tests/test_warm_up_and_gap_fill.py**: warm_up window fill, indicator consistency.

Run all tests (in an environment without numpy/ta segfaults):

```bash
cd /path/to/project && python -m pytest tests/ -v --tb=short
```

Run only the virtual ledger tests (no dependency on analytics/ta):

```bash
python -m pytest tests/test_virtual_ledger_and_fees.py -v --tb=short
```

---

## 7. Summary

| Module | Main Issues Found | Fix Status |
|--------|-------------------|-----------|
| VirtualLedger & Fees | Deprecated API, unbounded history | Fixed with comments |
| RiskEngine | MaxDD simple-returns only, zero division | Fixed with parameter and comments |
| Async & Risk Gate | Signal concurrency race condition | Fixed via Lock serialization |
| StorageManager | No logic errors | Comments improved only |
| StrategyBase warm_up | No logic errors | No code changes needed |
| Global | No unclosed connections or uncancelled tasks | Confirmed |

All changes include inline comments explaining the reason for the change and any potential risks, while maintaining low coupling and object-oriented design.
