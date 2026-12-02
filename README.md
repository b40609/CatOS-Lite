# CatOS-Lite

極簡、本機專用（`127.0.0.1`）的多策略量化交易終端，專注讓經 5 年 OKX 真實歷史數據驗證的四大低頻策略（3 幣資金費收租、BTC 日線 TSMOM、9 幣 Donchian 集成、10 幣 14D 七相位跨截面動能）以**任意投入金額**在單一 OKX 帳戶安全運行，並支援以你自己的 AI Agent 透過 `strategies/` 擴充新策略。

## 特色

- **開箱免金鑰體驗**：不需 API Key、不需下載大檔，雙擊 `start.bat` 即自動進入 Paper 體驗模式（支援任意金額設定，如 `500 / 1,000 / 5,000 / 10,000 U` 或自訂）。
- **純 Decimal 金融核心**：啟用 `FloatOperation` 硬陷阱、SQLite WAL 持久化、每商品單一寫入者與精確虛擬拆帳對帳、固定委託標籤 `41cb53c54d6dABDE`、Live 實盤程式層硬鎖。
- **獨立 5 頁純黑微光終端**（桌機側欄＋手機 390px 底部 5 格導覽，0 橫向溢位）：
  1. **總覽與啟停**：帳戶權益、資金配置條、日損安全墊、權益走勢與實倉對帳狀態。
  2. **策略與配置**：四大實證策略歷史表現卡片、獨立合約槓桿與方向倍率控制、儲存前即時壓測試算與拒單原因。
  3. **交易與風控**：虛擬帳本 vs 交易所實倉並列對帳、雙腿監控、四鍵分離風控操作（暫停新增／撤掛單／單策略退出／確認全平）。
  4. **回測與優化**：固定參數純 Decimal 回測（70%/30% 樣本內外切分＋淨值與水下回撤圖），第二刀補齊參數優化高原檢驗。
  5. **連線與擴充**：Paper / OKX Demo / Live 硬隔離狀態、48 小時 Demo 放行清單、`strategies/` 唯讀雜湊掃描與 AI Agent stdio MCP 接入範本。

## 快速開始

需要 Windows（或 macOS/Linux）、Python 3.11+、Node.js 18+（僅建置前端用）。

```bash
git clone https://github.com/b40609/CatOS-Lite.git
cd CatOS-Lite
start.bat
```

或手動啟動（預設僅綁定 `http://127.0.0.1:8780`）：

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
npm --prefix frontend install
npm --prefix frontend run build
.venv/Scripts/python.exe -m catos_lite serve --host 127.0.0.1 --port 8780
```

## 安全底線

- 本機服務強制僅綁定 `127.0.0.1 / localhost`。
- 實盤下單（`live`）在程式層強制拒絕，未經完整 48 小時 OKX Demo 驗收與使用者明確授權絕不開放。
- 不讀取、不輸出、不提交任何 API Key 或密鑰內容。
