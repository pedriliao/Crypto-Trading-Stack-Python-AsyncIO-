-- 1. Create the main OHLCV table (timestamps stored as TIMESTAMPTZ in UTC)
CREATE TABLE IF NOT EXISTS ohlcv (
    timestamp TIMESTAMPTZ NOT NULL,
    symbol VARCHAR(20) NOT NULL,
    timeframe VARCHAR(5) NOT NULL,
    open DOUBLE PRECISION NOT NULL,
    high DOUBLE PRECISION NOT NULL,
    low DOUBLE PRECISION NOT NULL,
    close DOUBLE PRECISION NOT NULL,
    volume DOUBLE PRECISION NOT NULL
);

-- 2. Convert to Hypertable partitioned by timestamp, 7-day chunks
SELECT create_hypertable('ohlcv', 'timestamp', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

-- 2.1 Unique constraint: prevents primary-key conflicts when gap-fill and stream data overlap.
--     The application layer uses UPSERT. Re-running this on an existing constraint will error — safely ignorable.
ALTER TABLE ohlcv ADD CONSTRAINT ohlcv_unique_ts_symbol_tf UNIQUE (timestamp, symbol, timeframe);

-- 3. Composite index: covers the most frequent strategy query pattern (symbol, timeframe, timestamp DESC)
CREATE INDEX IF NOT EXISTS ix_ohlcv_symbol_timeframe_ts ON ohlcv (symbol, timeframe, timestamp DESC);

-- 4. Enable compression (segmented by symbol, auto-compress chunks older than 30 days)
ALTER TABLE ohlcv SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'symbol,timeframe'
);
-- Auto-compress policy: chunks older than 30 days are compressed automatically.
-- Re-running this if the policy already exists will error — safely ignorable or run only once.
SELECT add_compression_policy('ohlcv', INTERVAL '30 days');
