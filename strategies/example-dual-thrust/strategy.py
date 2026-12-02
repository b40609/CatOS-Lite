"""Example: Dual Thrust range breakout strategy (long / short).

Archetype: Volatility Breakout (intraday 15m / 1H / 4H). Educational template only.
Uses the preceding ``range_bars - 1`` bars for range calculation and the latest bar as the trigger,
so ``ready`` turns True exactly at bar ``range_bars`` and restart consistency holds strictly.
"""

from collections import deque
from decimal import Decimal

from catos.research import AccountView, Candle, Strategy

BPS = Decimal("10000")
ZERO = Decimal("0")


class DualThrust(Strategy):
    """Breakout above/below current bar open anchored by prior Dual Thrust span."""

    def __init__(self, range_bars: int, k_bps: int, quantity: Decimal):
        self.bars = deque(maxlen=range_bars)
        self.k = Decimal(k_bps) / BPS
        self.quantity = quantity

    def update_indicators(self, bar: Candle) -> None:
        self.bars.append(bar)

    @property
    def ready(self) -> bool:
        return len(self.bars) == self.bars.maxlen

    def on_bar(self, bar: Candle, account: AccountView) -> Decimal | None:
        prior = list(self.bars)[:-1]
        if not prior:
            return None
        hh = max(item.high for item in prior)
        ll = min(item.low for item in prior)
        hc = max(item.close for item in prior)
        lc = min(item.close for item in prior)
        span = max(hh - lc, hc - ll)
        if span <= ZERO:
            return None
        offset = span * self.k
        upper = bar.open + offset
        lower = bar.open - offset
        if bar.close > upper:
            return self.quantity
        if bar.close < lower:
            return -self.quantity
        return None
