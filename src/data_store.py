from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path

import asyncpg
import pandas as pd

from .config import AppConfig

logger = logging.getLogger(__name__)

# Default queue capacity (backpressure)
DEFAULT_QUEUE_MAXSIZE = 1000
# Batch write: flush when count threshold or time interval is reached
DEFAULT_BATCH_SIZE = 100
DEFAULT_FLUSH_INTERVAL_SEC = 5

# Single record format: (timestamp_utc, symbol, timeframe, open, high, low, close, volume)
OHLCV_RECORD = tuple  # type hint only


def _ensure_utc(ts: datetime) -> datetime:
    """
    Normalize a naive (no timezone) or aware (with timezone) datetime to UTC.
    """
    if ts.tzinfo is None:
        # Naive datetime: attach UTC timezone directly
        # Assumes the input is already in UTC or should be treated as UTC
        return ts.replace(tzinfo=timezone.utc)

    # Aware datetime: convert to UTC (handles any timezone offset)
    return ts.astimezone(timezone.utc)


def dataframe_to_records(df: pd.DataFrame, symbol: str, timeframe: str) -> list[OHLCV_RECORD]:
    """
    Convert an OHLCV DataFrame into a list of
    (timestamp, symbol, timeframe, open, high, low, close, volume) tuples.
    """
    records: list[OHLCV_RECORD] = []

    for _, row in df.iterrows():
        # row.name is the DataFrame index (typically a datetime in financial data)
        # Convert pandas Timestamp to Python native datetime if necessary
        ts_raw = row.name.to_pydatetime() if hasattr(row.name, "to_pydatetime") else row.name

        # Normalize to UTC
        ts = _ensure_utc(ts_raw)

        records.append((
            ts,                      # UTC timestamp
            symbol,                  # trading pair, e.g. "BTC/USDT"
            timeframe,               # candle period, e.g. "1h"
            float(row["open"]),      # open price
            float(row["high"]),      # high price
            float(row["low"]),       # low price
            float(row["close"]),     # close price
            float(row["volume"]),    # volume
        ))

    return records


