"""Standalone FastAPI backend for CatOS-Lite v4 / Phase 1 Cut 2 (127.0.0.1 only, zero Pro dependency).

Provides:
  - Zero-key any-capital (>= 100 U) cross-margin Paper overview, stepping, reset, and restart-reconciled ledger
  - Pre-save real-time spot-illiquid cross-margin stress preview (30% / 40% / +100% squeeze) + 3 Astra presets
  - Four separated trading/risk operator actions (pause / cancel / exit-one / flatten-all)
  - Pure-Decimal fixed-parameter backtest + 70/30 IS/OOS 3x3 plateau parameter optimization (draft-only)
  - Isolated AI Agent strategies/ AST + cold-restart consistency verifier + hash-chained operator approval ledger
  - Live-locked OKX Demo (`x-simulated-trading: 1`) preflight, min-lot roundtrip test, quantized rebalance & flatten
"""

from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .backtest_lite import load_strategy_history_cards, run_fixed_param_backtest
from .config import PRESET_PROFILES
from .ledger import LitePaperEngine, MarketSeriesStore
from .okx_demo_broker import (
    DemoBrokerError,
    DemoExecutionStore,
    HttpSender,
    check_market_signal_freshness,
    connect_okx_demo,
    execute_demo_rebalance,
    flatten_demo_account,
    preflight_demo_account,
    refresh_market_snapshot_from_okx,
    resolve_credentials_path,
    run_demo_min_roundtrip_test,
)
from .optimizer import run_plateau_optimization
from .strategy_approval import StrategyApprovalLedger, verify_folder_strategy

D = Decimal
LITE_VERSION = "0.4.0-demo-cut2"

DEMO_48H_CHECKLIST: list[dict[str, Any]] = [
    {
        "id": "D1",
        "title": "全倉 USDT 活水池＋現貨賣不掉壓測與成對縮倉保護",
        "detail": "驗證 acctLv=2 單幣全倉（tdMode=cross）下，套利現貨 20%＋方向 3.0x＋單幣淨上限 25%，假設現貨完全賣不掉時雙向 30%／單幣 40% 壓後全倉保證金率仍 >= 3.0x，跳漲達門檻成對縮倉換回 USDT。",
        "status": "cut2_ready",
    },
    {
        "id": "D2",
        "title": "雙腿部分成交、小帳戶張數向下取整與斷線重啟冪等",
        "detail": "OKX Demo 實機執行雙腿開平並依 ctVal/lotSz/minSz 向下取整再驗算淨曝險；注入部分成交／撤單晚到／斷線重啟，裸腿逾 5 秒停增倉並限價修復，未知單絕不重送。",
        "status": "cut2_ready",
    },
    {
        "id": "D3",
        "title": "套利與三核同幣反向：單策略退出不誤平別人的倉",
        "detail": "同時送四組相反目標，測單策略停用、重啟與全平；每商品單一寫入者，各策略成交／費用／資金費分攤總和等於交易所流水。",
        "status": "paper_verified",
    },
    {
        "id": "D4",
        "title": "帳戶模式核對與極端日損防線（不盲目低點割肉）",
        "detail": "核對 acctLv=2、單向持倉 net_mode、無提幣權限與陌生手動持倉；日損達 -20% 僅告警並暫停新增，絕不於急跌底部市價全平。",
        "status": "paper_verified",
    },
    {
        "id": "D5",
        "title": "資金費逐筆對帳與負費／缺費保護",
        "detail": "直接串接 OKX GET /api/v5/account/bills?type=8 按 billId 去重寫入 lite_demo.sqlite3 並核對精確幣別與金額，含 30 日負費安全閥。",
        "status": "cut2_ready",
    },
    {
        "id": "D6",
        "title": "環境硬隔離與無 Pro 外圍獨立冷啟動",
        "detail": "無憑證冷啟 Paper 全程 0 私人請求；Demo 強制帶 x-simulated-trading: 1；Live 寫入程式層硬鎖；完全獨立 Repo 零完整版依賴。",
        "status": "paper_verified",
    },
]


