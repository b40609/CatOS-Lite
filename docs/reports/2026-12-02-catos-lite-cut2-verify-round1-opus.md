# CatOS-Lite 第二刀獨立驗收報告（catos-lite-cut2-demo-v4，第 1/3 輪）

- 審查者：Claude Opus 5.5（verify、xhigh、跨家唯讀）
- 對象：`C:\dev\CatOS-Lite` commit `59bb567`
- 日期：2026-12-02
- 方式：只讀一手原始碼、測試與證據檔；所有執行都包在 `fs_guard` 內；沒有連 OKX、沒有讀任何金鑰檔（重現腳本用測試裡的 `FakeOkxDemoSender` 與假金鑰字串）。

## 總裁決：FAIL

有 4 項 P1 會阻擋合併。都在 Demo 金流路徑上，而且都已用本機 Mock 重現。

| 編號 | 等級 | 一句話 |
|---|---|---|
| P1-1 | P1 | Demo 調倉的 -20% 極端日損「停新增」防線完全失效（每次調倉都用當下權益當基準） |
| P1-2 | P1 | OKX 回傳系統類錯誤碼（如 50004 逾時、結果未定）時被當成「已取消」，接著用市價追單，造成重複成交（實測部位變成 2 倍） |
| P1-3 | P1 | 壓測閘門不通過時整批調倉直接 return，連減倉和反手平倉都不做（違反自己文件寫的「只擋新增風險」） |
| P1-4 | P1 | Demo 調倉的訊號來自本機離線檔最後一天；找不到資料檔時會改用「合成隨機漫步資料」，而且沒有任何來源或新鮮度檢查，照樣送出 Demo 委託 |

---

## P1 阻斷清單

### P1-1 Demo 路徑的極端日損防線失效

- 位置：`catos_lite/okx_demo_broker.py:1272-1277`，搭配 `catos_lite/reconciler.py:162-168`
- 原因：`execute_demo_rebalance` 每次執行都建立新的 `RiskState(day_baseline_equity=snap.equity_usdt)`，基準等於這一刻的權益，所以 `dd_pct = (基準 - 現值) / 基準` 一律約等於 0。`soft_daily_loss_pct=config.disaster_daily_loss_pct`（20%）永遠不會觸發。基準沒有落盤，跨次調倉之間也不會延續。另外 `taipei_day` 用的是 UTC 日期（`okx_demo_broker.py:1273`），不是台北日。對照 Paper 路徑在 `ledger.py:1071-1089` 有落盤並延續基準，Demo 沒有。
- 影響：config 與文件宣稱的「取消 -10% Hard，改成 -20% 停新增」在 Demo 上等於沒有。權益腰斬後仍然照常加倉。
- 重現（Mock，dry_run）：同一份 config，帳戶權益分別設為 4961.14 與 2500.00（跌 49.6%）

  ```
  [R1] equity=4961.14 planned_increase=12 soft_latched_skips=0 alerts=[]
  [R1] equity=2500.00 planned_increase=10 soft_latched_skips=0 alerts=[]
  ```

  權益跌了將近一半，仍然規劃 10 筆加倉，`soft_latched` 擋下 0 筆。

### P1-2 系統類錯誤被當成已取消，追單後重複成交（違反「UNKNOWN 不盲重送」）

- 位置：`catos_lite/okx_demo_broker.py:459-469`（只要 code 不是 0 就丟 `OkxDemoApiError`）、`okx_demo_broker.py:725-729`（post_only 遇到 `OkxDemoApiError` 一律回 `CANCELED`）、`okx_demo_broker.py:777-780`（市價單一律回 `REJECTED`）、`catos_lite/reconciler.py:123-137`（`CANCELED` 之後用市價單補剩下的量）
- 原因：程式只把「連線例外與 JSON 解析失敗」當成 UNKNOWN。如果 OKX 回了可解析的 JSON，但錯誤碼表示「結果不確定」或屬於系統錯誤（例如 50004 端點逾時；50001、50013、50026 等系統忙碌或錯誤），會被一律當成「明確被拒或已取消」。之後 Maker-Chase 換一個新的 `clOrdId` 用市價單補足全量，等於盲目重送。
  - 50004 的語意是「逾時不代表成功或失敗，請自行查詢結果」，這是依 OKX 錯誤碼文件，**待驗證**（這次沒抓官方頁面原文）。不過不管 OKX 的實際語意是哪一種，程式都沒有區分「明確業務拒單（51xxx 的 sCode）」和「系統或逾時類（50xxx 或 HTTP 5xx）」，這一點已從程式碼確認。
