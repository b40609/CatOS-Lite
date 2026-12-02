import React, { useEffect, useState } from 'react';
import { AlertTriangle, CheckCircle2, ShieldAlert, Save, Sparkles } from 'lucide-react';
import {
  liteApi,
  type ConfigPreviewResponse,
  type LitePortfolioConfig,
  type PresetProfile,
  type StrategiesResponse,
} from '../api';

interface StrategiesPageProps {
  data: StrategiesResponse | null;
  pendingDraft?: Record<string, string> | null;
  onDraftConsumed?: () => void;
  onApplied: (msg: string) => void;
  onError: (msg: string) => void;
}

function buildPatch(cfg: LitePortfolioConfig): Record<string, unknown> {
  return {
    total_capital_usdt: cfg.total_capital_usdt,
    preset_id: cfg.preset_id,
    td_mode: cfg.td_mode,
    carry_spot_pct: cfg.carry_spot_pct,
    reserve_pct: cfg.reserve_pct,
    single_coin_dir_cap_pct: cfg.single_coin_dir_cap_pct,
    contract_leverage: cfg.contract_leverage,
    directional_multiplier: cfg.directional_multiplier,
    disaster_daily_loss_pct: cfg.disaster_daily_loss_pct,
    carry_jump_reduce_pct: cfg.carry_jump_reduce_pct,
    pause_new_entries: cfg.pause_new_entries,
    directional_weights: cfg.directional_weights,
    strategy_enabled: cfg.strategy_enabled,
  };
}

function hasValidNumbers(cfg: LitePortfolioConfig): boolean {
  const fields = [
    cfg.total_capital_usdt,
    cfg.carry_spot_pct,
    cfg.reserve_pct,
    cfg.single_coin_dir_cap_pct,
    cfg.contract_leverage,
    cfg.directional_multiplier,
    cfg.disaster_daily_loss_pct,
    cfg.carry_jump_reduce_pct,
  ];
  return fields.every((v) => v !== '' && Number.isFinite(Number(v)));
}

