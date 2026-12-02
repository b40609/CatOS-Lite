"""Minimal broker adapter contract, hard Live-trading lock, and local PaperBroker."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext
import hashlib
import json
from pathlib import Path
from typing import Protocol

D = Decimal
ZERO = D("0")
ONE = D("1")
BPS = D("10000")

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True

# CatOS invariant fixed tag for all OKX SPOT/SWAP orders
CATOS_ORDER_TAG = "41cb53c54d6dABDE"
ALLOWED_MODES = frozenset({"paper", "demo"})


def assert_mode_authorized(mode: str) -> None:
    """Hard lock preventing unauthorized live order transmission."""
    if mode == "live":
        raise PermissionError(
            "live_trading_not_authorized: 實盤下單尚未獲使用者授權，CatOS Lite 僅允許 paper 或已授權 demo 模式。"
        )
    if mode not in ALLOWED_MODES:
        raise ValueError(f"unsupported_mode: {mode!r}")


def make_cl_ord_id(prefix: str, inst_id: str, run_key: str, leg: str) -> str:
    """Deterministic idempotent client order id (<= 32 alphanumeric chars for OKX)."""
    raw = f"{prefix}:{inst_id}:{run_key}:{leg}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:20]
    clean_prefix = "".join(ch for ch in prefix if ch.isalnum())[:10] or "cl"
    return f"{clean_prefix}{digest}"


@dataclass(frozen=True)
class BBO:
    inst_id: str
    bid: Decimal
    ask: Decimal

    @property
    def mid(self) -> Decimal:
        with localcontext(ACCOUNTING_CTX):
            return (self.bid + self.ask) / D("2")


@dataclass(frozen=True)
class OrderResult:
    cl_ord_id: str
    inst_id: str
    side: str  # "buy" | "sell"
    order_type: str  # "post_only" | "market"
    requested_qty: Decimal
    filled_qty: Decimal
    avg_fill_px: Decimal
    fee_usdt: Decimal
    state: str  # "FILLED" | "PARTIAL" | "CANCELED" | "REJECTED" | "UNKNOWN"
    tag: str = CATOS_ORDER_TAG
    reason: str = ""


@dataclass(frozen=True)
class AccountSnapshot:
    equity_usdt: Decimal
    cash_usdt: Decimal
    positions_qty: dict[str, Decimal]  # base asset qty (>0 long, <0 short)
    mark_prices: dict[str, Decimal]


class BrokerAdapter(Protocol):
    mode: str

    def get_snapshot(self) -> AccountSnapshot: ...

    def get_bbo(self, inst_id: str) -> BBO: ...

    def place_post_only(
        self, *, inst_id: str, side: str, qty: Decimal, price: Decimal, cl_ord_id: str, reduce_only: bool = False
    ) -> OrderResult: ...

    def place_market(
        self, *, inst_id: str, side: str, qty: Decimal, cl_ord_id: str, reduce_only: bool = False
    ) -> OrderResult: ...

    def get_order(self, *, inst_id: str, cl_ord_id: str) -> OrderResult: ...

    def cancel_order(self, *, inst_id: str, cl_ord_id: str) -> OrderResult: ...


class PaperBroker:
    """Zero-network local Decimal paper broker with JSON state persistence and configurable fill rules."""

    mode = "paper"

    def __init__(
        self,
        *,
        prices: dict[str, Decimal],
        initial_cash_usdt: Decimal = D("10000"),
        state_path: Path | None = None,
        spread_bps: Decimal = D("2"),
        maker_fee: Decimal = D("0.0002"),
        taker_fee: Decimal = D("0.0005"),
        taker_slip_bps: Decimal = D("2"),
        post_only_outcomes: dict[str, str] | None = None,
    ):
        self.prices = {k: D(str(v)) for k, v in prices.items()}
        self.state_path = state_path
        self.spread_bps = spread_bps
        self.maker_fee = maker_fee
        self.taker_fee = taker_fee
        self.taker_slip_bps = taker_slip_bps
        # Optional test hook: map inst_id -> "FILLED" | "CANCELED" | "PARTIAL" | "UNKNOWN"
        self.post_only_outcomes = dict(post_only_outcomes or {})
        self.cash_usdt = initial_cash_usdt
        self.positions_qty: dict[str, Decimal] = {}
        self.orders: dict[str, OrderResult] = {}
        self.total_fees_usdt = ZERO

        if self.state_path and self.state_path.is_file():
            self._load_state()

    def _load_state(self) -> None:
        assert self.state_path is not None
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.cash_usdt = D(raw["cash_usdt"])
        self.positions_qty = {k: D(v) for k, v in raw.get("positions_qty", {}).items() if D(v) != ZERO}
        self.total_fees_usdt = D(raw.get("total_fees_usdt", "0"))

    def save_state(self) -> None:
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        snap = self.get_snapshot()
        payload = {
            "cash_usdt": str(round(self.cash_usdt, 6)),
            "equity_usdt": str(round(snap.equity_usdt, 6)),
            "total_fees_usdt": str(round(self.total_fees_usdt, 6)),
            "positions_qty": {k: str(v) for k, v in sorted(self.positions_qty.items()) if v != ZERO},
        }
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def get_snapshot(self) -> AccountSnapshot:
        with localcontext(ACCOUNTING_CTX):
            eq = self.cash_usdt
            for sym, qty in self.positions_qty.items():
                px = self.prices[sym]
                eq += qty * px
            return AccountSnapshot(
                equity_usdt=eq,
                cash_usdt=self.cash_usdt,
                positions_qty=dict(self.positions_qty),
                mark_prices=dict(self.prices),
            )

    def get_bbo(self, inst_id: str) -> BBO:
        with localcontext(ACCOUNTING_CTX):
            px = self.prices[inst_id]
            half = (self.spread_bps / BPS) / D("2")
            return BBO(inst_id=inst_id, bid=px * (ONE - half), ask=px * (ONE + half))

    def _apply_fill(self, inst_id: str, side: str, qty: Decimal, fill_px: Decimal, fee_rate: Decimal) -> Decimal:
        with localcontext(ACCOUNTING_CTX):
            signed_dq = qty if side == "buy" else -qty
            fee = qty * fill_px * fee_rate
            self.cash_usdt -= signed_dq * fill_px + fee
            self.total_fees_usdt += fee
            new_qty = self.positions_qty.get(inst_id, ZERO) + signed_dq
            if abs(new_qty) * fill_px < D("0.01"):
                self.positions_qty.pop(inst_id, None)
            else:
                self.positions_qty[inst_id] = new_qty
            return fee

    def place_post_only(
        self, *, inst_id: str, side: str, qty: Decimal, price: Decimal, cl_ord_id: str, reduce_only: bool = False
    ) -> OrderResult:
        if cl_ord_id in self.orders:
            return self.orders[cl_ord_id]
        outcome = self.post_only_outcomes.get(inst_id, "FILLED")
        with localcontext(ACCOUNTING_CTX):
            if outcome == "UNKNOWN":
                res = OrderResult(cl_ord_id, inst_id, side, "post_only", qty, ZERO, ZERO, ZERO, "UNKNOWN", reason="timeout")
            elif outcome == "CANCELED":
                # Simulates OKX Post-Only crossing the book -> immediate CANCELED
                res = OrderResult(cl_ord_id, inst_id, side, "post_only", qty, ZERO, ZERO, ZERO, "CANCELED", reason="post_only_crossed")
            elif outcome == "PARTIAL":
                fill_q = qty / D("2")
                fee = self._apply_fill(inst_id, side, fill_q, price, self.maker_fee)
                res = OrderResult(cl_ord_id, inst_id, side, "post_only", qty, fill_q, price, fee, "PARTIAL", reason="partial_fill")
            else:
                fee = self._apply_fill(inst_id, side, qty, price, self.maker_fee)
                res = OrderResult(cl_ord_id, inst_id, side, "post_only", qty, qty, price, fee, "FILLED")
        self.orders[cl_ord_id] = res
        return res

    def place_market(
        self, *, inst_id: str, side: str, qty: Decimal, cl_ord_id: str, reduce_only: bool = False
    ) -> OrderResult:
        if cl_ord_id in self.orders:
            return self.orders[cl_ord_id]
        with localcontext(ACCOUNTING_CTX):
            px = self.prices[inst_id]
            slip = self.taker_slip_bps / BPS
            fill_px = px * (ONE + slip) if side == "buy" else px * (ONE - slip)
            fee = self._apply_fill(inst_id, side, qty, fill_px, self.taker_fee)
            res = OrderResult(cl_ord_id, inst_id, side, "market", qty, qty, fill_px, fee, "FILLED")
        self.orders[cl_ord_id] = res
        return res

    def get_order(self, *, inst_id: str, cl_ord_id: str) -> OrderResult:
        return self.orders[cl_ord_id]

    def cancel_order(self, *, inst_id: str, cl_ord_id: str) -> OrderResult:
        prev = self.orders[cl_ord_id]
        if prev.state in ("FILLED", "CANCELED", "REJECTED", "UNKNOWN"):
            return prev
        canceled = OrderResult(
            cl_ord_id=prev.cl_ord_id,
            inst_id=prev.inst_id,
            side=prev.side,
            order_type=prev.order_type,
            requested_qty=prev.requested_qty,
            filled_qty=prev.filled_qty,
            avg_fill_px=prev.avg_fill_px,
            fee_usdt=prev.fee_usdt,
            state="CANCELED",
            tag=prev.tag,
            reason="canceled_for_chase",
        )
        self.orders[cl_ord_id] = canceled
        return canceled