- 重現（Mock）：假交易所接受並成交 post_only，但閘道回 `{"code":"50004"}`

  ```
  [R2] states= [('post_only', 'CANCELED', '0'), ('market', 'FILLED', '10')] halted= False
  [R2] intended 10 SOL = 10 ct; exchange position ct = 20
  ```

  原本要買 10 張，交易所實際持有 20 張，而且 `halted=False`，沒有停機。
- 修法方向：只有明確的業務拒單（`sCode` 是 51xxx 且外層 code 是 1）才當成 CANCELED 或 REJECTED。其他非 0 的 code、HTTP 5xx，一律先用 `clOrdId` 回查；查不到結果就當 UNKNOWN 停機。

### P1-3 壓測閘門不通過時，連減倉和平倉也一併擋掉

- 位置：`catos_lite/okx_demo_broker.py:1202-1211`（`if not ev.approved: return {...}`，在 `reconcile_targets` 之前就返回）；對照 `catos_lite/risk.py:10` 的 docstring：「Rejects new **risk** if post-stress mgnRatio < 3.0x」
- 原因：閘門是全有全無。只要有任何一條 reject_reason（包括 `config.validate()` 的錯誤、初始保證金池不足、30% 或 40% 壓測、+100% 軋空），整次調倉就不執行。原本要做的減倉、反手平倉、對不在目標內的殘留部位做 `cleanup_flat`，全部跳過。這違反 CatOS 的「合法減倉始終允許」。而且閘門最容易失敗的時候（倍率高、權益縮水），正是最需要減倉的時候。
- 重現（Mock，dry_run）：預先持有 +1 ETH 多單（10 張），兩次的目標完全相同，只改 `contract_leverage`

  ```
  [R3] contract_leverage=3 blocked_by=None ETH planned=[('sell', True, 'ct=3.8')]
  [R3] contract_leverage=1 blocked_by=stress_gate ETH planned=[]
       reject: USDT 保證金池不足：全倉合約初始保證金 7689.67 U + 預估費用 4.34 U 超過可用 USDT 池 3968.92 U（缺口 3725.09 U）
  ```

  閘門通過時會減 ETH 多單；閘門不通過時，ETH 的減倉也一起消失。
- 修法方向：閘門不通過時，仍然照常跑 reconcile，但帶上 `block_increase=True`（也就是 `RiskState.soft_latched=True`），只放行減倉。進一步可以把目標等比例縮到剛好通過，而不是全部歸零（見下方的反過度保守核查）。

### P1-4 Demo 訊號可能來自合成資料或過期的離線檔，而且沒有任何檢查

- 位置：`catos_lite/api.py:585`（`market_store.snapshot_at(len(market_store.common_days) - 1)`）、`catos_lite/api.py:289-299`（資料夾找不到時退回預設路徑）、`catos_lite/ledger.py:79-86`（少於 380 日或找不到檔案時改用 `_build_synthetic_fallback`）、`catos_lite/okx_demo_broker.py:1178-1202`（沒有檢查 `market_store.source`，也沒有檢查最後一根的日期）
- 原因：Demo 調倉的方向訊號（TSMOM、Donchian、XSMOM、資金費）完全來自本機 `data/okx/btcdom-research` 的最後一個完整日：
  1. CatOS-Lite 單獨 clone 時，旁邊沒有 `../CatOS` 資料夾，會自動改用「內建 420 日確定性樣本」。這份樣本是用 sha256 雜湊產生的隨機漫步，但仍然直接拿來對 OKX Demo 下真單。
  2. 就算有真實資料，也只是一次性抓下來的檔案，沒有每日更新流程，也沒有檢查最後一根和現在差多久。目前最後一根 4H K 線是 2026-12-01 12:00 UTC，看起來還新，但一週後跑，訊號就會過期一週，系統也不會警告。
  - 使用者輸入的確認字「執行模擬盤調倉」不會揭露訊號的來源。
