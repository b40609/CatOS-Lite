"""Isolated AI Agent Strategy Verifier (Allowlist AST + Subprocess Cold-Restart Check) & Approval Ledger.

Hardened per Opus 5.5 xhigh verification Round 1 (P2-6):
  1. Static AST audit uses a STRICT IMPORT ALLOWLIST (`collections`, `decimal`, `math`,
     `typing`, `dataclasses`, `catos.research`) and blocks dunder escapes (`__builtins__`,
     `__float__`, `__subclasses__`, etc.), `getattr`/`globals`/`locals`/`eval`/`exec`/`open`/`float`.
  2. Candidate strategy code is NEVER loaded via `exec_module` inside the FastAPI server process:
     cold-restart consistency runs in a dedicated child Python subprocess with scrubbed env vars.
     (Note: this is a process-isolated verifier, NOT an OS/kernel container sandbox.)
  3. Hash-chained append-only approval ledger (`approvals.jsonl`) requires explicit human
     confirmation text ("核准策略" / "撤銷核准") and binds every approval to exact SHA256 hashes.
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any

from .ledger import MarketSeriesStore

D = Decimal
ZERO = D("0")

ALLOWED_ROOT_IMPORTS = frozenset({"collections", "decimal", "math", "typing", "dataclasses", "catos", "__future__"})
FORBIDDEN_CALLS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "float",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "breakpoint",
        "input",
    }
)
FORBIDDEN_NAMES = frozenset({"__builtins__", "__loader__", "__spec__", "__import__", "builtins"})
_APPROVAL_LOCK = threading.RLock()


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ast_static_audit(src_text: str) -> list[str]:
    """Strict allowlist AST audit blocking arbitrary imports, dunder escapes, and float()."""
    issues: list[str] = []
    try:
        tree = ast.parse(src_text)
    except SyntaxError as exc:
        return [f"Python 語法錯誤（第 {exc.lineno} 行）：{exc.msg}"]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod not in ALLOWED_ROOT_IMPORTS:
                    issues.append(f"不在允許白名單內的匯入：{alias.name}（第 {node.lineno} 行）")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root_mod = mod.split(".")[0]
            if root_mod not in ALLOWED_ROOT_IMPORTS:
                issues.append(f"不在允許白名單內的匯入：{mod}（第 {node.lineno} 行）")
            elif root_mod == "catos" and mod != "catos.research":
                issues.append(f"僅允許匯入 catos.research 介面，禁止：{mod}（第 {node.lineno} 行）")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                issues.append(f"禁止存取敏感名稱：{node.id}（第 {node.lineno} 行）")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                issues.append(f"禁止存取雙底線魔術屬性：.{node.attr}（第 {node.lineno} 行）")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                issues.append(f"禁止呼叫 {node.func.id}()（第 {node.lineno} 行；金融策略僅允許 Decimal）")
            elif isinstance(node.func, ast.Attribute) and node.func.attr in FORBIDDEN_CALLS:
                issues.append(f"禁止呼叫 .{node.func.attr}()（第 {node.lineno} 行）")
    return issues


def _locate_strategy_files(strat_dir: Path) -> tuple[Path | None, Path | None, dict[str, Any] | None, str]:
    manifest_path = strat_dir / "strategy.json"
    if not manifest_path.is_file():
        manifest_path = strat_dir / "manifest.json"
    if not manifest_path.is_file():
        return None, None, None, "缺少 strategy.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return manifest_path, None, None, f"strategy.json 解析失敗：{exc}"
    src_file = strat_dir / "strategy.py"
    if not src_file.is_file():
        entry = str(manifest.get("entry") or "strategy.py").split(":")[0]
        cand = strat_dir / (entry if entry.endswith(".py") else f"{entry}.py")
        if cand.is_file():
            src_file = cand
        else:
            py_files = sorted(strat_dir.glob("*.py"))
            src_file = py_files[0] if py_files else src_file
    if not src_file.is_file():
        return manifest_path, None, manifest, "找不到策略 Python 主檔"
    return manifest_path, src_file, manifest, ""


def _build_default_params(manifest: dict[str, Any]) -> tuple[dict[str, Any], int]:
    params: dict[str, Any] = {}
    for p in manifest.get("parameters", []) or []:
        name = str(p.get("name", ""))
        if name and "default" in p:
            params[name] = p["default"]
    lb_field = manifest.get("lookback")
    if isinstance(lb_field, int):
        lookback = lb_field
    elif isinstance(lb_field, str) and lb_field in params:
        lookback = int(params[lb_field])
    else:
        lookback = 60
    lookback = max(5, min(400, lookback))
    return params, lookback


# Isolated child runner executed in a separate subprocess with scrubbed environment variables
_SUBPROCESS_RUNNER = r"""
import importlib.util, inspect, json, sys, types
from dataclasses import dataclass
from decimal import Context, Decimal, FloatOperation, ROUND_HALF_EVEN, localcontext

