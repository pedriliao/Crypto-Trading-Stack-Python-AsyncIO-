"""
Professional Trading Terminal Dashboard (frontend upgrade: from "data display"
to "professional trading terminal").

Implements four "golden zones" + candlestick analysis in Streamlit, connected
to real-time data from the FastAPI backend:

1. Risk Control Panel: VaR gauge, Delta exposure bar chart, liquidity metrics
2. Virtual Ledger & Equity Curve: Total Equity time series, asset allocation
   pie chart, fee statistics
3. Strategy Signal Feed: last 10 signals with risk gate status
   (APPROVED/REJECTED + rejection reason)
4. Live Candlestick Chart: Bollinger Bands / EMA overlay with buy/sell arrows

Production-grade details: status indicators (market data / database / risk engine),
dark mode, emergency stop button.

Running (activate .venv first to avoid numpy segfaults — see docs/SEGFAULT_FIX.md):
    source .venv/bin/activate
    streamlit run src/dashboard.py

Backend API (optional):
    uvicorn src.api_server:app --host 0.0.0.0 --port 8000
    If the API is not running, the dashboard still shows the candlestick backtest
    section; the four live zones display "not connected" placeholders.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import streamlit as st
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from src.config import load_config
from src.data_fetcher import MarketDataClient
from src.analytics import StrategyBacktester

# Default API base URL (matches api_server default port)
DEFAULT_API_BASE = "http://127.0.0.1:8000"


# ============================================================================
# API data fetching (with timeout and graceful degradation)
# ============================================================================


def fetch_api(path: str, base: str = DEFAULT_API_BASE, timeout: float = 5.0) -> dict | None:
    """
    GET request to the backend API; returns a JSON dict on success, None on failure.
    Used for /api/portfolio, /api/risk, /api/signals, /api/equity, /api/status.
    """
    try:
        import requests
        r = requests.get(f"{base.rstrip('/')}{path}", timeout=timeout)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def post_api(path: str, json_body: dict | None, base: str = DEFAULT_API_BASE, timeout: float = 3.0) -> dict | None:
    """POST request; used for /api/panic."""
    try:
        import requests
        r = requests.post(f"{base.rstrip('/')}{path}", json=json_body or {}, timeout=timeout)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


# ============================================================================
# Page config and theme (dark mode)
# ============================================================================

st.set_page_config(
    page_title="Professional Trading Terminal",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Sidebar: API URL, dark mode, auto-refresh, emergency stop
st.sidebar.header("⚙️ Terminal Settings")
api_base = st.sidebar.text_input(
    "API Base URL",
    value=DEFAULT_API_BASE,
    help="Backend FastAPI URL, e.g. http://127.0.0.1:8000",
)
dark_mode = st.sidebar.checkbox("Dark Mode", value=True, help="High contrast for quantitative terminals")
auto_refresh = st.sidebar.number_input(
    "Auto-refresh interval (seconds)",
    min_value=0,
    value=0,
    step=5,
    help="0 = no auto-refresh",
)

# Emergency stop button (only effective when API is reachable)
panic_clicked = st.sidebar.button("🛑 Emergency Stop (Panic)", type="primary")
if panic_clicked:
    res = post_api("/api/panic", {}, base=api_base)
    if res and res.get("ok"):
        st.sidebar.success(res.get("message", "Emergency stop triggered"))
    else:
        st.sidebar.warning("API not connected or request failed")

# Apply dark theme (via Plotly template and CSS)
PLOTLY_TEMPLATE = "plotly_dark" if dark_mode else "plotly_white"
# Profit/loss colors: high contrast green/red for dark mode
COLOR_PROFIT = "#00cc66"
COLOR_LOSS = "#ff4444"


# ============================================================================
# Status indicator row
# ============================================================================

def render_status_indicator(label: str, status: str, latency_ms: int | None = None) -> str:
    """Generate a single status line: 🟢 Connected / 🔴 Disconnected, with optional latency."""
    ok = status in ("connected", "active", "armed")
    dot = "🟢" if ok else "🔴"
    if label == "Market Streamer":
        text = "Connected" if ok else "Disconnected"
    elif label == "Database":
        text = "Active" if ok else "Inactive"
    else:
        text = "Armed" if ok else "Disarmed"
    out = f"{dot} {label}: {text}"
    if latency_ms is not None and label == "Market Streamer":
        out += f" (latency {latency_ms} ms)"
    return out


def render_status_row(status_data: dict | None) -> None:
    """Top row: Market Streamer, Database, Risk Engine status + latency."""
    if status_data is None:
        st.markdown(
            "**Status** — Market Streamer: 🔴 Disconnected | Database: 🔴 Disconnected | "
            "Risk Engine: 🔴 Disconnected | "
            "Start the backend first: `uvicorn src.api_server:app --port 8000`"
        )
        return
    ms = status_data.get("market_streamer", "disconnected")
    db = status_data.get("database", "inactive")
    re = status_data.get("risk_engine", "disarmed")
    latency = status_data.get("latency_ms")
    panic = status_data.get("panic_stop", False)
    line1 = (
        render_status_indicator("Market Streamer", ms, latency) + " | "
        + render_status_indicator("Database", db) + " | "
        + render_status_indicator("Risk Engine", re)
    )
    if panic:
        line1 += " | 🛑 **Emergency Stop Active**"
    st.markdown(f"**Status** — {line1}")


# ============================================================================
# Risk Control Panel: VaR semi-circular gauge, Delta bar chart, liquidity
# ============================================================================

def render_risk_panel(risk_data: dict | None, theme: str) -> None:
    """
    Risk Control Panel: VaR as percentage of total equity (semi-circular gauge);
    per-symbol Delta exposure bar chart (turns red when over limit);
    brief liquidity metrics display.
    """
    st.subheader("📊 Risk Control Panel")
    if risk_data is None or risk_data.get("error"):
        st.info("No risk data available. Start the backend API and sandbox, then refresh.")
        return

    total_delta = risk_data.get("total_delta", 0) or 0
    var_95 = risk_data.get("var_95")
    max_delta = risk_data.get("max_delta_limit", 1)
    delta_pct = risk_data.get("delta_pct_of_limit", 0) or 0
    positions = risk_data.get("positions", [])

    # VaR gauge: semi-circular gauge showing Delta as % of max_delta limit
    col1, col2, col3 = st.columns(3)
    with col1:
        fig_gauge = go.Figure(go.Indicator(
            mode="gauge+number",
            value=min(delta_pct, 100),
            number={"suffix": "%"},
            title={"text": "Delta / Limit"},
            gauge={
                "axis": {"range": [0, 100]},
                "bar": {"color": COLOR_LOSS if delta_pct > 80 else COLOR_PROFIT},
                "threshold": {
                    "line": {"color": "red", "width": 4},
                    "thickness": 0.75,
                    "value": 90,
                },
                "steps": [
                    {"range": [0, 50], "color": "lightgray"},
                    {"range": [50, 80], "color": "gray"},
                    {"range": [80, 100], "color": "rgba(255,68,68,0.3)"},
                ],
            },
        ))
        fig_gauge.update_layout(
            template=theme,
            height=220,
            margin=dict(l=20, r=20, t=50, b=20),
        )
        st.plotly_chart(fig_gauge, width="stretch")

    with col2:
        st.metric("Total Delta (USDT)", f"{total_delta:,.0f}")
        st.metric("Exposure Limit (USDT)", f"{max_delta:,.0f}")
    with col3:
        if var_95 is not None:
            st.metric("95% VaR (USDT)", f"{var_95:,.0f}")
        else:
            st.metric("95% VaR", "—", help="Requires historical data to compute")

    # Delta exposure bar chart: delta_base per symbol; red if over 20% of limit
    if positions:
        syms = [p["symbol"] for p in positions]
        deltas = [p["delta_base"] for p in positions]
        colors = [COLOR_LOSS if abs(p["delta_base"]) > max_delta * 0.2 else COLOR_PROFIT for p in positions]
        fig_bar = go.Figure(go.Bar(x=syms, y=deltas, marker_color=colors))
        fig_bar.update_layout(
            title="Per-Symbol Delta Exposure",
            template=theme,
            xaxis_title="Trading Pair",
            yaxis_title="Delta (USDT)",
            height=280,
        )
        st.plotly_chart(fig_bar, width="stretch")
    else:
        st.caption("No positions or Delta data available.")


# ============================================================================
# Virtual Ledger & Equity Curve
# ============================================================================

def render_portfolio_equity(portfolio_data: dict | None, equity_series: list | None, theme: str) -> None:
    """
    Virtual Ledger & Equity Curve: Total Equity time series chart, asset
    allocation pie chart, cumulative fee statistics.
    """
    st.subheader("💰 Virtual Ledger & Equity Curve")
    if portfolio_data is None or portfolio_data.get("error"):
        st.info("No ledger data available. Start the backend API and sandbox, then refresh.")
        return

    total_equity = portfolio_data.get("total_equity_usdt", 0) or 0
    balances = portfolio_data.get("balances", {})
    cash_util = portfolio_data.get("cash_utilization", 0) or 0
    total_fees = portfolio_data.get("total_fees_usdt", 0) or 0

    col1, col2 = st.columns(2)
    with col1:
        st.metric("Total Equity (USDT)", f"{total_equity:,.2f}")
        st.metric("Cash Utilization", f"{cash_util:.1%}")
        st.metric("Cumulative Fees (USDT)", f"{total_fees:,.2f}")

    with col2:
        # Asset allocation pie chart: USDT / BTC / ETH etc.
        if balances:
            labels = list(balances.keys())
            values = [float(v) for v in balances.values()]
            # Filter out zero balances
            filtered = [(l, v) for l, v in zip(labels, values) if v > 0]
            if filtered:
                labels, values = zip(*filtered)
                fig_pie = go.Figure(data=[go.Pie(labels=labels, values=values)])
                fig_pie.update_layout(template=theme, height=280, margin=dict(t=20, b=20))
                st.plotly_chart(fig_pie, width="stretch")
        else:
            st.caption("No multi-asset balances available.")

    # Equity curve: Total Equity time series
    if equity_series and len(equity_series) > 0:
        df_eq = pd.DataFrame(equity_series)
        df_eq["timestamp"] = pd.to_datetime(df_eq["timestamp"])
        fig_eq = go.Figure(go.Scatter(
            x=df_eq["timestamp"],
            y=df_eq["total_equity"],
            mode="lines",
            name="Total Equity",
            line=dict(color=COLOR_PROFIT, width=2),
        ))
        fig_eq.update_layout(
            title="Live Equity Curve (Total Equity)",
            template=theme,
            xaxis_title="Time",
            yaxis_title="USDT",
            height=320,
        )
        st.plotly_chart(fig_eq, width="stretch")
    else:
        st.caption("Equity curve data will appear after the sandbox starts trading.")


# ============================================================================
# Strategy Signal Feed
# ============================================================================

def render_signals_table(signals_data: dict | None) -> None:
    """
    Strategy Signal Feed: table showing the last 10 signals —
    timestamp | strategy name | signal (BUY/SELL) | risk gate status (APPROVED/REJECTED).
    Expandable rows display rejection reasons (e.g., New Delta (5500) > Max Limit (5000)).
    """
    st.subheader("📡 Strategy Live Signal Feed")
    if signals_data is None or signals_data.get("error"):
        st.info("No signal data available. Start the backend API and sandbox, then refresh.")
        return

    signals = signals_data.get("signals", [])
    if not signals:
        st.caption("No strategy signals recently.")
        return

    # Table: timestamp, strategy name, action, risk gate status, rejection reason (expandable)
    for s in signals[:10]:
        status = s.get("status", "")
        color = COLOR_PROFIT if status == "APPROVED" else COLOR_LOSS
        with st.expander(
            f"{s.get('timestamp', '')[:19]} | {s.get('strategy_name', '')} | "
            f"{s.get('action', '')} {s.get('symbol', '')} | **{status}**"
        ):
            st.write(f"**Amount** {s.get('amount', 0)} | **Reason** {s.get('reason', '')}")
            if s.get("reject_reason"):
                st.write(f"**Risk gate rejection reason**: `{s['reject_reason']}`")


# ============================================================================
# Candlestick chart with indicator overlays (backtest + Bollinger/EMA + buy/sell arrows)
# ============================================================================

@st.cache_data(ttl=60)
def load_and_process_data(symbol: str, timeframe: str, limit: int, sma_fast: int, sma_slow: int, rsi_period: int, config):
    """Load candles and run strategy backtest; used by the candlestick section."""
    try:
        client = MarketDataClient(config)
        ohlcv_df = client.fetch_ohlcv(symbol=symbol, timeframe=timeframe, limit=limit)
        if ohlcv_df.empty:
            return pd.DataFrame()
        from src.config import IndicatorConfig, AppConfig
        temp_indicator_config = IndicatorConfig(sma_fast=sma_fast, sma_slow=sma_slow, rsi_period=rsi_period)
        temp_config = AppConfig(
            exchange=config.exchange,
            market_data=config.market_data,
            indicators=temp_indicator_config,
            polling=config.polling,
            storage=config.storage,
            risk=config.risk,
            strategy=config.strategy,
            paper=config.paper,
        )
        backtester = StrategyBacktester(temp_config)
        return backtester.run_full_backtest(ohlcv_df)
    except Exception:
        return pd.DataFrame()


def plot_candles_with_overlays(
    df: pd.DataFrame,
    symbol: str,
    sma_fast: int,
    sma_slow: int,
    theme: str,
) -> None:
    """
    Candlestick chart + EMA overlays + buy/sell signal arrows.
    Profit/loss colors use high-contrast green/red (dark-mode friendly).
    """
    if df.empty:
        st.warning("No candlestick data")
        return

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        row_heights=[0.7, 0.3],
        subplot_titles=(f"{symbol} Candlestick (EMA + Buy/Sell)", "RSI"),
    )

    # Main chart: candlesticks
    fig.add_trace(
        go.Candlestick(
            x=df.index,
            open=df["open"],
            high=df["high"],
            low=df["low"],
            close=df["close"],
            name="Candle",
            increasing_line_color=COLOR_LOSS,
            decreasing_line_color=COLOR_PROFIT,
        ),
        row=1,
        col=1,
    )
    if "SMA_Fast" in df.columns:
        fig.add_trace(
            go.Scatter(x=df.index, y=df["SMA_Fast"], mode="lines", name=f"EMA {sma_fast}", line=dict(color="#1f77b4", width=1.5)),
            row=1,
            col=1,
        )
    if "SMA_Slow" in df.columns:
        fig.add_trace(
            go.Scatter(x=df.index, y=df["SMA_Slow"], mode="lines", name=f"EMA {sma_slow}", line=dict(color="#ff7f0e", width=1.5)),
            row=1,
            col=1,
        )
    if "Strategy_Position" in df.columns:
        buy_signals = df[df["Strategy_Position"] > 0]
        if not buy_signals.empty:
            fig.add_trace(
                go.Scatter(
                    x=buy_signals.index,
                    y=buy_signals["low"] * 0.998,
                    mode="markers",
                    name="Buy",
                    marker=dict(symbol="triangle-up", size=10, color=COLOR_PROFIT),
                ),
                row=1,
                col=1,
            )
        sell_signals = df[df["Strategy_Position"] < 0]
        if not sell_signals.empty:
            fig.add_trace(
                go.Scatter(
                    x=sell_signals.index,
                    y=sell_signals["high"] * 1.002,
                    mode="markers",
                    name="Sell",
                    marker=dict(symbol="triangle-down", size=10, color=COLOR_LOSS),
                ),
                row=1,
                col=1,
            )
    if "RSI" in df.columns:
        fig.add_trace(
            go.Scatter(x=df.index, y=df["RSI"], mode="lines", name="RSI", line=dict(color="purple", width=2)),
            row=2,
            col=1,
        )
        fig.add_hline(y=70, line_dash="dash", line_color="red", opacity=0.5, row=2, col=1)
        fig.add_hline(y=30, line_dash="dash", line_color="green", opacity=0.5, row=2, col=1)

    fig.update_layout(template=theme, height=600, xaxis_rangeslider_visible=False)
    fig.update_yaxes(title_text="Price", row=1, col=1)
    fig.update_yaxes(title_text="RSI", row=2, col=1, range=[0, 100])
    st.plotly_chart(fig, width="stretch")


# ============================================================================
# Main application entry point
# ============================================================================

def main() -> None:
    st.title("📈 Professional Trading Terminal")
    st.markdown("---")

    # Load config (used by the candlestick section and backtester)
    try:
        config = load_config()
    except FileNotFoundError:
        config = None
        st.sidebar.error("Please create config/settings.toml first")

    # ---------- Fetch API data ----------
    status_data = fetch_api("/api/status", base=api_base)
    portfolio_data = fetch_api("/api/portfolio", base=api_base)
    risk_data = fetch_api("/api/risk", base=api_base)
    signals_data = fetch_api("/api/signals?limit=10", base=api_base)
    equity_data = fetch_api("/api/equity", base=api_base)
    equity_series = (equity_data or {}).get("series", [])

    # ---------- Status indicators ----------
    render_status_row(status_data)
    st.markdown("---")

    # ---------- Four-zone layout: Risk | Portfolio & Equity ----------
    row1_col1, row1_col2 = st.columns(2)
    with row1_col1:
        render_risk_panel(risk_data, PLOTLY_TEMPLATE)
    with row1_col2:
        render_portfolio_equity(portfolio_data, equity_series, PLOTLY_TEMPLATE)

    st.markdown("---")
    render_signals_table(signals_data)
    st.markdown("---")

    # ---------- Candlestick analysis section ----------
    st.subheader("📉 Live Candlestick Analysis (Candlestick + EMA + Buy/Sell Signals)")
    if config:
        symbol = st.sidebar.selectbox("Trading Pair", options=["ETH/USDT", "BTC/USDT", "BNB/USDT", "SOL/USDT"], index=0)
        timeframe = st.sidebar.selectbox("Candle Interval", options=["1m", "5m", "15m", "1h", "4h", "1d"], index=0)
        limit = st.sidebar.slider("Candle Count", min_value=100, max_value=1000, value=min(500, getattr(config.market_data, "limit", 500)), step=50)
        sma_fast = st.sidebar.slider("EMA Fast", min_value=5, max_value=50, value=getattr(config.indicators, "sma_fast", 20), step=1)
        sma_slow = st.sidebar.slider("EMA Slow", min_value=30, max_value=200, value=getattr(config.indicators, "sma_slow", 50), step=5)
        rsi_period = st.sidebar.slider("RSI Period", min_value=5, max_value=30, value=getattr(config.indicators, "rsi_period", 14), step=1)

        if st.button("🔄 Refresh Candle Data"):
            st.cache_data.clear()

        with st.spinner("Loading candles and computing indicators..."):
            df = load_and_process_data(symbol, timeframe, limit, sma_fast, sma_slow, rsi_period, config)

        if not df.empty:
            plot_candles_with_overlays(df, symbol, sma_fast, sma_slow, PLOTLY_TEMPLATE)
        else:
            st.error("Failed to load candle data. Check network and configuration.")
    else:
        st.info("Please configure config/settings.toml to enable the candlestick backtest.")

    # ---------- Auto-refresh ----------
    if auto_refresh and auto_refresh > 0:
        time.sleep(auto_refresh)
        st.rerun()


if __name__ == "__main__":
    main()
