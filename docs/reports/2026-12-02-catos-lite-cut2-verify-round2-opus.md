# CatOS-Lite 第二刀複驗報告（catos-lite-cut2-demo-v4，第 2/3 輪）

- 審查者：Claude Opus 5.5（verify、xhigh、跨家唯讀複驗）
- 對象：`C:\dev\CatOS-Lite` commit `f2045a7`，範圍 `git diff 59bb567..f2045a7`
- 對照：第 1 輪報告 `docs/reports/2026-12-02-catos-lite-cut2-verify-round1-opus.md`
- 日期：2026-12-02
- 方式：只讀一手原始碼與 diff；所有執行都包在 `fs_guard` 內（另設 `PYTHONDONTWRITEBYTECODE=1`）；沒有連 OKX、沒有讀任何金鑰檔。重現腳本只用測試檔裡的 `FakeOkxDemoSender` 與假金鑰字串。

## 總裁決：PASS WITH OBSERVATIONS

第 1 輪的 4 項 P1 都已閉合，每項都用本機 Mock 實測確認。這輪沒有找到新的 P1。另有 3 項 P2 觀察（不阻擋合併），列在後面。

| 編號 | 第 1 輪 | 第 2 輪結果 | 證據 |
|---|---|---|---|
| P1-1 台北日 -20% 停新增落盤 | FAIL | 閉合 | R1a～R1d |
| P1-2 50004 等模糊錯誤盲重送 | FAIL | 閉合 | R2（6 個情境） |
| P1-3 壓測不過連減倉一起擋 | FAIL | 閉合（含等比例縮放） | R3a～R3c |
| P1-4 合成或過期訊號沒有攔截 | FAIL | 閉合 | R4 |

## 逐條 P1 複驗

### P1-1 Demo 台北日 -20% 停新增落盤：閉合

- 程式：`okx_demo_broker.py:1216-1254` 的 `get_or_update_risk_state` 把 `taipei_day`、`day_baseline_equity`、`disaster_latched` 存進新的 `demo_kv` 表（SQLite）。`_taipei_today` 用 `TAIPEI_TZ = UTC+8`。`execute_demo_rebalance` 把落盤的基準帶進 `RiskState`，並在 `okx_demo_broker.py:1696` 把 `block_inc = pause_new_entries or disaster_latched or stress_reduce_only` 設成 `soft_latched`。
- 實測（dry_run，預先持有 +10 張 ETH 多單）：

  ```
  [R1a] day=2026-12-02 base=4961.14 latched=False inc/red=(11, 1)
  [R1b] same day eq=2500 latched=True inc/red=(0, 1) skipped_soft=8
  [R1c] restart same day latched=True base=4961.14 inc/red=(0, 1)
  [R1d] UTC 12-02 16:30 -> taipei_day=2026-12-03 base=2500.00 latched=True inc/red=(0, 1)
  ```

  同一個台北日權益從 4961 跌到 2500 會鎖存，加倉 0 筆，ETH 減倉 1 筆照常放行。換一個新的 `DemoExecutionStore` 物件（模擬重啟）後，鎖存和基準都還在。UTC 16:30 會正確切到台北的隔天，基準重設為 2500；鎖存**不會**跨日自動解除，這和 CatOS INVARIANTS「Soft／Hard 鎖存，跨日不自動解除、只能人工恢復」一致。人工解除的入口沒有接上，見 P2-A。

### P1-2 50004 等系統類錯誤不再當成 CANCELED 後盲重送：閉合

- 程式：`okx_demo_broker.py:136-143` 的 `is_definite_business_reject` 只在「HTTP 200、外層 code=1、sCode 是 5 碼的 51xxx」時成立。其他錯誤（50xxx、HTTP 5xx、連線例外）一律交給 `_resolve_ambiguous_submit`（`okx_demo_broker.py:756-783`），用 `clOrdId` 回查；查不到就回 `UNKNOWN`，不會重送。
- 撤單（P2-2）：`cancel_order` 最多回查 3 次，只接受 FILLED、CANCELED、REJECTED 三種終態，其他一律回 `UNKNOWN`（`okx_demo_broker.py:948`）。`reconciler.py:126-128` 在撤單結果不是終態時就停機，不會追市價單。`live` 不再對應成 `PARTIAL`，改成獨立的 `LIVE`。
- 實測：

  ```
  [R2] 50004_but_filled   states=[('post_only','FILLED','10')] halted=False order_POSTs=1 pos_ct=10
  [R2] 50004_unrecorded   states=[('post_only','UNKNOWN','0')] halted=True  order_POSTs=1 pos_ct=0
  [R2] stuck_live         states=[('post_only','LIVE','0'),('post_only','UNKNOWN','0')] halted=True reason=unconfirmed_cancel:UNKNOWN order_POSTs=1 pos_ct=0
  [R2] network_reset      states=[('post_only','UNKNOWN','0')] halted=True  order_POSTs=1 pos_ct=0
  [R2] http500_filled_mkt states=[('FILLED','10','filled')] halted=False pos_ct=10
  [R2] biz_51008_mkt      states=[('REJECTED','0','51008:Insufficient balan')] halted=False pos_ct=0
  ```

  第 1 輪的重複成交（部位變 20 張）已經消失。每個情境都只送出 1 次下單 POST。HTTP 500 加上實際已成交時，回查得到 FILLED，不會重送。明確的 51008 業務拒單會正確判成 REJECTED。

