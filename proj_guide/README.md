## Crypto Market Signal Analysis & Visualization System (MVP Phase)

This project builds a **cryptocurrency technical analysis and signal generation system based on public market data**, intended as a portfolio and interview showcase.

### 🎯 Core Project Goals

- **Market Data Analysis**: Fetch OHLCV candlestick data via public endpoints — no API Key required.
- **Technical Indicator Computation**: Calculate common indicators including Moving Averages (MA), RSI, and MACD.
- **Trade Signal Generation**: Generate buy/sell/hold signals from technical indicators.
- **Strategy Backtesting**: Compute a hypothetical strategy's P&L curve to evaluate its effectiveness.
- **Real-Time Visualization**: Display live candlestick charts, technical indicators, and trade signals via Streamlit.

### 📊 Key Concept Mapping

| Original Concept | Redefined As | Purpose |
|:----------------|:-------------|:--------|
| **Account P&L Monitoring** | **Strategy Backtest P&L Curve** | Evaluate a hypothetical strategy's historical performance |
| **Position Delta Risk** | **Market Momentum / Correlation Analysis** | Assess market risk and momentum strength |
| **Position Data Processing** | **OHLCV Data + Indicator Computation** | Signal generation and trend analysis |
| **Per-Minute Monitoring** | **Real-Time Candlestick Chart + Signal Updates** | Real-time visualization |

### 🏗️ Directory Structure (MVP)

```text
trade_project/
  README.md                 Project overview
  requirements.txt          Dependency list (MVP)
  config/
    settings_example.toml   Config template (exchange, timeframe, indicator params, etc.)
  src/
    __init__.py
    config.py               Config loading module
    data_fetcher.py         Public market data fetching (OHLCV, Ticker — no API Key)
    analytics.py            Technical indicator computation and signal generation (MA, RSI, MACD)
    storage.py              Data persistence (OHLCV data and technical indicators)
    dashboard.py            Streamlit dashboard entry point (pending)
    main_loop.py            Background polling: periodic fetch + compute + write (pending)
  data/                     Data storage directory (created automatically)
    ohlcv.csv               OHLCV data
    indicators.csv          Technical indicator results
```

### 🚀 How to Run (Expected Flow)

> The flow below describes the MVP target. Implementation details will be refined incrementally.

#### 1. **Install Dependencies and Set Up the Environment (Prevent numpy Segfaults)**

Use the project virtual environment `.venv` to avoid numpy/Accelerate segfaults on macOS. See `docs/SEGFAULT_FIX.md` for details:

```bash
cd /path/to/trade_project
source .venv/bin/activate   # Use this environment for all python/pytest commands
pip install -r requirements.txt
```

#### 2. **Configure Parameters**

- Copy the example config:

```bash
cp config/settings_example.toml config/settings.toml
```

- Edit `config/settings.toml` and set:
  - Exchange name (e.g., `okx`, `bybit`)
  - Trading pair (e.g., `ETH/USDT`)
  - Candlestick timeframe (e.g., `1m`, `5m`, `1h`)
  - Technical indicator parameters (MA periods, RSI period, etc.)
  - **Proxy configuration** (if your network requires a VPN/proxy): add `proxy_http` and `proxy_https` under `[exchange]`

**Note**:
- This project uses public market data — **no API Key is required**.
- If you are behind a restrictive network (e.g., mainland China), you may need to configure a proxy to access exchange APIs. See `PROXY_SETUP.md`.

#### 3. **Run the Background Data Fetch and Computation Loop (Polling)**

```bash
python -m src.main_loop
```

#### 4. **Launch the Visualization Dashboard (Streamlit)**

```bash
streamlit run src/dashboard.py
```

The Dashboard will automatically open in your browser (typically at `http://localhost:8501`).

**Features**:
- 📊 Real-time candlestick chart with trade signal overlay
- 📈 Technical indicator display (SMA, RSI)
- 💰 Strategy P&L performance comparison
- ⚙️ Interactive parameter adjustment (sidebar)
- 📋 Detailed data table and statistics

For detailed usage instructions, see `DASHBOARD_GUIDE.md`.

### 📦 Core Module Overview

#### Module A: Data Fetching (`data_fetcher.py`)

- **Function**: Connects to exchanges via `ccxt` to fetch public OHLCV data and live prices.
- **Highlights**: No API Key required — uses public endpoints.
- **Key methods**:
  - `fetch_ohlcv()`: Fetch OHLCV candlestick data (returns a pandas DataFrame).
  - `fetch_current_price()`: Fetch the latest price.

#### Module B: Technical Analysis (`analytics.py`)

- **Function**: Computes technical indicators and generates trade signals from OHLCV data.
- **Indicators**:
  - Moving Averages (MA): fast MA and slow MA
  - RSI (Relative Strength Index)
  - MACD (Moving Average Convergence Divergence)
- **Trade signals**:
  - MA crossover strategy: golden cross → buy, death cross → sell
  - RSI overbought/oversold strategy: RSI < 30 → buy, RSI > 70 → sell
- **Strategy backtest**: `compute_strategy_pnl()` computes the hypothetical P&L curve.

#### Module C: Data Storage (`storage.py`)

- **Function**: Persists OHLCV data and technical indicator results.
- **Storage backends**: CSV (default) or SQLite (reserved).
- **Key methods**:
  - `save_ohlcv()`: Save OHLCV data.
  - `save_indicators()`: Save technical indicators.
  - `load_ohlcv()` / `load_indicators()`: Load historical data.

### 🔄 Data Flow

```
1. Data Fetching (data_fetcher.py)
   ↓
   Fetch OHLCV candlestick data → DataFrame
   ↓
2. Technical Analysis (analytics.py)
   ↓
   Compute indicators (MA/RSI/MACD) + generate signals → DataFrame with indicators
   ↓
3. Data Storage (storage.py)
   ↓
   Save to CSV/SQLite
   ↓
4. Visualization (dashboard.py)
   ↓
   Streamlit: candlestick chart, indicator charts, signals, P&L curve
```

### 📈 Future Phases (Post-MVP)

- Additional technical indicators (Bollinger Bands, KDJ, CCI, etc.)
- More sophisticated strategies (multi-factor, machine learning signals)
- Real-time WebSocket data stream (replacing polling)
- Multi-pair simultaneous analysis
- Engineering-grade infrastructure: PostgreSQL + message queue
- Cloud deployment (AWS / GCP / Alibaba Cloud)

The current focus is the **MVP skeleton and core pipeline** — upgrades will follow incrementally.
