"""Comprehensive unit & API tests for CatOS Lite v2 (Phase 1 Cut 1 — Astra Stage 2 adjudicated)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from catos_lite.api import create_lite_app
from catos_lite.backtest_lite import run_fixed_param_backtest
from catos_lite.config import LitePortfolioConfig
from catos_lite.ledger import LitePaperEngine, MarketSeriesStore
from catos_lite.risk import evaluate_config_and_stress

D = Decimal
ZERO = D("0")


class CatOSLiteV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Use synthetic fallback store for fast deterministic unit tests (also proves zero-data cold start!)
        cls.synth_store = MarketSeriesStore(data_dir=Path("__nonexistent_dir_for_synth__"))

    def test_risk_guardrails_three_pools_stress_and_red_zone(self):
        snap = self.synth_store.snapshot_at(self.synth_store.default_paper_start_index())

        # 1) Default 1,000 U config (400/450/150, 2x leverage, 1.25x directional) -> APPROVED & SAFE zone
        cfg_default = LitePortfolioConfig()
        ev_ok = evaluate_config_and_stress(cfg_default, snap)
        self.assertTrue(ev_ok.approved, msg=f"unexpected rejects: {ev_ok.reject_reasons}")
        self.assertEqual(ev_ok.zone, "safe")
        self.assertTrue(ev_ok.summary["stress_30_pass"])
        self.assertTrue(ev_ok.summary["stress_40_pass"])
        self.assertTrue(ev_ok.summary["cash_floor_20_pass"])

        # 2) Contract leverage 3x -> FAILS 40% single-coin isolated stress test!
        cfg_3x = LitePortfolioConfig(contract_leverage=D("3"))
        ev_3x = evaluate_config_and_stress(cfg_3x, snap)
        self.assertFalse(ev_3x.approved)
        self.assertFalse(ev_3x.summary["stress_40_pass"])
        self.assertTrue(any("40%" in r for r in ev_3x.reject_reasons))

        # 3) Directional multiplier 1.60x -> RED zone warning triggered
        cfg_red = LitePortfolioConfig(directional_multiplier=D("1.60"))
        ev_red = evaluate_config_and_stress(cfg_red, snap)
        self.assertEqual(ev_red.zone, "red")
        self.assertTrue(any("紅區" in w for w in ev_red.warnings))

        # 4) Forced oversized directional targets (exceeding 2x directional equity & < 20% free cash) -> REJECTED
        forced = {
            "carry_3_spot_swap": {},
            "core_tsmom_1d": {"BTC-USDT-SWAP": D("950")},  # > 450 * 2 = 900 U cap & eats 475 > 450 cash!
            "donchian_ens_9": {},
            "xsmom_14d_stagger7": {},
        }
        ev_over = evaluate_config_and_stress(cfg_default, snap, forced_virtual_targets=forced)
        self.assertFalse(ev_over.approved)
        self.assertFalse(ev_over.summary["gross_cap_2x_pass"])
        self.assertFalse(ev_over.summary["cash_floor_20_pass"])

        # 5) Pool budgets summing > total capital -> REJECTED
        cfg_bad_pool = LitePortfolioConfig(carry_budget_usdt=D("500"), directional_budget_usdt=D("500"), reserve_budget_usdt=D("150"))
        ev_bp = evaluate_config_and_stress(cfg_bad_pool, snap)
        self.assertFalse(ev_bp.approved)
        self.assertTrue(any("超過總資金" in r for r in ev_bp.reject_reasons))

    def test_paper_step_virtual_split_restart_reconcile_and_reserve_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            wdir = Path(td) / "lite-ui"
            eng1 = LitePaperEngine(work_dir=wdir, market_store=self.synth_store)
            ov0 = eng1.get_overview()
            self.assertEqual(ov0["mode"], "paper")
            self.assertTrue(ov0["zero_key_ready"])
            self.assertEqual(ov0["pools"]["reserve_cash_usdt"], "150.00")

            # Step 1 (initial open) + Step 2 (advance 3 days with funding accrual)
            s1 = eng1.step_rebalance(advance_days=1)
            self.assertTrue(s1["ok"])
            self.assertGreater(s1["executed_orders_count"], 0)
            self.assertTrue(s1["reconcile"]["reconciled"])

            s2 = eng1.step_rebalance(advance_days=3)
            self.assertTrue(s2["ok"])
            self.assertGreater(s2["funding_events_count"], 0)
            self.assertTrue(s2["reconcile"]["reconciled"])
            self.assertEqual(D(s2["reconcile"]["max_qty_drift"]), ZERO)
            self.assertEqual(D(s2["reconcile"]["fee_drift_usdt"]), ZERO)
            self.assertEqual(D(s2["reconcile"]["funding_drift_usdt"]), ZERO)

            # 150 U reserve MUST remain completely untouched!
            ov_mid = eng1.get_overview()
            self.assertEqual(ov_mid["pools"]["reserve_cash_usdt"], "150.00")

            # Cold restart: open brand new LitePaperEngine pointing to same SQLite DB
            eng2 = LitePaperEngine(work_dir=wdir, market_store=self.synth_store)
            ov_restarted = eng2.get_overview()
            self.assertTrue(ov_restarted["reconcile"]["reconciled"])
            self.assertEqual(ov_restarted["step_count"], ov_mid["step_count"])
            self.assertEqual(ov_restarted["account"]["total_equity_usdt"], ov_mid["account"]["total_equity_usdt"])
            self.assertEqual(ov_restarted["pools"]["reserve_cash_usdt"], "150.00")

    def test_single_strategy_exit_does_not_flatten_other_strategies(self):
        with tempfile.TemporaryDirectory() as td:
            eng = LitePaperEngine(work_dir=Path(td), market_store=self.synth_store)
            eng.step_rebalance(advance_days=1)
            tv_before = eng.get_trading_view()
            self.assertGreater(len(tv_before["reconcile_rows"]), 0)

            # Exit ONLY carry_3_spot_swap
            res = eng.exit_single_strategy("carry_3_spot_swap")
            self.assertTrue(res["ok"], msg=str(res))
            self.assertTrue(res["reconcile"]["reconciled"])

            tv_after = eng.get_trading_view()
            self.assertFalse(tv_after["strategy_enabled"]["carry_3_spot_swap"])
            self.assertTrue(tv_after["strategy_enabled"]["core_tsmom_1d"])
            # All carry pairs must now be 0, while directional positions still exist and reconcile!
            for cp in tv_after["carry_pairs"]:
                self.assertEqual(D(cp["spot_qty"]), ZERO)
                self.assertEqual(D(cp["swap_qty"]), ZERO)
            self.assertTrue(tv_after["reconcile"]["reconciled"])
            self.assertEqual(D(tv_after["reconcile"]["max_qty_drift"]), ZERO)

    def test_four_actions_pause_cancel_flatten_and_api_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            app = create_lite_app(
                project_root=Path.cwd(),
                data_dir=Path("__nonexistent_dir_for_synth__"),
                work_dir=Path(td) / "ui-work",
                dist_dir=Path(td) / "no-dist",
                external_kill_switch_path=Path(td) / "no-ks.jsonl",
            )
            client = TestClient(app)

            # 1) Health verifies standalone cold start with zero Pro dependency & Live hard locked
            h = client.get("/api/lite/health")
            self.assertEqual(h.status_code, 200)
            hj = h.json()
            self.assertFalse(hj["pro_modules_loaded"])
            self.assertTrue(hj["live_locked"])
            self.assertTrue(hj["zero_key_ready"])

            # 2) Strategies & preview/apply
            st = client.get("/api/lite/strategies")
            self.assertEqual(st.status_code, 200)
            self.assertEqual(len(st.json()["history_cards"]), 4)

            bad_apply = client.post("/api/lite/config/apply", json={"patch": {"contract_leverage": "4"}})
            self.assertEqual(bad_apply.status_code, 422)
            self.assertFalse(bad_apply.json()["applied"])

            ok_apply = client.post("/api/lite/config/apply", json={"patch": {"directional_multiplier": "1.15"}})
            self.assertEqual(ok_apply.status_code, 200)
            self.assertTrue(ok_apply.json()["applied"])

            # 3) Step Paper -> Pause -> Cancel -> Flatten (confirm text guarded!)
            r_step = client.post("/api/lite/paper/step", json={"advance_days": 1})
            self.assertEqual(r_step.status_code, 200)
            self.assertTrue(r_step.json()["overview"]["reconcile"]["reconciled"])

            r_pause = client.post("/api/lite/actions/pause", json={"paused": True})
            self.assertEqual(r_pause.status_code, 200)
            self.assertTrue(r_pause.json()["trading"]["pause_new_entries"])

            r_cancel = client.post("/api/lite/actions/cancel-orders")
            self.assertEqual(r_cancel.status_code, 200)

            r_kill_bad = client.post("/api/lite/actions/flatten-all", json={"confirm_text": "wrong"})
            self.assertEqual(r_kill_bad.status_code, 400)

            r_kill_ok = client.post("/api/lite/actions/flatten-all", json={"confirm_text": "全平清倉", "reason": "test"})
            self.assertEqual(r_kill_ok.status_code, 200)
            tj = r_kill_ok.json()["trading"]
            self.assertTrue(tj["killed"])
            self.assertEqual(len(tj["reconcile_rows"]), 0)
            self.assertTrue(tj["reconcile"]["reconciled"])
            # SWAP orders executed before SPOT orders during flatten!
            exec_insts = [o["inst_id"] for o in r_kill_ok.json()["action"]["executed_orders"]]
            swap_indices = [i for i, sym in enumerate(exec_insts) if sym.endswith("-SWAP")]
            spot_indices = [i for i, sym in enumerate(exec_insts) if not sym.endswith("-SWAP")]
            if swap_indices and spot_indices:
                self.assertLess(max(swap_indices), min(spot_indices))

            # 4) Fixed-parameter backtest API works cleanly
            r_bt = client.post(
                "/api/lite/backtest/run",
                json={"strategy_id": "carry_3_spot_swap", "initial_capital_usdt": "1000", "lookback_days": 120},
            )
            self.assertEqual(r_bt.status_code, 200)
            btj = r_bt.json()
            self.assertGreater(len(btj["curve"]), 5)
            self.assertIn("sharpe", btj["metrics"])

            # 5) Extensions scans strategies/ read-only and reports Live hard locked
            r_ext = client.get("/api/lite/extensions")
            self.assertEqual(r_ext.status_code, 200)
            ej = r_ext.json()
            env_map = {e["id"]: e for e in ej["environments"]}
            self.assertEqual(env_map["paper"]["status"], "active")
            self.assertEqual(env_map["demo"]["status"], "disabled_cut2")
            self.assertEqual(env_map["live"]["status"], "hard_locked")
            self.assertEqual(len(ej["demo_48h_checklist"]), 6)
            core_strat = next((s for s in ej["folder_strategies"] if s["strategy_id"] == "core-tsmom-1d"), None)
            self.assertIsNotNone(core_strat)
            self.assertTrue(core_strat["static_ok"])
            self.assertTrue(bool(core_strat["source_sha256"]))

    def test_backtest_all_four_strategies_decimal_clean(self):
        for sid in ("carry_3_spot_swap", "core_tsmom_1d", "donchian_ens_9", "xsmom_14d_stagger7"):
            out = run_fixed_param_backtest(self.synth_store, strategy_id=sid, lookback_days=45)
            self.assertEqual(out["strategy_id"], sid)
            self.assertGreater(len(out["curve"]), 3)

    def test_carry_jump_pair_reduction_triggers_on_plus_25_pct_surge(self):
        with tempfile.TemporaryDirectory() as td:
            eng = LitePaperEngine(work_dir=Path(td), market_store=self.synth_store)
            eng.step_rebalance(advance_days=1)
            # Simulate DOGE surging +35% relative to carry short avg entry -> must trigger paired 50% reduction!
            with eng._connect() as conn:
                row = conn.execute(
                    "SELECT avg_entry_px FROM virtual_positions WHERE strategy_id='carry_3_spot_swap' AND inst_id='DOGE-USDT-SWAP'"
                ).fetchone()
                self.assertIsNotNone(row)
                # Lower avg_entry_px artificially by 30% so current mark looks > +42% above entry
                fake_low_entry = str(round(D(row["avg_entry_px"]) * D("0.70"), 6))
                conn.execute(
                    "UPDATE virtual_positions SET avg_entry_px = ? WHERE strategy_id='carry_3_spot_swap' AND inst_id='DOGE-USDT-SWAP'",
                    (fake_low_entry,),
                )
            res = eng.step_rebalance(advance_days=1)
            self.assertTrue(res["ok"])
            self.assertTrue(any("DOGE" in msg and "成對縮倉" in msg for msg in res["jump_protections"]))
            self.assertTrue(res["reconcile"]["reconciled"])

    def test_zero_coupling_to_full_catos_pro_backend_and_frontend(self):
        import ast
        import re

        # 1) Python catos_lite/* must NEVER import full catos.* modules (can cold-start standalone)
        py_bad: list[tuple[str, str]] = []
        for p in sorted(Path("catos_lite").glob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "catos":
                    py_bad.append((str(p), node.module))
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] == "catos":
                            py_bad.append((str(p), alias.name))
        self.assertEqual(py_bad, [], msg=f"catos_lite coupled to full catos: {py_bad}")

        # 2) Frontend src/** must NEVER import full Pro pages, App.tsx, adapters, or klinecharts
        lite_dir = Path("frontend/src")
        self.assertTrue(lite_dir.is_dir())
        ts_bad: list[tuple[str, str]] = []
        imp_re = re.compile(r"""from\s+['"]([^'"]+)['"]""")
        for f in sorted(lite_dir.rglob("*.ts*")):
            txt = f.read_text(encoding="utf-8")
            for m in imp_re.finditer(txt):
                imp = m[1]
                if imp.startswith("./pages/") or imp.startswith("../api") or imp.startswith("./LiteApp") or imp == "./styles/globals.css":
                    continue
                if any(tok in imp for tok in ("/pages/", "/adapters/", "/components/catos/", "klinecharts")):
                    ts_bad.append((str(f), imp))
        self.assertEqual(ts_bad, [], msg=f"Lite frontend coupled to full Pro UI: {ts_bad}")


if __name__ == "__main__":
    unittest.main()
