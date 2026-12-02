import React from 'react';
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { Pause, Play, RotateCcw, FastForward, ShieldCheck, AlertTriangle } from 'lucide-react';
import type { OverviewResponse } from '../api';

interface OverviewPageProps {
  data: OverviewResponse | null;
  busy: boolean;
  onStep: (days: number) => void;
  onTogglePause: (paused: boolean) => void;
  onReset: () => void;
  onNavigate: (tab: 'overview' | 'strategies' | 'trading' | 'backtest' | 'extensions') => void;
}

function pnlTone(raw: string): string {
  const n = Number(raw);
  if (n > 0) return 'text-up';
  if (n < 0) return 'text-down';
  return 'text-muted-foreground';
}

function signed(raw: string, suffix = ''): string {
  const n = Number(raw);
  if (!Number.isFinite(n)) return `${raw}${suffix}`;
  return `${n > 0 ? '+' : ''}${raw}${suffix}`;
}

export const OverviewPage: React.FC<OverviewPageProps> = ({
  data,
  busy,
  onStep,
  onTogglePause,
  onReset,
  onNavigate,
}) => {
  if (!data) {
    return (
      <div className="panel p-6 text-t3 text-muted-foreground">
        正在載入 CatOS Lite 帳戶快照…
      </div>
    );
  }

  const { account, pools, reconcile, strategies, equity_curve, recent_events } = data;
  const totalEq = Number(account.total_equity_usdt) || 1000;
  const carryPct = Math.max(0, Math.min(100, (Number(pools.carry_equity_usdt) / totalEq) * 100));
  const dirPct = Math.max(0, Math.min(100, (Number(pools.directional_equity_usdt) / totalEq) * 100));
  const resPct = Math.max(0, 100 - carryPct - dirPct);

  const dayLossPct = Math.max(0, -Number(account.day_pnl_pct));
  const hardLimit = Number(account.hard_daily_loss_pct) || 10;
  const softLimit = Number(account.soft_daily_loss_pct) || 5;
  const lossGaugePct = Math.min(100, (dayLossPct / hardLimit) * 100);

  return (
    <div className="space-y-4">
      {/* 免金鑰首啟操作條（僅在尚未建倉或已全平時提示） */}
      {data.step_count === 0 && !account.killed && (
        <section className="panel p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <h2 className="text-t4 font-semibold text-foreground">
              免金鑰 1,000 U Paper 已就緒，隨時可一鍵演練
            </h2>
            <p className="text-t2 text-muted-foreground">
              目前零私人 API 請求。點擊右側「開始首次建倉」，即以 {data.data_source_label} 執行 400 U 逐倉套利＋450 U 方向三核＋150 U 鎖定備用金。
            </p>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => onStep(1)}
            className="catos-cta-pill shrink-0 inline-flex items-center justify-center gap-2 rounded-full px-4 py-2 text-t3 font-semibold transition disabled:opacity-50"
          >
            <Play className="w-3.5 h-3.5" />
            開始首次建倉
          </button>
        </section>
      )}

      {account.killed && (
        <section className="panel p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-down/40">
          <div className="flex items-start gap-2.5 min-w-0">
            <AlertTriangle className="w-4 h-4 text-down shrink-0 mt-0.5" />
            <div className="space-y-0.5">
              <div className="text-t3 font-semibold text-down">帳戶處於全平鎖定狀態</div>
              <p className="text-t2 text-muted-foreground">
                所有合約與現貨部位均已清零，150 U 備用金未動用。Paper 體驗可點擊右側重置帳戶重新演練。
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={onReset}
            className="shrink-0 inline-flex items-center justify-center gap-1.5 rounded-lg border border-border bg-secondary px-3.5 py-2 text-t2 font-medium text-foreground hover:border-primary/50 disabled:opacity-50"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            重置 1,000 U Paper
          </button>
        </section>
      )}

      {/* 核心帳戶資產與三池隔離 */}
      <section className="panel p-5 space-y-5">
        <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2 text-t2 text-muted-foreground">
              <span>帳戶總權益（OKX 單帳戶 acctLv={account.acct_lv} · {account.td_mode} 逐倉）</span>
              <span className="text-border">·</span>
              <span className="num">模擬日 {data.as_of_utc}</span>
            </div>
            <div className="flex flex-wrap items-baseline gap-3">
              <span className="num text-3xl font-semibold tracking-tight text-foreground">
                {account.total_equity_usdt}
              </span>
              <span className="text-t3 text-muted-foreground">USDT</span>
              <span className={`num text-t4 font-medium ${pnlTone(account.total_pnl_usdt)}`}>
                {signed(account.total_pnl_usdt)} U（{signed(account.total_pnl_pct, '%')}）
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busy || account.killed || !data.can_step_forward}
              onClick={() => onStep(1)}
              className="catos-cta-pill inline-flex items-center gap-1.5 rounded-full px-3.5 py-2 text-t2 font-semibold disabled:opacity-45"
            >
              <Play className="w-3.5 h-3.5" />
              {data.step_count === 0 ? '首次建倉' : '推進 +1 日'}
            </button>
            <button
              type="button"
              disabled={busy || account.killed || !data.can_step_forward}
              onClick={() => onStep(5)}
              className="inline-flex items-center gap-1.5 rounded-full border border-border bg-secondary px-3 py-2 text-t2 font-medium text-foreground hover:border-primary/45 disabled:opacity-45"
            >
              <FastForward className="w-3.5 h-3.5" />
              推進 +5 日
            </button>
            <button
              type="button"
              disabled={busy || account.killed}
              onClick={() => onTogglePause(!account.pause_new_entries)}
              className="inline-flex items-center gap-1.5 rounded-full border border-border bg-secondary px-3 py-2 text-t2 font-medium text-foreground hover:border-primary/45 disabled:opacity-45"
            >
              {account.pause_new_entries ? <Play className="w-3.5 h-3.5 text-up" /> : <Pause className="w-3.5 h-3.5 text-warn" />}
              {account.pause_new_entries ? '恢復新增部位' : '暫停新增部位'}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={onReset}
              className="inline-flex items-center gap-1.5 rounded-full border border-border px-3 py-2 text-t2 text-muted-foreground hover:text-foreground hover:border-border disabled:opacity-45"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              重置
            </button>
          </div>
        </div>

        {/* 三池資金配額條（無嵌套方盒，純比例尺與三欄對齊） */}
        <div className="space-y-2.5 pt-3 border-t border-border">
          <div className="flex items-center justify-between text-t2">
            <span className="text-muted-foreground">三池物理／邏輯隔離（備用金嚴禁自動挪用）</span>
            <span className="num text-muted-foreground">
              合約槓桿 {account.contract_leverage}x · 方向倍率 {account.directional_multiplier}x
            </span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-secondary flex">
            <div style={{ width: `${carryPct}%` }} className="bg-warn h-full" />
            <div style={{ width: `${dirPct}%` }} className="bg-primary h-full" />
            <div style={{ width: `${resPct}%` }} className="bg-muted-foreground/45 h-full" />
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 pt-1">
            <div className="space-y-0.5">
              <div className="flex items-center gap-2 text-t2 text-muted-foreground">
                <span className="w-2 h-2 rounded-full bg-warn shrink-0" />
                <span>套利收租池（預算 {pools.carry_budget_usdt} U）</span>
              </div>
              <div className="num text-base font-semibold text-foreground">{pools.carry_equity_usdt} U</div>
              <div className="num text-t1 text-muted-foreground">
                現貨 {pools.carry_spot_value_usdt} · 逐倉保 {pools.carry_swap_margin_usdt} · 緩衝 {pools.carry_free_cash_usdt}
              </div>
            </div>
            <div className="space-y-0.5">
              <div className="flex items-center gap-2 text-t2 text-muted-foreground">
                <span className="w-2 h-2 rounded-full bg-primary shrink-0" />
                <span>方向三核池（預算 {pools.directional_budget_usdt} U）</span>
              </div>
              <div className="num text-base font-semibold text-foreground">{pools.directional_equity_usdt} U</div>
              <div className="num text-t1 text-muted-foreground">
                逐倉保 {pools.directional_swap_margin_usdt} · 可用現金 {pools.directional_free_cash_usdt}
              </div>
            </div>
            <div className="space-y-0.5">
              <div className="flex items-center gap-2 text-t2 text-muted-foreground">
                <span className="w-2 h-2 rounded-full bg-muted-foreground shrink-0" />
                <span>帳戶備用金（預算 {pools.reserve_budget_usdt} U）</span>
              </div>
              <div className="num text-base font-semibold text-foreground">{pools.reserve_cash_usdt} U</div>
              <div className="text-t1 text-muted-foreground">
                已鎖定隔離，0 自動挪用
              </div>
            </div>
          </div>
        </div>

        {/* 日損安全墊與對帳狀態條 */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3 border-t border-border">
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-t2">
              <span className="text-muted-foreground">台北日損安全墊（Soft -{softLimit}% / Hard -{hardLimit}%）</span>
              <span className={`num font-medium ${pnlTone(account.day_pnl_usdt)}`}>
                今日 {signed(account.day_pnl_usdt)} U（{signed(account.day_pnl_pct, '%')}）
              </span>
            </div>
            <div className="relative h-1.5 w-full rounded-full bg-secondary overflow-hidden">
              <div
                style={{ width: `${lossGaugePct}%` }}
                className={`h-full ${dayLossPct >= softLimit ? 'bg-down' : 'bg-up'}`}
              />
              <div
                style={{ left: `${(softLimit / hardLimit) * 100}%` }}
                className="absolute top-0 bottom-0 w-px bg-warn/80"
              />
            </div>
          </div>

          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 min-w-0">
              <ShieldCheck className={`w-4 h-4 shrink-0 ${reconcile.reconciled ? 'text-up' : 'text-down'}`} />
              <div className="min-w-0">
                <div className="text-t2 font-medium text-foreground">
                  {reconcile.reconciled ? '虛擬帳本與實倉完全一致' : '待對帳（已阻擋新增風險）'}
                </div>
                <div className="num text-t1 text-muted-foreground truncate">
                  數量漂移 {reconcile.max_qty_drift} · 費用漂移 {reconcile.fee_drift_usdt} U
                </div>
              </div>
            </div>
            <button
              type="button"
              onClick={() => onNavigate('trading')}
              className="shrink-0 text-t2 text-primary hover:underline"
            >
              看實倉對帳
            </button>
          </div>
        </div>
      </section>

      {/* 權益曲線 ＋ 四策略即時狀態 */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <section className="panel p-5 xl:col-span-7 flex flex-col">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-t4 font-semibold text-foreground">Paper 帳戶淨值走勢</h2>
            <span className="num text-t1 text-muted-foreground">已推進 {data.step_count} 個交易日</span>
          </div>
          <div className="h-56 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={equity_curve} margin={{ top: 6, right: 8, left: -12, bottom: 0 }}>
                <defs>
                  <linearGradient id="liteEqGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#f08a3e" stopOpacity={0.32} />
                    <stop offset="95%" stopColor="#f08a3e" stopOpacity={0.0} />
                  </linearGradient>
                </defs>
                <CartesianGrid stroke="rgba(255,255,255,0.06)" vertical={false} />
                <XAxis dataKey="as_of_date" stroke="#8a8d96" fontSize={11} tickLine={false} axisLine={false} />
                <YAxis
                  stroke="#8a8d96"
                  fontSize={11}
                  tickLine={false}
                  axisLine={false}
                  domain={['auto', 'auto']}
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#16161b',
                    border: '1px solid rgba(255,255,255,0.12)',
                    borderRadius: '10px',
                    fontSize: '12px',
                  }}
                />
                <Area
                  type="monotone"
                  dataKey="total_equity"
                  name="總淨值 (U)"
                  stroke="#f08a3e"
                  strokeWidth={2}
                  fill="url(#liteEqGrad)"
                  isAnimationActive={false}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </section>

        <section className="panel p-5 xl:col-span-5 flex flex-col">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-t4 font-semibold text-foreground">四大策略即時狀態</h2>
            <button
              type="button"
              onClick={() => onNavigate('strategies')}
              className="text-t2 text-primary hover:underline"
            >
              調整配置
            </button>
          </div>
          <div className="divide-y divide-border flex-1">
            {strategies.map((s) => (
              <div key={s.strategy_id} className="py-2.5 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span
                      className={`w-2 h-2 rounded-full shrink-0 ${s.enabled ? 'bg-up' : 'bg-muted-foreground/40'}`}
                    />
                    <span className="text-t3 font-medium text-foreground truncate">{s.label}</span>
                  </div>
                  <div className="num text-t1 text-muted-foreground mt-0.5">
                    {s.pool} · {s.open_legs} 腿 · 名目 {s.gross_notional_usdt} U · 資金費 {signed(s.funding_pnl_usdt)} U
                  </div>
                </div>
                <div className={`num text-t3 font-semibold shrink-0 ${pnlTone(s.net_pnl_usdt)}`}>
                  {signed(s.net_pnl_usdt)} U
                </div>
              </div>
            ))}
          </div>
        </section>
      </div>

      {/* 近期審計事件 */}
      <section className="panel p-5">
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-t4 font-semibold text-foreground">最近對帳與風控紀錄</h2>
          <span className="text-t1 text-muted-foreground">{data.data_source_label}</span>
        </div>
        <div className="divide-y divide-border">
          {recent_events.slice(0, 6).map((ev) => (
            <div key={ev.id} className="py-2 flex items-center justify-between gap-3 text-t2">
              <div className="flex items-center gap-2.5 min-w-0">
                <span
                  className={`w-2 h-2 rounded-full shrink-0 ${
                    ev.level === 'error' ? 'bg-down' : ev.level === 'warn' ? 'bg-warn' : 'bg-up'
                  }`}
                />
                <span className="text-foreground truncate">{ev.title}</span>
              </div>
              <span className="num text-t1 text-muted-foreground shrink-0">{ev.ts_utc.replace('T', ' ').replace('Z', '')}</span>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
};
