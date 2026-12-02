import React, { useEffect, useState } from 'react';
import { AlertTriangle, CheckCircle2, ShieldAlert, Save } from 'lucide-react';
import {
  liteApi,
  type ConfigPreviewResponse,
  type LitePortfolioConfig,
  type StrategiesResponse,
} from '../api';

interface StrategiesPageProps {
  data: StrategiesResponse | null;
  onApplied: (msg: string) => void;
  onError: (msg: string) => void;
}

export const StrategiesPage: React.FC<StrategiesPageProps> = ({ data, onApplied, onError }) => {
  const [draft, setDraft] = useState<LitePortfolioConfig | null>(null);
  const [preview, setPreview] = useState<ConfigPreviewResponse | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (data) {
      setDraft(data.config);
      setPreview(data.preview);
    }
  }, [data]);

  const runPreview = async (next: LitePortfolioConfig) => {
    setDraft(next);
    setPreviewing(true);
    try {
      const res = await liteApi.previewConfig({
        total_capital_usdt: next.total_capital_usdt,
        carry_budget_usdt: next.carry_budget_usdt,
        directional_budget_usdt: next.directional_budget_usdt,
        reserve_budget_usdt: next.reserve_budget_usdt,
        carry_jump_reduce_pct: next.carry_jump_reduce_pct,
        contract_leverage: next.contract_leverage,
        directional_multiplier: next.directional_multiplier,
        pause_new_entries: next.pause_new_entries,
        directional_weights: next.directional_weights,
        strategy_enabled: next.strategy_enabled,
      });
      setPreview(res);
    } catch (e) {
      onError(e instanceof Error ? e.message : '試算失敗');
    } finally {
      setPreviewing(false);
    }
  };

  const handleSave = async () => {
    if (!draft) return;
    setSaving(true);
    try {
      const res = await liteApi.applyConfig({
        total_capital_usdt: draft.total_capital_usdt,
        carry_budget_usdt: draft.carry_budget_usdt,
        directional_budget_usdt: draft.directional_budget_usdt,
        reserve_budget_usdt: draft.reserve_budget_usdt,
        carry_jump_reduce_pct: draft.carry_jump_reduce_pct,
        contract_leverage: draft.contract_leverage,
        directional_multiplier: draft.directional_multiplier,
        pause_new_entries: draft.pause_new_entries,
        directional_weights: draft.directional_weights,
        strategy_enabled: draft.strategy_enabled,
      });
      setPreview(res);
      onApplied('已儲存配置並通過全部硬風控與壓測檢查');
    } catch (e) {
      onError(e instanceof Error ? e.message : '配置未通過風控檢查');
    } finally {
      setSaving(false);
    }
  };

  if (!data || !draft || !preview) {
    return <div className="panel p-6 text-t3 text-muted-foreground">正在載入策略與壓測引擎…</div>;
  }

  const multNum = Number(draft.directional_multiplier);
  const isRedZone = multNum >= 1.5;

  return (
    <div className="space-y-4">
      {/* 策略歷史表現卡片（誠實標註期間、本金、成本、MDD、樣本外與資料來源） */}
      <section className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-t4 font-semibold text-foreground">四大實證策略歷史表現</h2>
          <span className="text-t1 text-muted-foreground">
            以下為 5 年 OKX 真實歷史數據回測紀錄，過去表現不保證未來收益
          </span>
        </div>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3.5">
          {data.history_cards.map((card) => {
            const enabled = Boolean(draft.strategy_enabled[card.strategy_id]);
            return (
              <article key={card.strategy_id} className="panel p-4 flex flex-col justify-between gap-3">
                <div className="space-y-2">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <h3 className="text-t4 font-semibold text-foreground">{card.title}</h3>
                      <div className="text-t1 text-muted-foreground mt-0.5">
                        {card.pool} · 執行模式 {card.exec_mode}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() =>
                        runPreview({
                          ...draft,
                          strategy_enabled: {
                            ...draft.strategy_enabled,
                            [card.strategy_id]: !enabled,
                          },
                        })
                      }
                      className={`shrink-0 rounded-full px-3 py-1 text-t1 font-medium border transition ${
                        enabled
                          ? 'border-up/40 bg-up/15 text-up'
                          : 'border-border bg-secondary text-muted-foreground'
                      }`}
                    >
                      {enabled ? '已啟用' : '已停用'}
                    </button>
                  </div>

                  <div className="grid grid-cols-3 gap-2 pt-2 border-t border-border">
                    <div>
                      <div className="text-t1 text-muted-foreground">4 年總報酬</div>
                      <div className="num text-base font-semibold text-up">{card.return_4y}</div>
                    </div>
                    <div>
                      <div className="text-t1 text-muted-foreground">最大回撤 MDD</div>
                      <div className="num text-base font-semibold text-foreground">{card.mdd}</div>
                    </div>
                    <div>
                      <div className="text-t1 text-muted-foreground">Sharpe</div>
                      <div className="num text-base font-semibold text-primary">{card.sharpe}</div>
                    </div>
                  </div>
                </div>

                <dl className="space-y-1 pt-2 border-t border-border text-t1">
                  <div className="flex gap-2">
                    <dt className="text-muted-foreground shrink-0">期間與本金</dt>
                    <dd className="text-foreground/90">{card.period}；{card.backtest_capital}</dd>
                  </div>
                  <div className="flex gap-2">
                    <dt className="text-muted-foreground shrink-0">成本口徑</dt>
                    <dd className="text-foreground/90">{card.cost_model}</dd>
                  </div>
                  <div className="flex gap-2">
                    <dt className="text-muted-foreground shrink-0">樣本外檢驗</dt>
                    <dd className="text-foreground/90">{card.oos_note}</dd>
                  </div>
                  <div className="flex gap-2">
                    <dt className="text-muted-foreground shrink-0">核心風險</dt>
                    <dd className="text-warn">{card.risk_note}</dd>
                  </div>
                  <div className="text-muted-foreground/80 pt-1">資料來源：{card.source}</div>
                </dl>
              </article>
            );
          })}
        </div>
      </section>

      {/* 配置控制台 ＋ 儲存前即時風險與壓測試算 */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <section className="panel p-5 xl:col-span-6 space-y-5">
          <h2 className="text-t4 font-semibold text-foreground">單帳戶三池配額與槓桿控制</h2>

          {/* 三池資金配額 */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <label className="space-y-1">
              <span className="text-t1 text-muted-foreground block">總資金 (U)</span>
              <input
                type="number"
                min={100}
                step={50}
                value={draft.total_capital_usdt}
                onChange={(e) => runPreview({ ...draft, total_capital_usdt: e.target.value })}
                className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
              />
            </label>
            <label className="space-y-1">
              <span className="text-t1 text-muted-foreground block">套利池 (U)</span>
              <input
                type="number"
                min={0}
                step={50}
                value={draft.carry_budget_usdt}
                onChange={(e) => runPreview({ ...draft, carry_budget_usdt: e.target.value })}
                className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
              />
            </label>
            <label className="space-y-1">
              <span className="text-t1 text-muted-foreground block">方向池 (U)</span>
              <input
                type="number"
                min={0}
                step={50}
                value={draft.directional_budget_usdt}
                onChange={(e) => runPreview({ ...draft, directional_budget_usdt: e.target.value })}
                className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
              />
            </label>
            <label className="space-y-1">
              <span className="text-t1 text-muted-foreground block">備用緩衝 (U)</span>
              <input
                type="number"
                min={0}
                step={25}
                value={draft.reserve_budget_usdt}
                onChange={(e) => runPreview({ ...draft, reserve_budget_usdt: e.target.value })}
                className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
              />
            </label>
          </div>

          {/* 獨立分欄 1：交易所合約槓桿 vs 獨立分欄 2：策略方向倍率滑桿 */}
          <div className="space-y-4 pt-3 border-t border-border">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <div>
                <div className="text-t3 font-medium text-foreground">交易所合約槓桿（逐倉 isolated）</div>
                <div className="text-t1 text-muted-foreground">
                  僅決定初始保證金占用；超過 2x 將無法通過單幣不利 40% 硬壓測
                </div>
              </div>
              <div className="flex items-center gap-1.5">
                {['1', '2', '3'].map((lv) => (
                  <button
                    key={lv}
                    type="button"
                    onClick={() => runPreview({ ...draft, contract_leverage: lv })}
                    className={`num rounded-lg px-3 py-1.5 text-t2 font-medium border transition ${
                      draft.contract_leverage === lv
                        ? 'border-primary bg-primary/15 text-primary'
                        : 'border-border bg-secondary text-muted-foreground hover:text-foreground'
                    }`}
                  >
                    {lv}x
                  </button>
                ))}
              </div>
            </div>

            <div className="space-y-2 pt-3 border-t border-border">
              <div className="flex items-center justify-between">
                <div>
                  <div className="text-t3 font-medium text-foreground">
                    策略方向倍率（無 10,000 U 門檻限制）
                  </div>
                  <div className="text-t1 text-muted-foreground">
                    0.00x = 目標倉位歸零；Demo 預設 1.25x；1.50x 起進入紅區警示
                  </div>
                </div>
                <span
                  className={`num text-lg font-semibold ${
                    multNum === 0 ? 'text-muted-foreground' : isRedZone ? 'text-down' : 'text-primary'
                  }`}
                >
                  {Number(draft.directional_multiplier).toFixed(2)}x
                </span>
              </div>
              <input
                type="range"
                min={0}
                max={2}
                step={0.05}
                value={draft.directional_multiplier}
                onChange={(e) => runPreview({ ...draft, directional_multiplier: Number(e.target.value).toFixed(2) })}
                className="w-full accent-primary cursor-pointer"
              />
              <div className="flex justify-between num text-t1 text-muted-foreground">
                <span>0.00x 歸零</span>
                <span>1.00x</span>
                <span className="text-primary">1.25x 建議</span>
                <span className="text-down">1.50x 紅區</span>
                <span className="text-down">2.00x 上限</span>
              </div>
            </div>
          </div>

          {/* 方向三核權重與套利縮倉門檻 */}
          <div className="space-y-3 pt-3 border-t border-border">
            <div className="text-t2 text-muted-foreground">方向三核權重（後端自動以方向池 1x 名目歸一）</div>
            <div className="grid grid-cols-3 gap-3">
              {(
                [
                  ['core_tsmom_1d', 'BTC TSMOM'],
                  ['donchian_ens_9', '9 幣 Donchian'],
                  ['xsmom_14d_stagger7', '14D 跨截面'],
                ] as const
              ).map(([sid, label]) => (
                <label key={sid} className="space-y-1">
                  <span className="text-t1 text-muted-foreground block">{label}</span>
                  <input
                    type="number"
                    min={0}
                    max={1}
                    step={0.05}
                    value={draft.directional_weights[sid] ?? '0.33'}
                    onChange={(e) =>
                      runPreview({
                        ...draft,
                        directional_weights: { ...draft.directional_weights, [sid]: e.target.value },
                      })
                    }
                    className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
                  />
                </label>
              ))}
            </div>

            <div className="flex items-center justify-between gap-3 pt-2">
              <div className="text-t2 text-muted-foreground">
                套利 2x 逐倉空單跳漲成對縮倉觸發門檻（防現貨賺但空單強平）
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <span className="num text-t2 text-warn">+</span>
                <input
                  type="number"
                  min={10}
                  max={35}
                  step={5}
                  value={draft.carry_jump_reduce_pct}
                  onChange={(e) => runPreview({ ...draft, carry_jump_reduce_pct: e.target.value })}
                  className="num w-20 rounded-lg border border-input bg-background px-2.5 py-1 text-t3 text-foreground"
                />
                <span className="num text-t2 text-muted-foreground">%</span>
              </div>
            </div>
          </div>

          <div className="pt-3 border-t border-border flex items-center justify-between gap-3">
            <span className="text-t1 text-muted-foreground">
              {previewing ? '正在即時重算合併名目與壓力測試…' : `試算基準日 ${preview.as_of_utc}`}
            </span>
            <button
              type="button"
              disabled={saving || previewing || !preview.approved}
              onClick={handleSave}
              className="catos-cta-pill inline-flex items-center gap-1.5 rounded-full px-4 py-2 text-t2 font-semibold disabled:opacity-40"
            >
              <Save className="w-3.5 h-3.5" />
              {saving ? '儲存中…' : '套用並儲存配置'}
            </button>
          </div>
        </section>

        {/* 右側：儲存前即時風險與壓力試算結果 */}
        <section className="panel p-5 xl:col-span-6 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-t4 font-semibold text-foreground">儲存前即時試算與硬壓測</h2>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-t1 font-medium ${
                preview.approved ? 'bg-up/15 text-up' : 'bg-down/15 text-down'
              }`}
            >
              {preview.approved ? <CheckCircle2 className="w-3.5 h-3.5" /> : <ShieldAlert className="w-3.5 h-3.5" />}
              {preview.approved ? '通過全部硬底線' : '已被後端風控攔截'}
            </span>
          </div>

          {preview.reject_reasons.length > 0 && (
            <div className="rounded-xl border border-down/40 bg-down/10 p-3 space-y-1">
              <div className="text-t2 font-semibold text-down">拒單原因（必須修正才可儲存）</div>
              {preview.reject_reasons.map((r, idx) => (
                <p key={idx} className="text-t2 text-foreground/95">
                  • {r}
                </p>
              ))}
            </div>
          )}

          {preview.warnings.length > 0 && (
            <div className="rounded-xl border border-warn/40 bg-warn/10 p-3 space-y-1">
              {preview.warnings.map((w, idx) => (
                <div key={idx} className="flex items-start gap-2 text-t2 text-warn">
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
                  <span>{w}</span>
                </div>
              ))}
            </div>
          )}

          {/* 關鍵試算指標 */}
          <div className="grid grid-cols-2 gap-x-6 gap-y-3 pt-1 border-t border-border">
            <div>
              <div className="text-t1 text-muted-foreground">方向合併總絕對名目 / 2x 硬上限</div>
              <div className="num text-t4 font-semibold text-foreground">
                {preview.summary.directional_merged_abs_usdt} / {preview.summary.directional_gross_cap_usdt} U
              </div>
            </div>
            <div>
              <div className="text-t1 text-muted-foreground">方向剩餘可用現金（須 &gt;= 20%）</div>
              <div
                className={`num text-t4 font-semibold ${
                  preview.summary.cash_floor_20_pass ? 'text-up' : 'text-down'
                }`}
              >
                {preview.summary.directional_free_cash_usdt} U（{preview.summary.directional_free_cash_pct}%）
              </div>
            </div>
            <div>
              <div className="text-t1 text-muted-foreground">全市場 30% 同向 / 單幣不利 40% 硬壓測</div>
              <div className="flex items-center gap-2 text-t3 font-semibold">
                <span className={preview.summary.stress_30_pass ? 'text-up' : 'text-down'}>
                  30% {preview.summary.stress_30_pass ? '通過' : '未過'}
                </span>
                <span className="text-border">·</span>
                <span className={preview.summary.stress_40_pass ? 'text-up' : 'text-down'}>
                  40% {preview.summary.stress_40_pass ? '通過' : '未過'}
                </span>
              </div>
            </div>
            <div>
              <div className="text-t1 text-muted-foreground">單幣跳價 50% 超限損失揭露（不假定止損必成）</div>
              <div className="num text-t3 font-medium text-warn">
                最大逐倉損失 {preview.summary.single_50_gap_max_loss_usdt} U · 備用金影響 0 U
              </div>
            </div>
          </div>

          {/* 套利空單跳漲壓測 */}
          {preview.carry_stress.length > 0 && (
            <div className="pt-3 border-t border-border space-y-2">
              <div className="text-t2 font-medium text-foreground">
                套利 2x 逐倉空單跳漲安全距離（標記價 +30% / +50%）
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-t2">
                  <thead>
                    <tr className="border-b border-border text-t1 text-muted-foreground">
                      <th className="py-1.5 pr-3 font-medium">幣種</th>
                      <th className="py-1.5 pr-3 font-medium text-right">空單名目</th>
                      <th className="py-1.5 pr-3 font-medium text-right">縮倉觸發</th>
                      <th className="py-1.5 pr-3 font-medium text-right">預估強平漲幅</th>
                      <th className="py-1.5 font-medium text-right">+30% 殘餘保</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border num">
                    {preview.carry_stress.map((cs) => (
                      <tr key={cs.coin}>
                        <td className="py-1.5 pr-3 font-sans font-medium text-foreground">{cs.coin}</td>
                        <td className="py-1.5 pr-3 text-right">{cs.short_notional_usdt} U</td>
                        <td className="py-1.5 pr-3 text-right text-warn">+{cs.pair_reduce_trigger_pct}%</td>
                        <td className="py-1.5 pr-3 text-right text-down">+{cs.est_liq_jump_pct}%</td>
                        <td className="py-1.5 text-right">{cs.short_equity_at_plus30_usdt} U</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* 虛擬毛額 vs 交易所淨額預覽 */}
          <div className="pt-3 border-t border-border space-y-2">
            <div className="text-t2 font-medium text-foreground">
              虛擬毛額 vs 交易所實倉淨額預覽（重疊標的自動淨額合併）
            </div>
            <div className="overflow-x-auto max-h-48">
              <table className="w-full text-left border-collapse text-t2">
                <thead>
                  <tr className="border-b border-border text-t1 text-muted-foreground">
                    <th className="py-1.5 pr-3 font-medium">商品</th>
                    <th className="py-1.5 pr-3 font-medium text-right">虛擬毛額</th>
                    <th className="py-1.5 pr-3 font-medium text-right">實倉淨額</th>
                    <th className="py-1.5 font-medium text-right">40% 壓測</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border num">
                  {preview.per_instrument.map((row) => (
                    <tr key={row.inst_id}>
                      <td className="py-1.5 pr-3 font-sans text-foreground">
                        {row.inst_id}
                        {row.overlapped && (
                          <span className="ml-1.5 rounded bg-primary/15 px-1.5 py-0.5 text-t1 text-primary">
                            重疊淨額
                          </span>
                        )}
                      </td>
                      <td className="py-1.5 pr-3 text-right text-muted-foreground">{row.virtual_gross_usdt}</td>
                      <td className="py-1.5 pr-3 text-right text-foreground">{row.net_exchange_usdt}</td>
                      <td className={`py-1.5 text-right ${row.pass_stress_40 ? 'text-up' : 'text-down'}`}>
                        {row.is_swap ? (row.pass_stress_40 ? '通過' : '拒單') : '現貨'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
};