class ConfigPatchRequest(BaseModel):
    patch: dict[str, Any] = Field(default_factory=dict)


class PaperStepRequest(BaseModel):
    advance_days: int = Field(default=1, ge=0, le=30)


class PaperResetRequest(BaseModel):
    total_capital_usdt: str = Field(default="1000")
    preset_id: str | None = Field(default=None)


class PauseRequest(BaseModel):
    paused: bool


class ExitStrategyRequest(BaseModel):
    strategy_id: str


class FlattenAllRequest(BaseModel):
    confirm_text: str = Field(default="")
    reason: str = Field(default="operator_ui_flatten")


class BacktestRequest(BaseModel):
    strategy_id: str
    initial_capital_usdt: str = Field(default="1000")
    multiplier: str = Field(default="3.0")
    lookback_days: int = Field(default=365, ge=30, le=1500)
    fee_bps: str = Field(default="5")
    top_k: int = Field(default=2, ge=1, le=4)
    target_ann_vol_pct: str = Field(default="25")


class OptimizeRequest(BaseModel):
    strategy_id: str
    initial_capital_usdt: str = Field(default="1000")
    lookback_days: int = Field(default=365, ge=60, le=730)
    fee_bps: str = Field(default="5")


class StrategyApproveRequest(BaseModel):
    confirm_text: str = Field(default="")
    operator_note: str = Field(default="")


class StrategyRevokeRequest(BaseModel):
    confirm_text: str = Field(default="")
    reason: str = Field(default="operator_ui_revoke")


class DemoRoundtripRequest(BaseModel):
    inst_id: str = Field(default="DOGE-USDT-SWAP")


class DemoRebalanceRequest(BaseModel):
    dry_run: bool = Field(default=True)
    confirm_text: str = Field(default="")


class DemoFlattenRequest(BaseModel):
    confirm_text: str = Field(default="")
    reason: str = Field(default="operator_demo_flatten")