D = Decimal
ZERO = D("0")
CTX = Context(prec=50, rounding=ROUND_HALF_EVEN, Emin=-99, Emax=99)
CTX.traps[FloatOperation] = True

@dataclass(frozen=True)
class LiteCandle:
    open_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal = ZERO

@dataclass(frozen=True)
class LiteAccountView:
    equity: Decimal
    position: Decimal
    cash: Decimal = ZERO

class LiteStrategyBase:
    def update_indicators(self, bar): raise NotImplementedError
    @property
    def ready(self): return True
    def on_bar(self, bar, account): raise NotImplementedError

payload = json.loads(sys.stdin.read())
src_file = payload["src_file"]
entry_name = payload["entry_name"]
params = payload["params"]
lookback = int(payload["lookback"])
raw_candles = payload["candles"]

shim_pkg = types.ModuleType("catos")
shim_res = types.ModuleType("catos.research")
shim_res.Candle = LiteCandle
shim_res.AccountView = LiteAccountView
shim_res.Strategy = LiteStrategyBase
shim_pkg.research = shim_res
sys.modules["catos"] = shim_pkg
sys.modules["catos.research"] = shim_res

spec = importlib.util.spec_from_file_location("_catos_lite_isolated_strat", src_file)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
cls = getattr(mod, entry_name.split(":")[-1], None)
if cls is None or not isinstance(cls, type):
    raise RuntimeError(f"找不到策略入口類別：{entry_name}")

sig = inspect.signature(cls.__init__)
init_kwargs = {k: v for k, v in params.items() if k in sig.parameters}
if "quantity" in sig.parameters and "quantity" not in init_kwargs:
    init_kwargs["quantity"] = D("10")

candles = [LiteCandle(c[0], D(c[1]), D(c[2]), D(c[3]), D(c[4]), ZERO) for c in raw_candles]
restart_idx = lookback + 20
mismatches = []
sample_signals = []

with localcontext(CTX):
    inst_a = cls(**init_kwargs)
    pos_a = ZERO
    outputs_a = {}
    pos_before = {}
    for i, bar in enumerate(candles):
        inst_a.update_indicators(bar)
        if i >= restart_idx:
            pos_before[i] = pos_a
        if inst_a.ready:
            out = inst_a.on_bar(bar, LiteAccountView(equity=D("5000"), position=pos_a, cash=D("5000")))
            if out is not None and not isinstance(out, Decimal):
                raise TypeError(f"策略輸出必須是 Decimal 或 None，收到 {type(out).__name__}")
            if i >= restart_idx:
                outputs_a[i] = out
            if out is not None:
                pos_a = out

    inst_b = cls(**init_kwargs)
    for wb in candles[restart_idx - lookback : restart_idx]:
        inst_b.update_indicators(wb)
    pos_b = pos_before.get(restart_idx, ZERO)
    for i in range(restart_idx, len(candles)):
        bar = candles[i]
        inst_b.update_indicators(bar)
        out_b = inst_b.on_bar(bar, LiteAccountView(equity=D("5000"), position=pos_b, cash=D("5000"))) if inst_b.ready else None
        out_a = outputs_a.get(i)
        if out_a != out_b:
            mismatches.append({"bar_offset": i - restart_idx, "continuous": str(out_a), "restarted": str(out_b)})
        if out_b is not None:
            pos_b = out_b
            if len(sample_signals) < 5:
                sample_signals.append(f"bar+{i - restart_idx} -> {out_b}")

