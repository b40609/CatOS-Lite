"""Standalone OKX Demo (Simulated Trading) Broker & Execution Service for CatOS-Lite.

Hard safety invariants (hardened per Opus 5.5 xhigh cross-model verification Round 1):
  1. `x-simulated-trading: 1` is unconditionally injected into every HTTP request;
     there is NO switch to disable it and NO live trading mode (`live` is hard-locked).
  2. Credentials are loaded from outside the repo (`CATOS_OKX_DEMO_CREDENTIALS`,
     `~/.catos/okx-demo.json`, or `~/Desktop/OKX_API.txt`) and NEVER printed,
     logged, returned over HTTP, or persisted in SQLite.
  3. Strict endpoint allowlist (no withdrawal, no transfer, no account mode mutation).
  4. Definite business rejections (HTTP 200 + 51xxx sCode) are strictly separated from
     system/timeout errors (50xxx / HTTP 5xx / network errors): ambiguous errors ALWAYS
     query `clOrdId` first and return `UNKNOWN` (halt without resend) if unresolved.
  5. Cancel MUST confirm terminal state (`FILLED` / `CANCELED` / `REJECTED`); still-`LIVE`
     after cancel returns `UNKNOWN` so reconciler NEVER double-fills via chase market order.
  6. Persistent Taipei-day (`UTC+8`) baseline & `-20%` disaster stop-new-entries latch in SQLite.
  7. Stress gate NEVER blocks reductions/exits: first scales new risk proportionally down to fit
     available USDT margin (preventing idle capital), and if still blocked runs reduce-only.
  8. Refuses `synthetic_fallback` or stale (> 2 days) signals for Demo order execution; supports
     live public-endpoint 1Dutc candle/funding refresh from OKX.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, FloatOperation, InvalidOperation, ROUND_DOWN, ROUND_HALF_EVEN, localcontext
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import threading
import time
from typing import Any, Callable, Protocol
from urllib.parse import urlencode

from .broker import (
    BBO,
    CATOS_ORDER_TAG,
    AccountSnapshot,
    OrderResult,
    assert_mode_authorized,
    make_cl_ord_id,
)
from .config import STRATEGY_IDS, LitePortfolioConfig
from .ledger import DAY_MS, MarketSeriesStore
from .reconciler import (
    ReconcileConfig,
    RiskState,
    _execute_maker_chase,
    is_kill_switch_engaged,
    reconcile_targets,
)
from .risk import evaluate_config_and_stress
from .strategies import ALL_10_SWAPS, CARRY_3_COINS, DailyBar, TargetAllocation

D = Decimal
ZERO = D("0")
ONE = D("1")
TWO = D("2")
HUNDRED = D("100")
TAIPEI_TZ = timezone(timedelta(hours=8))

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True

DEMO_HOST = "openapi.okx.com"
CREDENTIALS_ENV = "CATOS_OKX_DEMO_CREDENTIALS"
MIN_INTERVAL_S = 0.25
TIMEOUT_S = 12.0
MAX_BODY = 2_000_000

_GET_PATHS = frozenset(
    (
        "/api/v5/public/time",
        "/api/v5/public/instruments",
        "/api/v5/public/mark-price",
        "/api/v5/public/funding-rate-history",
        "/api/v5/market/ticker",
        "/api/v5/market/tickers",
        "/api/v5/market/candles",
        "/api/v5/account/config",
        "/api/v5/account/balance",
        "/api/v5/account/positions",
        "/api/v5/account/bills",
        "/api/v5/trade/order",
        "/api/v5/trade/orders-pending",
        "/api/v5/trade/fills",
    )
)
_POST_PATHS = frozenset(
    (
        "/api/v5/trade/order",
        "/api/v5/trade/cancel-order",
        "/api/v5/account/set-leverage",
    )
)
_PUBLIC_PREFIXES = ("/api/v5/public/", "/api/v5/market/")
_INST_RE = re.compile(r"^[A-Z0-9]{2,16}-USDT(-SWAP)?$")
_CL_ORD_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")

_CRED_LABELS = {
    "apikey": "api_key",
    "okxapikey": "api_key",
    "secret": "secret",
    "secretkey": "secret",
    "apisecret": "secret",
    "okxsecretkey": "secret",
    "passphrase": "passphrase",
    "apipassphrase": "passphrase",
    "okxpassphrase": "passphrase",
}
_CRED_LINE_RE = re.compile(r"\s*([^:=：]+?)\s*[:=：]\s*(.+?)\s*$")


class DemoBrokerError(Exception):
    """Sanitized error that NEVER exposes credentials or raw headers."""


class OkxDemoApiError(DemoBrokerError):
    def __init__(self, code: str, msg: str, *, http_status: int = 200, outer_code: str = "", s_code: str = ""):
        super().__init__(f"OKX Demo 回應錯誤 {code}：{msg}")
        self.code = code
        self.msg = msg
        self.http_status = http_status
        self.outer_code = outer_code
        self.s_code = s_code

    @property
    def is_definite_business_reject(self) -> bool:
        """True ONLY for explicit HTTP 200 OKX order business rejections (sCode 51xxx, never 50xxx/5xx)."""
        return (
            self.http_status == 200
            and self.outer_code == "1"
            and self.s_code.startswith("51")
            and len(self.s_code) == 5
        )


@dataclass(frozen=True, repr=False)
class DemoCredentials:
    api_key: str
    secret: str
    passphrase: str

    def __post_init__(self) -> None:
        for val in (self.api_key, self.secret, self.passphrase):
            if type(val) is not str or not (1 <= len(val) <= 512) or any(not (33 <= ord(c) <= 126) for c in val):
                raise DemoBrokerError("金鑰檔格式不正確（欄位須為非空、無空白的可見英數字串）")

    def __repr__(self) -> str:
        return "DemoCredentials(<redacted>)"


@dataclass(frozen=True)
class InstrumentSpec:
    inst_id: str
    inst_type: str  # "SPOT" | "SWAP"
    ct_val: Decimal
    lot_sz: Decimal
    min_sz: Decimal
    tick_sz: Decimal


@dataclass(frozen=True)
class QuantizedOrder:
    inst_id: str
    inst_type: str
    okx_sz: Decimal  # contracts for SWAP, base coin for SPOT
    base_qty: Decimal  # base coin equivalent
    notional_usdt: Decimal  # rounded 2dp for UI display
    exact_notional_usdt: Decimal  # full precision to avoid double-flooring drift in reconciler
    feasible: bool
    reason: str = ""


class HttpSender(Protocol):
    def send(self, method: str, target: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
        """Execute one HTTP request without retry or redirect."""


class DirectHttpsSender:
    """Direct TLS connection to openapi.okx.com (no env proxy, no cookies)."""

    def send(self, method: str, target: str, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
        conn = http.client.HTTPSConnection(
            DEMO_HOST, 443, timeout=TIMEOUT_S, context=ssl.create_default_context()
        )
        try:
            conn.request(method, target, body=body or None, headers=headers)
            resp = conn.getresponse()
            data = resp.read(MAX_BODY + 1)
            if len(data) > MAX_BODY:
                raise DemoBrokerError("OKX Demo 回應超過大小上限，已中止")
            return resp.status, data
        except DemoBrokerError:
            raise
        except Exception as exc:
            raise DemoBrokerError(f"連線 OKX Demo 失敗（{type(exc).__name__}）") from None
        finally:
            conn.close()


def _taipei_today(now_utc: datetime | None = None) -> str:
    dt = now_utc or datetime.now(timezone.utc)
    return dt.astimezone(TAIPEI_TZ).strftime("%Y-%m-%d")


def resolve_credentials_path() -> Path:
    raw = os.environ.get(CREDENTIALS_ENV)
    if raw:
        return Path(raw)
    primary = Path.home() / ".catos" / "okx-demo.json"
    desktop = Path.home() / "Desktop" / "OKX_API.txt"
    return desktop if (not primary.exists() and desktop.exists()) else primary


def _parse_text_credentials(text: str, path: Path) -> list[DemoCredentials]:
    sets: list[dict[str, str]] = []
    for line in text.splitlines():
        m = _CRED_LINE_RE.match(line)
        if not m:
            continue
        key = _CRED_LABELS.get(re.sub(r"[ _-]", "", m.group(1)).lower())
        if key is None:
            continue
        val = m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key == "api_key":
            sets.append({})
        elif not sets:
            raise DemoBrokerError(f"金鑰檔格式錯誤：{key} 出現在 apikey 之前（{path.name}）")
        if key in sets[-1]:
            raise DemoBrokerError(f"金鑰檔同一組出現重複欄位 {key}（{path.name}）")
        sets[-1][key] = val
    if not sets:
        raise DemoBrokerError(f"金鑰檔內找不到 apikey 欄位（{path.name}）")
    for idx, entry in enumerate(sets, 1):
        if set(entry) != {"api_key", "secret", "passphrase"}:
            raise DemoBrokerError(f"金鑰檔第 {idx} 組缺少必要欄位（{path.name}）")
    return [DemoCredentials(e["api_key"], e["secret"], e["passphrase"]) for e in sets]


def load_demo_credential_sets(path: Path | None = None) -> tuple[list[DemoCredentials], Path]:
    resolved = Path(path) if path is not None else resolve_credentials_path()
    try:
        raw = resolved.read_bytes()
    except FileNotFoundError:
        raise DemoBrokerError(f"找不到 OKX Demo 金鑰檔：{resolved}") from None
    except OSError:
        raise DemoBrokerError(f"無法讀取 OKX Demo 金鑰檔：{resolved}") from None
    if len(raw) > 16384:
        raise DemoBrokerError(f"金鑰檔體積異常，已拒絕讀取：{resolved.name}")
    try:
        text = raw.decode("utf-16") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise DemoBrokerError(f"金鑰檔編碼非 UTF-8/UTF-16：{resolved.name}") from None
    if text.lstrip().startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            raise DemoBrokerError(f"金鑰檔 JSON 解析失敗：{resolved.name}") from None
        if not isinstance(obj, dict) or set(obj) != {"api_key", "secret", "passphrase"}:
            raise DemoBrokerError(f"JSON 金鑰檔須剛好包含 api_key、secret、passphrase（{resolved.name}）")
        return [DemoCredentials(obj["api_key"], obj["secret"], obj["passphrase"])], resolved
    return _parse_text_credentials(text, resolved), resolved


def _iso_stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sign_okx(secret: str, timestamp: str, method: str, target: str, body: str) -> str:
    digest = hmac.new(secret.encode("ascii"), (timestamp + method + target + body).encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _dec(val: Any, default: Decimal = ZERO) -> Decimal:
    if val in (None, ""):
        return default
    try:
        d = D(str(val))
    except InvalidOperation:
        raise DemoBrokerError(f"OKX 數值欄位格式錯誤：{val!r}") from None
    if not d.is_finite():
        raise DemoBrokerError("OKX 數值欄位非有限數字")
    return d


def _fmt_dec(val: Decimal) -> str:
    with localcontext(ACCOUNTING_CTX):
        s = format(val.normalize(), "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s or "0"


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Strictly floor positive value down to integer multiple of step (tolerant only to 1e-9 division dust)."""
    with localcontext(ACCOUNTING_CTX):
        if value <= ZERO or step <= ZERO:
            return ZERO
        units = ((value / step) + D("1e-9")).to_integral_value(rounding=ROUND_DOWN)
        return units * step


