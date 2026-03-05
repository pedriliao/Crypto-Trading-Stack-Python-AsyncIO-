# Crypto Market Signal Analysis System — Project Review

This document reviews the current project status and implementation details across four dimensions: **progress milestones**, **logic chain**, **technical details**, and **tech stack inventory** — providing a reference for reviewing project progress and design decisions.

---

## 1. Progress Milestones (Status Mapping)

### 1.1 Where are we now?

Overall status: **MVP largely complete — some components still pending**:

- The main pipeline — **data ingestion → indicator computation → signal generation → backtest P&L → visualization** — is fully operational.
- **Background polling loop (main_loop)** is not yet implemented; the README still marks it as "pending."
- **Storage** is CSV-only; SQLite is a placeholder. **Indicators** are SMA + RSI for signals; MACD is reserved in config only.

### 1.2 Module Implementation Status

| Module | File | Status | Notes |
|--------|------|--------|-------|
| **Config Loading** | `src/config.py` | ✅ Implemented (MVP) | TOML load; nested dataclasses; proxy/exchange/indicator/storage/polling all supported |
| **Data Fetching** | `src/data_fetcher.py` | ✅ Implemented (MVP) | ccxt wrapper; OHLCV + Ticker; proxy support; spot default; simple polling demo included |
| **Technical Analysis & Backtest** | `src/analytics.py` | ✅ Implemented (MVP) | SMA/RSI; SMA cross signals; log-return backtest; P&L curve; MACD not yet wired |
| **Data Storage** | `src/storage.py` | ⚠️ Partial | CSV read/write/append implemented; SQLite: all four methods raise `NotImplementedError` |
| **Visualization** | `src/dashboard.py` | ✅ Implemented (MVP) | Streamlit + Plotly: candlestick, SMA, RSI, buy/sell markers, P&L comparison, sidebar controls, caching |
| **Background Polling** | `main_loop.py` | ❌ Not implemented | File does not exist; README describes it as periodic fetch + compute + write |

### 1.3 Planned / Placeholder / Known Issues

- **Design / documentation only**
  - `main_loop.py`: periodic fetch → compute indicators → write to storage — described in README, code not written.
  - MACD: parameters reserved in `config` and README; `analytics.py` does not compute it and it does not participate in signal generation.
  - Multi-indicator strategies (Bollinger Bands, KDJ, CCI), machine learning signals, WebSocket, multi-pair, PostgreSQL/message queue, cloud deployment — all listed under "future phases" in README.

- **Implementation placeholders**
  - `storage.py`: when `backend = "sqlite"`, the four methods `_save_ohlcv_sqlite`, `_save_indicators_sqlite`, `_load_ohlcv_sqlite`, `_load_indicators_sqlite` all `raise NotImplementedError`.

- **Testing & robustness**
  - `test_data_fetcher.py`: connectivity, OHLCV, live-price tests; retry logic; fallback to default config when no config file found.
  - `test_analytics.py`: depends on a live OHLCV fetch to run the full backtest and print a summary.
  - No PyTorch, Jenkins, or Gradle. No closures or advanced decorator patterns beyond Streamlit caching (`@st.cache_data`) and standard `@dataclass`.

---

## 2. Logic Chain Breakdown

### 2.1 Data Flow: from Input to Final Output

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ 1. Configuration                                                              │
│    config/settings.toml → load_config() → AppConfig (Exchange/MarketData/   │
│    Indicator/Polling/Storage)                                                │
└─────────────────────────────────────────────────────────────────────────────┘
                                        │
                                        ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ 2. Data Fetching (data_fetcher.MarketDataClient)                             │
│    ccxt exchange (public API) → fetch_ohlcv(symbol, timeframe, limit)       │
│    → DataFrame: [timestamp, open, high, low, close, volume], index=datetime │
└─────────────────────────────────────────────────────────────────────────────┘
                                        │
                                        ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ 3. Technical Analysis & Signals (analytics.StrategyBacktester)               │
