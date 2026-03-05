#!/usr/bin/env python3
"""
Sandbox demo: virtual ledger + one buy/sell trade, with output printed directly to the terminal.

No database or exchange connection required.
Recommended: run inside the project .venv to avoid numpy segfaults (see docs/SEGFAULT_FIX.md):
    cd /Users/ljq/trade_project
    source .venv/bin/activate
    python scripts/run_demo.py
or: .venv/bin/python scripts/run_demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure src is importable
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.paper_trading import VirtualLedger


def main() -> None:
    print("=" * 60)
    print("Quantitative Sandbox — Virtual Ledger Demo")
    print("=" * 60)

    # Use a temp directory to avoid polluting the project data/ folder
    import tempfile
    tmp = Path(tempfile.gettempdir()) / "trade_demo_account.json"
    ledger = VirtualLedger(
        initial_balances={"USDT": 10_000.0, "BTC": 0.0},
        commission_rate=0.001,
        save_path=str(tmp),
    )
    print(f"\n1. Initial state: USDT={ledger.get_balance('USDT'):.2f}, BTC={ledger.get_balance('BTC')}")
    print(f"   Persistence file: {tmp}")

    # Buy
    price, amount = 50_000.0, 0.1
    ledger.execute_trade("BTC/USDT", "BUY", price, amount, slippage_bps=0)
    fee = ledger.history[-1].fee
    print(f"\n2. Bought 0.1 BTC @ {price:,.0f} USDT")
    print(f"   Commission: {fee:.2f} USDT")
    print(f"   Current: USDT={ledger.get_balance('USDT'):.2f}, BTC={ledger.get_balance('BTC')}")

    # Sell half
    sell_amount = 0.05
    ledger.execute_trade("BTC/USDT", "SELL", 52_000.0, sell_amount, slippage_bps=0)
    print(f"\n3. Sold 0.05 BTC @ 52,000 USDT")
    print(f"   Current: USDT={ledger.get_balance('USDT'):.2f}, BTC={ledger.get_balance('BTC')}")

    print("\n4. Recent trade records:")
    for r in ledger.get_recent_trades(5):
        print(f"   {r.timestamp.isoformat()[:19]} | {r.side:4} | {r.amount} @ {r.price:,.0f} | fee {r.fee:.2f}")

    print("\n" + "=" * 60)
    print("Demo complete. Run full tests with: python -m pytest tests/test_virtual_ledger_and_fees.py -v")
    print("=" * 60)


if __name__ == "__main__":
    main()
