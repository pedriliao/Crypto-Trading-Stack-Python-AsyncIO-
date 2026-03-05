"""
Position sizing layer (Day 11/12): fixed-risk model.

Strategies only emit a direction + reason; they do not set amount.
This module computes the trade size from account equity, entry price,
stop-loss price, and risk percentage.

Formula (fixed-risk):
  Position Size = (Account Equity × Risk%) / |Entry Price - Stop Loss|

For long trades the denominator is Entry - SL; for shorts it is SL - Entry.
Both cases use the absolute value to compute the quantity.
"""

from __future__ import annotations


def size_position(
    signal: dict,
    account_equity: float,
    entry_price: float,
    risk_pct: float = 0.01,
    stop_loss: float | None = None,
    default_sl_pct: float = 0.02,
) -> float:
    """
    Fixed-risk model: maximum loss per trade does not exceed account_equity * risk_pct.

    Parameters:
        signal: Strategy signal dict, must contain "action" ("BUY"/"SELL"),
                optionally contains "stop_loss".
        account_equity: Current account equity (denominated in base currency, e.g. USDT).
        entry_price: Current or anticipated fill price.
        risk_pct: Risk per trade as a fraction of equity, e.g. 0.01 = 1%.
        stop_loss: If provided, takes precedence over signal["stop_loss"].
        default_sl_pct: When no stop loss is available, estimate it as
                        entry*(1-default_sl_pct) for longs, entry*(1+default_sl_pct) for shorts.

    Returns:
        Suggested position size in base asset units; returns 0 if action is not
        BUY/SELL or if the calculation is not possible.
    """
    action = signal.get("action", "HOLD")
    if action not in ("BUY", "SELL"):
        return 0.0

    # Maximum allowable loss per trade (in base currency)
    risk_amount = account_equity * risk_pct
    sl = stop_loss if stop_loss is not None else signal.get("stop_loss")

    if sl is None:
        if action == "BUY":
            # Long: default stop loss placed default_sl_pct below entry
            sl = entry_price * (1.0 - default_sl_pct)
        else:
            # Short: default stop loss placed default_sl_pct above entry
            sl = entry_price * (1.0 + default_sl_pct)

    # Price distance from entry to stop loss (long: entry - SL; short: SL - entry)
    diff = abs(entry_price - sl)
    if diff <= 0:
        return 0.0
    return risk_amount / diff