class StorageManager:
    """
    Async storage manager: producer calls push() to enqueue data; a background
    worker flushes batches to TimescaleDB. When the queue is full, push() blocks
    (backpressure).
    """

    def __init__(
        self,
        dsn: str,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
        flush_interval: int = DEFAULT_FLUSH_INTERVAL_SEC,
        queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
    ):
        self.dsn = dsn  # database connection string
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        # In-memory queue acting as buffer between producer and consumer
        self._queue_maxsize = queue_maxsize
        self._queue: asyncio.Queue[OHLCV_RECORD] = asyncio.Queue(maxsize=queue_maxsize)
        self._pool: asyncpg.Pool | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._is_running = True

    @property
    def queue_load(self) -> float:
        """Queue utilization [0, 1] for backpressure monitoring.
        Sustained values near 1.0 indicate writes cannot keep up with ingest."""
        if self._queue_maxsize <= 0:
            return 0.0
        return self._queue.qsize() / self._queue_maxsize

    async def start(self) -> None:
        """Create the connection pool and start the background write worker."""
        # Connection pool: min 1, max 4 concurrent DB connections
        self._pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=4)
        # Background worker: drains the queue and batch-writes to DB
        self._worker_task = asyncio.create_task(self._worker())
        logger.info("StorageManager started: batch_size=%s, flush_interval=%ss", self.batch_size, self.flush_interval)

    async def stop(self) -> None:
        """Graceful shutdown: wait for all queued items to be processed, then cancel
        the worker and close the connection pool."""
        self._is_running = False
        # 1. Wait until all put() items have been get() and task_done() to avoid data loss
        await self._queue.join()
        # 2. Cancel the worker task
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        if self._pool:
            await self._pool.close()
            self._pool = None
        logger.info("StorageManager stopped")

    async def _worker(self) -> None:
        """
        Background consumer: moves data from the in-memory queue to the database.
        """
        buffer: list[OHLCV_RECORD] = []  # in-memory buffer for batch accumulation
        last_flush = asyncio.get_event_loop().time()  # timestamp of last DB write

        # Helper: mark all buffered items as done to unblock join()
        def mark_buffer_done() -> None:
            for _ in buffer:
                self._queue.task_done()

        while True:
            # --- Check 1: is the system shutting down? ---
            if not self._is_running:
                # Flush any remaining data before exiting
                if buffer and self._pool:
                    try:
                        await self._bulk_upsert_with_retry(buffer)
                    except Exception as e:
                        logger.exception("StorageManager: final flush before exit failed: %s", e)
                mark_buffer_done()
                buffer = []
                break

            try:
                # --- Step 2: dequeue an item ---
                try:
                    # Wait up to 1 second for new data
                    # The timeout ensures the loop still checks the flush-interval
                    # condition even when no new data arrives
                    item = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                    buffer.append(item)
                except asyncio.TimeoutError:
                    pass  # No new data in 1 second; proceed to flush check

                now = asyncio.get_event_loop().time()

                # --- Step 3: decide whether to flush ---
                # Condition A: buffer reached batch_size (batch write)
                # Condition B: flush_interval elapsed with non-empty buffer (time-based flush)
                should_flush = len(buffer) >= self.batch_size or (
                    (now - last_flush) >= self.flush_interval and buffer
                )

                if should_flush and buffer:
                    try:
                        await self._bulk_upsert_with_retry(buffer)
                        last_flush = now
                    except Exception as e:
                        logger.exception("StorageManager worker: batch write failed (retries exhausted): %s", e)

                    mark_buffer_done()
                    buffer = []

            # --- Check 4: handle interrupts ---
            except asyncio.CancelledError:
                # Triggered by task.cancel() (typically on forced shutdown)
                if buffer and self._pool:
                    try:
                        await self._bulk_upsert_with_retry(buffer)
                    except Exception as e:
                        logger.exception("StorageManager: flush before cancellation failed: %s", e)
                mark_buffer_done()
                break
            except Exception as e:
                # Catch unexpected errors; log them so the worker keeps running
                logger.exception("StorageManager worker runtime error: %s", e)

    def _is_connection_error(self, e: BaseException) -> bool:
        """Return True if the exception is connection-related (disconnect, timeout, etc.)
        — these are worth retrying with a fresh pool."""
        if isinstance(e, (ConnectionError, OSError)):
            return True
        name = type(e).__name__
        if "Connection" in name or "Interface" in name or "Timeout" in name or "Network" in name:
            return True
        return False

    async def _reconnect_pool(self) -> None:
        """Close the current pool and create a new one from self.dsn
        (used for recovery after a DB disconnect)."""
        if self._pool:
            try:
                await self._pool.close()
            except Exception:
                pass
            self._pool = None
        self._pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=4)
        logger.info("StorageManager: connection pool rebuilt")

    async def _bulk_upsert_with_retry(
        self,
        records: list[OHLCV_RECORD],
        *,
        max_retries: int = 3,
        retry_delay: float = 2.0,
    ) -> None:
        """
        Batch upsert with retry logic.
        Core logic: retry on network errors with a fresh pool; raise immediately
        on SQL logic errors.
        """
        last_error: BaseException | None = None

        for attempt in range(max_retries):
            try:
                await self._bulk_upsert(records)
                return  # success

            except Exception as e:
                last_error = e

                # Don't retry if the pool is gone or the error is not connection-related
                # (e.g., SQL syntax error, column overflow — retrying won't help)
                if not self._pool or not self._is_connection_error(e):
                    raise

                if attempt < max_retries - 1:
                    logger.warning(
                        "StorageManager: write failed (attempt %s/%s), reconnecting in %ss: %s",
                        attempt + 1, max_retries, retry_delay, e,
                    )
                    await asyncio.sleep(retry_delay)
                    await self._reconnect_pool()
                else:
                    raise last_error

        if last_error:
            raise last_error

    async def _bulk_upsert(self, records: list[OHLCV_RECORD]) -> None:
        """
        Batch UPSERT: on conflict, update with the latest data to prevent
        primary key violations when gap-fill data overlaps with the live stream.
        """
        if not self._pool or not records:
            return
        n = len(records)
        cols = ("timestamp", "symbol", "timeframe", "open", "high", "low", "close", "volume")
        # Build parameter placeholders: record 1 → ($1..$8), record 2 → ($9..$16), etc.
        placeholders = []
        for i in range(n):
            base = i * 8 + 1
            placeholders.append(f"(${base},${base+1},${base+2},${base+3},${base+4},${base+5},${base+6},${base+7})")
        # INSERT ... VALUES (...) ON CONFLICT (timestamp, symbol, timeframe) DO UPDATE SET ...
        # EXCLUDED refers to the row that was rejected by the conflict; use it to overwrite stale data
        sql = (
            "INSERT INTO ohlcv (" + ", ".join(cols) + ") VALUES "
            + ", ".join(placeholders)
            + " ON CONFLICT (timestamp, symbol, timeframe) DO UPDATE SET "
            "open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, "
            "close = EXCLUDED.close, volume = EXCLUDED.volume"
        )
        # Flatten records into a 1-D list to match positional placeholders
        args = [v for r in records for v in r]
        async with self._pool.acquire() as conn:
            await conn.execute(sql, *args)
        logger.debug("[Storage] Batch upsert: %s records", n)

    async def push(self, symbol: str, timeframe: str, df: pd.DataFrame) -> None:
        """
        Producer interface: split a DataFrame into individual rows and enqueue them.
        DataFrame must have a datetime index and open/high/low/close/volume columns.
        When the queue is full, this call blocks (backpressure) until the worker
        drains some capacity.
        """
        for _, row in df.iterrows():
            ts = _ensure_utc(row.name.to_pydatetime() if hasattr(row.name, "to_pydatetime") else row.name)
            record: OHLCV_RECORD = (
                ts,
                symbol,
                timeframe,
                float(row["open"]),
                float(row["high"]),
                float(row["low"]),
                float(row["close"]),
                float(row["volume"]),
            )
            # Blocks if queue is full → backpressure
            await self._queue.put(record)

    async def push_records(self, records: list[OHLCV_RECORD]) -> None:
        """
        Enqueue multiple pre-built records (used for batch writes after gap-fill merge).
        Blocks on full queue, consistent with push() behavior.
        """
        for r in records:
            await self._queue.put(r)

    async def get_last_timestamp(self, symbol: str, timeframe: str) -> datetime | None:
        """
        Query the latest timestamp (UTC) in the ohlcv table for the given
        symbol + timeframe. Used during gap-fill to determine where to start
        the historical backfill.
        """
        if not self._pool:
            return None
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT timestamp FROM ohlcv WHERE symbol = $1 AND timeframe = $2 ORDER BY timestamp DESC LIMIT 1",
                symbol,
                timeframe,
            )
            return row["timestamp"] if row else None

    async def fetch_ohlcv_dataframe(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 100,
    ) -> pd.DataFrame:
        """
        High-performance query interface for RiskEngine / strategy warm-up.

        Fetches the most recent `limit` OHLCV records from TimescaleDB.

        Returns:
        - index: DatetimeIndex (UTC ascending)
        - columns: ['open', 'high', 'low', 'close', 'volume']

        Notes:
        - Lightweight read of a short time window; does not impact the write path
        - Column layout matches the convention expected by analytics.RiskEngine
          for direct vectorized computation of VaR / Sharpe etc.
        """
        if not self._pool:
            logger.error("StorageManager.fetch_ohlcv_dataframe: connection pool not started")
            return pd.DataFrame()

        query = """
            SELECT timestamp, open, high, low, close, volume
            FROM ohlcv
            WHERE symbol = $1 AND timeframe = $2
            ORDER BY timestamp DESC
            LIMIT $3
        """

        async with self._pool.acquire() as conn:
            rows = await conn.fetch(query, symbol, timeframe, limit)

        if not rows:
            return pd.DataFrame()

        # asyncpg.Record -> dict -> DataFrame
        records = [dict(r) for r in rows]
        df = pd.DataFrame.from_records(records)

        # Industry standard: UTC DatetimeIndex, sorted ascending
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        df.set_index("timestamp", inplace=True)
        df.sort_index(inplace=True)

        # Return only the columns used by risk engine / strategy
        return df[["open", "high", "low", "close", "volume"]]


