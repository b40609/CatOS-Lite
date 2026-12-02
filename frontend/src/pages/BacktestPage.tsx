import React, { useState } from 'react';
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { Play, SlidersHorizontal, Lock } from 'lucide-react';
import { liteApi, type BacktestResponse } from '../api';

interface BacktestPageProps {
  onError: (msg: string) => void;
}

const STRATEGIES = [
  { id: 'carry_3_spot_swap', label: '三幣資金費收租 (BTC/DOGE/LINK)' },
  { id: 'core_tsmom_1d', label: 'BTC 日線多尺度動能 (TSMOM)' },
  { id: 'donchian_ens_9', label: '九幣日線唐奇安集成 (Donchian)' },
  { id: 'xsmom_14d_stagger7', label: '十幣 14D 七相位跨截面動能' },
];

export const BacktestPage: React.FC<BacktestPageProps> = ({ onError }) => {
  const [tab, setTab] = useState<'fixed' | 'optimize'>('fixed');
  const [strategyId, setStrategyId] = useState('core_tsmom_1d');
  const [capital, setCapital] = useState('1000');
  const [multiplier, setMultiplier] = useState('3.00');
  const [lookbackDays, setLookbackDays] = useState(365);
  const [feeBps, setFeeBps] = useState('5');
  const [topK, setTopK] = useState(2);
  const [targetVol, setTargetVol] = useState('25');
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<BacktestResponse | null>(null);

  const handleRun = async () => {
    setRunning(true);
    try {
      const res = await liteApi.runBacktest({
        strategy_id: strategyId,
        initial_capital_usdt: capital,
        multiplier,
        lookback_days: lookbackDays,
        fee_bps: feeBps,
        top_k: topK,
        target_ann_vol_pct: targetVol,
      });
      setResult(res);
    } catch (e) {
      onError(e instanceof Error ? e.message : '回測執行失敗');
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="space-y-4">
      {/* 兩頁籤切換（固定參數回測先交付；參數優化清楚呈現第二刀排程與停用原因） */}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setTab('fixed')}
          className={`inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-t2 font-medium transition ${
            tab === 'fixed'
              ? 'bg-primary/15 text-primary'
              : 'border border-border text-muted-foreground hover:text-foreground'
          }`}
        >
          <Play className="w-3.5 h-3.5" />
          固定參數回測（純 Decimal 引擎）
        </button>
        <button
          type="button"
          onClick={() => setTab('optimize')}
          className={`inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-t2 font-medium transition ${
            tab === 'optimize'
              ? 'bg-primary/15 text-primary'
              : 'border border-border text-muted-foreground hover:text-foreground'
          }`}
        >
          <SlidersHorizontal className="w-3.5 h-3.5" />
          參數優化與高原檢驗（第二刀）
        </button>
      </div>

      {tab === 'fixed' ? (
        <>
          <section className="panel p-5 space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <h2 className="text-t4 font-semibold text-foreground">固定參數歷史回測（共用實盤引擎與成本口徑）</h2>
              <button
                type="button"
                disabled={running}
                onClick={handleRun}
                className="catos-cta-pill shrink-0 inline-flex items-center justify-center gap-1.5 rounded-full px-4 py-2 text-t2 font-semibold disabled:opacity-45"
              >
                <Play className="w-3.5 h-3.5" />
                {running ? '計算中…' : '執行純 Decimal 回測'}
              </button>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 pt-2 border-t border-border">
              <label className="space-y-1">
                <span className="text-t1 text-muted-foreground block">策略模組</span>
                <select
                  value={strategyId}
                  onChange={(e) => setStrategyId(e.target.value)}
                  className="w-full rounded-lg border border-input bg-background px-2.5 py-2 text-t3 text-foreground"
                >
                  {STRATEGIES.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1">
                <span className="text-t1 text-muted-foreground block">起始本金 (USDT)</span>
                <input
                  type="number"
                  min={100}
                  step={100}
                  value={capital}
                  onChange={(e) => setCapital(e.target.value)}
                  className="num w-full rounded-lg border border-input bg-background px-2.5 py-2 text-t3 text-foreground"
                />
              </label>

              <label className="space-y-1">
                <span className="text-t1 text-muted-foreground block">回測天數（70% 樣本內 / 30% 樣本外）</span>
                <select
                  value={lookbackDays}
                  onChange={(e) => setLookbackDays(Number(e.target.value))}
                  className="num w-full rounded-lg border border-input bg-background px-2.5 py-2 text-t3 text-foreground"
                >
                  <option value={90}>最近 90 天</option>
                  <option value={180}>最近 180 天</option>
                  <option value={365}>最近 1 年（365 天）</option>
                  <option value={730}>最近 2 年（730 天）</option>
                  <option value={1200}>最長可用區間（最多 1,200 天）</option>
                </select>
              </label>

              <label className="space-y-1">
                <span className="text-t1 text-muted-foreground block">方向倍率（0.10x – 5.00x；推薦 3.00x）</span>
                <input
                  type="number"
                  min={0.1}
                  max={5}
                  step={0.1}
                  value={multiplier}
                  onChange={(e) => setMultiplier(e.target.value)}
                  className="num w-full rounded-lg border border-input bg-background px-2.5 py-2 text-t3 text-foreground"
                />
              </label>

              <label className="space-y-1">
                <span className="text-t1 text-muted-foreground block">合約單邊手續費 (bps)</span>
                <input
                  type="number"
                  min={0}
                  max={20}
                  step={1}
                  value={feeBps}
                  onChange={(e) => setFeeBps(e.target.value)}
                  className="num w-full rounded-lg border border-input bg-background px-2.5 py-2 text-t3 text-foreground"
                />
              </label>

              {strategyId === 'xsmom_14d_stagger7' ? (
                <label className="space-y-1">
                  <span className="text-t1 text-muted-foreground block">多空各取 Top / Bot K 檔</span>
                  <input
                    type="number"
                    min={1}
                    max={4}
                    step={1}
                    value={topK}
                    onChange={(e) => setTopK(Number(e.target.value))}
                    className="num w-full rounded-lg border border-input bg-background px-2.5 py-2 text-t3 text-foreground"
                  />
                </label>
              ) : (
                <label className="space-y-1">
                  <span className="text-t1 text-muted-foreground block">波動目標年化 (%)</span>
                  <input
                    type="number"
                    min={5}
                    max={60}
                    step={5}
                    value={targetVol}
                    onChange={(e) => setTargetVol(e.target.value)}
                    className="num w-full rounded-lg border border-input bg-background px-2.5 py-2 text-t3 text-foreground"
                  />
                </label>
              )}
            </div>
          </section>

          {result ? (
            <section className="panel p-5 space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-t4 font-semibold text-foreground">{result.strategy_label}</h3>
                  <div className="num text-t1 text-muted-foreground">
                    {result.period} · {result.data_source_label}
                  </div>
                </div>
                <span className="num text-t2 text-muted-foreground">
                  交易次數 {result.metrics.trades_count} · 手續費 {result.metrics.total_fees_usdt} U · 資金費 {result.metrics.total_funding_usdt} U
                </span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-4 pt-3 border-t border-border">
                <div>
                  <div className="text-t1 text-muted-foreground">期末淨值</div>
                  <div className="num text-base font-semibold text-foreground">{result.metrics.final_equity_usdt} U</div>
                </div>
                <div>
                  <div className="text-t1 text-muted-foreground">總報酬</div>
                  <div className={`num text-base font-semibold ${Number(result.metrics.total_return_pct) >= 0 ? 'text-up' : 'text-down'}`}>
                    {Number(result.metrics.total_return_pct) >= 0 ? '+' : ''}{result.metrics.total_return_pct}%
                  </div>
                </div>
                <div>
                  <div className="text-t1 text-muted-foreground">年化 CAGR</div>
                  <div className="num text-base font-semibold text-foreground">{result.metrics.cagr_pct}%</div>
                </div>
                <div>
                  <div className="text-t1 text-muted-foreground">最大回撤 MDD</div>
                  <div className="num text-base font-semibold text-down">-{result.metrics.max_drawdown_pct}%</div>
                </div>
                <div>
                  <div className="text-t1 text-muted-foreground">Sharpe / 勝日率</div>
                  <div className="num text-base font-semibold text-primary">
                    {result.metrics.sharpe} / {result.metrics.win_day_rate_pct}%
                  </div>
                </div>
                <div>
                  <div className="text-t1 text-muted-foreground">樣本內 / 樣本外</div>
                  <div className="num text-t3 font-semibold text-foreground">
                    {result.metrics.in_sample_return_pct}% / {result.metrics.out_of_sample_return_pct}%
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 pt-3 border-t border-border">
                <div>
                  <div className="text-t2 text-muted-foreground mb-2">淨值曲線 (USDT)</div>
                  <div className="h-56 w-full">
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={result.curve} margin={{ top: 6, right: 8, left: -10, bottom: 0 }}>
                        <CartesianGrid stroke="rgba(255,255,255,0.06)" vertical={false} />
                        <XAxis dataKey="date" stroke="#8a8d96" fontSize={11} tickLine={false} axisLine={false} />
                        <YAxis stroke="#8a8d96" fontSize={11} tickLine={false} axisLine={false} domain={['auto', 'auto']} />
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
                          dataKey="equity"
                          name="淨值 (U)"
                          stroke="#24c078"
                          fill="#24c078"
                          fillOpacity={0.14}
                          strokeWidth={2}
                          isAnimationActive={false}
                        />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                <div>
                  <div className="text-t2 text-muted-foreground mb-2">水下回撤 (%)</div>
                  <div className="h-56 w-full">
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={result.curve} margin={{ top: 6, right: 8, left: -10, bottom: 0 }}>
                        <CartesianGrid stroke="rgba(255,255,255,0.06)" vertical={false} />
                        <XAxis dataKey="date" stroke="#8a8d96" fontSize={11} tickLine={false} axisLine={false} />
                        <YAxis stroke="#8a8d96" fontSize={11} tickLine={false} axisLine={false} />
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
                          dataKey="drawdown_pct"
                          name="回撤 (%)"
                          stroke="#ef4a5c"
                          fill="#ef4a5c"
                          fillOpacity={0.18}
                          strokeWidth={2}
                          isAnimationActive={false}
                        />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              </div>
            </section>
          ) : (
            <section className="panel p-8 text-center text-t3 text-muted-foreground">
              選擇策略與參數後點擊上方「執行純 Decimal 回測」，即刻以本機真實 OKX 歷史資料（或免下載樣本）重跑並檢視樣本內／外績效。
            </section>
          )}
        </>
      ) : (
        <section className="panel p-5 space-y-3">
          <div className="flex items-center gap-2 text-warn">
            <Lock className="w-4 h-4 shrink-0" />
            <h2 className="text-t4 font-semibold">參數優化與鄰近高原檢驗（停用中 · 排定於 Phase 1 第二刀）</h2>
          </div>
          <p className="text-t2 text-muted-foreground">
            依跨家盲審裁決，第一刀先交付「固定參數純 Decimal 回測」確保成本與實盤同源；參數優化涉及背景格點／樣本外時間切分與 3×3 鄰近參數高原檢查（防過擬合尖峰），將於第二刀接通後端背景作業佇列後開放。
          </p>
          <ul className="space-y-1.5 pt-2 border-t border-border text-t2 text-foreground/90">
            <li>• 強制執行時間切分：前段訓練、後段未見樣本外（Out-of-Sample）同時達標才標記合格。</li>
            <li>• 強制輸出 3×3 鄰近參數高原均值，過濾僅在單一點位表現佳的假贏家（如 Dual Thrust 尖峰案例）。</li>
            <li>• 優化結果只建立「待套用配置草稿」，絕不繞過風控壓測與使用者確認直接送單。</li>
          </ul>
        </section>
      )}
    </div>
  );
};
