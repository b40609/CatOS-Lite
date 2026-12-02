"""Unit & end-to-end tests for CatOS Lite headless execution engine."""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from catos_lite import (
    AccountSnapshot,
    BBO,
    CATOS_ORDER_TAG,
    DailyBar,
    OrderResult,
    PaperBroker,
    ReconcileConfig,
    RiskState,
    TargetAllocation,
    assert_mode_authorized,
    compute_core_tsmom_1d,
    compute_donchian_ensemble_9,
    compute_spot_swap_carry_3,
    compute_xsmom_14d_stagger7,
    reconcile_targets,
)
from catos_lite.cli import main as cli_main
from catos_lite.runner import run_paper_cycle

D = Decimal
ZERO = D("0")
DAY_MS = 86_400_000


class _RejectSwapBroker(PaperBroker):
    """PaperBroker that fills SPOT buys normally but rejects SWAP shorts to trigger legging rollback."""

    def place_post_only(self, *, inst_id, side, qty, price, cl_ord_id, reduce_only=False):
        if inst_id.endswith("-SWAP") and side == "sell":
            res = OrderResult(cl_ord_id, inst_id, side, "post_only", qty, ZERO, ZERO, ZERO, "REJECTED", reason="mock_reject")
            self.orders[cl_ord_id] = res
            return res
        return super().place_post_only(
            inst_id=inst_id, side=side, qty=qty, price=price, cl_ord_id=cl_ord_id, reduce_only=reduce_only
        )

    def place_market(self, *, inst_id, side, qty, cl_ord_id, reduce_only=False):
        if inst_id.endswith("-SWAP") and side == "sell":
            res = OrderResult(cl_ord_id, inst_id, side, "market", qty, ZERO, ZERO, ZERO, "REJECTED", reason="mock_reject")
            self.orders[cl_ord_id] = res
            return res
        return super().place_market(inst_id=inst_id, side=side, qty=qty, cl_ord_id=cl_ord_id, reduce_only=reduce_only)