### P1-3 壓測不過時不再擋減倉，並等比例縮放：閉合

- 程式：`execute_demo_rebalance` 不再在壓測閘門 return。壓測不過時先用 `_find_proportional_stress_scale`（`okx_demo_broker.py:1538-1571`）在 0.10 到 0.98 之間做 8 次二分搜尋，找出能通過的比例。如果找不到、`config.validate()` 有錯，或已經 `disaster_latched`，就設 `stress_reduce_only=True`，接著仍然執行 reconcile，只是帶上 `soft_latched`。
- 實測（權益 4961 U，槓桿 1 倍，方向倍率 5.00 倍，預先持有 +10 張 ETH）：

  ```
  [R3a] 1x lev scale=0.5916 reduce_only=False inc/red=(10, 1) ETH=[('sell', True, 'ct=2.2')] rejects=1
  [R3b] latched+1x scale=None reduce_only=True inc/red=(0, 1) ETH=[('sell', True)]
  [R3c] invalid cfg scale=None reduce_only=True inc/red=(0, 1)
  ```

  第 1 輪這個情境是 0 筆委託、資金 100% 閒置。現在自動縮到 59.16%，規劃 10 筆加倉，ETH 減倉也照常進行，不會讓資金閒置。比例 0.5916 和第 1 輪手算的上限約 51.6%（只算初始保證金）同一個量級。鎖存時，或設定無效時，只放行減倉，加倉 0 筆。

### P1-4 合成或過期訊號硬攔截，加上即時公開 1Dutc 刷新：閉合

- 程式：`check_market_signal_freshness`（`okx_demo_broker.py:953-980`）只接受 `okx_local_archive` 和 `okx_live_refreshed` 兩種 source，而且距今不能超過 2 天。這個檢查在 `execute_demo_rebalance` 的最前面、還沒碰 Demo 之前就執行。`api.py:600-604` 在真實歸檔存在、沒有注入假 sender 時，先呼叫 `refresh_market_snapshot_from_okx`。這支函式只收 `confirm=1` 的已收盤 1Dutc K 線，打的都是公開 GET 端點。預檢 API 會把 `signal_source`、`signal_as_of_utc`、`signal_fresh` 回傳給畫面。
- 實測：

  ```
  [R4] synthetic   ok=False   [R4] unknown_src ok=False   [R4] stale_3d ok=False
  [R4] edge_2d     ok=True    [R4] fresh       ok=True
  [R4] synthetic e2e blocked; requests sent to fake OKX = 0
  ```

  用合成資料走完整條調倉流程時，在送出任何 OKX 請求之前就被擋下（假交易所收到 0 個請求）。

## 已修 P2 抽查

| 第 1 輪 P2 | 結果 | 依據 |
|---|---|---|
| P2-1 雙重取整掉張 | 已修 | 新增 `exact_notional_usdt`；套利配對在現貨取整後重新對齊永續（`okx_demo_broker.py` 的 `align_carry_pair_orders`）；`floor_to_step` 加了 1e-9 容差。測試 `test_quantization_..._zero_double_floor` 通過 |
| P2-2 撤單後仍 live 照樣追單 | 已修 | 見上方 P1-2 的 stuck_live |
| P2-3 資金費分頁與總額 | 已修 | `get_funding_bills` 用 `after` 分頁，最多 3 頁 × 100 筆；`get_history` 的總額改成全表加總，另外回傳筆數 |
| P2-4 帳戶原有的現貨 | 部分修補（只提醒） | 預檢會列出 `foreign_spots` 警告，但 `flatten_demo_account` 和 `cleanup_flat` 還是會把它們賣掉。這次修法只是事先提醒，不是保護。維持 P2 |
| P2-5 共用總開關路徑 | 已修 | 讀取順序是 env、`../CatOS/outputs/controls/kill-switch.jsonl`、本專案；路徑一律動態傳入，不再要求啟動當下檔案就存在 |
| P2-6 AST 檢核 | 第 1 輪列出的 4 種寫法都已封住，但有新的繞過方式 | 見 P2-B |

## 剩餘與新發現的 P2 觀察（不阻擋合併）

### P2-A Demo 極端日損鎖存沒有人工解除入口，畫面上也看不到

- 位置：`okx_demo_broker.py:1256` 有 `clear_disaster_latch`，但 `api.py`、CLI 和 `frontend/src` 都沒有呼叫它（grep 只在 `ledger.py` 的 Paper 路徑找到 `disaster_latched`）。
- 影響：Demo 一旦觸發 -20% 鎖存，就會永遠停在只減倉模式。使用者除非直接改 SQLite，否則沒有辦法依 CatOS「人工 re-arm」的規定恢復。鎖存狀態只出現在調倉回傳的 JSON 裡。這是往安全方向失效，所以不阻擋合併，但上線操作前要補上一個由使用者親自確認的解除入口，代理不得代按。
- 重現：R1d 跨日之後仍然是 `latched=True`，而全專案找不到解除用的路由。

