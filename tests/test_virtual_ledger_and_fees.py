"""
Virtual ledger and fee logic tests (VirtualLedger & Fees).

Test scenarios: complex buy/sell flows.
Validation points:
- Fee formula: Cash deducted = Notional × (1 + Fee) on buy;
  Cash received = Notional × (1 - Fee) on sell
- ValueError raised on insufficient funds / position
- JSON persistence executed correctly after each trade
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from src.paper_trading import VirtualLedger, TradeRecord


class TestVirtualLedgerFeesAndPersistence:
    """Virtual ledger: fee formula and persistence verification."""

    def test_fee_formula_buy(self):
        """Verify that on buy: total_deduction = notional + fee = notional * (1 + rate)."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v.json"
            rate = 0.001
            ledger = VirtualLedger(
                initial_balances={"USDT": 100_000.0, "BTC": 0.0},
                commission_rate=rate,
                save_path=str(path),
            )
            price, amount = 50_000.0, 1.0
            notional = price * amount
            expected_fee = notional * rate
            expected_deduction = notional + expected_fee  # cash = notional * (1 + fee)

            ledger.execute_trade("BTC/USDT", "BUY", price, amount, slippage_bps=0)

            assert ledger.get_balance("BTC") == amount
            assert abs(ledger.get_balance("USDT") - (100_000.0 - expected_deduction)) < 1e-6
            rec = ledger.history[-1]
            assert rec.side == "BUY"
            assert abs(rec.fee - expected_fee) < 1e-6
            assert abs(rec.total_cost - (-expected_deduction)) < 1e-6

    def test_fee_formula_sell(self):
        """Verify that on sell: cash received = notional - fee; total_cost is positive (income)."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v.json"
            rate = 0.001
            ledger = VirtualLedger(
                initial_balances={"USDT": 0.0, "BTC": 2.0},
                commission_rate=rate,
                save_path=str(path),
            )
            price, amount = 50_000.0, 1.0
            notional = price * amount
            expected_fee = notional * rate
            expected_income = notional - expected_fee

            ledger.execute_trade("BTC/USDT", "SELL", price, amount, slippage_bps=0)

            assert ledger.get_balance("BTC") == 1.0
            assert abs(ledger.get_balance("USDT") - expected_income) < 1e-6
            rec = ledger.history[-1]
            assert rec.side == "SELL"
            assert abs(rec.fee - expected_fee) < 1e-6
            assert abs(rec.total_cost - expected_income) < 1e-6

    def test_over_buy_raises(self):
        """Buying with insufficient funds should raise ValueError without any deduction."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v.json"
            ledger = VirtualLedger(
                initial_balances={"USDT": 1000.0, "BTC": 0.0},
                commission_rate=0.001,
                save_path=str(path),
            )
            # Requires 100000 + 100 = 100100, but only has 1000
            with pytest.raises(ValueError, match="Insufficient virtual funds"):
                ledger.execute_trade("BTC/USDT", "BUY", 100_000.0, 1.0)
            assert ledger.get_balance("USDT") == 1000.0
            assert ledger.get_balance("BTC") == 0.0
            assert len(ledger.history) == 0

    def test_over_sell_raises(self):
        """Selling with insufficient position should raise ValueError."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v.json"
            ledger = VirtualLedger(
                initial_balances={"USDT": 100_000.0, "BTC": 0.5},
                commission_rate=0.001,
                save_path=str(path),
            )
            with pytest.raises(ValueError, match="Insufficient virtual position"):
                ledger.execute_trade("BTC/USDT", "SELL", 50_000.0, 1.0)
            assert ledger.get_balance("BTC") == 0.5
            assert len(ledger.history) == 0

    def test_json_persistence_after_each_trade(self):
        """JSON file should be updated after each trade and balances restored on reload."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v.json"
            ledger = VirtualLedger(
                initial_balances={"USDT": 10_000.0, "BTC": 0.0},
                commission_rate=0.001,
                save_path=str(path),
            )
            ledger.execute_trade("BTC/USDT", "BUY", 30_000.0, 0.2, slippage_bps=0)
            assert path.exists()
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            assert "balances" in data
            assert data["balances"].get("USDT") is not None
            assert data["balances"].get("BTC") == 0.2
            assert "last_update" in data

            # Restore from file
            ledger2 = VirtualLedger(
                initial_balances={"USDT": 999.0, "BTC": 0.0},  # will be overwritten by file
                save_path=str(path),
            )
            assert abs(ledger2.get_balance("USDT") - (10_000.0 - 30_000 * 0.2 * 1.001)) < 1e-2
            assert ledger2.get_balance("BTC") == 0.2

    def test_complex_buy_then_sell_round_trip(self):
        """Complex flow: buy then sell; verify cash, position, and total fees."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v.json"
            rate = 0.001
            ledger = VirtualLedger(
                initial_balances={"USDT": 100_000.0, "BTC": 0.0},
                commission_rate=rate,
                save_path=str(path),
            )
            p1, a1 = 40_000.0, 1.0
            ledger.execute_trade("BTC/USDT", "BUY", p1, a1, slippage_bps=0)
            cash_after_buy = ledger.get_balance("USDT")
            btc_after_buy = ledger.get_balance("BTC")

            p2, a2 = 45_000.0, 0.5
            ledger.execute_trade("BTC/USDT", "SELL", p2, a2, slippage_bps=0)
            cash_after_sell = ledger.get_balance("USDT")
            btc_after_sell = ledger.get_balance("BTC")

            total_fees = sum(r.fee for r in ledger.history)
            # Buy cost: 40000*1*(1+0.001)=40040; Sell income: 45000*0.5*(1-0.001)=22477.5
            expected_cash = 100_000.0 - 40_040.0 + 22_477.5
            assert abs(cash_after_sell - expected_cash) < 1e-2
            assert btc_after_sell == 0.5
            assert len(ledger.history) == 2
            assert total_fees > 0