def align_price_to_tick(price: Decimal, tick_sz: Decimal, side: str) -> Decimal:
    with localcontext(ACCOUNTING_CTX):
        if price <= ZERO or tick_sz <= ZERO:
            return price
        steps = (price / tick_sz).to_integral_value(rounding=ROUND_DOWN)
        aligned = steps * tick_sz
        if side == "sell" and aligned < price:
            aligned += tick_sz
        return aligned


def quantize_single_order(spec: InstrumentSpec, base_qty: Decimal, mark_px: Decimal) -> QuantizedOrder:
    with localcontext(ACCOUNTING_CTX):
        if base_qty <= ZERO or mark_px <= ZERO:
            return QuantizedOrder(spec.inst_id, spec.inst_type, ZERO, ZERO, ZERO, ZERO, False, "zero_qty_or_price")
        if spec.inst_type == "SWAP":
            raw_contracts = base_qty / spec.ct_val
            contracts = floor_to_step(raw_contracts, spec.lot_sz)
            if contracts < spec.min_sz:
                return QuantizedOrder(
                    spec.inst_id,
                    "SWAP",
                    ZERO,
                    ZERO,
                    ZERO,
                    ZERO,
                    False,
                    f"below_min_sz (need >= {spec.min_sz} contracts = {round(spec.min_sz * spec.ct_val * mark_px, 2)} U)",
                )
            eff_base = contracts * spec.ct_val
            exact_n = eff_base * mark_px
            return QuantizedOrder(spec.inst_id, "SWAP", contracts, eff_base, round(exact_n, 2), exact_n, True)
        sp_qty = floor_to_step(base_qty, spec.lot_sz)
        if sp_qty < spec.min_sz:
            return QuantizedOrder(
                spec.inst_id,
                "SPOT",
                ZERO,
                ZERO,
                ZERO,
                ZERO,
                False,
                f"below_min_sz (need >= {spec.min_sz} base = {round(spec.min_sz * mark_px, 2)} U)",
            )
        exact_n = sp_qty * mark_px
        return QuantizedOrder(spec.inst_id, "SPOT", sp_qty, sp_qty, round(exact_n, 2), exact_n, True)


def align_carry_pair_orders(
    spot_spec: InstrumentSpec,
    swap_spec: InstrumentSpec,
    *,
    target_notional_usdt: Decimal,
    spot_px: Decimal,
    swap_px: Decimal,
    max_imbalance_pct: Decimal = D("5.0"),
) -> tuple[QuantizedOrder, QuantizedOrder, bool, str]:
    """Quantize paired Spot + Swap carry legs DOWN together with exact precision."""
    with localcontext(ACCOUNTING_CTX):
        if target_notional_usdt <= ZERO or spot_px <= ZERO or swap_px <= ZERO:
            empty_sp = QuantizedOrder(spot_spec.inst_id, "SPOT", ZERO, ZERO, ZERO, ZERO, False, "zero_target")
            empty_sw = QuantizedOrder(swap_spec.inst_id, "SWAP", ZERO, ZERO, ZERO, ZERO, False, "zero_target")
            return empty_sp, empty_sw, False, "zero_target"

        raw_sw_base = target_notional_usdt / swap_px
        q_sw = quantize_single_order(swap_spec, raw_sw_base, swap_px)
        if not q_sw.feasible:
            empty_sp = QuantizedOrder(spot_spec.inst_id, "SPOT", ZERO, ZERO, ZERO, ZERO, False, q_sw.reason)
            return empty_sp, q_sw, False, f"swap_infeasible:{q_sw.reason}"

        q_sp = quantize_single_order(spot_spec, q_sw.base_qty, spot_px)
        if not q_sp.feasible:
            return q_sp, q_sw, False, f"spot_infeasible:{q_sp.reason}"

        # Re-align SWAP down if SPOT lotSz caused base_qty to shrink slightly
        if q_sp.base_qty < q_sw.base_qty:
            q_sw = quantize_single_order(swap_spec, q_sp.base_qty, swap_px)
            if not q_sw.feasible:
                return q_sp, q_sw, False, f"swap_realign_infeasible:{q_sw.reason}"

        max_leg = max(q_sp.exact_notional_usdt, q_sw.exact_notional_usdt)
        imb_pct = (
            abs(q_sp.exact_notional_usdt - q_sw.exact_notional_usdt) / max_leg * HUNDRED
            if max_leg > ZERO
            else ZERO
        )
        if imb_pct > max_imbalance_pct:
            return q_sp, q_sw, False, f"imbalance_too_high:{round(imb_pct, 2)}%"
        return q_sp, q_sw, True, "ok"


