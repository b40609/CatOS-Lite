import React, { useState } from 'react';
import { Pause, Play, XCircle, LogOut, OctagonAlert, ShieldCheck, AlertTriangle } from 'lucide-react';
import type { TradingResponse } from '../api';

interface TradingRiskPageProps {
  data: TradingResponse | null;
  busy: boolean;
  onPause: (paused: boolean) => void;
  onCancelOrders: () => void;
  onExitStrategy: (strategyId: string) => void;
  onFlattenAll: (confirmText: string, reason: string) => Promise<boolean>;
}

const EXIT_OPTIONS: Array<{ id: string; label: string }> = [
  { id: 'carry_3_spot_swap', label: '三幣資金費收租' },
  { id: 'core_tsmom_1d', label: 'BTC 日線 TSMOM' },
  { id: 'donchian_ens_9', label: '九幣 Donchian' },
  { id: 'xsmom_14d_stagger7', label: '十幣 14D 跨截面' },
];

export const TradingRiskPage: React.FC<TradingRiskPageProps> = ({
  data,
  busy,
  onPause,
  onCancelOrders,
  onExitStrategy,
  onFlattenAll,
}) => {
  const [subTab, setSubTab] = useState<'orders' | 'fills' | 'funding' | 'events'>('orders');
  const [exitTarget, setExitTarget] = useState<string>('carry_3_spot_swap');
  const [killModalOpen, setKillModalOpen] = useState(false);
  const [killConfirm, setKillConfirm] = useState('');
  const [killReason, setKillReason] = useState('操作者手動全平演練');

  if (!data) {
    return <div className="panel p-6 text-t3 text-muted-foreground">正在載入實倉與風控紀錄…</div>;
  }

  const handleConfirmKill = async () => {
    const ok = await onFlattenAll(killConfirm, killReason);
    if (ok) {
      setKillModalOpen(false);
      setKillConfirm('');
    }
  };

  return (
    <div className="space-y-4">
      {/* 四鍵嚴格分離風控控制列（Astra Stage 2 第 3 頁規範） */}
      <section className="panel p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck className={`w-4 h-4 ${data.reconcile.reconciled ? 'text-up' : 'text-down'}`} />
            <h2 className="text-t4 font-semibold text-foreground">獨立風控操作（結果以實倉回讀為準）</h2>
          </div>
          <span className="num text-t1 text-muted-foreground">
            最後對帳 {data.reconcile.checked_at_utc.replace('T', ' ').replace('Z', '')} · 數量漂移 {data.reconcile.max_qty_drift}
          </span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3 pt-2 border-t border-border">
          {/* 1. 暫停新增 */}
          <div className="flex flex-col justify-between gap-2">
            <div>
              <div className="text-t2 font-medium text-foreground">1. 暫停新增部位</div>
              <div className="text-t1 text-muted-foreground">保留現有持倉，只放行合法減倉與平倉</div>
            </div>
            <button
              type="button"
              disabled={busy || data.killed}
              onClick={() => onPause(!data.pause_new_entries)}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-border bg-secondary px-3 py-2 text-t2 font-medium text-foreground hover:border-primary/50 disabled:opacity-45"
            >
              {data.pause_new_entries ? <Play className="w-3.5 h-3.5 text-up" /> : <Pause className="w-3.5 h-3.5 text-warn" />}
              {data.pause_new_entries ? '恢復新增部位' : '暫停新增部位'}
            </button>
          </div>

          {/* 2. 撤掛單 */}
          <div className="flex flex-col justify-between gap-2">
            <div>
              <div className="text-t2 font-medium text-foreground">2. 撤銷全部未結掛單</div>
              <div className="text-t1 text-muted-foreground">目前未結掛單 {data.open_orders_count} 筆，不動既有實倉</div>
            </div>
            <button
              type="button"
              disabled={busy}
              onClick={onCancelOrders}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-border bg-secondary px-3 py-2 text-t2 font-medium text-foreground hover:border-primary/50 disabled:opacity-45"
            >
              <XCircle className="w-3.5 h-3.5" />
              撤全部掛單並回讀
            </button>
          </div>

          {/* 3. 單策略退出 */}
          <div className="flex flex-col justify-between gap-2">
            <div>
              <div className="text-t2 font-medium text-foreground">3. 單策略獨立退出</div>
              <div className="text-t1 text-muted-foreground">只平該策略虛擬倉，不誤平其他策略</div>
            </div>
            <div className="flex items-center gap-1.5">
              <select
                value={exitTarget}
                onChange={(e) => setExitTarget(e.target.value)}
                className="min-w-0 flex-1 rounded-lg border border-input bg-background px-2 py-2 text-t2 text-foreground"
              >
                {EXIT_OPTIONS.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.label} {data.strategy_enabled[o.id] ? '' : '(已停)'}
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={busy || data.killed}
                onClick={() => onExitStrategy(exitTarget)}
                className="shrink-0 inline-flex items-center gap-1 rounded-lg border border-warn/45 bg-warn/15 px-3 py-2 text-t2 font-medium text-warn hover:bg-warn/25 disabled:opacity-45"
              >
                <LogOut className="w-3.5 h-3.5" />
                退出
              </button>
            </div>
          </div>

          {/* 4. 全平 Kill */}
          <div className="flex flex-col justify-between gap-2">
            <div>
              <div className="text-t2 font-medium text-down">4. 緊急全平清倉（Kill）</div>
              <div className="text-t1 text-muted-foreground">先平 SWAP、後賣 SPOT，並鎖定帳戶</div>
            </div>
            <button
              type="button"
              disabled={busy || data.killed}
              onClick={() => setKillModalOpen(true)}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-down/50 bg-down/15 px-3 py-2 text-t2 font-semibold text-down hover:bg-down/25 disabled:opacity-45"
            >
              <OctagonAlert className="w-3.5 h-3.5" />
              {data.killed ? '已全平鎖定' : '執行緊急全平'}
            </button>
          </div>
        </div>
      </section>

      {/* 虛擬策略帳本 vs 交易所實倉並列對帳 */}
      <section className="panel p-5 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-t4 font-semibold text-foreground">虛擬策略帳本 vs 交易所實倉對帳</h2>
          <span className="num text-t1 text-muted-foreground">{data.reconcile_rows.length} 個持倉商品</span>
        </div>

        {data.reconcile_rows.length === 0 ? (
          <div className="py-6 text-center text-t2 text-muted-foreground">
            目前完全空倉。請至「總覽與啟停」點擊首次建倉或推進模擬日即可觀察單一寫入者拆帳對帳。
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-t2">
              <thead>
                <tr className="border-b border-border text-t1 text-muted-foreground">
                  <th className="py-2 pr-3 font-medium">商品</th>
                  <th className="py-2 pr-3 font-medium text-right">實倉數量</th>
                  <th className="py-2 pr-3 font-medium text-right">虛擬加總</th>
                  <th className="py-2 pr-3 font-medium text-right">實倉名目 (U)</th>
                  <th className="py-2 pr-3 font-medium text-right">占用保證金</th>
                  <th className="py-2 pr-3 font-medium">虛擬拆帳歸屬</th>
                  <th className="py-2 font-medium text-right">對帳</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {data.reconcile_rows.map((r) => (
                  <tr key={r.inst_id}>
                    <td className="py-2.5 pr-3 font-medium text-foreground whitespace-nowrap">{r.inst_id}</td>
                    <td className="py-2.5 pr-3 num text-right whitespace-nowrap">{r.exchange_qty}</td>
                    <td className="py-2.5 pr-3 num text-right text-muted-foreground whitespace-nowrap">{r.virtual_sum_qty}</td>
                    <td className="py-2.5 pr-3 num text-right whitespace-nowrap">{r.exchange_notional_usdt}</td>
                    <td className="py-2.5 pr-3 num text-right text-muted-foreground whitespace-nowrap">{r.isolated_margin_usdt}</td>
                    <td className="py-2.5 pr-3 text-t1 text-muted-foreground">
                      <div className="flex flex-wrap gap-1.5">
                        {r.virtual_legs.map((l) => (
                          <span key={l.strategy_id} className="rounded bg-secondary px-1.5 py-0.5 num text-foreground/90">
                            {l.label.split(' ')[0]} {Number(l.notional_usdt) >= 0 ? '+' : ''}
                            {l.notional_usdt} U
                          </span>
                        ))}
                      </div>
                    </td>
                    <td className={`py-2.5 text-right whitespace-nowrap font-medium ${r.matched ? 'text-up' : 'text-down'}`}>
                      {r.matched ? '一致' : `漂移 ${r.drift_qty}`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 套利雙腿失衡與跳漲監控 */}
      <section className="panel p-5 space-y-3">
        <h2 className="text-t4 font-semibold text-foreground">套利雙腿平衡與跳漲縮倉監控</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-t2">
            <thead>
              <tr className="border-b border-border text-t1 text-muted-foreground">
                <th className="py-2 pr-3 font-medium">幣種</th>
                <th className="py-2 pr-3 font-medium text-right">現貨名目</th>
                <th className="py-2 pr-3 font-medium text-right">永續空單名目</th>
                <th className="py-2 pr-3 font-medium text-right">雙腿淨差</th>
                <th className="py-2 pr-3 font-medium text-right">空單跳漲進度</th>
                <th className="py-2 font-medium text-right">近 30 日費率</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border num">
              {data.carry_pairs.map((p) => (
                <tr key={p.coin}>
                  <td className="py-2 pr-3 font-sans font-medium text-foreground">{p.coin}</td>
                  <td className="py-2 pr-3 text-right">{p.spot_notional_usdt} U</td>
                  <td className="py-2 pr-3 text-right">{p.swap_notional_usdt} U</td>
                  <td className={`py-2 pr-3 text-right ${p.hedged ? 'text-up' : 'text-down'}`}>
                    {p.imbalance_usdt} U
                  </td>
                  <td className="py-2 pr-3 text-right text-muted-foreground">
                    {p.short_jump_pct}% / 觸發 +{p.reduce_trigger_pct}%
                  </td>
                  <td className={`py-2 text-right ${Number(p.funding_30d_pct) >= 0 ? 'text-up' : 'text-down'}`}>
                    {p.funding_30d_pct}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* 委託 / 成交 / 資金費 / 審計事件分頁 */}
      <section className="panel p-5 space-y-3">
        <div className="flex flex-wrap items-center gap-2 border-b border-border pb-3">
          {(
            [
              ['orders', `委託紀錄 (${data.orders.length})`],
              ['fills', `虛擬成交拆帳 (${data.fills.length})`],
              ['funding', `資金費流水 (${data.fundings.length})`],
              ['events', `風控事件 (${data.events.length})`],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              onClick={() => setSubTab(k)}
              className={`rounded-full px-3 py-1 text-t2 font-medium transition ${
                subTab === k
                  ? 'bg-primary/15 text-primary'
                  : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="overflow-x-auto max-h-72">
          {subTab === 'orders' && (
            <table className="w-full text-left border-collapse text-t2">
              <thead>
                <tr className="border-b border-border text-t1 text-muted-foreground">
                  <th className="py-1.5 pr-3">商品</th>
                  <th className="py-1.5 pr-3">方向</th>
                  <th className="py-1.5 pr-3 text-right">成交量</th>
                  <th className="py-1.5 pr-3 text-right">均價</th>
                  <th className="py-1.5 pr-3 text-right">手續費</th>
                  <th className="py-1.5 pr-3">標籤</th>
                  <th className="py-1.5">原因</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border num">
                {data.orders.map((o) => (
                  <tr key={o.cl_ord_id}>
                    <td className="py-1.5 pr-3 font-sans text-foreground whitespace-nowrap">{o.inst_id}</td>
                    <td className={`py-1.5 pr-3 font-sans ${o.side === 'buy' ? 'text-up' : 'text-down'}`}>
                      {o.side === 'buy' ? '買入' : '賣出'}{o.reduce_only ? ' (只減倉)' : ''}
                    </td>
                    <td className="py-1.5 pr-3 text-right">{Number(o.filled_qty).toFixed(5)}</td>
                    <td className="py-1.5 pr-3 text-right">{o.avg_px}</td>
                    <td className="py-1.5 pr-3 text-right text-muted-foreground">{o.fee_usdt}</td>
                    <td className="py-1.5 pr-3 text-t1 text-muted-foreground">{o.tag}</td>
                    <td className="py-1.5 font-sans text-t1 text-muted-foreground">{o.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          {subTab === 'fills' && (
            <table className="w-full text-left border-collapse text-t2">
              <thead>
                <tr className="border-b border-border text-t1 text-muted-foreground">
                  <th className="py-1.5 pr-3">策略</th>
                  <th className="py-1.5 pr-3">商品</th>
                  <th className="py-1.5 pr-3">方向</th>
                  <th className="py-1.5 pr-3 text-right">分攤量</th>
                  <th className="py-1.5 pr-3 text-right">價格</th>
                  <th className="py-1.5 text-right">分攤手續費 (U)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border num">
                {data.fills.map((f) => (
                  <tr key={f.fill_id}>
                    <td className="py-1.5 pr-3 font-sans text-foreground whitespace-nowrap">{f.strategy_id}</td>
                    <td className="py-1.5 pr-3 font-sans whitespace-nowrap">{f.inst_id}</td>
                    <td className={`py-1.5 pr-3 font-sans ${f.side === 'buy' ? 'text-up' : 'text-down'}`}>
                      {f.side === 'buy' ? '買' : '賣'}
                    </td>
                    <td className="py-1.5 pr-3 text-right">{Number(f.qty).toFixed(5)}</td>
                    <td className="py-1.5 pr-3 text-right">{f.price}</td>
                    <td className="py-1.5 text-right text-muted-foreground">{f.fee_usdt}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          {subTab === 'funding' && (
            <table className="w-full text-left border-collapse text-t2">
              <thead>
                <tr className="border-b border-border text-t1 text-muted-foreground">
                  <th className="py-1.5 pr-3">日期</th>
                  <th className="py-1.5 pr-3">策略</th>
                  <th className="py-1.5 pr-3">合約</th>
                  <th className="py-1.5 pr-3 text-right">日費率</th>
                  <th className="py-1.5 text-right">分攤資金費 (U)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border num">
                {data.fundings.map((f) => (
                  <tr key={f.event_id}>
                    <td className="py-1.5 pr-3">{f.as_of_date}</td>
                    <td className="py-1.5 pr-3 font-sans">{f.strategy_id}</td>
                    <td className="py-1.5 pr-3 font-sans">{f.inst_id}</td>
                    <td className="py-1.5 pr-3 text-right text-muted-foreground">{f.rate}</td>
                    <td className={`py-1.5 text-right ${Number(f.amount_usdt) >= 0 ? 'text-up' : 'text-down'}`}>
                      {Number(f.amount_usdt) >= 0 ? '+' : ''}{f.amount_usdt}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          {subTab === 'events' && (
            <div className="divide-y divide-border">
              {data.events.map((ev) => (
                <div key={ev.id} className="py-2 flex items-center justify-between gap-3 text-t2">
                  <div className="flex items-center gap-2 min-w-0">
                    <span
                      className={`w-2 h-2 rounded-full shrink-0 ${
                        ev.level === 'error' ? 'bg-down' : ev.level === 'warn' ? 'bg-warn' : 'bg-up'
                      }`}
                    />
                    <span className="text-foreground truncate">{ev.title}</span>
                  </div>
                  <span className="num text-t1 text-muted-foreground shrink-0">{ev.ts_utc}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* 緊急全平確認彈窗（點暗幕不可關閉、須手動輸入「全平清倉」） */}
      {killModalOpen && (
        <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="panel w-full max-w-md p-5 space-y-4 border-down/50">
            <div className="flex items-start gap-2.5">
              <AlertTriangle className="w-5 h-5 text-down shrink-0 mt-0.5" />
              <div className="space-y-1">
                <h3 className="text-base font-semibold text-foreground">確認執行緊急全平清倉</h3>
                <p className="text-t2 text-muted-foreground">
                  此操作會先市價平掉全部 SWAP 合約、再賣出全部現貨並鎖定本 CatOS-Lite 帳戶（選配之獨立備用金與外部其他帳戶均不受影響）。
                </p>
              </div>
            </div>

            <label className="block space-y-1">
              <span className="text-t2 text-muted-foreground">操作原因</span>
              <input
                type="text"
                value={killReason}
                onChange={(e) => setKillReason(e.target.value)}
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-t3 text-foreground"
              />
            </label>

            <label className="block space-y-1">
              <span className="text-t2 text-muted-foreground">
                請輸入 <strong className="text-down">全平清倉</strong> 四字以解鎖確認按鈕
              </span>
              <input
                type="text"
                value={killConfirm}
                onChange={(e) => setKillConfirm(e.target.value)}
                placeholder="全平清倉"
                className="w-full rounded-lg border border-input bg-background px-3 py-2 text-t3 text-foreground"
              />
            </label>

            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => {
                  setKillModalOpen(false);
                  setKillConfirm('');
                }}
                className="rounded-lg border border-border px-3.5 py-2 text-t2 text-muted-foreground hover:text-foreground"
              >
                返回不執行
              </button>
              <button
                type="button"
                disabled={busy || killConfirm.trim() !== '全平清倉'}
                onClick={handleConfirmKill}
                className="rounded-lg bg-down px-4 py-2 text-t2 font-semibold text-destructive-foreground disabled:opacity-40"
              >
                確認全平清倉
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
