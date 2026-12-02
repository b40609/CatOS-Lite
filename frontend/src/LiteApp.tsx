import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  FlaskConical,
  LayoutDashboard,
  Plug,
  RefreshCw,
  Sliders,
} from 'lucide-react';
import {
  liteApi,
  type ExtensionsResponse,
  type OverviewResponse,
  type StrategiesResponse,
  type TradingResponse,
} from './api';
import { OverviewPage } from './pages/OverviewPage';
import { StrategiesPage } from './pages/StrategiesPage';
import { TradingRiskPage } from './pages/TradingRiskPage';
import { BacktestPage } from './pages/BacktestPage';
import { ConnectionsExtensionsPage } from './pages/ConnectionsExtensionsPage';

type LiteTab = 'overview' | 'strategies' | 'trading' | 'backtest' | 'extensions';

const NAV_ITEMS: Array<{
  id: LiteTab;
  label: string;
  shortLabel: string;
  icon: React.ComponentType<{ className?: string }>;
}> = [
  { id: 'overview', label: '總覽與啟停', shortLabel: '總覽', icon: LayoutDashboard },
  { id: 'strategies', label: '策略與配置', shortLabel: '策略', icon: Sliders },
  { id: 'trading', label: '交易與風控', shortLabel: '風控', icon: Activity },
  { id: 'backtest', label: '回測與優化', shortLabel: '回測', icon: FlaskConical },
  { id: 'extensions', label: '連線與擴充', shortLabel: '擴充', icon: Plug },
];

