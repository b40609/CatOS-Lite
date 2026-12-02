"""Pure-Decimal Parameter Optimization with 70/30 IS/OOS Split & 3x3 Plateau Guard.

Follows Astra Stage 2 adjudication:
  - Uses the exact same pure-Decimal backtest engine & cost rules as live/paper.
  - Enforces temporal 70% In-Sample / 30% Out-of-Sample split (never peeks future).
  - Computes 3x3 neighborhood plateau mean Sharpe to reject fragile single-point spikes.
  - Outputs ONLY a proposed configuration draft (`draft_patch`) that must still pass
    the spot-illiquid cross-margin stress gate and explicit operator confirmation.
"""

from __future__ import annotations

from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext
from typing import Any

from .backtest_lite import run_fixed_param_backtest
from .config import STRATEGY_LABELS
from .ledger import MarketSeriesStore

D = Decimal
ZERO = D("0")

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True


def _grid_spec(strategy_id: str) -> tuple[str, list[Any], str, list[Decimal]]:
    """Return (x_param_name, x_values, y_param_name, y_values) for 2D plateau surface."""
    if strategy_id == "xsmom_14d_stagger7":
        return (
            "top_k",
            [1, 2, 3, 4],
            "multiplier",
            [D("1.5"), D("2.0"), D("3.0"), D("4.0")],
        )
    if strategy_id == "donchian_ens_9":
        return (
            "target_ann_vol_pct",
            [D("15"), D("25"), D("35")],
            "multiplier",
            [D("1.5"), D("2.5"), D("3.0"), D("4.0")],
        )
    if strategy_id == "core_tsmom_1d":
        return (
            "target_ann_vol_pct",
            [D("15"), D("20"), D("25"), D("35")],
            "multiplier",
            [D("1.5"), D("2.0"), D("3.0"), D("4.0")],
        )
    # carry_3_spot_swap: fee sensitivity x lookback/utilization surface
    return (
        "fee_bps",
        [D("2"), D("5"), D("8")],
        "multiplier",
        [D("1.0"), D("2.0"), D("3.0")],
    )


def run_plateau_optimization(
    market_store: MarketSeriesStore,
    *,
    strategy_id: str,
    initial_capital_usdt: Decimal = D("1000"),
    lookback_days: int = 365,
    fee_bps: Decimal = D("5"),
) -> dict[str, Any]:
    """Evaluate 2D parameter grid with 70/30 OOS check and 3x3 plateau scoring."""
    if strategy_id not in STRATEGY_LABELS:
        raise ValueError(f"unsupported strategy_id: {strategy_id}")

    with localcontext(ACCOUNTING_CTX):
        x_name, x_vals, y_name, y_vals = _grid_spec(strategy_id)
        eval_days = max(60, min(int(lookback_days), 730))
        grid_cells: list[list[dict[str, Any]]] = []

        for yi, yv in enumerate(y_vals):
            row: list[dict[str, Any]] = []
            for xi, xv in enumerate(x_vals):
                kwargs: dict[str, Any] = {
                    "strategy_id": strategy_id,
                    "initial_capital_usdt": initial_capital_usdt,
                    "lookback_days": eval_days,
                    "fee_bps": fee_bps,
                    "multiplier": yv,
                    "top_k": 2,
                    "target_ann_vol_pct": D("25"),
                }
                if x_name == "top_k":
                    kwargs["top_k"] = int(xv)
                elif x_name == "target_ann_vol_pct":
                    kwargs["target_ann_vol_pct"] = D(str(xv))
                elif x_name == "fee_bps":
                    kwargs["fee_bps"] = D(str(xv))

                res = run_fixed_param_backtest(market_store, **kwargs)
                m = res["metrics"]
                row.append(
                    {
                        "xi": xi,
                        "yi": yi,
                        "x_val": str(xv),
                        "y_val": str(yv),
                        "total_return_pct": m["total_return_pct"],
                        "cagr_pct": m["cagr_pct"],
                        "max_drawdown_pct": m["max_drawdown_pct"],
                        "sharpe": m["sharpe"],
                        "in_sample_return_pct": m["in_sample_return_pct"],
                        "out_of_sample_return_pct": m["out_of_sample_return_pct"],
                        "trades_count": m["trades_count"],
                    }
                )
            grid_cells.append(row)

        # Compute 3x3 neighborhood plateau score & spike / OOS filter
        rows_n = len(grid_cells)
        cols_n = len(grid_cells[0]) if rows_n else 0
        flat_cells: list[dict[str, Any]] = []

        for r in range(rows_n):
            for c in range(cols_n):
                cell = grid_cells[r][c]
                neigh_sharpes: list[Decimal] = []
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        nr, nc = r + dr, c + dc
                        if 0 <= nr < rows_n and 0 <= nc < cols_n:
                            neigh_sharpes.append(D(grid_cells[nr][nc]["sharpe"]))
                plateau_mean = sum(neigh_sharpes, ZERO) / D(len(neigh_sharpes))
                self_sh = D(cell["sharpe"])
                is_ret = D(cell["in_sample_return_pct"])
                oos_ret = D(cell["out_of_sample_return_pct"])

                # Flag fragile isolated spike (self Sharpe exceeds neighborhood mean by > 0.45)
                is_spike = (self_sh - plateau_mean) > D("0.45")
                oos_pass = oos_ret > ZERO and is_ret > ZERO
                qualified = oos_pass and (not is_spike) and plateau_mean > ZERO

                cell["plateau_sharpe"] = str(round(plateau_mean, 2))
                cell["is_spike"] = is_spike
                cell["oos_pass"] = oos_pass
                cell["qualified"] = qualified
                flat_cells.append(cell)

        # Pick best qualified plateau winner (fallback to highest plateau_sharpe with explicit warning)
        qualified_cells = [c for c in flat_cells if c["qualified"]]
        if qualified_cells:
            winner = max(qualified_cells, key=lambda c: (D(c["plateau_sharpe"]), D(c["out_of_sample_return_pct"])))
            verdict_note = (
                f"已找出通過 70%/30% 樣本外檢驗且位於 3×3 穩健高原之候選參數"
                f"（{x_name}={winner['x_val']}、{y_name}={winner['y_val']}，高原均 Sharpe {winner['plateau_sharpe']}）。"
            )
        else:
            winner = max(flat_cells, key=lambda c: D(c["plateau_sharpe"]))
            verdict_note = (
                "本區間內未發現同時通過樣本內／外皆正且非尖峰的參數高原；"
                "下方列出鄰域均值最高點僅供研究參考，不建議盲目套用。"
            )

        draft_patch: dict[str, Any] = {
            "preset_id": "custom",
            "directional_multiplier": str(round(D(winner["y_val"]), 2)),
        }

        return {
            "strategy_id": strategy_id,
            "strategy_label": STRATEGY_LABELS[strategy_id],
            "data_source": market_store.source,
            "data_source_label": market_store.source_label,
            "lookback_days": eval_days,
            "x_param": x_name,
            "x_values": [str(v) for v in x_vals],
            "y_param": y_name,
            "y_values": [str(v) for v in y_vals],
            "qualified_count": len(qualified_cells),
            "total_cells": len(flat_cells),
            "verdict_note": verdict_note,
            "best_cell": winner,
            "draft_patch": draft_patch,
            "cells": flat_cells,
        }
