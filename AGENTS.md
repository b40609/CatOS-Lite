# CatOS-Lite 專案規則

## 目標
獨立、極簡、本機專用（`127.0.0.1`）的多策略量化執行終端，支援任意金額比例配置、單一 OKX 帳戶執行與 AI Agent 策略擴充，與完整版 CatOS 完全解耦。

## 金融與安全紅線
- **純 Decimal 帳務**：所有金額、數量、價格、保證金與損益一律使用 `Decimal`（啟用 `FloatOperation` 硬陷阱），SQLite 以 TEXT 儲存，嚴禁 float 運算。
- **固定 Tag**：所有 OKX 委託強制注入 `"tag": "41cb53c54d6dABDE"`。
- **Live 硬鎖**：未經 48 小時 OKX Demo 實機驗收、跨家獨立驗收與使用者另行明確授權，嚴禁開放 `live` 實盤下單。
- **金鑰不落地不外洩**：不讀取明文印出、不寫進日誌、不提交任何 API Key／Secret／Passphrase。
- **代理不得代核准／代解除總開關**：高風險核准與總開關解除須由使用者本人確認。
- **金流執行層跨家獨立驗收**：凡改動下單、帳務、風控、對帳或 OKX Demo 執行層，交付前必走跨家獨立驗收。

## 驗證指令
- 後端：`.venv/Scripts/python.exe -m unittest discover -s tests -p "test_*.py" -v`
- 前端：`npm --prefix frontend run typecheck && npm --prefix frontend run check:tokens && npm --prefix frontend run build`
