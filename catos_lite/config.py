"""Single-account, any-capital percentage configuration for CatOS-Lite v3.

Adjudicated by 4.92-year (1,795-day, 2022-01 to 2026-11 incl. 2022 crises & 2023-07-13 XRP +101.7%)
cross-model audit (Codex Astra xhigh + fs_guard):
  - Any capital supported (>= 100 USDT); allocations are strictly percentage-based.
  - Default mode: OKX acctLv=2 single-currency USDT cross-margin (`td_mode="cross"`)
    with Capital Stacking (spot carry + directional 3-core sharing the unified USDT margin pool).
  - Recommended out-of-box preset ("recommended"):
      * carry_spot_pct = 20% (spot BTC/DOGE/LINK + equal SWAP shorts)
      * reserve_pct = 0% (no idle cash silo; USDT cross pool acts as live cushion)
      * directional_multiplier = 3.00x (1x 3-core averages ~0.42x gross; 3.0x deploys ~1.25x avg)
      * single_coin_dir_cap_pct = 25% (caps single-coin squeeze impact, e.g. XRP +101.7%)
      * disaster_daily_loss_pct = 20% (replaces counter-productive -10% Hard flatten lockout)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext
from typing import Any

D = Decimal
ZERO = D("0")
ONE = D("1")
HUNDRED = D("100")

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True

STRATEGY_IDS: tuple[str, ...] = (
    "carry_3_spot_swap",
    "core_tsmom_1d",
    "donchian_ens_9",
    "xsmom_14d_stagger7",
)
DIRECTIONAL_STRATEGY_IDS: tuple[str, ...] = (
    "core_tsmom_1d",
    "donchian_ens_9",
    "xsmom_14d_stagger7",
)

STRATEGY_LABELS: dict[str, str] = {
    "carry_3_spot_swap": "三幣資金費收租 (BTC/DOGE/LINK)",
    "core_tsmom_1d": "BTC 日線多尺度動能 (TSMOM)",
    "donchian_ens_9": "九幣日線唐奇安集成 (Donchian)",
    "xsmom_14d_stagger7": "十幣 14D 七相位跨截面動能",
}

PRESET_PROFILES: dict[str, dict[str, Any]] = {
    "steady": {
        "id": "steady",
        "label": "穩健複利（2.0x 全倉）",
        "summary": "4.92 年 CAGR +22.80% · MDD 22.83% · Sharpe 1.06 · 最低壓測保證金率 75.26x",
        "td_mode": "cross",
        "carry_spot_pct": "10",
        "reserve_pct": "0",
        "directional_multiplier": "2.00",
        "single_coin_dir_cap_pct": "20",
        "contract_leverage": "3",
        "disaster_daily_loss_pct": "20",
    },
    "recommended": {
        "id": "recommended",
        "label": "推薦開箱（3.0x 全倉疊加）",
        "summary": "4.92 年 CAGR +31.80% · MDD 33.66% · Sharpe 1.05 · 最低壓測保證金率 39.03x",
        "td_mode": "cross",
        "carry_spot_pct": "20",
        "reserve_pct": "0",
        "directional_multiplier": "3.00",
        "single_coin_dir_cap_pct": "25",
        "contract_leverage": "3",
        "disaster_daily_loss_pct": "20",
    },
    "aggressive": {
        "id": "aggressive",
        "label": "極限進取（4.0x 全倉紅區）",
        "summary": "4.92 年 CAGR +41.73% · MDD 43.21% · Sharpe 1.04 · 最低壓測保證金率 25.40x",
        "td_mode": "cross",
        "carry_spot_pct": "20",
        "reserve_pct": "0",
        "directional_multiplier": "4.00",
        "single_coin_dir_cap_pct": "35",
        "contract_leverage": "3",
        "disaster_daily_loss_pct": "25",
    },
}


def _d(val: Any) -> Decimal:
    if isinstance(val, Decimal):
        return val
    if isinstance(val, bool):
        raise ValueError("boolean cannot be converted to Decimal")
    return D(str(val))


@dataclass(frozen=True)
class LitePortfolioConfig:
    # Any starting capital (>= 100 USDT); Paper uses this, Demo reads real OKX equity
    total_capital_usdt: Decimal = D("1000")
    preset_id: str = "recommended"

    # Percentage-based allocation (0..100%) — no hardcoded 1,000 U silos!
    carry_spot_pct: Decimal = D("20")       # % of total equity held as BTC/DOGE/LINK spot (+ equal SWAP shorts)
    reserve_pct: Decimal = D("0")           # Optional locked cash reserve % (0% in cross mode so no capital sleeps)
    carry_coins: tuple[str, ...] = ("BTC", "DOGE", "LINK")
    carry_rebalance_drift_pct: Decimal = D("15")  # Rebalance spot <-> USDT when spot drifts > 15% from target
    carry_jump_reduce_pct: Decimal = D("25")      # Isolated fallback paired reduction trigger

    # Margin & separated leverage controls
    acct_lv: int = 2
    td_mode: str = "cross"                  # "cross" (recommended default) | "isolated"
    contract_leverage: Decimal = D("3")     # OKX initial margin leverage setting (separate from strategy multiplier)
    directional_multiplier: Decimal = D("3.00")
    red_zone_multiplier: Decimal = D("3.50")
    max_directional_multiplier: Decimal = D("5.00")
    single_coin_dir_cap_pct: Decimal = D("25")    # Hard cap on merged directional net notional per coin (% of equity)

    pause_new_entries: bool = False

    directional_weights: dict[str, Decimal] = field(
        default_factory=lambda: {
            "core_tsmom_1d": D("0.34"),
            "donchian_ens_9": D("0.33"),
            "xsmom_14d_stagger7": D("0.33"),
        }
    )
    strategy_enabled: dict[str, bool] = field(
        default_factory=lambda: {
            "carry_3_spot_swap": True,
            "core_tsmom_1d": True,
            "donchian_ens_9": True,
            "xsmom_14d_stagger7": True,
        }
    )

    # Disaster guardrail (replaces counter-productive -10% Hard flatten lockout)
    disaster_daily_loss_pct: Decimal = D("20.0")  # Alert + pause new entries on extreme daily drop (no blind market dump)
    min_stress_mgn_ratio: Decimal = D("3.0")      # Post-stress (30% market / 40% coin, spot-illiquid) USDT mgnRatio >= 3x
    rebalance_buffer_pct: Decimal = D("0.12")
    min_trade_usdt: Decimal = D("5")

    @property
    def carry_budget_usdt(self) -> Decimal:
        with localcontext(ACCOUNTING_CTX):
            return round(self.total_capital_usdt * (self.carry_spot_pct / HUNDRED), 2)

    @property
    def reserve_budget_usdt(self) -> Decimal:
        with localcontext(ACCOUNTING_CTX):
            return round(self.total_capital_usdt * (self.reserve_pct / HUNDRED), 2)

    @property
    def directional_budget_usdt(self) -> Decimal:
        with localcontext(ACCOUNTING_CTX):
            return round(max(ZERO, self.total_capital_usdt - self.carry_budget_usdt - self.reserve_budget_usdt), 2)

    def normalized_directional_weights(self) -> dict[str, Decimal]:
        with localcontext(ACCOUNTING_CTX):
            active = {
                sid: max(ZERO, _d(self.directional_weights.get(sid, ZERO)))
                for sid in DIRECTIONAL_STRATEGY_IDS
                if self.strategy_enabled.get(sid, True)
            }
            total = sum(active.values(), ZERO)
            if total <= ZERO:
                return {sid: ZERO for sid in DIRECTIONAL_STRATEGY_IDS}
            return {sid: (active.get(sid, ZERO) / total) for sid in DIRECTIONAL_STRATEGY_IDS}

    def validate(self) -> list[str]:
        errors: list[str] = []
        with localcontext(ACCOUNTING_CTX):
            if self.total_capital_usdt < D("100"):
                errors.append("起始本金不得低於 100 USDT。")
            if self.carry_spot_pct < ZERO or self.carry_spot_pct > D("50"):
                errors.append("套利現貨目標占比須介於 0% 至 50% 之間（須留足夠 USDT 在全倉池扛壓）。")
            if self.reserve_pct < ZERO or self.reserve_pct > D("50"):
                errors.append("獨立備用金占比須介於 0% 至 50% 之間（全倉建議 0%，讓 USDT 成為活防爆池）。")
            if self.carry_spot_pct + self.reserve_pct > D("70"):
                errors.append("套利現貨占比與獨立備用金合計不得超過 70%，須至少保留 30% USDT 作為全倉保證金池。")
            if self.td_mode not in ("cross", "isolated"):
                errors.append("保證金模式僅支援 cross（全倉，推薦）或 isolated（逐倉）。")
            if self.acct_lv != 2:
                errors.append("單帳戶模式須為 OKX acctLv=2（單幣種保證金，支援任意金額零門檻）。")
            if self.contract_leverage < ONE or self.contract_leverage > D("5"):
                errors.append("交易所開倉槓桿須介於 1x 至 5x 之間（全倉推薦 3x，逐倉推薦 2x）。")
            if self.directional_multiplier < ZERO or self.directional_multiplier > self.max_directional_multiplier:
                errors.append(
                    f"策略方向倍率須介於 0.00x 至 {self.max_directional_multiplier}x 之間。"
                )
            if self.single_coin_dir_cap_pct < D("5") or self.single_coin_dir_cap_pct > D("50"):
                errors.append("單幣方向淨名目上限須介於 5% 至 50% 之間（推薦 25% 防單幣翻倍軋空）。")
            if self.disaster_daily_loss_pct < D("10") or self.disaster_daily_loss_pct > D("40"):
                errors.append("極端日損停新增防線須介於 10% 至 40%（推薦 20%，避免 -10% 過早割肉）。")
        return errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_capital_usdt": str(round(self.total_capital_usdt, 2)),
            "preset_id": self.preset_id,
            "carry_spot_pct": str(round(self.carry_spot_pct, 2)),
            "reserve_pct": str(round(self.reserve_pct, 2)),
            "usdt_pool_pct": str(round(HUNDRED - self.carry_spot_pct - self.reserve_pct, 2)),
            "carry_budget_usdt": str(self.carry_budget_usdt),
            "directional_budget_usdt": str(self.directional_budget_usdt),
            "reserve_budget_usdt": str(self.reserve_budget_usdt),
            "carry_coins": list(self.carry_coins),
            "carry_rebalance_drift_pct": str(self.carry_rebalance_drift_pct),
            "carry_jump_reduce_pct": str(self.carry_jump_reduce_pct),
            "acct_lv": int(self.acct_lv),
            "td_mode": self.td_mode,
            "contract_leverage": str(self.contract_leverage),
            "directional_multiplier": str(self.directional_multiplier),
            "red_zone_multiplier": str(self.red_zone_multiplier),
            "max_directional_multiplier": str(self.max_directional_multiplier),
            "single_coin_dir_cap_pct": str(round(self.single_coin_dir_cap_pct, 2)),
            "pause_new_entries": bool(self.pause_new_entries),
            "directional_weights": {k: str(v) for k, v in self.directional_weights.items()},
            "strategy_enabled": {k: bool(v) for k, v in self.strategy_enabled.items()},
            "disaster_daily_loss_pct": str(self.disaster_daily_loss_pct),
            "min_stress_mgn_ratio": str(self.min_stress_mgn_ratio),
            "rebalance_buffer_pct": str(self.rebalance_buffer_pct),
            "min_trade_usdt": str(self.min_trade_usdt),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], base: LitePortfolioConfig | None = None) -> LitePortfolioConfig:
        ref = base or cls()
        merged = dict(raw)
        # If caller selects a preset_id, apply preset defaults first (explicit overrides in raw still win)
        pid = merged.get("preset_id")
        if isinstance(pid, str) and pid in PRESET_PROFILES and pid != ref.preset_id:
            preset_vals = PRESET_PROFILES[pid]
            for k in (
                "td_mode",
                "carry_spot_pct",
                "reserve_pct",
                "directional_multiplier",
                "single_coin_dir_cap_pct",
                "contract_leverage",
                "disaster_daily_loss_pct",
            ):
                merged.setdefault(k, preset_vals[k])

        dw = dict(ref.directional_weights)
        if isinstance(merged.get("directional_weights"), dict):
            for sid in DIRECTIONAL_STRATEGY_IDS:
                if sid in merged["directional_weights"]:
                    dw[sid] = _d(merged["directional_weights"][sid])
        se = dict(ref.strategy_enabled)
        if isinstance(merged.get("strategy_enabled"), dict):
            for sid in STRATEGY_IDS:
                if sid in merged["strategy_enabled"]:
                    se[sid] = bool(merged["strategy_enabled"][sid])
        coins = (
            tuple(merged["carry_coins"])
            if isinstance(merged.get("carry_coins"), list) and merged["carry_coins"]
            else ref.carry_coins
        )
        return cls(
            total_capital_usdt=_d(merged.get("total_capital_usdt", ref.total_capital_usdt)),
            preset_id=str(merged.get("preset_id", ref.preset_id)),
            carry_spot_pct=_d(merged.get("carry_spot_pct", ref.carry_spot_pct)),
            reserve_pct=_d(merged.get("reserve_pct", ref.reserve_pct)),
            carry_coins=coins,
            carry_rebalance_drift_pct=_d(merged.get("carry_rebalance_drift_pct", ref.carry_rebalance_drift_pct)),
            carry_jump_reduce_pct=_d(merged.get("carry_jump_reduce_pct", ref.carry_jump_reduce_pct)),
            acct_lv=int(merged.get("acct_lv", ref.acct_lv)),
            td_mode=str(merged.get("td_mode", ref.td_mode)),
            contract_leverage=_d(merged.get("contract_leverage", ref.contract_leverage)),
            directional_multiplier=_d(merged.get("directional_multiplier", ref.directional_multiplier)),
            red_zone_multiplier=ref.red_zone_multiplier,
            max_directional_multiplier=ref.max_directional_multiplier,
            single_coin_dir_cap_pct=_d(merged.get("single_coin_dir_cap_pct", ref.single_coin_dir_cap_pct)),
            pause_new_entries=bool(merged.get("pause_new_entries", ref.pause_new_entries)),
            directional_weights=dw,
            strategy_enabled=se,
            disaster_daily_loss_pct=_d(merged.get("disaster_daily_loss_pct", ref.disaster_daily_loss_pct)),
            min_stress_mgn_ratio=ref.min_stress_mgn_ratio,
            rebalance_buffer_pct=_d(merged.get("rebalance_buffer_pct", ref.rebalance_buffer_pct)),
            min_trade_usdt=_d(merged.get("min_trade_usdt", ref.min_trade_usdt)),
        )
