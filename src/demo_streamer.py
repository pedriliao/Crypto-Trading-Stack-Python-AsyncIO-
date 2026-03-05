"""
Demo candlestick stream: when WebSocket cannot connect, uses REST polling or
synthetic data to quickly demonstrate the automated order flow.

Usage: enable with environment variable DEMO_MODE=1 or command line --demo.
Each candle interval is ~15 seconds (simulating 1m at 4x speed); first trade
visible in ~2-3 minutes.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, AsyncIterator

import pandas as pd

logger = logging.getLogger(__name__)

# Demo mode: candle interval in seconds; smaller value triggers signals faster
# (12 seconds → first trade visible in ~2-3 minutes)
DEMO_CANDLE_INTERVAL = 12


def _is_demo_mode() -> bool:
    return os.environ.get("DEMO_MODE", "").strip() in ("1", "true", "yes")


class DemoKlineStreamer:
    """
    Demo candlestick stream: synthetic price sequence triggers EMA golden/death
    cross within 2-3 minutes, enabling rapid verification of the automated
    order flow.
    Interface-compatible with MarketStreamer (both expose a watch_ohlcv async
    generator).
    """

    def __init__(self, config: Any, base_price: float = 3900.0):
        self.config = config
        self.base_price = base_price
        self._closed = False

    async def watch_ohlcv(
        self,
        symbol: str | None = None,
        timeframe: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[pd.DataFrame]:
        """
        Synthetic candle stream: price rises then falls, triggering a death cross
        after ~12 candles and a golden cross after ~5 more candles.
        Interval between candles: DEMO_CANDLE_INTERVAL seconds.
        """
        symbol = symbol or self.config.market_data.symbol
        timeframe = timeframe or self.config.market_data.timeframe

        # Synthetic price sequence: 6 rising bars, 8 falling bars, 6 rising bars
        # (designed to trigger EMA crossovers in both directions)
        price_seq = [
            self.base_price,
            self.base_price + 10,
            self.base_price + 20,
            self.base_price + 30,
            self.base_price + 35,
            self.base_price + 40,
            self.base_price + 35,
            self.base_price + 25,
            self.base_price + 15,
            self.base_price + 5,
            self.base_price - 5,
            self.base_price - 10,
            self.base_price,
            self.base_price + 5,
            self.base_price + 15,
            self.base_price + 25,
            self.base_price + 30,
            self.base_price + 35,
            self.base_price + 40,
        ]
        # Loop the sequence to continuously generate signals
        idx = 0
        interval = DEMO_CANDLE_INTERVAL
        logger.info(
            "[Demo mode] Synthetic candle stream started: %s %s, interval %d seconds",
            symbol,
            timeframe,
            interval,
        )
        while not self._closed:
            price = price_seq[idx % len(price_seq)]
            ts = int(datetime.now(timezone.utc).timestamp() * 1000)
            candle = {
                "timestamp": ts,
                "open": price,
                "high": price + 2,
                "low": price - 2,
                "close": price,
                "volume": 100.0,
            }
            df = pd.DataFrame([candle])
            df["datetime"] = pd.to_datetime(df["timestamp"], unit="ms")
            df.set_index("datetime", inplace=True)
            yield df
            idx += 1
            await asyncio.sleep(interval)

    async def close(self) -> None:
        self._closed = True