export const LiteApp: React.FC = () => {
  const [tab, setTab] = useState<LiteTab>('overview');
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [strategies, setStrategies] = useState<StrategiesResponse | null>(null);
  const [trading, setTrading] = useState<TradingResponse | null>(null);
  const [extensions, setExtensions] = useState<ExtensionsResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [pendingDraft, setPendingDraft] = useState<Record<string, string> | null>(null);
  const [toast, setToast] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);

  const showToast = useCallback((tone: 'ok' | 'err', text: string) => {
    setToast({ tone, text });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const id = window.setTimeout(() => setToast(null), 2600);
    return () => window.clearTimeout(id);
  }, [toast]);

  const refreshAll = useCallback(async () => {
    try {
      const [ov, st, tr, ex] = await Promise.all([
        liteApi.overview(),
        liteApi.strategies(),
        liteApi.trading(),
        liteApi.extensions(),
      ]);
      setOverview(ov);
      setStrategies(st);
      setTrading(tr);
      setExtensions(ex);
    } catch (e) {
      showToast('err', e instanceof Error ? e.message : '無法連線至 CatOS Lite 本機 API');
    }
  }, [showToast]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  const handleStep = async (days: number) => {
    setBusy(true);
    try {
      const res = await liteApi.paperStep(days);
      setOverview(res.overview);
      const [tr, st] = await Promise.all([liteApi.trading(), liteApi.strategies()]);
      setTrading(tr);
      setStrategies(st);
      showToast('ok', `已完成推進 ${days} 日並通過實倉對帳`);
    } catch (e) {
      showToast('err', e instanceof Error ? e.message : '推進調倉失敗');
    } finally {
      setBusy(false);
    }
  };

  const handleTogglePause = async (paused: boolean) => {
    setBusy(true);
    try {
      const res = await liteApi.pause(paused);
      setTrading(res.trading);
      const ov = await liteApi.overview();
      setOverview(ov);
      showToast('ok', paused ? '已暫停所有新增部位' : '已恢復策略新增部位');
    } catch (e) {
      showToast('err', e instanceof Error ? e.message : '切換暫停失敗');
    } finally {
      setBusy(false);
    }
  };

  const handleReset = async (capitalUsdt = '1000', presetId?: string) => {
    setBusy(true);
    try {
      const cleaned = capitalUsdt.trim() || '1000';
      await liteApi.paperReset(cleaned, presetId);
      await refreshAll();
      showToast('ok', `已重置為 ${cleaned} USDT 免金鑰 Paper 帳戶`);
    } catch (e) {
      showToast('err', e instanceof Error ? e.message : '重置失敗');
    } finally {
      setBusy(false);
    }
  };

  const handleCancelOrders = async () => {
    setBusy(true);
    try {
      const res = await liteApi.cancelOrders();
      setTrading(res.trading);
      showToast('ok', '已撤銷全部掛單並完成實倉回讀');
    } catch (e) {
      showToast('err', e instanceof Error ? e.message : '撤單失敗');
    } finally {
      setBusy(false);
    }
  };

  const handleExitStrategy = async (strategyId: string) => {
    setBusy(true);
    try {
      const res = await liteApi.exitStrategy(strategyId);
      setTrading(res.trading);
      await refreshAll();
      showToast('ok', '已完成單策略退出且不影響其他策略倉位');
    } catch (e) {
      showToast('err', e instanceof Error ? e.message : '單策略退出被拒');
    } finally {
      setBusy(false);
    }
  };

  const handleFlattenAll = async (confirmText: string, reason: string): Promise<boolean> => {
    setBusy(true);
    try {
      const res = await liteApi.flattenAll(confirmText, reason);
      setTrading(res.trading);
      await refreshAll();
      showToast('ok', '已執行全平清倉並鎖定帳戶');
      return true;
    } catch (e) {
      showToast('err', e instanceof Error ? e.message : '全平失敗');
      return false;
    } finally {
      setBusy(false);
    }
  };

  const currentNav = NAV_ITEMS.find((n) => n.id === tab) ?? NAV_ITEMS[0];
  const reconciled = overview?.reconcile.reconciled ?? true;
  const tdModeBadge = overview?.account.td_mode === 'isolated' ? '逐倉' : '全倉';

  return (
    <div className="min-h-dvh bg-background text-foreground flex flex-col md:flex-row overflow-x-clip">
      {/* 桌機左側極簡 5 頁側欄（CatOS 同款 #060608 側欄） */}
      <aside className="hidden md:flex md:w-56 md:shrink-0 md:flex-col border-r border-sidebar-border bg-sidebar">
        <div className="h-14 px-4 flex items-center justify-between border-b border-sidebar-border">
          <div className="flex items-center gap-2 min-w-0">
            <span className="w-2.5 h-2.5 rounded-full bg-primary shrink-0" />
            <span className="text-sm font-semibold tracking-tight text-foreground truncate">CatOS Lite</span>
          </div>
          <span className="rounded-full bg-primary/15 px-2 py-0.5 text-t1 font-medium text-primary shrink-0">
            {tdModeBadge} {overview ? `${overview.account.directional_multiplier}x` : '3.0x'}
          </span>
        </div>

        <nav className="flex-1 p-2.5 space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                className={`w-full flex items-center gap-2.5 rounded-xl px-3 py-2.5 text-t3 font-medium transition text-left ${
                  active
                    ? 'bg-sidebar-accent text-foreground border border-primary/35'
                    : 'text-sidebar-foreground/80 hover:text-foreground hover:bg-secondary/60 border border-transparent'
                }`}
              >
                <Icon className={`w-4 h-4 shrink-0 ${active ? 'text-primary' : 'text-muted-foreground'}`} />
                <span className="truncate">{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="p-3 border-t border-sidebar-border space-y-1.5 text-t1 text-muted-foreground">
          <div className="flex items-center justify-between">
            <span>環境模式</span>
            <span className="text-up font-medium">Paper 免金鑰</span>
          </div>
          <div className="flex items-center justify-between">
            <span>帳戶規模</span>
            <span className="num text-foreground">
              {overview ? `${overview.account.total_equity_usdt} U` : '任意金額'}
            </span>
          </div>
          <div className="flex items-center justify-between">
            <span>實盤保護</span>
            <span className="text-foreground">硬鎖已啟用</span>
          </div>
        </div>
      </aside>

      {/* 主工作區 */}
      <div className="flex-1 min-w-0 flex flex-col">
        <header className="sticky top-0 z-30 h-14 px-4 sm:px-6 border-b border-border bg-background/95 backdrop-blur-sm flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <span className="md:hidden w-2.5 h-2.5 rounded-full bg-primary shrink-0" />
            <h1 className="text-sm sm:text-base font-semibold text-foreground truncate">
              {currentNav.label}
            </h1>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <div className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-1 text-t1">
              <span className={`w-2 h-2 rounded-full ${reconciled ? 'bg-up' : 'bg-down'}`} />
              <span className="text-foreground">{reconciled ? '已對帳' : '待對帳'}</span>
            </div>
            <div className="hidden sm:inline-flex items-center rounded-full border border-border bg-surface px-2.5 py-1 text-t1 text-primary font-medium">
              {tdModeBadge} · Paper 免金鑰
            </div>
            <button
              type="button"
              onClick={() => void refreshAll()}
              aria-label="重新整理"
              className="inline-flex items-center justify-center w-9 h-9 rounded-lg border border-border bg-surface text-muted-foreground hover:text-foreground"
            >
              <RefreshCw className={`w-4 h-4 ${busy ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </header>

        <main
          className="flex-1 p-4 sm:p-6 pb-24 md:pb-8 max-w-7xl w-full mx-auto"
          style={{ overscrollBehavior: 'contain', touchAction: 'pan-y' }}
        >
          {tab === 'overview' && (
            <OverviewPage
              data={overview}
              busy={busy}
              onStep={handleStep}
              onTogglePause={handleTogglePause}
              onReset={handleReset}
              onNavigate={setTab}
            />
          )}
          {tab === 'strategies' && (
            <StrategiesPage
              data={strategies}
              pendingDraft={pendingDraft}
              onDraftConsumed={() => setPendingDraft(null)}
              onApplied={(msg) => {
                showToast('ok', msg);
                void refreshAll();
              }}
              onError={(msg) => showToast('err', msg)}
            />
          )}
          {tab === 'trading' && (
            <TradingRiskPage
              data={trading}
              busy={busy}
              onPause={handleTogglePause}
              onCancelOrders={handleCancelOrders}
              onExitStrategy={handleExitStrategy}
              onFlattenAll={handleFlattenAll}
            />
          )}
          {tab === 'backtest' && (
            <BacktestPage
              onError={(msg) => showToast('err', msg)}
              onApplyDraft={(patch) => {
                setPendingDraft(patch);
                showToast('ok', `已將高原草稿（方向倍率 ${patch.directional_multiplier}x）帶入策略預覽，請檢查壓測後再儲存`);
                setTab('strategies');
              }}
            />
          )}
          {tab === 'extensions' && (
            <ConnectionsExtensionsPage
              data={extensions}
              onCopied={(msg) => showToast('ok', msg)}
              onError={(msg) => showToast('err', msg)}
              onRefresh={() => void refreshAll()}
            />
          )}
        </main>
      </div>

      {/* 手機版底部固定 5 格導覽列（>= 48px 觸控目標，0 橫向溢位） */}
      <nav className="md:hidden fixed bottom-0 left-0 right-0 z-40 border-t border-border bg-sidebar/95 backdrop-blur-md grid grid-cols-5">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => setTab(item.id)}
              className={`min-h-14 flex flex-col items-center justify-center gap-0.5 px-1 transition ${
                active ? 'text-primary' : 'text-muted-foreground'
              }`}
            >
              <Icon className="w-4 h-4" />
              <span className="text-t1 font-medium leading-none">{item.shortLabel}</span>
            </button>
          );
        })}
      </nav>

      {/* 簡短 Toast 通知（2.6 秒自動消失，不放按鈕） */}
      {toast && (
        <div
          role="status"
          className={`fixed bottom-20 md:bottom-6 right-4 z-50 max-w-xs rounded-xl border px-3.5 py-2.5 text-t2 font-medium shadow-lg ${
            toast.tone === 'ok'
              ? 'border-up/40 bg-surface text-foreground'
              : 'border-down/50 bg-surface text-down'
          }`}
        >
          {toast.text}
        </div>
      )}
    </div>
  );
};
