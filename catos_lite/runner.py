"""Daily stateless runner & mobile-friendly report formatter for CatOS Lite."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext
import json
from pathlib import Path

from .broker import PaperBroker
from .reconciler import ReconcileConfig, ReconcileOutcome, RiskState, reconcile_targets
from .strategies import (
    ALL_10_SWAPS,
    CARRY_3_COINS,
    TREND_9_SWAPS,
    DailyBar,
    TargetAllocation,
    compute_core_tsmom_1d,
    compute_donchian_ensemble_9,
    compute_spot_swap_carry_3,
    compute_xsmom_14d_stagger7,
)

D = Decimal
ZERO = D("0")
HUNDRED = D("100")
DAY_MS = 86_400_000
TAIPEI_TZ = timezone(timedelta(hours=8))

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True


def _load_daily_from_4h_csv(path: Path) -> list[DailyBar]:
    """Aggregate local OKX 4H CSV into complete UTC daily bars (6 x 4H per day)."""
    buckets: dict[int, list[tuple[int, Decimal, Decimal, Decimal, Decimal]]] = {}
    with path.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            ms = int(row["open_time_ms"])
            day_open = (ms // DAY_MS) * DAY_MS
            buckets.setdefault(day_open, []).append(
                (ms, D(row["open"]), D(row["high"]), D(row["low"]), D(row["close"]))
            )
    bars: list[DailyBar] = []
    for day_open in sorted(buckets):
        pts = sorted(buckets[day_open], key=lambda x: x[0])
        if len(pts) < 6:
            continue
        bars.append(
            DailyBar(
                open_time_ms=day_open,
                open=pts[0][1],
                high=max(p[2] for p in pts),
                low=min(p[3] for p in pts),
                close=pts[-1][4],
            )
        )
    return bars


def _load_latest_4h_close(path: Path) -> Decimal:
    last_close = ZERO
    with path.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            last_close = D(row["close"])
    return last_close


def _load_trailing_30d_funding_pct(path: Path) -> Decimal:
    rows: list[tuple[int, Decimal]] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rows.append((int(row["funding_time_ms"]), D(row["funding_rate"])))
    if not rows:
        return ZERO
    last_ms = rows[-1][0]
    cutoff = last_ms - 30 * DAY_MS
    return round(sum((r for t, r in rows if t > cutoff), ZERO) * HUNDRED, 3)


def load_local_market_snapshot(data_dir: Path) -> dict:
    """Load latest daily bars, latest prices, and trailing 30D funding from data/okx/btcdom-research."""
    daily_bars: dict[str, list[DailyBar]] = {}
    daily_closes: dict[str, list[Decimal]] = {}
    latest_prices: dict[str, Decimal] = {}
    funding_30d_pct: dict[str, Decimal] = {}

    for sym in ALL_10_SWAPS:
        cpath = data_dir / sym / "candles_4h.csv"
        if not cpath.is_file():
            continue
        bars = _load_daily_from_4h_csv(cpath)
        daily_bars[sym] = bars
        daily_closes[sym] = [b.close for b in bars]
        latest_prices[sym] = _load_latest_4h_close(cpath)
        fpath = data_dir / sym / "funding_full.csv"
        if fpath.is_file():
            funding_30d_pct[sym.split("-")[0]] = _load_trailing_30d_funding_pct(fpath)

    for coin in CARRY_3_COINS:
        sp = f"{coin}-USDT"
        cpath = data_dir / sp / "candles_4h.csv"
        if cpath.is_file():
            latest_prices[sp] = _load_latest_4h_close(cpath)

    last_bar_ms = daily_bars["BTC-USDT-SWAP"][-1].open_time_ms if "BTC-USDT-SWAP" in daily_bars else 0
    return {
        "as_of_utc": datetime.fromtimestamp((last_bar_ms + DAY_MS) / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
        "day_slot": int(last_bar_ms // DAY_MS) % 7,
        "daily_bars": daily_bars,
        "daily_closes": daily_closes,
        "latest_prices": latest_prices,
        "funding_30d_pct": funding_30d_pct,
    }


def build_directional_targets(
    market: dict,
    *,
    directional_equity_usdt: Decimal,
    weights: dict[str, Decimal] | None = None,
    prev_xsmom_tranches: list[dict[str, Decimal]] | None = None,
) -> tuple[list[TargetAllocation], list[dict[str, Decimal]]]:
    """Sub-account A (SWAP-only): BTC TSMOM + 9-Coin Donchian Ensemble + 10-Coin 14D Stagger7 XSMOM."""
    w = weights or {
        "btc_tsmom": D("0.3333"),
        "donchian_9": D("0.3333"),
        "xsmom_14d": D("0.3334"),
    }
    targets: list[TargetAllocation] = []
    if w.get("btc_tsmom", ZERO) > ZERO and "BTC-USDT-SWAP" in market["daily_closes"]:
        targets.extend(
            compute_core_tsmom_1d(
                market["daily_closes"]["BTC-USDT-SWAP"],
                equity_usdt=directional_equity_usdt * w["btc_tsmom"],
            )
        )
    if w.get("donchian_9", ZERO) > ZERO:
        targets.extend(
            compute_donchian_ensemble_9(
                market["daily_bars"],
                equity_usdt=directional_equity_usdt * w["donchian_9"],
                coins=TREND_9_SWAPS,
            )
        )
    new_tranches = list(prev_xsmom_tranches or [])
    if w.get("xsmom_14d", ZERO) > ZERO:
        xs_targets, new_tranches = compute_xsmom_14d_stagger7(
            market["daily_closes"],
            equity_usdt=directional_equity_usdt * w["xsmom_14d"],
            prev_tranches=prev_xsmom_tranches,
            day_slot=market["day_slot"],
        )
        targets.extend(xs_targets)
    return targets, new_tranches


def build_carry_targets(
    market: dict,
    *,
    carry_equity_usdt: Decimal,
) -> list[TargetAllocation]:
    """Sub-account B (acctLv=3 Spot+Swap): 3-Coin Core Carry (BTC/DOGE/LINK)."""
    return compute_spot_swap_carry_3(
        equity_usdt=carry_equity_usdt,
        funding_30d_pct_by_coin=market["funding_30d_pct"],
    )


def format_mobile_report(
    *,
    mode: str,
    sleeve_name: str,
    as_of_utc: str,
    equity_before: Decimal,
    equity_after: Decimal,
    outcome: ReconcileOutcome,
    targets: list[TargetAllocation],
) -> str:
    """Compact plain-text digest ready for OmniKeep / Telegram mobile notification."""
    lines = [
        f"[CatOS Lite · {sleeve_name.upper()} · {mode.upper()}] {as_of_utc}",
        f"權益：{round(equity_before, 2)} -> {round(equity_after, 2)} USDT",
        f"狀態：{'HALTED (' + outcome.halt_reason + ')' if outcome.halted else 'OK'} | "
        f"Kill={outcome.kill_switch_active} Soft={outcome.soft_latched} Hard={outcome.hard_latched}",
        f"計畫委託：{len(outcome.planned_orders)} 筆 | 實際送單：{len(outcome.executed_orders)} 筆 | 跳過：{len(outcome.skipped)}",
    ]
    if outcome.alerts:
        lines.append("告警：" + " ; ".join(outcome.alerts))
    by_strat: dict[str, list[str]] = {}
    for t in targets:
        if t.target_notional_usdt == ZERO:
            continue
        sign = "+" if t.target_notional_usdt > ZERO else ""
        short_sym = t.inst_id.replace("-USDT-SWAP", "(S)").replace("-USDT", "(現)")
        by_strat.setdefault(t.strategy_id, []).append(f"{short_sym} {sign}{t.target_notional_usdt}")
    for sid, items in by_strat.items():
        lines.append(f"  - {sid}: " + ", ".join(items))
    return "\n".join(lines)


def _run_one_sleeve(
    *,
    sleeve_name: str,
    market: dict,
    sleeve_dir: Path,
    initial_cash_usdt: Decimal,
    dry_run: bool,
    kill_switch_path: Path | None,
) -> tuple[str, ReconcileOutcome]:
    sleeve_dir.mkdir(parents=True, exist_ok=True)
    meta_path = sleeve_dir / "meta.json"
    prev_tranches: list[dict[str, Decimal]] | None = None
    taipei_today = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
    risk_state = RiskState(taipei_day=taipei_today, day_baseline_equity=initial_cash_usdt)

    if meta_path.is_file():
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        if raw.get("xsmom_tranches"):
            prev_tranches = [{k: D(v) for k, v in tr.items()} for tr in raw["xsmom_tranches"]]
        if raw.get("taipei_day") == taipei_today:
            risk_state = RiskState(
                taipei_day=taipei_today,
                day_baseline_equity=D(raw["day_baseline_equity"]),
                soft_latched=bool(raw.get("soft_latched", False)),
                hard_latched=bool(raw.get("hard_latched", False)),
            )

    broker = PaperBroker(
        prices=market["latest_prices"],
        initial_cash_usdt=initial_cash_usdt,
        state_path=sleeve_dir / "paper_state.json",
    )
    snap_before = broker.get_snapshot()
    if not meta_path.is_file() or risk_state.taipei_day != taipei_today:
        risk_state = RiskState(taipei_day=taipei_today, day_baseline_equity=snap_before.equity_usdt)

    new_tranches: list[dict[str, Decimal]] = []
    if sleeve_name == "directional":
        targets, new_tranches = build_directional_targets(
            market,
            directional_equity_usdt=snap_before.equity_usdt,
            prev_xsmom_tranches=prev_tranches,
        )
    elif sleeve_name == "carry":
        targets = build_carry_targets(market, carry_equity_usdt=snap_before.equity_usdt)
    else:
        raise ValueError(f"unknown sleeve: {sleeve_name}")

    run_key = f"{sleeve_name}-{market['as_of_utc']}-{taipei_today}"
    cfg = ReconcileConfig(run_key=run_key, kill_switch_path=kill_switch_path, dry_run=dry_run)
    outcome = reconcile_targets(broker, targets, config=cfg, risk_state=risk_state)
    snap_after = broker.get_snapshot()

    if not dry_run:
        broker.save_state()
        meta_payload = {
            "sleeve": sleeve_name,
            "as_of_utc": market["as_of_utc"],
            "taipei_day": risk_state.taipei_day,
            "day_baseline_equity": str(round(risk_state.day_baseline_equity, 6)),
            "soft_latched": risk_state.soft_latched,
            "hard_latched": risk_state.hard_latched,
            "xsmom_tranches": [{k: str(v) for k, v in tr.items()} for tr in new_tranches],
        }
        meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        audit_row = {
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "sleeve": sleeve_name,
            "run_key": run_key,
            "as_of_utc": market["as_of_utc"],
            "equity_before": str(round(snap_before.equity_usdt, 2)),
            "equity_after": str(round(snap_after.equity_usdt, 2)),
            "halted": outcome.halted,
            "halt_reason": outcome.halt_reason,
            "planned": len(outcome.planned_orders),
            "executed": len(outcome.executed_orders),
            "fees_total_usdt": str(round(broker.total_fees_usdt, 4)),
        }
        with (sleeve_dir / "audit.jsonl").open("a", encoding="utf-8") as af:
            af.write(json.dumps(audit_row, ensure_ascii=False) + "\n")

    digest = format_mobile_report(
        mode="paper-dry" if dry_run else "paper",
        sleeve_name=sleeve_name,
        as_of_utc=market["as_of_utc"],
        equity_before=snap_before.equity_usdt,
        equity_after=snap_after.equity_usdt,
        outcome=outcome,
        targets=targets,
    )
    return digest, outcome


def run_paper_cycle(
    *,
    data_dir: Path,
    work_dir: Path,
    initial_cash_usdt: Decimal = D("10000"),
    sleeve: str = "all",  # "all" | "directional" | "carry"
    carry_ratio: Decimal = D("0.40"),
    dry_run: bool = False,
    kill_switch_path: Path | None = None,
) -> tuple[str, dict[str, ReconcileOutcome]]:
    """Run independent sub-account sleeves (zero cross-contamination between SWAP trend & Spot+Swap carry)."""
    market = load_local_market_snapshot(data_dir)
    digests: list[str] = []
    outcomes: dict[str, ReconcileOutcome] = {}

    if sleeve == "all":
        plan = [
            ("directional", initial_cash_usdt * (D("1") - carry_ratio)),
            ("carry", initial_cash_usdt * carry_ratio),
        ]
    elif sleeve in ("directional", "carry"):
        plan = [(sleeve, initial_cash_usdt)]
    else:
        raise ValueError(f"unsupported sleeve: {sleeve!r}")

    for sname, cap in plan:
        d_txt, out = _run_one_sleeve(
            sleeve_name=sname,
            market=market,
            sleeve_dir=work_dir / sname,
            initial_cash_usdt=cap,
            dry_run=dry_run,
            kill_switch_path=kill_switch_path,
        )
        digests.append(d_txt)
        outcomes[sname] = out
    return "\n\n".join(digests), outcomes