- 重現（Mock）：`MarketSeriesStore(<空資料夾>)` 的結果是 `source = synthetic_fallback`。P1-1 和 P1-3 的重現都是用這份合成 snapshot 跑 `execute_demo_rebalance`，一路走到規劃委託，沒有任何攔截：

  ```
  [R4] market_store.source = synthetic_fallback
  [R1] equity=4961.14 planned_increase=12 ...
  ```
- 修法方向：`source != "okx_local_archive"`，或最後一根比現在舊超過 1 到 2 天時，拒絕 Demo 調倉（只允許全平或減倉），並把訊號來源和日期放進確認畫面。

---

## P2 觀察項（不阻擋，但確實存在）

1. **套利雙腿成對取整在執行時被打散**：`okx_demo_broker.py:1236-1238` 只把取整後的名目金額交給 reconciler，`reconciler.py:390` 再用快照價格把金額換回數量，`reconciler.py:416-418` 的永續腿用實際成交的現貨量下單，最後在 `okx_demo_broker.py:309-310` 又向下取整一次。證據檔 `2026-12-02-okx-demo-live-plumbing-evidence.json` 就看得到：預檢時配對結果是 BTC 0.0055 / 0.55 張，dry run 規劃的卻是現貨 0.0054993780 BTC，永續換算 0.5499 張，取整後變成 0.54 張（0.0054 BTC），留下約 1.8% 沒對沖。這低於 5% 的回滾門檻（`reconciler.py:433`），所以會一直留著。方向腿也一樣，例如 ETH 標註 `ct=6.11`，規劃量 0.61094 ETH，實際只會下 6.10 張。
2. **撤單後狀態仍是 live 時被當成 PARTIAL**：`okx_demo_broker.py:660-668` 把 `live` 對應到 `PARTIAL`，而 `reconciler.py:124-137` 撤單後沒有確認進入終態，就用 `qty - filled` 以市價追單。如果撤單還沒生效，原掛單之後成交，就會超量（現貨和非 reduceOnly 的加倉沒有上限保護）。
3. **資金費對帳**：`okx_demo_broker.py:567-588` 只抓最新 50 筆 type=8，沒有分頁，也沒有用 bills-archive。10 檔永續每天最多約 30 筆資金費帳單，超過約 1.6 天沒調倉就會漏帳。`okx_demo_broker.py:1089` 的 `total_funding_reconciled_usdt` 只加總 `LIMIT ?`（API 傳 25）筆，名稱寫「total」，但不是全部的累計。去重（`bill_id` 主鍵加 `INSERT OR IGNORE`）本身沒問題。另外 dry run 也會寫入帳單（證據檔 `new_funding_bills: 3`），這是可以接受的副作用。
4. **既有現貨被當成套利腿**：`okx_demo_broker.py:631-635` 把帳戶裡 BTC、DOGE、LINK 的全部 `cashBal` 都算成套利現貨部位；`flatten_demo_account`（`okx_demo_broker.py:1353-1369`）和 reconciler 的 `cleanup_flat` 會把它們賣掉。這次證據的帳戶沒有這些幣，所以目前不會觸發，但只要模擬盤帳戶本來就持有這些幣，就會被誤賣。
5. **總開關路徑不是 CatOS 主專案的共用檔**：`api.py:303-307` 預設讀 `C:\dev\CatOS-Lite\outputs\controls\kill-switch.jsonl`，不是 `C:\dev\CatOS\outputs\controls\kill-switch.jsonl`。`okx_demo_broker.py:1108` 的錯誤訊息寫「外部共用總開關」，和實際讀的檔不符。檔案格式（`action: engage/clear`）和 CatOS 相容。另外 Paper 引擎在 `api.py:316-320` 只在啟動當下檔案存在時才綁定，啟動後才建立的總開關，Paper 看不到。
6. **AST「沙盒」很容易繞過，而且在 API 程序內執行**：`strategy_approval.py:39-58` 用黑名單；`99-118` 只檢查 `ast.Name` 形式的呼叫；`164-184` 用 `exec_module` 在 API 伺服器程序內載入（函式名稱叫 `_instantiate_sandboxed_strategy`）。重現結果顯示以下寫法全部 0 issue：`import builtins; builtins.open(...)`、`import io; io.open(...)`、`__builtins__['ev'+'al']`、`Decimal(1).__float__()`。CatOS 主專案明文規定「約定不是沙箱」，研究也在子程序裡跑；這裡的命名和文件說法過頭了。不過核准紀錄目前沒有接到 Demo 執行（`execute_demo_rebalance` 只跑 4 個內建策略，`okx_demo_broker.py:1244`），所以實際的金流風險有限。
7. **核准沒有管到任何執行**：資料夾策略的雜湊鏈核准（`api.py:495-535`）目前不會影響 Paper 或 Demo 的下單，只是紀錄。冷重啟一致性檢查本身有實際比對（`strategy_approval.py:304-317`，測試裡有 DriftStrat 反例會被擋），但在同一個程序內執行。

