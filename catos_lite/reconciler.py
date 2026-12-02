"""Stateless target-position reconciler with Maker-Chase, risk latches, Kill-Switch & legging rollback."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext
import json
from pathlib import Path

from .broker import BrokerAdapter, OrderResult, assert_mode_authorized, make_cl_ord_id
from .strategies import TargetAllocation

D = Decimal
ZERO = D("0")
ONE = D("1")
HUNDRED = D("100")

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True


@dataclass(frozen=True)
class ReconcileConfig:
    run_key: str
    buffer_pct: Decimal = D("0.15")  # Skip delta < 15% of current notional (RobotWealth / Carver buffer)
    carry_buffer_pct: Decimal = D("0.05")
    min_trade_usdt: Decimal = D("10")
    soft_daily_loss_pct: Decimal = D("5.0")
    hard_daily_loss_pct: Decimal = D("10.0")
    kill_switch_path: Path | None = None
    dry_run: bool = False


@dataclass
class RiskState:
    taipei_day: str
    day_baseline_equity: Decimal
    soft_latched: bool = False
    hard_latched: bool = False


@dataclass(frozen=True)
class PlannedOrder:
    inst_id: str
    side: str
    qty: Decimal
    delta_usdt: Decimal
    exec_mode: str
    is_reduce: bool
    strategy_id: str
    note: str = ""


@dataclass
class ReconcileOutcome:
    halted: bool = False
    halt_reason: str = ""
    kill_switch_active: bool = False
    soft_latched: bool = False
    hard_latched: bool = False
    planned_orders: list[PlannedOrder] = field(default_factory=list)
    executed_orders: list[OrderResult] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)


def is_kill_switch_engaged(path: Path | None) -> bool:
    """Read CatOS shared append-only kill-switch log (read-only; never clears)."""
    if path is None or not path.is_file():
        return False
    engaged = False
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError:
            # Fail-closed on corrupted kill-switch log
            return True
        action = str(row.get("action") or row.get("state") or "").lower()
        if action in ("engage", "engaged", "kill", "triggered"):
            engaged = True
        elif action in ("clear", "cleared"):
            engaged = False
    return engaged


def _execute_maker_chase(
    broker: BrokerAdapter,
    *,
    inst_id: str,
    side: str,
    qty: Decimal,
    exec_mode: str,
    reduce_only: bool,
    run_key: str,
    leg_tag: str,
) -> tuple[list[OrderResult], bool, str]:
    """Execute a single leg as TAKER or MAKER_CHASE; halts immediately on UNKNOWN."""
    with localcontext(ACCOUNTING_CTX):
        if exec_mode == "TAKER":
            cl = make_cl_ord_id("mkt", inst_id, run_key, leg_tag)
            res = broker.place_market(inst_id=inst_id, side=side, qty=qty, cl_ord_id=cl, reduce_only=reduce_only)
            if res.state == "UNKNOWN":
                return [res], True, f"unknown_market_order:{inst_id}:{cl}"
            return [res], False, ""

        # MAKER_CHASE: 1) Post-Only at BBO -> 2) if not fully filled, cancel & confirm -> 3) chase remaining via Market
        bbo = broker.get_bbo(inst_id)
        limit_px = bbo.bid if side == "buy" else bbo.ask
        cl_m = make_cl_ord_id("mkr", inst_id, run_key, leg_tag)
        m_res = broker.place_post_only(
            inst_id=inst_id, side=side, qty=qty, price=limit_px, cl_ord_id=cl_m, reduce_only=reduce_only
        )
        orders: list[OrderResult] = [m_res]

        if m_res.state == "UNKNOWN":
            return orders, True, f"unknown_post_only:{inst_id}:{cl_m}"
        if m_res.state == "FILLED" or m_res.filled_qty >= qty:
            return orders, False, ""

        if m_res.state not in ("CANCELED", "REJECTED"):
            c_res = broker.cancel_order(inst_id=inst_id, cl_ord_id=cl_m)
            orders.append(c_res)
            # P2-2 FIX: Cancel MUST reach confirmed terminal state (FILLED/CANCELED/REJECTED) before chase!
            if c_res.state not in ("FILLED", "CANCELED", "REJECTED"):
                return orders, True, f"unconfirmed_cancel:{c_res.state}:{inst_id}:{cl_m}"
            final_filled = c_res.filled_qty
        else:
            final_filled = m_res.filled_qty

        rem = qty - final_filled
        if rem <= ZERO:
            return orders, False, ""

        cl_c = make_cl_ord_id("chs", inst_id, run_key, leg_tag)
        ch_res = broker.place_market(inst_id=inst_id, side=side, qty=rem, cl_ord_id=cl_c, reduce_only=reduce_only)
        orders.append(ch_res)
        if ch_res.state == "UNKNOWN":
            return orders, True, f"unknown_chase_order:{inst_id}:{cl_c}"
        return orders, False, ""


def reconcile_targets(
    broker: BrokerAdapter,
    targets: list[TargetAllocation],
    *,
    config: ReconcileConfig,
    risk_state: RiskState,
) -> ReconcileOutcome:
    """Reconcile broker actual positions to target allocations under CatOS safety invariants."""
    assert_mode_authorized(broker.mode)
    outcome = ReconcileOutcome()

    with localcontext(ACCOUNTING_CTX):
        snap = broker.get_snapshot()

        # 1. Check shared Kill-Switch and Taipei daily loss latches
        kill_active = is_kill_switch_engaged(config.kill_switch_path)
        outcome.kill_switch_active = kill_active

        if risk_state.day_baseline_equity > ZERO:
            dd_pct = ((risk_state.day_baseline_equity - snap.equity_usdt) / risk_state.day_baseline_equity) * HUNDRED
            if dd_pct >= config.hard_daily_loss_pct:
                risk_state.hard_latched = True
                risk_state.soft_latched = True
            elif dd_pct >= config.soft_daily_loss_pct:
                risk_state.soft_latched = True

        outcome.soft_latched = risk_state.soft_latched
        outcome.hard_latched = risk_state.hard_latched

        must_flatten = kill_active or risk_state.hard_latched
        block_increase = must_flatten or risk_state.soft_latched

        if must_flatten:
            reason = "kill_switch_engaged" if kill_active else "hard_daily_loss_latched"
            outcome.alerts.append(f"EMERGENCY_FLATTEN:{reason}")
            # Override every open position to 0 via TAKER reduce-only (SWAP first, then SPOT)
            flatten_syms = sorted(
                (s for s, q in snap.positions_qty.items() if q != ZERO),
                key=lambda s: (0 if s.endswith("-SWAP") else 1, s),
            )
            for sym in flatten_syms:
                cur_q = snap.positions_qty[sym]
                px = snap.mark_prices[sym]
                side = "sell" if cur_q > ZERO else "buy"
                qty = abs(cur_q)
                po = PlannedOrder(sym, side, qty, abs(cur_q) * px, "TAKER", True, "emergency_flatten", reason)
                outcome.planned_orders.append(po)
                if not config.dry_run:
                    ords, halted, h_reason = _execute_maker_chase(
                        broker,
                        inst_id=sym,
                        side=side,
                        qty=qty,
                        exec_mode="TAKER",
                        reduce_only=sym.endswith("-SWAP"),
                        run_key=config.run_key,
                        leg_tag="flat",
                    )
                    outcome.executed_orders.extend(ords)
                    if halted:
                        outcome.halted = True
                        outcome.halt_reason = h_reason
                        outcome.alerts.append(f"HALTED:{h_reason}")
                        return outcome
            return outcome

        # 2. Aggregate targets per instrument
        target_map: dict[str, TargetAllocation] = {}
        for t in targets:
            if t.inst_id in target_map:
                prev = target_map[t.inst_id]
                # If both TAKER and MAKER_CHASE touch same inst, prefer TAKER for certainty
                em = "TAKER" if ("TAKER" in (prev.exec_mode, t.exec_mode)) else "MAKER_CHASE"
                target_map[t.inst_id] = TargetAllocation(
                    inst_id=t.inst_id,
                    target_notional_usdt=prev.target_notional_usdt + t.target_notional_usdt,
                    exec_mode=em,
                    strategy_id=f"{prev.strategy_id}+{t.strategy_id}",
                    note=f"{prev.note}; {t.note}".strip("; "),
                )
            else:
                target_map[t.inst_id] = t

        # Separate PURE paired spot+swap carry legs (no directional overlap on the swap leg)
        # When a carry coin's SWAP leg ALSO has directional exposure, keep SPOT+SWAP on the
        # single-writer net path so the exact merged net target (carry + directional) is executed!
        carry_coins: set[str] = set()
        for sym, t in target_map.items():
            if not sym.endswith("-SWAP") and f"{sym}-SWAP" in target_map and "carry" in t.strategy_id:
                sw_t = target_map[f"{sym}-SWAP"]
                sp_n = t.target_notional_usdt
                sw_n = sw_t.target_notional_usdt
                pure_hedge = (
                    "+" not in sw_t.strategy_id
                    and sw_n <= ZERO
                    and abs(sp_n + sw_n) <= max(D("10"), abs(sp_n) * D("0.05"))
                )
                if pure_hedge:
                    carry_coins.add(sym.split("-")[0])

        # 3. Build directional/portfolio planned orders (reduce first, then increase)
        reduces: list[PlannedOrder] = []
        increases: list[PlannedOrder] = []
        all_non_carry_syms = sorted(
            (set(target_map) | set(snap.positions_qty))
            - {f"{c}-USDT" for c in carry_coins}
            - {f"{c}-USDT-SWAP" for c in carry_coins}
        )

        for sym in all_non_carry_syms:
            px = snap.mark_prices.get(sym)
            if px is None or px <= ZERO:
                outcome.skipped.append(f"{sym}:no_price")
                continue
            cur_qty = snap.positions_qty.get(sym, ZERO)
            cur_notional = cur_qty * px
            alloc = target_map.get(sym)
            tgt_notional = alloc.target_notional_usdt if alloc else ZERO
            exec_mode = alloc.exec_mode if alloc else "TAKER"
            strat_id = alloc.strategy_id if alloc else "cleanup_flat"

            diff_notional = tgt_notional - cur_notional
            if abs(diff_notional) < config.min_trade_usdt:
                outcome.skipped.append(f"{sym}:below_min_trade")
                continue

            # Buffer zone check (skip small drift when staying same direction and non-zero)
            same_dir = (cur_notional > ZERO and tgt_notional > ZERO) or (cur_notional < ZERO and tgt_notional < ZERO)
            if same_dir and abs(diff_notional) < abs(cur_notional) * config.buffer_pct:
                outcome.skipped.append(f"{sym}:within_buffer")
                continue

            # Check reversal or reduction vs increase
            is_reversal = (cur_notional > ZERO and tgt_notional < ZERO) or (cur_notional < ZERO and tgt_notional > ZERO)
            if is_reversal:
                # Split into explicit reduce-only close leg + open reverse leg (per CatOS reversal_close_only rule)
                close_side = "sell" if cur_qty > ZERO else "buy"
                reduces.append(
                    PlannedOrder(sym, close_side, abs(cur_qty), abs(cur_notional), exec_mode, True, strat_id, "reversal_close")
                )
                if not block_increase:
                    open_side = "buy" if tgt_notional > ZERO else "sell"
                    increases.append(
                        PlannedOrder(sym, open_side, abs(tgt_notional) / px, abs(tgt_notional), exec_mode, False, strat_id, "reversal_open")
                    )
                else:
                    outcome.skipped.append(f"{sym}:soft_latched_blocked_reversal_open")
            else:
                is_reduce = abs(tgt_notional) < abs(cur_notional)
                side = "buy" if diff_notional > ZERO else "sell"
                qty = abs(diff_notional) / px
                po = PlannedOrder(sym, side, qty, abs(diff_notional), exec_mode, is_reduce, strat_id, alloc.note if alloc else "")
                if is_reduce:
                    reduces.append(po)
                elif block_increase:
                    outcome.skipped.append(f"{sym}:soft_latched_blocked_increase")
                else:
                    increases.append(po)

        # Execute non-carry orders: ALWAYS reduces/closes FIRST, then increases!
        for po in reduces + increases:
            outcome.planned_orders.append(po)
            if config.dry_run:
                continue
            ords, halted, h_reason = _execute_maker_chase(
                broker,
                inst_id=po.inst_id,
                side=po.side,
                qty=po.qty,
                exec_mode=po.exec_mode,
                reduce_only=po.is_reduce and po.inst_id.endswith("-SWAP"),
                run_key=config.run_key,
                leg_tag="red" if po.is_reduce else "inc",
            )
            outcome.executed_orders.extend(ords)
            if halted:
                outcome.halted = True
                outcome.halt_reason = h_reason
                outcome.alerts.append(f"HALTED:{h_reason}")
                return outcome

        # 4. Paired Spot+Swap Carry execution with strict leg ordering & rollback protection
        for coin in sorted(carry_coins):
            spot_sym = f"{coin}-USDT"
            swap_sym = f"{coin}-USDT-SWAP"
            sp_px = snap.mark_prices.get(spot_sym)
            sw_px = snap.mark_prices.get(swap_sym)
            if not sp_px or not sw_px or sp_px <= ZERO or sw_px <= ZERO:
                outcome.skipped.append(f"{coin}_carry:missing_price")
                continue

            cur_sp = snap.positions_qty.get(spot_sym, ZERO)
            cur_sw = snap.positions_qty.get(swap_sym, ZERO)
            tgt_sp_notional = target_map[spot_sym].target_notional_usdt
            tgt_sw_notional = target_map[swap_sym].target_notional_usdt

            diff_sp = tgt_sp_notional - (cur_sp * sp_px)
            diff_sw = tgt_sw_notional - (cur_sw * sw_px)
            if abs(diff_sp) < config.min_trade_usdt and abs(diff_sw) < config.min_trade_usdt:
                outcome.skipped.append(f"{coin}_carry:below_min_trade")
                continue

            if cur_sp > ZERO and tgt_sp_notional > ZERO:
                if (
                    abs(diff_sp) < abs(cur_sp * sp_px) * config.carry_buffer_pct
                    and abs(diff_sw) < abs(cur_sw * sw_px) * config.carry_buffer_pct
                ):
                    outcome.skipped.append(f"{coin}_carry:within_buffer")
                    continue

            is_closing = tgt_sp_notional == ZERO or abs(tgt_sp_notional) < abs(cur_sp * sp_px)
            if not is_closing and block_increase:
                outcome.skipped.append(f"{coin}_carry:soft_latched_blocked_increase")
                continue

            if is_closing:
                # Close SWAP short FIRST, then sell SPOT
                sw_qty = abs(diff_sw) / sw_px
                sp_qty = min(cur_sp, abs(diff_sp) / sp_px)
                p_sw = PlannedOrder(swap_sym, "buy", sw_qty, abs(diff_sw), "MAKER_CHASE", True, "carry_3_spot_swap", "close_swap_first")
                p_sp = PlannedOrder(spot_sym, "sell", sp_qty, sp_qty * sp_px, "MAKER_CHASE", True, "carry_3_spot_swap", "close_spot_second")
                outcome.planned_orders.extend([p_sw, p_sp])
                if config.dry_run:
                    continue
                if sw_qty * sw_px >= config.min_trade_usdt:
                    ords, halted, hr = _execute_maker_chase(
                        broker, inst_id=swap_sym, side="buy", qty=sw_qty, exec_mode="MAKER_CHASE",
                        reduce_only=True, run_key=config.run_key, leg_tag=f"c_{coin}_sw",
                    )
                    outcome.executed_orders.extend(ords)
                    if halted:
                        outcome.halted, outcome.halt_reason = True, hr
                        outcome.alerts.append(f"HALTED:{hr}")
                        return outcome
                if sp_qty * sp_px >= config.min_trade_usdt:
                    ords, halted, hr = _execute_maker_chase(
                        broker, inst_id=spot_sym, side="sell", qty=sp_qty, exec_mode="MAKER_CHASE",
                        reduce_only=False, run_key=config.run_key, leg_tag=f"c_{coin}_sp",
                    )
                    outcome.executed_orders.extend(ords)
                    if halted:
                        outcome.halted, outcome.halt_reason = True, hr
                        outcome.alerts.append(f"HALTED:{hr}")
                        return outcome
            else:
                # Open/increase: buy SPOT first, then short equal filled base qty on SWAP; rollback if SWAP fails!
                sp_qty = abs(diff_sp) / sp_px
                p_sp = PlannedOrder(spot_sym, "buy", sp_qty, abs(diff_sp), "MAKER_CHASE", False, "carry_3_spot_swap", "open_spot_first")
                p_sw = PlannedOrder(swap_sym, "sell", sp_qty, sp_qty * sw_px, "MAKER_CHASE", False, "carry_3_spot_swap", "open_swap_hedge")
                outcome.planned_orders.extend([p_sp, p_sw])
                if config.dry_run:
                    continue
                sp_ords, halted, hr = _execute_maker_chase(
                    broker, inst_id=spot_sym, side="buy", qty=sp_qty, exec_mode="MAKER_CHASE",
                    reduce_only=False, run_key=config.run_key, leg_tag=f"o_{coin}_sp",
                )
                outcome.executed_orders.extend(sp_ords)
                if halted:
                    outcome.halted, outcome.halt_reason = True, hr
                    outcome.alerts.append(f"HALTED:{hr}")
                    return outcome
                # Match actual filled spot base quantity so net delta stays ~0
                actual_sp_filled = sum((o.filled_qty for o in sp_ords if o.order_type == "market" or o.state == "FILLED"), ZERO)
                # Deduplicate if post_only partial + cancel reported same filled_qty
                seen_cl: dict[str, Decimal] = {}
                for o in sp_ords:
                    seen_cl[o.cl_ord_id] = max(seen_cl.get(o.cl_ord_id, ZERO), o.filled_qty)
                actual_sp_filled = sum(seen_cl.values(), ZERO)
                if actual_sp_filled <= ZERO:
                    outcome.skipped.append(f"{coin}_carry:spot_zero_fill")
                    continue

                sw_ords, sw_halted, sw_hr = _execute_maker_chase(
                    broker, inst_id=swap_sym, side="sell", qty=actual_sp_filled, exec_mode="MAKER_CHASE",
                    reduce_only=False, run_key=config.run_key, leg_tag=f"o_{coin}_sw",
                )
                outcome.executed_orders.extend(sw_ords)
                seen_sw: dict[str, Decimal] = {}
                for o in sw_ords:
                    seen_sw[o.cl_ord_id] = max(seen_sw.get(o.cl_ord_id, ZERO), o.filled_qty)
                actual_sw_filled = sum(seen_sw.values(), ZERO)

                if sw_halted:
                    outcome.halted, outcome.halt_reason = True, sw_hr
                    outcome.alerts.append(f"LEGGED_UNKNOWN:{sw_hr}")
                    return outcome

                # Legging rollback: if swap under-filled (>5% unhedged), immediately sell excess spot!
                unhedged = actual_sp_filled - actual_sw_filled
                if unhedged > actual_sp_filled * D("0.05"):
                    outcome.alerts.append(f"LEGGED_ROLLBACK:{coin}:unhedged={round(unhedged, 6)}")
                    rb_cl = make_cl_ord_id("rbk", spot_sym, config.run_key, f"rb_{coin}")
                    rb_res = broker.place_market(inst_id=spot_sym, side="sell", qty=unhedged, cl_ord_id=rb_cl)
                    outcome.executed_orders.append(rb_res)
                    if rb_res.state != "FILLED":
                        outcome.halted = True
                        outcome.halt_reason = f"rollback_failed:{coin}"
                        outcome.alerts.append(f"HALTED:{outcome.halt_reason}")
                        return outcome

        return outcome
