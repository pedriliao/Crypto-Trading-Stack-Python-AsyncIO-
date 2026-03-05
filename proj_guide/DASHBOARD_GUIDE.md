# Dashboard Usage Guide

## 🚀 Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Ensure the configuration file exists

```bash
# Create the config file if it doesn't exist yet
cp config/settings_example.toml config/settings.toml
```

### 3. Launch the Dashboard

```bash
streamlit run src/dashboard.py
```

After launch, Streamlit will automatically open the app in your browser (typically at `http://localhost:8501`).

---

## 📊 Dashboard Features

### Sidebar Parameters

Use the left sidebar to adjust the following parameters:

#### Basic Parameters
- **Trading Pair**: Select the pair to analyze (ETH/USDT, BTC/USDT, etc.)
- **Candlestick Timeframe**: Select the candle interval (1m, 5m, 15m, 1h, 4h, 1d)
- **Candle Limit**: Number of historical candles to fetch (at least 300 recommended)

#### Technical Indicator Parameters
- **SMA Fast Period**: Short-term moving average period (default: 20)
- **SMA Slow Period**: Long-term moving average period (default: 50; must be greater than fast period)
- **RSI Period**: Relative Strength Index period (default: 14)

### Main View

#### 1. Key Metric Cards
Displays five key metrics:
- **Current Price**: Latest closing price
- **Strategy Return**: Cumulative strategy return
- **Benchmark Return**: Buy-and-hold return
- **Current RSI**: Latest RSI value
- **Current Signal**: Current trade signal (Long / Short / None)

#### 2. Candlestick Chart and Trade Signal Analysis
- **Candlestick Chart**: Price action over the selected period
- **Moving Averages**: Fast line (blue) and slow line (orange)
- **Buy Signals**: Green upward triangles (fast line crosses above slow line)
- **Sell Signals**: Red downward triangles (fast line crosses below slow line)
- **RSI Indicator**: Displayed as a subplot below the main chart, with overbought/oversold zones

#### 3. Strategy P&L Performance Comparison
- **Strategy Cumulative Return Curve**: Green solid line
- **Benchmark Return Curve**: Gray dashed line (buy-and-hold)
- Side-by-side comparison shows whether the strategy outperforms the market

#### 4. Detailed Data Table
Expandable table showing the last 20 rows of processed data

#### 5. Strategy Statistics
- Signal counts (long / short / no signal)
- Trade execution counts (buy / sell signals generated)
- Performance metrics (total return, alpha/excess return, etc.)

---

## 🔄 Data Refresh

### Automatic Caching
- The Dashboard uses a 60-second cache to reduce repeated exchange calls.
- After changing sidebar parameters, click **"🔄 Refresh Data"** to reload.

### Manual Refresh
- Click the **"🔄 Refresh Data"** button.
- Changing any sidebar parameter automatically triggers recomputation.

---

## 💡 Tips and Best Practices

### 1. Parameter Optimization
- Try different SMA period combinations and observe how strategy performance changes.
- Suggested settings by timeframe:
  - **Short-term (1m, 5m)**: Smaller SMA periods (e.g., 10/30)
  - **Long-term (1h, 4h, 1d)**: Larger SMA periods (e.g., 20/50 or higher)

### 2. Recommended Data Volume
- **At least 300 candles**: Ensures the slow SMA (50-period) has enough data points.
- **500–1,000 candles**: Produces more stable backtest results.
- Larger data sets take longer to load and compute.

### 3. Signal Interpretation
- **Buy signal**: Fast line crosses above slow line → potential uptrend entry
- **Sell signal**: Fast line crosses below slow line → potential downtrend entry
- **RSI > 70**: Overbought zone — possible pullback ahead
- **RSI < 30**: Oversold zone — possible bounce ahead

---

## ⚠️ Important Notes

1. **Network connection**: Ensure your VPN is connected if a proxy is configured.
2. **Parameter validation**: The slow SMA period must be greater than the fast period.
3. **Initial load time**: First load may take a few seconds — please wait.
4. **Cache behavior**: After changing parameters, remember to click the refresh button.

---

## 🐛 Troubleshooting

### Q: Dashboard fails to start?
A:
- Verify all dependencies are installed: `pip install -r requirements.txt`
- Check that the config file exists: `config/settings.toml`
- Verify proxy configuration if a proxy is needed.

### Q: Data load failed?
A:
- Check network connectivity and VPN status.
- Verify proxy settings are correct.
- Try reducing the candle limit.

### Q: Chart displays incorrectly?
A:
- Ensure you have at least 300 candles.
- Verify parameter settings are reasonable.
- Try refreshing the data.

### Q: No trade signals appear?
A:
- This is expected behavior: if the fast and slow lines never cross in the fetched data, no signals are generated.
- Try adjusting the SMA periods or selecting a different timeframe.

---

## 📝 Next Steps

The Dashboard is fully operational. You can now:

1. **Optimize strategy parameters**: Experiment with different SMA and RSI combinations.
2. **Analyze different trading pairs**: Compare performance across different assets.
3. **Analyze different timeframes**: Observe how the strategy performs across timeframes.
4. **Extend functionality**: Add more technical indicators or alternative strategies.
