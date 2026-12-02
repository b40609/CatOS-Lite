# CatOS Lite 兩階段盲審裁決

**裁決：Phase 1 採 A 的 U 本位 2x 逐倉套利、三核單一寫入者與五頁 Lite；B 的幣本位 1x 未取得替換資格。** 1,000 U 配置為套利 400、方向 450、備用 150。方向倍率可調，不設 10,000 U 解鎖條件。此裁決授權範圍是架構建議，交付目標為 Paper 與 OKX Demo；兩套方案的 Live 均待驗收。

## 一、套利裁決

| Stage 1 門檻 | 題附數字 | 裁決 |
|---|---|---|
| 同套利預算下，淨年化至少多 1 個百分點 | 7.47% − 4.50% = 2.97 個百分點 | 摘要通過，實盤口徑仍須按現金、保證金、取整、開平與滑價逐期重跑。CAGR 乘利用率只是估算。 |
| 套利預算 MDD ≤ 1% | 原表 0.98%，距上限僅 2 bps | 300 U 小額回放出現 2.5550%，否決原樣移植。 |
| 2022 不劣於 U 本位 | 以表內三幣等權簡算，U 本位名目為 (2.19% − 0.31% + 1.30%) / 3 = 1.06%，乘 60% 為 0.636%。幣本位報 0.66%，差 2.4 bps | 幣本位若另乘題附 95%，為 0.627%，排序翻轉。需用兩組同本金、同起訖日的淨值序列；原始六份資金費首筆均為 2022-01-16 16:00 UTC。 |

**可重現反例。** 各幣 100 U，2023-01-29 20:00 UTC 建倉，BTC／DOGE／LINK 空單美元面額為 100／90／90；按成交價先買足覆蓋空單與開倉費的幣，剩餘保留 USDT。以原始現貨、合約 4H 開盤成交，原始資金費依正負入幣，以 OKX 官方 4H mark 估值，每筆 funding 的結算價用該根 mark 開盤近似。到 2024-03-06 為止，以 4H 收盤衡量的三幣資金費合計最高只到 47.1921 U。2024-03-05 04:00 至 20:00 UTC，套利淨值從 346.5773 跌到 337.7224 U，回撤 2.5550%。這段路徑尚未碰到 50 U，無論按池或按幣檢查都會讓累積的幣價曝險繼續存在。簡化假設為 USD 與 USDT 等值、雙腿理想成交、持有期間無額外開平；這是小本金機制反例，完整五年策略績效與實際成交仍須獨立重跑。

