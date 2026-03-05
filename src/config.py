"""
Configuration module: loads project configuration (exchange settings, candle timeframes,
indicator parameters, storage backend, etc.).

MVP design:
- Reads from `config/settings.toml` first
- If not found, prompts the user to refer to `settings_example.toml`
- Note: this project uses public market data — no API key is required
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import toml

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "settings.toml"


StorageBackend = Literal["csv", "sqlite"]


@dataclass
class ExchangeConfig:
    """Exchange configuration: only the exchange name is required; uses public endpoints, no API key needed."""
    name: str  # e.g. "okx", "bybit", "binance"
    # Proxy configuration (optional): for VPN/proxy environments
    proxy_http: str | None = None   # HTTP proxy, e.g. "socks5://127.0.0.1:1080"
    proxy_https: str | None = None  # HTTPS proxy, e.g. "socks5://127.0.0.1:1080"


@dataclass
class MarketDataConfig:
    """Market data configuration: candle timeframe, fetch count, etc."""
    symbol: str = "ETH/USDT"   # Trading pair to analyze
    timeframe: str = "1m"       # Candle interval: 1m, 5m, 15m, 1h, 4h, 1d, etc.
    limit: int = 500            # Number of candles to fetch per request (for historical backtesting)


@dataclass
class IndicatorConfig:
    """Technical indicator configuration: moving average periods, RSI period, etc."""
    # SMA crossover strategy parameters (core strategy for Module B)
    sma_fast: int = 20  # Fast SMA period (for SMA crossover strategy)
    sma_slow: int = 50  # Slow SMA period (for SMA crossover strategy)
    rsi_period: int = 14  # RSI indicator period
    # The following parameters are reserved for future extensions (e.g. MACD strategy)
    ma_short: int = 10  # Short-term moving average period (reserved)
    ma_long: int = 30   # Long-term moving average period (reserved)
    macd_fast: int = 12    # MACD fast period
    macd_slow: int = 26    # MACD slow period
    macd_signal: int = 9   # MACD signal line period


@dataclass
class PollingConfig:
    """Polling configuration: real-time data update frequency."""
    interval_seconds: int = 60  # Polling interval in seconds


@dataclass
class StorageConfig:
    """Storage configuration: persistence backend for candle data and indicators."""
    backend: StorageBackend = "csv"
    csv_path: str = "data/ohlcv.csv"
    indicators_csv_path: str = "data/indicators.csv"
    sqlite_path: str = "data/market_data.db"
    table_name: str = "ohlcv"
    # TimescaleDB connection string; empty string disables DB writes. Reads from TIMESCALE_DSN env var first.
    timescale_dsn: str = ""


@dataclass
class RiskConfig:
    """
    Risk gate parameters (Day 12): used during pre-trade checks.
    The execution layer simulates the post-trade exposure using RiskEngine before submitting any order.
    If the result exceeds max_delta, the order is rejected.
    """
    max_delta: float = 100_000.0  # Total exposure limit (denominated in base_currency, e.g. USDT)


@dataclass
class StrategyConfig:
    """
    Strategy and execution configuration (Day 10–12): warm-up, heartbeat, etc.
    """
    # Heartbeat / dead man's switch: if no candle is received for this many bars, flag the data stream as stale
    heartbeat_timeout_bars: int = 2


@dataclass
class PaperConfig:
    """
    Paper trading / virtual account configuration (Day 16–19): shadow accounting and sandbox.

    Controls the VirtualLedger persistence path, initial capital, commission rate, and slippage simulation.
    """
    v_account_path: str = "data/virtual_account.json"  # Virtual account JSON persistence path
    initial_cash: float = 10_000.0    # Initial virtual cash (USDT)
    commission_rate: float = 0.001    # Commission rate, e.g. 0.001 = 0.1%
    slippage_bps: float = 5.0         # Slippage in basis points, e.g. 5 = 0.05%; buy fills higher, sell fills lower


@dataclass
class AppConfig:
    """Top-level application configuration."""
    exchange: ExchangeConfig
    market_data: MarketDataConfig
    indicators: IndicatorConfig
    polling: PollingConfig
    storage: StorageConfig
    risk: RiskConfig
    strategy: StrategyConfig
    paper: PaperConfig


def load_config(config_path: Path | None = None) -> AppConfig:
    """
    Load the configuration file and convert it to an AppConfig dataclass.

    MVP phase: performs only basic field reading and type coercion; no complex validation.
    """
    path = config_path or DEFAULT_CONFIG_PATH
    if not path.exists():
        example_path = CONFIG_DIR / "settings_example.toml"
        raise FileNotFoundError(
            f"Config file not found: {path}. "
            f"Please copy the example config: {example_path} -> {path}"
        )

    raw = toml.load(path)

    exchange_cfg = ExchangeConfig(
        name=raw["exchange"]["name"],
        proxy_http=raw["exchange"].get("proxy_http"),
        proxy_https=raw["exchange"].get("proxy_https"),
    )

    market_data_cfg = MarketDataConfig(
        symbol=raw["market_data"].get("symbol", "ETH/USDT"),
        timeframe=raw["market_data"].get("timeframe", "1m"),
        limit=int(raw["market_data"].get("limit", 500)),
    )

    indicators_cfg = IndicatorConfig(
        sma_fast=int(raw["indicators"].get("sma_fast", 20)),
        sma_slow=int(raw["indicators"].get("sma_slow", 50)),
        rsi_period=int(raw["indicators"].get("rsi_period", 14)),
        ma_short=int(raw["indicators"].get("ma_short", 10)),
        ma_long=int(raw["indicators"].get("ma_long", 30)),
        macd_fast=int(raw["indicators"].get("macd_fast", 12)),
        macd_slow=int(raw["indicators"].get("macd_slow", 26)),
        macd_signal=int(raw["indicators"].get("macd_signal", 9)),
    )

    polling_cfg = PollingConfig(
        interval_seconds=int(raw["polling"].get("interval_seconds", 60))
    )

    # Prefer environment variable for DSN to avoid hardcoding credentials in config files
    timescale_dsn = (
        os.environ.get("TIMESCALE_DSN", "").strip()
        or raw["storage"].get("timescale_dsn", "").strip()
    )
    storage_cfg = StorageConfig(
        backend=raw["storage"].get("backend", "csv"),  # type: ignore[arg-type]
        csv_path=raw["storage"].get("csv_path", "data/ohlcv.csv"),
        indicators_csv_path=raw["storage"].get("indicators_csv_path", "data/indicators.csv"),
        sqlite_path=raw["storage"].get("sqlite_path", "data/market_data.db"),
        table_name=raw["storage"].get("table_name", "ohlcv"),
        timescale_dsn=timescale_dsn,
    )

    # Risk and strategy config (Day 12): fall back to defaults if sections are absent
    risk_raw = raw.get("risk", {})
    risk_cfg = RiskConfig(
        max_delta=float(risk_raw.get("max_delta", 100_000.0)),
    )
    strategy_raw = raw.get("strategy", {})
    strategy_cfg = StrategyConfig(
        heartbeat_timeout_bars=int(strategy_raw.get("heartbeat_timeout_bars", 2)),
    )
    paper_raw = raw.get("paper", {})
    paper_cfg = PaperConfig(
        v_account_path=str(paper_raw.get("v_account_path", "data/virtual_account.json")),
        initial_cash=float(paper_raw.get("initial_cash", 10_000.0)),
        commission_rate=float(paper_raw.get("commission_rate", 0.001)),
        slippage_bps=float(paper_raw.get("slippage_bps", 5.0)),
    )

    return AppConfig(
        exchange=exchange_cfg,
        market_data=market_data_cfg,
        indicators=indicators_cfg,
        polling=polling_cfg,
        storage=storage_cfg,
        risk=risk_cfg,
        strategy=strategy_cfg,
        paper=paper_cfg,
    )
