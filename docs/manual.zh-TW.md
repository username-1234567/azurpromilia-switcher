# 詳細使用手冊

[简体中文](manual.md) | **繁體中文** | [日本語](manual.ja.md)

本文面向需要指令列、分步執行、遷移、匯出匯入或故障排除的使用者。快速入門請見 [README](../README.zh-TW.md)。

> 註：圖形介面會自動依系統與瀏覽器語言顯示（簡體中文 / 繁體中文 / 日本語，可在頂欄手動切換），指令列輸出目前為簡體中文；使用獨立打包版時，下文所有 `python -m azp` 皆可直接替換為 `azp.exe`。

## 1. 工作原理與邊界

工具從官方啟動器介面取得逐檔清單，清單包含路徑、大小、內容校驗值與下載位址。比對來源區與目標區清單後，產生以下計畫項目：

| 計畫項目 | 含義 |
|---|---|
| `link` | 從來源區建立相同內容檔案的硬連結 |
| `link_local` | 從額外本機資料夾重複使用同內容檔案 |
| `ready` | 目標區已有大小相符的檔案，暫不重複下載 |
| `download` | 下載目標區缺失或需要替換的檔案 |

執行階段依序完成硬連結、差異下載、啟動器索引寫入、內容抽檢與必要修復。`ready` 僅代表計畫階段的大小檢查，內容正確性由後續校驗與修復確認。

安全邊界：

- 來源區唯讀，所有正常寫入皆指向目標區。
- 工具只依官方啟動器清單比對與校驗，預設不掃描或硬連結遊戲內熱更新等清單外檔案。
- 來源區與目標區不能相同，也不能互相包含。
- 硬連結要求來源與目標位於同一個支援硬連結的 NTFS/ReFS 磁碟分割區。
- 硬連結共享同一份資料區塊，不提供冗餘；共享內容損毀會影響所有參照它的區服。
- 操作前請關閉遊戲與啟動器，勿同時執行不同區的用戶端。

## 2. 環境準備

| 項目 | 需求 |
|---|---|
| 作業系統 | Windows；實際用戶端操作不支援其他平台 |
| Python | 原始碼執行需 3.10+；打包後的 `azp.exe` 無須 Python |
| 檔案系統 | 來源區與目標區位於同一 NTFS/ReFS 分割區 |
| 可用空間 | 至少涵蓋計畫顯示的新增佔用，並預留後續更新空間 |
| AES 後端 | `pycryptodome`，或 PATH 中可用的 `openssl` |
| 日服 CRC64 | 使用隨附的 `azp/tools/7za.exe`，亦可透過 `AZP_7ZA` 指定 |
| 網路 | 能連線至對應區服的官方介面與 CDN |

安裝原始碼依賴：

    python -m pip install -r requirements.txt

執行環境自檢：

    python -m azp check

指定來源區與目標區後，還會檢查同磁碟分割區、空間、路徑長度與硬連結能力：

    python -m azp check --base "C:/AzurPromilia/AzurPromilia_Game" --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game"

## 3. 區服、資料夾與自訂設定

| 代號 | 區服 | 識別碼 | 用戶端資料夾名稱 |
|---|---|---|---|
| `cn` | 國服官服 | `354/C000` | `AzurPromilia_Game` |
| `bili` | 嗶哩嗶哩服 | `354/C001` | `AzurPromilia_Game` |
| `global` | 台服 | `434/C500` | `AzurPromilia_TC_game` |
| `jp` | 日服 Yostar | `AZUPRO_JP` | `AZUPRO_JP`，區分大小寫 |

目標資料夾名稱由目標清單與啟動器設定決定，請勿為規避錯誤而自行改名。

可透過專案根目錄的 `regions.json` 擴充或覆寫通路設定，格式見 [regions.example.json](../regions.example.json)，亦可用 `AZP_REGIONS` 指定設定檔。未對應到區服表的通路可被偵測，但無法直接抓清單；請依實際通路補齊 `app_id`、`channel_codes` 與 `domains`，切勿編造介面位址。

檢視目前區服表：

    python -m azp regions

## 4. 圖形介面

### 4.1 啟動與偵測

