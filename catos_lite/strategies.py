"""Pure Decimal, stateless target-position strategies validated by 5-year OKX research.

Four proven engines:
  1. Core BTC 1D TSMOM (30/91/365D vol-targeted, 0.45x cap)
  2. 9-Coin 1D Donchian 9-Period Ensemble (long-only, 9/9 positive, TAKER)
  3. 10-Coin 14D Cross-Sectional Momentum (7-tranche daily stagger, MAKER_CHASE)
  4. 3-Coin Core Spot+Swap Carry (BTC/DOGE/LINK always-on + slow 30D negative funding valve, MAKER_CHASE)
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext

D = Decimal
ZERO = D("0")
ONE = D("1")
TWO = D("2")
HUNDRED = D("100")

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True

SQRT_365 = D("365").sqrt()

TREND_9_SWAPS: tuple[str, ...] = (
    "BTC-USDT-SWAP",
    "ETH-USDT-SWAP",
    "SOL-USDT-SWAP",
    "XRP-USDT-SWAP",
    "DOGE-USDT-SWAP",
    "ADA-USDT-SWAP",
    "LINK-USDT-SWAP",
    "AVAX-USDT-SWAP",
    "TRX-USDT-SWAP",
)
ALL_10_SWAPS: tuple[str, ...] = TREND_9_SWAPS + ("BNB-USDT-SWAP",)
CARRY_3_COINS: tuple[str, ...] = ("BTC", "DOGE", "LINK")

# Matches catos/research_daily.DonchianEnsemble 9-channel setup
DONCHIAN_ENSEMBLE_CHANNELS: tuple[tuple[int, int], ...] = (
    (10, 5),
    (20, 10),
    (30, 15),
    (40, 20),
    (60, 30),
    (90, 45),
    (120, 60),
    (180, 90),
    (240, 120),
)


@dataclass(frozen=True)
class DailyBar:
    open_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True)
class TargetAllocation:
    inst_id: str
    target_notional_usdt: Decimal  # >0 long, <0 short, 0 flat
    exec_mode: str  # "TAKER" | "MAKER_CHASE"
    strategy_id: str
    note: str = ""


def _sample_daily_vol(closes: list[Decimal], lookback: int = 60) -> Decimal | None:
    """Finite-window sample standard deviation of simple daily returns (Decimal only)."""
    if len(closes) < lookback + 1:
        return None
    window = closes[-(lookback + 1) :]
    rets: list[Decimal] = []
    for p0, p1 in zip(window, window[1:]):
        if p0 <= ZERO:
            return None
        rets.append((p1 / p0) - ONE)
    n = D(len(rets))
    if n < TWO:
        return None
    mean = sum(rets, ZERO) / n
    var = sum(((r - mean) * (r - mean) for r in rets), ZERO) / (n - ONE)
    if var <= ZERO:
        return None
    return var.sqrt()


def compute_core_tsmom_1d(
    daily_closes: list[Decimal],
    *,
    equity_usdt: Decimal,
    inst_id: str = "BTC-USDT-SWAP",
    target_ann_vol: Decimal = D("0.25"),
    max_leverage: Decimal = D("0.45"),
    vol_lookback: int = 60,
    exec_mode: str = "MAKER_CHASE",
) -> list[TargetAllocation]:
    """Multi-horizon 30/91/365D vol-targeted TSMOM aligned with strategies/core-tsmom-1d."""
    with localcontext(ACCOUNTING_CTX):
        if equity_usdt <= ZERO or len(daily_closes) < 366:
            return [TargetAllocation(inst_id, ZERO, exec_mode, "core_tsmom_1d", "insufficient_history")]
        cur = daily_closes[-1]
        if cur <= ZERO:
            return [TargetAllocation(inst_id, ZERO, exec_mode, "core_tsmom_1d", "invalid_price")]

        signs: list[Decimal] = []
        for horizon in (30, 91, 365):
            prev = daily_closes[-1 - horizon]
            if prev <= ZERO:
                return [TargetAllocation(inst_id, ZERO, exec_mode, "core_tsmom_1d", "invalid_history")]
            if cur > prev:
                signs.append(ONE)
            elif cur < prev:
                signs.append(-ONE)
            else:
                signs.append(ZERO)
        signal = sum(signs, ZERO) / D("3")
        daily_vol = _sample_daily_vol(daily_closes, vol_lookback)
        if daily_vol is None or daily_vol <= ZERO:
            return [TargetAllocation(inst_id, ZERO, exec_mode, "core_tsmom_1d", "zero_vol")]

        ann_vol = daily_vol * SQRT_365
        raw_lev = (target_ann_vol / ann_vol) * signal
        capped_lev = max(-max_leverage, min(max_leverage, raw_lev))
        target_notional = round(equity_usdt * capped_lev, 2)
        return [
            TargetAllocation(
                inst_id=inst_id,
                target_notional_usdt=target_notional,
                exec_mode=exec_mode,
                strategy_id="core_tsmom_1d",
                note=f"sig={round(signal, 2)} ann_vol={round(ann_vol * HUNDRED, 1)}% lev={round(capped_lev, 3)}",
            )
        ]


def compute_donchian_ensemble_9(
    coin_daily_bars: dict[str, list[DailyBar]],
    *,
    equity_usdt: Decimal,
    coins: tuple[str, ...] = TREND_9_SWAPS,
    target_ann_vol: Decimal = D("0.25"),
    max_coin_leverage: Decimal = D("0.50"),
    vol_lookback: int = 60,
) -> list[TargetAllocation]:
    """9-coin equal-bucket 1D Donchian 9-period long-only ensemble (TAKER per Maker research)."""
    with localcontext(ACCOUNTING_CTX):
        if equity_usdt <= ZERO or not coins:
            return []
        bucket_eq = equity_usdt / D(len(coins))
        out: list[TargetAllocation] = []

        for sym in coins:
            bars = coin_daily_bars.get(sym, [])
            if len(bars) < 245:
                out.append(TargetAllocation(sym, ZERO, "TAKER", "donchian_ens_9", "insufficient_history"))
                continue

            # Reconstruct stateless ensemble active count across trailing history
            # (evaluating each channel strictly on prior bar high/low -> zero look-ahead)
            active_channels = 0
            start_i = max(240, len(bars) - 260)
            for entry_n, exit_n in DONCHIAN_ENSEMBLE_CHANNELS:
                in_pos = False
                for i in range(start_i, len(bars)):
                    cur_close = bars[i].close
                    if not in_pos:
                        prev_high = max(b.high for b in bars[i - entry_n : i])
                        if cur_close > prev_high:
                            in_pos = True
                    else:
                        prev_low = min(b.low for b in bars[i - exit_n : i])
                        if cur_close < prev_low:
                            in_pos = False
                if in_pos:
                    active_channels += 1

            closes = [b.close for b in bars]
            daily_vol = _sample_daily_vol(closes, vol_lookback)
            if daily_vol is None or daily_vol <= ZERO or active_channels == 0:
                out.append(
                    TargetAllocation(
                        sym, ZERO, "TAKER", "donchian_ens_9", f"active={active_channels}/9"
                    )
                )
                continue

            frac = D(active_channels) / D(len(DONCHIAN_ENSEMBLE_CHANNELS))
            ann_vol = daily_vol * SQRT_365
            raw_lev = (target_ann_vol / ann_vol) * frac
            capped_lev = min(max_coin_leverage, raw_lev)
            target_notional = round(bucket_eq * capped_lev, 2)
            out.append(
                TargetAllocation(
                    inst_id=sym,
                    target_notional_usdt=target_notional,
                    exec_mode="TAKER",
                    strategy_id="donchian_ens_9",
                    note=f"active={active_channels}/9 ann_vol={round(ann_vol * HUNDRED, 1)}% lev={round(capped_lev, 3)}",
                )
            )
        return out


def compute_xsmom_14d_stagger7(
    coin_daily_closes: dict[str, list[Decimal]],
    *,
    equity_usdt: Decimal,
    prev_tranches: list[dict[str, Decimal]] | None,
    day_slot: int,
    coins: tuple[str, ...] = ALL_10_SWAPS,
    mom_days: int = 14,
    vol_days: int = 30,
    top_k: int = 2,
    bot_k: int = 2,
    gross_leverage: Decimal = ONE,
    stagger_tranches: int = 7,
) -> tuple[list[TargetAllocation], list[dict[str, Decimal]]]:
    """10-coin 14D cross-sectional momentum with 7-tranche daily stagger (MAKER_CHASE)."""
    with localcontext(ACCOUNTING_CTX):
        if equity_usdt <= ZERO:
            return [], list(prev_tranches or [])

        scored: list[tuple[Decimal, str, Decimal]] = []
        for sym in coins:
            closes = coin_daily_closes.get(sym, [])
            if len(closes) < max(mom_days + 1, vol_days + 1):
                continue
            p_now = closes[-1]
            p_past = closes[-1 - mom_days]
            if p_now <= ZERO or p_past <= ZERO:
                continue
            vol = _sample_daily_vol(closes, vol_days)
            if vol is None or vol <= ZERO:
                continue
            mom = (p_now / p_past) - ONE
            scored.append((mom, sym, vol))

        if len(scored) < top_k + bot_k:
            return [], list(prev_tranches or [])

        scored.sort(key=lambda x: (x[0], x[1]))
        shorts = scored[:bot_k]
        longs = scored[-top_k:]

        inv_long_sum = sum((ONE / v for _, _, v in longs), ZERO)
        inv_short_sum = sum((ONE / v for _, _, v in shorts), ZERO)
        tranche_w: dict[str, Decimal] = {}
        for _, sym, v in longs:
            tranche_w[sym] = ((ONE / v) / inv_long_sum) / TWO
        for _, sym, v in shorts:
            tranche_w[sym] = -(((ONE / v) / inv_short_sum) / TWO)

        tranches: list[dict[str, Decimal]] = [dict(t) for t in (prev_tranches or [])]
        if len(tranches) != stagger_tranches:
            # Cold start seeds all 7 tranches with today's rank so capital isn't idle 6 days
            tranches = [dict(tranche_w) for _ in range(stagger_tranches)]
        else:
            tranches[day_slot % stagger_tranches] = tranche_w

        agg_w: dict[str, Decimal] = {}
        div = D(stagger_tranches)
        for tr in tranches:
            for sym, w in tr.items():
                agg_w[sym] = agg_w.get(sym, ZERO) + (w / div)

        out: list[TargetAllocation] = []
        for sym in coins:
            w = agg_w.get(sym, ZERO)
            notional = round(equity_usdt * gross_leverage * w, 2) if abs(w) > D("0.001") else ZERO
            out.append(
                TargetAllocation(
                    inst_id=sym,
                    target_notional_usdt=notional,
                    exec_mode="MAKER_CHASE",
                    strategy_id="xsmom_14d_stagger7",
                    note=f"w={round(w * HUNDRED, 2)}% slot={day_slot % stagger_tranches}",
                )
            )
        return out, tranches


def compute_spot_swap_carry_3(
    *,
    equity_usdt: Decimal,
    funding_30d_pct_by_coin: dict[str, Decimal],
    coins: tuple[str, ...] = CARRY_3_COINS,
    per_leg_utilization: Decimal = D("0.95"),
    neg_30d_stop_pct: Decimal = D("-0.50"),
) -> list[TargetAllocation]:
    """3-coin equal-bucket always-on spot+swap carry with slow 30D negative-funding safety valve."""
    with localcontext(ACCOUNTING_CTX):
        if equity_usdt <= ZERO or not coins:
            return []
        bucket_eq = equity_usdt / D(len(coins))
        out: list[TargetAllocation] = []
        for coin in coins:
            spot_sym = f"{coin}-USDT"
            swap_sym = f"{coin}-USDT-SWAP"
            f30 = funding_30d_pct_by_coin.get(coin, ZERO)
            if f30 <= neg_30d_stop_pct:
                out.append(TargetAllocation(spot_sym, ZERO, "MAKER_CHASE", "carry_3_spot_swap", f"valve_stop 30d={f30}%"))
                out.append(TargetAllocation(swap_sym, ZERO, "MAKER_CHASE", "carry_3_spot_swap", f"valve_stop 30d={f30}%"))
            else:
                leg = round(bucket_eq * per_leg_utilization, 2)
                out.append(TargetAllocation(spot_sym, leg, "MAKER_CHASE", "carry_3_spot_swap", f"always_on 30d={f30}%"))
                out.append(TargetAllocation(swap_sym, -leg, "MAKER_CHASE", "carry_3_spot_swap", f"always_on 30d={f30}%"))
        return out