def scan_folder_strategies(
    project_root: Path,
    approval_ledger: StrategyApprovalLedger | None = None,
) -> list[dict[str, Any]]:
    """Read-only scan of strategies/<id>/ folder with manifest, SHA256 & approval match check."""
    strat_dir = project_root / "strategies"
    if not strat_dir.is_dir():
        return []
    active_approvals: dict[str, dict[str, Any]] = {}
    if approval_ledger is not None:
        active_approvals, _ = approval_ledger.active_approvals()

    items: list[dict[str, Any]] = []
    for sub in sorted(strat_dir.iterdir()):
        if not sub.is_dir() or sub.name.startswith(".") or sub.name.startswith("_"):
            continue
        manifest_path = sub / "strategy.json"
        if not manifest_path.is_file():
            manifest_path = sub / "manifest.json"
        if not manifest_path.is_file():
            items.append(
                {
                    "folder": sub.name,
                    "strategy_id": sub.name,
                    "version": "—",
                    "description": "缺少 strategy.json",
                    "manifest_sha256": "",
                    "source_sha256": "",
                    "static_ok": False,
                    "approved": False,
                    "approval_id": "",
                    "hash_changed": False,
                    "status_note": "缺少 strategy.json，無法進入驗證流程",
                }
            )
            continue
        try:
            raw_m = manifest_path.read_bytes()
            m_sha = hashlib.sha256(raw_m).hexdigest()
            manifest = json.loads(raw_m.decode("utf-8"))
            sid = str(manifest.get("strategy_id") or sub.name)
            ver = str(manifest.get("version") or "v1")
            desc = str(manifest.get("name") or manifest.get("summary") or manifest.get("description") or "資料夾自訂策略")
            if len(desc) > 56:
                desc = desc[:56] + "…"
            src_file = sub / "strategy.py"
            if not src_file.is_file():
                entry = str(manifest.get("entry") or "strategy.py").split(":")[0]
                cand = sub / (entry if entry.endswith(".py") else f"{entry}.py")
                if cand.is_file():
                    src_file = cand
                else:
                    py_files = sorted(sub.glob("*.py"))
                    src_file = py_files[0] if py_files else src_file
            if src_file.is_file():
                src_bytes = src_file.read_bytes()
                s_sha = hashlib.sha256(src_bytes).hexdigest()
                src_text = src_bytes.decode("utf-8", errors="replace")
                bad_tokens = [
                    tok
                    for tok in ("import requests", "import urllib", "import subprocess", "os.system", "eval(", "exec(")
                    if tok in src_text
                ]
                static_ok = len(bad_tokens) == 0
                app_rec = active_approvals.get(sub.name)
                is_approved = False
                approval_id = ""
                hash_changed = False
                if app_rec:
                    if app_rec.get("manifest_sha256") == m_sha and app_rec.get("source_sha256") == s_sha:
                        is_approved = True
                        approval_id = str(app_rec.get("approval_id", ""))
                    else:
                        hash_changed = True
                if not static_ok:
                    note = f"靜態檢核未過：含禁用呼叫 ({', '.join(bad_tokens)})"
                elif is_approved:
                    note = f"本人已核准（{approval_id[:10]}…，雜湊吻合）"
                elif hash_changed:
                    note = "檔案雜湊已變更，舊核准自動失效，須重跑一致性並重新核准"
                else:
                    note = "通過快速靜態檢核（可點「驗證一致性」後由本人核准）"
            else:
                s_sha = ""
                static_ok = False
                is_approved = False
                approval_id = ""
                hash_changed = False
                note = "找不到策略 Python 主檔"
            items.append(
                {
                    "folder": sub.name,
                    "strategy_id": sid,
                    "version": ver,
                    "description": desc,
                    "manifest_sha256": m_sha[:16],
                    "source_sha256": s_sha[:16],
                    "static_ok": static_ok,
                    "approved": is_approved,
                    "approval_id": approval_id,
                    "hash_changed": hash_changed,
                    "status_note": note,
                }
            )
        except Exception as exc:
            items.append(
                {
                    "folder": sub.name,
                    "strategy_id": sub.name,
                    "version": "—",
                    "description": "strategy.json 解析失敗",
                    "manifest_sha256": "",
                    "source_sha256": "",
                    "static_ok": False,
                    "approved": False,
                    "approval_id": "",
                    "hash_changed": False,
                    "status_note": f"解析錯誤：{exc}",
                }
            )
    return items


