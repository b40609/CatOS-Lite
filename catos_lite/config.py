"""Single-account three-pool configuration for CatOS Lite v2 (Astra Stage 2 adjudicated).

Defaults for 1,000 USDT starting capital on a single OKX account (acctLv=2, isolated):
  - Carry pool:       400 USDT (240 spot + 120 2x isolated short margin + 40 buffer)
  - Directional pool: 450 USDT (3-core single-writer + virtual sub-ledger)
  - Reserve buffer:   150 USDT (strictly locked; never auto-transferred or tapped)
  - Contract leverage:       2x (separate control from directional multiplier)
  - Directional multiplier:  1.25x default, 0.00x-2.00x (step 0.05x), red zone >= 1.50x
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext
from typing import Any

D = Decimal
ZERO = D("0")
ONE = D("1")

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


def _d(val: Any) -> Decimal:
    if isinstance(val, Decimal):
        return val
    if isinstance(val, bool):
        raise ValueError("boolean cannot be converted to Decimal")
    return D(str(val))


@dataclass(frozen=True)
class LitePortfolioConfig:
    total_capital_usdt: Decimal = D("1000")
    carry_budget_usdt: Decimal = D("400")
    directional_budget_usdt: Decimal = D("450")
    reserve_budget_usdt: Decimal = D("150")

    # Carry 400 U breakdown: 60% spot (240) + 30% 2x short margin (120) + 10% buffer (40)
    carry_spot_ratio: Decimal = D("0.60")
    carry_margin_ratio: Decimal = D("0.30")
    carry_buffer_ratio: Decimal = D("0.10")
    carry_coins: tuple[str, ...] = ("BTC", "DOGE", "LINK")
    carry_jump_reduce_pct: Decimal = D("25")  # Pair-reduce carry legs before +45-50% short liq

    # Explicitly separated leverage controls (per Astra Stage 2)
    contract_leverage: Decimal = D("2")
    directional_multiplier: Decimal = D("1.25")
    red_zone_multiplier: Decimal = D("1.50")
    max_directional_multiplier: Decimal = D("2.00")

    # Separate from 0x multiplier: pause_new_entries blocks new risk without zeroing existing targets
    pause_new_entries: bool = False

    # Single-account mode constants
    acct_lv: int = 2
    td_mode: str = "isolated"

    # Normalized directional 3-core weights (normalized against directional pool 1x notional)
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

    # Hard risk floors (Astra Stage 2 non-bypassable guards)
    min_directional_free_cash_ratio: Decimal = D("0.20")
    max_directional_gross_ratio: Decimal = D("2.00")
    soft_daily_loss_pct: Decimal = D("5.0")
    hard_daily_loss_pct: Decimal = D("10.0")
    rebalance_buffer_pct: Decimal = D("0.12")
    min_trade_usdt: Decimal = D("5")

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
        """Return list of human-readable Chinese validation errors (empty if valid)."""
        errors: list[str] = []
        with localcontext(ACCOUNTING_CTX):
            if self.total_capital_usdt < D("100"):
                errors.append("總資金不得低於 100 USDT。")
            if self.carry_budget_usdt < ZERO or self.directional_budget_usdt < ZERO or self.reserve_budget_usdt < ZERO:
                errors.append("套利池、方向池與備用緩衝均不得小於 0。")
            pool_sum = self.carry_budget_usdt + self.directional_budget_usdt + self.reserve_budget_usdt
            if pool_sum > self.total_capital_usdt:
                errors.append(
                    f"三池預算加總（{round(pool_sum, 2)} U）超過總資金（{round(self.total_capital_usdt, 2)} U）。"
                )
            if self.contract_leverage < ONE or self.contract_leverage > D("5"):
                errors.append("交易所合約槓桿須介於 1x 至 5x 之間（Phase 1 建議 2x）。")
            if self.directional_multiplier < ZERO or self.directional_multiplier > self.max_directional_multiplier:
                errors.append(
                    f"策略方向倍率須介於 0.00x 至 {self.max_directional_multiplier}x 之間。"
                )
            if self.td_mode != "isolated":
                errors.append("共用 USDT 單帳戶首期強制採用 isolated 逐倉模式以隔離套利與方向風險。")
            if self.acct_lv != 2:
                errors.append("單帳戶起步強制核對 OKX acctLv=2（單幣種保證金，零資金門檻）。")
            if self.carry_jump_reduce_pct < D("10") or self.carry_jump_reduce_pct > D("35"):
                errors.append("套利跳漲成對縮倉觸發門檻須設在 +10% 至 +35%（防 2x 逐倉空單強平）。")
            if self.carry_spot_ratio + self.carry_margin_ratio + self.carry_buffer_ratio != ONE:
                errors.append("套利池現貨、保證金與緩衝比例總和必須等於 100%。")
        return errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_capital_usdt": str(round(self.total_capital_usdt, 2)),
            "carry_budget_usdt": str(round(self.carry_budget_usdt, 2)),
            "directional_budget_usdt": str(round(self.directional_budget_usdt, 2)),
            "reserve_budget_usdt": str(round(self.reserve_budget_usdt, 2)),
            "carry_spot_ratio": str(self.carry_spot_ratio),
            "carry_margin_ratio": str(self.carry_margin_ratio),
            "carry_buffer_ratio": str(self.carry_buffer_ratio),
            "carry_coins": list(self.carry_coins),
            "carry_jump_reduce_pct": str(self.carry_jump_reduce_pct),
            "contract_leverage": str(self.contract_leverage),
            "directional_multiplier": str(self.directional_multiplier),
            "red_zone_multiplier": str(self.red_zone_multiplier),
            "max_directional_multiplier": str(self.max_directional_multiplier),
            "pause_new_entries": bool(self.pause_new_entries),
            "acct_lv": int(self.acct_lv),
            "td_mode": self.td_mode,
            "directional_weights": {k: str(v) for k, v in self.directional_weights.items()},
            "strategy_enabled": {k: bool(v) for k, v in self.strategy_enabled.items()},
            "min_directional_free_cash_ratio": str(self.min_directional_free_cash_ratio),
            "max_directional_gross_ratio": str(self.max_directional_gross_ratio),
            "soft_daily_loss_pct": str(self.soft_daily_loss_pct),
            "hard_daily_loss_pct": str(self.hard_daily_loss_pct),
            "rebalance_buffer_pct": str(self.rebalance_buffer_pct),
            "min_trade_usdt": str(self.min_trade_usdt),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], base: LitePortfolioConfig | None = None) -> LitePortfolioConfig:
        ref = base or cls()
        dw = dict(ref.directional_weights)
        if isinstance(raw.get("directional_weights"), dict):
            for sid in DIRECTIONAL_STRATEGY_IDS:
                if sid in raw["directional_weights"]:
                    dw[sid] = _d(raw["directional_weights"][sid])
        se = dict(ref.strategy_enabled)
        if isinstance(raw.get("strategy_enabled"), dict):
            for sid in STRATEGY_IDS:
                if sid in raw["strategy_enabled"]:
                    se[sid] = bool(raw["strategy_enabled"][sid])
        coins = tuple(raw["carry_coins"]) if isinstance(raw.get("carry_coins"), list) and raw["carry_coins"] else ref.carry_coins
        return cls(
            total_capital_usdt=_d(raw.get("total_capital_usdt", ref.total_capital_usdt)),
            carry_budget_usdt=_d(raw.get("carry_budget_usdt", ref.carry_budget_usdt)),
            directional_budget_usdt=_d(raw.get("directional_budget_usdt", ref.directional_budget_usdt)),
            reserve_budget_usdt=_d(raw.get("reserve_budget_usdt", ref.reserve_budget_usdt)),
            carry_spot_ratio=_d(raw.get("carry_spot_ratio", ref.carry_spot_ratio)),
            carry_margin_ratio=_d(raw.get("carry_margin_ratio", ref.carry_margin_ratio)),
            carry_buffer_ratio=_d(raw.get("carry_buffer_ratio", ref.carry_buffer_ratio)),
            carry_coins=coins,
            carry_jump_reduce_pct=_d(raw.get("carry_jump_reduce_pct", ref.carry_jump_reduce_pct)),
            contract_leverage=_d(raw.get("contract_leverage", ref.contract_leverage)),
            directional_multiplier=_d(raw.get("directional_multiplier", ref.directional_multiplier)),
            red_zone_multiplier=ref.red_zone_multiplier,
            max_directional_multiplier=ref.max_directional_multiplier,
            pause_new_entries=bool(raw.get("pause_new_entries", ref.pause_new_entries)),
            acct_lv=int(raw.get("acct_lv", ref.acct_lv)),
            td_mode=str(raw.get("td_mode", ref.td_mode)),
            directional_weights=dw,
            strategy_enabled=se,
            min_directional_free_cash_ratio=ref.min_directional_free_cash_ratio,
            max_directional_gross_ratio=ref.max_directional_gross_ratio,
            soft_daily_loss_pct=_d(raw.get("soft_daily_loss_pct", ref.soft_daily_loss_pct)),
            hard_daily_loss_pct=_d(raw.get("hard_daily_loss_pct", ref.hard_daily_loss_pct)),
            rebalance_buffer_pct=_d(raw.get("rebalance_buffer_pct", ref.rebalance_buffer_pct)),
            min_trade_usdt=_d(raw.get("min_trade_usdt", ref.min_trade_usdt)),
        )