# Parquet export: chunked reads to avoid OOM on million-row datasets
EXPORT_CHUNK_SIZE = 50_000


async def export_ohlcv_to_parquet(
    pool: asyncpg.Pool,
    base_dir: str = "data/archive",
    symbol: str | None = None,
    timeframe: str = "1m",
    *,
    chunk_size: int = EXPORT_CHUNK_SIZE,
    compression: str = "snappy",
) -> None:
    """
    Export ohlcv data to Parquet files, partitioned by symbol and year-month.
    Chunked fetching reduces memory and CPU usage; uses pyarrow + snappy compression.

    Directory structure: base_dir / {symbol} / {year}_{month}.parquet

    Logic:
    1. Discover all symbols (or use the provided one)
    2. For each symbol, paginate through records using OFFSET/LIMIT (chunk_size=50,000)
    3. Concatenate chunks into a full DataFrame
    4. Group by year and month
    5. Write to: data/archive/BTC_USDT/2023_10.parquet
    """
    base = Path(base_dir)

    async with pool.acquire() as conn:
        if symbol:
            symbols = [symbol]
        else:
            rows = await conn.fetch("SELECT DISTINCT symbol FROM ohlcv")
            symbols = [r["symbol"] for r in rows]

        for sym in symbols:
            offset = 0
            all_chunks: list[pd.DataFrame] = []
            while True:
                # Paginated query: fetch chunk_size rows at a time to avoid OOM
                chunk = await conn.fetch(
                    """
                    SELECT timestamp, symbol, timeframe, open, high, low, close, volume
                    FROM ohlcv
                    WHERE symbol = $1 AND timeframe = $2
                    ORDER BY timestamp
                    LIMIT $3 OFFSET $4
                    """,
                    sym, timeframe, chunk_size, offset,
                )

                if not chunk:
                    break

                pdf = pd.DataFrame([dict(r) for r in chunk])
                pdf["timestamp"] = pd.to_datetime(pdf["timestamp"], utc=True)
                all_chunks.append(pdf)
                offset += len(chunk)

                if len(chunk) < chunk_size:
                    break

            if not all_chunks:
                continue

            # Merge all chunks into one DataFrame
            full = pd.concat(all_chunks, ignore_index=True)

            # Partition by year and month for manageable file sizes
            for (year, month), grp in full.groupby([full["timestamp"].dt.year, full["timestamp"].dt.month]):
                # File path: data/archive/BTC_USDT/2026_02.parquet
                # Replace "/" in symbol to avoid filesystem path confusion
                grp_path = base / sym.replace("/", "_") / f"{year}_{month:02d}.parquet"
                grp_path.parent.mkdir(parents=True, exist_ok=True)

                # Parquet preserves data types (timestamp stays datetime on read)
                # and is much smaller than CSV
                grp.set_index("timestamp").to_parquet(grp_path, index=True, compression=compression)