雙擊 `azp.exe` 或 `start-gui.cmd`，或執行：

    python -m azp gui

服務僅綁定 `127.0.0.1`，預設使用隨機連接埠並開啟系統瀏覽器。頁面與 POST API 均使用隨機權杖保護。關閉所有瀏覽器分頁超過 5 秒後將自動關閉服務與主控台（若有背景任務正在執行，會待任務完成後再自動結束）；亦可在啟動視窗按 `Ctrl+C` 手動停止。

可選參數：

    python -m azp gui --port 8790
    python -m azp gui --no-browser
    python -m azp gui --disconnect-timeout 0
    python -m azp gui --out "D:/azp-data"

偵測不到自訂安裝位置時，在「啟動器裝在其他位置？」中加入啟動器 exe、版本資料夾或安裝根目錄。紀錄保存在資料目錄的 `launchers.json`（預設 `%LOCALAPPDATA%\azurpromilia-switcher\launchers.json`）。

### 4.2 計畫與執行

1. 在已安裝用戶端卡片中點擊「用作源區」。
2. 選擇目標區，核對或填寫目標資料夾（可點「瀏覽…」呼叫原生資料夾選擇視窗）。
3. 如有頻寬或代理需求，展開「下載設定」調整併發數、限速、代理模式（跟隨系統代理 / 直連 / 自訂 HTTP 或 SOCKS5 代理，CLI 可用 `AZP_PROXY` 環境變數）以及「下載前自動測速選擇最快 CDN」，可點「測試代理與 CDN」驗證連線與延遲。
4. 點擊「計算計畫」。
5. 核對檔案數量、下載量、新增佔用、資料夾與環境檢查。
6. 確認後點擊「開始執行」。

GUI 執行採用已確認的一次性計畫快照；修改來源區、目標區或資料夾後，應重新計算計畫。執行過程中可檢視階段、進度與日誌，並在階段邊界請求取消。

### 4.3 啟動遊戲與常用工具

右側「啟動遊戲」面板支援：

- 免啟動器直接啟動已安裝用戶端，遊戲執行期間自動切換為「停止」按鈕（必要時透過 UAC 提權結束程序）並鎖定切服與維護寫入操作。
- 常用資料夾捷徑：一鍵開啟遊戲根目錄，以及從 `_index/paths` 解析出的截圖、遊戲日誌與崩潰日誌資料夾。
- 摺疊區「啟動參數與設定快照」：可設定 Unity 無邊框視窗（`-popupwindow`）、自訂解析度與附加參數；支援依區服儲存、套用與刪除本機登錄檔設定快照（優先從對應客戶端 `*_Data/app.info` 自動辨識登錄檔鍵，快照存於資料目錄 `profiles/`），並支援一鍵「建立桌面捷徑」（可勾選連動目前選取快照，雙擊捷徑自動切換快照並依設定參數直啟遊戲）。
- 偵測到某區本機版本異動時，頂部會顯示可關閉的提醒列，提示核對共享硬連結或重新整理通路來源。

### 4.4 維護功能

- 預覽更新或「遊戲更新到最新版」（原地更新舊檔、與同磁碟其他已裝區共享/去重硬連結、清理舊版啟動器廢棄包、寫入新版索引，不碰熱更新）。
- 硬連結體檢（唯讀統計各區總檔數、硬連結數、邏輯/實體佔用與節省空間）、多端硬連結去重（純本機比對同磁碟已裝用戶端的啟動器清單內檔案並原地替換為硬連結，不下載、不碰熱更新）與預覽/解除硬連結（先校驗磁碟剩餘空間，再將共享檔案原子複製為獨立副本）。
- 抽檢或全量校驗資料夾。
- 依清單修復，必要時執行全量修復。
- 重抓清單。
- 預覽或執行最近/指定帳本的回溯。
- 預覽刪除，或將用戶端資料夾移至資源回收筒。
- 清理帳本（支援預覽並依失效帳本與冗餘備份、選取單筆、目前資料夾全部或全部歷史帳本一併清理對應備份，不動用戶端檔案與通路源 `cn_sources/`）。
- 擷取國服通路來源並切換官服/B 服。
- 區域網路快傳：將目前維護資料夾設為唯讀區網分享來源（6 位隨機口令保護，僅開放啟動器清單內檔案與索引），同內網另一台電腦填入位址與口令即可直連接收，接收端會自動複用本機同磁碟已有區服的硬連結並僅拉取差異檔案。

