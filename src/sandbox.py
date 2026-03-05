"""
TradingSandbox orchestrator: self-check and recovery, strategy warm-up,
market-data-driven execution, virtual matching and risk control in one place.

Design goals (Day 16-19):
- Aggregate config, storage, streamer, risk_engine, and ledger; orchestrate the
  market data stream, strategy, risk gate, and virtual matching in a unified loop.
- Implement a "simulated gateway": after Risk Gate approval, call Ledger for
  virtual execution rather than sending a network order.
- Support strategy warm-up: pull candles from DB to prefill data_window; instant
  signal capability after process restart.
- Support heartbeat monitoring: log CRITICAL if no data received for N minutes.
- Support daily virtual account report: total equity, cash, fee expenditure, etc.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, List

from src.execution import process_signal
from src.paper_trading import VirtualLedger
from src.strategy_base import ACTION_HOLD

logger = logging.getLogger(__name__)

# Dashboard state type (import guarded to avoid circular imports)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.dashboard_state import DashboardBackendState

# Heartbeat alert threshold: log CRITICAL if no candle received for this many seconds
HEARTBEAT_STALE_SECONDS = 600  # 10 minutes


def log_daily_report(ledger: VirtualLedger, risk_engine: Any) -> None:
    """
    Print the daily virtual account report.

    Useful for operations review: total assets, cash, cumulative fee expenditure, etc.
    Can be called by a scheduled task or at end-of-day.

    Parameters:
        ledger: VirtualLedger instance; must have get_balance() and history.
        risk_engine: RiskEngine instance; must have get_total_delta() (total equity
                     denominated in base_currency).
    """
    total_equity = risk_engine.get_total_delta()
    cash = ledger.get_balance("USDT")
    fees = sum(r.fee for r in ledger.history)
    logger.info(
        "[Virtual Account Report] Total equity: %.2f USDT | Cash: %.2f USDT | Fees paid: %.2f USDT",
        total_equity,
        cash,
        fees,
    )


class TradingSandbox:
    """
    Trading sandbox orchestrator: market stream → strategy → risk pre-check →
    virtual matching (Ledger) → sync RiskEngine.

    Responsibilities:
    1. Self-check and restore / initialize virtual balances (Ledger already _load
       on construction).
    2. Warm up strategies: fetch the latest N candles from storage to prefill
       strategy.data_window.
    3. Feed the market stream (watch_ohlcv) accurately to the strategy; route
       approved signals through the simulated gateway (ledger.execute_trade).
    4. Immediately call risk_engine.sync_from_ledger(ledger) after each fill to
       keep VaR/Delta calculations current.
    5. Optional: heartbeat monitoring (alert on data timeout) and daily virtual
       account report.
    """

    def __init__(
        self,
        config: Any,
        storage: Any,
        streamer: Any,
        risk_engine: Any,
        ledger: VirtualLedger,
        dashboard_state: "DashboardBackendState | None" = None,
    ) -> None:
        """
        Initialize the sandbox.

        Parameters:
            config: AppConfig; must contain config.risk and config.paper.
            storage: storage manager; must implement
                     fetch_ohlcv_dataframe(symbol, timeframe, limit) for warm-up.
            streamer: market streamer; must implement watch_ohlcv() async generator
                      yielding single-candle DataFrames.
            risk_engine: RiskEngine for Delta pre-check, get_total_delta,
                         sync_from_ledger, and latest_prices.
            ledger: VirtualLedger for virtual execution and persistence.
            dashboard_state: optional; if provided, signal records and equity
                             snapshots are appended for the frontend API.
        """
        self.config = config
        self.storage = storage
        self.streamer = streamer
        self.risk_engine = risk_engine
        self.ledger = ledger
        self.dashboard_state = dashboard_state
        self.strategies: List[Any] = []
        # Heartbeat: timestamp of last received candle (time.time()); used by the
        # heartbeat task to detect data stream timeouts
        self._last_data_ts: float = 0.0
        # Signal lock: ensures only one _handle_signal runs at a time, preventing
        # race conditions between process_signal and sync_from_ledger under high
        # signal frequency (see stress test report)
        self._signal_lock: asyncio.Lock = asyncio.Lock()

    async def add_strategy(self, strategy: Any) -> None:
        """
        Add a strategy and warm it up: fetch the most recent N candles from storage
        (e.g., TimescaleDB) to prefill strategy.data_window.

        Ensures the first signal fires immediately after restart without waiting for
        N live candles, enabling high availability.
        If storage is unavailable or the strategy has no warm_up, the strategy is
        simply appended without prefilling.

        Parameters:
            strategy: strategy instance with name, symbol, timeframe, and
                      warm_up(storage) method.
        """
        logger.info("Warming up strategy: %s for %s %s", strategy.name, strategy.symbol, strategy.timeframe)
        if self.storage and hasattr(strategy, "warm_up"):
            ok = await strategy.warm_up(self.storage)
            if ok:
                logger.info("Strategy %s warm-up complete", strategy.name)
            else:
                logger.warning("Strategy %s warm-up returned no data; cold start", strategy.name)
        self.strategies.append(strategy)

    def _get_equity_usdt(self) -> float:
        """
        Virtual total equity (USDT): used by Sizer and the risk gate as
        account_equity.

        Uses RiskEngine.get_total_delta() directly, because sync_from_ledger has
        already translated Ledger balances into RiskEngine positions; total Delta
        equals cash + all asset market values (denominated in base_currency).
        """
        return self.risk_engine.get_total_delta()

    async def _handle_signal(
        self,
        signal: dict,
        strategy_name: str = "",
    ) -> None:
        """
        Pre-check → virtual matching → sync RiskEngine positions (Step 5: simulated gateway).

        Uses _signal_lock to serialize execution, preventing races between
        process_signal and sync_from_ledger under high-frequency signals.
        If dashboard_state is injected, appends a signal record (including risk gate
        status / rejection reason) and an equity snapshot for the frontend.

        Flow:
        1. If dashboard_state.panic_stop is True, record the signal as "blocked"
           without executing.
        2. Call process_signal(...) for risk pre-check and Sizer sizing.
        3. If dashboard_state is set, append a SignalRecord (APPROVED/REJECTED + reason).
        4. If risk check failed, return immediately.
        5. Fetch the current price from risk_engine.latest_prices; return if invalid.
        6. Call ledger.execute_trade(...), then risk_engine.sync_from_ledger(ledger).
        7. If dashboard_state is set, append an equity snapshot.
        """
        state = self.dashboard_state

        async with self._signal_lock:
            # Emergency stop: record signal but do not execute
            if state and state.panic_stop:
                if state:
                    state.append_signal(
                        strategy_name,
                        signal,
                        passed=False,
                        reject_reason="Panic stop (manual)",
                    )
                return

            passed, reject_reason = await process_signal(
                signal,
                self.risk_engine,
                self.config.risk,
                None,  # simulation mode: no exchange client; pre-check and Sizer only
                account_equity=self._get_equity_usdt(),
                risk_pct=0.01,
            )
            if state:
                state.append_signal(
                    strategy_name,
                    signal,
                    passed=passed,
                    reject_reason=reject_reason,
                )
            if not passed:
                return
            symbol = signal.get("symbol", "")
            price = self.risk_engine.latest_prices.get(symbol, 0.0)
            amount = float(signal.get("amount", 0.0))
            if price <= 0 or amount <= 0:
                return
            slippage_bps = getattr(self.config.paper, "slippage_bps", 0.0)
            try:
                self.ledger.execute_trade(
                    symbol,
                    signal["action"],
                    price,
                    amount,
                    slippage_bps=slippage_bps,
                )
                self.risk_engine.sync_from_ledger(self.ledger)
                if state:
                    state.append_equity(self._get_equity_usdt())
                logger.info(
                    "Virtual fill: %s %s @ %s x %s",
                    signal["action"],
                    symbol,
                    price,
                    amount,
                )
            except ValueError as e:
                logger.warning("Virtual matching failed: %s", e)

    async def run(self, queue_maxsize: int = 1000) -> None:
        """
        Initialize positions and start: producer (market stream) + consumer
        (price update, strategy push, virtual matching) + heartbeat + daily report
        (Steps 6 and 7).

        Flow:
        1. risk_engine.sync_from_ledger(ledger) to initialize RiskEngine from current
           account balances.
        2. Log initial daily report snapshot.
        3. Create queue; start producer (push ohlcv from streamer.watch_ohlcv into
           queue) and consumer (read data, update prices, push to strategy, call
           _handle_signal for non-HOLD signals).
        4. Start heartbeat task in parallel (check every 60s for HEARTBEAT_STALE_SECONDS
           without data; log CRITICAL) and daily report task (log every 24h).
        5. Await producer and consumer; cancel heartbeat and report tasks on completion.

        Parameters:
            queue_maxsize: maximum queue length for backpressure; prevents memory
                           growth if the consumer falls behind.
        """
        self.risk_engine.sync_from_ledger(self.ledger)
        if self.dashboard_state:
            self.dashboard_state.risk_engine_armed = True
            self.dashboard_state.append_equity(self._get_equity_usdt())
        log_daily_report(self.ledger, self.risk_engine)

        queue: asyncio.Queue = asyncio.Queue(maxsize=queue_maxsize)

        async def produce() -> None:
            """Producer: push each candle from streamer.watch_ohlcv() into the queue;
            send None when the stream ends."""
            if self.dashboard_state:
                self.dashboard_state.market_streamer_connected = True
            try:
                async for df in self.streamer.watch_ohlcv():
                    self._last_data_ts = time.time()
                    if self.dashboard_state:
                        self.dashboard_state.last_data_ts = time.time()
                    symbol = self.streamer.config.market_data.symbol
                    timeframe = self.streamer.config.market_data.timeframe
                    await queue.put(("ohlcv", symbol, timeframe, df))
            finally:
                await queue.put(None)

        async def consume() -> None:
            """Consumer: dequeue data, update prices, push to strategy, and call
            virtual matching for non-HOLD signals."""
            while True:
                item = await queue.get()
                if item is None:
                    queue.task_done()
                    break
                kind, symbol, timeframe, data = item[0], item[1], item[2], item[3]
                if kind == "ohlcv" and data is not None and not data.empty:
                    for _, row in data.iterrows():
                        # Update RiskEngine with the candle's close price for risk and Sizer
                        close = row.get("close")
                        if close is not None:
                            self.risk_engine.update_price(symbol, float(close))
                        for s in self.strategies:
                            if s.symbol == symbol and s.timeframe == timeframe:
                                sig = s.update_candle(row)
                                if sig and sig.get("action") != ACTION_HOLD:
                                    await self._handle_signal(sig, strategy_name=s.name)
                queue.task_done()

        async def heartbeat_loop() -> None:
            """Heartbeat: check every 60s; log CRITICAL if no data for HEARTBEAT_STALE_SECONDS."""
            while True:
                await asyncio.sleep(60)
                if self._last_data_ts > 0 and (time.time() - self._last_data_ts) > HEARTBEAT_STALE_SECONDS:
                    logger.critical(
                        "WebSocket: no data for %.0f minutes — check market data connection",
                        HEARTBEAT_STALE_SECONDS / 60,
                    )

        async def daily_report_loop() -> None:
            """Daily report: log virtual account summary every 24 hours."""
            while True:
                await asyncio.sleep(86400)
                log_daily_report(self.ledger, self.risk_engine)

        producer_task = asyncio.create_task(produce())
        consumer_task = asyncio.create_task(consume())
        heartbeat_task = asyncio.create_task(heartbeat_loop())
        report_task = asyncio.create_task(daily_report_loop())

        await asyncio.gather(producer_task, consumer_task)

        heartbeat_task.cancel()
        report_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        try:
            await report_task
        except asyncio.CancelledError:
            pass