print(json.dumps({
    "bars_compared": len(candles) - restart_idx,
    "mismatches": mismatches[:5],
    "mismatch_count": len(mismatches),
    "sample_signals": sample_signals,
}, ensure_ascii=False))
"""


def verify_folder_strategy(
    project_root: Path,
    folder_name: str,
    market_store: MarketSeriesStore,
) -> dict[str, Any]:
    """Run strict allowlist AST check + isolated-subprocess two-pass cold-restart verification."""
    if "/" in folder_name or "\\" in folder_name or ".." in folder_name:
        raise ValueError("非法策略資料夾名稱")
    strat_dir = (project_root / "strategies" / folder_name).resolve()
    base_dir = (project_root / "strategies").resolve()
    if not str(strat_dir).startswith(str(base_dir)) or not strat_dir.is_dir():
        raise FileNotFoundError(f"找不到策略資料夾：{folder_name}")

    manifest_path, src_file, manifest, err = _locate_strategy_files(strat_dir)
    if err or manifest_path is None or src_file is None or manifest is None:
        return {
            "folder": folder_name,
            "strategy_id": folder_name,
            "version": "—",
            "manifest_sha256": "",
            "source_sha256": "",
            "static_ok": False,
            "restart_consistent": False,
            "verifiable": False,
            "issues": [err or "缺少檔案"],
            "bars_compared": 0,
            "mismatch_count": 0,
        }

    m_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    s_bytes = src_file.read_bytes()
    s_sha = hashlib.sha256(s_bytes).hexdigest()
    src_text = s_bytes.decode("utf-8", errors="replace")

    sid = str(manifest.get("strategy_id") or folder_name)
    ver = str(manifest.get("version") or "v1")
    entry_name = str(manifest.get("entry") or "")

    issues = _ast_static_audit(src_text)
    if issues:
        return {
            "folder": folder_name,
            "strategy_id": sid,
            "version": ver,
            "manifest_sha256": m_sha,
            "source_sha256": s_sha,
            "static_ok": False,
            "restart_consistent": False,
            "verifiable": False,
            "issues": issues,
            "bars_compared": 0,
            "mismatch_count": 0,
        }

    raw_bars = market_store.daily_bars.get("BTC-USDT-SWAP", [])
    params, lookback = _build_default_params(manifest)
    need_bars = lookback + 40
    if len(raw_bars) < need_bars:
        return {
            "folder": folder_name,
            "strategy_id": sid,
            "version": ver,
            "manifest_sha256": m_sha,
            "source_sha256": s_sha,
            "static_ok": True,
            "restart_consistent": False,
            "verifiable": False,
            "issues": [f"歷史 K 線不足（需要 {need_bars} 根，目前 {len(raw_bars)} 根）"],
            "bars_compared": 0,
            "mismatch_count": 0,
        }

    candles_wire = [
        [b.open_time_ms, str(b.open), str(b.high), str(b.low), str(b.close)]
        for b in raw_bars[-need_bars:]
    ]
    wire_in = json.dumps(
        {
            "src_file": str(src_file),
            "entry_name": entry_name,
            "params": params,
            "lookback": lookback,
            "candles": candles_wire,
        },
        ensure_ascii=False,
    )
    # Scrubbed subprocess env: strip credential/API env vars so candidate code never sees them
    safe_env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "PYTHONUTF8", "COMSPEC")
    }
    safe_env["PYTHONUTF8"] = "1"

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _SUBPROCESS_RUNNER],
            input=wire_in,
            text=True,
            capture_output=True,
            timeout=15,
            env=safe_env,
            cwd=str(strat_dir),
        )
    except subprocess.TimeoutExpired:
        return {
            "folder": folder_name,
            "strategy_id": sid,
            "version": ver,
            "manifest_sha256": m_sha,
            "source_sha256": s_sha,
            "static_ok": True,
            "restart_consistent": False,
            "verifiable": False,
            "issues": ["隔離子行程執行逾時（超過 15 秒）"],
            "bars_compared": 0,
            "mismatch_count": 0,
        }

    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        msg = err_tail[-1] if err_tail else f"exit code {proc.returncode}"
        return {
            "folder": folder_name,
            "strategy_id": sid,
            "version": ver,
            "manifest_sha256": m_sha,
            "source_sha256": s_sha,
            "static_ok": True,
            "restart_consistent": False,
            "verifiable": False,
            "issues": [f"隔離子行程驗證失敗：{msg}"],
            "bars_compared": 0,
            "mismatch_count": 0,
        }

    res = json.loads(proc.stdout.strip())
    bars_compared = int(res["bars_compared"])
    mismatch_count = int(res["mismatch_count"])
    consistent = mismatch_count == 0
    return {
        "folder": folder_name,
        "strategy_id": sid,
        "version": ver,
        "manifest_sha256": m_sha,
        "source_sha256": s_sha,
        "static_ok": True,
        "restart_consistent": consistent,
        "verifiable": consistent,
        "lookback_bars": lookback,
        "bars_compared": bars_compared,
        "mismatch_count": mismatch_count,
        "mismatches": res.get("mismatches", []),
        "sample_signals": res.get("sample_signals", []),
        "issues": [] if consistent else [f"冷重啟後 {mismatch_count}/{bars_compared} 根輸出不一致，違反無狀態重啟原則"],
        "verified_at_utc": _now_utc_iso(),
    }


def _record_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class StrategyApprovalLedger:
    """Append-only hash-chained strategy approval ledger with explicit human confirmation guard."""

    def __init__(self, approvals_path: Path):
        self.path = approvals_path

    def load_records(self) -> tuple[list[dict[str, Any]], bool]:
        with _APPROVAL_LOCK:
            if not self.path.is_file():
                return [], True
            records: list[dict[str, Any]] = []
            prev = "GENESIS"
            chain_ok = True
            for line in self.path.read_text(encoding="utf-8").splitlines():
                text = line.strip()
                if not text:
                    continue
                rec = json.loads(text)
                expected_prev = rec.get("prev_hash")
                rec_copy = {k: v for k, v in rec.items() if k != "record_hash"}
                expected_hash = _record_hash(rec_copy)
                if expected_prev != prev or rec.get("record_hash") != expected_hash:
                    chain_ok = False
                prev = str(rec.get("record_hash", ""))
                records.append(rec)
            return records, chain_ok

    def active_approvals(self) -> tuple[dict[str, dict[str, Any]], bool]:
        records, chain_ok = self.load_records()
        active_by_id: dict[str, dict[str, Any]] = {}
        for r in records:
            aid = str(r.get("approval_id", ""))
            if r.get("action") == "approve":
                active_by_id[aid] = r
            elif r.get("action") == "revoke":
                active_by_id.pop(aid, None)
        by_folder: dict[str, dict[str, Any]] = {}
        for rec in active_by_id.values():
            by_folder[str(rec["folder"])] = rec
        return by_folder, chain_ok

    def append_approval(
        self,
        *,
        verification: dict[str, Any],
        confirm_text: str,
        operator_note: str = "",
    ) -> dict[str, Any]:
        if confirm_text.strip() != "核准策略":
            raise ValueError("請正確輸入「核准策略」四字，由使用者本人完成確認。")
        if not verification.get("static_ok") or not verification.get("restart_consistent"):
            raise ValueError("該策略尚未通過白名單靜態檢核與冷重啟一致性驗證，禁止核准。")

        with _APPROVAL_LOCK:
            records, chain_ok = self.load_records()
            if not chain_ok:
                raise RuntimeError("核准紀錄雜湊鏈異常，已拒絕寫入。")
            prev_hash = str(records[-1]["record_hash"]) if records else "GENESIS"
            ts = _now_utc_iso()
            raw_id = f"{verification['strategy_id']}:{verification['manifest_sha256']}:{verification['source_sha256']}:{ts}"
            approval_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:32]
            body = {
                "approval_id": approval_id,
                "action": "approve",
                "ts_utc": ts,
                "folder": verification["folder"],
                "strategy_id": verification["strategy_id"],
                "version": verification["version"],
                "manifest_sha256": verification["manifest_sha256"],
                "source_sha256": verification["source_sha256"],
                "bars_compared": verification["bars_compared"],
                "operator_note": operator_note.strip()[:200],
                "prev_hash": prev_hash,
            }
            rec = {**body, "record_hash": _record_hash(body)}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            return rec

    def append_revoke(self, *, approval_id: str, confirm_text: str, reason: str = "") -> dict[str, Any]:
        if confirm_text.strip() != "撤銷核准":
            raise ValueError("請正確輸入「撤銷核准」四字以確認撤銷。")
        with _APPROVAL_LOCK:
            records, chain_ok = self.load_records()
            if not chain_ok:
                raise RuntimeError("核准紀錄雜湊鏈異常，已拒絕寫入。")
            target = next((r for r in records if r.get("approval_id") == approval_id and r.get("action") == "approve"), None)
            if target is None:
                raise KeyError(f"找不到核准編號：{approval_id}")
            prev_hash = str(records[-1]["record_hash"])
            body = {
                "approval_id": approval_id,
                "action": "revoke",
                "ts_utc": _now_utc_iso(),
                "folder": target["folder"],
                "strategy_id": target["strategy_id"],
                "reason": reason.strip()[:200] or "operator_revoke",
                "prev_hash": prev_hash,
            }
            rec = {**body, "record_hash": _record_hash(body)}
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            return rec
