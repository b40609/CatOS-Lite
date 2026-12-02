"""Example: Volatility-gated threshold rebalancing strategy (long / flat).

Archetype: Volatility Harvesting / Regime De-risking (Shannon's Demon single-asset band).
Educational template only, not profit advice.
"""

from collections import deque
from decimal import Decimal

from catos.research import AccountView, Candle, Strategy

ZERO = Decimal("0")
ONE = Decimal("1")
TWO = Decimal("2")
BPS = Decimal("10000")


class VolTargetRebalance(Strategy):
    """Accumulate below mean band, harvest above mean band, flatten on volatility spikes."""

    def __init__(self, vol_bars: int, band_bps: int, max_vol_bps: int, quantity: Decimal):
        self.closes = deque(maxlen=vol_bars)
        self.band = Decimal(band_bps) / BPS
        self.max_vol_bps = Decimal(max_vol_bps)
        self.quantity = quantity
        self.half_qty = quantity // TWO

    def update_indicators(self, bar: Candle) -> None:
        self.closes.append(bar.close)

    @property
    def ready(self) -> bool:
        return len(self.closes) == self.closes.maxlen

    def _realized_vol_bps(self, closes: list[Decimal]) -> Decimal:
        returns = [(curr / prev) - ONE for prev, curr in zip(closes, closes[1:]) if prev > ZERO]
        if len(returns) < 2:
            return ZERO
        mean_ret = sum(returns, ZERO) / Decimal(len(returns))
        var = sum(((ret - mean_ret) ** 2 for ret in returns), ZERO) / Decimal(len(returns) - 1)
        return var.sqrt() * BPS

    def on_bar(self, bar: Candle, account: AccountView) -> Decimal | None:
        closes = list(self.closes)
        vol_bps = self._realized_vol_bps(closes)
        if vol_bps > self.max_vol_bps:
            return ZERO if account.position != ZERO else None

        mean_px = sum(closes, ZERO) / Decimal(len(closes))
        buy_level = mean_px * (ONE - self.band)
        sell_level = mean_px * (ONE + self.band)

        if bar.close <= buy_level:
            return None if account.position == self.quantity else self.quantity
        if bar.close >= sell_level:
            return None if account.position == self.half_qty else self.half_qty
        return None