維護資料夾必須能對應到正確區服；無法辨識時先重新偵測或計算計畫，切勿手動指定不符的清單。

## 5. 指令列精靈

啟動互動式精靈：

    python -m azp quickstart

精靈涵蓋清單取得、計畫、環境檢查、硬連結、下載、索引寫入、校驗與必要修復。上次選擇保存在資料目錄的 `quickstart.json`。

已知路徑時可直接帶參數：

    python -m azp quickstart --base cn --target global --target-dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
    python -m azp quickstart --base cn --target jp --target-dir "C:/AZUPRO_JP" --dry-run

主要參數：

| 參數 | 作用 |
|---|---|
| `--base` / `--target` | 指定來源區與目標區代號 |
| `--target-dir` | 指定目標用戶端資料夾 |
| `--launcher` | 手動指定啟動器 exe、版本資料夾、安裝根目錄或遊戲目錄 |
| `--root` | 新增啟動器掃描根目錄，可重複 |
| `--dry-run` | 只產生計畫並檢查環境，不寫入用戶端資料夾 |
| `--yes` | 略過互動確認；目標已有內容時預設只補差異 |
| `--reinstall` | 將已有目標資料夾移至資源回收筒後重裝 |
| `--jobs` | 下載併發數，預設 16 |
| `--sample` | 內容抽檢數量，預設 20 |
| `--force` | 強制重新取得清單 |
| `--out` | 資料目錄，預設 `%LOCALAPPDATA%\azurpromilia-switcher`（可用 `AZP_DATA_DIR` 覆蓋） |

`--dry-run` 仍會向資料目錄寫入清單、快取或計畫表，但不會改動用戶端資料夾。

## 6. 分步執行：國服到台服

以下範例採用 cmd 語法。先依實際路徑設定變數（優先沿用 `AZP_DATA_DIR`，未設定時使用預設資料目錄）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "BASE=C:/AzurPromilia/AzurPromilia_Game"
    set "TGT=C:/AzurPromiliaGlobal/AzurPromilia_TC_game"

### 6.1 檢查環境

    python -m azp detect
    python -m azp check --base "%BASE%" --target "%TGT%"

出現致命檢查項時請先排除，勿繼續寫入。

### 6.2 取得清單

    python -m azp manifests --out "%OUT%" --region cn --region global --force

