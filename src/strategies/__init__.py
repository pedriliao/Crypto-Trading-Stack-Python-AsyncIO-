"""
Strategy sub-package: concrete strategy implementations (Day 11).

- BollingerRSIStrategy: Bollinger Bands + RSI mean reversion, suited for ranging markets
- EMACrossStrategy: dual EMA golden/death cross, suited for trending markets
"""

from src.strategies.bollinger_rsi import BollingerRSIStrategy
from src.strategies.ema_cross import EMACrossStrategy

__all__ = ["BollingerRSIStrategy", "EMACrossStrategy"]
