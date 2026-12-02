"""Core out-of-the-box strategy: Finite-window 1D Volatility-Targeted TSMOM (Long / Short).

Literature basis: Hurst, Ooi and Pedersen (2017) / Moskowitz, Ooi and Pedersen (2012)
multi-horizon time-series momentum (30 / 91 / 365 days) with volatility targeting.

Adapted for CatOS Bot restart-consistency (INVARIANTS P1) and risk limits (0.50x single-coin cap):
- Strictly finite lookback (`slow_bars = 366` closed 1D UTC bars) with 60-day sample standard
  deviation instead of infinite-memory EWMA, so a restarted Worker fed the last `slow_bars`
  closed bars produces bit-identical decisions.
- Hard nominal exposure cap (`max_lev_pct = 45` -> 0.45x equity) stays safely inside CatOS's
  default 0.50x single-symbol risk limit.
- Whole-contract rounding toward zero (0.01 BTC/contract for OKX BTC-USDT-SWAP) with a 20%
  rebalance deadband to suppress churn.
"""

from collections import deque
from decimal import ROUND_DOWN, Decimal

from catos.research import AccountView, Candle, Strategy

ZERO = Decimal("0")
ONE = Decimal("1")
THREE = Decimal("3")
HUNDRED = Decimal("100")
DAYS_PER_YEAR = Decimal("365")
CONTRACT_BTC = Decimal("0.01")  # OKX BTC-USDT-SWAP: 0.01 BTC per contract
REBALANCE_BAND = Decimal("0.20")


def _sign(value: Decimal) -> Decimal:
    if value > ZERO:
        return ONE
    if value < ZERO:
        return -ONE
    return ZERO


class CoreTsmom1D(Strategy):
    """Multi-horizon 1D TSMOM with finite-window volatility scaling and hard exposure cap."""

    def __init__(
        self,
        fast_days: int,
        mid_days: int,
        slow_bars: int,
        vol_days: int,
        target_vol_pct: int,
        max_lev_pct: int,
        quantity: Decimal,
    ):
        self.fast_days = fast_days
        self.mid_days = mid_days
        self.slow_bars = slow_bars
        self.vol_days = vol_days
        self.target_vol = Decimal(target_vol_pct) / HUNDRED
        self.max_lev = Decimal(max_lev_pct) / HUNDRED
        self.quantity = quantity
        self.closes = deque(maxlen=slow_bars)

    def update_indicators(self, bar: Candle) -> None:
        self.closes.append(bar.close)

    @property
    def ready(self) -> bool:
        return len(self.closes) == self.closes.maxlen

    def _annualized_vol(self, closes: list[Decimal]) -> Decimal:
        window = closes[-(self.vol_days + 1):]
        returns = [(curr / prev) - ONE for prev, curr in zip(window, window[1:]) if prev > ZERO]
        count = len(returns)
        if count < 2:
            return ZERO
        mean = sum(returns, ZERO) / Decimal(count)
        variance = sum(((ret - mean) ** 2 for ret in returns), ZERO) / Decimal(count - 1)
        return (variance * DAYS_PER_YEAR).sqrt() if variance > ZERO else ZERO

    def on_bar(self, bar: Candle, account: AccountView) -> Decimal | None:
        closes = list(self.closes)
        last = closes[-1]
        if last <= ZERO or account.equity <= ZERO:
            return ZERO if account.position != ZERO else None

        p_fast = closes[-1 - self.fast_days]
        p_mid = closes[-1 - self.mid_days]
        p_slow = closes[0]  # slow_bars - 1 bars ago (365 days when slow_bars = 366)
        if p_fast <= ZERO or p_mid <= ZERO or p_slow <= ZERO:
            return None

        score = (
            _sign(last / p_fast - ONE)
            + _sign(last / p_mid - ONE)
            + _sign(last / p_slow - ONE)
        ) / THREE

        ann_vol = self._annualized_vol(closes)
        leverage = self.max_lev if ann_vol == ZERO else min(self.max_lev, self.target_vol / ann_vol)
        notional = account.equity * score * leverage
        raw_contracts = notional / (last * CONTRACT_BTC)
        target = raw_contracts.to_integral_value(rounding=ROUND_DOWN)
        target = max(-self.quantity, min(self.quantity, target))

        position = account.position
        if target == position:
            return None
        if target == ZERO or position == ZERO or (target > ZERO) != (position > ZERO):
            return target
        if abs(target - position) > abs(position) * REBALANCE_BAND:
            return target
        return None
