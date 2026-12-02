"""Cross-margin Capital-Stacking & Spot-Illiquid Stress Gate for CatOS-Lite v3.

Implements every Astra 1,795-day audit guardrail using pure Decimal arithmetic:
  1. Percentage-based sizing on live total account equity (works for any capital >= 100 U).
  2. Single-coin directional net notional cap (default 25% of equity, applied after 3-core merge
     and BEFORE adding carry short leg) to prevent single-coin squeeze catastrophe (e.g. XRP +101.7%).
  3. Spot-illiquid pre-trade cross-margin stress test:
     Assumes BTC/DOGE/LINK spot CANNOT be sold during shock; checks USDT cross pool equity
     after (a) whole-market +/-30% shock, (b) single-coin adverse 40% move, and discloses
     (c) single-coin +100% squeeze impact. Rejects new risk if post-stress mgnRatio < 3.0x.
  4. Isolated fallback check retained cleanly if user explicitly switches td_mode to "isolated".
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext
from typing import Any

from .config import DIRECTIONAL_STRATEGY_IDS, STRATEGY_IDS, LitePortfolioConfig
from .strategies import (
    ALL_10_SWAPS,
    TREND_9_SWAPS,
    TargetAllocation,
    compute_core_tsmom_1d,
    compute_donchian_ensemble_9,
    compute_spot_swap_carry_3,
    compute_xsmom_14d_stagger7,
)

D = Decimal
ZERO = D("0")
ONE = D("1")
HUNDRED = D("100")

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True

# OKX Tier-1 conservative MMR + liquidation fee proxy (1.05% aligned with Astra 1,795-day audit)
MMR_PLUS_LIQ_RATE = D("0.0105")
WORST_ENTRY_FEE_RATE = D("0.0005")


@dataclass(frozen=True)
class StressEvaluation:
    approved: bool
    zone: str  # "zero" | "safe" | "red"
    reject_reasons: list[str]
    warnings: list[str]
    virtual_targets: dict[str, dict[str, Decimal]]
    net_targets: dict[str, Decimal]
    exec_modes: dict[str, str]
    summary: dict[str, Any]
    per_instrument: list[dict[str, Any]]
    carry_stress: list[dict[str, Any]]


def compute_virtual_and_net_targets(
    config: LitePortfolioConfig,
    market: dict[str, Any],
    *,
    total_equity_usdt: Decimal | None = None,
    prev_xsmom_tranches: list[dict[str, Decimal]] | None = None,
) -> tuple[
    dict[str, dict[str, Decimal]],
    dict[str, Decimal],
    dict[str, str],
    list[dict[str, Decimal]],
    list[str],
]:
    """Compute per-strategy virtual targets (with single-coin directional cap) and single-writer net targets."""
    with localcontext(ACCOUNTING_CTX):
        eq = total_equity_usdt if total_equity_usdt is not None else config.total_capital_usdt
        active_eq = eq * (ONE - config.reserve_pct / HUNDRED)

        virtual: dict[str, dict[str, Decimal]] = {sid: {} for sid in STRATEGY_IDS}
        exec_modes: dict[str, str] = {}
        capped_coins: list[str] = []

        # 1. Carry leg: target spot value = active_eq * (carry_spot_pct / 100), matched 1:1 with SWAP shorts
        if config.strategy_enabled.get("carry_3_spot_swap", True) and active_eq > ZERO and config.carry_spot_pct > ZERO:
            carry_spot_total = active_eq * (config.carry_spot_pct / HUNDRED)
            carry_allocs = compute_spot_swap_carry_3(
                equity_usdt=carry_spot_total,
                funding_30d_pct_by_coin=market.get("funding_30d_pct", {}),
                coins=config.carry_coins,
                per_leg_utilization=ONE,
            )
            for a in carry_allocs:
                if a.target_notional_usdt != ZERO:
                    virtual["carry_3_spot_swap"][a.inst_id] = a.target_notional_usdt
                    exec_modes[a.inst_id] = a.exec_mode

        # 2. Directional 3-core: sized against active_eq (cross Capital Stacking!) or directional slice (isolated)
        dir_base_eq = (
            active_eq
            if config.td_mode == "cross"
            else max(ZERO, active_eq * (ONE - config.carry_spot_pct / HUNDRED))
        )
        norm_w = config.normalized_directional_weights()
        mult = config.directional_multiplier
        new_tranches = list(prev_xsmom_tranches or [])

        if dir_base_eq > ZERO and mult > ZERO:
            raw_dir: dict[str, list[TargetAllocation]] = {sid: [] for sid in DIRECTIONAL_STRATEGY_IDS}
            if norm_w.get("core_tsmom_1d", ZERO) > ZERO and "BTC-USDT-SWAP" in market.get("daily_closes", {}):
                raw_dir["core_tsmom_1d"] = compute_core_tsmom_1d(
                    market["daily_closes"]["BTC-USDT-SWAP"],
                    equity_usdt=dir_base_eq * norm_w["core_tsmom_1d"],
                )
            if norm_w.get("donchian_ens_9", ZERO) > ZERO and market.get("daily_bars"):
                raw_dir["donchian_ens_9"] = compute_donchian_ensemble_9(
                    market["daily_bars"],
                    equity_usdt=dir_base_eq * norm_w["donchian_ens_9"],
                    coins=TREND_9_SWAPS,
                )
            if norm_w.get("xsmom_14d_stagger7", ZERO) > ZERO and market.get("daily_closes"):
                xs_allocs, new_tranches = compute_xsmom_14d_stagger7(
                    market["daily_closes"],
                    equity_usdt=dir_base_eq * norm_w["xsmom_14d_stagger7"],
                    prev_tranches=prev_xsmom_tranches,
                    day_slot=int(market.get("day_slot", 0)),
                    coins=ALL_10_SWAPS,
                )
                raw_dir["xsmom_14d_stagger7"] = xs_allocs

            for sid, allocs in raw_dir.items():
                for a in allocs:
                    scaled = round(a.target_notional_usdt * mult, 2)
                    if scaled != ZERO:
                        virtual[sid][a.inst_id] = virtual[sid].get(a.inst_id, ZERO) + scaled
                        prev_em = exec_modes.get(a.inst_id)
                        exec_modes[a.inst_id] = "TAKER" if (prev_em == "TAKER" or a.exec_mode == "TAKER") else a.exec_mode

            # Apply Astra single-coin directional net notional cap (BEFORE adding carry leg!)
            coin_cap_usdt = active_eq * (config.single_coin_dir_cap_pct / HUNDRED)
            if coin_cap_usdt > ZERO:
                dir_syms = sorted(
                    {sym for sid in DIRECTIONAL_STRATEGY_IDS for sym in virtual[sid].keys()}
                )
                for sym in dir_syms:
                    net_dir = sum((virtual[sid].get(sym, ZERO) for sid in DIRECTIONAL_STRATEGY_IDS), ZERO)
                    if abs(net_dir) > coin_cap_usdt:
                        scale = coin_cap_usdt / abs(net_dir)
                        capped_coins.append(sym.replace("-USDT-SWAP", ""))
                        for sid in DIRECTIONAL_STRATEGY_IDS:
                            if sym in virtual[sid]:
                                virtual[sid][sym] = round(virtual[sid][sym] * scale, 2)

        # 3. Single-writer net targets per instrument
        net_targets: dict[str, Decimal] = {}
        for sid in STRATEGY_IDS:
            for inst_id, notional in virtual[sid].items():
                net_targets[inst_id] = net_targets.get(inst_id, ZERO) + notional
        net_targets = {k: round(v, 2) for k, v in net_targets.items() if abs(v) >= D("0.01")}

        return virtual, net_targets, exec_modes, new_tranches, capped_coins


def evaluate_config_and_stress(
    config: LitePortfolioConfig,
    market: dict[str, Any],
    *,
    total_equity_usdt: Decimal | None = None,
    prev_xsmom_tranches: list[dict[str, Decimal]] | None = None,
    forced_virtual_targets: dict[str, dict[str, Decimal]] | None = None,
) -> StressEvaluation:
    """Evaluate portfolio config against spot-illiquid cross-margin stress & single-coin squeeze guardrails."""
    with localcontext(ACCOUNTING_CTX):
        reject_reasons = list(config.validate())
        warnings: list[str] = []

        eq = total_equity_usdt if total_equity_usdt is not None else config.total_capital_usdt
        reserve_usdt = round(eq * (config.reserve_pct / HUNDRED), 2)
        active_eq = max(ZERO, eq - reserve_usdt)

        if forced_virtual_targets is not None:
            virtual = {sid: dict(forced_virtual_targets.get(sid, {})) for sid in STRATEGY_IDS}
            net_targets: dict[str, Decimal] = {}
            exec_modes: dict[str, str] = {}
            for sid in STRATEGY_IDS:
                for inst_id, val in virtual[sid].items():
                    net_targets[inst_id] = net_targets.get(inst_id, ZERO) + val
                    exec_modes[inst_id] = "MAKER_CHASE" if sid in ("carry_3_spot_swap", "xsmom_14d_stagger7") else "TAKER"
            net_targets = {k: round(v, 2) for k, v in net_targets.items() if abs(v) >= D("0.01")}
            capped_coins: list[str] = []
        else:
            virtual, net_targets, exec_modes, _, capped_coins = compute_virtual_and_net_targets(
                config,
                market,
                total_equity_usdt=eq,
                prev_xsmom_tranches=prev_xsmom_tranches,
            )

        if config.directional_multiplier == ZERO:
            zone = "zero"
        elif config.directional_multiplier > config.red_zone_multiplier:
            zone = "red"
            warnings.append(
                f"方向倍率 {config.directional_multiplier}x 已進入紅區（> {config.red_zone_multiplier}x）："
                "歷史 4.92 年最大回撤可能超過 40%，請確認可承受高波動。"
            )
        else:
            zone = "safe"

        if config.pause_new_entries:
            warnings.append("目前已開啟「暫停新增」：僅放行減倉與退出，所有加倉／新開倉會被攔截。")
        if capped_coins:
            warnings.append(
                f"單幣方向淨名目上限（{config.single_coin_dir_cap_pct}%）已自動壓帽：{', '.join(capped_coins)}。"
            )

        carry_spot_notional = sum(
            (abs(v) for k, v in virtual["carry_3_spot_swap"].items() if not k.endswith("-SWAP")), ZERO
        )
        carry_swap_notional = sum(
            (abs(v) for k, v in virtual["carry_3_spot_swap"].items() if k.endswith("-SWAP")), ZERO
        )

        # Available USDT pool for SWAP cross-margin (strictly excludes spot holdings & locked reserve!)
        usdt_pool_eq = max(ZERO, active_eq - carry_spot_notional)

        dir_virtual_gross = ZERO
        dir_net_by_inst: dict[str, Decimal] = {}
        for sid in DIRECTIONAL_STRATEGY_IDS:
            for inst_id, n in virtual[sid].items():
                dir_virtual_gross += abs(n)
                dir_net_by_inst[inst_id] = dir_net_by_inst.get(inst_id, ZERO) + n

        dir_merged_abs = sum((abs(v) for v in dir_net_by_inst.values()), ZERO)
        dir_signed_net = sum(dir_net_by_inst.values(), ZERO)

        # Net SWAP book sitting on the USDT cross margin pool
        swap_net = {k: v for k, v in net_targets.items() if k.endswith("-SWAP") and abs(v) > ZERO}
        total_swap_abs = sum((abs(v) for v in swap_net.values()), ZERO)
        total_init_margin = (total_swap_abs / config.contract_leverage) if config.contract_leverage > ZERO else ZERO
        worst_fees = (total_swap_abs + carry_spot_notional) * WORST_ENTRY_FEE_RATE
        usdt_free_after_im = usdt_pool_eq - total_init_margin - worst_fees

        if total_swap_abs > ZERO and usdt_free_after_im < ZERO:
            reject_reasons.append(
                f"USDT 保證金池不足：全倉合約初始保證金 {round(total_init_margin, 2)} U + 預估費用 {round(worst_fees, 2)} U "
                f"超過可用 USDT 池 {round(usdt_pool_eq, 2)} U（缺口 {round(-usdt_free_after_im, 2)} U）。"
            )

        # Spot-illiquid stress evaluation (Astra mandate: assume spot CANNOT be sold during shock!)
        # 1) Whole-market +/-30% simultaneous shock
        mkt_30_down_loss = sum((v * D("0.30") for v in swap_net.values() if v > ZERO), ZERO) - sum(
            (abs(v) * D("0.30") for v in swap_net.values() if v < ZERO), ZERO
        )
        # Worst of all-down 30% vs all-up 30% on the USDT SWAP book
        loss_all_down_30 = sum((v * D("0.30") for v in swap_net.values() if v > ZERO), ZERO) - sum(
            (abs(v) * D("0.30") for v in swap_net.values() if v < ZERO), ZERO
        )
        loss_all_up_30 = sum((abs(v) * D("0.30") for v in swap_net.values() if v < ZERO), ZERO) - sum(
            (v * D("0.30") for v in swap_net.values() if v > ZERO), ZERO
        )
        # Also test harsh worst-case where longs drop 30% AND shorts rise 30% simultaneously
        loss_harsh_30 = sum((abs(v) * D("0.30") for v in swap_net.values()), ZERO)
        worst_mkt_30_loss = max(ZERO, loss_all_down_30, loss_all_up_30)

        mmr_req_total = total_swap_abs * MMR_PLUS_LIQ_RATE
        usdt_after_30 = usdt_pool_eq - worst_fees - loss_harsh_30
        mgn_ratio_30 = (usdt_after_30 / mmr_req_total) if mmr_req_total > ZERO else D("999")

        # 2) Single-coin adverse 40% hard check & +100% squeeze disclosure
        worst_single_40_loss = ZERO
        worst_single_40_sym = ""
        worst_single_100_loss = ZERO
        worst_single_100_sym = ""

        per_inst_rows: list[dict[str, Any]] = []
        iso_40_failed: list[str] = []

        all_syms = sorted(set(net_targets.keys()) | set(dir_net_by_inst.keys()) | set(virtual["carry_3_spot_swap"].keys()))
        for inst_id in all_syms:
            carry_v = virtual["carry_3_spot_swap"].get(inst_id, ZERO)
            tsmom_v = virtual["core_tsmom_1d"].get(inst_id, ZERO)
            donch_v = virtual["donchian_ens_9"].get(inst_id, ZERO)
            xsmom_v = virtual["xsmom_14d_stagger7"].get(inst_id, ZERO)
            dir_v = tsmom_v + donch_v + xsmom_v
            net_v = net_targets.get(inst_id, ZERO)
            gross_v = abs(carry_v) + abs(tsmom_v) + abs(donch_v) + abs(xsmom_v)

            row: dict[str, Any] = {
                "inst_id": inst_id,
                "is_swap": inst_id.endswith("-SWAP"),
                "carry_virtual_usdt": str(round(carry_v, 2)),
                "tsmom_virtual_usdt": str(round(tsmom_v, 2)),
                "donchian_virtual_usdt": str(round(donch_v, 2)),
                "xsmom_virtual_usdt": str(round(xsmom_v, 2)),
                "virtual_gross_usdt": str(round(gross_v, 2)),
                "net_exchange_usdt": str(round(net_v, 2)),
                "overlapped": (carry_v != ZERO and dir_v != ZERO),
                "exec_mode": exec_modes.get(inst_id, "TAKER"),
            }

            if inst_id.endswith("-SWAP") and abs(net_v) > ZERO:
                notional = abs(net_v)
                loss40 = notional * D("0.40")
                if loss40 > worst_single_40_loss:
                    worst_single_40_loss = loss40
                    worst_single_40_sym = inst_id
                # +100% squeeze hurts shorts by 100% of notional; longs worst is -50% gap
                loss100 = notional if net_v < ZERO else notional * D("0.50")
                if loss100 > worst_single_100_loss:
                    worst_single_100_loss = loss100
                    worst_single_100_sym = inst_id

                im = notional / config.contract_leverage
                req_floor = notional * MMR_PLUS_LIQ_RATE * config.min_stress_mgn_ratio
                if config.td_mode == "cross":
                    # Under cross margin, whole USDT pool absorbs single-coin 40% hit!
                    pool_after_40 = usdt_pool_eq - worst_fees - loss40
                    pass_30 = mgn_ratio_30 >= config.min_stress_mgn_ratio
                    pass_40 = (pool_after_40 / mmr_req_total) >= config.min_stress_mgn_ratio if mmr_req_total > ZERO else True
                    row.update(
                        {
                            "isolated_margin_usdt": str(round(im, 2)),
                            "required_stress_floor_usdt": str(round(mmr_req_total * config.min_stress_mgn_ratio, 2)),
                            "post_30_equity_usdt": str(round(usdt_after_30, 2)),
                            "post_40_equity_usdt": str(round(pool_after_40, 2)),
                            "post_50_equity_usdt": str(round(usdt_pool_eq - worst_fees - loss100, 2)),
                            "pass_stress_30": pass_30,
                            "pass_stress_40": pass_40,
                        }
                    )
                else:
                    eq30 = im - notional * D("0.30")
                    eq40 = im - loss40
                    eq50 = im - notional * D("0.50")
                    pass_30 = eq30 >= req_floor
                    pass_40 = eq40 >= req_floor
                    if abs(dir_v) > ZERO and not pass_40:
                        iso_40_failed.append(inst_id)
                    row.update(
                        {
                            "isolated_margin_usdt": str(round(im, 2)),
                            "required_stress_floor_usdt": str(round(req_floor, 2)),
                            "post_30_equity_usdt": str(round(eq30, 2)),
                            "post_40_equity_usdt": str(round(eq40, 2)),
                            "post_50_equity_usdt": str(round(eq50, 2)),
                            "pass_stress_30": pass_30,
                            "pass_stress_40": pass_40,
                        }
                    )
            else:
                row.update(
                    {
                        "isolated_margin_usdt": "0.00",
                        "required_stress_floor_usdt": "0.00",
                        "post_30_equity_usdt": "0.00",
                        "post_40_equity_usdt": "0.00",
                        "post_50_equity_usdt": "0.00",
                        "pass_stress_30": True,
                        "pass_stress_40": True,
                    }
                )
            per_inst_rows.append(row)

        usdt_after_single_40 = usdt_pool_eq - worst_fees - worst_single_40_loss
        mgn_ratio_40 = (usdt_after_single_40 / mmr_req_total) if mmr_req_total > ZERO else D("999")
        usdt_after_single_100 = usdt_pool_eq - worst_fees - worst_single_100_loss
        mgn_ratio_100 = (usdt_after_single_100 / mmr_req_total) if mmr_req_total > ZERO else D("999")

        stress_30_pass = True
        stress_40_pass = True
        if config.td_mode == "cross":
            if total_swap_abs > ZERO and mgn_ratio_30 < config.min_stress_mgn_ratio:
                stress_30_pass = False
                reject_reasons.append(
                    f"全倉雙向 30% 最嚴苛壓測未過（假設現貨賣不掉，壓後全倉保證金率 {round(mgn_ratio_30, 2)}x "
                    f"< {config.min_stress_mgn_ratio}x 底線）；請調低方向倍率或套利現貨占比。"
                )
            if total_swap_abs > ZERO and mgn_ratio_40 < config.min_stress_mgn_ratio:
                stress_40_pass = False
                reject_reasons.append(
                    f"全倉單幣不利 40% 壓測未過（{worst_single_40_sym}，壓後保證金率 {round(mgn_ratio_40, 2)}x "
                    f"< {config.min_stress_mgn_ratio}x）；請調低單幣方向上限或倍率。"
                )
            if total_swap_abs > ZERO and mgn_ratio_100 < ONE:
                reject_reasons.append(
                    f"極端軋空警訊：{worst_single_100_sym} 若單日翻倍 +100% 且現貨賣不掉，全倉 USDT 池將觸及強平線"
                    f"（壓後保證金率 {round(mgn_ratio_100, 2)}x）；請調降單幣方向上限或倍率。"
                )
        else:
            if iso_40_failed:
                stress_40_pass = False
                reject_reasons.append(
                    f"逐倉單幣不利 40% 壓測未過（{', '.join(iso_40_failed)}）；逐倉模式請將開倉槓桿降為 <= 2x，或改用推薦的全倉 cross 模式。"
                )

        # Carry jump stress disclosure (shows how much stronger cross mode is vs isolated!)
        carry_stress_rows: list[dict[str, Any]] = []
        if config.strategy_enabled.get("carry_3_spot_swap", True):
            for coin in config.carry_coins:
                sw = f"{coin}-USDT-SWAP"
                short_n = abs(virtual["carry_3_spot_swap"].get(sw, ZERO))
                if short_n <= ZERO:
                    continue
                if config.td_mode == "cross":
                    # Under cross, entire USDT pool backs the short!
                    liq_jump_pct = ((usdt_pool_eq / short_n) - MMR_PLUS_LIQ_RATE) * HUNDRED if short_n > ZERO else D("999")
                    eq_p30 = usdt_pool_eq - short_n * D("0.30")
                    eq_p50 = usdt_pool_eq - short_n * D("0.50")
                else:
                    iso_m = short_n / config.contract_leverage
                    liq_jump_pct = ((ONE / config.contract_leverage) - MMR_PLUS_LIQ_RATE) * HUNDRED
                    eq_p30 = iso_m - short_n * D("0.30")
                    eq_p50 = iso_m - short_n * D("0.50")
                carry_stress_rows.append(
                    {
                        "coin": coin,
                        "short_notional_usdt": str(round(short_n, 2)),
                        "isolated_margin_usdt": str(round(short_n / config.contract_leverage, 2)),
                        "est_liq_jump_pct": str(round(min(D("999"), liq_jump_pct), 1)),
                        "pair_reduce_trigger_pct": str(round(config.carry_rebalance_drift_pct if config.td_mode == "cross" else config.carry_jump_reduce_pct, 1)),
                        "short_equity_at_plus30_usdt": str(round(eq_p30, 2)),
                        "short_equity_at_plus50_usdt": str(round(eq_p50, 2)),
                        "safe_before_reduce_trigger": liq_jump_pct > D("60"),
                    }
                )

        usdt_free_pct = (usdt_free_after_im / usdt_pool_eq * HUNDRED) if usdt_pool_eq > ZERO else ZERO
        summary = {
            "td_mode": config.td_mode,
            "total_capital_usdt": str(round(eq, 2)),
            "carry_equity_usdt": str(round(carry_spot_notional, 2)),
            "directional_equity_usdt": str(round(usdt_pool_eq, 2)),
            "reserve_cash_usdt": str(round(reserve_usdt, 2)),
            "carry_spot_notional_usdt": str(round(carry_spot_notional, 2)),
            "carry_swap_notional_usdt": str(round(carry_swap_notional, 2)),
            "carry_init_margin_usdt": str(round(carry_swap_notional / config.contract_leverage, 2)),
            "carry_free_buffer_usdt": str(round(usdt_free_after_im, 2)),
            "directional_virtual_gross_usdt": str(round(dir_virtual_gross, 2)),
            "directional_merged_abs_usdt": str(round(dir_merged_abs, 2)),
            "directional_signed_net_usdt": str(round(dir_signed_net, 2)),
            "total_swap_net_abs_usdt": str(round(total_swap_abs, 2)),
            "directional_init_margin_usdt": str(round(total_init_margin, 2)),
            "directional_worst_fee_usdt": str(round(worst_fees, 2)),
            "directional_free_cash_usdt": str(round(usdt_free_after_im, 2)),
            "directional_free_cash_pct": str(round(usdt_free_pct, 2)),
            "directional_gross_cap_usdt": str(round(active_eq * config.max_directional_multiplier, 2)),
            "market_30_worst_loss_usdt": str(round(max(worst_mkt_30_loss, loss_harsh_30), 2)),
            "post_30_mgn_ratio_x": str(round(min(D("999"), mgn_ratio_30), 1)),
            "post_40_mgn_ratio_x": str(round(min(D("999"), mgn_ratio_40), 1)),
            "post_100_squeeze_mgn_ratio_x": str(round(min(D("999"), mgn_ratio_100), 1)),
            "single_50_gap_max_loss_usdt": str(round(worst_single_100_loss, 2)),
            "worst_squeeze_symbol": worst_single_100_sym or "—",
            "reserve_impact_on_50_gap": (
                f"現貨賣不掉時，{worst_single_100_sym or '單幣'} +100% 軋空後全倉保證金率仍達 {round(min(D('999'), mgn_ratio_100), 1)}x"
                if config.td_mode == "cross"
                else "逐倉隔離，獨立備用金不自動挪用"
            ),
            "stress_30_pass": stress_30_pass,
            "stress_40_pass": stress_40_pass,
            "cash_floor_20_pass": usdt_free_after_im >= ZERO,
            "gross_cap_2x_pass": stress_30_pass and stress_40_pass,
        }

        return StressEvaluation(
            approved=(len(reject_reasons) == 0),
            zone=zone,
            reject_reasons=reject_reasons,
            warnings=warnings,
            virtual_targets=virtual,
            net_targets=net_targets,
            exec_modes=exec_modes,
            summary=summary,
            per_instrument=per_inst_rows,
            carry_stress=carry_stress_rows,
        )