## 反過度保守／防資金睡覺核查

- **重複計算保證金：沒有發現。** `risk.py:221` 的 USDT 池扣掉了現貨名目金額。acctLv=2 時現貨不能當 USDT 本位合約的保證金，所以扣掉是對的（OKX acctLv=2 的保證金規則依官方文件，**待驗證**）。`risk.py:234-236` 的初始保證金用「套利空單加方向單淨額合併後」的永續淨部位計算，同幣重疊已經互相抵銷，沒有把毛額加總。
- **30% 雙向最嚴苛壓測（`risk.py:259`）在實務上不構成限制。** 它假設多單跌 30%、空單同時漲 30%，物理上不太可能。但門檻只要求「壓後 USDT 不少於 3 倍 × 1.05% × 名目」。以 1000 U、推薦預設計算：池子 800 U，永續淨額 1400 U，壓後剩 800 - 0.84 - 420 = 379.16 U，需求 14.7 U，比率約 25.8 倍，遠高於 3 倍。代數上，只有永續淨額超過池子的約 3.02 倍才會擋下，和 3 倍槓桿的初始保證金上限（淨額超過池子的 3 倍）幾乎重合。初始保證金那條本來就是交易所的真實限制（不夠會被 OKX 拒單），所以這不算沒有數據支撐的硬擋。
- **真正會讓資金閒置的是 P1-3 的全有全無閘門。** 以 R3 為例：權益 4961 U、倍率 5.00 倍、槓桿 1 倍時，缺口 3725 U，結果整個帳戶 0 筆調倉，可用資金 100% 閒置，舊部位也被凍結。如果改成等比例縮放，例如縮到初始保證金約 3968 / 7694 ≈ 51.6%，仍然可以部署約一半的目標部位，同時放行全部減倉。`aggressive` 預設（4 倍、單幣上限 35%）比推薦預設更容易碰到這條線。
- 其他：`rebalance_buffer_pct` 12%、`min_trade_usdt` 5 U、`reserve_pct` 0% 都合理，不算過度保守。雙重向下取整（P2-1）會讓每檔少配最多 1 個最小單位，金額可以忽略。

## 已確認正確的部分

