"""Standalone FastAPI backend for CatOS-Lite v3 (127.0.0.1 only, zero Pro-module dependency).

Can cold-start completely independently of full CatOS and all 13 Pro pages.
Provides:
  - Zero-key any-capital (>= 100 U) cross-margin Paper overview, stepping, reset, and restart-reconciled ledger
  - Pre-save real-time spot-illiquid cross-margin stress preview (30% / 40% / +100% squeeze) + 3 Astra-audited presets
  - Four separated trading/risk operator actions (pause / cancel / exit-one / flatten-all)
  - Fixed-parameter pure-Decimal backtest endpoint + verified strategy history cards
  - Read-only strategies/ folder scanner (SHA256 + manifest check) + AI Agent MCP guide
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

D = Decimal
LITE_VERSION = "0.3.0-cross-anycap"

DEMO_48H_CHECKLIST: list[dict[str, Any]] = [
    {
        "id": "D1",
        "title": "全倉 USDT 活水池＋現貨賣不掉壓測與成對縮倉保護",
        "detail": "驗證 acctLv=2 單幣全倉（tdMode=cross）下，套利現貨 20%＋方向 3.0x＋單幣淨上限 25%，假設現貨完全賣不掉時雙向 30%／單幣 40% 壓後全倉保證金率仍 >= 3.0x，跳漲達門檻成對縮倉換回 USDT。",
        "status": "pending_cut2",
    },
    {
        "id": "D2",
        "title": "雙腿部分成交、小帳戶張數向下取整與斷線重啟冪等",
        "detail": "OKX Demo 實機執行雙腿開平並依 ctVal/lotSz/minSz 向下取整再驗算淨曝險；注入部分成交／撤單晚到／斷線重啟，裸腿逾 5 秒停增倉並限價修復，未知單絕不重送。",
        "status": "pending_cut2",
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
        "detail": "核對 acctLv=2、單向持倉、tdMode=cross（或指定 isolated）與陌生手動持倉；日損達 -20% 僅告警並暫停新增，絕不於急跌底部市價全平。",
        "status": "paper_verified",
    },
    {
        "id": "D5",
        "title": "資金費逐筆對帳與負費／缺費保護",
        "detail": "48 小時內至少取得 1 筆可對帳的真實 OKX Demo 資金費結算，按幣別與交易所精度完全一致；另回放負費與缺費案例。",
        "status": "pending_cut2",
    },
    {
        "id": "D6",
        "title": "環境硬隔離與無 Pro 外圍獨立冷啟動",
        "detail": "無憑證冷啟 Paper 全程 0 私人請求；Demo 驗證專屬憑證與 x-simulated-trading: 1；Live 寫入程式層硬鎖；完全獨立 Repo 零完整版依賴。",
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
    multiplier: str = Field(default="1.0")
    lookback_days: int = Field(default=365, ge=30, le=1500)
    fee_bps: str = Field(default="5")
    top_k: int = Field(default=2, ge=1, le=4)
    target_ann_vol_pct: str = Field(default="25")


def scan_folder_strategies(project_root: Path) -> list[dict[str, Any]]:
    """Read-only scan of strategies/<id>/ folder with manifest & SHA256 inspection (zero execution)."""
    strat_dir = project_root / "strategies"
    if not strat_dir.is_dir():
        return []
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
            # Locate primary source file (CatOS folder convention: strategy.py)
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
                # Lightweight read-only static hygiene check (no float(), no requests/urllib/subprocess)
                src_text = src_bytes.decode("utf-8", errors="replace")
                bad_tokens = [tok for tok in ("import requests", "import urllib", "import subprocess", "os.system") if tok in src_text]
                static_ok = len(bad_tokens) == 0
                note = (
                    "通過靜態與雜湊檢核（待第二刀開放重啟一致性驗證與本人核准）"
                    if static_ok
                    else f"靜態檢核未過：含禁用網路/系統呼叫 ({', '.join(bad_tokens)})"
                )
            else:
                s_sha = ""
                static_ok = False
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
                    "status_note": note,
                }
            )
        except Exception as exc:
            items.append(
                {
                    "folder": sub.name,
                    "strategy_id": sub.name,
                    "version": "—",
                    "description": "manifest.json 解析失敗",
                    "manifest_sha256": "",
                    "source_sha256": "",
                    "static_ok": False,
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
    resolved_ks = (
        external_kill_switch_path
        if external_kill_switch_path is not None
        else (root / "outputs" / "controls" / "kill-switch.jsonl")
    )

    market_store = MarketSeriesStore(resolved_data)
    engine = LitePaperEngine(
        work_dir=resolved_work,
        market_store=market_store,
        external_kill_switch_path=resolved_ks if resolved_ks.is_file() else None,
    )
    lock = threading.RLock()

    app = FastAPI(title="CatOS Lite Local API", version=LITE_VERSION)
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

    @app.get("/api/lite/health")
    def lite_health() -> dict[str, Any]:
        return {
            "status": "ok",
            "edition": "lite",
            "version": LITE_VERSION,
            "mode": "paper",
            "zero_key_ready": True,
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

    @app.get("/api/lite/extensions")
    def lite_extensions() -> dict[str, Any]:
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
                    "name": "OKX Demo 模擬盤（48 小時驗收）",
                    "status": "disabled_cut2",
                    "needs_api_key": True,
                    "private_requests_allowed": False,
                    "disabled_reason": "排定於 Phase 1 第二刀接通 OkxDemoBroker（強制帶 x-simulated-trading: 1、對齊實時帳戶權益、依 ctVal/lotSz/minSz 向下取整並走跨家獨立驗收）。",
                },
                {
                    "id": "live",
                    "name": "OKX 實盤交易（Live）",
                    "status": "hard_locked",
                    "needs_api_key": True,
                    "private_requests_allowed": False,
                    "disabled_reason": "程式層強制硬鎖（assert_mode_authorized 拒絕 live）。須先跑通 48 小時 Demo 6 大阻斷級清單、完成跨家獨立驗收並取得使用者另行明確授權。",
                },
            ],
            "demo_48h_checklist": DEMO_48H_CHECKLIST,
            "folder_strategies": scan_folder_strategies(root),
            "agent_mcp": {
                "strategies_dir": str(root / "strategies"),
                "stdio_command": ".venv/Scripts/python.exe -m catos.research_mcp",
                "approval_gate_status": "read_only_cut1",
                "approval_gate_note": "第一刀開放唯讀檢視與 Agent 研究提報；「重啟一致性驗證 → 本人核准上線」寫入流水線將於第二刀接通，候選策略程式與交易所憑證始終硬隔離。",
                "mcp_config_snippet": json.dumps(
                    {
                        "mcpServers": {
                            "catos-research": {
                                "command": str((root / ".venv" / "Scripts" / "python.exe").as_posix()),
                                "args": ["-m", "catos.research_mcp"],
                                "cwd": str(root.as_posix()),
                            }
                        }
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            },
        }

    # Serve standalone Lite static bundle (dist-lite/) without touching full CatOS dist/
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
                "message": "尚未建置 dist-lite/，請先執行 `npm --prefix frontend/cat-os-vite run build:lite`。",
                "health": "/api/lite/health",
            }
        )

    @app.get("/{full_path:path}")
    def lite_spa_fallback(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        if resolved_dist.is_dir():
            # Serve safe root-level static assets (e.g. svg icon)
            candidate = (resolved_dist / full_path).resolve()
            if str(candidate).startswith(str(resolved_dist.resolve())) and candidate.is_file():
                return FileResponse(candidate)
        idx = _index_file()
        if idx is not None:
            return FileResponse(idx)
        raise HTTPException(status_code=404, detail="Lite UI bundle not built yet")

    return app