**合約規格直接改變歷史可交易性。** 本次查得 BTC 為每張 100 USD、最小 0.1 張、步進 0.1 張；DOGE、LINK 為每張 10 USD、最小與步進各 1 張。BTC 的 0.9 張與 DOGE 的 9 張現在都是 90 USD。OKX 公告 BTC 由 1 張降至 0.1 張的生效窗口為 2026-01-29 06:00–10:00 UTC。回測須另存當時有效的規格。每幣 100 U 在平價先全買現貨，若從買入幣扣 8 bps，淨持幣只值 99.92 U；向下避險 90 USD 就留下約 9.92 U 幣價曝險。先決定可承擔且有保證金的合法空單，再反算現貨，能把餘額保留為現金。此例全部現貨若已是合約抵押品，權益只計一次。[BTC 即時規格](https://www.okx.com/api/v5/public/instruments?instType=SWAP&instId=BTC-USD-SWAP) · [DOGE 即時規格](https://www.okx.com/api/v5/public/instruments?instType=SWAP&instId=DOGE-USD-SWAP) · [LINK 即時規格](https://www.okx.com/api/v5/public/instruments?instType=SWAP&instId=LINK-USD-SWAP) · [BTC 歷史公告](https://www.okx.com/help/okx-to-adjust-the-minimum-order-quantities-of-perpetuals-and-expiries)

若重新挑戰 A，幣本位還須滿足以下三點。

- 逐筆讀取 `ctVal`、`ctMult`、`lotSz`、`minSz`、`tickSz` 與實際 `feeCcy`；逆向空單幣損益為「美元面額 × (1 / 當前 mark − 1 / 進場價)」。以實際幣餘額和未實現盈虧共同估值，現貨用 USDT、合約用 USD 時另計匯差。啟動預檢須包含保證金、凍結額與平倉費。[OKX 單幣種公式](https://www.okx.com/help/iii-single-currency-margin-cross-margin-trading)
- 基差標準差約為 U 本位的 2.4–2.7 倍，DOGE 曾到 +214.5 bps；這是價格差，實際滑價須用雙腿可成交深度、排隊與成交紀錄量測。開倉用現貨可買價／合約可賣價，平倉反向。兩腿按成交增量配對；Maker 追價有截止時間與價差預算，超限撤單、查終態，再限價 IOC 對沖或撤回新增曝險。10,000 U 開一輪在題設費率約收 10 U，平倉另有成本；必須能從逐筆流水解釋表列約 10.75 U 與終值的關係。[Hummingbot 雙腿執行原始碼](https://github.com/hummingbot/hummingbot/blob/master/hummingbot/strategy/spot_perpetual_arbitrage/spot_perpetual_arbitrage.py)
- BTC、LINK 於可取得的 2022 資料中，已結算費率簡單加總分別為 −2.02088% 與 −2.51597%。負費、缺費或預估持有期淨收入不足往返成本時停止加倉，是否配對退出由預估續抱損失與退出成本決定。以每幣實收、扣損、尚未再投入的餘額計算每週額度；小額未避險資金費也必須有曝險上限，越限時配對避險或換回現金，另計費用與滑價。變更後須重新通過原三門檻。[OKX 資金費結算](https://www.okx.com/help/perps-funding-fee-mechanism)

## 二、方向池裁決

**題設的純方向 700 U 池選單幣種 `cross`；本期 A 的共用 USDT 帳戶選 `isolated`。** 純方向池遇單幣插針時，可由其他 USDT 餘額與獲利部位支撐，保證金利用率較高。十幣同跌且三核同向時，全倉會把損失傳到整個 USDT 池。幣本位與 USDT 的清算邊界依結算幣計算，但套利餘款若還在交易帳戶裡以 USDT 存放，也落在 USDT 全倉範圍內。A 保留 150 U 備用額、禁自動追加及跨池挪用，在策略重疊時仍須虛擬拆帳。若相同商品已淨額合併，交易所只見一個實倉，該筆逐倉保證金也由兩策略共用；池額是軟體預算，須在實倉與虛擬策略兩層分別設限。[OKX 各幣清算範圍](https://www.okx.com/help/iii-single-currency-margin-cross-margin-trading)

**Demo 精準設定。** 交易所合約槓桿 2x；三核權重先以方向池 1x 組合名目歸一，方向倍率預設 **1.25x**，滑桿 **0–2.00x**、步進 0.05x，**1.50x 起紅區**。0 為目標倉位歸零，暫停另有獨立按鈕。下單後可用資金須保留方向權益至少 20%，合併後總絕對名目不得超過方向權益 2 倍；掛單最壞成交、費用、交易所階梯保證金一併計入。以 700 U 純方向池為例，1.25x 的滿配名目 875 U，初始保證金約 437.50 U；2.00x 則需約 700 U，滿配必被現金底線拒絕。方向新增部位另以全市場同漲／跌 30%、單幣不利 40% 作硬壓測。逐倉按每個實倉、全倉按 USDT 清算單位，壓後權益不足維持保證金與清算費的 3 倍即拒絕新增風險。單幣跳價 50% 另列超限損失與備用金影響，不能假定止損必然成交。僅減少實際風險的退出保留通道。這些數字是首期工程限額；方向池尚無題附聯合回測能證明最適倍率。

## 三、五頁與首期切法

| 頁面 | 首期驗收行為 |
|---|---|
| 1. 總覽與啟停 | 朋友首次開啟可免金鑰進入 1,000 U Paper，看到模式、兩池與備用金，能啟動、暫停、查看待對帳狀態。 |
| 2. 策略與配置 | 歷史卡顯示期間、本金、成本、MDD、樣本外與資料來源；調整三核權重、池額、合約槓桿與方向倍率，儲存前顯示合併名目、剩餘保證金與拒單原因。 |
| 3. 交易與風控 | 虛擬帳本對實倉、兩腿失衡、訂單、成交和風控事件。暫停新增、撤掛單、單策略退出與全平分開處理，結果以實倉回讀。 |
| 4. 回測與參數優化 | 同一引擎與規格版本，兩頁籤共用資料與成本。固定參數回測先交付，優化採時間切分、未見樣本與鄰近參數驗證；結果只建立待套用設定。 |
| 5. 連線與策略擴充 | Paper／Demo／Live 狀態、後端憑證連線測試；Agent 經 `strategies/` 與 stdio MCP 提報、驗證、Paper 試跑、核准及停用。候選程式與下單憑證隔離。 |

五頁足以涵蓋題列需求，另設第六頁沒有增加必要操作。A 摘要欠缺免金鑰首啟、環境隔離與失敗後對帳的驗收條件。第一刀交付獨立 Lite 入口及建置、Paper→配置→雙腿成交→對帳→重啟；第二刀接 Demo、回測／優化與 Agent 核准。停用 Pro 外圍後須能冷啟動。未實作功能須呈現停用原因。

## 四、阻斷級缺陷與 48 小時 Demo 驗收

| 會擋上線的失敗情境 | 驗證與放行標準 |
|---|---|
| U 套利的現貨升值，但逐倉空單先遭強平。以 240 U 空單、120 U 保證金為例，標記價漲約 50% 已耗盡初始保證金，維持保證金使清算更早。 | 以相同 400 U 資金配置逐幣回放 mark 跳升 30%、50%，同時測現貨未能賣出、40 U 緩衝耗盡。須在門檻前成對縮倉；遇跳價無法成交的路徑，直接記名為損失，重新裁定部位上限。 |
| 兩腿部分成交、追價失控、撤單途中舊單補成，逾時重送加倍。 | 在 Demo 至少完成一次雙腿開平；另注入部分成交、撤單晚到、斷線重啟。持久化意圖、成交 ID 去重、REST 回讀後補差；未知單不得重送。裸腿超過 5 秒停止增倉並走限價修復，修復未成交須持續告警，直至對帳。 |
| 套利與三核同幣反向，停一核誤平別人的倉，交易所淨額掩蓋虛擬毛額。 | 同時送入四組相反目標，測單策略停用、接管、重啟與全平。每商品只准一個下單者；各策略成交、費用與資金費分攤總和等於交易所帳單。單策略退出可能需要新增實倉，須重新過風控。 |
| 下錯合約、帳戶模式或保證金，或錯把套利餘款視為方向可用資金。 | 核對 `acctLv=2`、`posMode`、`tdMode`、結算幣、限額與實際槓桿；測錯誤回讀、手動持倉、名目小於最小單、同方向掛單全成。失配時僅准查帳及核准的減風險動作。 |
| 資金費漏記、重記、負費記反，或用毛報酬核准策略。 | 用 48 小時內各商品實際結算時間對帳，金額按幣別及交易所精度一致，至少取得一筆可對帳的真實 Demo 結算。另做負費、缺資料、重複回報與週界回放，標示本機注入結果。歷史驗收用實際本金、同時點淨值、開平及強平成本、mark 價，缺費作不利敏感度。 |
| Paper 或 Agent 誤觸 Live，或 Lite 啟動仍依賴 Pro 與金鑰。 | 無憑證冷啟 Paper，整個流程零私人交易請求；Demo 驗證專屬憑證與 `x-simulated-trading: 1`，Live 寫入維持停用。未核准策略及優化結果不能送單，拔除 Pro 後仍可獨立建置。[OKX Demo API](https://www.okx.com/docs-v5/en/#overview-demo-trading-services) |

在同一個 48 小時窗口留存環境與設定版本、商品規格、訂單／成交／資金費流水、斷線前後快照及對帳差額；自然未發生的極端情境另以回放驗證。Demo 能驗證執行與復原；Maker 實盤排隊、尾部滑價與多年績效須另以歷史委託簿或公開市場影子報價驗證。此輪只執行唯讀查證與離線反例，未執行 48 小時 Demo 或任何實盤下單。

## 五、一句話定案

**1,000 U 首期固定 400 U 跑 U 本位 2x 逐倉套利（240 現貨＋120 保證金＋40 緩衝）、450 U 跑可調三核（Demo 預設 1.25x）、150 U 備用，以獨立五頁 Lite 交付免金鑰 Paper 與 48 小時 OKX Demo，通過執行、壓力與逐筆對帳後另裁 Live。**

## 重現 300 U 反例

資料原件為 [幣本位資料清單](/C:/dev/CatOS/data/okx/coinm-research/coinm_summary.json:5)、[BTC 取得範圍及檔案雜湊](/C:/dev/CatOS/data/okx/coinm-research/BTC-USD-SWAP/manifest.json:10) 與 [現貨資料清單](/C:/dev/CatOS/data/okx/btcdom-research/spot_carry_summary.json:5)。以下程式以唯讀方式驗算本機 CSV 雜湊，並分頁下載 OKX 公開 4H mark。當總資金費或任一幣資金費達 50 U 即停止取樣，避免混入對之後複利規則的猜測。反例採理想成交，不以此證明任一特定帳戶當時能取得該價格與掛單量。

實際輸出（UTC）：

```text
100 (100, 90, 90) ('2024-03-05 04:00', '2024-03-05 20:00', Decimal('346.5773'), Decimal('337.7224')) drawdown_pct 2.5550 max_funding_USDT 47.1921 last_checked 2024-03-06 00:00
130 (100, 120, 120) ('2023-03-03 00:00', '2023-03-14 12:00', Decimal('395.8311'), Decimal('391.8702')) drawdown_pct 1.0007 max_funding_USDT 49.1771 last_checked 2024-02-29 08:00
```

```python
import csv
from datetime import datetime, timezone
from decimal import Decimal as D
from hashlib import sha256
import json
from pathlib import Path
from time import sleep
import requests

ROOT = Path("C:/dev/CatOS/data/okx")
BAR = 4 * 3600 * 1000
COINS = ("BTC", "DOGE", "LINK")
def timestamp(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp() * 1000)
def utc(t):
    return datetime.fromtimestamp(t / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
def read_rows(folder, name):
    path = folder / name
    expected = json.loads((folder / "manifest.json").read_text())["files"][name]
    assert sha256(path.read_bytes()).hexdigest() == expected
    with path.open() as f:
        return list(csv.DictReader(f))
def candles(rows):
    return {int(v["open_time_ms"]): (D(v["open"]), D(v["close"])) for v in rows}
def mark_history(session, coin, begin, end):
    cursor = end
    bars = {}
    while cursor > begin:
        resp = session.get("https://www.okx.com/api/v5/market/history-mark-price-candles",
                           params=dict(instId=coin + "-USD-SWAP", bar="4H", after=cursor, limit=300),
                           timeout=20)
        resp.raise_for_status()
        obj = resp.json()
        assert obj["code"] == "0" and obj["data"]
        for t, o, h, l, c, closed in obj["data"]:
            assert closed == "1"
            bars[int(t)] = (D(o), D(c))
        oldest = min(bars)
        assert oldest < cursor
        cursor = oldest
        sleep(0.12)
    assert all(t in bars for t in range(begin, end, BAR))
    return bars

begin, end = timestamp("2023-01-01"), timestamp("2024-03-06")
spot, future, mark, events = {}, {}, {}, {}
with requests.Session() as session:
    for c in COINS:
        folder = ROOT / "coinm-research" / (c + "-USD-SWAP")
        spot[c] = candles(read_rows(ROOT / "btcdom-research" / (c + "-USDT"), "candles_4h.csv"))
        future[c] = candles(read_rows(folder, "candles_4h.csv"))
        mark[c] = mark_history(session, c, begin, end)
        events[c] = [(int(v["funding_time_ms"]), D(v["funding_rate"]))
                     for v in read_rows(folder, "funding_full.csv")]
def replay(start, budget, faces):
    cash, funding_delta = {}, {}
    for c, n in zip(COINS, faces):
        spot_entry, future_entry = spot[c][start][0], future[c][start][0]
        cash[c] = budget - n / future_entry * D("1.0002") / D("0.9992") * spot_entry
        assert cash[c] >= 0
        funding_delta[c] = {}
        for t, rate in events[c]:
            if start < t < end:
                bar = t // BAR * BAR
                coin_fee = n * rate / mark[c][bar][0]
                funding_delta[c][bar] = funding_delta[c].get(bar, D(0)) + coin_fee
    equity_peak, peak_time = 3 * budget, start
    balances = dict.fromkeys(COINS, D(0))
    max_funding, max_dd = D(0), D(0)
    for bar in range(start, end, BAR):
        nav = total_fee = D(0)
        for c, n in zip(COINS, faces):
            balances[c] += funding_delta[c].get(bar, D(0))
            s = spot[c][bar][1]
            total_fee += balances[c] * s
            nav += cash[c] + (n / mark[c][bar][1] + balances[c]) * s
        if max(total_fee, *(balances[c] * spot[c][bar][1] for c in COINS)) >= 50:
            break
        max_funding = max(max_funding, total_fee)
        if nav > equity_peak:
            equity_peak, peak_time = nav, bar + BAR
        drawdown = 1 - nav / equity_peak
        if drawdown > max_dd:
            max_dd = drawdown
            result = (utc(peak_time), utc(bar+BAR), round(equity_peak, 4), round(nav, 4))
    print(budget, faces, result, "drawdown_pct", round(100*max_dd, 4),
          "max_funding_USDT", round(max_funding, 4), "last_checked", utc(bar+BAR))
replay(timestamp("2023-01-29T20:00"), D(100), (100, 90, 90))
replay(begin, D(130), (100, 120, 120))
```

