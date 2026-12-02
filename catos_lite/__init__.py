"""CatOS Lite — standalone execution engine & 5-page local terminal (independent from full CatOS Pro)."""

from .broker import (
    CATOS_ORDER_TAG,
    AccountSnapshot,
    BBO,
    BrokerAdapter,
    OrderResult,
    PaperBroker,
    assert_mode_authorized,
    make_cl_ord_id,
)
from .config import DIRECTIONAL_STRATEGY_IDS, STRATEGY_IDS, STRATEGY_LABELS, LitePortfolioConfig
from .ledger import LitePaperEngine, MarketSeriesStore
from .reconciler import PlannedOrder, ReconcileConfig, ReconcileOutcome, RiskState, reconcile_targets
from .risk import StressEvaluation, compute_virtual_and_net_targets, evaluate_config_and_stress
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

__all__ = [
    "ALL_10_SWAPS",
    "AccountSnapshot",
    "BBO",
    "BrokerAdapter",
    "CARRY_3_COINS",
    "CATOS_ORDER_TAG",
    "DIRECTIONAL_STRATEGY_IDS",
    "DailyBar",
    "LitePaperEngine",
    "LitePortfolioConfig",
    "MarketSeriesStore",
    "OrderResult",
    "PaperBroker",
    "PlannedOrder",
    "ReconcileConfig",
    "ReconcileOutcome",
    "RiskState",
    "STRATEGY_IDS",
    "STRATEGY_LABELS",
    "StressEvaluation",
    "TREND_9_SWAPS",
    "TargetAllocation",
    "assert_mode_authorized",
    "compute_core_tsmom_1d",
    "compute_donchian_ensemble_9",
    "compute_spot_swap_carry_3",
    "compute_virtual_and_net_targets",
    "compute_xsmom_14d_stagger7",
    "evaluate_config_and_stress",
    "make_cl_ord_id",
    "reconcile_targets",
]