### P2-B AST 白名單可以從允許的模組間接拿到 `sys`，繞過檢核

- 位置：`strategy_approval.py:33` 允許 `collections`、`typing`、`dataclasses`；`strategy_approval.py:84-86` 只擋雙底線屬性和特定的呼叫名稱。
- 原因：這三個模組都公開帶著 `sys`（`collections._sys`、`typing.sys`、`dataclasses.sys`，在 venv 的 Python 3.14.6 實測都是 True）。透過 `sys.modules['os']` 就能呼叫 `system`、`listdir`、`environ`。子行程雖然清空了環境變數，但仍然可以讀本機檔案，包括專案外的模擬盤金鑰檔。
- 重現：

  ```
  [R5] issues=0 for "import collections | m = collections._sys.modules['os'] | m.system('ec..."
  [R5] issues=0 for "import typing | m = typing.sys.modules['os'] | m.listdir('.')"
  [R5] issues=0 for "import dataclasses | m = dataclasses.sys.modules['os'] | m.environ"
  ```

  第 1 輪列出的 `builtins`、`io`、`__builtins__`、`__float__` 都會回報 1 個問題。
- 判定：模組說明和前端文案現在都已改成「不是沙箱」，說法屬實。核准紀錄目前也還沒接到 Demo 執行，所以維持 P2。修法建議：再擋掉 `sys`、`_sys`、`modules` 屬性，或者直接禁止存取任何以底線開頭的屬性，並把 `typing`、`dataclasses` 縮到只允許 `from X import 名稱`。

### P2-C 公開 1Dutc 刷新只補最近 30 天，和歸檔之間的空白期沒有檢查

- 位置：`okx_demo_broker.py:1005`、`okx_demo_broker.py:1015`（`limit=30`），`okx_demo_broker.py:1038`（直接取所有日期的交集，不檢查日期是否連續）。
- 原因：如果本機歸檔的最後一天比今天早超過 30 天，刷新後的序列中間會缺好幾天。但 `as_of_utc` 是新的，所以新鮮度檢查會通過。TSMOM、Donchian 這類用索引算回看期的訊號，會把有缺口的序列當成連續序列來算。目前歸檔是 2026-12-02 抓的，大約 2026-12-31 之後才會碰到。這項是讀程式碼推論出來的，沒有實際跑重現（本機真實歸檔在 `../CatOS`，這輪沒有拿它來做刷新的 Mock 測試）。
- 修法建議：刷新後檢查最近 400 天的日期是否連續，有缺口就拒絕，或把 `limit` 提高到 300（公開 candles 端點的上限依 OKX 文件，**待驗證**）。

### 小註記

- 未來日期（例如 `as_of_utc=2027-01-01`）也能通過新鮮度檢查，因為 `age_days` 是負數（`okx_demo_broker.py:973-974`）。`as_of_utc` 是程式內部產生的值，不是使用者輸入，所以只算註記。

## 測試與 fs_guard 實際輸出

單元測試：

```
指令：uv run .../fs_guard.py run --watch C:/dev/CatOS-Lite/catos_lite --watch C:/dev/CatOS-Lite/frontend/src --watch C:/dev/CatOS-Lite/tests --allow C:/Users/user/.t3/scratch/catos-lite-cut2-verify-round2-opus.md -- C:/dev/CatOS-Lite/.venv/Scripts/python.exe -m unittest discover -s C:/dev/CatOS-Lite/tests -p test_*.py -v
Ran 24 tests in 33.415s
OK (skipped=1)
fs_guard：監看 3 個根目錄，之前 28 個檔、之後 28 個檔（重算雜湊 0 個，大小與修改時間沒變而沿用 28 個）
被包住的指令結束碼 0
fs_guard：沒有允許清單外的變動
```

被跳過的 1 項是 `test_end_to_end_cli_on_real_local_okx_data_if_present`，原因是 CatOS-Lite 的 repo 裡沒有研究資料檔。

重現腳本：`C:\Users\user\AppData\Local\Temp\claude\09abadd8a3a6a13d\37c7718a-4671-4b54-9f37-ea71fd3af7cf\scratchpad\repro_round2.py`

```
被包住的指令：.venv/Scripts/python.exe .../repro_round2.py
被包住的指令結束碼 0
fs_guard：監看 3 個根目錄，之前 28 個檔、之後 28 個檔（重算雜湊 0 個，大小與修改時間沒變而沿用 28 個）
fs_guard：沒有允許清單外的變動
```

## 沒驗的部分

- 沒有拿真實歸檔對 `refresh_market_snapshot_from_okx` 做 Mock 實測（P2-C 是讀程式碼推論）。
- 前端只看了這次改動的那一行文案，沒有跑前端建置。
- OKX 錯誤碼語意（50004、51xxx）和公開 candles 端點上限沒有抓官方頁面原文，標為**待驗證**。
- 時間上限 15 分鐘，P2-1 的量化修補只靠既有測試，沒有逐筆重算。
