# azurpromilia-switcher

[简体中文](README.md) | **繁體中文** | [日本語](README.ja.md)

[![Release](https://img.shields.io/github/v/release/username-1234567/azurpromilia-switcher)](https://github.com/username-1234567/azurpromilia-switcher/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/username-1234567/azurpromilia-switcher/total)](https://github.com/username-1234567/azurpromilia-switcher/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/username-1234567/azurpromilia-switcher/build-exe.yml?branch=main)](https://github.com/username-1234567/azurpromilia-switcher/actions/workflows/build-exe.yml)
[![License](https://img.shields.io/github/license/username-1234567/azurpromilia-switcher)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)

面向 Windows 的《藍色星原：旅謠》多區服用戶端共存工具。支援**國服官服、嗶哩嗶哩服、台服、日服**，各區保留獨立用戶端資料夾，相同檔案透過 NTFS/ReFS 硬連結重複使用，只下載差異部分。

## 介面預覽

支援深色 / 淺色雙主題，並依系統與瀏覽器自動切換簡體中文 / 繁體中文 / 日本語，內建原生資料夾選擇、下載併發/限速設定與去識別化診斷報告一鍵複製。

| 深色主題 | 淺色主題 |
| :---: | :---: |
| ![深色主題介面](docs/images/ui-dark.png) | ![淺色主題介面](docs/images/ui-light.png) |

## 快速開始

### 使用前準備

- 本機已完整安裝任一區的用戶端作為**來源區**（全程唯讀）。
- 來源區與目標區位於同一個 **NTFS 或 ReFS 分割區**（硬連結無法跨磁碟）。
- 目標區先安裝對應官方啟動器（不必先下載遊戲本體）；日服資料夾名稱必須為 `AZUPRO_JP`。

### 3 步完成多區共存

1. **啟動工具**：前往 [Releases](https://github.com/username-1234567/azurpromilia-switcher/releases/latest) 下載 `azp.exe` 雙擊執行（內建全部依賴，免安裝 Python 或 7-Zip）。瀏覽器會自動開啟本機頁面。
2. **計算計畫**：在介面中選擇**來源區**與**目標區**，核對目標資料夾後點擊「計算計畫」，查看硬連結數量、下載量與新增空間佔用（此步驟不會更動遊戲資料夾）。
3. **執行並校驗**：確認環境檢查通過後點擊「開始執行」。完成後開啟目標區官方啟動器，執行一次啟動器內建的校驗/修復即可進入遊戲。

> 關閉瀏覽器分頁超過 5 秒後主控台會自動結束（若有背景任務仍在執行，會待任務完成後自動結束）；亦可隨時在主控台視窗按 `Ctrl+C` 手動停止。僅監聽 `127.0.0.1` 並以隨機權杖保護。

## 主要功能

- **多區硬連結共存與跨區下載優化**：依官方逐檔清單比對內容，相同檔案直接建立硬連結複用，支援斷點續傳、HTTP/SOCKS5 代理設定與下載前自動 CDN 測速擇優。
- **多端硬連結去重與原地更新**：已完整下載 2～3 個區時，可直接在同磁碟依各區啟動器清單純本機去重釋放空間（不下載、不更新、不碰熱更新）；亦支援依最新官方清單原地更新舊檔並共享硬連結。
- **免啟動器直啟、桌面捷徑與工具**：直接啟動或停止遊戲（防多開鎖定）、自訂 Unity 解析度/無邊框參數、管理本機設定快照並一鍵建立桌面直啟捷徑（支援連動快照）。
- **國服官服 / B 服熱切與區網快傳**：擷取通路來源後極速切換，略過一致的 `CefView`；內建唯讀區網快傳（6 位口令保護、接收端自動複用同磁碟硬連結只拉差異）。
- **可回溯、可解綁、可安全刪除**：寫入操作自動記入帳本支援預覽/回溯；提供全域硬連結體檢、解除硬連結與移至資源回收筒。

## 常見問題

**沒有偵測到用戶端怎麼辦？**  
確認已安裝官方啟動器後點「重新偵測」；裝在自訂路徑時，展開「啟動器裝在其他位置？」手動新增啟動器資料夾或 exe。

**只安裝了啟動器、沒下載遊戲，能當目標區嗎？**  
可以。只有啟動器也能計算並執行目標區計畫，但來源區必須是已完整安裝的用戶端。

**提示跨磁碟或無法建立硬連結？**  
來源區和目標區不在同一個 NTFS/ReFS 分割區，把目標資料夾改到來源區所在磁碟即可。

**已經下載好兩個/三個完整用戶端，想直接硬連結省空間怎麼辦？**  
確認它們位於同一個 NTFS/ReFS 分割區後，先關閉遊戲與啟動器，在介面「維護 → 硬連結」點「預覽去重」查看預計釋放空間，確認後點「多端去重」（指令列使用 `azp.exe dedupe --dry-run` / `azp.exe dedupe`）。此功能僅比對各區啟動器清單內檔案，不下載也不觸碰遊戲內熱更新。

**想撤銷寫入或刪掉某個區怎麼辦？**  
在介面「維護」區域可先「預覽回溯」再依帳本撤銷，或點「預覽刪除 / 移至資源回收筒」安全清理（不影響來源區）。請勿隨意清理資料目錄（頂欄點「資料目錄」可查看），硬連結並非獨立備份，操作前請勿移動或刪除來源區。

## 進階文件與授權

需要**指令列（CLI）、原始碼執行、日服特殊說明、離線匯出/匯入、資料目錄結構、故障排除或開發打包**，請閱讀：

- [詳細使用手冊](docs/manual.zh-TW.md)
- [AI 助手操作規範 (AGENT.md)](AGENT.md)
- [討論區 (Discussions)](https://github.com/username-1234567/azurpromilia-switcher/discussions)
- [第三方說明 (NOTICE)](NOTICE) · [MIT License](LICENSE)

本專案為非官方第三方工具，與開發商、發行商及官方通路無關。工具會寫入目標用戶端資料夾，修改本機檔案可能違反遊戲使用者條款，帳號與資料風險由使用者自行評估與承擔。儲存庫不內建任何遊戲資源、通路金鑰或帳號憑證。

> 如果這個專案對你有幫助，歡迎分享給有需要的玩家，或點一個 Star ⭐ 支持。