│    3.1 compute_indicators_and_signals(ohlcv_df)                              │
│        • SMA_Fast = close.rolling(sma_fast).mean()                           │
│        • SMA_Slow = close.rolling(sma_slow).mean()                           │
│        • RSI = ta.momentum.RSIIndicator(close, rsi_period).rsi()            │
│        • Signal = 1 if SMA_Fast > SMA_Slow, else -1                         │
│        • Strategy_Position = Signal.diff()  (1=buy point, -1=sell point)    │
│        • dropna() removes the first slow_window rows                         │
│    3.2 compute_backtest_pnl(df_with_signals)                                 │
│        • Log_Returns = log(close/close.shift(1))                            │
│        • Strategy_Returns = Signal.shift(1) * Log_Returns                    │
│        • Cumulative_PnL = exp(cumsum(Strategy_Returns))                     │
│        • Benchmark_PnL = exp(cumsum(Log_Returns))                           │
└─────────────────────────────────────────────────────────────────────────────┘
                                        │
                                        ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ 4. Storage (storage.MarketDataStorage) — CSV only currently                 │
│    save_ohlcv(ohlcv_df) → data/ohlcv.csv                                    │
│    save_indicators(indicators_df) → data/indicators.csv                     │
│    (Dashboard currently does "live fetch + compute" — does not require       │
│     stored files)                                                            │
└─────────────────────────────────────────────────────────────────────────────┘
                                        │
                                        ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│ 5. Visualization (dashboard.py)                                              │
│    load_and_process_data(): fetch OHLCV → temp AppConfig (indicator params) │
│    → StrategyBacktester.run_full_backtest() → single DataFrame              │
│    → Plotly: candlestick + SMA + buy/sell markers + RSI subplot +           │
│              P&L curve + data table + statistics                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

**Note**: There is currently no `main_loop`, so the automated "periodic fetch → compute → write to CSV" pipeline is not implemented. The Dashboard performs an **on-demand exchange request + immediate backtest** on every refresh and does not depend on local CSV history.

### 2.2 Algorithmic Consistency: Core Logic

- **Signal rules (single source of truth)**
  - Only **SMA crossover** drives trade signals — "signal definition is unique":
    - Fast > Slow → `Signal = 1` (long/hold); Fast < Slow → `Signal = -1` (short/exit long).
  - Actual trade points come from the **first difference of Signal**: `Strategy_Position = Signal.diff()` — only the crossover bar produces +1 (buy) or -1 (sell).

- **Backtest consistency**
  - **Previous bar's signal determines the current bar's return**: `Strategy_Returns = Signal.shift(1) * Log_Returns` — avoids look-ahead bias.
  - **Return measure**: log returns accumulated via `cumsum` and converted to a wealth index (starting at 1.0) — matches standard quant backtest convention.
  - **Benchmark**: buy-and-hold (`Benchmark_PnL`) uses the same price series — directly comparable.

- **RSI's role**
  - RSI is computed and displayed (with overbought/oversold zones), but **does not participate in signal generation**. The README-described "RSI < 30 buy / > 70 sell" logic is not implemented in the current code — a minor gap between documentation and implementation.

---

## 3. Technical Deep Dive

### 3.1 Data Structures and Coding Patterns

- **Configuration layer**
  - **TOML → nested dataclasses**: `AppConfig` aggregates `ExchangeConfig`, `MarketDataConfig`, `IndicatorConfig`, `PollingConfig`, `StorageConfig`.
  - No relational normal forms; configuration is a static key-value + type structure, constrained with `pathlib.Path`, `Literal["csv","sqlite"]`, etc.

- **Core data flow**
  - **The single core data structure is a pandas DataFrame**:
    - Columns: `timestamp, open, high, low, close, volume` (OHLCV); extended with `SMA_Fast, SMA_Slow, RSI, Signal, Strategy_Position, Log_Returns, Strategy_Returns, Cumulative_PnL, Benchmark_PnL`.
  - Index: `datetime` (converted from `timestamp` for Plotly compatibility and storage).
  - No custom dict mappings for business logic; the list-of-lists from ccxt is converted to a DataFrame in exactly one place, then accessed by column name throughout.

- **Storage**
  - CSV: row-append (`mode="a"` / `"w"`); `header=not(append and path.exists())` prevents duplicate headers.
  - SQLite: not implemented — interface and config only.