class CatOSLiteTests(unittest.TestCase):
    def test_live_mode_is_hard_blocked(self):
        assert_mode_authorized("paper")
        assert_mode_authorized("demo")
        with self.assertRaises(PermissionError):
            assert_mode_authorized("live")
        with self.assertRaises(ValueError):
            assert_mode_authorized("unknown_mode")

    def test_maker_chase_filled_canceled_partial_and_unknown_halt(self):
        prices = {
            "BTC-USDT-SWAP": D("100"),
            "ETH-USDT-SWAP": D("100"),
            "SOL-USDT-SWAP": D("100"),
            "XRP-USDT-SWAP": D("100"),
        }
        # 1) FILLED on Post-Only -> 1 maker order, 0 market chase
        b_ok = PaperBroker(prices=prices, initial_cash_usdt=D("10000"), post_only_outcomes={"BTC-USDT-SWAP": "FILLED"})
        out_ok = reconcile_targets(
            b_ok,
            [TargetAllocation("BTC-USDT-SWAP", D("1000"), "MAKER_CHASE", "test")],
            config=ReconcileConfig(run_key="r1"),
            risk_state=RiskState("2026-12-02", D("10000")),
        )
        self.assertFalse(out_ok.halted)
        self.assertEqual(len(out_ok.executed_orders), 1)
        self.assertEqual(out_ok.executed_orders[0].order_type, "post_only")
        self.assertEqual(out_ok.executed_orders[0].tag, CATOS_ORDER_TAG)

        # 2) Post-Only CANCELED (crossed book) -> automatic Market chase for full qty
        b_can = PaperBroker(prices=prices, initial_cash_usdt=D("10000"), post_only_outcomes={"ETH-USDT-SWAP": "CANCELED"})
        out_can = reconcile_targets(
            b_can,
            [TargetAllocation("ETH-USDT-SWAP", D("1000"), "MAKER_CHASE", "test")],
            config=ReconcileConfig(run_key="r2"),
            risk_state=RiskState("2026-12-02", D("10000")),
        )
        self.assertFalse(out_can.halted)
        self.assertEqual([o.order_type for o in out_can.executed_orders], ["post_only", "market"])
        self.assertEqual(b_can.positions_qty["ETH-USDT-SWAP"], D("10"))

        # 3) Post-Only PARTIAL (50%) -> cancel + chase ONLY remaining 50% (no double fill!)
        b_part = PaperBroker(prices=prices, initial_cash_usdt=D("10000"), post_only_outcomes={"SOL-USDT-SWAP": "PARTIAL"})
        out_part = reconcile_targets(
            b_part,
            [TargetAllocation("SOL-USDT-SWAP", D("1000"), "MAKER_CHASE", "test")],
            config=ReconcileConfig(run_key="r3"),
            risk_state=RiskState("2026-12-02", D("10000")),
        )
        self.assertFalse(out_part.halted)
        self.assertEqual(len(out_part.executed_orders), 3)  # post_only partial -> cancel -> market remaining
        self.assertEqual(out_part.executed_orders[-1].requested_qty, D("5"))
        self.assertEqual(b_part.positions_qty["SOL-USDT-SWAP"], D("10"))

        # 4) Post-Only UNKNOWN -> HALT immediately, NEVER chase or resend!
        b_unk = PaperBroker(prices=prices, initial_cash_usdt=D("10000"), post_only_outcomes={"XRP-USDT-SWAP": "UNKNOWN"})
        out_unk = reconcile_targets(
            b_unk,
            [TargetAllocation("XRP-USDT-SWAP", D("1000"), "MAKER_CHASE", "test")],
            config=ReconcileConfig(run_key="r4"),
            risk_state=RiskState("2026-12-02", D("10000")),
        )
        self.assertTrue(out_unk.halted)
        self.assertIn("unknown_post_only", out_unk.halt_reason)
        self.assertEqual(len(out_unk.executed_orders), 1)
        self.assertNotIn("XRP-USDT-SWAP", b_unk.positions_qty)

    def test_kill_switch_flattens_swap_before_spot_and_soft_latch_blocks_increase_only(self):
        prices = {"BTC-USDT": D("100"), "BTC-USDT-SWAP": D("100")}
        with tempfile.TemporaryDirectory() as td:
            ks_path = Path(td) / "kill-switch.jsonl"
            ks_path.write_text(json.dumps({"action": "engage", "reason": "test"}) + "\n", encoding="utf-8")

            broker = PaperBroker(prices=prices, initial_cash_usdt=D("10000"))
            broker.positions_qty["BTC-USDT"] = D("20")
            broker.positions_qty["BTC-USDT-SWAP"] = D("-20")
            out = reconcile_targets(
                broker,
                [TargetAllocation("BTC-USDT-SWAP", D("5000"), "TAKER", "test")],
                config=ReconcileConfig(run_key="r_kill", kill_switch_path=ks_path),
                risk_state=RiskState("2026-12-02", D("10000")),
            )
            self.assertTrue(out.kill_switch_active)
            self.assertEqual([o.inst_id for o in out.executed_orders], ["BTC-USDT-SWAP", "BTC-USDT"])
            self.assertEqual(broker.positions_qty, {})

        # Soft latch (6% daily drawdown): reversal closes old long, blocks opening new short!
        b_soft = PaperBroker(prices={"BTC-USDT-SWAP": D("100")}, initial_cash_usdt=D("8400"))
        b_soft.positions_qty["BTC-USDT-SWAP"] = D("10")  # equity = 9,400 vs baseline 10,000 (-6% >= 5% Soft)
        rs = RiskState("2026-12-02", D("10000"))
        out_soft = reconcile_targets(
            b_soft,
            [TargetAllocation("BTC-USDT-SWAP", D("-2000"), "TAKER", "test")],
            config=ReconcileConfig(run_key="r_soft"),
            risk_state=rs,
        )
        self.assertTrue(out_soft.soft_latched)
        self.assertFalse(out_soft.hard_latched)
        self.assertEqual(len(out_soft.executed_orders), 1)
        self.assertEqual(out_soft.executed_orders[0].side, "sell")
        self.assertEqual(b_soft.positions_qty, {})  # closed long, blocked short open!
        self.assertIn("BTC-USDT-SWAP:soft_latched_blocked_reversal_open", out_soft.skipped)

    def test_carry_legging_rollback_sells_excess_spot_when_swap_fails(self):
        prices = {"DOGE-USDT": D("1"), "DOGE-USDT-SWAP": D("1")}
        broker = _RejectSwapBroker(prices=prices, initial_cash_usdt=D("10000"))
        targets = compute_spot_swap_carry_3(
            equity_usdt=D("3000"),
            funding_30d_pct_by_coin={"DOGE": D("0.80")},
            coins=("DOGE",),
        )
        out = reconcile_targets(
            broker,
            targets,
            config=ReconcileConfig(run_key="r_rb"),
            risk_state=RiskState("2026-12-02", D("10000")),
        )
        self.assertFalse(out.halted)
        self.assertTrue(any(a.startswith("LEGGED_ROLLBACK:DOGE") for a in out.alerts))
        # Spot was immediately sold back so zero unhedged DOGE remains!
        self.assertEqual(broker.positions_qty.get("DOGE-USDT", ZERO), ZERO)
        self.assertEqual(broker.positions_qty.get("DOGE-USDT-SWAP", ZERO), ZERO)

    def test_four_strategies_math_and_safety_valve(self):
        # 1) Core TSMOM 1D uptrend -> positive capped target <= 0.45x equity
        uptrend = [D("100") + D(i) * D("0.5") for i in range(400)]
        ts = compute_core_tsmom_1d(uptrend, equity_usdt=D("10000"))
        self.assertEqual(len(ts), 1)
        self.assertGreater(ts[0].target_notional_usdt, ZERO)
        self.assertLessEqual(ts[0].target_notional_usdt, D("4500"))

        # 2) Donchian 9-period ensemble uptrend -> positive TAKER target
        bars = [
            DailyBar(i * DAY_MS, D("100") + D(i * 3), D("102") + D(i * 3), D("99") + D(i * 3), D("102") + D(i * 3))
            for i in range(280)
        ]
        de = compute_donchian_ensemble_9({"BTC-USDT-SWAP": bars}, equity_usdt=D("10000"), coins=("BTC-USDT-SWAP",))
        self.assertEqual(de[0].exec_mode, "TAKER")
        self.assertGreater(de[0].target_notional_usdt, ZERO)

        # 3) XSMOM 14D 7-tranche stagger updates only 1/7 slot on day 2
        coins = ("A-USDT-SWAP", "B-USDT-SWAP", "C-USDT-SWAP", "D-USDT-SWAP")
        closes_day1 = {
            "A-USDT-SWAP": [D("100") + D(i) * D("2") for i in range(40)],
            "B-USDT-SWAP": [D("100") + D(i) * D("1") for i in range(40)],
            "C-USDT-SWAP": [D("100") - D(i) * D("0.5") for i in range(40)],
            "D-USDT-SWAP": [D("100") - D(i) * D("1") for i in range(40)],
        }
        t1, tr1 = compute_xsmom_14d_stagger7(
            closes_day1, equity_usdt=D("10000"), prev_tranches=None, day_slot=0, coins=coins
        )
        self.assertEqual(len(tr1), 7)
        t1_map = {x.inst_id: x.target_notional_usdt for x in t1}
        self.assertGreater(t1_map["A-USDT-SWAP"], ZERO)
        self.assertLess(t1_map["D-USDT-SWAP"], ZERO)

        # Flip winner/loser on day 2 -> only slot 1 flips, so A stays net long (6/7 old vs 1/7 new)!
        closes_day2 = {
            "A-USDT-SWAP": closes_day1["D-USDT-SWAP"],
            "B-USDT-SWAP": closes_day1["C-USDT-SWAP"],
            "C-USDT-SWAP": closes_day1["B-USDT-SWAP"],
            "D-USDT-SWAP": closes_day1["A-USDT-SWAP"],
        }
        t2, tr2 = compute_xsmom_14d_stagger7(
            closes_day2, equity_usdt=D("10000"), prev_tranches=tr1, day_slot=1, coins=coins
        )
        t2_map = {x.inst_id: x.target_notional_usdt for x in t2}
        self.assertGreater(t2_map["A-USDT-SWAP"], ZERO)
        self.assertLess(t2_map["A-USDT-SWAP"], t1_map["A-USDT-SWAP"])

        # 4) Carry safety valve stops coin when trailing 30D funding <= -0.50%
        ct = compute_spot_swap_carry_3(
            equity_usdt=D("9000"),
            funding_30d_pct_by_coin={"BTC": D("0.40"), "DOGE": D("-0.60"), "LINK": D("0.20")},
        )
        c_map = {x.inst_id: x.target_notional_usdt for x in ct}
        self.assertEqual(c_map["BTC-USDT"], D("2850.00"))
        self.assertEqual(c_map["BTC-USDT-SWAP"], D("-2850.00"))
        self.assertEqual(c_map["DOGE-USDT"], ZERO)
        self.assertEqual(c_map["DOGE-USDT-SWAP"], ZERO)

    def test_reconciler_reduces_first_and_respects_buffer(self):
        prices = {"BTC-USDT-SWAP": D("100"), "ETH-USDT-SWAP": D("100")}
        broker = PaperBroker(prices=prices, initial_cash_usdt=D("10000"))
        broker.positions_qty["BTC-USDT-SWAP"] = D("20")  # 2000 -> target 1000 (reduce)
        broker.positions_qty["ETH-USDT-SWAP"] = D("10")  # 1000 -> target 1050 (+5% < 15% buffer -> skip!)
        targets = [
            TargetAllocation("BTC-USDT-SWAP", D("1000"), "TAKER", "t"),
            TargetAllocation("ETH-USDT-SWAP", D("1050"), "TAKER", "t"),
        ]
        out = reconcile_targets(
            broker, targets, config=ReconcileConfig(run_key="r_buf"), risk_state=RiskState("2026-12-02", D("10000"))
        )
        self.assertEqual([o.inst_id for o in out.executed_orders], ["BTC-USDT-SWAP"])
        self.assertIn("ETH-USDT-SWAP:within_buffer", out.skipped)

    def test_end_to_end_cli_on_real_local_okx_data_if_present(self):
        data_dir = Path("data/okx/btcdom-research")
        if not (data_dir / "BTC-USDT-SWAP" / "candles_4h.csv").is_file():
            self.skipTest("local OKX research dataset not present")
        with tempfile.TemporaryDirectory() as td:
            wdir = Path(td) / "lite-paper"
            # 1) Dry-run plan writes nothing
            rc_plan = cli_main(["plan", "--data-dir", str(data_dir), "--work-dir", str(wdir), "--kill-switch", ""])
            self.assertEqual(rc_plan, 0)
            self.assertFalse((wdir / "directional" / "paper_state.json").exists())
            self.assertFalse((wdir / "carry" / "paper_state.json").exists())

            # 2) First paper-run executes both independent sub-account sleeves (directional + carry)
            digest1, outs1 = run_paper_cycle(data_dir=data_dir, work_dir=wdir, initial_cash_usdt=D("10000"))
            self.assertFalse(outs1["directional"].halted)
            self.assertFalse(outs1["carry"].halted)
            self.assertGreater(len(outs1["directional"].executed_orders), 0)
            self.assertEqual(len(outs1["carry"].executed_orders), 6)  # 3 coins x (spot + swap)
            self.assertTrue((wdir / "directional" / "paper_state.json").is_file())
            self.assertTrue((wdir / "carry" / "paper_state.json").is_file())
            self.assertTrue((wdir / "carry" / "audit.jsonl").is_file())
            self.assertIn("CatOS Lite", digest1)

            # 3) Immediate second paper-run on same day is 100% idempotent (0 new trades on both sleeves!)
            _, outs2 = run_paper_cycle(data_dir=data_dir, work_dir=wdir, initial_cash_usdt=D("10000"))
            self.assertFalse(outs2["directional"].halted)
            self.assertFalse(outs2["carry"].halted)
            self.assertEqual(len(outs2["directional"].executed_orders), 0)
            self.assertEqual(len(outs2["carry"].executed_orders), 0)

            # 4) CLI status works
            self.assertEqual(cli_main(["status", "--work-dir", str(wdir)]), 0)


if __name__ == "__main__":
    unittest.main()