def create_lite_app(
    *,
    project_root: Path | None = None,
    data_dir: Path | None = None,
    work_dir: Path | None = None,
    dist_dir: Path | None = None,
    external_kill_switch_path: Path | None = None,
    approvals_path: Path | None = None,
    demo_credentials_path: Path | None = None,
    demo_sender: HttpSender | None = None,
) -> FastAPI:
    root = (project_root or Path.cwd()).resolve()
    if data_dir is not None:
        resolved_data = data_dir
    elif os.environ.get("CATOS_LITE_DATA_DIR"):
        resolved_data = Path(os.environ["CATOS_LITE_DATA_DIR"])
    elif (root / "data" / "okx" / "btcdom-research").is_dir():
        resolved_data = root / "data" / "okx" / "btcdom-research"
    elif (root.parent / "CatOS" / "data" / "okx" / "btcdom-research").is_dir():
        resolved_data = root.parent / "CatOS" / "data" / "okx" / "btcdom-research"
    else:
        resolved_data = root / "data" / "okx" / "btcdom-research"

    resolved_work = work_dir if work_dir is not None else (root / "outputs" / "catos-lite-ui")
    resolved_dist = dist_dir if dist_dir is not None else (root / "frontend" / "dist")
    # P2-5 FIX: Resolve shared Kill-Switch path (env -> sibling CatOS shared file -> local) and always pass path dynamically!
    if external_kill_switch_path is not None:
        resolved_ks = external_kill_switch_path
    elif os.environ.get("CATOS_KILL_SWITCH"):
        resolved_ks = Path(os.environ["CATOS_KILL_SWITCH"])
    elif (root.parent / "CatOS" / "outputs" / "controls" / "kill-switch.jsonl").is_file():
        resolved_ks = root.parent / "CatOS" / "outputs" / "controls" / "kill-switch.jsonl"
    else:
        resolved_ks = root / "outputs" / "controls" / "kill-switch.jsonl"

    if approvals_path is not None:
        resolved_approvals = approvals_path
    elif os.environ.get("CATOS_STRATEGY_APPROVALS"):
        resolved_approvals = Path(os.environ["CATOS_STRATEGY_APPROVALS"])
    else:
        resolved_approvals = resolved_work / "strategy-approvals" / "approvals.jsonl"

    market_store = MarketSeriesStore(resolved_data)
    engine = LitePaperEngine(
        work_dir=resolved_work,
        market_store=market_store,
        external_kill_switch_path=resolved_ks,
    )
    demo_store = DemoExecutionStore(resolved_work)
    approval_ledger = StrategyApprovalLedger(resolved_approvals)
    lock = threading.RLock()

    app = FastAPI(title="CatOS-Lite Local API", version=LITE_VERSION)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:8780",
            "http://localhost:8780",
            "http://127.0.0.1:8891",
            "http://localhost:8891",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    app.state.engine = engine
    app.state.market_store = market_store
    app.state.demo_store = demo_store
    app.state.approval_ledger = approval_ledger

    def _connect_demo_from_config():
        cfg = engine.get_config()
        return connect_okx_demo(
            path=demo_credentials_path,
            td_mode=cfg.td_mode,
            contract_leverage=cfg.contract_leverage,
            sender=demo_sender,
            post_only_wait_s=0.0 if demo_sender is not None else 2.0,
        )

    @app.get("/api/lite/health")
    def lite_health() -> dict[str, Any]:
        return {
            "status": "ok",
            "edition": "lite",
            "version": LITE_VERSION,
            "mode": "paper",
            "zero_key_ready": True,
            "demo_broker_ready": True,
            "pro_modules_loaded": False,
            "live_locked": True,
            "data_source": market_store.source,
            "data_source_label": market_store.source_label,
            "days_available": len(market_store.common_days),
            "ui_ready": (resolved_dist / "index.html").is_file() or (resolved_dist / "lite.html").is_file(),
        }

    @app.get("/api/lite/overview")
    def lite_overview() -> dict[str, Any]:
        with lock:
            return engine.get_overview()

    @app.get("/api/lite/strategies")
    def lite_strategies() -> dict[str, Any]:
        with lock:
            cfg = engine.get_config()
            preview = engine.preview_config({})
            return {
                "config": cfg.to_dict(),
                "preview": preview,
                "presets": list(PRESET_PROFILES.values()),
                "history_cards": load_strategy_history_cards(root),
            }

    @app.post("/api/lite/config/preview")
    def lite_config_preview(req: ConfigPatchRequest) -> dict[str, Any]:
        with lock:
            try:
                return engine.preview_config(req.patch)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"配置格式錯誤：{exc}") from exc

    @app.post("/api/lite/config/apply")
    def lite_config_apply(req: ConfigPatchRequest) -> dict[str, Any]:
        with lock:
            try:
                res = engine.apply_config(req.patch)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"配置套用失敗：{exc}") from exc
            if not res["applied"]:
                return JSONResponse(status_code=422, content=res)
            return res

    @app.post("/api/lite/paper/step")
    def lite_paper_step(req: PaperStepRequest) -> dict[str, Any]:
        with lock:
            res = engine.step_rebalance(advance_days=req.advance_days)
            if not res.get("ok"):
                return JSONResponse(status_code=409, content=res)
            return {"step": res, "overview": engine.get_overview()}

    @app.post("/api/lite/paper/reset")
    def lite_paper_reset(req: PaperResetRequest) -> dict[str, Any]:
        with lock:
            try:
                cap = D(req.total_capital_usdt)
            except Exception as exc:
                raise HTTPException(status_code=400, detail="無效的起始本金數字。") from exc
            res = engine.reset_paper(total_capital_usdt=cap, preset_id=req.preset_id)
            return {"reset": res, "overview": engine.get_overview()}

    @app.get("/api/lite/trading")
    def lite_trading() -> dict[str, Any]:
        with lock:
            return engine.get_trading_view()

    @app.post("/api/lite/actions/pause")
    def lite_action_pause(req: PauseRequest) -> dict[str, Any]:
        with lock:
            res = engine.set_pause_new_entries(req.paused)
            return {"action": res, "trading": engine.get_trading_view()}

    @app.post("/api/lite/actions/cancel-orders")
    def lite_action_cancel_orders() -> dict[str, Any]:
        with lock:
            res = engine.cancel_all_open_orders()
            return {"action": res, "trading": engine.get_trading_view()}

    @app.post("/api/lite/actions/exit-strategy")
    def lite_action_exit_strategy(req: ExitStrategyRequest) -> dict[str, Any]:
        with lock:
            res = engine.exit_single_strategy(req.strategy_id)
            if not res.get("ok"):
                return JSONResponse(status_code=422, content=res)
            return {"action": res, "trading": engine.get_trading_view()}

    @app.post("/api/lite/actions/flatten-all")
    def lite_action_flatten_all(req: FlattenAllRequest) -> dict[str, Any]:
        if req.confirm_text.strip() != "全平清倉":
            raise HTTPException(status_code=400, detail="請正確輸入「全平清倉」四字確認執行緊急全平。")
        with lock:
            res = engine.emergency_flatten_all(reason=req.reason or "operator_ui_flatten")
            return {"action": res, "trading": engine.get_trading_view()}

    @app.post("/api/lite/backtest/run")
    def lite_backtest_run(req: BacktestRequest) -> dict[str, Any]:
        try:
            return run_fixed_param_backtest(
                market_store,
                strategy_id=req.strategy_id,
                initial_capital_usdt=D(req.initial_capital_usdt),
                multiplier=D(req.multiplier),
                lookback_days=req.lookback_days,
                fee_bps=D(req.fee_bps),
                top_k=req.top_k,
                target_ann_vol_pct=D(req.target_ann_vol_pct),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"回測執行失敗：{exc}") from exc

    @app.post("/api/lite/backtest/optimize")
    def lite_backtest_optimize(req: OptimizeRequest) -> dict[str, Any]:
        try:
            return run_plateau_optimization(
                market_store,
                strategy_id=req.strategy_id,
                initial_capital_usdt=D(req.initial_capital_usdt),
                lookback_days=req.lookback_days,
                fee_bps=D(req.fee_bps),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"參數高原優化失敗：{exc}") from exc

    @app.post("/api/lite/strategies/folder/{folder}/verify")
    def lite_strategy_folder_verify(folder: str) -> dict[str, Any]:
        try:
            return verify_folder_strategy(root, folder, market_store)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"策略驗證失敗：{exc}") from exc

    @app.post("/api/lite/strategies/folder/{folder}/approve")
    def lite_strategy_folder_approve(folder: str, req: StrategyApproveRequest) -> dict[str, Any]:
        with lock:
            try:
                ver = verify_folder_strategy(root, folder, market_store)
                rec = approval_ledger.append_approval(
                    verification=ver,
                    confirm_text=req.confirm_text,
                    operator_note=req.operator_note,
                )
                return {
                    "ok": True,
                    "approval": rec,
                    "verification": ver,
                    "folder_strategies": scan_folder_strategies(root, approval_ledger),
                }
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"核准寫入失敗：{exc}") from exc

    @app.post("/api/lite/strategies/folder/{approval_id}/revoke")
    def lite_strategy_folder_revoke(approval_id: str, req: StrategyRevokeRequest) -> dict[str, Any]:
        with lock:
            try:
                rec = approval_ledger.append_revoke(
                    approval_id=approval_id,
                    confirm_text=req.confirm_text,
                    reason=req.reason,
                )
                return {
                    "ok": True,
                    "revocation": rec,
                    "folder_strategies": scan_folder_strategies(root, approval_ledger),
                }
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/lite/demo/status")
    def lite_demo_status() -> dict[str, Any]:
        """Explicitly triggered OKX Demo preflight (read-only; NEVER runs automatically in Paper mode)."""
        with lock:
            try:
                broker, conn_info = _connect_demo_from_config()
                cfg = engine.get_config()
                pf = preflight_demo_account(broker, cfg, store=demo_store)
                demo_store.sync_funding_bills(pf.get("all_fetched_funding_bills") or pf.get("recent_funding_bills", []))
                snap = market_store.snapshot_at(len(market_store.common_days) - 1)
                fresh_ok, fresh_msg = check_market_signal_freshness(snap)
                pf_public = {k: v for k, v in pf.items() if k != "all_fetched_funding_bills"}
                pf_public["signal_source"] = snap.get("source")
                pf_public["signal_as_of_utc"] = snap.get("as_of_utc")
                pf_public["signal_fresh"] = fresh_ok
                pf_public["signal_fresh_note"] = fresh_msg
                return {
                    "connected": True,
                    "connection": conn_info,
                    "preflight": pf_public,
                    "history": demo_store.get_history(limit=25),
                }
            except DemoBrokerError as exc:
                return JSONResponse(
                    status_code=400,
                    content={
                        "connected": False,
                        "detail": str(exc),
                        "history": demo_store.get_history(limit=25),
                    },
                )

    @app.post("/api/lite/demo/test-roundtrip")
    def lite_demo_test_roundtrip(req: DemoRoundtripRequest) -> dict[str, Any]:
        with lock:
            try:
                broker, _ = _connect_demo_from_config()
                res = run_demo_min_roundtrip_test(
                    broker,
                    demo_store,
                    inst_id=req.inst_id,
                    kill_switch_path=resolved_ks,
                )
                return {"result": res, "history": demo_store.get_history(limit=25)}
            except DemoBrokerError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/lite/demo/rebalance")
    def lite_demo_rebalance(req: DemoRebalanceRequest) -> dict[str, Any]:
        if not req.dry_run and req.confirm_text.strip() != "執行模擬盤調倉":
            raise HTTPException(status_code=400, detail="送出真實 OKX Demo 委託前請正確輸入「執行模擬盤調倉」確認。")
        with lock:
            try:
                broker, _ = _connect_demo_from_config()
                cfg = engine.get_config()
                # P1-4 FIX: Refresh closed 1Dutc candles from OKX public API when live & real archive present
                if demo_sender is None and market_store.source == "okx_local_archive":
                    snap = refresh_market_snapshot_from_okx(broker, market_store)
                else:
                    snap = market_store.snapshot_at(len(market_store.common_days) - 1)
                res = execute_demo_rebalance(
                    broker,
                    demo_store,
                    config=cfg,
                    market_snap=snap,
                    kill_switch_path=resolved_ks,
                    dry_run=req.dry_run,
                )
                return {"rebalance": res, "history": demo_store.get_history(limit=25)}
            except DemoBrokerError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/lite/demo/flatten")
    def lite_demo_flatten(req: DemoFlattenRequest) -> dict[str, Any]:
        if req.confirm_text.strip() != "全平模擬盤":
            raise HTTPException(status_code=400, detail="請正確輸入「全平模擬盤」五字確認全平 OKX Demo 全部持倉。")
        with lock:
            try:
                broker, _ = _connect_demo_from_config()
                res = flatten_demo_account(broker, demo_store, reason=req.reason)
                return {"flatten": res, "history": demo_store.get_history(limit=25)}
            except DemoBrokerError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/lite/extensions")
    def lite_extensions() -> dict[str, Any]:
        # Zero private network requests in Paper mode (D6 invariant)!
        cred_path = demo_credentials_path if demo_credentials_path is not None else resolve_credentials_path()
        cred_exists = cred_path.is_file()
        _, chain_ok = approval_ledger.load_records()
        return {
            "environments": [
                {
                    "id": "paper",
                    "name": "本機 Paper 體驗模式",
                    "status": "active",
                    "needs_api_key": False,
                    "private_requests_allowed": False,
                    "summary": "目前啟用中。完全免金鑰、零外網私人交易請求，支援任意金額（>= 100 USDT）全倉 USDT 活水池＋套利現貨疊加對帳與實戰壓測演練。",
                },
                {
                    "id": "demo",
                    "name": "OKX Demo 模擬盤（48 小時實機驗收）",
                    "status": "ready" if cred_exists else "needs_key",
                    "needs_api_key": True,
                    "private_requests_allowed": True,
                    "summary": (
                        f"已偵測本機模擬盤金鑰檔（{cred_path.name}，強制帶 x-simulated-trading: 1）。點擊下方「連線預檢 OKX Demo」即時核對帳戶權益、最小張數與資金費帳單。"
                        if cred_exists
                        else f"尚未偵測到金鑰檔（預設尋找 ~/.catos/okx-demo.json 或 Desktop/OKX_API.txt）。"
                    ),
                },
                {
                    "id": "live",
                    "name": "OKX 實盤交易（Live）",
                    "status": "hard_locked",
                    "needs_api_key": True,
                    "private_requests_allowed": False,
                    "disabled_reason": "程式層強制硬鎖（assert_mode_authorized 拒絕 live，所有請求硬寫 x-simulated-trading: 1）。須先跑通 48 小時 Demo 6 大阻斷級清單、完成跨家獨立驗收並取得使用者另行明確授權。",
                },
            ],
            "demo_48h_checklist": DEMO_48H_CHECKLIST,
            "demo_history": demo_store.get_history(limit=15),
            "folder_strategies": scan_folder_strategies(root, approval_ledger),
            "approval_chain_ok": chain_ok,
            "agent_mcp": {
                "strategies_dir": str(root / "strategies"),
                "stdio_command": ".venv/Scripts/python.exe -m catos_lite verify-strategy <folder>",
                "approval_gate_status": "operator_ui_enabled",
                "approval_gate_note": "已開通「靜態 AST 檢核 → 雙跑冷重啟一致性驗證 → 本人輸入確認字核准／撤銷」完整流水線；候選策略與 OKX 憑證始終硬隔離，代理不得代按核准。",
                "mcp_config_snippet": json.dumps(
                    {
                        "strategies_folder": str((root / "strategies").as_posix()),
                        "workflow": [
                            "1. 請你的 AI Agent 在 strategies/<id>/ 建立 strategy.json 與純 Decimal 的 strategy.py",
                            "2. 在下方點「驗證一致性」執行 AST 安全檢查與冷重啟位元級雙跑比對",
                            "3. 確認雜湊與驗證通過後，由你本人輸入「核准策略」完成簽章鎖定",
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            },
        }

    assets_dir = resolved_dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="lite-assets")

    def _index_file() -> Path | None:
        for name in ("lite.html", "index.html"):
            cand = resolved_dist / name
            if cand.is_file():
                return cand
        return None

    @app.get("/")
    def lite_root():
        idx = _index_file()
        if idx is not None:
            return FileResponse(idx)
        return JSONResponse(
            {
                "status": "api_only",
                "message": "尚未建置 frontend/dist/，請先執行 `npm --prefix frontend run build`。",
                "health": "/api/lite/health",
            }
        )

    @app.get("/{full_path:path}")
    def lite_spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        if resolved_dist.is_dir():
            candidate = (resolved_dist / full_path).resolve()
            if str(candidate).startswith(str(resolved_dist.resolve())) and candidate.is_file():
                return FileResponse(candidate)
        idx = _index_file()
        if idx is not None:
            return FileResponse(idx)
        raise HTTPException(status_code=404, detail="Lite UI bundle not built yet")

    return app
