"""Phase 1 Cut 2 tests: OkxDemoBroker (mocked 6 blockers), 3x3 Plateau Optimizer & Strategy Approval."""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from fastapi.testclient import TestClient

from catos_lite.api import create_lite_app
from catos_lite.broker import CATOS_ORDER_TAG
from catos_lite.config import LitePortfolioConfig
from catos_lite.ledger import MarketSeriesStore
from catos_lite.okx_demo_broker import (
    DemoBrokerError,
    DemoCredentials,
    DemoExecutionStore,
    InstrumentSpec,
    OkxDemoBroker,
    align_carry_pair_orders,
    flatten_demo_account,
    preflight_demo_account,
    quantize_single_order,
    run_demo_min_roundtrip_test,
)
from catos_lite.optimizer import run_plateau_optimization
from catos_lite.strategy_approval import StrategyApprovalLedger, verify_folder_strategy

D = Decimal
ZERO = D("0")


class FakeOkxDemoSender:
    """Deterministic in-memory OKX v5 Demo simulator recording every header & payload for assertion."""

    def __init__(
        self,
        *,
        acct_lv: str = "2",
        pos_mode: str = "net_mode",
        perm: str = "read_only,trade",
        equity_usdt: str = "4961.14",
        fail_order_network: bool = False,
    ):
        self.acct_lv = acct_lv
        self.pos_mode = pos_mode
        self.perm = perm
        self.equity_usdt = equity_usdt
        self.fail_order_network = fail_order_network
        self.requests: list[dict] = []
        self.orders_by_cl: dict[str, dict] = {}
        self.positions_contracts: dict[str, Decimal] = {}
        self.spot_balances: dict[str, Decimal] = {}

    def send(self, method: str, target: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
        # HARD INVARIANT: every single request MUST carry x-simulated-trading: 1!
        assert headers.get("x-simulated-trading") == "1", f"Missing simulated header: {headers}"
        payload = json.loads(body.decode("utf-8")) if body else {}
        self.requests.append({"method": method, "target": target, "headers": dict(headers), "payload": payload})

        path = target.split("?", 1)[0]
        if path == "/api/v5/account/config":
            return 200, json.dumps(
                {
                    "code": "0",
                    "msg": "",
                    "data": [
                        {
                            "label": "catOSv1_Demo_Mock",
                            "acctLv": self.acct_lv,
                            "posMode": self.pos_mode,
                            "perm": self.perm,
                            "uid": "99991234",
                            "level": "Lv1",
                        }
                    ],
                }
            ).encode()

        if path == "/api/v5/public/instruments":
            if "instType=SPOT" in target:
                rows = [
                    {"instId": "BTC-USDT", "lotSz": "0.00001", "minSz": "0.00001", "tickSz": "0.1"},
                    {"instId": "DOGE-USDT", "lotSz": "1", "minSz": "1", "tickSz": "0.00001"},
                    {"instId": "LINK-USDT", "lotSz": "0.01", "minSz": "0.01", "tickSz": "0.001"},
                ]
            else:
                rows = [
                    {"instId": "BTC-USDT-SWAP", "ctVal": "0.01", "lotSz": "0.01", "minSz": "0.01", "tickSz": "0.1"},
                    {"instId": "ETH-USDT-SWAP", "ctVal": "0.1", "lotSz": "0.1", "minSz": "0.1", "tickSz": "0.01"},
                    {"instId": "SOL-USDT-SWAP", "ctVal": "1", "lotSz": "0.1", "minSz": "0.1", "tickSz": "0.01"},
                    {"instId": "XRP-USDT-SWAP", "ctVal": "100", "lotSz": "1", "minSz": "1", "tickSz": "0.0001"},
                    {"instId": "DOGE-USDT-SWAP", "ctVal": "1000", "lotSz": "1", "minSz": "1", "tickSz": "0.00001"},
                    {"instId": "ADA-USDT-SWAP", "ctVal": "100", "lotSz": "1", "minSz": "1", "tickSz": "0.0001"},
                    {"instId": "LINK-USDT-SWAP", "ctVal": "1", "lotSz": "1", "minSz": "1", "tickSz": "0.001"},
                    {"instId": "AVAX-USDT-SWAP", "ctVal": "1", "lotSz": "1", "minSz": "1", "tickSz": "0.01"},
                    {"instId": "TRX-USDT-SWAP", "ctVal": "1000", "lotSz": "1", "minSz": "1", "tickSz": "0.00001"},
                    {"instId": "BNB-USDT-SWAP", "ctVal": "0.01", "lotSz": "1", "minSz": "1", "tickSz": "0.1"},
                ]
            return 200, json.dumps({"code": "0", "msg": "", "data": rows}).encode()

        if path == "/api/v5/market/tickers" or path == "/api/v5/market/ticker":
            prices = {
                "BTC-USDT": "90000",
                "BTC-USDT-SWAP": "90010",
                "ETH-USDT-SWAP": "3200",
                "SOL-USDT-SWAP": "200",
                "XRP-USDT-SWAP": "1.20",
                "DOGE-USDT": "0.20",
                "DOGE-USDT-SWAP": "0.2001",
                "ADA-USDT-SWAP": "0.80",
                "LINK-USDT": "18.0",
                "LINK-USDT-SWAP": "18.01",
                "AVAX-USDT-SWAP": "35.0",
                "TRX-USDT-SWAP": "0.25",
                "BNB-USDT-SWAP": "650.0",
            }
            if path == "/api/v5/market/ticker":
                iid = target.split("instId=")[1].split("&")[0]
                px = prices.get(iid, "10")
                return 200, json.dumps({"code": "0", "data": [{"instId": iid, "bidPx": px, "askPx": px, "last": px}]}).encode()
            rows = [{"instId": k, "last": v} for k, v in prices.items()]
            return 200, json.dumps({"code": "0", "data": rows}).encode()

        if path == "/api/v5/account/balance":
            details = [
                {
                    "ccy": "USDT",
                    "eq": self.equity_usdt,
                    "cashBal": self.equity_usdt,
                    "availBal": self.equity_usdt,
                    "availEq": self.equity_usdt,
                    "eqUsd": self.equity_usdt,
                    "frozenBal": "0",
                }
            ]
            for coin, qty in self.spot_balances.items():
                if qty > ZERO:
                    details.append(
                        {"ccy": coin, "eq": str(qty), "cashBal": str(qty), "availBal": str(qty), "eqUsd": "50"}
                    )
            return 200, json.dumps({"code": "0", "data": [{"totalEq": self.equity_usdt, "details": details}]}).encode()

        if path == "/api/v5/account/positions":
            rows = [
                {"instId": k, "pos": str(v), "markPx": "0.2001"}
                for k, v in self.positions_contracts.items()
                if v != ZERO
            ]
            return 200, json.dumps({"code": "0", "data": rows}).encode()

        if path == "/api/v5/trade/orders-pending":
            return 200, json.dumps({"code": "0", "data": []}).encode()

        if path == "/api/v5/account/bills":
            return 200, json.dumps(
                {
                    "code": "0",
                    "data": [
                        {
                            "billId": "bill_001",
                            "ts": "1733097600000",
                            "instId": "DOGE-USDT-SWAP",
                            "ccy": "USDT",
                            "pnl": "0.1842",
                            "balChg": "0.1842",
                            "fee": "0",
                            "subType": "173",
                        }
                    ],
                }
            ).encode()

        if path == "/api/v5/account/set-leverage":
            return 200, json.dumps({"code": "0", "data": [payload]}).encode()

        if path == "/api/v5/trade/order" and method == "POST":
            if self.fail_order_network:
                raise ConnectionResetError("simulated_disconnect")
            iid = payload["instId"]
            side = payload["side"]
            sz = D(payload["sz"])
            cl_id = payload["clOrdId"]
            if iid.endswith("-SWAP"):
                delta = sz if side == "buy" else -sz
                self.positions_contracts[iid] = self.positions_contracts.get(iid, ZERO) + delta
            else:
                coin = iid.split("-")[0]
                delta = sz if side == "buy" else -sz
                self.spot_balances[coin] = max(ZERO, self.spot_balances.get(coin, ZERO) + delta)
            self.orders_by_cl[cl_id] = {
                "instId": iid,
                "clOrdId": cl_id,
                "side": side,
                "state": "filled",
                "accFillSz": str(sz),
                "avgPx": "0.2001" if "DOGE" in iid else "90000",
                "fee": "-0.05",
                "feeCcy": "USDT",
            }
            return 200, json.dumps({"code": "0", "data": [{"clOrdId": cl_id, "sCode": "0", "sMsg": ""}]}).encode()

        if path == "/api/v5/trade/order" and method == "GET":
            cl_id = target.split("clOrdId=")[1].split("&")[0]
            row = self.orders_by_cl.get(cl_id)
            return 200, json.dumps({"code": "0", "data": [row] if row else []}).encode()

        if path == "/api/v5/trade/cancel-order":
            return 200, json.dumps({"code": "0", "data": [{"sCode": "0"}]}).encode()

        return 404, b"{}"


class CatOSLiteCut2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.synth_store = MarketSeriesStore(data_dir=Path("__nonexistent_dir_for_synth__"))

    def test_quantization_and_small_account_paired_carry_rounding(self):
        btc_spot = InstrumentSpec("BTC-USDT", "SPOT", D("1"), D("0.00001"), D("0.00001"), D("0.1"))
        btc_swap = InstrumentSpec("BTC-USDT-SWAP", "SWAP", D("0.01"), D("1"), D("1"), D("0.1"))
        doge_spot = InstrumentSpec("DOGE-USDT", "SPOT", D("1"), D("1"), D("1"), D("0.00001"))
        doge_swap = InstrumentSpec("DOGE-USDT-SWAP", "SWAP", D("1000"), D("1"), D("1"), D("0.00001"))

        # 500 U small account -> BTC carry target 33 U < 1 BTC swap contract (900 U) -> MUST reject pair (no naked spot!)
        q_sp, q_sw, ok_btc, reason = align_carry_pair_orders(
            btc_spot, btc_swap, target_notional_usdt=D("33"), spot_px=D("90000"), swap_px=D("90010")
        )
        self.assertFalse(ok_btc)
        self.assertEqual(q_sp.okx_sz, ZERO)
        self.assertEqual(q_sw.okx_sz, ZERO)
        self.assertIn("below_min_sz", reason)

        # DOGE carry target 330 U @ $0.20 (1 contract = 1000 DOGE = $200) -> floors cleanly to 1 contract + 1000 DOGE spot!
        q_sp2, q_sw2, ok_doge, _ = align_carry_pair_orders(
            doge_spot, doge_swap, target_notional_usdt=D("330"), spot_px=D("0.20"), swap_px=D("0.2001")
        )
        self.assertTrue(ok_doge)
        self.assertEqual(q_sw2.okx_sz, D("1"))
        self.assertEqual(q_sp2.okx_sz, D("1000"))

        # Single SWAP floor_to_step check
        q_s = quantize_single_order(doge_swap, D("2750"), D("0.20"))
        self.assertTrue(q_s.feasible)
        self.assertEqual(q_s.okx_sz, D("2"))
        self.assertEqual(q_s.base_qty, D("2000"))

    def test_demo_broker_invariants_headers_spot_tgtccy_preflight_and_roundtrip(self):
        creds = DemoCredentials("FAKEKEY123", "FAKESECRET456", "FAKEPASS789")
        self.assertNotIn("FAKEKEY123", repr(creds))
        self.assertNotIn("FAKESECRET456", repr(creds))

        sender = FakeOkxDemoSender()
        broker = OkxDemoBroker(creds, td_mode="cross", contract_leverage=D("3"), sender=sender, post_only_wait_s=0.0)

        # 1) Non-allowlisted withdrawal endpoint is strictly rejected
        with self.assertRaises(DemoBrokerError):
            broker._request("POST", "/api/v5/asset/withdrawal", payload={"ccy": "USDT"})

        # 2) Preflight passes on valid acctLv=2 + net_mode + read_only,trade
        pf = preflight_demo_account(broker, LitePortfolioConfig())
        self.assertTrue(pf["ready_to_trade"], msg=str(pf["blockers"]))
        self.assertEqual(pf["equity_usdt"], "4961.14")

        # 3) Preflight blocks withdraw permission or wrong acctLv!
        bad_sender = FakeOkxDemoSender(acct_lv="1", perm="read_only,trade,withdraw")
        bad_broker = OkxDemoBroker(creds, sender=bad_sender, post_only_wait_s=0.0)
        pf_bad = preflight_demo_account(bad_broker, LitePortfolioConfig())
        self.assertFalse(pf_bad["ready_to_trade"])
        self.assertTrue(any("提幣" in b for b in pf_bad["blockers"]))
        self.assertTrue(any("acctLv=2" in b for b in pf_bad["blockers"]))

        # 4) SPOT market buy MUST carry tgtCcy="base_ccy", tdMode="cash", and fixed CATOS_ORDER_TAG!
        sp_res = broker.place_market(inst_id="DOGE-USDT", side="buy", qty=D("1000"), cl_ord_id="spbuytest0001")
        self.assertEqual(sp_res.state, "FILLED")
        order_reqs = [r for r in sender.requests if r["target"] == "/api/v5/trade/order" and r["method"] == "POST"]
        self.assertEqual(order_reqs[-1]["payload"]["tgtCcy"], "base_ccy")
        self.assertEqual(order_reqs[-1]["payload"]["tdMode"], "cash")
        self.assertEqual(order_reqs[-1]["payload"]["tag"], CATOS_ORDER_TAG)

        # 5) Min roundtrip open + immediate reduce-only close leaves 0 SWAP position & deduplicates funding bills
        with tempfile.TemporaryDirectory() as td:
            store = DemoExecutionStore(Path(td))
            rt = run_demo_min_roundtrip_test(broker, store, inst_id="DOGE-USDT-SWAP")
            self.assertTrue(rt["ok"])
            self.assertEqual(D(rt["final_position_base"]), ZERO)
            bills = broker.get_funding_bills()
            self.assertEqual(store.sync_funding_bills(bills), 1)
            self.assertEqual(store.sync_funding_bills(bills), 0)  # idempotent dedup!

            # 6) Flatten closes SWAP before SPOT
            broker.place_market(inst_id="DOGE-USDT-SWAP", side="sell", qty=D("1000"), cl_ord_id="swshort001")
            fl = flatten_demo_account(broker, store)
            self.assertTrue(fl["ok"])
            self.assertEqual(fl["remaining_positions"], {})
            fl_insts = [o["inst_id"] for o in fl["executed_orders"]]
            self.assertEqual(fl_insts[0], "DOGE-USDT-SWAP")
            self.assertEqual(fl_insts[-1], "DOGE-USDT")

        # 7) Network failure on order returns UNKNOWN (never auto-resends)
        net_sender = FakeOkxDemoSender(fail_order_network=True)
        net_broker = OkxDemoBroker(creds, sender=net_sender, post_only_wait_s=0.0)
        unk = net_broker.place_market(inst_id="DOGE-USDT-SWAP", side="buy", qty=D("1000"), cl_ord_id="netunk001")
        self.assertEqual(unk.state, "UNKNOWN")

    def test_carry_and_directional_overlap_on_same_swap_nets_accurately(self):
        """Regression: when BTC has carry (-330 U SWAP, +330 U SPOT) AND directional (+1200 U SWAP),
        net SWAP order MUST equal +870 U buy (NOT overwrite directional with -330 U short)."""
        from catos_lite.broker import PaperBroker
        from catos_lite.reconciler import ReconcileConfig, RiskState, reconcile_targets
        from catos_lite.strategies import TargetAllocation

        pb = PaperBroker(prices={"BTC-USDT": D("90000"), "BTC-USDT-SWAP": D("90000")}, initial_cash_usdt=D("5000"))
        targets = [
            TargetAllocation("BTC-USDT", D("330"), "MAKER_CHASE", "carry_3_spot_swap"),
            TargetAllocation("BTC-USDT-SWAP", D("-330"), "MAKER_CHASE", "carry_3_spot_swap"),
            TargetAllocation("BTC-USDT-SWAP", D("1200"), "TAKER", "directional_3core"),
        ]
        out = reconcile_targets(
            pb,
            targets,
            config=ReconcileConfig(run_key="ovlp1", dry_run=False),
            risk_state=RiskState(taipei_day="2026-12-02", day_baseline_equity=D("5000")),
        )
        self.assertFalse(out.halted)
        snap = pb.get_snapshot()
        spot_notional = snap.positions_qty["BTC-USDT"] * D("90000")
        swap_notional = snap.positions_qty["BTC-USDT-SWAP"] * D("90000")
        self.assertAlmostEqual(float(spot_notional), 330.0, delta=2.0)
        self.assertAlmostEqual(float(swap_notional), 870.0, delta=2.0)

    def test_plateau_optimizer_outputs_3x3_surface_and_draft_only(self):
        out = run_plateau_optimization(
            self.synth_store,
            strategy_id="core_tsmom_1d",
            initial_capital_usdt=D("1000"),
            lookback_days=90,
        )
        self.assertEqual(out["strategy_id"], "core_tsmom_1d")
        self.assertEqual(out["total_cells"], 16)
        self.assertIn("plateau_sharpe", out["best_cell"])
        self.assertIn("directional_multiplier", out["draft_patch"])

    def test_strategy_sandbox_restart_consistency_and_hash_chained_approval(self):
        # 1) Official core-tsmom-1d strategy passes AST + cold-restart consistency completely standalone!
        ver_ok = verify_folder_strategy(Path.cwd(), "core-tsmom-1d", self.synth_store)
        self.assertTrue(ver_ok["static_ok"], msg=str(ver_ok))
        self.assertTrue(ver_ok["restart_consistent"], msg=str(ver_ok))
        self.assertEqual(ver_ok["mismatch_count"], 0)
        self.assertGreaterEqual(ver_ok["bars_compared"], 20)

        with tempfile.TemporaryDirectory() as td:
            fake_root = Path(td)
            # Copy core-tsmom-1d into isolated temp project to test approval, tamper detection & revoke
            shutil.copytree(Path.cwd() / "strategies" / "core-tsmom-1d", fake_root / "strategies" / "core-tsmom-1d")

            # Add an unsafe strategy (imports requests & uses float)
            bad_dir = fake_root / "strategies" / "bad-net-strat"
            bad_dir.mkdir(parents=True)
            (bad_dir / "strategy.json").write_text(
                json.dumps({"strategy_id": "bad-net-strat", "version": "v1", "entry": "BadStrat", "lookback": 10}),
                encoding="utf-8",
            )
            (bad_dir / "strategy.py").write_text(
                "import requests\nclass BadStrat:\n    def x(self): return float(1)\n", encoding="utf-8"
            )
            ver_bad = verify_folder_strategy(fake_root, "bad-net-strat", self.synth_store)
            self.assertFalse(ver_bad["static_ok"])
            self.assertFalse(ver_bad["restart_consistent"])

            # Add a stateful (non-restart-consistent) strategy that counts bars since init!
            drift_dir = fake_root / "strategies" / "stateful-drift"
            drift_dir.mkdir(parents=True)
            (drift_dir / "strategy.json").write_text(
                json.dumps({"strategy_id": "stateful-drift", "version": "v1", "entry": "DriftStrat", "lookback": 10}),
                encoding="utf-8",
            )
            (drift_dir / "strategy.py").write_text(
                "from decimal import Decimal\n"
                "from catos.research import Strategy\n"
                "class DriftStrat(Strategy):\n"
                "    def __init__(self): self.n = 0\n"
                "    def update_indicators(self, bar): self.n += 1\n"
                "    @property\n"
                "    def ready(self): return self.n >= 10\n"
                "    def on_bar(self, bar, account): return Decimal(self.n)\n",
                encoding="utf-8",
            )
            ver_drift = verify_folder_strategy(fake_root, "stateful-drift", self.synth_store)
            self.assertTrue(ver_drift["static_ok"])
            self.assertFalse(ver_drift["restart_consistent"])
            self.assertGreater(ver_drift["mismatch_count"], 0)

            # Test hash-chained approval & tamper invalidation via FastAPI in full isolation
            cred_file = fake_root / "mock-demo.json"
            cred_file.write_text(
                json.dumps({"api_key": "K1", "secret": "S1", "passphrase": "P1"}), encoding="utf-8"
            )
            sender = FakeOkxDemoSender()
            app = create_lite_app(
                project_root=fake_root,
                data_dir=Path("__nonexistent__"),
                work_dir=fake_root / "work",
                dist_dir=fake_root / "no-dist",
                external_kill_switch_path=fake_root / "no-ks.jsonl",
                approvals_path=fake_root / "work" / "approvals.jsonl",
                demo_credentials_path=cred_file,
                demo_sender=sender,
            )
            client = TestClient(app)

            # D6 invariant: cold-start Paper routes trigger ZERO external Demo network requests!
            self.assertEqual(client.get("/api/lite/health").status_code, 200)
            self.assertEqual(client.get("/api/lite/overview").status_code, 200)
            self.assertEqual(client.get("/api/lite/extensions").status_code, 200)
            self.assertEqual(len(sender.requests), 0, msg="Paper mode leaked network requests!")

            # Explicit Demo status & dry-run rebalance
            ds = client.get("/api/lite/demo/status")
            self.assertEqual(ds.status_code, 200)
            self.assertTrue(ds.json()["connected"])
            self.assertGreater(len(sender.requests), 0)

            dr = client.post("/api/lite/demo/rebalance", json={"dry_run": True})
            self.assertEqual(dr.status_code, 200)
            # Live rebalance without exact confirm text must be rejected 400
            dr_bad = client.post("/api/lite/demo/rebalance", json={"dry_run": False, "confirm_text": "wrong"})
            self.assertEqual(dr_bad.status_code, 400)

            # Approval requires exact confirm text "核准策略"
            bad_app = client.post(
                "/api/lite/strategies/folder/core-tsmom-1d/approve",
                json={"confirm_text": "nope"},
            )
            self.assertEqual(bad_app.status_code, 400)

            ok_app = client.post(
                "/api/lite/strategies/folder/core-tsmom-1d/approve",
                json={"confirm_text": "核准策略", "operator_note": "test"},
            )
            self.assertEqual(ok_app.status_code, 200)
            aid = ok_app.json()["approval"]["approval_id"]
            core_entry = next(x for x in ok_app.json()["folder_strategies"] if x["folder"] == "core-tsmom-1d")
            self.assertTrue(core_entry["approved"])

            # Hash chain integrity verified
            _, chain_ok = StrategyApprovalLedger(fake_root / "work" / "approvals.jsonl").load_records()
            self.assertTrue(chain_ok)

            # Tampering strategy file invalidates approval automatically!
            p_src = fake_root / "strategies" / "core-tsmom-1d" / "strategy.py"
            p_src.write_text(p_src.read_text(encoding="utf-8") + "\n# tamper\n", encoding="utf-8")
            ext_after = client.get("/api/lite/extensions").json()
            core_tampered = next(x for x in ext_after["folder_strategies"] if x["folder"] == "core-tsmom-1d")
            self.assertFalse(core_tampered["approved"])
            self.assertTrue(core_tampered["hash_changed"])

            # Revoke requires "撤銷核准"
            rev_ok = client.post(
                f"/api/lite/strategies/folder/{aid}/revoke",
                json={"confirm_text": "撤銷核准"},
            )
            self.assertEqual(rev_ok.status_code, 200)

            # Optimize API endpoint
            opt = client.post(
                "/api/lite/backtest/optimize",
                json={"strategy_id": "core_tsmom_1d", "lookback_days": 60},
            )
            self.assertEqual(opt.status_code, 200)
            self.assertEqual(opt.json()["total_cells"], 16)


if __name__ == "__main__":
    unittest.main()