export const StrategiesPage: React.FC<StrategiesPageProps> = ({
  data,
  pendingDraft,
  onDraftConsumed,
  onApplied,
  onError,
}) => {
  const [draft, setDraft] = useState<LitePortfolioConfig | null>(null);
  const [preview, setPreview] = useState<ConfigPreviewResponse | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (data) {
      if (pendingDraft) {
        const merged: LitePortfolioConfig = {
          ...data.config,
          preset_id: pendingDraft.preset_id ?? 'custom',
          directional_multiplier: pendingDraft.directional_multiplier ?? data.config.directional_multiplier,
        };
        setDraft(merged);
        void liteApi.previewConfig(buildPatch(merged)).then(setPreview).catch(() => {});
        onDraftConsumed?.();
      } else {
        setDraft(data.config);
        setPreview(data.preview);
      }
    }
  }, [data, pendingDraft, onDraftConsumed]);

  const runPreview = async (next: LitePortfolioConfig) => {
    setDraft(next);
    if (!hasValidNumbers(next)) return;
    setPreviewing(true);
    try {
      const res = await liteApi.previewConfig(buildPatch(next));
      setPreview(res);
    } catch (e) {
      onError(e instanceof Error ? e.message : '試算失敗');
    } finally {
      setPreviewing(false);
    }
  };

  const applyPreset = (p: PresetProfile) => {
    if (!draft) return;
    const next: LitePortfolioConfig = {
      ...draft,
      preset_id: p.id,
      td_mode: p.td_mode,
      carry_spot_pct: p.carry_spot_pct,
      reserve_pct: p.reserve_pct,
      directional_multiplier: p.directional_multiplier,
      single_coin_dir_cap_pct: p.single_coin_dir_cap_pct,
      contract_leverage: p.contract_leverage,
      disaster_daily_loss_pct: p.disaster_daily_loss_pct,
    };
    void runPreview(next);
  };

  const handleSave = async () => {
    if (!draft || !hasValidNumbers(draft)) return;
    setSaving(true);
    try {
      const res = await liteApi.applyConfig(buildPatch(draft));
      setPreview(res);
      onApplied('已儲存配置並通過全部現貨賣不掉壓測與風控底線');
    } catch (e) {
      onError(e instanceof Error ? e.message : '配置未通過風控檢查');
    } finally {
      setSaving(false);
    }
  };

  if (!data || !draft || !preview) {
    return <div className="panel p-6 text-t3 text-muted-foreground">正在載入策略與全倉壓測引擎…</div>;
  }

  const multNum = Number(draft.directional_multiplier);
  const redZoneNum = Number(draft.red_zone_multiplier || '3.50');
  const maxMultNum = Number(draft.max_directional_multiplier || '5.00');
  const isRedZone = multNum > redZoneNum;
  const isCross = draft.td_mode !== 'isolated';

  return (
    <div className="space-y-4">
      {/* Astra 4.92 年（1,795 天）跨家實證三檔一鍵預設 */}
      <section className="panel p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-primary shrink-0" />
            <h2 className="text-t4 font-semibold text-foreground">
              4.92 年實證三檔預設（2022-01 至 2026-11 · 含 LUNA / FTX / XRP +101.7% 軋空日）
            </h2>
          </div>
          <span className="text-t1 text-muted-foreground">點擊即刻套入預覽並重跑壓測</span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {(data.presets || []).map((p) => {
            const active = draft.preset_id === p.id;
            const isAgg = p.id === 'aggressive';
            return (
              <button
                key={p.id}
                type="button"
                onClick={() => applyPreset(p)}
                className={`text-left rounded-xl border p-3.5 transition space-y-1.5 ${
                  active
                    ? isAgg
                      ? 'border-down bg-down/10'
                      : 'border-primary bg-primary/10'
                    : 'border-border bg-secondary/40 hover:border-primary/45'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-t3 font-semibold text-foreground">{p.label}</span>
                  {p.id === 'recommended' && (
                    <span className="rounded-full bg-primary/20 px-2 py-0.5 text-t1 font-medium text-primary shrink-0">
                      開箱預設
                    </span>
                  )}
                  {isAgg && (
                    <span className="rounded-full bg-down/20 px-2 py-0.5 text-t1 font-medium text-down shrink-0">
                      紅區
                    </span>
                  )}
                </div>
                <p className="num text-t1 text-muted-foreground leading-relaxed">{p.summary}</p>
                <div className="num text-t1 text-foreground/85 pt-1 border-t border-border/60">
                  套利 {p.carry_spot_pct}% · 方向 {p.directional_multiplier}x · 單幣上限 {p.single_coin_dir_cap_pct}% · 備用金 {p.reserve_pct}%
                </div>
              </button>
            );
          })}
        </div>
      </section>

      {/* 配置控制台 ＋ 儲存前即時全倉壓測試算 */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <section className="panel p-5 xl:col-span-6 space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-t4 font-semibold text-foreground">任意金額百分比配置與全倉控制</h2>
            <div className="inline-flex rounded-lg border border-border bg-secondary p-0.5">
              {(
                [
                  ['cross', '全倉 cross (推薦)'],
                  ['isolated', '逐倉 isolated'],
                ] as const
              ).map(([mode, label]) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() =>
                    runPreview({
                      ...draft,
                      preset_id: 'custom',
                      td_mode: mode,
                      contract_leverage: mode === 'isolated' && Number(draft.contract_leverage) > 2 ? '2' : draft.contract_leverage,
                    })
                  }
                  className={`rounded-md px-2.5 py-1 text-t1 font-medium transition ${
                    draft.td_mode === mode
                      ? 'bg-primary/20 text-primary'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          {/* 任意本金與百分比分配 */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <label className="space-y-1">
              <span className="text-t1 text-muted-foreground block">本金 (USDT)</span>
              <input
                type="number"
                min={100}
                step={100}
                value={draft.total_capital_usdt}
                onChange={(e) => runPreview({ ...draft, total_capital_usdt: e.target.value })}
                className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
              />
            </label>
            <label className="space-y-1">
              <span className="text-t1 text-muted-foreground block">套利現貨 (%)</span>
              <input
                type="number"
                min={0}
                max={50}
                step={5}
                value={draft.carry_spot_pct}
                onChange={(e) => runPreview({ ...draft, preset_id: 'custom', carry_spot_pct: e.target.value })}
                className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
              />
            </label>
            <label className="space-y-1">
              <span className="text-t1 text-muted-foreground block">單幣方向上限 (%)</span>
              <input
                type="number"
                min={5}
                max={50}
                step={5}
                value={draft.single_coin_dir_cap_pct}
                onChange={(e) => runPreview({ ...draft, preset_id: 'custom', single_coin_dir_cap_pct: e.target.value })}
                className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
              />
            </label>
            <label className="space-y-1">
              <span className="text-t1 text-muted-foreground block">獨立備用金 (%)</span>
              <input
                type="number"
                min={0}
                max={50}
                step={5}
                value={draft.reserve_pct}
                onChange={(e) => runPreview({ ...draft, preset_id: 'custom', reserve_pct: e.target.value })}
                className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
              />
            </label>
          </div>

          {/* 交易所開倉槓桿 vs 策略方向倍率滑桿 */}
          <div className="space-y-4 pt-3 border-t border-border">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <div>
                <div className="text-t3 font-medium text-foreground">
                  交易所合約開倉槓桿（{isCross ? '全倉 cross' : '逐倉 isolated'}）
                </div>
                <div className="text-t1 text-muted-foreground">
                  {isCross
                    ? '全倉下只影響初始保證金占用，防爆安全墊由整個 USDT 活水池決定（推薦 3x）'
                    : '逐倉下單幣獨立扛壓，超過 2x 無法通過 40% 單幣不利硬壓測'}
                </div>
              </div>
              <div className="flex items-center gap-1.5">
                {['1', '2', '3', '5'].map((lv) => (
                  <button
                    key={lv}
                    type="button"
                    onClick={() => runPreview({ ...draft, preset_id: 'custom', contract_leverage: lv })}
                    className={`num rounded-lg px-2.5 py-1.5 text-t2 font-medium border transition ${
                      Number(draft.contract_leverage) === Number(lv)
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
                    策略方向倍率（1x 實際平均只動用 0.42x，3.0x 解放資金效率）
                  </div>
                  <div className="text-t1 text-muted-foreground">
                    0.00x = 歸零；開箱推薦 3.00x（CAGR +31.8%）；超過 {redZoneNum.toFixed(1)}x 進入紅區警示
                  </div>
                </div>
                <span
                  className={`num text-lg font-semibold shrink-0 ${
                    multNum === 0 ? 'text-muted-foreground' : isRedZone ? 'text-down' : 'text-primary'
                  }`}
                >
                  {Number.isFinite(multNum) ? multNum.toFixed(2) : draft.directional_multiplier}x
                </span>
              </div>
              <input
                type="range"
                min={0}
                max={maxMultNum}
                step={0.05}
                value={draft.directional_multiplier}
                onChange={(e) =>
                  runPreview({
                    ...draft,
                    preset_id: 'custom',
                    directional_multiplier: Number(e.target.value).toFixed(2),
                  })
                }
                className="w-full accent-primary cursor-pointer"
              />
              <div className="flex justify-between num text-t1 text-muted-foreground">
                <span>0.00x</span>
                <span>2.00x 穩健</span>
                <span className="text-primary">3.00x 推薦</span>
                <span className="text-down">4.00x 進取</span>
                <span className="text-down">5.00x</span>
              </div>
            </div>
          </div>

          {/* 方向三核權重與防線門檻 */}
          <div className="space-y-3 pt-3 border-t border-border">
            <div className="text-t2 text-muted-foreground">方向三核權重（後端自動歸一；推薦 34 / 33 / 33）</div>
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
                        preset_id: 'custom',
                        directional_weights: { ...draft.directional_weights, [sid]: e.target.value },
                      })
                    }
                    className="num w-full rounded-lg border border-input bg-background px-2.5 py-1.5 text-t3 text-foreground"
                  />
                </label>
              ))}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2">
              <label className="flex items-center justify-between gap-2">
                <span className="text-t2 text-muted-foreground">極端日損停新增防線</span>
                <div className="flex items-center gap-1 shrink-0">
                  <span className="num text-t2 text-down">-</span>
                  <input
                    type="number"
                    min={10}
                    max={40}
                    step={5}
                    value={draft.disaster_daily_loss_pct}
                    onChange={(e) =>
                      runPreview({ ...draft, preset_id: 'custom', disaster_daily_loss_pct: e.target.value })
                    }
                    className="num w-16 rounded-lg border border-input bg-background px-2 py-1 text-t3 text-foreground"
                  />
                  <span className="num text-t2 text-muted-foreground">%</span>
                </div>
              </label>

              <label className="flex items-center justify-between gap-2">
                <span className="text-t2 text-muted-foreground">套利跳漲成對縮倉門檻</span>
                <div className="flex items-center gap-1 shrink-0">
                  <span className="num text-t2 text-warn">+</span>
                  <input
                    type="number"
                    min={10}
                    max={40}
                    step={5}
                    value={draft.carry_jump_reduce_pct}
                    onChange={(e) =>
                      runPreview({ ...draft, preset_id: 'custom', carry_jump_reduce_pct: e.target.value })
                    }
                    className="num w-16 rounded-lg border border-input bg-background px-2 py-1 text-t3 text-foreground"
                  />
                  <span className="num text-t2 text-muted-foreground">%</span>
                </div>
              </label>
            </div>
          </div>

          <div className="pt-3 border-t border-border flex items-center justify-between gap-3">
            <span className="text-t1 text-muted-foreground">
              {previewing ? '正在即時重算全倉與現貨賣不掉壓測…' : `試算基準日 ${preview.as_of_utc}`}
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

        {/* 右側：儲存前即時風險與「現貨賣不掉」壓力試算 */}
        <section className="panel p-5 xl:col-span-6 space-y-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-t4 font-semibold text-foreground">
              儲存前即時試算（假設現貨賣不掉硬壓測）
            </h2>
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-t1 font-medium shrink-0 ${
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

          {/* 關鍵全倉試算指標 */}
          <div className="grid grid-cols-2 gap-x-6 gap-y-3 pt-1 border-t border-border">
            <div>
              <div className="text-t1 text-muted-foreground">實倉合約總淨名目 / 方向淨名目</div>
              <div className="num text-t4 font-semibold text-foreground">
                {preview.summary.total_swap_net_abs_usdt} U / {preview.summary.directional_merged_abs_usdt} U
              </div>
            </div>
            <div>
              <div className="text-t1 text-muted-foreground">全倉 USDT 活水池 / 扣保後可用</div>
              <div
                className={`num text-t4 font-semibold ${
                  preview.summary.cash_floor_20_pass ? 'text-up' : 'text-down'
                }`}
              >
                {preview.summary.directional_equity_usdt} U / {preview.summary.directional_free_cash_usdt} U
              </div>
            </div>
            <div>
              <div className="text-t1 text-muted-foreground">
                現貨賣不掉壓測：全市場 30% / 單幣 40%（須 &gt;= 3.0x）
              </div>
              <div className="flex flex-wrap items-center gap-2 num text-t3 font-semibold">
                <span className={preview.summary.stress_30_pass ? 'text-up' : 'text-down'}>
                  30% → {preview.summary.post_30_mgn_ratio_x}x
                </span>
                <span className="text-border">·</span>
                <span className={preview.summary.stress_40_pass ? 'text-up' : 'text-down'}>
                  40% → {preview.summary.post_40_mgn_ratio_x}x
                </span>
              </div>
            </div>
            <div>
              <div className="text-t1 text-muted-foreground">
                極端單幣翻倍 +100% 軋空揭露（最弱：{preview.summary.worst_squeeze_symbol}）
              </div>
              <div className="num text-t3 font-medium text-warn">
                壓後保證金率 {preview.summary.post_100_squeeze_mgn_ratio_x}x · 估損 {preview.summary.single_50_gap_max_loss_usdt} U
              </div>
            </div>
          </div>

          <p className="text-t1 text-muted-foreground">{preview.summary.reserve_impact_on_50_gap}</p>

          {/* 套利空單跳漲安全距離 */}
          {preview.carry_stress.length > 0 && (
            <div className="pt-3 border-t border-border space-y-2">
              <div className="text-t2 font-medium text-foreground">
                套利空單跳漲安全距離（{isCross ? '全倉 USDT 活水池整池撐盤' : '逐倉獨立保證金'}）
              </div>
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-t2">
                  <thead>
                    <tr className="border-b border-border text-t1 text-muted-foreground">
                      <th className="py-1.5 pr-3 font-medium">幣種</th>
                      <th className="py-1.5 pr-3 font-medium text-right">空單名目</th>
                      <th className="py-1.5 pr-3 font-medium text-right">再平衡門檻</th>
                      <th className="py-1.5 pr-3 font-medium text-right">預估強平漲幅</th>
                      <th className="py-1.5 font-medium text-right">+50% 後餘額</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border num">
                    {preview.carry_stress.map((cs) => (
                      <tr key={cs.coin}>
                        <td className="py-1.5 pr-3 font-sans font-medium text-foreground">{cs.coin}</td>
                        <td className="py-1.5 pr-3 text-right">{cs.short_notional_usdt} U</td>
                        <td className="py-1.5 pr-3 text-right text-warn">+{cs.pair_reduce_trigger_pct}%</td>
                        <td className="py-1.5 pr-3 text-right text-up">+{cs.est_liq_jump_pct}%</td>
                        <td className="py-1.5 text-right">{cs.short_equity_at_plus50_usdt} U</td>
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
                          preset_id: 'custom',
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
    </div>
  );
};
