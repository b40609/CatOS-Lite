"""Pre-save preview & hard pre-trade risk / stress-test engine for CatOS Lite v2.

Implements every Astra Stage 2 numerical guardrail using pure Decimal arithmetic:
  1. Single-account 3-pool isolation (400 carry / 450 directional / 150 locked reserve).
  2. Directional free cash floor >= 20% of directional equity (incl. worst-case fee & margin).
  3. Merged directional absolute notional <= 2.0x directional equity.
  4. Hard stress tests on new directional risk:
       - Whole-market +/-30% move
       - Single-coin adverse 40% move
       Rejects new risk if post-stress isolated position equity < 3 x (MMR + liquidation fee).
  5. Explicit disclosure (not assuming stop fills) of single-coin 50% gap loss and
     carry 2x isolated short jump stress (+30% / +50%) + paired reduction trigger.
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

# Conservative OKX Tier-1 USDT-SWAP maintenance margin & liquidation fee assumptions
MAINTENANCE_MARGIN_RATE = D("0.005")  # 0.5% MMR
LIQUIDATION_FEE_RATE = D("0.005")     # 0.5% liquidation penalty
WORST_ENTRY_FEE_RATE = D("0.0005")    # 5 bps taker fee worst case
STRESS_SAFETY_MULTIPLE = D("3")       # Post-stress equity must be >= 3x (MMR + liq fee)


@dataclass(frozen=True)
class StressEvaluation:
    approved: bool
    zone: str  # "zero" | "safe" | "red"
    reject_reasons: list[str]
    warnings: list[str]
    virtual_targets: dict[str, dict[str, Decimal]]  # strategy_id -> {inst_id: target_notional_usdt}
    net_targets: dict[str, Decimal]                  # inst_id -> net_notional_usdt
    exec_modes: dict[str, str]                       # inst_id -> "TAKER" | "MAKER_CHASE"
    summary: dict[str, Any]
    per_instrument: list[dict[str, Any]]
    carry_stress: list[dict[str, Any]]


def compute_virtual_and_net_targets(
    config: LitePortfolioConfig,
    market: dict[str, Any],
    *,
    carry_equity_usdt: Decimal | None = None,
    directional_equity_usdt: Decimal | None = None,
    prev_xsmom_tranches: list[dict[str, Decimal]] | None = None,
) -> tuple[
    dict[str, dict[str, Decimal]],
    dict[str, Decimal],
    dict[str, str],
    list[dict[str, Decimal]],
]:
    """Compute per-strategy virtual targets and single-writer net instrument targets."""
    with localcontext(ACCOUNTING_CTX):
        carry_eq = carry_equity_usdt if carry_equity_usdt is not None else config.carry_budget_usdt
        dir_eq = directional_equity_usdt if directional_equity_usdt is not None else config.directional_budget_usdt

        virtual: dict[str, dict[str, Decimal]] = {sid: {} for sid in STRATEGY_IDS}
        exec_modes: dict[str, str] = {}

        # 1. Carry leg: 400 U -> 240 U spot + 120 U 2x isolated short margin + 40 U buffer
        # So per-leg utilization of carry_eq = carry_spot_ratio (0.60)
        if config.strategy_enabled.get("carry_3_spot_swap", True) and carry_eq > ZERO:
            carry_allocs = compute_spot_swap_carry_3(
                equity_usdt=carry_eq,
                funding_30d_pct_by_coin=market.get("funding_30d_pct", {}),
                coins=config.carry_coins,
                per_leg_utilization=config.carry_spot_ratio,
            )
            for a in carry_allocs:
                if a.target_notional_usdt != ZERO:
                    virtual["carry_3_spot_swap"][a.inst_id] = a.target_notional_usdt
                    exec_modes[a.inst_id] = a.exec_mode

        # 2. Directional 3-core: weights normalized to 1x directional pool, then scaled by directional_multiplier
        norm_w = config.normalized_directional_weights()
        mult = config.directional_multiplier
        new_tranches = list(prev_xsmom_tranches or [])

        if dir_eq > ZERO and mult > ZERO:
            # First compute unscaled 1x base targets per enabled directional core
            raw_dir: dict[str, list[TargetAllocation]] = {sid: [] for sid in DIRECTIONAL_STRATEGY_IDS}
            if norm_w.get("core_tsmom_1d", ZERO) > ZERO and "BTC-USDT-SWAP" in market.get("daily_closes", {}):
                raw_dir["core_tsmom_1d"] = compute_core_tsmom_1d(
                    market["daily_closes"]["BTC-USDT-SWAP"],
                    equity_usdt=dir_eq * norm_w["core_tsmom_1d"],
                )
            if norm_w.get("donchian_ens_9", ZERO) > ZERO and market.get("daily_bars"):
                raw_dir["donchian_ens_9"] = compute_donchian_ensemble_9(
                    market["daily_bars"],
                    equity_usdt=dir_eq * norm_w["donchian_ens_9"],
                    coins=TREND_9_SWAPS,
                )
            if norm_w.get("xsmom_14d_stagger7", ZERO) > ZERO and market.get("daily_closes"):
                xs_allocs, new_tranches = compute_xsmom_14d_stagger7(
                    market["daily_closes"],
                    equity_usdt=dir_eq * norm_w["xsmom_14d_stagger7"],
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

        # 3. Single-writer net targets per instrument
        net_targets: dict[str, Decimal] = {}
        for sid in STRATEGY_IDS:
            for inst_id, notional in virtual[sid].items():
                net_targets[inst_id] = net_targets.get(inst_id, ZERO) + notional
        net_targets = {k: round(v, 2) for k, v in net_targets.items() if abs(v) >= D("0.01")}

        return virtual, net_targets, exec_modes, new_tranches


def evaluate_config_and_stress(
    config: LitePortfolioConfig,
    market: dict[str, Any],
    *,
    carry_equity_usdt: Decimal | None = None,
    directional_equity_usdt: Decimal | None = None,
    reserve_cash_usdt: Decimal | None = None,
    prev_xsmom_tranches: list[dict[str, Decimal]] | None = None,
    forced_virtual_targets: dict[str, dict[str, Decimal]] | None = None,
) -> StressEvaluation:
    """Evaluate portfolio config + virtual/net targets against every Astra Stage 2 hard guardrail."""
    with localcontext(ACCOUNTING_CTX):
        reject_reasons = list(config.validate())
        warnings: list[str] = []

        carry_eq = carry_equity_usdt if carry_equity_usdt is not None else config.carry_budget_usdt
        dir_eq = directional_equity_usdt if directional_equity_usdt is not None else config.directional_budget_usdt
        res_cash = reserve_cash_usdt if reserve_cash_usdt is not None else config.reserve_budget_usdt

        if forced_virtual_targets is not None:
            virtual = {sid: dict(forced_virtual_targets.get(sid, {})) for sid in STRATEGY_IDS}
            net_targets: dict[str, Decimal] = {}
            exec_modes: dict[str, str] = {}
            for sid in STRATEGY_IDS:
                for inst_id, val in virtual[sid].items():
                    net_targets[inst_id] = net_targets.get(inst_id, ZERO) + val
                    exec_modes[inst_id] = "MAKER_CHASE" if sid in ("carry_3_spot_swap", "xsmom_14d_stagger7") else "TAKER"
            net_targets = {k: round(v, 2) for k, v in net_targets.items() if abs(v) >= D("0.01")}
        else:
            virtual, net_targets, exec_modes, _ = compute_virtual_and_net_targets(
                config,
                market,
                carry_equity_usdt=carry_eq,
                directional_equity_usdt=dir_eq,
                prev_xsmom_tranches=prev_xsmom_tranches,
            )

        # Zone classification
        if config.directional_multiplier == ZERO:
            zone = "zero"
        elif config.directional_multiplier >= config.red_zone_multiplier:
            zone = "red"
            warnings.append(
                f"方向倍率 {config.directional_multiplier}x 已進入紅區（>= {config.red_zone_multiplier}x）："
                "此設定僅限 Demo 工程壓測，無三核聯合實盤核准。"
            )
        else:
            zone = "safe"

        if config.pause_new_entries:
            warnings.append("目前已開啟「暫停新增」：僅放行減倉與退出，所有加倉／新開倉會被攔截。")

        # Aggregate directional metrics (virtual layer AND merged net layer)
        dir_virtual_gross = ZERO
        dir_net_by_inst: dict[str, Decimal] = {}
        for sid in DIRECTIONAL_STRATEGY_IDS:
            for inst_id, n in virtual[sid].items():
                dir_virtual_gross += abs(n)
                dir_net_by_inst[inst_id] = dir_net_by_inst.get(inst_id, ZERO) + n

        dir_merged_abs_notional = sum((abs(v) for v in dir_net_by_inst.values()), ZERO)
        dir_signed_net = sum(dir_net_by_inst.values(), ZERO)

        # Carry metrics
        carry_spot_notional = sum((abs(v) for k, v in virtual["carry_3_spot_swap"].items() if not k.endswith("-SWAP")), ZERO)
        carry_swap_notional = sum((abs(v) for k, v in virtual["carry_3_spot_swap"].items() if k.endswith("-SWAP")), ZERO)
        carry_init_margin = (carry_swap_notional / config.contract_leverage) if config.contract_leverage > ZERO else ZERO
        carry_fee_reserve = (carry_spot_notional + carry_swap_notional) * WORST_ENTRY_FEE_RATE
        carry_free_buffer = carry_eq - carry_spot_notional - carry_init_margin - carry_fee_reserve

        if carry_free_buffer < ZERO and config.strategy_enabled.get("carry_3_spot_swap", True):
            reject_reasons.append(
                f"套利池資金不足：現貨 {round(carry_spot_notional, 2)} U + 空單保證金 {round(carry_init_margin, 2)} U "
                f"+ 預估費用 {round(carry_fee_reserve, 2)} U 超過套利池 {round(carry_eq, 2)} U（缺口 {round(-carry_free_buffer, 2)} U）。"
            )

        # Directional margin, worst-case fees & 20% free cash floor (Guardrail 1 & 2)
        dir_init_margin = (dir_merged_abs_notional / config.contract_leverage) if config.contract_leverage > ZERO else ZERO
        dir_worst_fee = dir_merged_abs_notional * WORST_ENTRY_FEE_RATE
        dir_free_cash = dir_eq - dir_init_margin - dir_worst_fee
        dir_free_cash_ratio = (dir_free_cash / dir_eq) if dir_eq > ZERO else ZERO
        dir_gross_cap_usdt = dir_eq * config.max_directional_gross_ratio

        if dir_eq > ZERO and dir_merged_abs_notional > dir_gross_cap_usdt:
            reject_reasons.append(
                f"方向合併總絕對名目 {round(dir_merged_abs_notional, 2)} U 超過硬上限 "
                f"{round(dir_gross_cap_usdt, 2)} U（方向權益 {config.max_directional_gross_ratio} 倍）。"
            )
        if dir_eq > ZERO and dir_merged_abs_notional > ZERO and dir_free_cash_ratio < config.min_directional_free_cash_ratio:
            min_need = dir_eq * config.min_directional_free_cash_ratio
            reject_reasons.append(
                f"方向池剩餘可用現金 {round(dir_free_cash, 2)} U（{round(dir_free_cash_ratio * HUNDRED, 1)}%）"
                f"低於 20% 硬底線（至少需 {round(min_need, 2)} U）；請調低方向倍率或提高方向池配額。"
            )

        # Guardrail 3: Hard stress tests on every isolated directional SWAP position
        #   - Whole-market +/-30% simultaneous shock
        #   - Single-coin adverse 40% move
        #   Threshold: post-stress isolated equity >= 3 * (MMR + liq_fee) * notional
        #   Also disclose single-coin 50% gap loss explicitly.
        per_inst_rows: list[dict[str, Any]] = []
        stress_40_failed_syms: list[str] = []
        stress_30_failed_syms: list[str] = []
        max_single_50_loss = ZERO
        market_30_up_loss = ZERO
        market_30_down_loss = ZERO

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
                iso_margin = notional / config.contract_leverage
                req_post_eq = notional * (MAINTENANCE_MARGIN_RATE + LIQUIDATION_FEE_RATE) * STRESS_SAFETY_MULTIPLE
                # Adverse 30% & 40% & 50% on this isolated position
                eq_after_30 = iso_margin - notional * D("0.30")
                eq_after_40 = iso_margin - notional * D("0.40")
                eq_after_50 = iso_margin - notional * D("0.50")

                if net_v > ZERO:
                    market_30_down_loss += notional * D("0.30")
                else:
                    market_30_up_loss += notional * D("0.30")

                single_50_loss = min(iso_margin, notional * D("0.50"))
                if single_50_loss > max_single_50_loss:
                    max_single_50_loss = single_50_loss

                # Only apply directional hard stress check to instruments with directional exposure
                is_dir_inst = abs(dir_v) > ZERO
                pass_30 = eq_after_30 >= req_post_eq
                pass_40 = eq_after_40 >= req_post_eq
                if is_dir_inst and not pass_30:
                    stress_30_failed_syms.append(inst_id)
                if is_dir_inst and not pass_40:
                    stress_40_failed_syms.append(inst_id)

                row.update(
                    {
                        "isolated_margin_usdt": str(round(iso_margin, 2)),
                        "required_stress_floor_usdt": str(round(req_post_eq, 2)),
                        "post_30_equity_usdt": str(round(eq_after_30, 2)),
                        "post_40_equity_usdt": str(round(eq_after_40, 2)),
                        "post_50_equity_usdt": str(round(eq_after_50, 2)),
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

        if stress_30_failed_syms:
            reject_reasons.append(
                f"全市場 30% 同向硬壓測未過（壓後逐倉權益 < 3 倍維持保證金＋清算費）：{', '.join(stress_30_failed_syms)}。"
                "請將交易所合約槓桿降為 <= 2x。"
            )
        if stress_40_failed_syms:
            reject_reasons.append(
                f"單幣不利 40% 硬壓測未過（壓後逐倉權益 < 3 倍維持保證金＋清算費）：{', '.join(stress_40_failed_syms)}。"
                "請將交易所合約槓桿降為 <= 2x（2x 逐倉抗 40% 單幣衝擊仍留 10% 權益 >= 3% 安全底線）。"
            )

        # Carry 2x isolated short jump stress disclosure (+30% and +50%)
        carry_stress_rows: list[dict[str, Any]] = []
        if config.strategy_enabled.get("carry_3_spot_swap", True):
            for coin in config.carry_coins:
                sw = f"{coin}-USDT-SWAP"
                short_n = abs(virtual["carry_3_spot_swap"].get(sw, ZERO))
                if short_n <= ZERO:
                    continue
                iso_m = short_n / config.contract_leverage
                liq_jump_pct = ((ONE / config.contract_leverage) - MAINTENANCE_MARGIN_RATE - LIQUIDATION_FEE_RATE) * HUNDRED
                eq_jump_30 = iso_m - short_n * D("0.30")
                eq_jump_50 = iso_m - short_n * D("0.50")
                carry_stress_rows.append(
                    {
                        "coin": coin,
                        "short_notional_usdt": str(round(short_n, 2)),
                        "isolated_margin_usdt": str(round(iso_m, 2)),
                        "est_liq_jump_pct": str(round(liq_jump_pct, 1)),
                        "pair_reduce_trigger_pct": str(round(config.carry_jump_reduce_pct, 1)),
                        "short_equity_at_plus30_usdt": str(round(eq_jump_30, 2)),
                        "short_equity_at_plus50_usdt": str(round(eq_jump_50, 2)),
                        "safe_before_reduce_trigger": config.carry_jump_reduce_pct < liq_jump_pct - D("10"),
                    }
                )
                if config.carry_jump_reduce_pct >= liq_jump_pct - D("10"):
                    reject_reasons.append(
                        f"{coin} 套利 2x 逐倉空單預估漲 +{round(liq_jump_pct, 1)}% 即觸及強平，"
                        f"成對縮倉門檻 +{config.carry_jump_reduce_pct}% 過高，請調低合約槓桿或縮倉門檻。"
                    )

        worst_mkt_30 = max(market_30_up_loss, market_30_down_loss)
        summary = {
            "total_capital_usdt": str(round(config.total_capital_usdt, 2)),
            "carry_equity_usdt": str(round(carry_eq, 2)),
            "directional_equity_usdt": str(round(dir_eq, 2)),
            "reserve_cash_usdt": str(round(res_cash, 2)),
            "carry_spot_notional_usdt": str(round(carry_spot_notional, 2)),
            "carry_swap_notional_usdt": str(round(carry_swap_notional, 2)),
            "carry_init_margin_usdt": str(round(carry_init_margin, 2)),
            "carry_free_buffer_usdt": str(round(carry_free_buffer, 2)),
            "directional_virtual_gross_usdt": str(round(dir_virtual_gross, 2)),
            "directional_merged_abs_usdt": str(round(dir_merged_abs_notional, 2)),
            "directional_signed_net_usdt": str(round(dir_signed_net, 2)),
            "directional_init_margin_usdt": str(round(dir_init_margin, 2)),
            "directional_worst_fee_usdt": str(round(dir_worst_fee, 2)),
            "directional_free_cash_usdt": str(round(dir_free_cash, 2)),
            "directional_free_cash_pct": str(round(dir_free_cash_ratio * HUNDRED, 2)),
            "directional_gross_cap_usdt": str(round(dir_gross_cap_usdt, 2)),
            "market_30_worst_loss_usdt": str(round(worst_mkt_30, 2)),
            "single_50_gap_max_loss_usdt": str(round(max_single_50_loss, 2)),
            "reserve_impact_on_50_gap": "0.00（逐倉隔離，150 U 備用金不自動挪用）",
            "stress_30_pass": len(stress_30_failed_syms) == 0,
            "stress_40_pass": len(stress_40_failed_syms) == 0,
            "cash_floor_20_pass": (dir_eq <= ZERO or dir_merged_abs_notional == ZERO or dir_free_cash_ratio >= config.min_directional_free_cash_ratio),
            "gross_cap_2x_pass": (dir_eq <= ZERO or dir_merged_abs_notional <= dir_gross_cap_usdt),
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