### 3.2 Implementation Patterns

- **Decorators**
  - **Streamlit**: `@st.cache_data(ttl=60)` on `load_and_process_data` — caches by arguments for 60 seconds, reducing repeated exchange requests and backtest recomputation.
  - **Standard library**: only `@dataclass` (config layers) — no custom decorators.

- **Classes and dependencies**
  - **MarketDataClient**: accepts `AppConfig`; uses `getattr(ccxt, exchange.name)` to dynamically instantiate the exchange; supports proxy dict injection.
  - **StrategyBacktester**: accepts `AppConfig`; reads SMA/RSI periods from `config.indicators`; RSI prefers `ta.momentum.RSIIndicator`, falls back to `_compute_rsi_manual` (rolling mean/diff in pandas).
  - **MarketDataStorage**: branches on `config.storage.backend` to CSV or SQLite (SQLite is placeholder only); directory creation handled by `_ensure_data_dir()`.

- **Not used**: closures, PyTorch Module subclasses, Jenkins Pipeline, Gradle.

---

## 4. Tech Stack Inventory

### 4.1 Infrastructure and Toolchain

| Category | Technology | Purpose |
|----------|-----------|---------|
| Language | Python 3 | Entire project |
| Config | TOML (`toml`) | `config/settings.toml` |
| Environment / placeholder | `python-dotenv` (in requirements; not explicitly used in current code) | Optional environment variables |
| Version control | Git | Project version management |
| Not used | PyTorch, Gradle, Jenkins, SQL databases | — |

### 4.2 Core Libraries and Algorithms

| Library | Purpose |
|---------|---------|
| **ccxt** | Unified exchange API: OHLCV `fetch_ohlcv`, Ticker `fetch_ticker`; supports OKX/Bybit etc.; public endpoints — no API Key required |
| **pandas** | Sole core data structure: DataFrame/Series; `rolling().mean()`, `diff()`, `shift()`, `cumsum()`, indexing, CSV I/O |
| **numpy** | `np.log`, `np.exp` (log returns and wealth index) |
| **ta** | `ta.momentum.RSIIndicator` for RSI computation (manual RSI as fallback) |
| **streamlit** | Dashboard: page config, sidebar, buttons, caching, tables, chart containers |
| **plotly** | `go.Candlestick`, `go.Scatter`, `make_subplots`, `add_hrect`/`add_hline` (candlestick, SMA, RSI, buy/sell markers, P&L curve) |

### 4.3 Quantitative Implementation Details

- **Indicators**
  - SMA: `df["close"].rolling(window=n).mean()`.
  - RSI: `RSIIndicator(close=df["close"], window=14).rsi()`; manual fallback: rolling mean of gain/loss → RS = gain/loss → RSI = 100 - 100/(1+RS).
  - MACD: appears in config and README only — not computed in `analytics.py`.

- **Signals**
  - Fully vectorized: `df.loc[df["SMA_Fast"] > df["SMA_Slow"], "Signal"] = 1`, else -1; `Strategy_Position = df["Signal"].diff()`.

- **Backtest**
  - Log returns: `log(close/close.shift(1))`; strategy returns: `Signal.shift(1) * Log_Returns`; cumulative curve: `exp(Strategy_Returns.cumsum())`; leading NaN cleared by `dropna()`.

---

## 5. Summary Table: How to Navigate this Document

| What you want to review | Where to find it |
|------------------------|-----------------|
| Current progress — what's done vs. what's pending | Section 1: milestones and module status table |
| Data flow, signal logic, backtest computation | Section 2: logic chain diagram + core algorithm notes |
| Data structures, DataFrame column design, decorators and classes | Section 3: data structures, patterns |
| Language / libraries / tools used | Section 4: tech stack inventory + quant implementation notes |

**Current runnable path**:
- Configure `config/settings.toml` (proxy optional) → `streamlit run src/dashboard.py` to run the full "fetch data → compute indicators & signals → backtest → visualize" pipeline in one step.
- For "periodic data persistence," implement `main_loop.py` as described in the README: chain `data_fetcher → analytics → storage` and call it on a schedule.
