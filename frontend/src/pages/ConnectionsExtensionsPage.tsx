import React, { useState } from 'react';
import {
  CheckCircle2,
  Clock,
  Copy,
  FolderCode,
  Lock,
  ShieldCheck,
  Wifi,
  Play,
  OctagonAlert,
  FileCheck2,
  XCircle,
} from 'lucide-react';
import {
  liteApi,
  type DemoStatusResponse,
  type ExtensionsResponse,
  type FolderStrategyItem,
  type StrategyVerifyResponse,
} from '../api';

interface ConnectionsExtensionsPageProps {
  data: ExtensionsResponse | null;
  onCopied: (msg: string) => void;
  onError: (msg: string) => void;
  onRefresh: () => void;
}

export const ConnectionsExtensionsPage: React.FC<ConnectionsExtensionsPageProps> = ({
  data,
  onCopied,
  onError,
  onRefresh,
}) => {
  const [copied, setCopied] = useState(false);

  // OKX Demo Console state (explicitly triggered, zero background network calls in Paper mode!)
  const [demoLoading, setDemoLoading] = useState(false);
  const [demoStatus, setDemoStatus] = useState<DemoStatusResponse | null>(null);
  const [demoActionResult, setDemoActionResult] = useState<string>('');
  const [demoConfirmModal, setDemoConfirmModal] = useState<'rebalance' | 'flatten' | null>(null);
  const [demoConfirmText, setDemoConfirmText] = useState('');

  // AI Agent Folder Strategy verification & operator-only approval state
  const [verifyingFolder, setVerifyingFolder] = useState<string | null>(null);
  const [verifyMap, setVerifyMap] = useState<Record<string, StrategyVerifyResponse>>({});
  const [approveModal, setApproveModal] = useState<FolderStrategyItem | null>(null);
  const [approveConfirm, setApproveConfirm] = useState('');
  const [approveNote, setApproveNote] = useState('');
  const [revokeModal, setRevokeModal] = useState<FolderStrategyItem | null>(null);
  const [revokeConfirm, setRevokeConfirm] = useState('');

  if (!data) {
    return <div className="panel p-6 text-t3 text-muted-foreground">正在載入環境與策略擴充資訊…</div>;
  }

  const handleCopySnippet = async () => {
    try {
      await navigator.clipboard.writeText(data.agent_mcp.mcp_config_snippet);
      setCopied(true);
      onCopied('已複製 AI Agent 策略提交流程設定');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      onCopied('瀏覽器阻擋自動複製，請手動選取下方 JSON');
    }
  };

  const handleCheckDemo = async () => {
    setDemoLoading(true);
    setDemoActionResult('');
    try {
      const res = await liteApi.demoStatus();
      setDemoStatus(res);
      onCopied(`OKX Demo 預檢完成：總權益 ${res.preflight?.equity_usdt ?? '—'} USDT`);
    } catch (e) {
      onError(e instanceof Error ? e.message : 'OKX Demo 連線預檢失敗');
    } finally {
      setDemoLoading(false);
    }
  };

  const handleDemoDryRun = async () => {
    setDemoLoading(true);
    try {
      const res = await liteApi.demoRebalance(true);
      const planned = (res.rebalance?.planned_orders as unknown[] | undefined)?.length ?? 0;
      setDemoActionResult(`試算演練完成（Dry-Run 零送單）：按即時 OKX Demo 權益共規劃 ${planned} 筆合法張數委託。`);
      await handleCheckDemo();
    } catch (e) {
      onError(e instanceof Error ? e.message : 'Demo 試算失敗');
    } finally {
      setDemoLoading(false);
    }
  };

  const handleDemoRoundtrip = async () => {
    setDemoLoading(true);
    try {
      const res = await liteApi.demoTestRoundtrip('DOGE-USDT-SWAP');
      const r = res.result as Record<string, unknown>;
      setDemoActionResult(
        `OKX Demo 最小 1 張實機開平完成（${r.inst_id}）：餘倉 ${r.final_position_base}、期末權益 ${r.final_equity_usdt} U。`
      );
      onCopied('已完成最小 1 張實機開平並歸零對帳');
      await handleCheckDemo();
    } catch (e) {
      onError(e instanceof Error ? e.message : '實機開平測試失敗');
    } finally {
      setDemoLoading(false);
    }
  };

  const handleConfirmDemoAction = async () => {
    if (!demoConfirmModal) return;
    setDemoLoading(true);
    try {
      if (demoConfirmModal === 'rebalance') {
        const res = await liteApi.demoRebalance(false, demoConfirmText);
        const execCnt = (res.rebalance?.executed_orders as unknown[] | undefined)?.length ?? 0;
        setDemoActionResult(`已執行 OKX Demo 實機調倉：送出 ${execCnt} 筆委託。`);
        onCopied('已完成 OKX Demo 實機調倉');
      } else {
        const res = await liteApi.demoFlatten(demoConfirmText);
        const execCnt = (res.flatten?.executed_orders as unknown[] | undefined)?.length ?? 0;
        setDemoActionResult(`已完成 OKX Demo 全平清倉（平倉 ${execCnt} 筆）。`);
        onCopied('已完成 OKX Demo 全平清倉');
      }
      setDemoConfirmModal(null);
      setDemoConfirmText('');
      await handleCheckDemo();
    } catch (e) {
      onError(e instanceof Error ? e.message : 'Demo 操作失敗');
    } finally {
      setDemoLoading(false);
    }
  };

  const handleVerifyFolder = async (folder: string) => {
    setVerifyingFolder(folder);
    try {
      const res = await liteApi.verifyFolderStrategy(folder);
      setVerifyMap((prev) => ({ ...prev, [folder]: res }));
      if (res.static_ok && res.restart_consistent) {
        onCopied(`${folder} 通過 AST 與 ${res.bars_compared} 根冷重啟一致性驗證`);
      } else {
        onError(`${folder} 驗證未通過：${res.issues.join('；')}`);
      }
    } catch (e) {
      onError(e instanceof Error ? e.message : '策略驗證失敗');
    } finally {
      setVerifyingFolder(null);
    }
  };

  const handleApproveSubmit = async () => {
    if (!approveModal) return;
    try {
      await liteApi.approveFolderStrategy(approveModal.folder, approveConfirm, approveNote);
      onCopied(`已由本人確認核准策略 ${approveModal.strategy_id}`);
      setApproveModal(null);
      setApproveConfirm('');
      setApproveNote('');
      onRefresh();
    } catch (e) {
      onError(e instanceof Error ? e.message : '策略核准失敗');
    }
  };

  const handleRevokeSubmit = async () => {
    if (!revokeModal) return;
    try {
      await liteApi.revokeFolderStrategy(revokeModal.approval_id, revokeConfirm);
      onCopied(`已撤銷策略 ${revokeModal.strategy_id} 核准`);
      setRevokeModal(null);
      setRevokeConfirm('');
      onRefresh();
    } catch (e) {
      onError(e instanceof Error ? e.message : '撤銷核准失敗');
    }
  };

  const activeHistory = demoStatus?.history ?? data.demo_history;

  return (
    <div className="space-y-4">
      {/* Paper / OKX Demo / Live 三環境狀態與硬隔離 */}
      <section className="panel p-5 space-y-3">
        <h2 className="text-t4 font-semibold text-foreground">執行環境與憑證隔離狀態</h2>
        <div className="divide-y divide-border">
          {data.environments.map((env) => (
            <div key={env.id} className="py-3 flex flex-col sm:flex-row sm:items-start justify-between gap-2">
              <div className="space-y-1 min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`w-2 h-2 rounded-full shrink-0 ${
                      env.status === 'active' || env.status === 'ready'
                        ? 'bg-up'
                        : env.status === 'needs_key' || env.status === 'disabled_cut2'
                        ? 'bg-warn'
                        : 'bg-down'
                    }`}
                  />
                  <span className="text-t3 font-semibold text-foreground">{env.name}</span>
                  <span className="text-t1 text-muted-foreground">
                    {env.needs_api_key ? '需專屬金鑰' : '免金鑰'} ·{' '}
                    {env.private_requests_allowed ? '限模擬盤下單' : '零私人下單請求'}
                  </span>
                </div>
                <p className="text-t2 text-muted-foreground">
                  {env.summary || env.disabled_reason}
                </p>
              </div>
              <span
                className={`shrink-0 self-start rounded-full px-2.5 py-0.5 text-t1 font-medium ${
                  env.status === 'active'
                    ? 'bg-up/15 text-up'
                    : env.status === 'ready'
                    ? 'bg-primary/15 text-primary'
                    : env.status === 'needs_key' || env.status === 'disabled_cut2'
                    ? 'bg-warn/15 text-warn'
                    : 'bg-down/15 text-down'
                }`}
              >
                {env.status === 'active'
                  ? '運行中'
                  : env.status === 'ready'
                  ? '金鑰已就緒'
                  : env.status === 'needs_key'
                  ? '待配置金鑰'
                  : '程式層硬鎖'}
              </span>
            </div>
          ))}
        </div>
      </section>

      {/* OKX Demo 實機連線預檢與 48 小時演練控制台 */}
      <section className="panel p-5 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Wifi className="w-4 h-4 text-primary shrink-0" />
            <div>
              <h2 className="text-t4 font-semibold text-foreground">
                OKX Demo 模擬盤實機控制台（強制 x-simulated-trading: 1）
              </h2>
              <p className="text-t1 text-muted-foreground">
                Paper 模式預設零外網請求；點擊右側「連線預檢」才會讀取本機模擬盤金鑰並即時對帳（絕不回顯金鑰明文）。
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={demoLoading}
            onClick={handleCheckDemo}
            className="catos-cta-pill shrink-0 inline-flex items-center justify-center gap-1.5 rounded-full px-4 py-2 text-t2 font-semibold disabled:opacity-45"
          >
            <Wifi className="w-3.5 h-3.5" />
            {demoLoading ? '連線預檢中…' : '連線預檢 OKX Demo'}
          </button>
        </div>

        {demoActionResult && (
          <div className="rounded-xl border border-primary/35 bg-primary/10 px-3.5 py-2.5 text-t2 text-foreground">
            {demoActionResult}
          </div>
        )}

        {demoStatus?.connected && demoStatus.preflight && demoStatus.connection && (
          <div className="space-y-4 pt-3 border-t border-border">
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              <div>
                <div className="text-t1 text-muted-foreground">金鑰來源與標籤</div>
                <div className="text-t3 font-semibold text-foreground">
                  {demoStatus.connection.account_config.label || 'Demo'}（{demoStatus.connection.credentials_file}）
                </div>
                <div className="text-t1 text-muted-foreground">{demoStatus.connection.note}</div>
              </div>
              <div>
                <div className="text-t1 text-muted-foreground">OKX Demo 即時總權益 / 可用 USDT</div>
                <div className="num text-base font-semibold text-up">
                  {demoStatus.preflight.equity_usdt} U / {demoStatus.preflight.usdt_avail} U
                </div>
              </div>
              <div>
                <div className="text-t1 text-muted-foreground">帳戶模式與權限核對</div>
                <div className="num text-t3 font-medium text-foreground">
                  acctLv={demoStatus.connection.account_config.acctLv} · {demoStatus.connection.account_config.posMode} ·{' '}
                  {demoStatus.connection.account_config.perm}
                </div>
              </div>
              <div>
                <div className="text-t1 text-muted-foreground">實倉與未結掛單</div>
                <div className="num text-t3 font-medium text-foreground">
                  {demoStatus.preflight.open_positions_count} 個部位 · {demoStatus.preflight.pending_orders_count} 筆掛單
                </div>
              </div>
            </div>

            {demoStatus.preflight.blockers.length > 0 && (
              <div className="rounded-xl border border-down/40 bg-down/10 p-3 space-y-1 text-t2 text-down">
                {demoStatus.preflight.blockers.map((b, i) => (
                  <div key={i}>• {b}</div>
                ))}
              </div>
            )}

            {/* 小帳戶／當前權益套利雙腿可成交張數表 */}
            {demoStatus.preflight.carry_feasibility.length > 0 && (
              <div className="overflow-x-auto">
                <div className="text-t2 font-medium text-foreground mb-1.5">
                  依即時權益（{demoStatus.preflight.equity_usdt} U）與 OKX 最小張數向下取整試算
                </div>
                <table className="w-full text-left border-collapse text-t2">
                  <thead>
                    <tr className="border-b border-border text-t1 text-muted-foreground">
                      <th className="py-1.5 pr-3">套利腿</th>
                      <th className="py-1.5 pr-3 text-right">目標名目</th>
                      <th className="py-1.5 pr-3 text-right">現貨數量</th>
                      <th className="py-1.5 pr-3 text-right">永續張數</th>
                      <th className="py-1.5 pr-3 text-right">實際對沖名目</th>
                      <th className="py-1.5 text-right">狀態</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border num">
                    {demoStatus.preflight.carry_feasibility.map((cf) => (
                      <tr key={cf.pair}>
                        <td className="py-1.5 pr-3 font-sans text-foreground">{cf.pair}</td>
                        <td className="py-1.5 pr-3 text-right">{cf.target_usdt} U</td>
                        <td className="py-1.5 pr-3 text-right">{cf.spot_qty}</td>
                        <td className="py-1.5 pr-3 text-right">{cf.swap_contracts} 張</td>
                        <td className="py-1.5 pr-3 text-right">{cf.actual_notional_usdt} U</td>
                        <td className={`py-1.5 text-right font-sans ${cf.feasible ? 'text-up' : 'text-warn'}`}>
                          {cf.note}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {/* 分離式 Demo 實機操作按鈕 */}
            <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-border">
              <button
                type="button"
                disabled={demoLoading || !demoStatus.preflight.ready_to_trade}
                onClick={handleDemoDryRun}
                className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-secondary px-3 py-2 text-t2 font-medium text-foreground hover:border-primary/50 disabled:opacity-45"
              >
                <Play className="w-3.5 h-3.5" />
                演練試算（Dry-Run 零送單）
              </button>
              <button
                type="button"
                disabled={demoLoading || !demoStatus.preflight.ready_to_trade}
                onClick={handleDemoRoundtrip}
                className="inline-flex items-center gap-1.5 rounded-lg border border-primary/45 bg-primary/15 px-3 py-2 text-t2 font-medium text-primary hover:bg-primary/25 disabled:opacity-45"
              >
                <CheckCircle2 className="w-3.5 h-3.5" />
                最小 1 張實機開平驗證（DOGE）
              </button>
              <button
                type="button"
                disabled={demoLoading || !demoStatus.preflight.ready_to_trade}
                onClick={() => {
                  setDemoConfirmModal('rebalance');
                  setDemoConfirmText('');
                }}
                className="inline-flex items-center gap-1.5 rounded-lg border border-warn/45 bg-warn/15 px-3 py-2 text-t2 font-medium text-warn hover:bg-warn/25 disabled:opacity-45"
              >
                <Play className="w-3.5 h-3.5" />
                執行模擬盤調倉
              </button>
              <button
                type="button"
                disabled={demoLoading}
                onClick={() => {
                  setDemoConfirmModal('flatten');
                  setDemoConfirmText('');
                }}
                className="inline-flex items-center gap-1.5 rounded-lg border border-down/50 bg-down/15 px-3 py-2 text-t2 font-semibold text-down hover:bg-down/25 disabled:opacity-45"
              >
                <OctagonAlert className="w-3.5 h-3.5" />
                全平模擬盤
              </button>
            </div>
          </div>
        )}

        {activeHistory && (activeHistory.orders.length > 0 || activeHistory.funding_bills.length > 0) && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 pt-3 border-t border-border">
            <div className="space-y-1.5">
              <div className="text-t2 font-medium text-foreground">
                最近 OKX Demo 實機委託（{activeHistory.orders.length} 筆）
              </div>
              <div className="overflow-x-auto max-h-40">
                <table className="w-full text-left border-collapse text-t1 num">
                  <thead>
                    <tr className="border-b border-border text-muted-foreground">
                      <th className="py-1 pr-2">商品</th>
                      <th className="py-1 pr-2">方向</th>
                      <th className="py-1 pr-2 text-right">成交量</th>
                      <th className="py-1 pr-2 text-right">均價</th>
                      <th className="py-1 text-right">狀態</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {activeHistory.orders.slice(0, 8).map((o) => (
                      <tr key={o.cl_ord_id}>
                        <td className="py-1 pr-2 font-sans text-foreground">{o.inst_id}</td>
                        <td className={`py-1 pr-2 font-sans ${o.side === 'buy' ? 'text-up' : 'text-down'}`}>{o.side}</td>
                        <td className="py-1 pr-2 text-right">{o.filled_qty}</td>
                        <td className="py-1 pr-2 text-right">{o.avg_px}</td>
                        <td className="py-1 text-right text-muted-foreground">{o.state}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="space-y-1.5">
              <div className="text-t2 font-medium text-foreground">
                真實資金費對帳（累計 {activeHistory.total_funding_reconciled_usdt} U）
              </div>
              {activeHistory.funding_bills.length === 0 ? (
                <div className="text-t1 text-muted-foreground py-2">尚無已結算資金費帳單（建倉持倉過 00/08/16 UTC 後自動同步）。</div>
              ) : (
                <div className="overflow-x-auto max-h-40">
                  <table className="w-full text-left border-collapse text-t1 num">
                    <thead>
                      <tr className="border-b border-border text-muted-foreground">
                        <th className="py-1 pr-2">合約</th>
                        <th className="py-1 pr-2 text-right">幣別</th>
                        <th className="py-1 text-right">資金費損益</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                      {activeHistory.funding_bills.slice(0, 8).map((b) => (
                        <tr key={b.bill_id}>
                          <td className="py-1 pr-2 font-sans text-foreground">{b.inst_id}</td>
                          <td className="py-1 pr-2 text-right text-muted-foreground">{b.ccy}</td>
                          <td className={`py-1 text-right ${Number(b.pnl) >= 0 ? 'text-up' : 'text-down'}`}>{b.pnl}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        )}
      </section>

      {/* 用戶自有 AI Agent 策略擴充：驗證一致性 → 本人輸入確認字核准／撤銷 */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <section className="panel p-5 xl:col-span-8 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <FolderCode className="w-4 h-4 text-primary" />
              <h2 className="text-t4 font-semibold text-foreground">
                本機 strategies/ 資料夾策略（冷重啟一致性驗證 ＋ 本人核准）
              </h2>
            </div>
            <span className="num text-t1 text-muted-foreground">
              {data.folder_strategies.length} 個策略夾 · 雜湊鏈 {data.approval_chain_ok === false ? '異常' : '完整'}
            </span>
          </div>
          <p className="text-t2 text-muted-foreground">{data.agent_mcp.approval_gate_note}</p>

          <div className="overflow-x-auto pt-1">
            <table className="w-full text-left border-collapse text-t2">
              <thead>
                <tr className="border-b border-border text-t1 text-muted-foreground">
                  <th className="py-1.5 pr-3">策略資料夾</th>
                  <th className="py-1.5 pr-3">雜湊</th>
                  <th className="py-1.5 pr-3">狀態與冷重啟結果</th>
                  <th className="py-1.5 text-right">本人操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {data.folder_strategies.map((fs) => {
                  const vres = verifyMap[fs.folder];
                  const canApprove = Boolean(vres?.static_ok && vres?.restart_consistent && !fs.approved);
                  return (
                    <tr key={fs.folder}>
                      <td className="py-2.5 pr-3 font-medium text-foreground">
                        <div>{fs.strategy_id} <span className="num text-t1 text-muted-foreground">{fs.version}</span></div>
                        <div className="text-t1 text-muted-foreground font-normal">{fs.description}</div>
                      </td>
                      <td className="py-2.5 pr-3 num text-t1 text-muted-foreground whitespace-nowrap">
                        {fs.source_sha256 || '—'}
                      </td>
                      <td className="py-2.5 pr-3 text-t1">
                        <div className={fs.approved ? 'text-up font-medium' : fs.static_ok ? 'text-foreground/90' : 'text-down'}>
                          {fs.status_note}
                        </div>
                        {vres && (
                          <div className={`num mt-0.5 ${vres.restart_consistent ? 'text-up' : 'text-down'}`}>
                            {vres.restart_consistent
                              ? `重啟一致：${vres.bars_compared}/${vres.bars_compared} 根 0 漂移`
                              : `未通過：${vres.issues.join('；')}`}
                          </div>
                        )}
                      </td>
                      <td className="py-2.5 text-right whitespace-nowrap">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={verifyingFolder === fs.folder}
                            onClick={() => handleVerifyFolder(fs.folder)}
                            className="inline-flex items-center gap-1 rounded-lg border border-border bg-secondary px-2.5 py-1 text-t1 font-medium text-foreground hover:border-primary/50 disabled:opacity-45"
                          >
                            <FileCheck2 className="w-3 h-3" />
                            {verifyingFolder === fs.folder ? '驗證中…' : '驗證一致性'}
                          </button>
                          {canApprove && (
                            <button
                              type="button"
                              onClick={() => {
                                setApproveModal(fs);
                                setApproveConfirm('');
                                setApproveNote('');
                              }}
                              className="inline-flex items-center gap-1 rounded-lg border border-up/50 bg-up/15 px-2.5 py-1 text-t1 font-semibold text-up hover:bg-up/25"
                            >
                              本人核准
                            </button>
                          )}
                          {fs.approved && fs.approval_id && (
                            <button
                              type="button"
                              onClick={() => {
                                setRevokeModal(fs);
                                setRevokeConfirm('');
                              }}
                              className="inline-flex items-center gap-1 rounded-lg border border-down/50 bg-down/15 px-2.5 py-1 text-t1 font-medium text-down hover:bg-down/25"
                            >
                              <XCircle className="w-3 h-3" />
                              撤銷
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        <section className="panel p-5 xl:col-span-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldCheck className="w-4 h-4 text-primary" />
              <h2 className="text-t4 font-semibold text-foreground">用自己的 AI Agent 打造新策略</h2>
            </div>
            <button
              type="button"
              onClick={handleCopySnippet}
              className="inline-flex items-center gap-1 rounded-lg border border-border bg-secondary px-2.5 py-1 text-t1 font-medium text-foreground hover:border-primary/50"
            >
              <Copy className="w-3 h-3" />
              {copied ? '已複製' : '複製範本'}
            </button>
          </div>

          <pre className="num overflow-x-auto rounded-xl border border-border bg-background p-3 text-t1 text-foreground/90 leading-relaxed">
            {data.agent_mcp.mcp_config_snippet}
          </pre>

          <div className="flex items-start gap-2 text-t1 text-muted-foreground pt-1">
            <Lock className="w-3.5 h-3.5 text-warn shrink-0 mt-0.5" />
            <span>
              候選策略於清空敏感環境變數之獨立子行程驗證（採白名單 AST 檢核）；核准紀錄以 SHA256 雜湊鏈保存且目前僅作策略簽章紀錄，Demo 調倉執行限四大內建實證策略。
            </span>
          </div>
        </section>
      </div>

      {/* 48 小時 OKX Demo 6 大阻斷級放行清單 */}
      <section className="panel p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-t4 font-semibold text-foreground">48 小時 OKX Demo 實機放行清單（6 大阻斷項）</h2>
          <span className="text-t1 text-muted-foreground">全數過關並完成跨家獨立驗收後，才另行討論小額實盤</span>
        </div>
        <div className="divide-y divide-border">
          {data.demo_48h_checklist.map((item) => (
            <div key={item.id} className="py-2.5 flex items-start justify-between gap-3">
              <div className="flex items-start gap-2.5 min-w-0">
                {item.status === 'paper_verified' ? (
                  <CheckCircle2 className="w-4 h-4 text-up shrink-0 mt-0.5" />
                ) : (
                  <Clock className="w-4 h-4 text-primary shrink-0 mt-0.5" />
                )}
                <div className="min-w-0">
                  <div className="text-t3 font-medium text-foreground">
                    <span className="num text-muted-foreground mr-1.5">{item.id}</span>
                    {item.title}
                  </div>
                  <p className="text-t1 text-muted-foreground mt-0.5">{item.detail}</p>
                </div>
              </div>
              <span
                className={`shrink-0 rounded-full px-2 py-0.5 text-t1 font-medium ${
                  item.status === 'paper_verified'
                    ? 'bg-up/15 text-up'
                    : 'bg-primary/15 text-primary'
                }`}
              >
                {item.status === 'paper_verified' ? 'Paper 已驗證' : '第二刀已接通'}
              </span>
            </div>
          ))}
        </div>
      </section>

      {/* OKX Demo 實機操作確認彈窗 */}
      {demoConfirmModal && (
        <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="panel w-full max-w-md p-5 space-y-4 border-warn/50">
            <h3 className="text-base font-semibold text-foreground">
              {demoConfirmModal === 'rebalance' ? '確認執行 OKX Demo 實機調倉' : '確認全平 OKX Demo 全部持倉'}
            </h3>
            <p className="text-t2 text-muted-foreground">
              {demoConfirmModal === 'rebalance'
                ? '系統將送出強制帶 x-simulated-trading: 1 的模擬盤委託（依實時權益與最小張數向下取整，絕不碰實盤）。請輸入「執行模擬盤調倉」確認：'
                : '系統將撤銷全部 Demo 掛單，先平全部 SWAP 再賣出現貨。請輸入「全平模擬盤」確認：'}
            </p>
            <input
              type="text"
              value={demoConfirmText}
              onChange={(e) => setDemoConfirmText(e.target.value)}
              placeholder={demoConfirmModal === 'rebalance' ? '執行模擬盤調倉' : '全平模擬盤'}
              className="w-full rounded-lg border border-input bg-background px-3 py-2 text-t3 text-foreground"
            />
            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setDemoConfirmModal(null)}
                className="rounded-lg border border-border px-3.5 py-2 text-t2 text-muted-foreground"
              >
                取消
              </button>
              <button
                type="button"
                disabled={
                  demoLoading ||
                  demoConfirmText.trim() !== (demoConfirmModal === 'rebalance' ? '執行模擬盤調倉' : '全平模擬盤')
                }
                onClick={handleConfirmDemoAction}
                className="catos-cta-pill rounded-lg px-4 py-2 text-t2 font-semibold disabled:opacity-40"
              >
                確認送出
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 本人核准策略彈窗 */}
      {approveModal && (
        <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="panel w-full max-w-md p-5 space-y-4 border-up/50">
            <h3 className="text-base font-semibold text-foreground">本人確認核准資料夾策略</h3>
            <div className="rounded-lg border border-border bg-background p-3 text-t1 num space-y-1">
              <div>策略：{approveModal.strategy_id}（{approveModal.version}）</div>
              <div>來源雜湊：{verifyMap[approveModal.folder]?.source_sha256 ?? approveModal.source_sha256}</div>
              <div>冷重啟一致性：{verifyMap[approveModal.folder]?.bars_compared ?? 0} 根 0 漂移</div>
            </div>
            <label className="block space-y-1">
              <span className="text-t2 text-muted-foreground">備註（選填）</span>
              <input
                type="text"
                value={approveNote}
                onChange={(e) => setApproveNote(e.target.value)}
                placeholder="例如：核對完回測與重啟一致性"
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-t3 text-foreground"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-t2 text-muted-foreground">
                請由本人輸入 <strong className="text-up">核准策略</strong> 四字確認寫入雜湊鏈
              </span>
              <input
                type="text"
                value={approveConfirm}
                onChange={(e) => setApproveConfirm(e.target.value)}
                placeholder="核准策略"
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-t3 text-foreground"
              />
            </label>
            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setApproveModal(null)}
                className="rounded-lg border border-border px-3.5 py-2 text-t2 text-muted-foreground"
              >
                取消
              </button>
              <button
                type="button"
                disabled={approveConfirm.trim() !== '核准策略'}
                onClick={handleApproveSubmit}
                className="rounded-lg bg-up px-4 py-2 text-t2 font-semibold text-primary-foreground disabled:opacity-40"
              >
                確認核准
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 本人撤銷核准彈窗 */}
      {revokeModal && (
        <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="panel w-full max-w-md p-5 space-y-4 border-down/50">
            <h3 className="text-base font-semibold text-foreground">撤銷策略核准</h3>
            <p className="text-t2 text-muted-foreground">
              請輸入 <strong className="text-down">撤銷核准</strong> 四字以撤銷 {revokeModal.strategy_id}（{revokeModal.approval_id.slice(0, 12)}…）。
            </p>
            <input
              type="text"
              value={revokeConfirm}
              onChange={(e) => setRevokeConfirm(e.target.value)}
              placeholder="撤銷核准"
              className="w-full rounded-lg border border-input bg-background px-3 py-2 text-t3 text-foreground"
            />
            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setRevokeModal(null)}
                className="rounded-lg border border-border px-3.5 py-2 text-t2 text-muted-foreground"
              >
                取消
              </button>
              <button
                type="button"
                disabled={revokeConfirm.trim() !== '撤銷核准'}
                onClick={handleRevokeSubmit}
                className="rounded-lg bg-down px-4 py-2 text-t2 font-semibold text-destructive-foreground disabled:opacity-40"
              >
                確認撤銷
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
