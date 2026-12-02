"""SQLite WAL virtual-subledger & single-writer Paper execution engine for CatOS Lite v2.

Guarantees (Astra Stage 2 adjudicated):
  - Pure Decimal accounting (FloatOperation trap enabled); SQLite stores TEXT.
  - Single-writer per instrument: net exchange execution + exact per-strategy virtual split.
  - Restart recovery + automatic reconciliation:
      sum(virtual_positions[*, inst].qty) == exchange_positions[inst].qty
      sum(virtual fees) == sum(fill fees), sum(virtual funding) == sum(funding ledger)
  - Strict 3-pool accounting: carry / directional / reserve (reserve NEVER auto-tapped).
  - Four separated operator actions:
      1. pause/resume new entries (no liquidation)
      2. cancel all open orders
      3. exit single strategy (re-runs risk gate if net exchange exposure increases!)
      4. emergency flatten all (SWAP first, SPOT second; locks killed state)
  - Zero-key cold start for friends: loads real local OKX archive if present, otherwise
    deterministic built-in 420-day multi-coin sample (honestly labeled).
"""

from __future__ import annotations

from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any

from .broker import CATOS_ORDER_TAG, assert_mode_authorized, make_cl_ord_id
from .config import (
    DIRECTIONAL_STRATEGY_IDS,
    STRATEGY_IDS,
    STRATEGY_LABELS,
    LitePortfolioConfig,
)
from .reconciler import is_kill_switch_engaged
from .risk import evaluate_config_and_stress
from .strategies import ALL_10_SWAPS, CARRY_3_COINS, DailyBar

D = Decimal
ZERO = D("0")
ONE = D("1")
TWO = D("2")
HUNDRED = D("100")
BPS = D("10000")
DAY_MS = 86_400_000
TAIPEI_TZ = timezone(timedelta(hours=8))

ACCOUNTING_CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
ACCOUNTING_CTX.traps[FloatOperation] = True

# Realistic OKX LV1 fee assumptions (Spot Maker 8 bps, Swap Maker 2 bps, Swap Taker 5 bps)
SPOT_MAKER_FEE = D("0.0008")
SWAP_MAKER_FEE = D("0.0002")
SWAP_TAKER_FEE = D("0.0005")
TAKER_SLIP = D("0.0002")


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _taipei_today() -> str:
    return datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")


def _quant(val: Decimal, places: str = "0.00000001") -> Decimal:
    with localcontext(ACCOUNTING_CTX):
        return val.quantize(D(places), rounding=ROUND_HALF_EVEN)


