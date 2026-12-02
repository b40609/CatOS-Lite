import React, { useState } from 'react';
import { CheckCircle2, Clock, Copy, FolderCode, Lock, ShieldCheck } from 'lucide-react';
import type { ExtensionsResponse } from '../api';

interface ConnectionsExtensionsPageProps {
  data: ExtensionsResponse | null;
  onCopied: (msg: string) => void;
}

export const ConnectionsExtensionsPage: React.FC<ConnectionsExtensionsPageProps> = ({ data, onCopied }) => {
  const [copied, setCopied] = useState(false);

  if (!data) {
    return <div className="panel p-6 text-t3 text-muted-foreground">正在載入環境與策略擴充資訊…</div>;
  }

  const handleCopySnippet = async () => {
    try {
      await navigator.clipboard.writeText(data.agent_mcp.mcp_config_snippet);
      setCopied(true);
      onCopied('已複製 AI Agent stdio MCP 接入設定');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      onCopied('瀏覽器阻擋自動複製，請手動選取下方 JSON');
    }
  };

  return (
    <div className="space-y-4">
      {/* Paper / OKX Demo / Live 三環境狀態與硬隔離 */}
      <section className="panel p-5 space-y-3">
        <h2 className="text-t4 font-semibold text-foreground">執行環境與憑證隔離狀態</h2>
        <div className="divide-y divide-border">
          {data.environments.map((env) => (
            <div key={env.id} className="py-3 flex flex-col sm:flex-row sm:items-start justify-between gap-2">
              <div className="space-y-1 min-w-0">
                <div className="flex items-center gap-2">
                  <span
                    className={`w-2 h-2 rounded-full shrink-0 ${
                      env.status === 'active'
                        ? 'bg-up'
                        : env.status === 'disabled_cut2'
                        ? 'bg-warn'
                        : 'bg-down'
                    }`}
                  />
                  <span className="text-t3 font-semibold text-foreground">{env.name}</span>
                  <span className="text-t1 text-muted-foreground">
                    {env.needs_api_key ? '需專屬金鑰' : '免金鑰'} ·{' '}
                    {env.private_requests_allowed ? '允許私人下單' : '零私人下單請求'}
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
                    : env.status === 'disabled_cut2'
                    ? 'bg-warn/15 text-warn'
                    : 'bg-down/15 text-down'
                }`}
              >
                {env.status === 'active'
                  ? '運行中'
                  : env.status === 'disabled_cut2'
                  ? '第二刀開放'
                  : '程式層硬鎖'}
              </span>
            </div>
          ))}
        </div>
      </section>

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
                  <Clock className="w-4 h-4 text-warn shrink-0 mt-0.5" />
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
                  item.status === 'paper_verified' ? 'bg-up/15 text-up' : 'bg-secondary text-muted-foreground'
                }`}
              >
                {item.status === 'paper_verified' ? 'Paper 已驗證' : '待第二刀 Demo'}
              </span>
            </div>
          ))}
        </div>
      </section>

      {/* 用戶自有 AI Agent 策略擴充（strategies/ + stdio MCP） */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <section className="panel p-5 xl:col-span-7 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <FolderCode className="w-4 h-4 text-primary" />
              <h2 className="text-t4 font-semibold text-foreground">本機 strategies/ 資料夾策略（唯讀掃描）</h2>
            </div>
            <span className="num text-t1 text-muted-foreground">{data.folder_strategies.length} 個策略夾</span>
          </div>
          <p className="text-t2 text-muted-foreground">{data.agent_mcp.approval_gate_note}</p>

          <div className="overflow-x-auto pt-1">
            <table className="w-full text-left border-collapse text-t2">
              <thead>
                <tr className="border-b border-border text-t1 text-muted-foreground">
                  <th className="py-1.5 pr-3">策略資料夾</th>
                  <th className="py-1.5 pr-3">版本</th>
                  <th className="py-1.5 pr-3">來源雜湊</th>
                  <th className="py-1.5">靜態檢核狀態</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {data.folder_strategies.map((fs) => (
                  <tr key={fs.folder}>
                    <td className="py-2 pr-3 font-medium text-foreground whitespace-nowrap">
                      <div>{fs.strategy_id}</div>
                      <div className="text-t1 text-muted-foreground font-normal">{fs.description}</div>
                    </td>
                    <td className="py-2 pr-3 num text-muted-foreground whitespace-nowrap">{fs.version}</td>
                    <td className="py-2 pr-3 num text-t1 text-muted-foreground whitespace-nowrap">
                      {fs.source_sha256 || '—'}
                    </td>
                    <td className="py-2 text-t1">
                      <span className={fs.static_ok ? 'text-up' : 'text-down'}>{fs.status_note}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section className="panel p-5 xl:col-span-5 space-y-3">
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
              {copied ? '已複製' : '複製 MCP 設定'}
            </button>
          </div>

          <ol className="space-y-1.5 text-t2 text-muted-foreground">
            <li>1. 將下方 stdio MCP 設定貼入你的 Claude Code / Codex / Antigravity。</li>
            <li>2. 請你的 Agent 在 <code className="num text-foreground">strategies/&lt;id&gt;/</code> 撰寫純 Decimal 策略並跑研究回測。</li>
            <li>3. 系統會對候選策略執行重啟一致性檢查與 Paper 試跑，最後由你本人確認核准才可啟用（候選程式永不接觸 API 金鑰）。</li>
          </ol>

          <pre className="num overflow-x-auto rounded-xl border border-border bg-background p-3 text-t1 text-foreground/90 leading-relaxed">
            {data.agent_mcp.mcp_config_snippet}
          </pre>

          <div className="flex items-center gap-2 text-t1 text-muted-foreground pt-1">
            <Lock className="w-3.5 h-3.5 text-warn shrink-0" />
            <span>寫入核准與上線切換將於 Phase 1 第二刀開放，且嚴格維持「代理不得代為核准」底線。</span>
          </div>
        </section>
      </div>
    </div>
  );
};
