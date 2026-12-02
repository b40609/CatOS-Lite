"""Phase 1 Cut 2 tests: OkxDemoBroker (6 blockers + Opus R1 P1/P2 regressions), 3x3 Optimizer & Strategy Approval."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from fastapi.testclient import TestClient

from catos_lite.api import create_lite_app
from catos_lite.broker import CATOS_ORDER_TAG, PaperBroker
from catos_lite.config import LitePortfolioConfig
from catos_lite.ledger import MarketSeriesStore
from catos_lite.okx_demo_broker import (
    DemoBrokerError,
    DemoCredentials,
    DemoExecutionStore,
    InstrumentSpec,
    OkxDemoBroker,
    align_carry_pair_orders,
    check_market_signal_freshness,
    execute_demo_rebalance,
    flatten_demo_account,
    preflight_demo_account,
    quantize_single_order,
    run_demo_min_roundtrip_test,
)
from catos_lite.optimizer import run_plateau_optimization
from catos_lite.reconciler import ReconcileConfig, RiskState, _execute_maker_chase, reconcile_targets
from catos_lite.strategies import TargetAllocation
from catos_lite.strategy_approval import StrategyApprovalLedger, _ast_static_audit, verify_folder_strategy

D = Decimal
ZERO = D("0")


class FakeOkxDemoSender:
    """Deterministic in-memory OKX v5 Demo simulator supporting fault injection (50004, stuck live, bills)."""

    def __init__(
        self,
        *,
        acct_lv: str = "2",
        pos_mode: str = "net_mode",
        perm: str = "read_only,trade",
        equity_usdt: str = "4961.14",
        fail_order_network: bool = False,
        post_only_50004_but_filled: bool = False,
        post_only_50004_unrecorded: bool = False,
        stuck_live_after_cancel: bool = False,
    ):
        self.acct_lv = acct_lv
        self.pos_mode = pos_mode
        self.perm = perm
        self.equity_usdt = equity_usdt
        self.fail_order_network = fail_order_network
        self.post_only_50004_but_filled = post_only_50004_but_filled
        self.post_only_50004_unrecorded = post_only_50004_unrecorded
        self.stuck_live_after_cancel = stuck_live_after_cancel
        self.requests: list[dict] = []
        self.orders_by_cl: dict[str, dict] = {}
        self.positions_contracts: dict[str, Decimal] = {}
        self.spot_balances: dict[str, Decimal] = {}

    def send(self, method: str, target: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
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
                "BTC-USDT": "60000",
                "BTC-USDT-SWAP": "60000",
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
                {"instId": k, "pos": str(v), "markPx": "3200" if "ETH" in k else "0.2001"}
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
            ord_type = payload.get("ordType", "market")

            if ord_type == "post_only" and self.post_only_50004_unrecorded:
                return 200, json.dumps({"code": "50004", "msg": "Endpoint request timeout", "data": []}).encode()

            if ord_type == "post_only" and self.stuck_live_after_cancel:
                self.orders_by_cl[cl_id] = {
                    "instId": iid,
                    "clOrdId": cl_id,
                    "side": side,
                    "state": "live",
                    "accFillSz": "0",
                    "avgPx": "0",
                    "fee": "0",
                    "feeCcy": "USDT",
                }
                return 200, json.dumps({"code": "0", "data": [{"clOrdId": cl_id, "sCode": "0", "sMsg": ""}]}).encode()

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
                "avgPx": "200" if "SOL" in iid else ("0.2001" if "DOGE" in iid else "60000"),
                "fee": "-0.05",
                "feeCcy": "USDT",
            }
            if ord_type == "post_only" and self.post_only_50004_but_filled:
                # Order actually filled on exchange, yet gateway returned 50004 timeout!
                return 200, json.dumps({"code": "50004", "msg": "Endpoint request timeout", "data": []}).encode()
            return 200, json.dumps({"code": "0", "data": [{"clOrdId": cl_id, "sCode": "0", "sMsg": ""}]}).encode()

        if path == "/api/v5/trade/order" and method == "GET":
            cl_id = target.split("clOrdId=")[1].split("&")[0]
            row = self.orders_by_cl.get(cl_id)
            return 200, json.dumps({"code": "0", "data": [row] if row else []}).encode()

        if path == "/api/v5/trade/cancel-order":
            return 200, json.dumps({"code": "0", "data": [{"sCode": "0"}]}).encode()

        return 404, b"{}"


def _fresh_real_snapshot(store: MarketSeriesStore) -> dict:
    """Clone snapshot stamped as fresh okx_live_refreshed for deterministic unit tests."""
    snap = dict(store.snapshot_at(store.default_paper_start_index()))
    snap["source"] = "okx_live_refreshed"
    snap["as_of_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return snap


class CatOSLiteCut2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.synth_store = MarketSeriesStore(data_dir=Path("__nonexistent_dir_for_synth__"))

    def test_quantization_and_small_account_paired_carry_rounding_and_zero_double_floor(self):
        btc_spot = InstrumentSpec("BTC-USDT", "SPOT", D("1"), D("0.00001"), D("0.00001"), D("0.1"))
        btc_swap_int = InstrumentSpec("BTC-USDT-SWAP", "SWAP", D("0.01"), D("1"), D("1"), D("0.1"))
        btc_swap_frac = InstrumentSpec("BTC-USDT-SWAP", "SWAP", D("0.01"), D("0.01"), D("0.01"), D("0.1"))

        # 500 U small account vs integer contract -> rejected (no naked spot)
        q_sp, q_sw, ok_btc, reason = align_carry_pair_orders(
            btc_spot, btc_swap_int, target_notional_usdt=D("33"), spot_px=D("90000"), swap_px=D("90010")
        )
        self.assertFalse(ok_btc)
        self.assertEqual(q_sp.okx_sz, ZERO)
        self.assertIn("below_min_sz", reason)

        # P2-1 regression: exact_notional_usdt / px MUST NOT double-floor 0.55 contracts down to 0.54!
        q_sp2, q_sw2, ok2, _ = align_carry_pair_orders(
            btc_spot, btc_swap_frac, target_notional_usdt=D("330.34"), spot_px=D("59629.09"), swap_px=D("59629.09")
        )
        self.assertTrue(ok2)
        self.assertEqual(q_sw2.okx_sz, D("0.55"))
        # Simulate reconciler dividing exact_notional_usdt back by price and quantizing again
        re_base = q_sw2.exact_notional_usdt / D("59629.09")
        q_re = quantize_single_order(btc_swap_frac, re_base, D("59629.09"))
        self.assertEqual(q_re.okx_sz, D("0.55"), msg="Double-flooring lost a contract step!")

    def test_p1_1_persistent_taipei_daily_loss_latch_blocks_increases_after_20pct_drop(self):
        """Opus R1 P1-1 regression: equity drop from 4961 -> 2500 on same Taipei day MUST latch & block all increases."""
        creds = DemoCredentials("K1", "S1", "P1")
        sender = FakeOkxDemoSender(equity_usdt="4961.14")
        sender.positions_contracts["ETH-USDT-SWAP"] = D("10")  # pre-existing +1 ETH so reduction can be observed
        broker = OkxDemoBroker(creds, sender=sender, post_only_wait_s=0.0)
        snap = _fresh_real_snapshot(self.synth_store)
        now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)  # Taipei 2026-12-02 18:00
        snap["as_of_utc"] = "2026-12-02"

        with tempfile.TemporaryDirectory() as td:
            store = DemoExecutionStore(Path(td))
            r1 = execute_demo_rebalance(broker, store, config=LitePortfolioConfig(), market_snap=snap, dry_run=True, now_utc=now)
            self.assertFalse(r1["disaster_latched"])
            self.assertEqual(r1["taipei_day"], "2026-12-02")
            self.assertEqual(r1["day_baseline_equity_usdt"], "4961.14")

            # Same Taipei day, equity plunges -49.6% to 2500 -> MUST latch and plan ZERO increases!
            sender.equity_usdt = "2500.00"
            r2 = execute_demo_rebalance(broker, store, config=LitePortfolioConfig(), market_snap=snap, dry_run=True, now_utc=now)
            self.assertTrue(r2["disaster_latched"])
            increases = [p for p in r2["planned_orders"] if not p["is_reduce"]]
            self.assertEqual(len(increases), 0, msg=f"Disaster latch leaked increase orders: {increases}")

    def test_p1_2_and_p2_2_50004_timeout_and_stuck_live_cancel_never_double_fill(self):
        """Opus R1 P1-2 & P2-2 regressions: 50004 timeout queries clOrdId first (no double-fill) and stuck LIVE halts."""
        creds = DemoCredentials("K1", "S1", "P1")

        # Case A: Gateway returned 50004 timeout, but exchange DID fill 10 SOL -> query finds FILLED, pos stays 10 (NOT 20!)
        s_filled = FakeOkxDemoSender(post_only_50004_but_filled=True)
        b_filled = OkxDemoBroker(creds, sender=s_filled, post_only_wait_s=0.0)
        ords_a, halted_a, _ = _execute_maker_chase(
            b_filled, inst_id="SOL-USDT-SWAP", side="buy", qty=D("10"), exec_mode="MAKER_CHASE",
            reduce_only=False, run_key="r2a", leg_tag="t1"
        )
        self.assertFalse(halted_a)
        self.assertEqual(len(ords_a), 1)
        self.assertEqual(ords_a[0].state, "FILLED")
        self.assertEqual(s_filled.positions_contracts["SOL-USDT-SWAP"], D("10"))

        # Case B: Gateway returned 50004 timeout and order NOT found on query -> UNKNOWN & HALTED, zero market resend!
        s_unk = FakeOkxDemoSender(post_only_50004_unrecorded=True)
        b_unk = OkxDemoBroker(creds, sender=s_unk, post_only_wait_s=0.0)
        ords_b, halted_b, _ = _execute_maker_chase(
            b_unk, inst_id="SOL-USDT-SWAP", side="buy", qty=D("10"), exec_mode="MAKER_CHASE",
            reduce_only=False, run_key="r2b", leg_tag="t1"
        )
        self.assertTrue(halted_b)
        self.assertEqual(ords_b[-1].state, "UNKNOWN")
        self.assertEqual(s_unk.positions_contracts.get("SOL-USDT-SWAP", ZERO), ZERO)

        # Case C (P2-2): Post-only stays LIVE even after cancel -> cancel returns UNKNOWN, halted=True, NO chase!
        s_live = FakeOkxDemoSender(stuck_live_after_cancel=True)
        b_live = OkxDemoBroker(creds, sender=s_live, post_only_wait_s=0.0, sleep=lambda _: None)
        ords_c, halted_c, reason_c = _execute_maker_chase(
            b_live, inst_id="SOL-USDT-SWAP", side="buy", qty=D("10"), exec_mode="MAKER_CHASE",
            reduce_only=False, run_key="r2c", leg_tag="t1"
        )
        self.assertTrue(halted_c)
        self.assertIn("unconfirmed_cancel", reason_c)
        self.assertEqual(s_live.positions_contracts.get("SOL-USDT-SWAP", ZERO), ZERO)

    def test_p1_3_stress_gate_scales_or_runs_reduce_only_and_never_blocks_reductions(self):
        """Opus R1 P1-3 regression: when 1x leverage exceeds USDT IM pool, reductions MUST proceed & capital scales cleanly."""
        creds = DemoCredentials("K1", "S1", "P1")
        sender = FakeOkxDemoSender(equity_usdt="4961.14")
        sender.positions_contracts["ETH-USDT-SWAP"] = D("10")  # +1 ETH long (~3200 U) that needs reduction
        broker = OkxDemoBroker(creds, td_mode="cross", contract_leverage=D("1"), sender=sender, post_only_wait_s=0.0)
        snap = _fresh_real_snapshot(self.synth_store)
        cfg_1x = LitePortfolioConfig(contract_leverage=D("1"), directional_multiplier=D("5.00"))

        with tempfile.TemporaryDirectory() as td:
            store = DemoExecutionStore(Path(td))
            res = execute_demo_rebalance(broker, store, config=cfg_1x, market_snap=snap, dry_run=True)
            self.assertTrue(res["ok"])
            # Either scaled down cleanly OR ran reduce-only — NEVER empty zero-reduction freeze!
            self.assertTrue(res["stress_scaled_factor"] is not None or res["stress_reduce_only"])
            eth_reduces = [p for p in res["planned_orders"] if p["inst_id"] == "ETH-USDT-SWAP" and p["is_reduce"]]
            self.assertGreaterEqual(len(eth_reduces), 1, msg=f"ETH reduction was wrongly blocked: {res}")

    def test_p1_4_rejects_synthetic_fallback_and_stale_offline_signals(self):
        """Opus R1 P1-4 regression: synthetic_fallback or stale > 2 days signals MUST be refused for Demo."""
        synth_snap = self.synth_store.snapshot_at(self.synth_store.default_paper_start_index())
        ok_s, msg_s = check_market_signal_freshness(synth_snap)
        self.assertFalse(ok_s)
        self.assertIn("synthetic_fallback", msg_s)

        stale_snap = _fresh_real_snapshot(self.synth_store)
        stale_snap["as_of_utc"] = "2026-11-20"
        ok_st, msg_st = check_market_signal_freshness(
            stale_snap, now_utc=datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc), max_stale_days=2
        )
        self.assertFalse(ok_st)
        self.assertIn("過期", msg_st)

        creds = DemoCredentials("K1", "S1", "P1")
        broker = OkxDemoBroker(creds, sender=FakeOkxDemoSender(), post_only_wait_s=0.0)
        with tempfile.TemporaryDirectory() as td:
            store = DemoExecutionStore(Path(td))
            with self.assertRaises(DemoBrokerError):
                execute_demo_rebalance(broker, store, config=LitePortfolioConfig(), market_snap=synth_snap, dry_run=True)

    def test_demo_broker_invariants_headers_spot_tgtccy_preflight_bills_total_and_roundtrip(self):
        creds = DemoCredentials("FAKEKEY123", "FAKESECRET456", "FAKEPASS789")
        self.assertNotIn("FAKEKEY123", repr(creds))
        self.assertNotIn("FAKESECRET456", repr(creds))

        sender = FakeOkxDemoSender()
        broker = OkxDemoBroker(creds, td_mode="cross", contract_leverage=D("3"), sender=sender, post_only_wait_s=0.0)

        with self.assertRaises(DemoBrokerError):
            broker._request("POST", "/api/v5/asset/withdrawal", payload={"ccy": "USDT"})

        pf = preflight_demo_account(broker, LitePortfolioConfig())
        self.assertTrue(pf["ready_to_trade"], msg=str(pf["blockers"]))
        self.assertEqual(pf["equity_usdt"], "4961.14")

        bad_sender = FakeOkxDemoSender(acct_lv="1", perm="read_only,trade,withdraw")
        bad_broker = OkxDemoBroker(creds, sender=bad_sender, post_only_wait_s=0.0)
        pf_bad = preflight_demo_account(bad_broker, LitePortfolioConfig())
        self.assertFalse(pf_bad["ready_to_trade"])
        self.assertTrue(any("提幣" in b for b in pf_bad["blockers"]))
        self.assertTrue(any("acctLv=2" in b for b in pf_bad["blockers"]))

        sp_res = broker.place_market(inst_id="DOGE-USDT", side="buy", qty=D("1000"), cl_ord_id="spbuytest0001")
        self.assertEqual(sp_res.state, "FILLED")
        order_reqs = [r for r in sender.requests if r["target"] == "/api/v5/trade/order" and r["method"] == "POST"]
        self.assertEqual(order_reqs[-1]["payload"]["tgtCcy"], "base_ccy")
        self.assertEqual(order_reqs[-1]["payload"]["tdMode"], "cash")
        self.assertEqual(order_reqs[-1]["payload"]["tag"], CATOS_ORDER_TAG)

        with tempfile.TemporaryDirectory() as td:
            store = DemoExecutionStore(Path(td))
            rt = run_demo_min_roundtrip_test(broker, store, inst_id="DOGE-USDT-SWAP")
            self.assertTrue(rt["ok"])
            self.assertEqual(D(rt["final_position_base"]), ZERO)

            # P2-3 regression: total_funding_reconciled_usdt sums ALL rows, NOT just LIMIT N!
            many_bills = [
                {"bill_id": f"b{i}", "ts_ms": 1733097600000 + i, "inst_id": "DOGE-USDT-SWAP", "ccy": "USDT", "pnl": "1.0", "bal_chg": "1.0", "fee": "0"}
                for i in range(5)
            ]
            self.assertEqual(store.sync_funding_bills(many_bills), 5)
            self.assertEqual(store.sync_funding_bills(many_bills), 0)
            hist = store.get_history(limit=2)
            self.assertEqual(len(hist["funding_bills"]), 2)
            self.assertEqual(hist["total_funding_bills_count"], 5)
            self.assertEqual(D(hist["total_funding_reconciled_usdt"]), D("5.000000"))

            broker.place_market(inst_id="DOGE-USDT-SWAP", side="sell", qty=D("1000"), cl_ord_id="swshort001")
            fl = flatten_demo_account(broker, store)
            self.assertTrue(fl["ok"])
            self.assertEqual(fl["remaining_positions"], {})
            fl_insts = [o["inst_id"] for o in fl["executed_orders"]]
            self.assertEqual(fl_insts[0], "DOGE-USDT-SWAP")
            self.assertEqual(fl_insts[-1], "DOGE-USDT")

        net_sender = FakeOkxDemoSender(fail_order_network=True)
        net_broker = OkxDemoBroker(creds, sender=net_sender, post_only_wait_s=0.0)
        unk = net_broker.place_market(inst_id="DOGE-USDT-SWAP", side="buy", qty=D("1000"), cl_ord_id="netunk001")
        self.assertEqual(unk.state, "UNKNOWN")

    def test_carry_and_directional_overlap_on_same_swap_nets_accurately(self):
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
        self.assertAlmostEqual(float(snap.positions_qty["BTC-USDT"] * D("90000")), 330.0, delta=2.0)
        self.assertAlmostEqual(float(snap.positions_qty["BTC-USDT-SWAP"] * D("90000")), 870.0, delta=2.0)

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

    def test_p2_6_allowlist_ast_blocks_all_opus_escape_vectors_and_subprocess_verify_passes(self):
        """Opus R1 P2-6 regression: builtins/io/__builtins__/__float__ all rejected by allowlist AST."""
        escape_payloads = [
            "import builtins\nx = builtins.open('C:/x')",
            "import io\nx = io.open('C:/x')\n",
            "x = __builtins__['ev'+'al']('1')\n",
            "from decimal import Decimal\nx = Decimal(1).__float__()\n",
            "import os\n",
            "from catos.okx_demo import connect\n",
        ]
        for code in escape_payloads:
            issues = _ast_static_audit(code)
            self.assertGreater(len(issues), 0, msg=f"Escape vector bypassed allowlist AST: {code!r}")

        # Official core-tsmom-1d runs in isolated child subprocess & passes 0-mismatch restart check!
        ver_ok = verify_folder_strategy(Path.cwd(), "core-tsmom-1d", self.synth_store)
        self.assertTrue(ver_ok["static_ok"], msg=str(ver_ok))
        self.assertTrue(ver_ok["restart_consistent"], msg=str(ver_ok))
        self.assertEqual(ver_ok["mismatch_count"], 0)
        self.assertGreaterEqual(ver_ok["bars_compared"], 20)

    def test_strategy_approval_ledger_dynamic_kill_switch_and_paper_zero_network(self):
        with tempfile.TemporaryDirectory() as td:
            fake_root = Path(td)
            shutil.copytree(Path.cwd() / "strategies" / "core-tsmom-1d", fake_root / "strategies" / "core-tsmom-1d")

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

            cred_file = fake_root / "mock-demo.json"
            cred_file.write_text(
                json.dumps({"api_key": "K1", "secret": "S1", "passphrase": "P1"}), encoding="utf-8"
            )
            ks_path = fake_root / "kill-switch.jsonl"  # Does NOT exist at startup (P2-5 test!)
            sender = FakeOkxDemoSender()
            app = create_lite_app(
                project_root=fake_root,
                data_dir=Path("__nonexistent__"),
                work_dir=fake_root / "work",
                dist_dir=fake_root / "no-dist",
                external_kill_switch_path=ks_path,
                approvals_path=fake_root / "work" / "approvals.jsonl",
                demo_credentials_path=cred_file,
                demo_sender=sender,
            )
            client = TestClient(app)

            # D6 invariant: cold-start Paper routes trigger ZERO external Demo network requests!
            self.assertEqual(client.get("/api/lite/health").status_code, 200)
            self.assertEqual(client.get("/api/lite/overview").status_code, 200)
            self.assertEqual(client.get("/api/lite/extensions").status_code, 200)
            self.assertEqual(len(sender.requests), 0)

            # P1-4 via API: Demo rebalance with synthetic_fallback MUST be blocked 400!
            dr_synth = client.post("/api/lite/demo/rebalance", json={"dry_run": True})
            self.assertEqual(dr_synth.status_code, 400)
            self.assertIn("synthetic_fallback", dr_synth.json()["detail"])

            # P2-5 regression: creating kill-switch AFTER app startup immediately blocks Paper step!
            ks_path.write_text(json.dumps({"action": "engage"}) + "\n", encoding="utf-8")
            st_blocked = client.post("/api/lite/paper/step", json={"advance_days": 1})
            self.assertEqual(st_blocked.status_code, 409)
            self.assertEqual(st_blocked.json()["reason"], "external_kill_switch_engaged")

            # Approval & tamper invalidation & revoke
            bad_app = client.post("/api/lite/strategies/folder/core-tsmom-1d/approve", json={"confirm_text": "nope"})
            self.assertEqual(bad_app.status_code, 400)
            ok_app = client.post(
                "/api/lite/strategies/folder/core-tsmom-1d/approve",
                json={"confirm_text": "核准策略", "operator_note": "test"},
            )
            self.assertEqual(ok_app.status_code, 200)
            aid = ok_app.json()["approval"]["approval_id"]
            _, chain_ok = StrategyApprovalLedger(fake_root / "work" / "approvals.jsonl").load_records()
            self.assertTrue(chain_ok)

            p_src = fake_root / "strategies" / "core-tsmom-1d" / "strategy.py"
            p_src.write_text(p_src.read_text(encoding="utf-8") + "\n# tamper\n", encoding="utf-8")
            core_tampered = next(
                x for x in client.get("/api/lite/extensions").json()["folder_strategies"] if x["folder"] == "core-tsmom-1d"
            )
            self.assertFalse(core_tampered["approved"])
            self.assertTrue(core_tampered["hash_changed"])

            rev_ok = client.post(f"/api/lite/strategies/folder/{aid}/revoke", json={"confirm_text": "撤銷核准"})
            self.assertEqual(rev_ok.status_code, 200)


if __name__ == "__main__":
    unittest.main()
