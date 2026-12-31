# azurpromilia-switcher

[简体中文](README.md) | **繁體中文** | [日本語](README.ja.md)

[![Release](https://img.shields.io/github/v/release/username-1234567/azurpromilia-switcher)](https://github.com/username-1234567/azurpromilia-switcher/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/username-1234567/azurpromilia-switcher/total)](https://github.com/username-1234567/azurpromilia-switcher/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/username-1234567/azurpromilia-switcher/build-exe.yml?branch=main)](https://github.com/username-1234567/azurpromilia-switcher/actions/workflows/build-exe.yml)
[![License](https://img.shields.io/github/license/username-1234567/azurpromilia-switcher)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)

面向 Windows 的《藍色星原：旅謠》多區用戶端共存工具。各區保留獨立用戶端資料夾，相同內容透過 NTFS/ReFS 硬連結重複使用，只下載目標區缺少或不同的檔案。

支援國服官服、嗶哩嗶哩服、台服與日服，提供本機圖形介面與指令列兩種使用方式。

> 註：圖形介面會自動依系統與瀏覽器語言切換（支援簡體中文 / 繁體中文 / 日本語，亦可在頂欄手動切換）；指令列輸出目前為簡體中文。

## 核心特性

- **節省磁碟空間**：依官方逐檔清單比對內容，相同檔案建立硬連結。
- **增量安裝**：重複使用目標區已有檔案，斷點續傳缺失檔案，並逐檔校驗下載結果。
- **可檢查、可回溯**：執行前顯示計畫與環境檢查；寫入操作皆會產生帳本與必要的覆蓋備份。
- **多區與通路管理**：支援三區共存，以及國服官服與嗶哩嗶哩服之間的通路熱切換。
- **本機介面**：GUI 僅監聽 `127.0.0.1`，頁面與寫入介面均以隨機權杖保護。
- 免處理複雜環境依賴。

## 快速開始

### 1. 準備環境

- 一個已經完整安裝、可正常使用的用戶端作為來源區。
- 來源區與目標區位於同一個支援硬連結的 **NTFS 或 ReFS 磁碟分割區**。
- 足夠的可用空間；實際新增佔用以「計算計畫」的結果為準。
- 從原始碼執行需 Python 3.10 以上；使用打包好的 `azp.exe` 則無須安裝 Python。

目標區通常需先安裝對應的官方啟動器，但不必先下載完整遊戲。日服目標資料夾可自行指定，名稱必須是 `AZUPRO_JP`。

### 2. 啟動介面

**方式一：直接執行 `azp.exe`（推薦）**

前往 [Releases](https://github.com/username-1234567/azurpromilia-switcher/releases/latest) 下載 `azp.exe` 雙擊執行，免安裝 Python 或 7-Zip。Release 同時附帶 `azp.exe.sha256` 校驗檔與 `AGENT.md`（可交給 AI 助手依規範代為操作）。

**方式二：從原始碼執行**

雙擊專案資料夾中的 `start-gui.cmd`，或在專案目錄執行：

```
python -m azp gui
```

瀏覽器開啟本機介面後，點擊「重新檢測」。若未自動辨識，展開「啟動器裝在其他位置？」，手動加入啟動器 exe 或安裝資料夾。

### 3. 計算並執行計畫

1. 在用戶端卡片中選擇來源區。
2. 選擇目標區並核對目標資料夾。
3. 點擊「計算計畫」，檢查硬連結、複用、已就緒、下載量與新增佔用。
4. 確認環境檢查通過後，點擊「開始執行」。
5. 完成後開啟目標區官方啟動器，再執行一次啟動器內建的校驗或修復。

計算計畫不會向用戶端資料夾寫入檔案；只有確認執行後才會建立連結、下載差異並寫入啟動器索引。

## 區服與資料夾

| 代號       | 區服        | 預設用戶端資料夾名稱             |
| -------- | --------- | ---------------------- |
| `cn`     | 國服官服      | `AzurPromilia_Game`    |
| `bili`   | 嗶哩嗶哩服     | `AzurPromilia_Game`    |
| `global` | 台服        | `AzurPromilia_TC_game` |
| `jp`     | 日服 Yostar | `AZUPRO_JP`            |

國服官服與嗶哩嗶哩服共用資料夾名稱，但不能把同一個已安裝資料夾同時當作兩個獨立目標區。兩者的通路切換須先在各自用戶端中擷取通路來源。

## 介面預覽

支援深色 / 淺色雙主題切換，頂部即時顯示「來源區 → 目標區」路線，內建原生資料夾選擇、下載併發/限速設定與自動遮蔽 Windows 使用者名稱（替換為 `<USER>`）的診斷報告一鍵複製（分享前請確認是否含其他自訂路徑）。

| 深色主題 | 淺色主題 |
| :---: | :---: |
| ![深色主題介面](docs/images/ui-dark.png) | ![淺色主題介面](docs/images/ui-light.png) |

## 圖形介面功能

| 分類    | 功能                                          |
| ----- | ------------------------------------------- |
| 用戶端   | 自動偵測（登錄檔 / 磁碟 / 執行中程序）、手動新增啟動器、原生資料夾選擇、開啟安裝程式或官網下載頁 |
| 計畫與執行 | 選擇來源區與目標區、視覺化構成條與空間預覽、環境檢查、建立硬連結、可設定併發/限速下載、寫入索引與抽檢修復 |
| 啟動遊戲  | 免啟動器直接啟動與強制停止（防多開鎖定）、Unity 啟動參數（無邊框/自訂解析度/附加參數）、遊戲/截圖/日誌資料夾直達、本機設定快照 |
| 維護    | 遊戲原地更新與同磁碟共享去重、全域硬連結體檢、附空間預檢的解除硬連結、抽檢、全量校驗、依清單修復、重抓清單 |
| 回溯與刪除 | 預覽或執行帳本回溯、刪除預覽、移至資源回收筒、清理失效帳本                |
| 國服通路  | 擷取官服/B 服通路來源、極速熱切（略過一致的 `CefView`、自動保鮮與雙特徵校驗）、還原備份 |
| 診斷與更新 | 一鍵複製去識別化診斷報告、深淺主題切換、本機版本異動提醒、自動或手動檢查新版與更新彈窗提醒 |

關閉瀏覽器不會停止本機服務；需要停止時，在啟動視窗按 `Ctrl+C`。

## 指令列入口

互動式精靈：

```
python -m azp quickstart
```

已知路徑時，先進行只寫計畫、不動用戶端資料夾的預演：

```
python -m azp quickstart --base cn --target global --target-dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
```

常用唯讀檢查：

```
python -m azp detect
python -m azp regions
python -m azp audit
python -m azp check --base "C:/AzurPromilia/AzurPromilia_Game" --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game"
```

完整的分步指令、日服差異、遷移、匯出匯入與故障排除請見 [詳細使用手冊](docs/manual.zh-TW.md)。

## 輸出、回溯與資料安全

預設資料目錄位於 `%LOCALAPPDATA%\azurpromilia-switcher`（可用環境變數 `AZP_DATA_DIR` 或 `--out` 自訂；頂欄點「資料目錄」可一鍵開啟）。若程式旁存在舊版 `out/` 目錄，GUI 啟動後會彈窗提示一鍵遷移：

| 內容         | 位置（相對資料目錄）                                        |
| ---------- | ------------------------------------------------- |
| 清單與索引中繼檔   | `<區服>/`                                          |
| 計畫表        | `plan_<來源區>_to_<目標區>.csv`                        |
| 寫入帳本       | `journal/`                                        |
| 覆蓋備份       | `backup/`                                         |
| 通路來源       | `cn_sources/`                                     |
| 本機設定快照     | `profiles/`（敏感，僅存本機）                              |
| 精靈、啟動器與版本紀錄 | `quickstart.json`、`launchers.json`、`versions.json` |

請勿隨意清理資料目錄；其中的清單、計畫、帳本與備份是後續修復與回溯的依據。硬連結並非額外副本，共享檔案損毀會同時影響多個區服。操作前請勿移動、改名或刪除來源區。

## 常見問題

### 沒有偵測到用戶端

先安裝任一區的官方啟動器，再點擊「重新檢測」。若安裝在自訂位置，手動加入啟動器 exe、版本資料夾或安裝根目錄。

### 只安裝了啟動器，能否作為目標區

可以。GUI 會區分「啟動器已安裝」與「遊戲已安裝」，只有啟動器也能計算目標區計畫。來源區仍必須是已完整安裝的用戶端。

### 提示跨磁碟或無法建立硬連結

來源區與目標區不在同一個磁碟分割區，或檔案系統不支援硬連結。將目標區調整到與來源區相同的 NTFS/ReFS 分割區後重新檢查。

### 計畫顯示仍需下載很多檔案

請核對來源區、目標區與資料夾名稱。目標區已有且大小符合清單的檔案會計為「已就緒」，內容再由後續抽檢或修復流程核對。

### 如何撤銷最近一次寫入

在 GUI 的維護區塊先預覽回溯，再選擇對應帳本執行。指令列可先執行：

```
python -m azp rollback --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
```

確認影響後再去掉 `--dry-run` 並依提示確認。

如有建議或未來展望，歡迎到 [討論區](https://github.com/username-1234567/azurpromilia-switcher/discussions) 參與交流。

## 開發與驗證

核心測試為離線執行，不存取真實遊戲目錄：

```
python -m unittest discover -s tests -v
node --check azp/ui/static/app.js
node tests/ui_runtime.js
python tests/gui_smoke.py --source
```

Node.js 僅用於前端開發檢查。打包設定與完整 CI 流程見 `.github/workflows/build-exe.yml`。

## 文件與授權

- [詳細使用手冊](docs/manual.zh-TW.md)
- [討論區](https://github.com/username-1234567/azurpromilia-switcher/discussions)
- [Agent 操作規範](AGENT.md)
- [授權與第三方說明](NOTICE)
- [MIT License](LICENSE)

本專案為非官方第三方工具，與開發商、發行商及官方通路無關。工具會寫入目標用戶端資料夾，修改本機檔案可能違反遊戲使用者條款；帳號與資料風險由使用者自行評估與承擔。儲存庫不內建遊戲用戶端資源、通路金鑰或帳號憑證。

> 如果這個專案對你有幫助，歡迎分享給有需要的玩家，或點一個 Star ⭐ 支持。
