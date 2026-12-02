"""Example: trend-filtered short-horizon RSI mean reversion (long / short).

Archetype: Mean Reversion (intraday 15m / 1H). Educational template only, not profit advice.
State depends strictly on the latest ``trend_bars`` closes so restart consistency passes.
"""

from collections import deque
from decimal import Decimal

from catos.research import AccountView, Candle, Strategy

ZERO = Decimal("0")
FIFTY = Decimal("50")
HUNDRED = Decimal("100")


class RsiReversion(Strategy):
    """Buy oversold pullbacks above trend SMA; short overbought bounces below trend SMA."""

    def __init__(
        self,
        rsi_period: int,
        trend_bars: int,
        oversold: int,
        overbought: int,
        quantity: Decimal,
    ):
        self.rsi_period = rsi_period
        self.oversold = Decimal(oversold)
        self.overbought = Decimal(overbought)
        self.closes = deque(maxlen=trend_bars)
        self.quantity = quantity

    def update_indicators(self, bar: Candle) -> None:
        self.closes.append(bar.close)

    @property
    def ready(self) -> bool:
        return len(self.closes) == self.closes.maxlen

    def _simple_rsi(self, closes: list[Decimal]) -> Decimal:
        recent = closes[-(self.rsi_period + 1) :]
        gains = ZERO
        losses = ZERO
        for prev, curr in zip(recent, recent[1:]):
            diff = curr - prev
            if diff > ZERO:
                gains += diff
            elif diff < ZERO:
                losses -= diff
        if gains == ZERO and losses == ZERO:
            return FIFTY
        if losses == ZERO:
            return HUNDRED
        if gains == ZERO:
            return ZERO
        rs = gains / losses
        return HUNDRED - (HUNDRED / (Decimal("1") + rs))

    def on_bar(self, bar: Candle, account: AccountView) -> Decimal | None:
        closes = list(self.closes)
        trend_ma = sum(closes, ZERO) / Decimal(len(closes))
        rsi = self._simple_rsi(closes)

        if bar.close > trend_ma:
            if rsi <= self.oversold:
                return self.quantity
            if account.position < ZERO or (account.position > ZERO and rsi >= FIFTY):
                return ZERO
            return None

        if bar.close < trend_ma:
            if rsi >= self.overbought:
                return -self.quantity
            if account.position > ZERO or (account.position < ZERO and rsi <= FIFTY):
                return ZERO
            return None

        return None