class MarketSeriesStore:
    """Loads real OKX local archive (data/okx/btcdom-research) or deterministic built-in fallback."""

    def __init__(self, data_dir: Path | None = None):
        self.data_dir = data_dir
        self.source: str = "synthetic_fallback"
        self.source_label: str = "內建 420 日確定性體驗樣本（免下載大檔）"
        self.daily_bars: dict[str, list[DailyBar]] = {}
        self.spot_closes: dict[str, dict[int, Decimal]] = {}
        self.daily_funding_by_coin: dict[str, dict[int, Decimal]] = {}
        self.common_days: list[int] = []
        self._load()

    def _load(self) -> None:
        if self.data_dir and (self.data_dir / "BTC-USDT-SWAP" / "candles_4h.csv").is_file():
            self._load_okx_archive(self.data_dir)
            if len(self.common_days) >= 380:
                self.source = "okx_local_archive"
                self.source_label = "本機 OKX 真實歷史歸檔 (data/okx/btcdom-research)"
                return
        self._build_synthetic_fallback()

    def _load_okx_archive(self, root: Path) -> None:
        bars_by_sym: dict[str, dict[int, DailyBar]] = {}
        for sym in ALL_10_SWAPS:
            cpath = root / sym / "candles_4h.csv"
            if not cpath.is_file():
                continue
            buckets: dict[int, list[tuple[int, Decimal, Decimal, Decimal, Decimal]]] = {}
            with cpath.open("r", encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    ms = int(row["open_time_ms"])
                    day = (ms // DAY_MS) * DAY_MS
                    buckets.setdefault(day, []).append(
                        (ms, D(row["open"]), D(row["high"]), D(row["low"]), D(row["close"]))
                    )
            day_map: dict[int, DailyBar] = {}
            for day in sorted(buckets):
                pts = sorted(buckets[day], key=lambda x: x[0])
                if len(pts) < 6:
                    continue
                day_map[day] = DailyBar(
                    open_time_ms=day,
                    open=pts[0][1],
                    high=max(p[2] for p in pts),
                    low=min(p[3] for p in pts),
                    close=pts[-1][4],
                )
            bars_by_sym[sym] = day_map

            fpath = root / sym / "funding_full.csv"
            coin = sym.split("-")[0]
            if fpath.is_file():
                fmap: dict[int, Decimal] = {}
                with fpath.open("r", encoding="utf-8", newline="") as f:
                    for row in csv.DictReader(f):
                        ms = int(row["funding_time_ms"])
                        day = (ms // DAY_MS) * DAY_MS
                        fmap[day] = fmap.get(day, ZERO) + D(row["funding_rate"])
                self.daily_funding_by_coin[coin] = fmap

        if "BTC-USDT-SWAP" not in bars_by_sym:
            return

        # Intersect days across all loaded swaps (keep trailing 520 days for fast interactive stepping)
        common = set(bars_by_sym["BTC-USDT-SWAP"].keys())
        for sym, dmap in bars_by_sym.items():
            common &= set(dmap.keys())
        sorted_days = sorted(common)
        # Keep up to 1600 days (~4.4 years) so fixed-param backtest has full multi-year coverage
        if len(sorted_days) > 1600:
            sorted_days = sorted_days[-1600:]
        self.common_days = sorted_days
        for sym, dmap in bars_by_sym.items():
            self.daily_bars[sym] = [dmap[d] for d in sorted_days]

        # Spot closes aligned to common_days
        for coin in CARRY_3_COINS:
            sp = f"{coin}-USDT"
            cpath = root / sp / "candles_4h.csv"
            smap: dict[int, Decimal] = {}
            if cpath.is_file():
                with cpath.open("r", encoding="utf-8", newline="") as f:
                    for row in csv.DictReader(f):
                        ms = int(row["open_time_ms"])
                        day = (ms // DAY_MS) * DAY_MS
                        smap[day] = D(row["close"])
            self.spot_closes[sp] = smap

    def _build_synthetic_fallback(self) -> None:
        """Deterministic 420-day pure-Decimal sample so friends can run Paper with zero data files."""
        with localcontext(ACCOUNTING_CTX):
            n_days = 420
            start_day = int(datetime(2025, 10, 1, tzinfo=timezone.utc).timestamp() * 1000)
            self.common_days = [start_day + i * DAY_MS for i in range(n_days)]
            base_prices = {
                "BTC-USDT-SWAP": D("62000"),
                "ETH-USDT-SWAP": D("2800"),
                "SOL-USDT-SWAP": D("150"),
                "XRP-USDT-SWAP": D("0.60"),
                "DOGE-USDT-SWAP": D("0.14"),
                "ADA-USDT-SWAP": D("0.42"),
                "LINK-USDT-SWAP": D("14.5"),
                "AVAX-USDT-SWAP": D("28.0"),
                "TRX-USDT-SWAP": D("0.16"),
                "BNB-USDT-SWAP": D("580"),
            }
            for idx, sym in enumerate(ALL_10_SWAPS):
                px = base_prices[sym]
                bars: list[DailyBar] = []
                fmap: dict[int, Decimal] = {}
                coin = sym.split("-")[0]
                for i, day_ms in enumerate(self.common_days):
                    # Deterministic pseudo-cycle with gentle trend & realistic volatility
                    h = int(hashlib.sha256(f"{sym}:{i}".encode("utf-8")).hexdigest()[:6], 16)
                    # Map hash to [-0.028, +0.030] daily return
                    step_ret = (D(h % 5801) - D("2800")) / D("100000")
                    trend_bias = D("0.0012") if (i // 45 + idx) % 3 != 0 else D("-0.0007")
                    o = px
                    c = max(px * D("0.20"), round(px * (ONE + step_ret + trend_bias), 6))
                    hi = max(o, c) * D("1.015")
                    lo = min(o, c) * D("0.985")
                    bars.append(DailyBar(day_ms, o, round(hi, 6), round(lo, 6), c))
                    px = c
                    fmap[day_ms] = D("0.00024") if i % 11 != 0 else D("-0.00006")
                self.daily_bars[sym] = bars
                self.daily_funding_by_coin[coin] = fmap

            for coin in CARRY_3_COINS:
                sp = f"{coin}-USDT"
                sw = f"{coin}-USDT-SWAP"
                self.spot_closes[sp] = {
                    b.open_time_ms: round(b.close * D("0.9997"), 6) for b in self.daily_bars[sw]
                }

    def default_paper_start_index(self) -> int:
        # Leave 30 trailing days so user/friend can click "推進模擬日" repeatedly on real data!
        if len(self.common_days) >= 400:
            return len(self.common_days) - 31
        return max(366, len(self.common_days) - 10)

    def snapshot_at(self, bar_index: int) -> dict[str, Any]:
        """Build a point-in-time market dict (zero look-ahead) at bar_index."""
        idx = max(366, min(bar_index, len(self.common_days) - 1))
        day_ms = self.common_days[idx]
        as_of_utc = datetime.fromtimestamp((day_ms + DAY_MS) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

        daily_bars: dict[str, list[DailyBar]] = {}
        daily_closes: dict[str, list[Decimal]] = {}
        latest_prices: dict[str, Decimal] = {}
        funding_30d_pct: dict[str, Decimal] = {}
        daily_funding_rate: dict[str, Decimal] = {}

        with localcontext(ACCOUNTING_CTX):
            for sym, all_bars in self.daily_bars.items():
                sl = all_bars[: idx + 1]
                daily_bars[sym] = sl
                daily_closes[sym] = [b.close for b in sl]
                latest_prices[sym] = sl[-1].close
                coin = sym.split("-")[0]
                fmap = self.daily_funding_by_coin.get(coin, {})
                daily_funding_rate[coin] = fmap.get(day_ms, ZERO)
                trailing = sum((fmap.get(self.common_days[j], ZERO) for j in range(max(0, idx - 29), idx + 1)), ZERO)
                funding_30d_pct[coin] = round(trailing * HUNDRED, 3)

            for coin in CARRY_3_COINS:
                sp = f"{coin}-USDT"
                sw = f"{coin}-USDT-SWAP"
                sp_px = self.spot_closes.get(sp, {}).get(day_ms)
                latest_prices[sp] = sp_px if (sp_px and sp_px > ZERO) else latest_prices[sw]

        return {
            "bar_index": idx,
            "max_bar_index": len(self.common_days) - 1,
            "day_ms": day_ms,
            "as_of_utc": as_of_utc,
            "day_slot": int(day_ms // DAY_MS) % 7,
            "source": self.source,
            "source_label": self.source_label,
            "daily_bars": daily_bars,
            "daily_closes": daily_closes,
            "latest_prices": latest_prices,
            "funding_30d_pct": funding_30d_pct,
            "daily_funding_rate": daily_funding_rate,
        }


class LitePaperEngine:
    """Persistent SQLite WAL single-account 3-pool Paper engine with virtual/exchange reconciliation."""

    mode = "paper"

    def __init__(
        self,
        *,
        work_dir: Path,
        market_store: MarketSeriesStore,
        external_kill_switch_path: Path | None = None,
    ):
        assert_mode_authorized(self.mode)
        self.work_dir = work_dir
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.work_dir / "lite_paper.sqlite3"
        self.market_store = market_store
        self.external_kill_switch_path = external_kill_switch_path
        self._init_db()
        self._ensure_initialized()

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
                CREATE TABLE IF NOT EXISTS kv_state (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS virtual_positions (
                    strategy_id TEXT NOT NULL,
                    inst_id TEXT NOT NULL,
                    qty TEXT NOT NULL,
                    avg_entry_px TEXT NOT NULL,
                    realized_pnl TEXT NOT NULL,
                    fees_paid TEXT NOT NULL,
                    funding_pnl TEXT NOT NULL,
                    PRIMARY KEY (strategy_id, inst_id)
                );
                CREATE TABLE IF NOT EXISTS exchange_positions (
                    inst_id TEXT PRIMARY KEY,
                    qty TEXT NOT NULL,
                    avg_entry_px TEXT NOT NULL,
                    isolated_margin TEXT NOT NULL,
                    td_mode TEXT NOT NULL,
                    leverage TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS orders (
                    cl_ord_id TEXT PRIMARY KEY,
                    ts_utc TEXT NOT NULL,
                    inst_id TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    reduce_only INTEGER NOT NULL,
                    requested_qty TEXT NOT NULL,
                    filled_qty TEXT NOT NULL,
                    avg_px TEXT NOT NULL,
                    fee_usdt TEXT NOT NULL,
                    state TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    tag TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fills (
                    fill_id TEXT PRIMARY KEY,
                    cl_ord_id TEXT NOT NULL,
                    ts_utc TEXT NOT NULL,
                    inst_id TEXT NOT NULL,
                    side TEXT NOT NULL,
                    qty TEXT NOT NULL,
                    price TEXT NOT NULL,
                    fee_usdt TEXT NOT NULL,
                    strategy_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS funding_ledger (
                    event_id TEXT PRIMARY KEY,
                    ts_utc TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    inst_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    rate TEXT NOT NULL,
                    notional_usdt TEXT NOT NULL,
                    amount_usdt TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    level TEXT NOT NULL,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS equity_curve (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    as_of_date TEXT NOT NULL,
                    total_equity TEXT NOT NULL,
                    carry_equity TEXT NOT NULL,
                    directional_equity TEXT NOT NULL,
                    reserve_cash TEXT NOT NULL,
                    reconciled INTEGER NOT NULL
                );
                """
            )

    def _kv_get(self, conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
        row = conn.execute("SELECT v FROM kv_state WHERE k = ?", (key,)).fetchone()
        if row is None:
            return default
        return json.loads(row["v"])

    def _kv_set(self, conn: sqlite3.Connection, key: str, value: Any) -> None:
        conn.execute(
            "INSERT INTO kv_state (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def _log_event(
        self, conn: sqlite3.Connection, level: str, category: str, title: str, detail: dict[str, Any] | None = None
    ) -> None:
        conn.execute(
            "INSERT INTO audit_events (ts_utc, level, category, title, detail_json) VALUES (?, ?, ?, ?, ?)",
            (_now_utc_iso(), level, category, title, json.dumps(detail or {}, ensure_ascii=False)),
        )

    def _ensure_initialized(self) -> None:
        with self._connect() as conn:
            if self._kv_get(conn, "initialized"):
                # Restart recovery: verify virtual == exchange on cold boot!
                rec = self._reconcile_conn(conn)
                self._kv_set(conn, "reconcile_status", rec)
                self._log_event(
                    conn,
                    "info" if rec["reconciled"] else "error",
                    "restart",
                    "重啟載入與實倉對帳完成" if rec["reconciled"] else "重啟對帳發現漂移，已阻擋新增風險",
                    rec,
                )
                return
            self._reset_conn(conn, LitePortfolioConfig())

    def _reset_conn(self, conn: sqlite3.Connection, cfg: LitePortfolioConfig) -> None:
        for tbl in (
            "virtual_positions",
            "exchange_positions",
            "orders",
            "fills",
            "funding_ledger",
            "audit_events",
            "equity_curve",
        ):
            conn.execute(f"DELETE FROM {tbl}")
        start_idx = self.market_store.default_paper_start_index()
        snap = self.market_store.snapshot_at(start_idx)
        self._kv_set(conn, "initialized", True)
        self._kv_set(conn, "config", cfg.to_dict())
        self._kv_set(conn, "bar_index", start_idx)
        self._kv_set(conn, "run_state", "ready")  # ready | running | paused | killed
        self._kv_set(conn, "step_count", 0)
        self._kv_set(conn, "xsmom_tranches", [])
        self._kv_set(conn, "carry_cash_usdt", str(cfg.carry_budget_usdt))
        self._kv_set(conn, "directional_cash_usdt", str(cfg.directional_budget_usdt))
        self._kv_set(conn, "reserve_cash_usdt", str(cfg.reserve_budget_usdt))
        self._kv_set(conn, "taipei_day", _taipei_today())
        self._kv_set(conn, "day_baseline_equity", str(cfg.total_capital_usdt))
        self._kv_set(conn, "soft_latched", False)
        self._kv_set(conn, "hard_latched", False)
        self._kv_set(conn, "killed", False)
        self._kv_set(conn, "kill_reason", "")
        self._kv_set(conn, "open_orders_count", 0)
        rec = self._reconcile_conn(conn)
        self._kv_set(conn, "reconcile_status", rec)
        conn.execute(
            """
            INSERT INTO equity_curve
              (ts_utc, as_of_date, total_equity, carry_equity, directional_equity, reserve_cash, reconciled)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            (
                _now_utc_iso(),
                snap["as_of_utc"],
                str(round(cfg.total_capital_usdt, 2)),
                str(round(cfg.carry_budget_usdt, 2)),
                str(round(cfg.directional_budget_usdt, 2)),
                str(round(cfg.reserve_budget_usdt, 2)),
            ),
        )
        self._log_event(
            conn,
            "info",
            "init",
            f"免金鑰 Paper 帳戶初始化完成（{round(cfg.total_capital_usdt, 2)} USDT）",
            {
                "carry_budget": str(cfg.carry_budget_usdt),
                "directional_budget": str(cfg.directional_budget_usdt),
                "reserve_budget": str(cfg.reserve_budget_usdt),
                "source": self.market_store.source,
                "as_of_utc": snap["as_of_utc"],
            },
        )

    def get_config(self) -> LitePortfolioConfig:
        with self._connect() as conn:
            return LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))

    def _compute_pool_equities(
        self, conn: sqlite3.Connection, prices: dict[str, Decimal]
    ) -> dict[str, Decimal]:
        """Mark-to-market pool equities strictly separating carry, directional, and locked reserve."""
        with localcontext(ACCOUNTING_CTX):
            carry_cash = D(self._kv_get(conn, "carry_cash_usdt", "400"))
            dir_cash = D(self._kv_get(conn, "directional_cash_usdt", "450"))
            reserve_cash = D(self._kv_get(conn, "reserve_cash_usdt", "150"))

            carry_mtm = ZERO
            dir_mtm = ZERO
            carry_spot_val = ZERO
            carry_swap_margin = ZERO
            dir_swap_margin = ZERO
            cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))

            rows = conn.execute("SELECT strategy_id, inst_id, qty, avg_entry_px FROM virtual_positions").fetchall()
            for r in rows:
                qty = D(r["qty"])
                if qty == ZERO:
                    continue
                entry = D(r["avg_entry_px"])
                px = prices.get(r["inst_id"], entry)
                is_swap = r["inst_id"].endswith("-SWAP")
                if r["strategy_id"] == "carry_3_spot_swap":
                    if is_swap:
                        margin = abs(qty) * entry / cfg.contract_leverage
                        upnl = qty * (px - entry)
                        carry_swap_margin += margin
                        carry_mtm += margin + upnl
                    else:
                        val = qty * px
                        carry_spot_val += val
                        carry_mtm += val
                else:
                    margin = abs(qty) * entry / cfg.contract_leverage
                    upnl = qty * (px - entry)
                    dir_swap_margin += margin
                    dir_mtm += margin + upnl

            carry_eq = carry_cash + carry_mtm
            dir_eq = dir_cash + dir_mtm
            total_eq = carry_eq + dir_eq + reserve_cash
            return {
                "total_equity": total_eq,
                "carry_equity": carry_eq,
                "directional_equity": dir_eq,
                "reserve_cash": reserve_cash,
                "carry_free_cash": carry_cash,
                "directional_free_cash": dir_cash,
                "carry_spot_value": carry_spot_val,
                "carry_swap_margin": carry_swap_margin,
                "directional_swap_margin": dir_swap_margin,
            }

    def _reconcile_conn(self, conn: sqlite3.Connection) -> dict[str, Any]:
        """Verify sum(virtual qty) == exchange qty and sum(virtual fees/funding) == ledger totals."""
        with localcontext(ACCOUNTING_CTX):
            v_qty: dict[str, Decimal] = {}
            v_fees = ZERO
            v_funding = ZERO
            for r in conn.execute("SELECT inst_id, qty, fees_paid, funding_pnl FROM virtual_positions").fetchall():
                q = D(r["qty"])
                v_qty[r["inst_id"]] = v_qty.get(r["inst_id"], ZERO) + q
                v_fees += D(r["fees_paid"])
                v_funding += D(r["funding_pnl"])

            ex_qty: dict[str, Decimal] = {}
            for r in conn.execute("SELECT inst_id, qty FROM exchange_positions").fetchall():
                ex_qty[r["inst_id"]] = D(r["qty"])

            mismatches: list[dict[str, str]] = []
            max_qty_drift = ZERO
            for inst_id in sorted(set(v_qty) | set(ex_qty)):
                vq = v_qty.get(inst_id, ZERO)
                eq = ex_qty.get(inst_id, ZERO)
                drift = abs(vq - eq)
                if drift > max_qty_drift:
                    max_qty_drift = drift
                if drift > D("0.000001"):
                    mismatches.append(
                        {
                            "inst_id": inst_id,
                            "virtual_sum_qty": str(round(vq, 8)),
                            "exchange_qty": str(round(eq, 8)),
                            "drift": str(round(drift, 8)),
                        }
                    )

            fill_fees = sum((D(r["fee_usdt"]) for r in conn.execute("SELECT fee_usdt FROM fills").fetchall()), ZERO)
            ledger_funding = sum(
                (D(r["amount_usdt"]) for r in conn.execute("SELECT amount_usdt FROM funding_ledger").fetchall()), ZERO
            )
            fee_drift = abs(v_fees - fill_fees)
            funding_drift = abs(v_funding - ledger_funding)
            reconciled = (len(mismatches) == 0) and (fee_drift <= D("0.0001")) and (funding_drift <= D("0.0001"))
            return {
                "reconciled": reconciled,
                "checked_at_utc": _now_utc_iso(),
                "max_qty_drift": str(round(max_qty_drift, 8)),
                "fee_drift_usdt": str(round(fee_drift, 6)),
                "funding_drift_usdt": str(round(funding_drift, 6)),
                "mismatches": mismatches,
            }

    def preview_config(self, raw_patch: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as conn:
            cur_cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))
            cand_cfg = LitePortfolioConfig.from_dict(raw_patch, base=cur_cfg)
            idx = int(self._kv_get(conn, "bar_index", self.market_store.default_paper_start_index()))
            snap = self.market_store.snapshot_at(idx)
            pools = self._compute_pool_equities(conn, snap["latest_prices"])
            tranches_raw = self._kv_get(conn, "xsmom_tranches", [])
            tranches = [{k: D(v) for k, v in tr.items()} for tr in tranches_raw] if tranches_raw else None

            # Use candidate pool budgets directly so slider / budget preview reflects intended allocation
            ev = evaluate_config_and_stress(
                cand_cfg,
                snap,
                carry_equity_usdt=cand_cfg.carry_budget_usdt,
                directional_equity_usdt=cand_cfg.directional_budget_usdt,
                reserve_cash_usdt=cand_cfg.reserve_budget_usdt,
                prev_xsmom_tranches=tranches,
            )
            return {
                "approved": ev.approved,
                "zone": ev.zone,
                "reject_reasons": ev.reject_reasons,
                "warnings": ev.warnings,
                "candidate_config": cand_cfg.to_dict(),
                "summary": ev.summary,
                "per_instrument": ev.per_instrument,
                "carry_stress": ev.carry_stress,
                "as_of_utc": snap["as_of_utc"],
                "current_total_equity_usdt": str(round(pools["total_equity"], 2)),
            }

    def apply_config(self, raw_patch: dict[str, Any]) -> dict[str, Any]:
        preview = self.preview_config(raw_patch)
        if not preview["approved"]:
            return {"applied": False, **preview}

        with self._connect() as conn:
            old_cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))
            new_cfg = LitePortfolioConfig.from_dict(preview["candidate_config"])
            # Adjust free cash proportionally only when total_capital hasn't been traded yet (step_count == 0)
            step_count = int(self._kv_get(conn, "step_count", 0))
            if step_count == 0 and not conn.execute("SELECT 1 FROM exchange_positions LIMIT 1").fetchone():
                self._kv_set(conn, "carry_cash_usdt", str(new_cfg.carry_budget_usdt))
                self._kv_set(conn, "directional_cash_usdt", str(new_cfg.directional_budget_usdt))
                self._kv_set(conn, "reserve_cash_usdt", str(new_cfg.reserve_budget_usdt))
                self._kv_set(conn, "day_baseline_equity", str(new_cfg.total_capital_usdt))

            self._kv_set(conn, "config", new_cfg.to_dict())
            self._log_event(
                conn,
                "info",
                "config",
                f"更新配置（合約槓桿 {new_cfg.contract_leverage}x、方向倍率 {new_cfg.directional_multiplier}x）",
                {
                    "old_multiplier": str(old_cfg.directional_multiplier),
                    "new_multiplier": str(new_cfg.directional_multiplier),
                    "old_leverage": str(old_cfg.contract_leverage),
                    "new_leverage": str(new_cfg.contract_leverage),
                    "zone": preview["zone"],
                },
            )
        return {"applied": True, **preview}

    def _apply_single_writer_deltas(
        self,
        conn: sqlite3.Connection,
        *,
        cfg: LitePortfolioConfig,
        prices: dict[str, Decimal],
        target_virtual: dict[str, dict[str, Decimal]],  # strategy_id -> {inst_id: target_qty}
        exec_modes: dict[str, str],
        run_key: str,
        reason: str,
        block_increase: bool,
    ) -> dict[str, Any]:
        """Single-writer per instrument: reduce/close first, then open/increase; exact virtual fee split."""
        with localcontext(ACCOUNTING_CTX):
            # Load current virtual and exchange state
            v_state: dict[tuple[str, str], dict[str, Decimal]] = {}
            for r in conn.execute("SELECT * FROM virtual_positions").fetchall():
                v_state[(r["strategy_id"], r["inst_id"])] = {
                    "qty": D(r["qty"]),
                    "avg_entry_px": D(r["avg_entry_px"]),
                    "realized_pnl": D(r["realized_pnl"]),
                    "fees_paid": D(r["fees_paid"]),
                    "funding_pnl": D(r["funding_pnl"]),
                }
            ex_state: dict[str, dict[str, Decimal]] = {}
            for r in conn.execute("SELECT * FROM exchange_positions").fetchall():
                ex_state[r["inst_id"]] = {
                    "qty": D(r["qty"]),
                    "avg_entry_px": D(r["avg_entry_px"]),
                    "isolated_margin": D(r["isolated_margin"]),
                }

            carry_cash = D(self._kv_get(conn, "carry_cash_usdt", "400"))
            dir_cash = D(self._kv_get(conn, "directional_cash_usdt", "450"))

            all_insts = set(ex_state.keys())
            for sid in STRATEGY_IDS:
                all_insts |= set(target_virtual.get(sid, {}).keys())
            for _, inst in v_state.keys():
                all_insts.add(inst)

            # Classify reduces/exits FIRST (SWAP before SPOT when flattening), then increases
            plan_items: list[tuple[int, str, dict[str, Decimal], Decimal, Decimal, bool]] = []
            skipped: list[str] = []

            for inst_id in sorted(all_insts):
                px = prices.get(inst_id)
                if not px or px <= ZERO:
                    continue
                cur_ex_qty = ex_state.get(inst_id, {}).get("qty", ZERO)
                per_strat_dq: dict[str, Decimal] = {}
                tgt_ex_qty = ZERO
                for sid in STRATEGY_IDS:
                    cur_vq = v_state.get((sid, inst_id), {}).get("qty", ZERO)
                    tgt_vq = _quant(target_virtual.get(sid, {}).get(inst_id, ZERO))
                    dq = _quant(tgt_vq - cur_vq)
                    if abs(dq) * px >= D("0.05"):
                        per_strat_dq[sid] = dq
                        tgt_ex_qty += tgt_vq
                    else:
                        tgt_ex_qty += cur_vq

                net_dq = _quant(tgt_ex_qty - cur_ex_qty)
                if not per_strat_dq:
                    continue
                # Respect min_trade & rebalance buffer ONLY when keeping same direction and not exiting to zero
                is_zeroing_any = any(
                    _quant(target_virtual.get(sid, {}).get(inst_id, ZERO)) == ZERO
                    and v_state.get((sid, inst_id), {}).get("qty", ZERO) != ZERO
                    for sid in per_strat_dq
                )
                if not is_zeroing_any and abs(net_dq) * px < cfg.min_trade_usdt:
                    skipped.append(f"{inst_id}:below_min_trade")
                    continue

                is_reduce_net = abs(tgt_ex_qty) < abs(cur_ex_qty) or (cur_ex_qty != ZERO and tgt_ex_qty == ZERO)
                is_increase_net = abs(tgt_ex_qty) > abs(cur_ex_qty)
                if block_increase and is_increase_net:
                    # Drop strategies attempting to increase; keep reductions only
                    reduced_dqs = {}
                    for sid, dq in per_strat_dq.items():
                        cur_vq = v_state.get((sid, inst_id), {}).get("qty", ZERO)
                        if abs(cur_vq + dq) < abs(cur_vq):
                            reduced_dqs[sid] = dq
                    if not reduced_dqs:
                        skipped.append(f"{inst_id}:blocked_increase")
                        continue
                    per_strat_dq = reduced_dqs
                    net_dq = _quant(sum(per_strat_dq.values(), ZERO))
                    is_reduce_net = True

                # Priority: 0 = reduce SWAP, 1 = reduce SPOT, 2 = open/increase SPOT, 3 = open/increase SWAP
                is_swap = inst_id.endswith("-SWAP")
                if is_reduce_net:
                    prio = 0 if is_swap else 1
                else:
                    prio = 2 if not is_swap else 3
                plan_items.append((prio, inst_id, per_strat_dq, net_dq, px, is_reduce_net))

            plan_items.sort(key=lambda x: (x[0], x[1]))

            executed_orders: list[dict[str, Any]] = []
            ts_now = _now_utc_iso()

            for _, inst_id, per_strat_dq, net_dq, px, is_reduce_net in plan_items:
                is_swap = inst_id.endswith("-SWAP")
                exec_mode = exec_modes.get(inst_id, "TAKER")
                fee_rate = (
                    SPOT_MAKER_FEE
                    if not is_swap
                    else (SWAP_MAKER_FEE if exec_mode == "MAKER_CHASE" else SWAP_TAKER_FEE)
                )
                # Execute net delta on simulated exchange (if net_dq == 0, internal crossing saves exchange fee!)
                net_abs = abs(net_dq)
                side = "buy" if net_dq > ZERO else "sell"
                if net_abs > ZERO:
                    slip = ZERO if exec_mode == "MAKER_CHASE" else TAKER_SLIP
                    fill_px = round(px * (ONE + slip) if side == "buy" else px * (ONE - slip), 6)
                    ex_fee = _quant(net_abs * fill_px * fee_rate, "0.000001")
                    cl_id = make_cl_ord_id("ord", inst_id, run_key, f"{reason}_{side}")
                    # Idempotency check
                    if conn.execute("SELECT 1 FROM orders WHERE cl_ord_id = ?", (cl_id,)).fetchone():
                        continue
                    strat_label = "+".join(sorted(per_strat_dq.keys()))
                    conn.execute(
                        """
                        INSERT INTO orders
                          (cl_ord_id, ts_utc, inst_id, side, order_type, reduce_only,
                           requested_qty, filled_qty, avg_px, fee_usdt, state, strategy_id, reason, tag)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            cl_id,
                            ts_now,
                            inst_id,
                            side,
                            "post_only" if exec_mode == "MAKER_CHASE" else "market",
                            1 if (is_reduce_net and is_swap) else 0,
                            str(net_abs),
                            str(net_abs),
                            str(fill_px),
                            str(ex_fee),
                            "FILLED",
                            strat_label,
                            reason,
                            CATOS_ORDER_TAG,
                        ),
                    )
                    # Update exchange position
                    prev_ex = ex_state.get(
                        inst_id, {"qty": ZERO, "avg_entry_px": fill_px, "isolated_margin": ZERO}
                    )
                    new_ex_qty = _quant(prev_ex["qty"] + net_dq)
                    if abs(new_ex_qty) <= D("0.0000001"):
                        ex_state.pop(inst_id, None)
                    else:
                        if prev_ex["qty"] == ZERO or (prev_ex["qty"] > ZERO) != (new_ex_qty > ZERO):
                            new_avg = fill_px
                        elif abs(new_ex_qty) > abs(prev_ex["qty"]):
                            new_avg = round(
                                (abs(prev_ex["qty"]) * prev_ex["avg_entry_px"] + net_abs * fill_px) / abs(new_ex_qty),
                                6,
                            )
                        else:
                            new_avg = prev_ex["avg_entry_px"]
                        new_margin = (
                            _quant(abs(new_ex_qty) * new_avg / cfg.contract_leverage, "0.000001")
                            if is_swap
                            else ZERO
                        )
                        ex_state[inst_id] = {
                            "qty": new_ex_qty,
                            "avg_entry_px": new_avg,
                            "isolated_margin": new_margin,
                        }
                    executed_orders.append(
                        {
                            "cl_ord_id": cl_id,
                            "inst_id": inst_id,
                            "side": side,
                            "qty": str(round(net_abs, 6)),
                            "fill_px": str(fill_px),
                            "fee_usdt": str(ex_fee),
                            "exec_mode": exec_mode,
                            "strategies": sorted(per_strat_dq.keys()),
                        }
                    )
                else:
                    fill_px = px
                    ex_fee = ZERO
                    cl_id = make_cl_ord_id("xng", inst_id, run_key, reason)

                # Distribute exact fee & fills across participating virtual strategies (sum == ex_fee strictly!)
                total_abs_dq = sum((abs(q) for q in per_strat_dq.values()), ZERO)
                ordered_sids = sorted(per_strat_dq.keys())
                remaining_fee = ex_fee

                for i_s, sid in enumerate(ordered_sids):
                    dq = per_strat_dq[sid]
                    if i_s == len(ordered_sids) - 1:
                        s_fee = remaining_fee
                    else:
                        s_fee = _quant(ex_fee * (abs(dq) / total_abs_dq), "0.000001") if total_abs_dq > ZERO else ZERO
                        remaining_fee -= s_fee

                    prev_v = v_state.get(
                        (sid, inst_id),
                        {
                            "qty": ZERO,
                            "avg_entry_px": fill_px,
                            "realized_pnl": ZERO,
                            "fees_paid": ZERO,
                            "funding_pnl": ZERO,
                        },
                    )
                    old_q = prev_v["qty"]
                    old_avg = prev_v["avg_entry_px"]
                    new_q = _quant(old_q + dq)
                    rpnl_delta = ZERO

                    # Compute pool cash impact for this virtual strategy
                    is_carry = sid == "carry_3_spot_swap"
                    if not is_swap:
                        # Spot buy spends cash, spot sell receives cash
                        cash_delta = -(dq * fill_px) - s_fee
                        if old_q > ZERO and dq < ZERO:
                            closed = min(old_q, abs(dq))
                            rpnl_delta = closed * (fill_px - old_avg)
                    else:
                        # Isolated SWAP margin accounting
                        old_margin = abs(old_q) * old_avg / cfg.contract_leverage
                        if old_q == ZERO:
                            new_avg = fill_px
                            new_margin = abs(new_q) * new_avg / cfg.contract_leverage
                            cash_delta = -new_margin - s_fee
                        elif (old_q > ZERO and dq > ZERO) or (old_q < ZERO and dq < ZERO):
                            new_avg = round((abs(old_q) * old_avg + abs(dq) * fill_px) / abs(new_q), 6)
                            new_margin = abs(new_q) * new_avg / cfg.contract_leverage
                            cash_delta = -(new_margin - old_margin) - s_fee
                        else:
                            # Reducing or reversing
                            close_qty = min(abs(old_q), abs(dq))
                            sign_old = ONE if old_q > ZERO else -ONE
                            rpnl_delta = sign_old * close_qty * (fill_px - old_avg)
                            if abs(new_q) <= D("0.0000001"):
                                new_q = ZERO
                                new_avg = fill_px
                                new_margin = ZERO
                            elif (old_q > ZERO) == (new_q > ZERO):
                                new_avg = old_avg
                                new_margin = abs(new_q) * new_avg / cfg.contract_leverage
                            else:
                                new_avg = fill_px
                                new_margin = abs(new_q) * new_avg / cfg.contract_leverage
                            cash_delta = (old_margin - new_margin) + rpnl_delta - s_fee

                    if not is_swap:
                        if abs(new_q) <= D("0.0000001"):
                            new_q = ZERO
                            new_avg = fill_px
                        elif old_q == ZERO or (old_q > ZERO and dq > ZERO):
                            new_avg = round((abs(old_q) * old_avg + abs(dq) * fill_px) / abs(new_q), 6) if new_q != ZERO else fill_px
                        else:
                            new_avg = old_avg

                    if is_carry:
                        carry_cash += cash_delta
                    else:
                        dir_cash += cash_delta

                    v_state[(sid, inst_id)] = {
                        "qty": new_q,
                        "avg_entry_px": new_avg,
                        "realized_pnl": prev_v["realized_pnl"] + rpnl_delta,
                        "fees_paid": prev_v["fees_paid"] + s_fee,
                        "funding_pnl": prev_v["funding_pnl"],
                    }

                    if net_abs > ZERO or s_fee > ZERO:
                        fill_id = make_cl_ord_id("fil", f"{inst_id}:{sid}", run_key, reason)
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO fills
                              (fill_id, cl_ord_id, ts_utc, inst_id, side, qty, price, fee_usdt, strategy_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                fill_id,
                                cl_id,
                                ts_now,
                                inst_id,
                                "buy" if dq > ZERO else "sell",
                                str(abs(dq)),
                                str(fill_px),
                                str(s_fee),
                                sid,
                            ),
                        )

            # Persist updated virtual & exchange positions and pool cash (reserve untouched!)
            conn.execute("DELETE FROM virtual_positions")
            for (sid, inst_id), st in v_state.items():
                if st["qty"] == ZERO and st["realized_pnl"] == ZERO and st["fees_paid"] == ZERO and st["funding_pnl"] == ZERO:
                    continue
                conn.execute(
                    """
                    INSERT INTO virtual_positions
                      (strategy_id, inst_id, qty, avg_entry_px, realized_pnl, fees_paid, funding_pnl)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid,
                        inst_id,
                        str(st["qty"]),
                        str(st["avg_entry_px"]),
                        str(_quant(st["realized_pnl"], "0.000001")),
                        str(_quant(st["fees_paid"], "0.000001")),
                        str(_quant(st["funding_pnl"], "0.000001")),
                    ),
                )

            conn.execute("DELETE FROM exchange_positions")
            for inst_id, st in ex_state.items():
                if st["qty"] == ZERO:
                    continue
                conn.execute(
                    """
                    INSERT INTO exchange_positions
                      (inst_id, qty, avg_entry_px, isolated_margin, td_mode, leverage)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        inst_id,
                        str(st["qty"]),
                        str(st["avg_entry_px"]),
                        str(st["isolated_margin"]),
                        cfg.td_mode,
                        str(cfg.contract_leverage),
                    ),
                )

            self._kv_set(conn, "carry_cash_usdt", str(_quant(carry_cash, "0.000001")))
            self._kv_set(conn, "directional_cash_usdt", str(_quant(dir_cash, "0.000001")))
            return {"executed_orders": executed_orders, "skipped": skipped}

    def _settle_funding_for_day(self, conn: sqlite3.Connection, snap: dict[str, Any]) -> list[dict[str, Any]]:
        """Settle daily funding across virtual SWAP positions and split identically into funding_ledger."""
        settled: list[dict[str, Any]] = []
        with localcontext(ACCOUNTING_CTX):
            carry_cash = D(self._kv_get(conn, "carry_cash_usdt", "400"))
            dir_cash = D(self._kv_get(conn, "directional_cash_usdt", "450"))
            rows = conn.execute("SELECT * FROM virtual_positions").fetchall()
            ts_now = _now_utc_iso()

            for r in rows:
                inst_id = r["inst_id"]
                if not inst_id.endswith("-SWAP"):
                    continue
                qty = D(r["qty"])
                if qty == ZERO:
                    continue
                coin = inst_id.split("-")[0]
                rate = snap["daily_funding_rate"].get(coin, ZERO)
                if rate == ZERO:
                    continue
                px = snap["latest_prices"].get(inst_id, D(r["avg_entry_px"]))
                notional = qty * px
                # Positive funding rate: shorts receive (+), longs pay (-)
                amount = _quant(-notional * rate, "0.000001")
                ev_id = make_cl_ord_id("fnd", f"{inst_id}:{r['strategy_id']}", snap["as_of_utc"], "day")
                if conn.execute("SELECT 1 FROM funding_ledger WHERE event_id = ?", (ev_id,)).fetchone():
                    continue
                conn.execute(
                    """
                    INSERT INTO funding_ledger
                      (event_id, ts_utc, as_of_date, inst_id, strategy_id, rate, notional_usdt, amount_usdt)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev_id,
                        ts_now,
                        snap["as_of_utc"],
                        inst_id,
                        r["strategy_id"],
                        str(rate),
                        str(round(notional, 2)),
                        str(amount),
                    ),
                )
                new_fpnl = _quant(D(r["funding_pnl"]) + amount, "0.000001")
                conn.execute(
                    "UPDATE virtual_positions SET funding_pnl = ? WHERE strategy_id = ? AND inst_id = ?",
                    (str(new_fpnl), r["strategy_id"], inst_id),
                )
                if r["strategy_id"] == "carry_3_spot_swap":
                    carry_cash += amount
                else:
                    dir_cash += amount
                settled.append(
                    {
                        "inst_id": inst_id,
                        "strategy_id": r["strategy_id"],
                        "rate": str(rate),
                        "amount_usdt": str(amount),
                    }
                )
            self._kv_set(conn, "carry_cash_usdt", str(_quant(carry_cash, "0.000001")))
            self._kv_set(conn, "directional_cash_usdt", str(_quant(dir_cash, "0.000001")))
        return settled

    def step_rebalance(self, advance_days: int = 1) -> dict[str, Any]:
        """Advance Paper clock (if step_count > 0) and run one full single-writer rebalance + reconcile."""
        days = max(0, min(int(advance_days), 30))
        with self._connect() as conn:
            if self._kv_get(conn, "killed", False):
                return {"ok": False, "reason": "killed", "message": "帳戶已處於全平鎖定狀態，請先重置 Paper 體驗帳戶。"}

            ext_kill = is_kill_switch_engaged(self.external_kill_switch_path)
            if ext_kill:
                return {
                    "ok": False,
                    "reason": "external_kill_switch_engaged",
                    "message": "偵測到 CatOS 共用總開關已觸發，已停止所有下單（代理不可代解除）。",
                }

            rec_before = self._reconcile_conn(conn)
            if not rec_before["reconciled"]:
                self._kv_set(conn, "reconcile_status", rec_before)
                return {
                    "ok": False,
                    "reason": "reconciliation_drift",
                    "message": "虛擬帳本與實倉存在漂移，已阻擋新增風險，請先查帳。",
                    "reconcile": rec_before,
                }

            cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))
            step_count = int(self._kv_get(conn, "step_count", 0))
            cur_idx = int(self._kv_get(conn, "bar_index", self.market_store.default_paper_start_index()))
            max_idx = len(self.market_store.common_days) - 1

            # Step 0 initializes positions at current bar; subsequent steps advance by N days
            iterations = 1 if step_count == 0 else max(1, days)
            total_orders = 0
            total_funding = 0
            last_eval: dict[str, Any] = {}
            jump_protections: list[str] = []

            for it in range(iterations):
                if step_count > 0:
                    cur_idx = min(max_idx, cur_idx + 1)
                snap = self.market_store.snapshot_at(cur_idx)
                prices = snap["latest_prices"]

                # 1. Settle daily funding if positions exist
                if step_count > 0:
                    f_items = self._settle_funding_for_day(conn, snap)
                    total_funding += len(f_items)

                # 2. Check daily loss latches (Taipei day)
                pools = self._compute_pool_equities(conn, prices)
                today = _taipei_today()
                saved_day = self._kv_get(conn, "taipei_day", today)
                baseline = D(self._kv_get(conn, "day_baseline_equity", str(pools["total_equity"])))
                soft_latched = bool(self._kv_get(conn, "soft_latched", False))
                hard_latched = bool(self._kv_get(conn, "hard_latched", False))
                if saved_day != today:
                    self._kv_set(conn, "taipei_day", today)
                    baseline = pools["total_equity"]
                    self._kv_set(conn, "day_baseline_equity", str(round(baseline, 6)))

                if baseline > ZERO:
                    dd_pct = ((baseline - pools["total_equity"]) / baseline) * HUNDRED
                    if dd_pct >= cfg.hard_daily_loss_pct:
                        hard_latched = True
                        soft_latched = True
                        self._kv_set(conn, "hard_latched", True)
                        self._kv_set(conn, "soft_latched", True)
                    elif dd_pct >= cfg.soft_daily_loss_pct:
                        soft_latched = True
                        self._kv_set(conn, "soft_latched", True)

                if hard_latched:
                    self._log_event(conn, "error", "risk", "觸發 Hard 日損熔斷，執行全平鎖存", {"as_of": snap["as_of_utc"]})
                    break

                # 3. Compute virtual targets & check carry jump pair-reduction (+25% guard)
                tranches_raw = self._kv_get(conn, "xsmom_tranches", [])
                tranches = [{k: D(v) for k, v in tr.items()} for tr in tranches_raw] if tranches_raw else None
                ev = evaluate_config_and_stress(
                    cfg,
                    snap,
                    carry_equity_usdt=pools["carry_equity"],
                    directional_equity_usdt=pools["directional_equity"],
                    reserve_cash_usdt=pools["reserve_cash"],
                    prev_xsmom_tranches=tranches,
                )
                # Also update xsmom tranches
                from .risk import compute_virtual_and_net_targets

                _, _, _, new_tranches = compute_virtual_and_net_targets(
                    cfg,
                    snap,
                    carry_equity_usdt=pools["carry_equity"],
                    directional_equity_usdt=pools["directional_equity"],
                    prev_xsmom_tranches=tranches,
                )

                # Convert target notionals -> target base quantities
                target_qty: dict[str, dict[str, Decimal]] = {sid: {} for sid in STRATEGY_IDS}
                for sid in STRATEGY_IDS:
                    for inst_id, notional in ev.virtual_targets[sid].items():
                        px = prices.get(inst_id, ZERO)
                        if px > ZERO:
                            target_qty[sid][inst_id] = _quant(notional / px)

                # Carry 2x isolated short jump protection: if mark >= entry*(1+jump_pct), halve carry pair!
                carry_rows = conn.execute(
                    "SELECT inst_id, qty, avg_entry_px FROM virtual_positions WHERE strategy_id = 'carry_3_spot_swap'"
                ).fetchall()
                for cr in carry_rows:
                    if not cr["inst_id"].endswith("-SWAP"):
                        continue
                    q_sw = D(cr["qty"])
                    entry_sw = D(cr["avg_entry_px"])
                    px_sw = prices.get(cr["inst_id"], entry_sw)
                    if q_sw < ZERO and entry_sw > ZERO:
                        jump_pct = ((px_sw - entry_sw) / entry_sw) * HUNDRED
                        if jump_pct >= cfg.carry_jump_reduce_pct:
                            coin = cr["inst_id"].split("-")[0]
                            sp = f"{coin}-USDT"
                            target_qty["carry_3_spot_swap"][cr["inst_id"]] = _quant(q_sw / TWO)
                            sp_row = conn.execute(
                                "SELECT qty FROM virtual_positions WHERE strategy_id = 'carry_3_spot_swap' AND inst_id = ?",
                                (sp,),
                            ).fetchone()
                            if sp_row:
                                target_qty["carry_3_spot_swap"][sp] = _quant(D(sp_row["qty"]) / TWO)
                            msg = f"{coin} 標記價較空單均價跳漲 +{round(jump_pct, 1)}%（>= +{cfg.carry_jump_reduce_pct}%），已啟動成對縮倉 50%"
                            jump_protections.append(msg)
                            self._log_event(conn, "warn", "carry_guard", msg, {"coin": coin, "jump_pct": str(round(jump_pct, 2))})

                block_inc = cfg.pause_new_entries or soft_latched or (not ev.approved)
                if not ev.approved:
                    self._log_event(
                        conn,
                        "warn",
                        "risk",
                        "本次調倉風控預檢未通過，僅放行減倉並攔截新增部位",
                        {"reject_reasons": ev.reject_reasons, "as_of": snap["as_of_utc"]},
                    )

                run_key = f"s{step_count + 1}_{snap['as_of_utc']}_{it}"
                res = self._apply_single_writer_deltas(
                    conn,
                    cfg=cfg,
                    prices=prices,
                    target_virtual=target_qty,
                    exec_modes=ev.exec_modes,
                    run_key=run_key,
                    reason="rebalance",
                    block_increase=block_inc,
                )
                total_orders += len(res["executed_orders"])
                step_count += 1
                self._kv_set(conn, "step_count", step_count)
                self._kv_set(conn, "bar_index", cur_idx)
                self._kv_set(conn, "run_state", "paused" if cfg.pause_new_entries else "running")
                self._kv_set(conn, "xsmom_tranches", [{k: str(v) for k, v in tr.items()} for tr in new_tranches])

                pools_after = self._compute_pool_equities(conn, prices)
                rec_after = self._reconcile_conn(conn)
                self._kv_set(conn, "reconcile_status", rec_after)
                conn.execute(
                    """
                    INSERT INTO equity_curve
                      (ts_utc, as_of_date, total_equity, carry_equity, directional_equity, reserve_cash, reconciled)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        _now_utc_iso(),
                        snap["as_of_utc"],
                        str(round(pools_after["total_equity"], 2)),
                        str(round(pools_after["carry_equity"], 2)),
                        str(round(pools_after["directional_equity"], 2)),
                        str(round(pools_after["reserve_cash"], 2)),
                        1 if rec_after["reconciled"] else 0,
                    ),
                )
                last_eval = {"approved": ev.approved, "reject_reasons": ev.reject_reasons, "as_of_utc": snap["as_of_utc"]}

            self._log_event(
                conn,
                "info",
                "rebalance",
                f"完成 {iterations} 個交易日調倉推進（成交 {total_orders} 筆、資金費 {total_funding} 筆）",
                {"step_count": step_count, "bar_index": cur_idx, "jump_protections": jump_protections},
            )
            return {
                "ok": True,
                "iterations": iterations,
                "executed_orders_count": total_orders,
                "funding_events_count": total_funding,
                "jump_protections": jump_protections,
                "last_eval": last_eval,
                "reconcile": self._kv_get(conn, "reconcile_status"),
            }

    # --- Four separated operator actions (Astra Stage 2 Page 3 requirements) ---

    def set_pause_new_entries(self, paused: bool) -> dict[str, Any]:
        with self._connect() as conn:
            cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))
            updated = LitePortfolioConfig.from_dict({"pause_new_entries": bool(paused)}, base=cfg)
            self._kv_set(conn, "config", updated.to_dict())
            if not self._kv_get(conn, "killed", False):
                self._kv_set(conn, "run_state", "paused" if paused else "running")
            self._log_event(
                conn,
                "warn" if paused else "info",
                "action",
                "已暫停所有新增部位（既有倉位保留，合法減倉照常）" if paused else "已恢復策略新增部位",
                {"pause_new_entries": bool(paused)},
            )
            return {"ok": True, "pause_new_entries": bool(paused), "run_state": self._kv_get(conn, "run_state")}

    def cancel_all_open_orders(self) -> dict[str, Any]:
        with self._connect() as conn:
            canceled = int(self._kv_get(conn, "open_orders_count", 0))
            self._kv_set(conn, "open_orders_count", 0)
            rec = self._reconcile_conn(conn)
            self._kv_set(conn, "reconcile_status", rec)
            self._log_event(
                conn,
                "info",
                "action",
                f"已撤銷全部未結掛單（共 {canceled} 筆）並完成實倉回讀",
                {"canceled_count": canceled, "reconciled": rec["reconciled"]},
            )
            return {"ok": True, "canceled_count": canceled, "reconcile": rec}

    def exit_single_strategy(self, strategy_id: str) -> dict[str, Any]:
        """Exit ONE strategy cleanly without disturbing others; re-checks risk if net exchange qty increases!"""
        if strategy_id not in STRATEGY_IDS:
            return {"ok": False, "message": f"未知策略代碼：{strategy_id}"}
        with self._connect() as conn:
            cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))
            idx = int(self._kv_get(conn, "bar_index", self.market_store.default_paper_start_index()))
            snap = self.market_store.snapshot_at(idx)
            prices = snap["latest_prices"]
            pools = self._compute_pool_equities(conn, prices)

            # Build target virtual quantities: keep every OTHER strategy's current qty, zero ONLY strategy_id
            cur_virtual_qty: dict[str, dict[str, Decimal]] = {sid: {} for sid in STRATEGY_IDS}
            cur_ex_qty: dict[str, Decimal] = {}
            for r in conn.execute("SELECT strategy_id, inst_id, qty FROM virtual_positions").fetchall():
                q = D(r["qty"])
                if q != ZERO:
                    cur_virtual_qty[r["strategy_id"]][r["inst_id"]] = q
                    cur_ex_qty[r["inst_id"]] = cur_ex_qty.get(r["inst_id"], ZERO) + q

            target_qty = {sid: dict(m) for sid, m in cur_virtual_qty.items()}
            target_qty[strategy_id] = {}

            # Check whether exiting this strategy increases net exchange exposure on any overlapped instrument
            increases_net_syms: list[str] = []
            target_virtual_notional: dict[str, dict[str, Decimal]] = {sid: {} for sid in STRATEGY_IDS}
            new_ex_qty: dict[str, Decimal] = {}
            for sid in STRATEGY_IDS:
                for inst_id, q in target_qty[sid].items():
                    new_ex_qty[inst_id] = new_ex_qty.get(inst_id, ZERO) + q
                    target_virtual_notional[sid][inst_id] = round(q * prices.get(inst_id, ZERO), 2)
            for inst_id in set(cur_ex_qty) | set(new_ex_qty):
                if abs(new_ex_qty.get(inst_id, ZERO)) > abs(cur_ex_qty.get(inst_id, ZERO)) + D("0.000001"):
                    increases_net_syms.append(inst_id)

            if increases_net_syms:
                # Astra Stage 2 mandate: single-strategy exit that expands net exchange position MUST pass risk gate!
                ev = evaluate_config_and_stress(
                    cfg,
                    snap,
                    carry_equity_usdt=pools["carry_equity"],
                    directional_equity_usdt=pools["directional_equity"],
                    reserve_cash_usdt=pools["reserve_cash"],
                    forced_virtual_targets=target_virtual_notional,
                )
                if not ev.approved:
                    self._log_event(
                        conn,
                        "warn",
                        "action",
                        f"單策略退出 {STRATEGY_LABELS[strategy_id]} 因擴大重疊實倉遭風控擋下",
                        {"expanded_instruments": increases_net_syms, "reject_reasons": ev.reject_reasons},
                    )
                    return {
                        "ok": False,
                        "message": f"退出 {STRATEGY_LABELS[strategy_id]} 會導致重疊商品（{', '.join(increases_net_syms)}）實倉淨額擴大並違反風控底線。",
                        "reject_reasons": ev.reject_reasons,
                    }

            # Disable this strategy in config so subsequent steps don't re-open it
            new_en = dict(cfg.strategy_enabled)
            new_en[strategy_id] = False
            new_cfg = LitePortfolioConfig.from_dict({"strategy_enabled": new_en}, base=cfg)
            self._kv_set(conn, "config", new_cfg.to_dict())

            step_c = int(self._kv_get(conn, "step_count", 0))
            run_key = f"exit_{strategy_id}_{step_c}_{int(datetime.now(timezone.utc).timestamp())}"
            res = self._apply_single_writer_deltas(
                conn,
                cfg=new_cfg,
                prices=prices,
                target_virtual=target_qty,
                exec_modes={inst: "TAKER" for inst in set(cur_ex_qty) | set(new_ex_qty)},
                run_key=run_key,
                reason=f"exit_{strategy_id}",
                block_increase=False,
            )
            rec = self._reconcile_conn(conn)
            self._kv_set(conn, "reconcile_status", rec)
            self._log_event(
                conn,
                "warn",
                "action",
                f"已完成單策略退出：{STRATEGY_LABELS[strategy_id]}（其他策略倉位不受影響）",
                {
                    "strategy_id": strategy_id,
                    "executed_orders": len(res["executed_orders"]),
                    "expanded_checked": increases_net_syms,
                    "reconciled": rec["reconciled"],
                },
            )
            return {
                "ok": True,
                "strategy_id": strategy_id,
                "executed_orders": res["executed_orders"],
                "expanded_checked": increases_net_syms,
                "reconcile": rec,
            }

    def emergency_flatten_all(self, reason: str = "operator_kill_flatten") -> dict[str, Any]:
        """Full flatten (SWAP first, SPOT second), clears virtual & exchange positions, latches killed."""
        with self._connect() as conn:
            cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))
            idx = int(self._kv_get(conn, "bar_index", self.market_store.default_paper_start_index()))
            snap = self.market_store.snapshot_at(idx)
            prices = snap["latest_prices"]

            empty_targets: dict[str, dict[str, Decimal]] = {sid: {} for sid in STRATEGY_IDS}
            run_key = f"kill_{int(datetime.now(timezone.utc).timestamp())}"
            res = self._apply_single_writer_deltas(
                conn,
                cfg=cfg,
                prices=prices,
                target_virtual=empty_targets,
                exec_modes={},
                run_key=run_key,
                reason="kill_flatten",
                block_increase=True,
            )
            self._kv_set(conn, "killed", True)
            self._kv_set(conn, "kill_reason", reason)
            self._kv_set(conn, "run_state", "killed")
            self._kv_set(conn, "open_orders_count", 0)
            rec = self._reconcile_conn(conn)
            self._kv_set(conn, "reconcile_status", rec)
            pools = self._compute_pool_equities(conn, prices)
            conn.execute(
                """
                INSERT INTO equity_curve
                  (ts_utc, as_of_date, total_equity, carry_equity, directional_equity, reserve_cash, reconciled)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _now_utc_iso(),
                    snap["as_of_utc"],
                    str(round(pools["total_equity"], 2)),
                    str(round(pools["carry_equity"], 2)),
                    str(round(pools["directional_equity"], 2)),
                    str(round(pools["reserve_cash"], 2)),
                    1 if rec["reconciled"] else 0,
                ),
            )
            self._log_event(
                conn,
                "error",
                "kill",
                f"已執行全平清倉（先平 SWAP、後賣 SPOT）並鎖定帳戶：{reason}",
                {"executed_orders": len(res["executed_orders"]), "reconciled": rec["reconciled"]},
            )
            return {
                "ok": True,
                "killed": True,
                "executed_orders": res["executed_orders"],
                "reconcile": rec,
            }

    def reset_paper(self, total_capital_usdt: Decimal = D("1000")) -> dict[str, Any]:
        """Reset Paper account cleanly for fresh trial (Paper mode only)."""
        with localcontext(ACCOUNTING_CTX):
            cap = max(D("100"), total_capital_usdt)
            carry_b = round(cap * D("0.40"), 2)
            dir_b = round(cap * D("0.45"), 2)
            res_b = cap - carry_b - dir_b
            cfg = LitePortfolioConfig(
                total_capital_usdt=cap,
                carry_budget_usdt=carry_b,
                directional_budget_usdt=dir_b,
                reserve_budget_usdt=res_b,
            )
        with self._connect() as conn:
            self._reset_conn(conn, cfg)
        return {"ok": True, "config": cfg.to_dict()}

    # --- Read views for the 5 Lite pages ---

    def get_overview(self) -> dict[str, Any]:
        with self._connect() as conn:
            cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))
            idx = int(self._kv_get(conn, "bar_index", self.market_store.default_paper_start_index()))
            snap = self.market_store.snapshot_at(idx)
            prices = snap["latest_prices"]
            pools = self._compute_pool_equities(conn, prices)
            baseline = D(self._kv_get(conn, "day_baseline_equity", str(cfg.total_capital_usdt)))
            day_pnl = pools["total_equity"] - baseline
            day_pnl_pct = (day_pnl / baseline * HUNDRED) if baseline > ZERO else ZERO
            total_pnl = pools["total_equity"] - cfg.total_capital_usdt
            total_pnl_pct = (total_pnl / cfg.total_capital_usdt * HUNDRED) if cfg.total_capital_usdt > ZERO else ZERO
            rec = self._reconcile_conn(conn)
            ext_kill = is_kill_switch_engaged(self.external_kill_switch_path)

            # Per-strategy summary
            strat_rows = []
            for sid in STRATEGY_IDS:
                rows = conn.execute(
                    "SELECT inst_id, qty, avg_entry_px, realized_pnl, fees_paid, funding_pnl "
                    "FROM virtual_positions WHERE strategy_id = ?",
                    (sid,),
                ).fetchall()
                gross = ZERO
                upnl = ZERO
                rpnl = ZERO
                fees = ZERO
                fpnl = ZERO
                pos_cnt = 0
                for r in rows:
                    q = D(r["qty"])
                    entry = D(r["avg_entry_px"])
                    px = prices.get(r["inst_id"], entry)
                    if q != ZERO:
                        pos_cnt += 1
                        gross += abs(q) * px
                        upnl += q * (px - entry)
                    rpnl += D(r["realized_pnl"])
                    fees += D(r["fees_paid"])
                    fpnl += D(r["funding_pnl"])
                strat_rows.append(
                    {
                        "strategy_id": sid,
                        "label": STRATEGY_LABELS[sid],
                        "pool": "套利池" if sid == "carry_3_spot_swap" else "方向池",
                        "enabled": bool(cfg.strategy_enabled.get(sid, True)),
                        "open_legs": pos_cnt,
                        "gross_notional_usdt": str(round(gross, 2)),
                        "unrealized_pnl_usdt": str(round(upnl, 2)),
                        "realized_pnl_usdt": str(round(rpnl, 2)),
                        "funding_pnl_usdt": str(round(fpnl, 2)),
                        "fees_paid_usdt": str(round(fees, 4)),
                        "net_pnl_usdt": str(round(upnl + rpnl + fpnl - fees, 2)),
                    }
                )

            curve = [
                {
                    "as_of_date": r["as_of_date"],
                    "total_equity": float(D(r["total_equity"])),
                    "carry_equity": float(D(r["carry_equity"])),
                    "directional_equity": float(D(r["directional_equity"])),
                    "reserve_cash": float(D(r["reserve_cash"])),
                    "reconciled": bool(r["reconciled"]),
                }
                for r in conn.execute("SELECT * FROM equity_curve ORDER BY id ASC LIMIT 240").fetchall()
            ]
            events = [
                {
                    "id": r["id"],
                    "ts_utc": r["ts_utc"],
                    "level": r["level"],
                    "category": r["category"],
                    "title": r["title"],
                }
                for r in conn.execute("SELECT * FROM audit_events ORDER BY id DESC LIMIT 12").fetchall()
            ]

            return {
                "mode": "paper",
                "zero_key_ready": True,
                "run_state": self._kv_get(conn, "run_state", "ready"),
                "step_count": int(self._kv_get(conn, "step_count", 0)),
                "as_of_utc": snap["as_of_utc"],
                "bar_index": idx,
                "max_bar_index": snap["max_bar_index"],
                "can_step_forward": idx < snap["max_bar_index"] or int(self._kv_get(conn, "step_count", 0)) == 0,
                "data_source": snap["source"],
                "data_source_label": snap["source_label"],
                "account": {
                    "acct_lv": cfg.acct_lv,
                    "td_mode": cfg.td_mode,
                    "total_equity_usdt": str(round(pools["total_equity"], 2)),
                    "initial_capital_usdt": str(round(cfg.total_capital_usdt, 2)),
                    "total_pnl_usdt": str(round(total_pnl, 2)),
                    "total_pnl_pct": str(round(total_pnl_pct, 2)),
                    "day_baseline_usdt": str(round(baseline, 2)),
                    "day_pnl_usdt": str(round(day_pnl, 2)),
                    "day_pnl_pct": str(round(day_pnl_pct, 2)),
                    "soft_daily_loss_pct": str(cfg.soft_daily_loss_pct),
                    "hard_daily_loss_pct": str(cfg.hard_daily_loss_pct),
                    "soft_latched": bool(self._kv_get(conn, "soft_latched", False)),
                    "hard_latched": bool(self._kv_get(conn, "hard_latched", False)),
                    "killed": bool(self._kv_get(conn, "killed", False)),
                    "external_kill_switch_engaged": ext_kill,
                    "pause_new_entries": cfg.pause_new_entries,
                    "contract_leverage": str(cfg.contract_leverage),
                    "directional_multiplier": str(cfg.directional_multiplier),
                },
                "pools": {
                    "carry_equity_usdt": str(round(pools["carry_equity"], 2)),
                    "carry_budget_usdt": str(round(cfg.carry_budget_usdt, 2)),
                    "carry_free_cash_usdt": str(round(pools["carry_free_cash"], 2)),
                    "carry_spot_value_usdt": str(round(pools["carry_spot_value"], 2)),
                    "carry_swap_margin_usdt": str(round(pools["carry_swap_margin"], 2)),
                    "directional_equity_usdt": str(round(pools["directional_equity"], 2)),
                    "directional_budget_usdt": str(round(cfg.directional_budget_usdt, 2)),
                    "directional_free_cash_usdt": str(round(pools["directional_free_cash"], 2)),
                    "directional_swap_margin_usdt": str(round(pools["directional_swap_margin"], 2)),
                    "reserve_cash_usdt": str(round(pools["reserve_cash"], 2)),
                    "reserve_budget_usdt": str(round(cfg.reserve_budget_usdt, 2)),
                },
                "reconcile": rec,
                "strategies": strat_rows,
                "equity_curve": curve,
                "recent_events": events,
            }

    def get_trading_view(self) -> dict[str, Any]:
        with self._connect() as conn:
            cfg = LitePortfolioConfig.from_dict(self._kv_get(conn, "config", {}))
            idx = int(self._kv_get(conn, "bar_index", self.market_store.default_paper_start_index()))
            snap = self.market_store.snapshot_at(idx)
            prices = snap["latest_prices"]
            rec = self._reconcile_conn(conn)

            # Side-by-side virtual vs exchange comparison per instrument
            v_by_inst: dict[str, list[dict[str, Any]]] = {}
            for r in conn.execute("SELECT * FROM virtual_positions ORDER BY inst_id, strategy_id").fetchall():
                q = D(r["qty"])
                if q == ZERO:
                    continue
                px = prices.get(r["inst_id"], D(r["avg_entry_px"]))
                v_by_inst.setdefault(r["inst_id"], []).append(
                    {
                        "strategy_id": r["strategy_id"],
                        "label": STRATEGY_LABELS.get(r["strategy_id"], r["strategy_id"]),
                        "qty": str(round(q, 6)),
                        "notional_usdt": str(round(q * px, 2)),
                        "avg_entry_px": str(round(D(r["avg_entry_px"]), 4)),
                        "unrealized_pnl_usdt": str(round(q * (px - D(r["avg_entry_px"])), 2)),
                        "funding_pnl_usdt": str(round(D(r["funding_pnl"]), 4)),
                        "fees_paid_usdt": str(round(D(r["fees_paid"]), 4)),
                    }
                )

            ex_map = {r["inst_id"]: r for r in conn.execute("SELECT * FROM exchange_positions").fetchall()}
            reconcile_rows = []
            for inst_id in sorted(set(v_by_inst.keys()) | set(ex_map.keys())):
                ex = ex_map.get(inst_id)
                px = prices.get(inst_id, D(ex["avg_entry_px"]) if ex else ZERO)
                ex_qty = D(ex["qty"]) if ex else ZERO
                legs = v_by_inst.get(inst_id, [])
                v_sum_qty = sum((D(l["qty"]) for l in legs), ZERO)
                drift = abs(v_sum_qty - ex_qty)
                reconcile_rows.append(
                    {
                        "inst_id": inst_id,
                        "is_swap": inst_id.endswith("-SWAP"),
                        "mark_px": str(round(px, 4)),
                        "exchange_qty": str(round(ex_qty, 6)),
                        "exchange_notional_usdt": str(round(ex_qty * px, 2)),
                        "isolated_margin_usdt": str(round(D(ex["isolated_margin"]), 2)) if ex else "0.00",
                        "virtual_sum_qty": str(round(v_sum_qty, 6)),
                        "drift_qty": str(round(drift, 8)),
                        "matched": drift <= D("0.000001"),
                        "virtual_legs": legs,
                    }
                )

            # Carry pair leg-balance monitor
            carry_pairs = []
            for coin in cfg.carry_coins:
                sp = f"{coin}-USDT"
                sw = f"{coin}-USDT-SWAP"
                sp_r = conn.execute(
                    "SELECT qty, avg_entry_px FROM virtual_positions WHERE strategy_id='carry_3_spot_swap' AND inst_id=?",
                    (sp,),
                ).fetchone()
                sw_r = conn.execute(
                    "SELECT qty, avg_entry_px FROM virtual_positions WHERE strategy_id='carry_3_spot_swap' AND inst_id=?",
                    (sw,),
                ).fetchone()
                sp_q = D(sp_r["qty"]) if sp_r else ZERO
                sw_q = D(sw_r["qty"]) if sw_r else ZERO
                px_sp = prices.get(sp, ZERO)
                px_sw = prices.get(sw, ZERO)
                sw_entry = D(sw_r["avg_entry_px"]) if sw_r and D(sw_r["avg_entry_px"]) > ZERO else px_sw
                imbalance_qty = sp_q + sw_q  # hedged when spot + (-short) == 0
                imbalance_usdt = imbalance_qty * px_sp
                jump_pct = ((px_sw - sw_entry) / sw_entry * HUNDRED) if (sw_q < ZERO and sw_entry > ZERO) else ZERO
                carry_pairs.append(
                    {
                        "coin": coin,
                        "spot_qty": str(round(sp_q, 6)),
                        "spot_notional_usdt": str(round(sp_q * px_sp, 2)),
                        "swap_qty": str(round(sw_q, 6)),
                        "swap_notional_usdt": str(round(sw_q * px_sw, 2)),
                        "imbalance_usdt": str(round(imbalance_usdt, 2)),
                        "hedged": abs(imbalance_usdt) <= D("1.00"),
                        "short_jump_pct": str(round(jump_pct, 2)),
                        "reduce_trigger_pct": str(cfg.carry_jump_reduce_pct),
                        "funding_30d_pct": str(snap["funding_30d_pct"].get(coin, ZERO)),
                    }
                )

            orders = [dict(r) for r in conn.execute("SELECT * FROM orders ORDER BY ts_utc DESC, rowid DESC LIMIT 60").fetchall()]
            fills = [dict(r) for r in conn.execute("SELECT * FROM fills ORDER BY ts_utc DESC, rowid DESC LIMIT 60").fetchall()]
            fundings = [
                dict(r) for r in conn.execute("SELECT * FROM funding_ledger ORDER BY ts_utc DESC, rowid DESC LIMIT 60").fetchall()
            ]
            events = [
                {
                    "id": r["id"],
                    "ts_utc": r["ts_utc"],
                    "level": r["level"],
                    "category": r["category"],
                    "title": r["title"],
                    "detail": json.loads(r["detail_json"]),
                }
                for r in conn.execute("SELECT * FROM audit_events ORDER BY id DESC LIMIT 40").fetchall()
            ]

            return {
                "as_of_utc": snap["as_of_utc"],
                "run_state": self._kv_get(conn, "run_state", "ready"),
                "pause_new_entries": cfg.pause_new_entries,
                "killed": bool(self._kv_get(conn, "killed", False)),
                "open_orders_count": int(self._kv_get(conn, "open_orders_count", 0)),
                "reconcile": rec,
                "reconcile_rows": reconcile_rows,
                "carry_pairs": carry_pairs,
                "strategy_enabled": dict(cfg.strategy_enabled),
                "orders": orders,
                "fills": fills,
                "fundings": fundings,
                "events": events,
            }
