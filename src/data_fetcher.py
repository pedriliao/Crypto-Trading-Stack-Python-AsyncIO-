"""
Data ingestion module (Module A): dual-engine design.

- MarketDataClient (Sync): wraps ccxt; used by Dashboard, backtesting, and
  historical data fetching.
- MarketStreamer (Async): wraps ccxt.pro; used for production real-time monitoring
  and automated trading (WebSocket).
  Optimizations: shared exchange instance, reconnection, Ticker dict cache,
  optional Queue buffering.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator, Dict, Optional

import ccxt  # type: ignore[import-not-found]
import ccxt.pro  # WebSocket real-time stream (used by MarketStreamer only)
import pandas as pd

from .config import AppConfig
from .data_store import StorageManager, dataframe_to_records
from .execution import process_signal, is_candle_stale
from .strategy_base import ACTION_HOLD

logger = logging.getLogger(__name__)


def _get_exchange_class(module: Any, name: str) -> Any:
    """Look up a ccxt / ccxt.pro exchange class by name; raise a clear error on misconfiguration."""
    if not hasattr(module, name):
        raise ValueError(
            f"Unknown exchange: {name!r}. Check config (common values: okx, bybit, binance)"
        )
    return getattr(module, name)


# Synchronous client: research, dashboard, historical data, backtesting


class MarketDataClient:
    """
    Synchronous market data client: wraps ccxt for Dashboard, backtesting, and
    historical data fetching. Provides fetch_ohlcv / fetch_current_price only;
    no WebSocket.
    """

    def __init__(self, config: AppConfig):
        self.config = config
        self._client = self._create_ccxt_client()

    def _create_ccxt_client(self):
        """Create a ccxt exchange instance from config (public API; no API key required)."""
        # Dynamically look up the exchange class (e.g., config.exchange.name == 'binance' → ccxt.binance)
        exchange_cls = _get_exchange_class(ccxt, self.config.exchange.name)

        # Default config: enable built-in rate-limit protection to avoid IP bans
        client_config: Dict[str, Any] = {"enableRateLimit": True}

        # OKX-specific: force spot market to avoid pulling futures data
        if self.config.exchange.name.lower() == "okx":
            client_config["options"] = {"defaultType": "spot"}

        # Proxy: inject proxy settings from config if provided
        if self.config.exchange.proxy_http or self.config.exchange.proxy_https:
            proxies: Dict[str, str] = {}
            if self.config.exchange.proxy_http:
                proxies["http"] = self.config.exchange.proxy_http
            if self.config.exchange.proxy_https:
                proxies["https"] = self.config.exchange.proxy_https
            client_config["proxies"] = proxies
            logger.info("Proxy configured: %s", proxies)

        return exchange_cls(client_config)

    def fetch_ohlcv(
        self,
        symbol: str | None = None,
        timeframe: str | None = None,
        limit: int | None = None,
        since: int | None = None,
    ) -> pd.DataFrame:
        """Fetch historical candlestick data (OHLCV); returns a DataFrame."""
        # Fallback to config defaults if parameters not provided
        symbol = symbol or self.config.market_data.symbol
        timeframe = timeframe or self.config.market_data.timeframe
        limit = limit or self.config.market_data.limit

        try:
            logger.info("Fetching %s bars of %s %s...", limit, symbol, timeframe)

            # Call the underlying ccxt interface for raw list data
            ohlcv_list = self._client.fetch_ohlcv(
                symbol=symbol, timeframe=timeframe, limit=limit, since=since
            )

            # Return an empty DataFrame with headers if no data received
            if not ohlcv_list:
                logger.warning("No candlestick data received")
                return pd.DataFrame(
                    columns=["timestamp", "open", "high", "low", "close", "volume"]
                )

            # Convert list to DataFrame with explicit column names
            df = pd.DataFrame(
                ohlcv_list,
                columns=["timestamp", "open", "high", "low", "close", "volume"],
            )

            # Time conversion: ccxt returns millisecond timestamps → readable datetime
            df["datetime"] = pd.to_datetime(df["timestamp"], unit="ms")

            # Set datetime as index for downstream use in backtesting and charting
            df.set_index("datetime", inplace=True)

            logger.info("Successfully fetched %s candles", len(df))
            return df

        except Exception as e:
            logger.warning("Failed to fetch candlestick data: %s", e)
            return pd.DataFrame(
                columns=["timestamp", "open", "high", "low", "close", "volume"]
            )

    def fetch_current_price(self, symbol: str | None = None) -> Optional[float]:
        """Fetch the latest traded price."""
        symbol = symbol or self.config.market_data.symbol

        try:
            # Fetch ticker (includes high, low, bid, ask, last, etc.)
            ticker: Dict[str, Any] = self._client.fetch_ticker(symbol)

            # Safely retrieve the 'last' field (last traded price)
            last = ticker.get("last")

            # Return float if valid, None if data is missing
            return float(last) if last is not None else None

        except Exception as e:
            logger.warning("Failed to fetch price for %s: %s", symbol, e)
            return None


# Asynchronous client: real-time stream, production monitoring and trading
# (shared connection + reconnection)


class MarketStreamer:
    """
    Asynchronous market data stream: wraps ccxt.pro for real-time OHLCV / Ticker
    subscriptions.

    Resource management: all watch_* methods share one exchange instance (lazy
    initialization). Multiple symbols / streams share a single WebSocket connection,
    avoiding exchange IP / connection-count limits.
    Closing: callers must explicitly call ``await streamer.close()`` when done, or
    use ``async with streamer: ...``. Multiple calls to close() are safe (idempotent).
    """

    async def __aenter__(self) -> "MarketStreamer":
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    def __init__(self, config: AppConfig):
        self.config = config
        # Initialized to None; connection is created only when first watch_* is called
        self._exchange: Any = None

    def _get_exchange(self):
        """Get or create the shared ccxt.pro instance (lazy init, created once)."""
        if self._exchange is None:
            self._exchange = self._create_ccxt_pro_client()
        return self._exchange

    async def _force_reconnect(self) -> None:
        """Force-close the current connection; next _get_exchange() call creates a new one.
        Used after timeout / silent disconnect."""
        if self._exchange is not None:
            # Must await to ensure the old connection is fully released
            await self._exchange.close()
            self._exchange = None

    async def _safe_watch(
        self,
        method_name: str,       # ccxt method name, e.g. 'watch_ohlcv'
        *args: Any,
        retry_delay: int = 5,   # seconds to wait before retrying after failure
        max_failures: int = 5,  # maximum consecutive failure count
        timeout_seconds: int = 30,  # treat as disconnected if no data in this many seconds
    ) -> AsyncIterator[Any]:
        failures = 0
        while True:
            exchange = self._get_exchange()
            method = getattr(exchange, method_name)
            try:
                # Key point: asyncio.wait_for — if the exchange sends no data for
                # timeout_seconds, raise TimeoutError immediately
                data = await asyncio.wait_for(
                    method(*args),
                    timeout=timeout_seconds,
                )
                failures = 0  # Reset failure counter on any successful receive
                yield data
            except asyncio.CancelledError:
                # Triggered when the task is cancelled (e.g., Ctrl+C or task.cancel())
                logger.info("Cancellation received, closing %s stream...", method_name)
                raise  # Must propagate so the coroutine can be killed
            except asyncio.TimeoutError:
                # Handles "silent disconnect": connection open but no data flowing
                failures += 1
                logger.warning("%s response timeout, forcing reconnect...", method_name)
                await self._force_reconnect()  # Reconnect is the only fix here
                if failures >= max_failures:
                    raise
                await asyncio.sleep(retry_delay)
            except Exception as e:
                # Handle network blips, exchange API errors, etc.
                failures += 1
                logger.warning("%s error: %s", method_name, e)
                if failures >= max_failures:
                    raise
                await asyncio.sleep(retry_delay)

    def _create_ccxt_pro_client(self):
        """Create a ccxt.pro instance (same config logic as MarketDataClient)."""
        exchange_cls = _get_exchange_class(ccxt.pro, self.config.exchange.name)
        client_config: Dict[str, Any] = {"enableRateLimit": True}
        if self.config.exchange.name.lower() == "okx":
            client_config["options"] = {"defaultType": "spot"}
        if self.config.exchange.proxy_http or self.config.exchange.proxy_https:
            proxies: Dict[str, str] = {}
            if self.config.exchange.proxy_http:
                proxies["http"] = self.config.exchange.proxy_http
            if self.config.exchange.proxy_https:
                proxies["https"] = self.config.exchange.proxy_https
            client_config["proxies"] = proxies
        return exchange_cls(client_config)

    async def watch_ohlcv(
        self,
        symbol: str | None = None,
        timeframe: str | None = None,
        retry_delay: int = 5,
        max_failures: int = 10,
        timeout_seconds: int = 60,
    ) -> AsyncIterator[pd.DataFrame]:
        """
        Subscribe to a live candlestick stream; yields one new candle per iteration
        as a single-row DataFrame.
        Low candle frequency; DataFrame format is consistent with fetch_ohlcv for
        compatibility with existing strategies and backtests.

        Usage: async for df in streamer.watch_ohlcv(): ...

        Reconnection: automatically retries on network / timeout / exchange errors;
        timeout (default 60s with no data) forces reconnection.
        Cancellation: catches CancelledError and exits gracefully on task.cancel().
        """
        symbol = symbol or self.config.market_data.symbol
        timeframe = timeframe or self.config.market_data.timeframe
        async for candle in self._safe_watch(
            "watch_ohlcv",
            symbol,
            timeframe,
            retry_delay=retry_delay,
            max_failures=max_failures,
            timeout_seconds=timeout_seconds,
        ):
            # Exchange may push heartbeats or malformed data; require at least 6 elements
            # [ts, o, h, l, c, v] to avoid IndexError (especially on Ctrl+C disconnect)
            if not isinstance(candle, (list, tuple)) or len(candle) < 6:
                continue
            # Single-row DataFrame with same column layout as fetch_ohlcv
            df = pd.DataFrame(
                [{
                    "timestamp": candle[0],
                    "open": candle[1],
                    "high": candle[2],
                    "low": candle[3],
                    "close": candle[4],
                    "volume": candle[5],
                }]
            )
            df["datetime"] = pd.to_datetime(df["timestamp"], unit="ms")
            df.set_index("datetime", inplace=True)
            yield df

    async def watch_ticker(
        self,
        symbol: str | None = None,
        retry_delay: int = 5,
        max_failures: int = 10,
        timeout_seconds: int = 60,
    ) -> AsyncIterator[Dict[str, Any]]:
        """
        Subscribe to a live Ticker stream; yields one ticker dict per update
        (ccxt unified format).
        Ticker is high-frequency; keeping it as a dict avoids DataFrame conversion
        overhead. Strategy layer can convert on demand.

        Usage: async for ticker in streamer.watch_ticker(): ...

        Reconnection and cancellation: same as watch_ohlcv.
        """
        symbol = symbol or self.config.market_data.symbol
        async for ticker in self._safe_watch(
            "watch_ticker",
            symbol,
            retry_delay=retry_delay,
            max_failures=max_failures,
            timeout_seconds=timeout_seconds,
        ):
            # Yield raw dict for maximum throughput; tickers arrive multiple times/second
            yield ticker

    async def close(self) -> None:
        """
        Close the shared WebSocket connection. Should be called when the streamer
        is no longer needed (e.g., on program exit or before switching exchanges).
        Multiple calls are safe (idempotent): closing an already-closed connection
        does not raise an error.
        """
        if self._exchange is not None:
            await self._exchange.close()
            self._exchange = None


# Optional: Queue buffer — decouples producer and consumer; strategy slowdowns
# do not block WebSocket reception.
# Default queue capacity for backpressure: if 100+ items accumulate unprocessed,
# the producer suspends at put(), preventing unbounded memory growth.
DEFAULT_QUEUE_MAXSIZE = 100


async def run_stream_with_queue(
    streamer: MarketStreamer,
    queue: asyncio.Queue | None = None,
    *,
    close_streamer_on_done: bool = True,
    queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
) -> None:
    """
    Write the streamer's candle stream into a queue; consumer reads from the queue
    for strategy computation. Strategy slowdowns do not block WebSocket reception;
    when the queue is full, the producer suspends at put() (backpressure), preventing
    memory overflow.

    Parameters:
        streamer: MarketStreamer instance
        queue: if None, creates asyncio.Queue(maxsize=queue_maxsize); recommended
               to set maxsize explicitly for backpressure control
        close_streamer_on_done: if True, call await streamer.close() when producer ends
        queue_maxsize: only used when queue is None; default 100
    """
    if queue is None:
        queue = asyncio.Queue(maxsize=queue_maxsize)

    async def produce_ohlcv() -> None:
        try:
            async for df in streamer.watch_ohlcv():
                # Pack data as a tuple (type, symbol, data) and push to queue
                # If queue is full, await queue.put suspends here (backpressure)
                await queue.put(("ohlcv", streamer.config.market_data.symbol, df))
        finally:
            # Poison pill pattern: when producer ends, send None to signal the consumer
            await queue.put(None)
            if close_streamer_on_done:
                await streamer.close()

    async def consume() -> None:
        while True:
            # Wait for an item; suspends here if queue is empty (no busy-wait)
            item = await queue.get()

            # Check for poison pill
            if item is None:
                break

            # Unpack tuple
            kind, symbol, data = item[0], item[1], item[2]

            # Placeholder for business logic: add strategy computation, order logic, etc.
            logger.debug("consume: %s %s", kind, symbol)

    await asyncio.gather(produce_ohlcv(), consume())


async def run_stream_with_storage(
    streamer: MarketStreamer,
    storage_manager: StorageManager | None,
    queue: asyncio.Queue | None = None,
    *,
    queue_maxsize: int = 100,
) -> None:
    """
    Streamer -> Queue -> consumer (write DB + strategy placeholder).
    If storage_manager is None, only consume without writing to DB.
    """
    if queue is None:
        queue = asyncio.Queue(maxsize=queue_maxsize)

    async def produce():
        try:
            async for df in streamer.watch_ohlcv():
                await queue.put(("ohlcv", streamer.config.market_data.symbol, streamer.config.market_data.timeframe, df))
        finally:
            await queue.put(None)

    async def consume():
        while True:
            item = await queue.get()
            if item is None:
                break
            kind, symbol, timeframe, data = item[0], item[1], item[2], item[3]
            if kind == "ohlcv" and storage_manager and not data.empty:
                await storage_manager.push(symbol, timeframe, data)
            # Continue here: strategy computation, signal dispatch, etc.

    await asyncio.gather(produce(), consume())


async def run_stream_with_strategy_and_risk(
    streamer: MarketStreamer,
    storage_manager: StorageManager | None,
    strategy: Any,
    risk_engine: Any,
    config: AppConfig,
    queue: asyncio.Queue | None = None,
    *,
    queue_maxsize: int = 100,
    exchange_client: Any = None,
    account_equity: float = 0.0,
    risk_pct: float = 0.01,
    heartbeat_interval_sec: float = 30.0,
) -> None:
    """
    Streamer -> Queue -> consumer: write DB + strategy computation + Sizer +
    risk gate + heartbeat detection (Day 10-12).

    Pipeline:
    1. If storage_manager is available, warm up the strategy by prefilling the
       candle window from DB (hot start).
    2. Producer: each candle from watch_ohlcv is pushed into the queue
       (kind, symbol, timeframe, df).
    3. Consumer: write to DB, then push rows to strategy.update_candle(row);
       for non-HOLD signals, compute amount via Sizer, run process_signal
       pre-check, and execute if approved.
    4. Heartbeat task: every heartbeat_interval_sec seconds, check whether more
       than N strategy timeframe periods have elapsed without a candle
       (N = config.strategy.heartbeat_timeout_bars); log CRITICAL on timeout.

    Parameters:
        streamer: MarketStreamer
        storage_manager: can be None (no DB write, no warm-up)
        strategy: StrategyBase subclass instance; symbol/timeframe must match streamer
        risk_engine: RiskEngine with get_total_delta() and latest_prices
        config: AppConfig (with config.risk, config.strategy)
        exchange_client: optional; implement create_order(signal) for live trading
        account_equity: used by Sizer for position sizing
        risk_pct: Sizer per-trade risk fraction
        heartbeat_interval_sec: heartbeat check interval (seconds)
    """
    if queue is None:
        queue = asyncio.Queue(maxsize=queue_maxsize)

    # Hot start: prefill strategy candle window from TimescaleDB for instant restart
    if storage_manager and hasattr(strategy, "warm_up"):
        try:
            ok = await strategy.warm_up(storage_manager)
            if ok:
                logger.info("Strategy %s warm-up complete; candle window prefilled", getattr(strategy, "name", "?"))
        except Exception as e:
            logger.warning("Strategy warm_up failed (cold start): %s", e)

    last_candle_ts: float = time.time()

    async def produce() -> None:
        try:
            async for df in streamer.watch_ohlcv():
                await queue.put((
                    "ohlcv",
                    streamer.config.market_data.symbol,
                    streamer.config.market_data.timeframe,
                    df,
                ))
        finally:
            await queue.put(None)

    async def consume() -> None:
        nonlocal last_candle_ts
        while True:
            item = await queue.get()
            if item is None:
                queue.task_done()
                break
            kind, symbol, timeframe, data = item[0], item[1], item[2], item[3]
            if kind == "ohlcv" and not data.empty:
                last_candle_ts = time.time()
                if storage_manager:
                    await storage_manager.push(symbol, timeframe, data)
                for _, row in data.iterrows():
                    sig = strategy.update_candle(row)
                    if sig and sig.get("action") != ACTION_HOLD:
                        await process_signal(
                            sig,
                            risk_engine,
                            config.risk,
                            exchange_client,
                            account_equity=account_equity,
                            risk_pct=risk_pct,
                        )
            queue.task_done()

    async def heartbeat_check() -> None:
        """Dead man's switch: log CRITICAL if no candles received for N periods."""
        timeout_bars = getattr(config.strategy, "heartbeat_timeout_bars", 2)
        while True:
            await asyncio.sleep(heartbeat_interval_sec)
            if is_candle_stale(last_candle_ts, strategy.timeframe, max_missing_bars=timeout_bars):
                logger.critical(
                    "Data stream timeout — no candles received for %s %s periods",
                    timeout_bars,
                    strategy.timeframe,
                )

    try:
        heartbeat_task = asyncio.create_task(heartbeat_check())
        await asyncio.gather(produce(), consume())
    finally:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass


