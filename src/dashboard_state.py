"""
Dashboard backend state bridge (Dashboard Backend State).

Design goals:
- Provide FastAPI with a readable shared state: RiskEngine Delta/VaR,
  VirtualLedger balances and fills, the most recent N strategy signals
  (with risk gate APPROVED/REJECTED status and rejection reason),
  equity curve samples, and component health flags.
- The TradingSandbox appends signal records and equity snapshots to this state
  during its run loop; the API consumes them via /api/signals, /api/equity, etc.
- Supports a "panic stop" flag: when the frontend presses the Panic button,
  the backend sets this flag and the sandbox stops processing new signals.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


# ---------------------------------------------------------------------------
# Single signal record: strategy name, signal content, risk gate outcome, rejection reason
# ---------------------------------------------------------------------------


@dataclass
class SignalRecord:
    """
    One strategy signal and its risk gate result, displayed in the Dashboard signal feed.

    Fields:
        timestamp:      Signal generation time (UTC).
        strategy_name:  Strategy identifier, e.g. "EMACross".
        action:         BUY / SELL / HOLD.
        symbol:         Trading pair.
        amount:         Quantity (may be 0 if Sizer computes it later).
        reason:         Strategy-side reason string, e.g. "ema_golden_cross".
        status:         "APPROVED" | "REJECTED".
        reject_reason:  If status is REJECTED, the risk gate rejection reason,
                        e.g. "New Delta (5500) > Max Limit (5000)".
    """

    timestamp: datetime
    strategy_name: str
    action: str
    symbol: str
    amount: float
    reason: str
    status: str  # APPROVED | REJECTED
    reject_reason: str | None = None


# ---------------------------------------------------------------------------
# Equity snapshot: one data point for the Total Equity time-series chart
# ---------------------------------------------------------------------------


@dataclass
class EquitySnapshot:
    """Single equity snapshot, used to build the frontend equity curve chart."""

    timestamp: datetime
    total_equity: float  # denominated in base_currency, e.g. USDT


# ---------------------------------------------------------------------------
# Dashboard backend state: written by the sandbox, read by the API
# ---------------------------------------------------------------------------


@dataclass
class DashboardBackendState:
    """
    Dashboard shared backend state.

    Created by the sandbox-with-dashboard at startup and injected into the sandbox.
    The sandbox appends to recent_signals and equity_history during _handle_signal
    and the consume loop; the API reads this state via the get_state() dependency.

    Attributes:
        risk_engine:                RiskEngine instance, consumed by /api/risk.
        ledger:                     VirtualLedger instance, consumed by /api/portfolio.
        config:                     AppConfig, used for displaying risk limits, etc.
        recent_signals:             Most recent N signal records (with risk gate status), FIFO deque,
                                    default max 50 entries.
        equity_history:             Equity curve sample points, default max 5000,
                                    consumed by /api/equity for charting.
        market_streamer_connected:  Whether the market data stream is connected
                                    (updated by the sandbox inside the produce loop).
        last_data_ts:               Timestamp of the last received candle/tick (time.time()),
                                    used to compute feed latency.
        db_active:                  Whether the database (e.g. TimescaleDB) is available.
        risk_engine_armed:          Whether the risk engine is ready
                                    (i.e. has been synchronised with the ledger).
        panic_stop:                 Emergency stop flag: when True, the sandbox records
                                    incoming signals but does not execute virtual fills.
    """

    risk_engine: Any
    ledger: Any
    config: Any

    recent_signals: deque = field(default_factory=lambda: deque(maxlen=50))
    equity_history: list = field(default_factory=list)
    _equity_history_maxlen: int = 5000

    market_streamer_connected: bool = False
    last_data_ts: float = 0.0
    db_active: bool = False
    risk_engine_armed: bool = False
    panic_stop: bool = False

    def append_signal(
        self,
        strategy_name: str,
        signal: dict,
        passed: bool,
        reject_reason: str | None = None,
    ) -> None:
        """
        Append a signal record for display by /api/signals.

        Parameters:
            strategy_name: Strategy identifier.
            signal:        Standard signal dict: action, symbol, amount, reason.
            passed:        Whether the risk gate approved the signal.
            reject_reason: Rejection reason if not approved.
        """
        rec = SignalRecord(
            timestamp=datetime.now(timezone.utc),
            strategy_name=strategy_name,
            action=signal.get("action", "HOLD"),
            symbol=signal.get("symbol", ""),
            amount=float(signal.get("amount", 0.0)),
            reason=signal.get("reason", ""),
            status="APPROVED" if passed else "REJECTED",
            reject_reason=reject_reason,
        )
        self.recent_signals.append(rec)

    def append_equity(self, total_equity: float) -> None:
        """
        Append an equity snapshot for the /api/equity curve chart.

        The list is capped at _equity_history_maxlen entries to prevent unbounded memory growth.
        """
        snap = EquitySnapshot(
            timestamp=datetime.now(timezone.utc),
            total_equity=total_equity,
        )
        self.equity_history.append(snap)
        if len(self.equity_history) > self._equity_history_maxlen:
            self.equity_history = self.equity_history[-self._equity_history_maxlen:]

    def get_recent_signals_list(self, n: int = 10) -> list[dict]:
        """
        Return the most recent n signal records as a list of JSON-serialisable dicts
        (newest first).
        """
        items = list(self.recent_signals)[-n:]
        items.reverse()
        return [
            {
                "timestamp": r.timestamp.isoformat(),
                "strategy_name": r.strategy_name,
                "action": r.action,
                "symbol": r.symbol,
                "amount": r.amount,
                "reason": r.reason,
                "status": r.status,
                "reject_reason": r.reject_reason,
            }
            for r in items
        ]

    def get_equity_series(self) -> list[dict]:
        """Return the equity curve data points as a list of dicts for frontend Plotly charting."""
        return [
            {"timestamp": s.timestamp.isoformat(), "total_equity": s.total_equity}
            for s in self.equity_history
        ]
