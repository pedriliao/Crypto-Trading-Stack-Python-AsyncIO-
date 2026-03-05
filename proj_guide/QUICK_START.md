# Quick Start Guide

## ✅ Verified Configuration

- **Proxy type**: HTTP proxy
- **Proxy address**: `http://127.0.0.1:7890`
- **Exchange**: OKX
- **Trading pair**: ETH/USDT (spot)

## 🚀 Standard Workflow

### Method 1: Configuration File (Recommended — Persistent)

#### Step 1: Create the config file
```bash
cp config/settings_example.toml config/settings.toml
```

#### Step 2: Edit the config file
Edit `config/settings.toml` and add proxy settings under `[exchange]`:

```toml
[exchange]
name = "okx"
proxy_http = "http://127.0.0.1:7890"     # Your HTTP proxy address
proxy_https = "http://127.0.0.1:7890"    # Usually the same as HTTP
```

#### Step 3: Run the test
```bash
python test_data_fetcher.py
```

**Advantage**: Configure once — no need to set environment variables every session.

---

### Method 2: Environment Variables (Temporary — Current Session Only)

#### Step 1: Set proxy environment variables
```bash
export PROXY_HTTP="http://127.0.0.1:7890"
export PROXY_HTTPS="http://127.0.0.1:7890"
```

#### Step 2: Run the test
```bash
python test_data_fetcher.py
```

**Note**: Must be re-set after closing the terminal.

---

### Method 3: Command-Line Argument (test_okx.py only)

```bash
python test_okx.py --proxy http://127.0.0.1:7890
```

---

## 📋 Daily Use Checklist

### ✅ Before each session, confirm:

1. **VPN is connected**
   - VPN software is running
   - Proxy port is `7890` (update config if your VPN uses a different port)

2. **Config file is set up** (if using Method 1)
   ```bash
   # Check that the config file exists and has proxy settings
   cat config/settings.toml | grep proxy
   ```

3. **Run the test to verify connectivity**
   ```bash
   python test_data_fetcher.py
   ```

   Successful output looks like:
   ```
   [Data fetch] Proxy configured: {'http': 'http://127.0.0.1:7890', ...}
   ✅ Connection successful!
   ✅ Fetch successful!
   ```

---

## 🔧 Troubleshooting

### Issue 1: Connection timeout
**Check**:
- Is VPN connected?
- Is the proxy port correct? (Should be `7890`)
- Is a firewall blocking Python?

**Fix**:
```bash
# Test proxy availability
curl -x http://127.0.0.1:7890 https://www.okx.com/api/v5/public/time
```

### Issue 2: Config file not found
**Fix**:
```bash
# Create the config file
cp config/settings_example.toml config/settings.toml
# Then edit to add proxy settings
```

### Issue 3: Proxy address changed
**Fix**:
- If your VPN port changed, update `proxy_http` and `proxy_https` in `config/settings.toml`
- Or re-set the environment variables

---

## 📝 Recommended Configuration

**Best practice**: Use Method 1 (config file) — configure once, never touch again.

Your `config/settings.toml` should contain:

```toml
[exchange]
name = "okx"
proxy_http = "http://127.0.0.1:7890"
proxy_https = "http://127.0.0.1:7890"

[market_data]
symbol = "ETH/USDT"
timeframe = "1m"
limit = 500

[indicators]
ma_short = 10
ma_long = 30
rsi_period = 14
macd_fast = 12
macd_slow = 26
macd_signal = 9

[polling]
interval_seconds = 60

[storage]
backend = "csv"
csv_path = "data/ohlcv.csv"
indicators_csv_path = "data/indicators.csv"
```

---

## 🎯 Next Steps

Module A (data fetching) is working! You can now:

1. **Continue to Module B** (technical indicator computation)
2. **Implement the main loop** (`main_loop.py`): periodic data fetch + indicator computation + storage
3. **Build the Dashboard** (`dashboard.py`): visual display