清單位於 `%OUT%\cn\` 與 `%OUT%\global\`。介面失敗時先檢查 `regions` 設定、啟動器辨識與網路連線。

### 6.3 產生計畫

    python -m azp plan --out "%OUT%" --base cn --target global

預設產生 `%OUT%\plan_cn_to_global.csv`，可用 `--csv` 指定其他檔案。獨立 `plan` 的 `--dry-run` 不會改變其只寫計畫、不動用戶端資料夾的行為。

### 6.4 建立硬連結

    python -m azp link --plan "%OUT%/plan_cn_to_global.csv" --base "%BASE%" --target "%TGT%"

可先加 `--dry-run` 檢視執行預覽。正式執行會寫入目標區並建立帳本。

### 6.5 下載差異

    python -m azp fetch --plan "%OUT%/plan_cn_to_global.csv" --target "%TGT%" --workers 16

下載支援斷點續傳與逐檔內容校驗。中斷後使用相同指令繼續即可，勿更換計畫或目標資料夾。

### 6.6 寫入啟動器索引

    python -m azp finalize --target "%TGT%" --manifest "%OUT%/global/manifest.json" --index-csv "%OUT%/global/index.csv" --paths-from "%BASE%"

Manjuu 系用戶端需要 `--index-csv`，會寫入 `_index/version`、版本索引與路徑檔。

### 6.7 校驗

    python -m azp verify --manifest "%OUT%/global/manifest.json" --dir "%TGT%" --sample 20

最後開啟目標區官方啟動器，再執行一次其內建校驗或修復。

## 7. 日服的特殊規則

日服用戶端資料夾名稱必須為 `AZUPRO_JP`，遊戲檔案直接位於該層。日服使用 CRC64，Manjuu 系使用 MD5，兩者校驗值字串不能直接比對。

抓取日服清單需要簽章材料。預設從本機 Yostar 啟動器資源檔中讀取，亦可透過 `AZP_YOSTAR_SALT` 提供。切勿將該值寫入儲存庫、文件、日誌或問題回報。

分步範例：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "BASE=C:/AzurPromilia/AzurPromilia_Game"
    set "JP=C:/AZUPRO_JP"

    python -m azp manifests --out "%OUT%" --region cn --region jp
    python -m azp plan --out "%OUT%" --base cn --target jp --base-dir "%BASE%"
    python -m azp link --plan "%OUT%/plan_cn_to_jp.csv" --base "%BASE%" --target "%JP%"
    python -m azp fetch --plan "%OUT%/plan_cn_to_jp.csv" --target "%JP%"
    python -m azp finalize --target "%JP%" --manifest "%OUT%/jp/manifest.json"
    python -m azp verify --manifest "%OUT%/jp/manifest.json" --dir "%JP%" --sample 20

注意事項：

- 跨區服計畫的 `--base-dir` 用於實際計算同名同大小檔案的內容校驗值，不可省略。
- `--trust-names` 會略過跨校驗方式的內容核對，僅在明確接受誤判風險時使用。
- `quickstart` 缺少可用 7za 時會提前中止；分步 `plan` 無法核實內容時會將相關檔案改列為下載。
- 日服 `finalize` 寫入 `manifest.json` 與 `game-launcher-config.json`，不使用 `--index-csv`。
- CRC64 快取位於資料目錄的 `cache/crc64.json`。

以日服為來源新增其他區時，同樣須在 `plan` 中以 `--base-dir` 指定日服用戶端資料夾。

## 8. 新增第三個區

新增第三個區與第二個區流程相同：任選一個已完整安裝的區作為來源，重新抓清單、算計畫並執行。各區保留獨立資料夾，所有需要互相硬連結的目錄須位於同一磁碟分割區。

例如以台服為來源新增日服：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "GL=C:/AzurPromiliaGlobal/AzurPromilia_TC_game"
    set "JP=C:/AZUPRO_JP"

    python -m azp manifests --out "%OUT%" --region global --region jp
    python -m azp plan --out "%OUT%" --base global --target jp --base-dir "%GL%"
    python -m azp link --plan "%OUT%/plan_global_to_jp.csv" --base "%GL%" --target "%JP%"
    python -m azp fetch --plan "%OUT%/plan_global_to_jp.csv" --target "%JP%"
    python -m azp finalize --target "%JP%" --manifest "%OUT%/jp/manifest.json"

用戶端更新後硬連結可能斷開。建議優先使用 `update-game` 原地更新並自動重新共享，或重新執行清單、計畫、連結與校驗，勿以搬移或改名資料夾的方式硬套。

## 9. CLI 指令參考

統一入口為 `python -m azp <指令>`；獨立打包版使用 `azp.exe <指令>`，安裝套件後也可使用 `azp <指令>`。查詢版本為 `python -m azp --version`。

| 指令 | 用途 | 主要參數 |
|---|---|---|
| `detect` | 偵測啟動器與遊戲資料夾 | `--root` 可重複 |
| `regions` | 檢視區服表與本機覆蓋 | 無 |
| `check` | 檢查環境、同磁碟、空間與硬連結 | `--base`、`--target`、`--manifest`、`--plan`、`--need` |
| `audit` | 唯讀統計各區用戶端硬連結共享與節省空間 | `--dir` 可重複（預設自動偵測全部） |
| `dedupe` | 對同磁碟多個已裝用戶端的啟動器清單檔案執行純本機硬連結去重 | `--dir` 可重複、`--base`、`--out`、`--dry-run`、`--yes` |
| `detach` | 將指定用戶端硬連結複製為獨立副本（先查空間） | `--target`、`--dry-run`、`--yes` |
| `manifests` | 取得官方逐檔清單 | `--region` 可重複、`--force`、`--out` |
| `plan` | 產生連結、複用與下載計畫 | `--base`、`--target`、`--local`、`--base-dir`、`--csv` |
| `link` | 依計畫建立硬連結 | `--plan`、`--base`、`--target`、`--local`、`--workers`、`--out`、`--dry-run` |
| `fetch` | 併發下載並校驗缺失檔案 | `--plan`、`--target`、`--workers`、`--out` |
| `finalize` | 寫入啟動器辨識的索引檔 | `--target`、`--manifest`、`--index-csv`、`--paths-from`、`--out` |
| `verify` | 檢查缺失、大小與內容校驗 | `--manifest`、`--dir`、`--sample`、`--out` |
| `update-game` | 原地更新至最新啟動器版本並與同磁碟其他區共享硬連結 | `--region`、`--target`、`--share`、`--no-share`、`--no-clean`、`--out`、`--dry-run` |
| `repair` | 只修復損毀或缺失檔案 | `--target`、`--manifest`、`--base`、`--full`、`--out`、`--dry-run` |
| `rollback` | 依帳本撤銷寫入 | `--target`、`--id`、`--out`、`--dry-run`、`--yes` |
| `journal-clean` | 清理寫入帳本及關聯備份（不動用戶端與 `cn_sources/`） | `--invalid`、`--id`、`--target`、`--all`、`--out`、`--dry-run`、`--yes` |
| `remove` | 刪除或移至資源回收筒 | `--target`、`--base`、`--dry-run`、`--trash`、`--yes` |
| `export` | 增量或完整匯出 | `--plan` 或 `--full`、`--source`、`--dest`、`--hardlink` |
| `import` | 從共享目錄匯入所需檔案 | `--plan`、`--source`、`--target`、`--dry-run` |
| `quickstart` | 互動式完整流程 | 見第 5 節 |
| `launch` | 直啟用戶端（可選先套用設定快照，供桌面捷徑呼叫） | `--target`、`--region`、`--profile`、`--out` |
| `gui` | 啟動本機圖形介面 | `--out`、`--port`、`--no-browser`、`--disconnect-timeout` |

`repair` 優先自來源區尋找同內容檔案並重建硬連結，找不到時才下載。`export` 必須明確指定 `--plan` 增量匯出或 `--full` 完整匯出。

## 10. 國服官服與 B 服切換

官服與 B 服的通路差異包含通路設定檔與登入組件。GUI 將其整合於同一個國服卡片管理，並具備：

- **雙特徵校驗**：同時比對 `app_config.dat` 與 `BLPlatform64` 資料夾，辨識異常混合狀態。
- **切換前自動保鮮**：切換前若目前通路狀態一致，會自動重新整理該通路來源快取，防止大版本更新後切回舊版 SDK。
- **極速差異同步**：`CefView`（約 250MB）指紋一致時略過重複複製，不一致時自動回退全量同步。

使用順序：

1. 在官服用戶端中點選「提取當前渠道源」。
2. 在 B 服用戶端中執行相同操作。
3. 退出遊戲與啟動器，選擇目標通路並確認切換。
4. 需還原時，使用對應通路備份。

通路來源保存在資料目錄的 `cn_sources/official/` 或 `cn_sources/bilibili/`，切換前備份位於 `backup/channel/`。這些目錄可能包含原始通路設定檔，請勿上傳至儲存庫或公開回報。

通路切換為 GUI 功能，無獨立 CLI 子指令。

## 11. 匯出、匯入與遷移

硬連結僅在本機生效，複製到其他磁碟或電腦後不會繼續共享資料區塊。

### 11.1 增量匯出

傳送端先初始化資料目錄變數 `OUT`（`--source` 須指向已裝好的目標區用戶端，例如國服到台服的計畫應從台服用戶端匯出）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    python -m azp export --plan "%OUT%/plan_cn_to_global.csv" --source "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dest "D:/handoff"

同分割區暫存可加 `--hardlink` 以減少額外空間佔用。匯出目錄中的 `_handoff.csv` 用於記錄交接資訊。

### 11.2 完整匯出

    python -m azp export --full --source "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dest "D:/AzurPromilia_TC_game"

完整匯出包含用戶端與對應啟動器索引。目標磁碟空間不足時請勿開始整目錄複製。

### 11.3 匯入

`export` 僅會輸出差異檔案與 `_handoff.csv`，不會自動複製計畫 CSV。請將傳送端產生的原始 `plan_cn_to_global.csv` 一併複製到接收端（例如放進接收端的 `%OUT%` 目錄或隨交接目錄一起分享），再將 `--plan` 指向該檔案（僅在接收端初始化 `OUT` 並不會自動產生計畫 CSV）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    python -m azp import --plan "%OUT%/plan_cn_to_global.csv" --source "//HOST/share/handoff" --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

確認無誤後移除 `--dry-run`。匯入僅處理計畫中需下載的部分，之後仍可用同一份計畫執行 `fetch` 補齊其他檔案。

## 12. 輸出與帳本

預設資料目錄位於 `%LOCALAPPDATA%\azurpromilia-switcher`（可透過 `AZP_DATA_DIR` 或 `--out` 覆蓋）。若程式旁偵測到舊版 `out/` 目錄，GUI 會彈窗提示一鍵遷移並自動修正歷史帳本中的備份路徑。以下路徑均相對資料目錄：

| 內容 | 位置 |
|---|---|
| Manjuu 清單與索引中繼檔 | `<區服>/manifest.json`、`packageconfig.json`、`index.raw`、`index.csv` |
| 日服清單 | `jp/manifest.json`、`manifest.raw.json` |
| 計畫表 | `plan_<來源區>_to_<目標區>.csv` |
| CRC64 快取 | `cache/crc64.json` |
| 寫入帳本 | `journal/*.json` |
| 覆蓋備份 | `backup/<時間>/` |
| 通路來源與備份 | `cn_sources/`、`backup/channel/` |
| 本機設定快照 | `profiles/<區服>/*.reg`（敏感，僅存本機） |
| 精靈、啟動器與版本紀錄 | `quickstart.json`、`launchers.json`、`versions.json` |

`link`、`fetch`、`finalize`、`repair`、`update-game`、精靈、GUI 主任務與 GUI 通路切換會依實際寫入產生帳本或備份。請勿清理後續修復與回溯仍需使用的資料目錄內容。

## 13. 回溯、刪除與硬連結管理

### 13.1 回溯

若 GUI 或 `quickstart` 使用了自訂 `--out` 目錄，執行指令列 `rollback` 時可直接傳入相同的 `--out`（或預先設定 `AZP_DATA_DIR`）。

先預覽：

    python -m azp rollback --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

確認刪除與還原數量後再正式回溯：

    python -m azp rollback --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --yes

可用 `--id` 指定帳本。回溯僅處理本工具紀錄的寫入；已被外部程式修改的檔案會保留。部分檔案無法處理時帳本會保留以便續處理。

清理不再需要的歷史帳本及關聯備份（預設清理失效帳本、無主覆寫備份及多餘舊通路備份並每通路保留最新 1 份；`--all` 會一併清空通路切換備份，絕不動用戶端檔案與通路源 `cn_sources/`；建議先 `--dry-run` 預覽）：

    python -m azp journal-clean --dry-run
    python -m azp journal-clean --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
    python -m azp journal-clean --id "20261201-120000-gui.json" --yes
    python -m azp journal-clean --all --dry-run

### 13.2 刪除預覽與資源回收筒

先評估共享關係：

    python -m azp remove --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --base "C:/AzurPromilia/AzurPromilia_Game" --dry-run

確認後移至資源回收筒：

    python -m azp remove --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --base "C:/AzurPromilia/AzurPromilia_Game" --trash --yes

之後可由 Windows 資源回收筒還原。注意：CLI 在移至資源回收筒失敗時預設可能退回為直接刪除；GUI 與重裝流程則採失敗即停止策略。執行前請務必確認提示中的處理方式與釋放空間。

`remove` 僅處理用戶端資料夾，不適用於解除安裝官方啟動器。

### 13.3 硬連結體檢、多端去重與安全解除

唯讀檢視所有已安裝用戶端的共享檔數、邏輯佔用、實體佔用與實際節省空間：

    python -m azp audit

若已獨立下載 2～3 個同磁碟用戶端，希望不重新下載、直接把重複的啟動器清單檔案替換為硬連結釋放空間（不觸碰遊戲內熱更新），請先預覽再執行：

    python -m azp dedupe --dry-run
    python -m azp dedupe --yes

可用 `--base` 指定優先保持唯讀的基準用戶端目錄，或用 `--dir` 手動指定參與去重的目錄。

若希望以官方啟動器執行大版本更新前，將某目標區的硬連結檔案複製為獨立副本，請先預覽新增空間需求：

    python -m azp detach --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

確認剩餘空間足夠後再正式執行（來源區全程唯讀不受影響）：

    python -m azp detach --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --yes

## 14. 故障排除

| 現象 | 處理方式 |
|---|---|
| 找不到啟動器 | 執行 `detect`；自訂位置用 GUI 手動加入，或對 `detect`/`quickstart` 傳 `--root`、`--launcher` |
| 只裝啟動器無法選為目標 | 更新至最新版並重新偵測；來源區仍須為完整用戶端 |
| 清單取得失敗 | 檢查 `regions`、網路、介面網域與對應啟動器；勿編造設定 |
| 日服缺少簽章材料 | 安裝日服啟動器，或設定 `AZP_YOSTAR_SALT`；勿從不可信來源取得 |
| 日服內容核對失敗 | 檢查 7za 是否可用，必要時設定 `AZP_7ZA`；勿直接用 `--trust-names` 掩蓋問題 |
| 硬連結跨磁碟失敗 | 將目標區移至與來源區相同的支援硬連結分割區 |
| 校驗發現缺失或內容不符 | 執行 `repair`，必要時加 `--full`，隨後重新 `verify` |
| 檔案被佔用 | 完全退出遊戲與啟動器後重試 |
| 資料夾名稱不符 | 使用清單要求的資料夾名稱，勿修改程式碼或隨意改名繞過 |
| 更新後連結斷開 | 使用 `update-game` 原地更新去重，或重新執行清單、計畫、連結與校驗 |
| 下載中斷 | 使用相同指令、計畫與目標資料夾繼續下載 |

修復指令範例：

    set "OUT=%LOCALAPPDATA%\azurpromilia-switcher"
    python -m azp repair --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --manifest "%OUT%/global/manifest.json" --base "C:/AzurPromilia/AzurPromilia_Game" --full
    python -m azp verify --manifest "%OUT%/global/manifest.json" --dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --sample 50

## 15. 開發、測試與打包

離線測試：

    python -m unittest discover -s tests -v
    node --check azp/ui/static/i18n.js
    node --check azp/ui/static/app.js
    node tests/ui_runtime.js
    python tests/gui_smoke.py --source

建置依賴：

    python -m pip install "pyinstaller==6.22.3" "pycryptodome==4.4.0"

單檔建置：

    python -m PyInstaller --noconfirm --clean --onefile --console --name azp --add-data "azp/ui/static;azp/ui/static" --add-data "azp/tools;azp/tools" --hidden-import Crypto.Cipher.AES --hidden-import Crypto.Util.Padding --hidden-import azp.ui.server --hidden-import azp.ui.backend --hidden-import azp.ui.jobs --hidden-import azp.ui.channels_swap --hidden-import azp.ui.plans run.py

打包後驗證：

    dist/azp.exe --version
    python tests/gui_smoke.py

CI 權威建置流程請見 [.github/workflows/build-exe.yml](../.github/workflows/build-exe.yml)。

## 16. 隱私與問題回報

- 切勿在儲存庫、Issue 或日誌中公開帳號、密碼、cookie、token、金鑰、鹽、`app_config.dat` 內容或 `profiles/` 本機登錄檔設定快照。
- 資料目錄、`regions.json`、通路來源與備份可能含本機路徑或通路設定，提交回報前請先檢查並去識別化（推薦使用 GUI「複製診斷資訊」按鈕）。
- 日服排錯可在去識別化後提供計畫表、清單與 CRC64 快取，切勿提供簽章材料。
- 匯出的用戶端檔案屬遊戲資源，僅限本機或有權使用的環境間傳輸。
- 授權範圍與第三方元件請見 [NOTICE](../NOTICE)。