class OkxDemoBroker:
    """Live-locked OKX Demo REST v5 broker implementing BrokerAdapter + real bills reconciliation."""

    mode = "demo"

    def __init__(
        self,
        credentials: DemoCredentials,
        *,
        td_mode: str = "cross",
        contract_leverage: Decimal = D("3"),
        sender: HttpSender | None = None,
        clock_ms: Callable[[], int] | None = None,
        sleep: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] | None = None,
        post_only_wait_s: float = 2.0,
    ):
        assert_mode_authorized(self.mode)
        if td_mode not in ("cross", "isolated"):
            raise DemoBrokerError(f"不支援的保證金模式：{td_mode}")
        self._credentials = credentials
        self.td_mode = td_mode
        self.contract_leverage = contract_leverage
        self._sender = sender if sender is not None else DirectHttpsSender()
        self._clock_ms = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self._sleep = sleep or time.sleep
        self._monotonic = monotonic or time.monotonic
        self._post_only_wait_s = max(0.0, float(post_only_wait_s))
        self._gate = threading.Lock()
        self._last_req: float | None = None
        self._specs: dict[str, InstrumentSpec] = {}
        self._leverage_set: set[tuple[str, str, str]] = set()

    def __repr__(self) -> str:
        return f"OkxDemoBroker(mode=demo, td_mode={self.td_mode})"

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        allowed = _GET_PATHS if method == "GET" else _POST_PATHS if method == "POST" else frozenset()
        if path not in allowed:
            raise DemoBrokerError(f"端點不在白名單：{method} {path}")
        target = path + ("?" + urlencode(params) if params else "")
        body = json.dumps(payload, separators=(",", ":")) if payload is not None else ""
        # HARD INVARIANT: x-simulated-trading: 1 is unconditionally set on every request!
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-simulated-trading": "1",
        }
        is_private = not path.startswith(_PUBLIC_PREFIXES)
        with self._gate:
            if self._last_req is not None:
                wait = MIN_INTERVAL_S - (self._monotonic() - self._last_req)
                if wait > 0:
                    self._sleep(wait)
            if is_private:
                stamp = _iso_stamp(self._clock_ms())
                headers.update(
                    {
                        "OK-ACCESS-KEY": self._credentials.api_key,
                        "OK-ACCESS-PASSPHRASE": self._credentials.passphrase,
                        "OK-ACCESS-TIMESTAMP": stamp,
                        "OK-ACCESS-SIGN": _sign_okx(self._credentials.secret, stamp, method, target, body),
                    }
                )
            try:
                status, raw = self._sender.send(method, target, headers, body.encode("utf-8"))
            except DemoBrokerError:
                raise
            except Exception as exc:
                raise DemoBrokerError(f"OKX Demo 請求失敗（{type(exc).__name__}）") from None
            finally:
                self._last_req = self._monotonic()

        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            raise DemoBrokerError(f"OKX Demo 回應非有效 JSON（HTTP {status}）") from None
        if not isinstance(parsed, dict):
            raise DemoBrokerError("OKX Demo 回應結構異常")
        outer_code = str(parsed.get("code", ""))
        if status >= 400 or outer_code != "0":
            msg = str(parsed.get("msg", ""))
            s_code = ""
            s_msg = ""
            data_list = parsed.get("data")
            if isinstance(data_list, list) and data_list and isinstance(data_list[0], dict):
                s_code = str(data_list[0].get("sCode", ""))
                s_msg = str(data_list[0].get("sMsg", ""))
            if s_code and s_code != "0":
                raise OkxDemoApiError(
                    s_code,
                    s_msg or msg,
                    http_status=status,
                    outer_code=outer_code,
                    s_code=s_code,
                )
            raise OkxDemoApiError(
                outer_code or str(status),
                msg,
                http_status=status,
                outer_code=outer_code,
                s_code="",
            )
        data = parsed.get("data", [])
        return data if isinstance(data, list) else []

    def get_account_config(self) -> dict[str, Any]:
        rows = self._request("GET", "/api/v5/account/config")
        if not rows:
            raise DemoBrokerError("OKX account/config 回應為空")
        row = rows[0]
        return {
            "label": str(row.get("label", "")),
            "acctLv": str(row.get("acctLv", "")),
            "posMode": str(row.get("posMode", "")),
            "perm": str(row.get("perm", "")),
            "uid": str(row.get("uid", ""))[-4:],
            "level": str(row.get("level", "")),
        }

    def load_instruments(self, inst_ids: list[str] | None = None) -> dict[str, InstrumentSpec]:
        want = set(inst_ids or (list(ALL_10_SWAPS) + [f"{c}-USDT" for c in CARRY_3_COINS]))
        need_types = set()
        for sym in want:
            if sym not in self._specs:
                need_types.add("SWAP" if sym.endswith("-SWAP") else "SPOT")
        for itype in sorted(need_types):
            rows = self._request("GET", "/api/v5/public/instruments", params={"instType": itype})
            for r in rows:
                iid = str(r.get("instId", ""))
                if iid not in want:
                    continue
                self._specs[iid] = InstrumentSpec(
                    inst_id=iid,
                    inst_type=itype,
                    ct_val=ONE if itype == "SPOT" else _dec(r.get("ctVal"), ONE),
                    lot_sz=_dec(r.get("lotSz"), D("0.0001")),
                    min_sz=_dec(r.get("minSz"), D("0.0001")),
                    tick_sz=_dec(r.get("tickSz"), D("0.0001")),
                )
        return {k: self._specs[k] for k in sorted(want) if k in self._specs}

    def get_spec(self, inst_id: str) -> InstrumentSpec:
        if inst_id not in self._specs:
            self.load_instruments([inst_id])
        if inst_id not in self._specs:
            raise DemoBrokerError(f"找不到 OKX 商品規格：{inst_id}")
        return self._specs[inst_id]

    def ensure_leverage(self, inst_id: str) -> None:
        if not inst_id.endswith("-SWAP"):
            return
        lev_str = _fmt_dec(self.contract_leverage)
        key = (inst_id, self.td_mode, lev_str)
        if key in self._leverage_set:
            return
        self._request(
            "POST",
            "/api/v5/account/set-leverage",
            payload={"instId": inst_id, "lever": lev_str, "mgnMode": self.td_mode},
        )
        self._leverage_set.add(key)

    def get_balance_summary(self) -> dict[str, Any]:
        rows = self._request("GET", "/api/v5/account/balance")
        if not rows:
            raise DemoBrokerError("OKX account/balance 回應為空")
        top = rows[0]
        total_eq = _dec(top.get("totalEq"), ZERO)
        details: dict[str, dict[str, Decimal]] = {}
        for d in top.get("details", []) or []:
            ccy = str(d.get("ccy", ""))
            if not ccy:
                continue
            details[ccy] = {
                "eq": _dec(d.get("eq"), ZERO),
                "cash_bal": _dec(d.get("cashBal"), ZERO),
                "avail_bal": _dec(d.get("availBal"), ZERO),
                "avail_eq": _dec(d.get("availEq"), ZERO),
                "eq_usd": _dec(d.get("eqUsd"), ZERO),
                "frozen_bal": _dec(d.get("frozenBal"), ZERO),
            }
        usdt = details.get(
            "USDT",
            {"eq": ZERO, "cash_bal": ZERO, "avail_bal": ZERO, "avail_eq": ZERO, "eq_usd": ZERO, "frozen_bal": ZERO},
        )
        return {
            "total_eq_usd": total_eq,
            "usdt_eq": usdt["eq"],
            "usdt_avail": usdt["avail_bal"],
            "usdt_cash_bal": usdt["cash_bal"],
            "details": details,
        }

    def get_raw_positions(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v5/account/positions", params={"instType": "SWAP"})

    def get_pending_orders(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v5/trade/orders-pending")

    def get_funding_bills(self, limit: int = 100, max_pages: int = 3) -> list[dict[str, Any]]:
        """Paginated real OKX funding fee settlement bills (type=8) up to max_pages * 100 rows."""
        page_size = max(1, min(100, int(limit)))
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        after_id: str | None = None

        for _ in range(max(1, int(max_pages))):
            params = {"instType": "SWAP", "type": "8", "limit": str(page_size)}
            if after_id:
                params["after"] = after_id
            rows = self._request("GET", "/api/v5/account/bills", params=params)
            if not rows:
                break
            added_this_page = 0
            for r in rows:
                bid = str(r.get("billId", ""))
                if not bid or bid in seen:
                    continue
                seen.add(bid)
                added_this_page += 1
                out.append(
                    {
                        "bill_id": bid,
                        "ts_ms": int(r.get("ts", "0") or "0"),
                        "inst_id": str(r.get("instId", "")),
                        "ccy": str(r.get("ccy", "USDT")),
                        "pnl": str(_dec(r.get("pnl"), ZERO)),
                        "bal_chg": str(_dec(r.get("balChg"), ZERO)),
                        "fee": str(_dec(r.get("fee"), ZERO)),
                        "sub_type": str(r.get("subType", "")),
                    }
                )
            if len(rows) < page_size or added_this_page == 0:
                break
            after_id = str(rows[-1].get("billId", "")) or None
            if not after_id:
                break
        return out

    def get_bbo(self, inst_id: str) -> BBO:
        if not _INST_RE.match(inst_id):
            raise DemoBrokerError(f"不合法商品代碼：{inst_id}")
        rows = self._request("GET", "/api/v5/market/ticker", params={"instId": inst_id})
        if not rows:
            raise DemoBrokerError(f"讀不到 {inst_id} 盤口報價")
        r = rows[0]
        bid = _dec(r.get("bidPx"), ZERO)
        ask = _dec(r.get("askPx"), ZERO)
        last = _dec(r.get("last"), ZERO)
        if bid <= ZERO:
            bid = last
        if ask <= ZERO:
            ask = last
        if bid <= ZERO or ask <= ZERO:
            raise DemoBrokerError(f"{inst_id} 盤口報價異常")
        return BBO(inst_id=inst_id, bid=bid, ask=ask)

    def get_snapshot(self) -> AccountSnapshot:
        with localcontext(ACCOUNTING_CTX):
            bal = self.get_balance_summary()
            raw_pos = self.get_raw_positions()
            all_want = list(ALL_10_SWAPS) + [f"{c}-USDT" for c in CARRY_3_COINS]
            specs = self.load_instruments(all_want)

            positions_qty: dict[str, Decimal] = {}
            mark_prices: dict[str, Decimal] = {}

            for p in raw_pos:
                iid = str(p.get("instId", ""))
                pos_contracts = _dec(p.get("pos"), ZERO)
                if pos_contracts == ZERO:
                    continue
                spec = specs.get(iid) or self.get_spec(iid)
                positions_qty[iid] = pos_contracts * spec.ct_val
                mpx = _dec(p.get("markPx"), ZERO)
                if mpx > ZERO:
                    mark_prices[iid] = mpx

            for coin in CARRY_3_COINS:
                det = bal["details"].get(coin)
                if det and det["cash_bal"] > ZERO and det["eq_usd"] >= ONE:
                    positions_qty[f"{coin}-USDT"] = det["cash_bal"]

            for itype in ("SWAP", "SPOT"):
                trows = self._request("GET", "/api/v5/market/tickers", params={"instType": itype})
                for tr in trows:
                    iid = str(tr.get("instId", ""))
                    if iid in all_want or iid in positions_qty:
                        px = _dec(tr.get("last"), ZERO)
                        if px > ZERO:
                            mark_prices[iid] = px

            return AccountSnapshot(
                equity_usdt=bal["total_eq_usd"],
                cash_usdt=bal["usdt_avail"],
                positions_qty=positions_qty,
                mark_prices=mark_prices,
            )

    def _query_order_result(
        self,
        inst_id: str,
        cl_ord_id: str,
        fallback_side: str,
        fallback_type: str,
        req_base_qty: Decimal,
    ) -> OrderResult:
        rows = self._request("GET", "/api/v5/trade/order", params={"instId": inst_id, "clOrdId": cl_ord_id})
        if not rows:
            return OrderResult(
                cl_ord_id, inst_id, fallback_side, fallback_type, req_base_qty, ZERO, ZERO, ZERO, "UNKNOWN", reason="order_not_found"
            )
        r = rows[0]
        spec = self.get_spec(inst_id)
        # Keep LIVE distinct from PARTIAL so cancel_order verifies terminal state before chase!
        st_map = {
            "filled": "FILLED",
            "partially_filled": "PARTIAL",
            "canceled": "CANCELED",
            "mmp_canceled": "CANCELED",
            "live": "LIVE",
        }
        okx_state = str(r.get("state", "")).lower()
        state = st_map.get(okx_state, "UNKNOWN")
        acc_sz = _dec(r.get("accFillSz"), ZERO)
        filled_base = acc_sz * spec.ct_val if spec.inst_type == "SWAP" else acc_sz
        avg_px = _dec(r.get("avgPx"), ZERO)
        fee_raw = _dec(r.get("fee"), ZERO)
        fee_ccy = str(r.get("feeCcy", "USDT"))
        fee_usdt = abs(fee_raw) if fee_ccy == "USDT" else (abs(fee_raw) * avg_px if avg_px > ZERO else ZERO)
        return OrderResult(
            cl_ord_id=cl_ord_id,
            inst_id=inst_id,
            side=str(r.get("side", fallback_side)),
            order_type=fallback_type,
            requested_qty=req_base_qty,
            filled_qty=filled_base,
            avg_fill_px=avg_px,
            fee_usdt=round(fee_usdt, 6),
            state=state,
            tag=CATOS_ORDER_TAG,
            reason=okx_state,
        )

    def _resolve_ambiguous_submit(
        self,
        *,
        inst_id: str,
        cl_ord_id: str,
        side: str,
        order_type: str,
        req_base_qty: Decimal,
        err_note: str,
    ) -> OrderResult:
        """For 50xxx / HTTP 5xx / timeout errors, ALWAYS query clOrdId; if unresolved return UNKNOWN (never resend!)."""
        try:
            queried = self._query_order_result(inst_id, cl_ord_id, side, order_type, req_base_qty)
            if queried.state in ("FILLED", "PARTIAL", "LIVE", "CANCELED"):
                return queried
        except DemoBrokerError:
            pass
        return OrderResult(
            cl_ord_id,
            inst_id,
            side,
            order_type,
            req_base_qty,
            ZERO,
            ZERO,
            ZERO,
            "UNKNOWN",
            reason=f"ambiguous_submit:{err_note}",
        )

    def place_post_only(
        self,
        *,
        inst_id: str,
        side: str,
        qty: Decimal,
        price: Decimal,
        cl_ord_id: str,
        reduce_only: bool = False,
    ) -> OrderResult:
        assert_mode_authorized(self.mode)
        if not _INST_RE.match(inst_id) or not _CL_ORD_RE.match(cl_ord_id):
            raise DemoBrokerError("非法商品代碼或委託編號")
        spec = self.get_spec(inst_id)
        q = quantize_single_order(spec, qty, price)
        if not q.feasible:
            return OrderResult(cl_ord_id, inst_id, side, "post_only", qty, ZERO, ZERO, ZERO, "REJECTED", reason=q.reason)

        aligned_px = align_price_to_tick(price, spec.tick_sz, side)
        if spec.inst_type == "SWAP":
            self.ensure_leverage(inst_id)

        payload: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": self.td_mode if spec.inst_type == "SWAP" else "cash",
            "side": side,
            "ordType": "post_only",
            "sz": _fmt_dec(q.okx_sz),
            "px": _fmt_dec(aligned_px),
            "clOrdId": cl_ord_id,
            "tag": CATOS_ORDER_TAG,
        }
        if reduce_only and spec.inst_type == "SWAP":
            payload["reduceOnly"] = True

        try:
            self._request("POST", "/api/v5/trade/order", payload=payload)
        except OkxDemoApiError as exc:
            # P1-2 FIX: ONLY explicit HTTP 200 + 51xxx business rejects are safe CANCELED!
            # Any 50xxx / HTTP 5xx / timeout MUST be queried first or treated as UNKNOWN halt!
            if exc.is_definite_business_reject:
                return OrderResult(
                    cl_ord_id, inst_id, side, "post_only", q.base_qty, ZERO, ZERO, ZERO, "CANCELED", reason=f"{exc.code}:{exc.msg}"
                )
            return self._resolve_ambiguous_submit(
                inst_id=inst_id,
                cl_ord_id=cl_ord_id,
                side=side,
                order_type="post_only",
                req_base_qty=q.base_qty,
                err_note=f"{exc.code}:{exc.msg}",
            )
        except DemoBrokerError as exc:
            return self._resolve_ambiguous_submit(
                inst_id=inst_id,
                cl_ord_id=cl_ord_id,
                side=side,
                order_type="post_only",
                req_base_qty=q.base_qty,
                err_note=str(exc),
            )

        if self._post_only_wait_s > 0:
            self._sleep(self._post_only_wait_s)
        try:
            return self._query_order_result(inst_id, cl_ord_id, side, "post_only", q.base_qty)
        except DemoBrokerError as exc:
            return OrderResult(cl_ord_id, inst_id, side, "post_only", q.base_qty, ZERO, ZERO, ZERO, "UNKNOWN", reason=str(exc))

    def place_market(
        self,
        *,
        inst_id: str,
        side: str,
        qty: Decimal,
        cl_ord_id: str,
        reduce_only: bool = False,
    ) -> OrderResult:
        assert_mode_authorized(self.mode)
        if not _INST_RE.match(inst_id) or not _CL_ORD_RE.match(cl_ord_id):
            raise DemoBrokerError("非法商品代碼或委託編號")
        spec = self.get_spec(inst_id)
        bbo = self.get_bbo(inst_id)
        q = quantize_single_order(spec, qty, bbo.mid)
        if not q.feasible:
            return OrderResult(cl_ord_id, inst_id, side, "market", qty, ZERO, ZERO, ZERO, "REJECTED", reason=q.reason)

        if spec.inst_type == "SWAP":
            self.ensure_leverage(inst_id)

        payload: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": self.td_mode if spec.inst_type == "SWAP" else "cash",
            "side": side,
            "ordType": "market",
            "sz": _fmt_dec(q.okx_sz),
            "clOrdId": cl_ord_id,
            "tag": CATOS_ORDER_TAG,
        }
        if spec.inst_type == "SPOT":
            payload["tgtCcy"] = "base_ccy"
        if reduce_only and spec.inst_type == "SWAP":
            payload["reduceOnly"] = True

        try:
            self._request("POST", "/api/v5/trade/order", payload=payload)
        except OkxDemoApiError as exc:
            if exc.is_definite_business_reject:
                return OrderResult(
                    cl_ord_id, inst_id, side, "market", q.base_qty, ZERO, ZERO, ZERO, "REJECTED", reason=f"{exc.code}:{exc.msg}"
                )
            return self._resolve_ambiguous_submit(
                inst_id=inst_id,
                cl_ord_id=cl_ord_id,
                side=side,
                order_type="market",
                req_base_qty=q.base_qty,
                err_note=f"{exc.code}:{exc.msg}",
            )
        except DemoBrokerError as exc:
            return self._resolve_ambiguous_submit(
                inst_id=inst_id,
                cl_ord_id=cl_ord_id,
                side=side,
                order_type="market",
                req_base_qty=q.base_qty,
                err_note=str(exc),
            )

        try:
            res = self._query_order_result(inst_id, cl_ord_id, side, "market", q.base_qty)
            if res.state != "FILLED":
                self._sleep(0.5)
                res = self._query_order_result(inst_id, cl_ord_id, side, "market", q.base_qty)
            return res
        except DemoBrokerError as exc:
            return OrderResult(cl_ord_id, inst_id, side, "market", q.base_qty, ZERO, ZERO, ZERO, "UNKNOWN", reason=str(exc))

    def get_order(self, *, inst_id: str, cl_ord_id: str) -> OrderResult:
        return self._query_order_result(inst_id, cl_ord_id, "buy", "post_only", ZERO)

    def cancel_order(self, *, inst_id: str, cl_ord_id: str) -> OrderResult:
        """Cancel and strictly confirm terminal state; still-LIVE returns UNKNOWN so chase never double-fills."""
        try:
            self._request("POST", "/api/v5/trade/cancel-order", payload={"instId": inst_id, "clOrdId": cl_ord_id})
        except OkxDemoApiError:
            pass
        except DemoBrokerError as exc:
            return OrderResult(cl_ord_id, inst_id, "buy", "post_only", ZERO, ZERO, ZERO, ZERO, "UNKNOWN", reason=str(exc))

        for attempt in range(3):
            try:
                res = self._query_order_result(inst_id, cl_ord_id, "buy", "post_only", ZERO)
            except DemoBrokerError as exc:
                return OrderResult(cl_ord_id, inst_id, "buy", "post_only", ZERO, ZERO, ZERO, ZERO, "UNKNOWN", reason=str(exc))
            if res.state in ("FILLED", "CANCELED", "REJECTED"):
                return res
            if attempt < 2:
                self._sleep(0.3)

        # P2-2 FIX: Order still LIVE/PARTIAL after cancel retries -> return UNKNOWN so reconciler halts cleanly!
        return OrderResult(
            cl_ord_id, inst_id, "buy", "post_only", ZERO, ZERO, ZERO, ZERO, "UNKNOWN", reason="cancel_not_confirmed_terminal"
        )