- 每個請求都無條件帶 `x-simulated-trading: 1`（`okx_demo_broker.py:423-427`），沒有任何開關；`assert_mode_authorized` 在 broker 建構和每個下單入口都會檢查；`test_live_mode_is_hard_blocked` 通過。
- 端點白名單（`okx_demo_broker.py:74-98`）沒有提幣、轉帳或改帳戶模式。
- 現貨市價單固定帶 `tgtCcy="base_ccy"`（`okx_demo_broker.py:772-773`），所有委託都帶固定 tag，`clOrdId` 有格式檢查。
- `ctVal`、`lotSz`、`minSz` 向下取整（`okx_demo_broker.py:282-335`）；單腿和配對在取整之前的計算正確。
- 預檢會擋 acctLv 不是 2、不是 net_mode、金鑰有 withdraw 權限、權益低於 100 U（`okx_demo_broker.py:879-888`）。
- 減倉優先：先跑 reduces 再跑 increases（`reconciler.py:304`）；反手拆成兩腿；套利開倉先買現貨再空永續，未對沖超過 5% 就回滾（`reconciler.py:431-442`）；遇到 UNKNOWN 會停機（連線例外那一類）。
- 套利腿和方向腿在同一檔永續重疊時，走淨額單寫入路徑（`reconciler.py:231-242`），有回歸測試。
- 3×3 高原優化只輸出草稿、不下單（`optimizer.py`，測試 `test_plateau_optimizer_outputs_3x3_surface_and_draft_only` 通過）；Paper 路徑在 `catos_lite/` 下除了 `okx_demo_broker.py` 之外沒有任何連網模組（grep 只找到字串，沒有實際 import）。
- 證據檔：連線組選擇正確（第 1 組回 50119 被排除，第 2 組可用）、DOGE 最小開平來回 `ok: true`、餘倉為 0、tag 正確；dry run 沒有送出任何委託。

## 測試與 fs_guard 實際輸出

指令：`uv run .../fs_guard.py run --watch catos_lite --watch frontend/src --watch tests --allow <本報告> -- .venv/Scripts/python.exe -m unittest discover -s tests -p "test_*.py" -v`

```
Ran 19 tests in 25.553s

OK (skipped=1)
fs_guard：監看 3 個根目錄，之前 28 個檔、之後 28 個檔（重算雜湊 0 個，大小與修改時間沒變而沿用 28 個）
被包住的指令結束碼 0
fs_guard：沒有允許清單外的變動
```

（被 skip 的是 `test_end_to_end_cli_on_real_local_okx_data_if_present`：`local OKX research dataset not present`。這也印證了 P1-4：CatOS-Lite 自己的 repo 裡沒有資料檔。）

重現腳本：`C:\Users\user\AppData\Local\Temp\claude\09abadd8a3a6a13d\6afb356d-9c88-45d4-b3ea-3e7e1d95b9d3\scratchpad\repro_cut2.py`（只用 Mock，假金鑰字串，沒有連網）。

```
[R4] market_store.source = synthetic_fallback
[R1] equity=4961.14 planned_increase=12 soft_latched_skips=0 alerts=[]
[R1] equity=2500.00 planned_increase=10 soft_latched_skips=0 alerts=[]
[R2] states= [('post_only', 'CANCELED', '0'), ('market', 'FILLED', '10')] halted= False
[R2] intended 10 SOL = 10 ct; exchange position ct = 20
[R3] contract_leverage=3 blocked_by=None ETH planned=[('sell', True, 'ct=3.8')]
[R3] contract_leverage=1 blocked_by=stress_gate ETH planned=[]
[R5] issues= [] for "import builtins\nx = builtins.open('C:/x'"
[R5] issues= [] for "import io\nx = io.open('C:/x')\n"
[R5] issues= [] for "x = __builtins__['ev'+'al']('1')\n"
[R5] issues= [] for 'from decimal import Decimal\nx = Decimal('
fs_guard：監看 3 個根目錄，之前 28 個檔、之後 28 個檔
被包住的指令結束碼 0
fs_guard：沒有允許清單外的變動
```

## 沒驗的部分

- 前端 `frontend/src` 沒有審（不在這次兩大範圍內），也沒有跑前端建置。
- `ledger.py` 的 Paper 全倉 PnL 記帳只抽查了日損基準那一段（1071-1089），沒有逐行核對。
- `optimizer.py` 的 70/30 IS/OOS 切分只靠既有測試，沒有獨立重算數值。
- OKX 錯誤碼 50004 與 acctLv=2 保證金規則的官方原文沒有抓取，標為待驗證。
