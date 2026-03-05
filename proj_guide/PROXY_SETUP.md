# Proxy Configuration Guide

If your network environment requires a VPN or proxy to access exchange APIs such as OKX, follow the steps below.

## Method 1: Configuration File (Recommended)

1. Copy the configuration template:
```bash
cp config/settings_example.toml config/settings.toml
```

2. Edit `config/settings.toml` and add proxy settings under `[exchange]`:

```toml
[exchange]
name = "okx"
proxy_http = "socks5://127.0.0.1:1080"    # Your SOCKS5 proxy address
proxy_https = "socks5://127.0.0.1:1080"   # Usually the same as HTTP
```

**Common proxy formats:**
- SOCKS5: `socks5://127.0.0.1:1080`
- HTTP: `http://127.0.0.1:8080`
- SOCKS5 with authentication: `socks5://username:password@127.0.0.1:1080`

**How to find your proxy address:**
- Check your VPN software settings for the "Local Proxy Port" option.
- Common ports: 1080 (SOCKS5), 7890, 10808, etc.
- If your VPN uses a system proxy, check your system network settings.

## Method 2: Environment Variables

```bash
# Set proxy environment variables
export PROXY_HTTP="socks5://127.0.0.1:1080"
export PROXY_HTTPS="socks5://127.0.0.1:1080"

# Then run the test
python test_data_fetcher.py
```

## Method 3: Command-Line Argument (test_okx.py only)

```bash
# Use the default proxy address
python test_okx.py --proxy

# Specify a custom proxy address
python test_okx.py --proxy socks5://127.0.0.1:1080
```

## Verifying the Proxy is Active

After running the test script, if you see output like the following, the proxy is configured correctly:

```
[Data fetch] Proxy configured: {'http': 'socks5://127.0.0.1:1080', 'https': 'socks5://127.0.0.1:1080'}
```

## FAQ

### Q: How do I find my VPN's proxy port?
A:
- **Clash**: Default SOCKS5 port is `7891`; HTTP port is `7890`
- **V2Ray**: Default SOCKS5 port is `1080`
- **Shadowsocks**: Default SOCKS5 port is `1080`
- Check the "Local Proxy" or "Local Proxy Port" section in your VPN software.

### Q: I'm using an HTTP proxy, not SOCKS5?
A: Use the HTTP format:
```toml
proxy_http = "http://127.0.0.1:8080"
proxy_https = "http://127.0.0.1:8080"
```

### Q: My proxy requires a username and password?
A: Use this format:
```toml
proxy_http = "socks5://username:password@127.0.0.1:1080"
```

### Q: Still getting a connection timeout after configuring the proxy?
A:
1. Confirm your VPN is connected.
2. Verify the proxy port is correct.
3. Try visiting `https://www.okx.com` in your browser to confirm the VPN is working.
4. Check whether a firewall is blocking Python's network access.
