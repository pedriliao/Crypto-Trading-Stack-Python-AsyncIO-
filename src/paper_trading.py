"""
Shadow accounting: virtual position ledger with double-entry bookkeeping and commission tracking.

Design goals (Day 16–19):
- Maintain multi-asset balances with double-entry bookkeeping, mirroring a live account's cash flow.
- Explicitly account for commissions on every virtual fill (trading friction), so that
  backtesting / simulation results stay realistic.
- JSON persistence: recovers balances from disk on restart — virtual capital is never lost.
- Slippage simulation: buy fills at a higher price, sell fills at a lower price,
  modelling the cost of limited order-book depth.
- Exposes Total Equity, Cash Utilization, and Trade Log interfaces for the Dashboard.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Audit log: one record per virtual fill, for traceability and reconciliation
# ---------------------------------------------------------------------------


@dataclass
class TradeRecord:
    """
    Audit log entry for a single virtual fill.

    Used for:
    - Tracing every unit of cash flow for debugging and compliance.
    - Dashboard Trade Log display (most recent N fills).
    - Performance attribution and commission analysis (e.g. sum(r.fee for r in ledger.history)).

    Fields:
        timestamp:  Fill time (UTC).
        symbol:     Trading pair, e.g. "BTC/USDT".
        side:       Direction, 'BUY' | 'SELL'.
        price:      Fill price (after slippage adjustment).
        amount:     Fill quantity (base asset).
        fee:        Commission (denominated in quote asset, e.g. USDT).
        total_cost: Net cash flow including commission;
                    negative for BUY (cash outflow), positive for SELL (cash inflow).
    """

    timestamp: datetime
    symbol: str
    side: str  # 'BUY' | 'SELL'
    price: float
    amount: float
    fee: float
    total_cost: float


# ---------------------------------------------------------------------------
# Virtual ledger: multi-asset balances + double-entry matching + commission + persistence
# ---------------------------------------------------------------------------


class VirtualLedger:
    """
    Virtual Ledger: production-grade shadow accounting implementation.

    Responsibilities:
    1. Maintain multi-asset balances (e.g. USDT, BTC, ETH), mirroring a live account structure.
    2. Execute virtual fills using double-entry rules:
       BUY  → deduct quote, credit base;
       SELL → deduct base, credit quote.
    3. Explicitly charge commission on every trade (notional × commission_rate),
       avoiding the unrealistically optimistic "zero-friction" assumption.
    4. On startup, call _load() to restore balances from JSON;
       after each successful execute_trade, call _save() to persist.
    5. Slippage simulation (slippage_bps): buy fills higher, sell fills lower.
    6. Exposes get_equity_usdt, get_cash_utilization, and get_recent_trades for the Dashboard.

    Switching to live trading: replace execute_trade with exchange.create_order;
    all strategy, risk, and monitoring logic remains unchanged.
    """

    def __init__(
        self,
        initial_balances: Dict[str, float] | None = None,
        commission_rate: float = 0.001,
        save_path: str = "data/virtual_account.json",
        initial_cash: float = 10_000.0,
    ) -> None:
        """
        Initialise the virtual ledger.

        Parameters:
            initial_balances: Initial multi-asset balances, e.g. {"USDT": 10000.0, "BTC": 0.0}.
                              If None, initialise USDT from initial_cash only.
            commission_rate:  One-way commission rate, e.g. 0.001 = 0.1%.
            save_path:        Persistence file path; balances are restored from this file on startup
                              if it exists.
            initial_cash:     Amount of USDT to initialise when initial_balances is None.
        """
        self.save_path = Path(save_path)
        self.commission_rate = float(commission_rate)
        self.balances = dict(initial_balances if initial_balances is not None else {"USDT": float(initial_cash)})
        # Audit history: in-memory list; capped to prevent unbounded memory growth during long runs
        self._history_maxlen = 100_000
        self.history: List[TradeRecord] = []
        # Restore balances from disk on startup (if the file exists)
        self._load()

    def _load(self) -> None:
        """
        Restore balances from disk on startup.

        If save_path exists and is readable, overwrite self.balances with its contents,
        ensuring virtual capital survives process crashes and restarts.
        If the file is absent or unreadable, keep the in-memory balances and log a warning.
        """
        if not self.save_path.exists():
            return
        try:
            with open(self.save_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                self.balances = data.get("balances", self.balances)
            logger.info(
                "Virtual account restored. Current USDT: %.2f",
                self.balances.get("USDT", 0.0),
            )
        except Exception as e:
            logger.warning("Failed to load virtual account; using in-memory balances: %s", e)

    def _save(self) -> None:
        """
        Write the current balances and a last_update timestamp to the JSON file.

        Called after every successful execute_trade to keep disk and memory in sync.
        The parent directory is created automatically if it does not exist.
        """
        self.save_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.save_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "balances": self.balances,
                    "last_update": datetime.now(timezone.utc).isoformat(),
                },
                f,
                indent=2,
            )

    def get_balance(self, asset: str) -> float:
        """
        Query the current balance of a specific asset.

        Parameters:
            asset: Asset symbol, e.g. "USDT", "BTC".

        Returns:
            Current quantity; 0.0 if the asset has never been held.
        """
        return self.balances.get(asset, 0.0)

    def execute_trade(
        self,
        symbol: str,
        side: str,
        price: float,
        amount: float,
        slippage_bps: float = 0.0,
    ) -> None:
        """
        Execute a virtual fill: update balances using double-entry rules,
        append a TradeRecord, and persist to disk.

        Mathematical model:
        - BUY:  cash (quote) deducted = notional + commission
                position (base) credited = amount
                Cash_new = Cash_old - Amount × Price × (1 + Fee_Rate)
                Position_new = Position_old + Amount

        - SELL: cash (quote) credited = notional − commission
                position (base) deducted = amount
                Cash_new = Cash_old + Amount × Price × (1 - Fee_Rate)
                Position_new = Position_old - Amount

        Parameters:
            symbol:       Trading pair in "BASE/QUOTE" format, e.g. "BTC/USDT".
            side:         Direction, "BUY" or "SELL" (case-insensitive).
            price:        Fill price (before slippage adjustment; this method applies slippage internally).
            amount:       Fill quantity (base asset).
            slippage_bps: Slippage in basis points (1 bps = 0.01%).
                          Buy fills at a higher price, sell fills at a lower price,
                          modelling limited order-book depth.  0 = no slippage.

        Raises:
            ValueError: Insufficient virtual funds (BUY: quote balance < notional + commission)
                        or insufficient virtual position (SELL: base balance < amount).
        """
        base_asset, quote_asset = symbol.split("/")
        side_upper = side.upper()
        if side_upper not in ("BUY", "SELL"):
            raise ValueError(f"Unsupported side: {side}")

        # Slippage simulation: buy fills higher, sell fills lower
        if slippage_bps > 0:
            adj = 1.0 + (slippage_bps / 10000.0)  # e.g. 5 bps → 1.0005
            if side_upper == "BUY":
                price = price * adj
            else:
                price = price / adj

        notional = amount * price
        fee = notional * self.commission_rate

        if side_upper == "BUY":
            total_deduction = notional + fee
            if self.get_balance(quote_asset) < total_deduction:
                raise ValueError(
                    f"Insufficient virtual funds to buy {symbol}: "
                    f"need {total_deduction:.2f} {quote_asset}, "
                    f"have {self.get_balance(quote_asset):.2f}"
                )
            self.balances[quote_asset] = self.get_balance(quote_asset) - total_deduction
            self.balances[base_asset] = self.get_balance(base_asset) + amount
            total_cost = -total_deduction  # outflow is negative for reporting
        else:
            if self.get_balance(base_asset) < amount:
                raise ValueError(
                    f"Insufficient virtual position to sell {symbol}: "
                    f"need {amount} {base_asset}, "
                    f"have {self.get_balance(base_asset):.2f}"
                )
            total_income = notional - fee
            self.balances[base_asset] = self.get_balance(base_asset) - amount
            self.balances[quote_asset] = self.get_balance(quote_asset) + total_income
            total_cost = total_income

        rec = TradeRecord(
            timestamp=datetime.now(timezone.utc),
            symbol=symbol,
            side=side_upper,
            price=price,
            amount=amount,
            fee=fee,
            total_cost=total_cost,
        )
        self.history.append(rec)
        # Cap history length to prevent a memory leak during long-running sessions
        if len(self.history) > self._history_maxlen:
            self.history = self.history[-self._history_maxlen:]
        self._save()

    # -----------------------------------------------------------------------
    # Dashboard and reporting interfaces
    # -----------------------------------------------------------------------

    def get_equity_usdt(self, prices: Dict[str, float]) -> float:
        """
        Total equity in USDT: cash + market value of all non-USDT assets at current prices.

        Used by the Dashboard to display Total Equity, and by the Sizer / risk gate
        as the account_equity input.

        Parameters:
            prices: Latest prices keyed by symbol, e.g. {"BTC/USDT": 50000.0}.

        Returns:
            Total equity denominated in USDT.
        """
        total = self.get_balance("USDT")
        for asset, qty in self.balances.items():
            if asset == "USDT" or qty <= 0:
                continue
            sym = f"{asset}/USDT"
            total += qty * prices.get(sym, 0.0)
        return total

    def get_cash_utilization(self, prices: Dict[str, float]) -> float:
        """
        Cash utilization: USDT cash / total equity.

        Used by the Dashboard to indicate how much capital is deployed into positions.

        Parameters:
            prices: Same format as get_equity_usdt.

        Returns:
            Value in [0, 1]; returns 0.0 if total equity is zero.
        """
        equity = self.get_equity_usdt(prices)
        if equity <= 0:
            return 0.0
        return self.get_balance("USDT") / equity

    def get_recent_trades(self, n: int = 50) -> List[TradeRecord]:
        """
        Return the most recent N fill records (newest first).

        Used by the Dashboard Trade Log display.

        Parameters:
            n: Number of records to return, default 50.

        Returns:
            List of TradeRecord, at most n entries; returns all if fewer exist.
        """
        return list(self.history[-n:])[::-1]