def check_market_signal_freshness(
    market_snap: dict[str, Any],
    *,
    now_utc: datetime | None = None,
    max_stale_days: int = 2,
) -> tuple[bool, str]:
    """P1-4 hard gate: reject synthetic fallback or stale offline data for real Demo order execution."""
    src = str(market_snap.get("source", ""))
    as_of = str(market_snap.get("as_of_utc", ""))
    if src == "synthetic_fallback" or src not in ("okx_local_archive", "okx_live_refreshed"):
        return (
            False,
            f"禁止以非真實行情（source={src or 'unknown'}）送出 OKX Demo 委託；請連線更新 OKX 真實歷史 K 線。",
        )
    if not as_of:
        return False, "缺少行情日期（as_of_utc），無法確認訊號新鮮度。"
    try:
        bar_date = datetime.strptime(as_of[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return False, f"無效行情日期格式：{as_of}"
    now = now_utc or datetime.now(timezone.utc)
    age_days = (now.date() - bar_date.date()).days
    if age_days > max_stale_days:
        return (
            False,
            f"行情訊號已過期（最後完整日線 {as_of} 距今已 {age_days} 天，上限 {max_stale_days} 天）；請先刷新 OKX 日線後再調倉。",
        )
    return True, "ok"


def refresh_market_snapshot_from_okx(
    broker: OkxDemoBroker,
    base_store: MarketSeriesStore,
) -> dict[str, Any]:
    """Append latest closed OKX 1Dutc candles (confirm='1') & 30d funding onto real archive."""
    if base_store.source != "okx_local_archive":
        # Without >= 366 days of real base history, TSMOM cannot warm up honestly on public 100-bar endpoint
        return base_store.snapshot_at(len(base_store.common_days) - 1)

    with localcontext(ACCOUNTING_CTX):
        # Copy existing bars per symbol indexed by open_time_ms
        bars_by_sym: dict[str, dict[int, DailyBar]] = {
            sym: {b.open_time_ms: b for b in bars}
            for sym, bars in base_store.daily_bars.items()
        }
        funding_by_coin: dict[str, dict[int, Decimal]] = {
            c: dict(fmap) for c, fmap in base_store.daily_funding_by_coin.items()
        }
        spot_by_sym: dict[str, dict[int, Decimal]] = {
            sp: dict(smap) for sp, smap in base_store.spot_closes.items()
        }

        for sym in ALL_10_SWAPS:
            rows = broker._request("GET", "/api/v5/market/candles", params={"instId": sym, "bar": "1Dutc", "limit": "30"})
            dmap = bars_by_sym.setdefault(sym, {})
            for r in rows:
                if len(r) < 9 or str(r[8]) != "1":  # strictly closed 1D UTC candles only!
                    continue
                ms = (int(r[0]) // DAY_MS) * DAY_MS
                dmap[ms] = DailyBar(ms, _dec(r[1]), _dec(r[2]), _dec(r[3]), _dec(r[4]))

        for coin in CARRY_3_COINS:
            sp = f"{coin}-USDT"
            rows = broker._request("GET", "/api/v5/market/candles", params={"instId": sp, "bar": "1Dutc", "limit": "30"})
            smap = spot_by_sym.setdefault(sp, {})
            for r in rows:
                if len(r) < 9 or str(r[8]) != "1":
                    continue
                ms = (int(r[0]) // DAY_MS) * DAY_MS
                smap[ms] = _dec(r[4])

            frows = broker._request(
                "GET", "/api/v5/public/funding-rate-history", params={"instId": f"{coin}-USDT-SWAP", "limit": "90"}
            )
            fmap = funding_by_coin.setdefault(coin, {})
            day_acc: dict[int, Decimal] = {}
            for fr in frows:
                ms = (int(fr.get("fundingTime", "0") or "0") // DAY_MS) * DAY_MS
                if ms > 0:
                    day_acc[ms] = day_acc.get(ms, ZERO) + _dec(fr.get("realizedRate") or fr.get("fundingRate"), ZERO)
            fmap.update(day_acc)

        common = set(bars_by_sym["BTC-USDT-SWAP"].keys())
        for sym in ALL_10_SWAPS:
            if sym in bars_by_sym:
                common &= set(bars_by_sym[sym].keys())
        sorted_days = sorted(common)[-1600:]
        if len(sorted_days) < 367:
            return base_store.snapshot_at(len(base_store.common_days) - 1)

        latest_day_ms = sorted_days[-1]
        as_of_utc = datetime.fromtimestamp((latest_day_ms + DAY_MS) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

        daily_bars: dict[str, list[DailyBar]] = {}
        daily_closes: dict[str, list[Decimal]] = {}
        latest_prices: dict[str, Decimal] = {}
        funding_30d_pct: dict[str, Decimal] = {}
        daily_funding_rate: dict[str, Decimal] = {}

        for sym in ALL_10_SWAPS:
            seq = [bars_by_sym[sym][d] for d in sorted_days]
            daily_bars[sym] = seq
            daily_closes[sym] = [b.close for b in seq]
            latest_prices[sym] = seq[-1].close
            coin = sym.split("-")[0]
            fmap = funding_by_coin.get(coin, {})
            daily_funding_rate[coin] = fmap.get(latest_day_ms, ZERO)
            trailing = sum((fmap.get(d, ZERO) for d in sorted_days[-30:]), ZERO)
            funding_30d_pct[coin] = round(trailing * HUNDRED, 3)

        for coin in CARRY_3_COINS:
            sp = f"{coin}-USDT"
            sw = f"{coin}-USDT-SWAP"
            sp_px = spot_by_sym.get(sp, {}).get(latest_day_ms)
            latest_prices[sp] = sp_px if (sp_px and sp_px > ZERO) else latest_prices[sw]

        return {
            "bar_index": len(sorted_days) - 1,
            "max_bar_index": len(sorted_days) - 1,
            "day_ms": latest_day_ms,
            "as_of_utc": as_of_utc,
            "day_slot": int(latest_day_ms // DAY_MS) % 7,
            "source": "okx_live_refreshed",
            "source_label": "OKX 即時公開 1Dutc 已收盤 K 線＋本機歷史歸檔",
            "daily_bars": daily_bars,
            "daily_closes": daily_closes,
            "latest_prices": latest_prices,
            "funding_30d_pct": funding_30d_pct,
            "daily_funding_rate": daily_funding_rate,
        }


def connect_okx_demo(
    *,
    path: Path | None = None,
    td_mode: str = "cross",
    contract_leverage: Decimal = D("3"),
    sender: HttpSender | None = None,
    post_only_wait_s: float = 2.0,
) -> tuple[OkxDemoBroker, dict[str, Any]]:
    cred_sets, resolved_path = load_demo_credential_sets(path)
    if len(cred_sets) == 1:
        broker = OkxDemoBroker(
            cred_sets[0],
            td_mode=td_mode,
            contract_leverage=contract_leverage,
            sender=sender,
            post_only_wait_s=post_only_wait_s,
        )
        acct_cfg = broker.get_account_config()
        return broker, {
            "credentials_file": resolved_path.name,
            "sets_found": 1,
            "selected_set": 1,
            "account_config": acct_cfg,
            "note": f"已驗證唯一金鑰組（OKX 標籤 {acct_cfg['label'] or '未命名'}）",
        }

    usable: list[tuple[int, OkxDemoBroker, dict[str, Any]]] = []
    failures: list[str] = []
    for idx, creds in enumerate(cred_sets, 1):
        cand = OkxDemoBroker(
            creds,
            td_mode=td_mode,
            contract_leverage=contract_leverage,
            sender=sender,
            post_only_wait_s=post_only_wait_s,
        )
        try:
            acct_cfg = cand.get_account_config()
            usable.append((idx, cand, acct_cfg))
        except OkxDemoApiError as exc:
            failures.append(f"第 {idx} 組不可用({exc.code})")
    if len(usable) != 1:
        raise DemoBrokerError(
            f"金鑰檔內共有 {len(cred_sets)} 組，OKX Demo 可用組數為 {len(usable)}（{'、'.join(failures) or '多組同時可用'}），請確認唯一可用金鑰組"
        )
    idx, broker, acct_cfg = usable[0]
    return broker, {
        "credentials_file": resolved_path.name,
        "sets_found": len(cred_sets),
        "selected_set": idx,
        "account_config": acct_cfg,
        "note": f"共 {len(cred_sets)} 組金鑰，自動選定第 {idx} 組（標籤 {acct_cfg['label'] or '未命名'}；{'、'.join(failures)}）",
    }


class DemoExecutionStore:
    """Isolated SQLite WAL audit ledger for OKX Demo executions, Taipei daily risk state & funding bills."""

    def __init__(self, work_dir: Path):
        self.work_dir = work_dir
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.work_dir / "lite_demo.sqlite3"
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS demo_kv (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS demo_orders (
                    cl_ord_id TEXT PRIMARY KEY,
                    ts_utc TEXT NOT NULL,
                    inst_id TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    requested_qty TEXT NOT NULL,
                    filled_qty TEXT NOT NULL,
                    avg_px TEXT NOT NULL,
                    fee_usdt TEXT NOT NULL,
                    state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    tag TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS demo_funding_bills (
                    bill_id TEXT PRIMARY KEY,
                    ts_ms INTEGER NOT NULL,
                    inst_id TEXT NOT NULL,
                    ccy TEXT NOT NULL,
                    pnl TEXT NOT NULL,
                    bal_chg TEXT NOT NULL,
                    fee TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS demo_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    level TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                );
                """
            )

    def kv_get(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute("SELECT v FROM demo_kv WHERE k = ?", (key,)).fetchone()
            return json.loads(row["v"]) if row is not None else default

    def kv_set(self, key: str, value: Any) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO demo_kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def get_or_update_risk_state(
        self,
        current_equity_usdt: Decimal,
        *,
        disaster_daily_loss_pct: Decimal,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """P1-1 FIX: Persist Taipei-day (UTC+8) baseline equity & disaster_latched across runs."""
        with localcontext(ACCOUNTING_CTX):
            today_tp = _taipei_today(now_utc)
            saved_day = self.kv_get("taipei_day")
            latched = bool(self.kv_get("disaster_latched", False))
            baseline_raw = self.kv_get("day_baseline_equity")

            if saved_day != today_tp or baseline_raw is None:
                baseline = current_equity_usdt
                self.kv_set("taipei_day", today_tp)
                self.kv_set("day_baseline_equity", str(round(baseline, 6)))
            else:
                baseline = D(str(baseline_raw))

            dd_pct = ((baseline - current_equity_usdt) / baseline * HUNDRED) if baseline > ZERO else ZERO
            newly_latched = False
            if dd_pct >= disaster_daily_loss_pct and not latched:
                latched = True
                newly_latched = True
                self.kv_set("disaster_latched", True)
                self.log_event(
                    "error",
                    f"OKX Demo 觸發極端日損防線（-{round(dd_pct, 2)}% >= -{disaster_daily_loss_pct}%），已落盤鎖定暫停新增部位（合法減倉照常）",
                    {"taipei_day": today_tp, "baseline": str(round(baseline, 2)), "equity": str(round(current_equity_usdt, 2))},
                )
            return {
                "taipei_day": today_tp,
                "day_baseline_equity": baseline,
                "dd_pct": dd_pct,
                "disaster_latched": latched,
                "newly_latched": newly_latched,
            }

    def clear_disaster_latch(self, current_equity_usdt: Decimal, *, now_utc: datetime | None = None) -> None:
        today_tp = _taipei_today(now_utc)
        self.kv_set("taipei_day", today_tp)
        self.kv_set("day_baseline_equity", str(round(current_equity_usdt, 6)))
        self.kv_set("disaster_latched", False)
        self.log_event("warn", "操作者已手動解除 Demo 極端日損停新增鎖定並重設今日基準", {"equity": str(round(current_equity_usdt, 2))})

    def has_managed_spot_orders(self, inst_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM demo_orders WHERE inst_id = ? AND state = 'FILLED' LIMIT 1", (inst_id,)
            ).fetchone()
            return row is not None

    def record_order(self, order: OrderResult) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO demo_orders
                  (cl_ord_id, ts_utc, inst_id, side, order_type, requested_qty, filled_qty, avg_px, fee_usdt, state, reason, tag)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cl_ord_id) DO UPDATE SET
                  filled_qty=excluded.filled_qty, avg_px=excluded.avg_px, fee_usdt=excluded.fee_usdt,
                  state=excluded.state, reason=excluded.reason
                """,
                (
                    order.cl_ord_id,
                    ts,
                    order.inst_id,
                    order.side,
                    order.order_type,
                    str(order.requested_qty),
                    str(order.filled_qty),
                    str(order.avg_fill_px),
                    str(order.fee_usdt),
                    order.state,
                    order.reason,
                    order.tag,
                ),
            )

    def sync_funding_bills(self, bills: list[dict[str, Any]]) -> int:
        inserted = 0
        with self._connect() as conn:
            for b in bills:
                if not b.get("bill_id"):
                    continue
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO demo_funding_bills
                      (bill_id, ts_ms, inst_id, ccy, pnl, bal_chg, fee)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        b["bill_id"],
                        int(b["ts_ms"]),
                        b["inst_id"],
                        b["ccy"],
                        b["pnl"],
                        b["bal_chg"],
                        b["fee"],
                    ),
                )
                if cur.rowcount > 0:
                    inserted += 1
        return inserted

    def log_event(self, level: str, title: str, detail: dict[str, Any] | None = None) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO demo_events (ts_utc, level, title, detail_json) VALUES (?, ?, ?, ?)",
                (ts, level, title, json.dumps(detail or {}, ensure_ascii=False)),
            )

    def get_history(self, limit: int = 30) -> dict[str, Any]:
        with self._connect() as conn:
            orders = [
                dict(r)
                for r in conn.execute("SELECT * FROM demo_orders ORDER BY ts_utc DESC LIMIT ?", (limit,)).fetchall()
            ]
            bills = [
                dict(r)
                for r in conn.execute("SELECT * FROM demo_funding_bills ORDER BY ts_ms DESC LIMIT ?", (limit,)).fetchall()
            ]
            # P2-3 FIX: Exact full-table sum across ALL reconciled bills, not just LIMIT N!
            all_pnls = conn.execute("SELECT pnl FROM demo_funding_bills").fetchall()
            total_funding = sum((D(r["pnl"]) for r in all_pnls), ZERO)
            total_bills_count = len(all_pnls)
            events = [
                {
                    "id": r["id"],
                    "ts_utc": r["ts_utc"],
                    "level": r["level"],
                    "title": r["title"],
                    "detail": json.loads(r["detail_json"]),
                }
                for r in conn.execute("SELECT * FROM demo_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            ]
            return {
                "orders": orders,
                "funding_bills": bills,
                "total_funding_bills_count": total_bills_count,
                "total_funding_reconciled_usdt": str(round(total_funding, 6)),
                "events": events,
            }


def preflight_demo_account(
    broker: OkxDemoBroker,
    config: LitePortfolioConfig,
    *,
    store: DemoExecutionStore | None = None,
) -> dict[str, Any]:
    with localcontext(ACCOUNTING_CTX):
        acct_cfg = broker.get_account_config()
        snap = broker.get_snapshot()
        pending = broker.get_pending_orders()
        raw_pos = broker.get_raw_positions()
        specs = broker.load_instruments(list(ALL_10_SWAPS) + [f"{c}-USDT" for c in CARRY_3_COINS])
        bills = broker.get_funding_bills(limit=100, max_pages=3)

        blockers: list[str] = []
        warnings: list[str] = []

        if acct_cfg["acctLv"] != "2":
            blockers.append(f"OKX 帳戶模式為 acctLv={acct_cfg['acctLv']}，CatOS-Lite 需要 acctLv=2（單幣種保證金模式）。")
        if acct_cfg["posMode"] != "net_mode":
            blockers.append(f"OKX 持倉模式為 {acct_cfg['posMode']}，須為單向持倉 net_mode。")
        if "withdraw" in acct_cfg["perm"].lower():
            blockers.append("偵測到金鑰含提幣權限（withdraw），依資安底線拒絕使用，請移除提幣權限。")
        if "trade" not in acct_cfg["perm"].lower():
            blockers.append(f"金鑰權限為 {acct_cfg['perm'] or '空'}，缺少交易權限 trade。")
        if snap.equity_usdt < D("100"):
            blockers.append(f"OKX Demo 帳戶總權益僅 {round(snap.equity_usdt, 2)} U（低於 100 U 最低運行門檻）。")

        # P2-4 FIX: Detect pre-existing unmanaged carry-coin spot holdings so user isn't surprised
        foreign_spots: list[str] = []
        for coin in CARRY_3_COINS:
            sp_id = f"{coin}-USDT"
            if snap.positions_qty.get(sp_id, ZERO) > ZERO and (store is None or not store.has_managed_spot_orders(sp_id)):
                foreign_spots.append(sp_id)
        if foreign_spots:
            warnings.append(
                f"偵測到帳戶內已有非本系統建倉之現貨餘額（{', '.join(foreign_spots)}）；請確認是否歸本系統接管，避免調倉或全平時一併賣出。"
            )

        feasibility: list[dict[str, Any]] = []
        carry_per_coin = (snap.equity_usdt * (config.carry_spot_pct / HUNDRED)) / D(max(1, len(config.carry_coins)))
        for coin in config.carry_coins:
            sp_id = f"{coin}-USDT"
            sw_id = f"{coin}-USDT-SWAP"
            if sp_id in specs and sw_id in specs and sp_id in snap.mark_prices and sw_id in snap.mark_prices:
                q_sp, q_sw, ok_pair, reason = align_carry_pair_orders(
                    specs[sp_id],
                    specs[sw_id],
                    target_notional_usdt=carry_per_coin,
                    spot_px=snap.mark_prices[sp_id],
                    swap_px=snap.mark_prices[sw_id],
                )
                feasibility.append(
                    {
                        "pair": f"{coin} 現貨+永續套利",
                        "target_usdt": str(round(carry_per_coin, 2)),
                        "spot_qty": _fmt_dec(q_sp.okx_sz),
                        "swap_contracts": _fmt_dec(q_sw.okx_sz),
                        "actual_notional_usdt": str(q_sw.notional_usdt),
                        "feasible": ok_pair,
                        "note": "可雙腿成對下單" if ok_pair else reason,
                    }
                )
                if not ok_pair:
                    warnings.append(f"{coin} 套利以目前權益 {round(snap.equity_usdt, 2)} U 無法滿足雙腿最小張數：{reason}")

        open_positions = [
            {
                "inst_id": iid,
                "base_qty": _fmt_dec(qty),
                "mark_px": str(round(snap.mark_prices.get(iid, ZERO), 4)),
                "notional_usdt": str(round(qty * snap.mark_prices.get(iid, ZERO), 2)),
            }
            for iid, qty in sorted(snap.positions_qty.items())
            if qty != ZERO
        ]

        return {
            "ready_to_trade": len(blockers) == 0,
            "blockers": blockers,
            "warnings": warnings,
            "foreign_spots": foreign_spots,
            "account_config": acct_cfg,
            "equity_usdt": str(round(snap.equity_usdt, 2)),
            "usdt_avail": str(round(snap.cash_usdt, 2)),
            "open_positions_count": len(open_positions),
            "open_positions": open_positions,
            "pending_orders_count": len(pending),
            "raw_swap_positions_count": sum(1 for r in raw_pos if _dec(r.get("pos"), ZERO) != ZERO),
            "carry_feasibility": feasibility,
            "recent_funding_bills": bills[:30],
            "all_fetched_funding_bills": bills,
            "checked_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }


def run_demo_min_roundtrip_test(
    broker: OkxDemoBroker,
    store: DemoExecutionStore,
    *,
    inst_id: str = "DOGE-USDT-SWAP",
    kill_switch_path: Path | None = None,
) -> dict[str, Any]:
    assert_mode_authorized(broker.mode)
    if is_kill_switch_engaged(kill_switch_path):
        raise DemoBrokerError("偵測到外部共用總開關已觸發，拒絕執行 Demo 實機測試單。")

    spec = broker.get_spec(inst_id)
    bbo = broker.get_bbo(inst_id)
    min_base_qty = spec.min_sz * spec.ct_val if spec.inst_type == "SWAP" else spec.min_sz
    run_key = f"rt{int(time.time())}"

    cl_open = make_cl_ord_id("dmo", inst_id, run_key, "open")
    open_res = broker.place_market(inst_id=inst_id, side="buy", qty=min_base_qty, cl_ord_id=cl_open, reduce_only=False)
    store.record_order(open_res)
    if open_res.state != "FILLED" or open_res.filled_qty <= ZERO:
        store.log_event("error", f"Demo 最小實機開倉失敗（{inst_id}）", {"state": open_res.state, "reason": open_res.reason})
        raise DemoBrokerError(f"Demo 最小開倉未完全成交：{open_res.state} ({open_res.reason})")

    snap_mid = broker.get_snapshot()
    mid_pos = snap_mid.positions_qty.get(inst_id, ZERO)

    cl_close = make_cl_ord_id("dmc", inst_id, run_key, "close")
    close_res = broker.place_market(
        inst_id=inst_id,
        side="sell",
        qty=open_res.filled_qty,
        cl_ord_id=cl_close,
        reduce_only=(spec.inst_type == "SWAP"),
    )
    store.record_order(close_res)
    snap_after = broker.get_snapshot()
    after_pos = snap_after.positions_qty.get(inst_id, ZERO)

    ok = close_res.state == "FILLED" and after_pos == ZERO
    store.log_event(
        "info" if ok else "error",
        f"OKX Demo 最小單開平實機驗證（{inst_id}：開 {open_res.filled_qty} → 平 {close_res.filled_qty} → 餘倉 {after_pos}）",
        {
            "open_cl_ord_id": open_res.cl_ord_id,
            "close_cl_ord_id": close_res.cl_ord_id,
            "open_px": str(open_res.avg_fill_px),
            "close_px": str(close_res.avg_fill_px),
            "mid_pos": str(mid_pos),
            "after_pos": str(after_pos),
        },
    )
    return {
        "ok": ok,
        "inst_id": inst_id,
        "bbo_mid": str(bbo.mid),
        "open_order": {
            "cl_ord_id": open_res.cl_ord_id,
            "filled_qty": str(open_res.filled_qty),
            "avg_px": str(open_res.avg_fill_px),
            "fee_usdt": str(open_res.fee_usdt),
            "state": open_res.state,
            "tag": open_res.tag,
        },
        "close_order": {
            "cl_ord_id": close_res.cl_ord_id,
            "filled_qty": str(close_res.filled_qty),
            "avg_px": str(close_res.avg_fill_px),
            "fee_usdt": str(close_res.fee_usdt),
            "state": close_res.state,
            "tag": close_res.tag,
        },
        "mid_position_base": str(mid_pos),
        "final_position_base": str(after_pos),
        "final_equity_usdt": str(round(snap_after.equity_usdt, 2)),
    }


def _find_proportional_stress_scale(
    config: LitePortfolioConfig,
    market_snap: dict[str, Any],
    *,
    total_equity_usdt: Decimal,
    raw_virtual: dict[str, dict[str, Decimal]],
) -> tuple[Decimal | None, Any]:
    """P1-3 anti-idle-capital fix: binary-search max scale in [0.10, 0.98] passing stress & IM."""
    with localcontext(ACCOUNTING_CTX):
        if config.validate():
            return None, None
        lo = D("0.10")
        hi = D("0.98")
        best_scale: Decimal | None = None
        best_ev = None
        for _ in range(8):
            mid = round((lo + hi) / TWO, 4)
            scaled = {
                sid: {inst: round(val * mid, 2) for inst, val in m.items()}
                for sid, m in raw_virtual.items()
            }
            ev_try = evaluate_config_and_stress(
                config,
                market_snap,
                total_equity_usdt=total_equity_usdt,
                forced_virtual_targets=scaled,
            )
            if ev_try.approved:
                best_scale = mid
                best_ev = ev_try
                lo = mid
            else:
                hi = mid
        return best_scale, best_ev


def execute_demo_rebalance(
    broker: OkxDemoBroker,
    store: DemoExecutionStore,
    *,
    config: LitePortfolioConfig,
    market_snap: dict[str, Any],
    kill_switch_path: Path | None = None,
    dry_run: bool = False,
    now_utc: datetime | None = None,
    max_stale_days: int = 2,
) -> dict[str, Any]:
    """Run preflight -> freshness -> Taipei daily loss -> stress/scale -> quantized -> reconciled Demo rebalance."""
    assert_mode_authorized(broker.mode)
    if is_kill_switch_engaged(kill_switch_path):
        raise DemoBrokerError("偵測到共用總開關已觸發，禁止任何 Demo 下單。")

    # P1-4 FIX: Refuse synthetic fallback or stale offline signals BEFORE touching Demo!
    fresh_ok, fresh_msg = check_market_signal_freshness(
        market_snap, now_utc=now_utc, max_stale_days=max_stale_days
    )
    if not fresh_ok:
        store.log_event("error", "Demo 調倉遭行情來源／新鮮度門禁擋下", {"reason": fresh_msg})
        raise DemoBrokerError(fresh_msg)

    pf = preflight_demo_account(broker, config, store=store)
    if not pf["ready_to_trade"]:
        raise DemoBrokerError("OKX Demo 帳戶預檢未過：" + "；".join(pf["blockers"]))

    snap = broker.get_snapshot()
    bills = pf.get("all_fetched_funding_bills") or broker.get_funding_bills(limit=100, max_pages=3)
    new_bills = store.sync_funding_bills(bills)

    # P1-1 FIX: Persistent Taipei-day (UTC+8) baseline & -20% disaster latch!
    risk_persist = store.get_or_update_risk_state(
        snap.equity_usdt,
        disaster_daily_loss_pct=config.disaster_daily_loss_pct,
        now_utc=now_utc,
    )

    ev = evaluate_config_and_stress(config, market_snap, total_equity_usdt=snap.equity_usdt)
    stress_scaled_factor: Decimal | None = None
    stress_reduce_only = False
    stress_reject_reasons: list[str] = []

    if not ev.approved:
        stress_reject_reasons = list(ev.reject_reasons)
        # P1-3 FIX: Try proportional scaling down so capital doesn't sleep 100% AND reductions ALWAYS proceed!
        scale_f, ev_scaled = _find_proportional_stress_scale(
            config,
            market_snap,
            total_equity_usdt=snap.equity_usdt,
            raw_virtual=ev.virtual_targets,
        )
        if scale_f is not None and ev_scaled is not None and not risk_persist["disaster_latched"]:
            stress_scaled_factor = scale_f
            ev = ev_scaled
            store.log_event(
                "warn",
                f"Demo 目標已自動等比例縮放至 {round(scale_f * HUNDRED, 1)}% 以符合可用保證金與壓測（同時放行全部減倉）",
                {"orig_rejects": stress_reject_reasons, "scale": str(scale_f)},
            )
        else:
            # Even if scaling cannot pass, NEVER skip reconcile: proceed in strict reduce-only mode!
            stress_reduce_only = True
            store.log_event(
                "warn",
                "Demo 壓測預檢未通過，已切為只減倉模式（放行合法減倉與平倉，攔截全部新增部位）",
                {"reject_reasons": stress_reject_reasons},
            )

    specs = broker.load_instruments(list(ALL_10_SWAPS) + [f"{c}-USDT" for c in CARRY_3_COINS])
    targets: list[TargetAllocation] = []
    quant_notes: list[str] = []

    # 1. Carry paired legs quantized together with exact_notional_usdt (P2-1 FIX: zero double-flooring drift!)
    carry_v = ev.virtual_targets.get("carry_3_spot_swap", {})
    for coin in config.carry_coins:
        sp_id = f"{coin}-USDT"
        sw_id = f"{coin}-USDT-SWAP"
        tgt_sp = abs(carry_v.get(sp_id, ZERO))
        if tgt_sp <= ZERO:
            continue
        sp_px = snap.mark_prices.get(sp_id, ZERO)
        sw_px = snap.mark_prices.get(sw_id, ZERO)
        if sp_id in specs and sw_id in specs and sp_px > ZERO and sw_px > ZERO:
            q_sp, q_sw, ok_p, reason = align_carry_pair_orders(
                specs[sp_id],
                specs[sw_id],
                target_notional_usdt=tgt_sp,
                spot_px=sp_px,
                swap_px=sw_px,
            )
            if ok_p:
                targets.append(
                    TargetAllocation(sp_id, q_sp.exact_notional_usdt, "MAKER_CHASE", "carry_3_spot_swap", f"sz={q_sp.okx_sz}")
                )
                targets.append(
                    TargetAllocation(sw_id, -q_sw.exact_notional_usdt, "MAKER_CHASE", "carry_3_spot_swap", f"ct={q_sw.okx_sz}")
                )
            else:
                quant_notes.append(f"{coin} 套利跳過（{reason}）")

    # 2. Directional merged legs quantized down per SWAP instrument using exact_notional_usdt
    dir_net: dict[str, Decimal] = {}
    for sid in ("core_tsmom_1d", "donchian_ens_9", "xsmom_14d_stagger7"):
        for iid, val in ev.virtual_targets.get(sid, {}).items():
            dir_net[iid] = dir_net.get(iid, ZERO) + val
    for iid, net_val in sorted(dir_net.items()):
        if abs(net_val) < config.min_trade_usdt:
            continue
        px = snap.mark_prices.get(iid, ZERO)
        if iid not in specs or px <= ZERO:
            continue
        q = quantize_single_order(specs[iid], abs(net_val) / px, px)
        if q.feasible:
            signed_n = q.exact_notional_usdt if net_val > ZERO else -q.exact_notional_usdt
            em = ev.exec_modes.get(iid, "TAKER")
            targets.append(TargetAllocation(iid, signed_n, em, "directional_3core", f"ct={q.okx_sz}"))
        else:
            quant_notes.append(f"{iid} 方向跳過（{q.reason}）")

    run_key = f"dm{int(time.time())}"
    block_inc = config.pause_new_entries or risk_persist["disaster_latched"] or stress_reduce_only
    rec_cfg = ReconcileConfig(
        run_key=run_key,
        buffer_pct=config.rebalance_buffer_pct,
        carry_buffer_pct=D("0.10"),
        min_trade_usdt=config.min_trade_usdt,
        soft_daily_loss_pct=config.disaster_daily_loss_pct,
        hard_daily_loss_pct=D("99.0"),
        kill_switch_path=kill_switch_path,
        dry_run=dry_run,
    )
    rstate = RiskState(
        taipei_day=risk_persist["taipei_day"],
        day_baseline_equity=risk_persist["day_baseline_equity"],
        soft_latched=block_inc,
        hard_latched=False,
    )
    outcome = reconcile_targets(broker, targets, config=rec_cfg, risk_state=rstate)
    for o in outcome.executed_orders:
        store.record_order(o)

    snap_after = broker.get_snapshot() if not dry_run else snap
    store.log_event(
        "error" if outcome.halted else "info",
        f"OKX Demo {'試算演練' if dry_run else '實機調倉'}完成（規劃 {len(outcome.planned_orders)} 筆、送單 {len(outcome.executed_orders)} 筆）",
        {
            "run_key": run_key,
            "signal_source": market_snap.get("source"),
            "signal_as_of_utc": market_snap.get("as_of_utc"),
            "stress_scaled_factor": str(stress_scaled_factor) if stress_scaled_factor else None,
            "stress_reduce_only": stress_reduce_only,
            "disaster_latched": risk_persist["disaster_latched"],
            "halted": outcome.halted,
            "halt_reason": outcome.halt_reason,
            "equity_after": str(round(snap_after.equity_usdt, 2)),
        },
    )
    return {
        "ok": not outcome.halted,
        "dry_run": dry_run,
        "run_key": run_key,
        "signal_source": market_snap.get("source"),
        "signal_as_of_utc": market_snap.get("as_of_utc"),
        "taipei_day": risk_persist["taipei_day"],
        "day_baseline_equity_usdt": str(round(risk_persist["day_baseline_equity"], 2)),
        "disaster_latched": risk_persist["disaster_latched"],
        "stress_scaled_factor": str(stress_scaled_factor) if stress_scaled_factor else None,
        "stress_reduce_only": stress_reduce_only,
        "stress_reject_reasons": stress_reject_reasons,
        "halted": outcome.halted,
        "halt_reason": outcome.halt_reason,
        "planned_orders": [
            {
                "inst_id": p.inst_id,
                "side": p.side,
                "qty": _fmt_dec(round(p.qty, 8)),
                "delta_usdt": str(round(p.delta_usdt, 2)),
                "exec_mode": p.exec_mode,
                "is_reduce": p.is_reduce,
                "strategy_id": p.strategy_id,
                "note": p.note,
            }
            for p in outcome.planned_orders
        ],
        "executed_orders": [
            {
                "cl_ord_id": o.cl_ord_id,
                "inst_id": o.inst_id,
                "side": o.side,
                "order_type": o.order_type,
                "filled_qty": str(o.filled_qty),
                "avg_px": str(o.avg_fill_px),
                "fee_usdt": str(o.fee_usdt),
                "state": o.state,
                "reason": o.reason,
            }
            for o in outcome.executed_orders
        ],
        "skipped": outcome.skipped,
        "quant_notes": quant_notes,
        "alerts": outcome.alerts,
        "new_funding_bills": new_bills,
        "equity_after_usdt": str(round(snap_after.equity_usdt, 2)),
    }


def flatten_demo_account(broker: OkxDemoBroker, store: DemoExecutionStore, *, reason: str = "operator_demo_flatten") -> dict[str, Any]:
    assert_mode_authorized(broker.mode)
    pending = broker.get_pending_orders()
    canceled = 0
    for p in pending:
        iid = str(p.get("instId", ""))
        cid = str(p.get("clOrdId", ""))
        if iid and cid:
            broker.cancel_order(inst_id=iid, cl_ord_id=cid)
            canceled += 1

    snap = broker.get_snapshot()
    run_key = f"fl{int(time.time())}"
    executed: list[dict[str, Any]] = []
    syms = sorted(
        (s for s, q in snap.positions_qty.items() if q != ZERO),
        key=lambda s: (0 if s.endswith("-SWAP") else 1, s),
    )
    for sym in syms:
        cur_q = snap.positions_qty[sym]
        side = "sell" if cur_q > ZERO else "buy"
        ords, halted, hr = _execute_maker_chase(
            broker,
            inst_id=sym,
            side=side,
            qty=abs(cur_q),
            exec_mode="TAKER",
            reduce_only=sym.endswith("-SWAP"),
            run_key=run_key,
            leg_tag="dflat",
        )
        for o in ords:
            store.record_order(o)
            executed.append(
                {
                    "cl_ord_id": o.cl_ord_id,
                    "inst_id": o.inst_id,
                    "side": o.side,
                    "filled_qty": str(o.filled_qty),
                    "avg_px": str(o.avg_fill_px),
                    "state": o.state,
                }
            )
        if halted:
            store.log_event("error", f"Demo 全平中途遇未知狀態停機：{hr}", {"reason": reason})
            return {"ok": False, "halt_reason": hr, "canceled_orders": canceled, "executed_orders": executed}

    snap_after = broker.get_snapshot()
    rem = {k: str(v) for k, v in snap_after.positions_qty.items() if v != ZERO}
    store.log_event(
        "warn",
        f"已完成 OKX Demo 全平清倉（撤單 {canceled}、平倉 {len(executed)}、剩餘部位 {len(rem)}）",
        {"reason": reason, "remaining": rem},
    )
    return {
        "ok": len(rem) == 0,
        "canceled_orders": canceled,
        "executed_orders": executed,
        "remaining_positions": rem,
        "equity_after_usdt": str(round(snap_after.equity_usdt, 2)),
    }