async def run_stream_with_gap_fill_v2(
    config: AppConfig,
    storage_manager: StorageManager | None,
    *,
    buffer_seconds: float = 3.0,
    queue_maxsize: int = 100,
) -> None:
    """
    Production-grade disconnect recovery: open WebSocket into a buffer first,
    then backfill historical gaps via REST, merge and deduplicate, write to DB,
    then switch to the live stream.
    Avoids ordering issues caused by interleaving REST gap-fill with WebSocket
    data in the queue.
    """
    symbol = config.market_data.symbol
    timeframe = config.market_data.timeframe
    streamer = MarketStreamer(config)
    client = MarketDataClient(config)
    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=queue_maxsize)
    buffer: list[tuple[Any, ...]] = []
    phase: str = "buffer"

    async def produce() -> None:
        nonlocal phase
        try:
            async for df in streamer.watch_ohlcv():
                recs = dataframe_to_records(df, symbol, timeframe)
                if phase == "buffer":
                    buffer.extend(recs)
                else:
                    if not df.empty:
                        await queue.put(("ohlcv", symbol, timeframe, df))
        except asyncio.CancelledError:
            raise
        finally:
            await queue.put(None)

    async def consume() -> None:
        while True:
            item = await queue.get()
            if item is None:
                break
            kind, s, tf, data = item[0], item[1], item[2], item[3]
            if kind == "ohlcv" and storage_manager and not data.empty:
                await storage_manager.push(s, tf, data)

    produce_task = asyncio.create_task(produce())
    try:
        await asyncio.sleep(buffer_seconds)
        if storage_manager:
            last_ts = await storage_manager.get_last_timestamp(symbol, timeframe)
            if last_ts is not None:
                since_ms = int(last_ts.timestamp() * 1000) + 1
                fill_df = client.fetch_ohlcv(symbol=symbol, timeframe=timeframe, since=since_ms)
                if not fill_df.empty:
                    gap_records = dataframe_to_records(fill_df, symbol, timeframe)
                    by_key: dict[tuple[Any, ...], tuple[Any, ...]] = {}
                    for r in gap_records + buffer:
                        by_key[(r[0], r[1], r[2])] = r
                    merged = sorted(by_key.values(), key=lambda x: x[0])
                    await storage_manager.push_records(merged)
                    logger.info("Gap fill complete (with buffer merge): %s records", len(merged))
            buffer.clear()
        phase = "stream"
        await asyncio.gather(produce_task, consume())
    finally:
        produce_task.cancel()
        try:
            await produce_task
        except asyncio.CancelledError:
            pass
        await streamer.close()


# Synchronous polling demo (uses MarketDataClient only)


def run_simple_collect_loop(
    client: MarketDataClient,
    symbol: str | None = None,
    interval_seconds: int = 60,
) -> None:
    """Simple polling demo: periodically fetch price and candles (synchronous; for testing only)."""
    symbol = symbol or client.config.market_data.symbol

    while True:
        # 1. Log current time for readability
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        logger.info("[%s] Starting data collection...", ts_str)

        # 2. Fetch the latest price (single call)
        price = client.fetch_current_price(symbol)
        logger.info("  Latest price %s: %s", symbol, price)

        # 3. Fetch the most recent 10 candles
        ohlcv_df = client.fetch_ohlcv(symbol=symbol, limit=10)

        # 4. Basic validation and logging
        if not ohlcv_df.empty:
            logger.info("  Recent candle count: %s", len(ohlcv_df))
            logger.info("  Latest close: %s", ohlcv_df["close"].iloc[-1])

        # 5. Blocking wait — time.sleep blocks the entire thread
        # Note: in async programs use asyncio.sleep; this function is intentionally sync
        time.sleep(interval_seconds)
