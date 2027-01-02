# 詳細マニュアル

[简体中文](manual.md) | [繁體中文](manual.zh-TW.md) | **日本語**

本マニュアルは、CLI 操作・ステップ実行・移行・エクスポート／インポート・トラブルシューティングを必要とする方向けの詳細ガイドです。クイックスタートは [README](../README.ja.md) を参照してください。

> 注：GUI は OS・ブラウザの言語設定を自動判定して表示します（簡体字中国語 / 繁体字中国語 / 日本語対応、上部バーで手動切替可能）。CLI の標準出力は簡体字中国語です。ビルド済み実行ファイルを使う場合、以下の `python -m azp` はすべて `azp.exe` に読み替えて実行できます。

## 1. 仕組みと安全境界

本ツールは各リージョンの公式ランチャー API からファイル単位のマニフェスト（相対パス・サイズ・ハッシュ値・ダウンロード URL）を取得し、ソースとターゲットを比較して以下の計画を作成します。

| 計画項目 | 意味 |
|---|---|
| `link` | ソースリージョンの同一ファイルへハードリンクを作成 |
| `link_local` | 追加指定したローカルディレクトリから同一ファイルを再利用 |
| `ready` | ターゲット側に同サイズのファイルが既に存在するためダウンロードをスキップ |
| `download` | ターゲット側に不足・不一致があるファイルをダウンロード |

実行フェーズでは、ハードリンク作成 → 差分ダウンロード → ランチャー用インデックス書き込み → サンプル検証 → 必要に応じた修復、の順に処理します。`ready` は計画段階でのサイズ一致チェックであり、内容の整合性は後続の検証／修復で確認されます。

安全境界：

- ソースリージョンは読み取り専用であり、通常の書き込みはすべてターゲット側のみに行われます。
- 公式ランチャーのマニフェスト記載ファイルのみを比較・検証し、ゲーム内ホットアップデート等のマニフェスト外ファイルは原則触れません。
- ソースとターゲットは同一パスまたは親子（包含）関係にできません。
- ハードリンクにはソースとターゲットが同一の NTFS または ReFS ボリューム上にあることが必須です。
- ハードリンクは同一のデータ実体を共有するため冗長性はなく、共有ファイルが破損すると関連する全リージョンに影響します。
- 操作前にゲーム本体およびランチャーを完全に終了し、複数リージョンを同時に起動しないでください。

## 2. 環境要件

| 項目 | 要件 |
|---|---|
| OS | Windows（実クライアント操作は Windows のみ対応） |
| Python | ソース実行は 3.10 以上。ビルド済み `azp.exe` は Python 不要 |
| ファイルシステム | ソースとターゲットが同一の NTFS / ReFS ボリューム |
| 空き容量 | 計画に表示される増加容量以上＋今後のアップデート用余白 |
| AES バックエンド | `pycryptodome`、または PATH 上の `openssl` |
| 日本版 CRC64 | 同梱の `azp/tools/7za.exe`（環境変数 `AZP_7ZA` で指定可） |
| ネットワーク | 対象リージョンの公式 API および CDN へ接続できること |

ソース実行時の依存パッケージ導入：

    python -m pip install -r requirements.txt

環境チェック：

    python -m azp check

ソースとターゲットを指定すると、同一ボリューム・空き容量・最大パス長・ハードリンク作成可否も実測確認します：

    python -m azp check --base "C:/AzurPromilia/AzurPromilia_Game" --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game"

## 3. リージョン・ディレクトリ名・カスタム設定

| コード | リージョン | 識別子 | クライアントフォルダ名 |
|---|---|---|---|
| `cn` | 中国大陸版（公式） | `354/C000` | `AzurPromilia_Game` |
| `bili` | 中国大陸版（bilibili） | `354/C001` | `AzurPromilia_Game` |
| `global` | 中国台湾版（繁体字版） | `434/C500` | `AzurPromilia_TC_game` |
| `jp` | 日本版（Yostar） | `AZUPRO_JP` | `AZUPRO_JP`（大文字・小文字を区別） |

ターゲットディレクトリ名は公式マニフェストとランチャー仕様で決まっているため、エラー回避目的で勝手にリネームしないでください。

リポジトリルートの `regions.json`（書式は [regions.example.json](../regions.example.json)）または環境変数 `AZP_REGIONS` でチャネル定義を追加・上書きできます。未登録チャネルは検出のみ可能で、マニフェスト取得には実際の `app_id`・`channel_codes`・`domains` の設定が必要です。

現在のリージョン表を確認：

    python -m azp regions

## 4. グラフィカルインターフェース（GUI）

### 4.1 起動と検出

`azp.exe` または `start-gui.cmd` をダブルクリックするか、以下を実行します：

    python -m azp gui

サーバーは `127.0.0.1` のみにバインドし、ランダムポートで起動して既定のブラウザを開きます。ページおよび POST API はランダムトークンで保護されています。すべてのブラウザタブを閉じて 5 秒経過するとサーバーとコンソールが自動終了します（バックグラウンドタスク実行中は完了後に自動終了）。コンソールで `Ctrl+C` を押して手動終了することもできます。

主なオプション：

    python -m azp gui --port 8790
    python -m azp gui --no-browser
    python -m azp gui --disconnect-timeout 0
    python -m azp gui --out "D:/azp-data"

カスタムパスに入れたランチャーが自動検出されない場合は、「启动器装在其他位置？」からランチャー exe・バージョンフォルダ・インストールルートを追加します。設定はデータディレクトリの `launchers.json`（既定は `%LOCALAPPDATA%\azurpromilia-switcher\launchers.json`）に保存されます。

### 4.2 計画と実行

1. 導入済みクライアントカードで「用作源区（ソースとして使用）」をクリックします。
2. ターゲットリージョンを選び、ターゲットディレクトリを確認・指定します（「浏览…」でネイティブダイアログを利用可能）。
3. 帯域制御やプロキシが必要な場合は「ダウンロード設定」を展開し、並列数・速度制限・プロキシ設定（システムプロキシ / 直接接続 / カスタム HTTP・SOCKS5 プロキシ、CLI では `AZP_PROXY` 環境変数対応）および「ダウンロード前に最速 CDN を自動選択」を設定できます。「プロキシ・CDN テスト」で応答速度を事前確認可能です。
4. 「计算计划（計画を計算）」をクリックします。
5. ファイル数・ダウンロード量・増加容量・パス・環境チェックを確認します。
6. 問題なければ「开始执行（実行開始）」をクリックします。

GUI 実行では確定済みのワンタイム計画スナップショットを使用します。ソース・ターゲット・パスを変更した場合は計画を再計算してください。

### 4.3 ゲーム起動とユーティリティ

右側の「启动游戏（ゲーム起動）」パネルでは以下を利用できます：

- 公式ランチャーを経由せず導入済みクライアントを直接起動。起動中は自動的に「停止」ボタンへ切り替わり（必要に応じて UAC 昇格で強制終了）、切替やメンテナンス書き込み操作をロックして多重起動を防止します。
- クイックフォルダボタン：ゲームルートディレクトリに加え、`_index/paths` から展開したスクリーンショット・ゲームログ・クラッシュログのフォルダをワンクリックで開けます。
- 折りたたみパネル「起動引数と設定スナップショット」：Unity のボーダーレスウィンドウ（`-popupwindow`）、解像度指定、追加引数を設定できるほか、リージョンごとのローカルレジストリ設定スナップショット（対象クライアントの `*_Data/app.info` から実際のレジストリキーを自動判定し、データディレクトリ内 `profiles/` に保存）の保存・適用・削除と、「デスクトップショートカット作成」（選択中スナップショットの自動適用を連動可能）に対応します。
- 導入済みクライアントのローカルバージョン変化を検出した場合、上部に通知バーを表示してハードリンク再同期やチャネルソース更新を促します。

### 4.4 メンテナンス機能

- 更新プレビュー／「游戏更新到最新版（最新版へ更新）」：公式ランチャー最新マニフェストに沿ってインプレース更新し、同ボリューム他リージョンとのハードリンク共有・重複排除、旧バージョン不要ファイルの整理、最新インデックス書き込みを行います（ゲーム内ホットアップデートは触れません）。
- ハードリンク診断（全体共有数と節約容量の読み取り専用計測）、複数クライアント重複排除（同一ドライブの導入済みクライアントでランチャー一覧内の同一ファイルをローカルのみでハードリンク置換、ダウンロード・ホットアップデート非干渉）、およびハードリンク解除のプレビュー／実行（空き容量を事前確認した上で共有ファイルを独立コピーへ原子置換）。
- サンプル検証・全量検証、マニフェスト修復・全量修復、マニフェスト再取得。
- ジャーナルのロールバック事前確認／実行、クライアント削除プレビュー／ゴミ箱移動、ジャーナル整理（無効・重複バックアップ、選択分、対象フォルダ、全履歴をプレビュー後に削除、`cn_sources/` は保持）。
- 中国大陸版チャネルソースの抽出と公式 ↔ bilibili 切替。
- LAN クイック転送：対象フォルダを 6 桁 PIN 保護の読み取り専用 LAN 共有として公開し（公式ランチャー一覧内ファイルとインデックスのみ）、同一 LAN 内の別 PC からアドレスと PIN を入力して受信可能（受信側は同ドライブの既存クライアントと一致するファイルをハードリンク再利用し差分のみ転送）。

## 5. CLI ウィザード（quickstart）

対話型ウィザードを起動：

    python -m azp quickstart

マニフェスト取得・計画・環境チェック・リンク・ダウンロード・インデックス書き込み・検証・必要修復までを一括実行します。前回の選択はデータディレクトリの `quickstart.json` に保存されます。

パスを指定してドライラン実行する例：

    python -m azp quickstart --base cn --target global --target-dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
    python -m azp quickstart --base cn --target jp --target-dir "C:/AZUPRO_JP" --dry-run

主なオプション：

| オプション | 説明 |
|---|---|
| `--base` / `--target` | ソースおよびターゲットのリージョンコード |
| `--target-dir` | ターゲットクライアントディレクトリ |
| `--launcher` | ランチャー exe・バージョンフォルダ・インストールルート・ゲームディレクトリを手動指定 |
| `--root` | ランチャー検索ルートを追加（複数指定可） |
| `--dry-run` | 計画と環境チェックのみ行い、クライアントには書き込まない |
| `--yes` | 対話確認をスキップ（既存ファイルがある場合は差分のみ補完） |
| `--reinstall` | 既存のターゲットディレクトリをゴミ箱へ移動してから再構築 |
| `--jobs` | ダウンロード並列数（既定 16） |
| `--sample` | 内容検証のサンプル数（既定 20） |
| `--force` | マニフェストを強制再取得 |
| `--out` | データディレクトリ（既定 `%LOCALAPPDATA%\azurpromilia-switcher`、`AZP_DATA_DIR` で上書き可） |

`--dry-run` でもマニフェスト・キャッシュ・計画表はデータディレクトリへ書き込まれますが、クライアントディレクトリは一切変更されません。

## 6. ステップ実行：中国大陸版から中国台湾版へ

以下は cmd 構文の例です。`AZP_DATA_DIR` が設定されていればそれを優先し、未設定時は既定のデータディレクトリを `OUT` に設定します：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "BASE=C:/AzurPromilia/AzurPromilia_Game"
    set "TGT=C:/AzurPromiliaGlobal/AzurPromilia_TC_game"

### 6.1 環境チェック

    python -m azp detect
    python -m azp check --base "%BASE%" --target "%TGT%"

致命的エラー（`[x]`）が出た場合は解消してから次へ進んでください。

### 6.2 マニフェスト取得

    python -m azp manifests --out "%OUT%" --region cn --region global --force

`%OUT%\cn\` と `%OUT%\global\` に保存されます。

### 6.3 計画作成

    python -m azp plan --out "%OUT%" --base cn --target global

既定で `%OUT%\plan_cn_to_global.csv` が生成されます（`--csv` で任意パスに変更可）。

### 6.4 ハードリンク作成

    python -m azp link --plan "%OUT%/plan_cn_to_global.csv" --base "%BASE%" --target "%TGT%"

`--dry-run` で事前確認が可能です。本実行時は書き込みジャーナルが記録されます。

### 6.5 差分ダウンロード

    python -m azp fetch --plan "%OUT%/plan_cn_to_global.csv" --target "%TGT%" --workers 16

レジュームと 1 ファイルごとのチェックサム検証に対応します。中断した場合は同じコマンド・同じ計画で再実行してください。

### 6.6 ランチャー用インデックス書き込み

    python -m azp finalize --target "%TGT%" --manifest "%OUT%/global/manifest.json" --index-csv "%OUT%/global/index.csv" --paths-from "%BASE%"

Manjuu 系クライアントでは `--index-csv` を指定し、`_index/version`・バージョンインデックス・`paths` を書き込みます。

### 6.7 検証

    python -m azp verify --manifest "%OUT%/global/manifest.json" --dir "%TGT%" --sample 20

最後にターゲット側の公式ランチャーを開き、ランチャー自身の整合性チェック／修復を 1 回実行してください。

## 7. 日本版（Yostar）特有のルール

日本版のクライアントフォルダ名は必ず `AZUPRO_JP`（大文字・小文字区別）とし、ゲームファイルはその直下に配置します。日本版マニフェストは CRC64、Manjuu 系は MD5 を使うため、ハッシュ文字列を直接比較できません。

日本版マニフェスト取得には署名用ソルトが必要です。既定ではローカルに導入済みの Yostar ランチャーのアーカイブから自動読み取りし、環境変数 `AZP_YOSTAR_SALT` でも指定できます。この値をリポジトリ・ドキュメント・ログ・Issue へ記載しないでください。

ステップ実行の例：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "BASE=C:/AzurPromilia/AzurPromilia_Game"
    set "JP=C:/AZUPRO_JP"

    python -m azp manifests --out "%OUT%" --region cn --region jp
    python -m azp plan --out "%OUT%" --base cn --target jp --base-dir "%BASE%"
    python -m azp link --plan "%OUT%/plan_cn_to_jp.csv" --base "%BASE%" --target "%JP%"
    python -m azp fetch --plan "%OUT%/plan_cn_to_jp.csv" --target "%JP%"
    python -m azp finalize --target "%JP%" --manifest "%OUT%/jp/manifest.json"
    python -m azp verify --manifest "%OUT%/jp/manifest.json" --dir "%JP%" --sample 20

注意点：

- ハッシュ方式が異なるリージョン間の `plan` では、実ファイルのハッシュ照合のため `--base-dir` が必須です。
- `--trust-names` は内容照合を省略するため、リスクを理解して明示的に許容する場合のみ使用してください。
- `quickstart` は利用可能な 7za が無い場合に事前停止します。単体の `plan` で照合不能なファイルはダウンロード対象へ振り分けられます。
- 日本版の `finalize` は `manifest.json` と `game-launcher-config.json` を書き込み、`--index-csv` は渡しません。
- CRC64 キャッシュはデータディレクトリの `cache/crc64.json` に保存されます。

日本版をソースとして他リージョンを追加する場合も、同様に `plan` へ `--base-dir` を指定してください。

## 8. 3 つ目のリージョンを追加する

2 つ目のリージョン追加と同じ手順で、完全インストール済みのいずれかのリージョンをソースとして計画・実行します。ハードリンクを共有する全ディレクトリは同一ボリューム上に配置してください。

中国台湾版をソースに日本版を追加する例：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "GL=C:/AzurPromiliaGlobal/AzurPromilia_TC_game"
    set "JP=C:/AZUPRO_JP"

    python -m azp manifests --out "%OUT%" --region global --region jp
    python -m azp plan --out "%OUT%" --base global --target jp --base-dir "%GL%"
    python -m azp link --plan "%OUT%/plan_global_to_jp.csv" --base "%GL%" --target "%JP%"
    python -m azp fetch --plan "%OUT%/plan_global_to_jp.csv" --target "%JP%"
    python -m azp finalize --target "%JP%" --manifest "%OUT%/jp/manifest.json"

クライアント更新後にハードリンクが外れた場合は、`update-game` でのインプレース更新＆重複排除、またはマニフェスト再取得からの再リンクを行ってください。

## 9. CLI コマンドリファレンス

共通エントリは `python -m azp <コマンド>`（独立版は `azp.exe <コマンド>`、パッケージ導入時は `azp <コマンド>`）。バージョン確認は `python -m azp --version` です。

| コマンド | 用途 | 主なオプション |
|---|---|---|
| `detect` | ランチャーとゲームディレクトリを検出 | `--root`（複数可） |
| `regions` | リージョン表とローカル上書き設定を表示 | なし |
| `check` | 環境・同一ボリューム・空き容量・ハードリンク確認 | `--base`、`--target`、`--manifest`、`--plan`、`--need` |
| `audit` | 各クライアントのハードリンク共有と節約容量を計測 | `--dir`（複数可・省略時は自動検出全体） |
| `dedupe` | 同ドライブの導入済み複数クライアントのランチャー一覧内ファイルをローカル重複排除 | `--dir`（複数可）、`--base`、`--out`、`--dry-run`、`--yes` |
| `detach` | 指定ディレクトリのハードリンクを独立コピーへ解除 | `--target`、`--dry-run`、`--yes` |
| `manifests` | 公式ファイル単位マニフェストを取得 | `--region`（複数可）、`--force`、`--out` |
| `plan` | リンク・再利用・ダウンロード計画を作成 | `--base`、`--target`、`--local`、`--base-dir`、`--csv` |
| `link` | 計画に従ってハードリンクを作成 | `--plan`、`--base`、`--target`、`--local`、`--workers`、`--out`、`--dry-run` |
| `fetch` | 不足ファイルを並列ダウンロード・検証 | `--plan`、`--target`、`--workers`、`--out` |
| `finalize` | ランチャー認識用インデックスを書き込み | `--target`、`--manifest`、`--index-csv`、`--paths-from`、`--out` |
| `verify` | 欠損・サイズ・チェックサムを検証 | `--manifest`、`--dir`、`--sample`、`--out` |
| `update-game` | 最新ランチャー版へインプレース更新し同ボリューム共有 | `--region`、`--target`、`--share`、`--no-share`、`--no-clean`、`--out`、`--dry-run` |
| `repair` | 破損・欠損ファイルのみ修復 | `--target`、`--manifest`、`--base`、`--full`、`--out`、`--dry-run` |
| `rollback` | ジャーナルに基づき書き込みを取り消し | `--target`、`--id`、`--out`、`--dry-run`、`--yes` |
| `journal-clean` | 書き込みジャーナルと不要なバックアップを整理（`cn_sources/` は保持） | `--invalid`、`--id`、`--target`、`--all`、`--out`、`--dry-run`、`--yes` |
| `remove` | クライアントを削除またはゴミ箱へ移動 | `--target`、`--base`、`--dry-run`、`--trash`、`--yes` |
| `export` | 差分または完全エクスポート | `--plan` または `--full`、`--source`、`--dest`、`--hardlink` |
| `import` | 共有ディレクトリから必要ファイルのみ取り込み | `--plan`、`--source`、`--target`、`--dry-run` |
| `quickstart` | 対話型一括ウィザード | 第 5 節参照 |
| `launch` | クライアントを直接起動（スナップショット適用対応・ショートカット用） | `--target`、`--region`、`--profile`、`--out` |
| `gui` | ローカル Web GUI を起動 | `--out`、`--port`、`--no-browser`、`--disconnect-timeout` |

`repair` はソース側に同一ハッシュのファイルがあればハードリンク再作成を優先し、無い場合のみダウンロードします。`export` は `--plan`（差分）または `--full`（完全）のいずれかを明示指定します。

## 10. 中国大陸版公式 ↔ bilibili チャネル切り替え

中国大陸版公式と bilibili 版の違いはチャネル設定ファイルとログイン SDK です。GUI 上では同一の中国大陸版カード内で管理でき、以下の保護機能を備えています：

- **二重整合性チェック**：`app_config.dat` と `BLPlatform64` フォルダの両方を照合し、中途半端な混在状態を検出します。
- **切替前の自動鮮度更新**：現在のチャネル状態が正常な場合、切替前に現在のチャネルソースキャッシュを自動更新し、大型アップデート後の SDK ダウングレードを防ぎます。
- **高速差分同期**：`CefView`（約 250MB）の指紋が一致する場合はコピーを省略し、不一致時は自動的に全量同期へフォールバックします。

手順：

1. 公式クライアント側で「提取当前渠道源（現在チャネルソースを抽出）」を実行します。
2. bilibili クライアント側でも同様に抽出します。
3. ゲームとランチャーを終了し、切替先チャネルを選択して確定します。
4. 元に戻したい場合は対応するチャネルバックアップから復元します。

抽出元はデータディレクトリの `cn_sources/official/`・`cn_sources/bilibili/`、バックアップは `backup/channel/` に保存されます。これらは機密なチャネル設定を含む可能性があるため、公開しないでください。チャネル切替は GUI 専用機能です。

## 11. エクスポート・インポートと移行

ハードリンクは同一 PC・同一ボリューム内でのみ有効であり、別ドライブや別 PC へコピーすると実体コピーになります。

### 11.1 差分エクスポート

送信側 PC でデータディレクトリ変数 `OUT` を初期化してから実行します（`--source` にはインストール済みのターゲット側クライアントを指定します。中国大陸版→中国台湾版の計画では中国台湾版クライアントを指定）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    python -m azp export --plan "%OUT%/plan_cn_to_global.csv" --source "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dest "D:/handoff"

同一パーティション内の一時出力では `--hardlink` により追加容量を抑えられます。出力先には受け渡し用の `_handoff.csv` が生成されます。

### 11.2 完全エクスポート

    python -m azp export --full --source "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dest "D:/AzurPromilia_TC_game"

ランチャー用インデックスを含めてクライアント全体を書き出します。出力先の空き容量を事前に確認してください。

### 11.3 インポート

`export` は差分ファイルと `_handoff.csv` のみを書き出し、計画 CSV 自体は自動コピーしません。送信側 PC で作成した元の `plan_cn_to_global.csv` も受信側 PC へ転送し（例：受信側の `%OUT%` フォルダや共有ディレクトリ内へ配置）、`--plan` にそのパスを指定してください（受信側で `OUT` を初期化するだけでは計画 CSV は生成されません）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    python -m azp import --plan "%OUT%/plan_cn_to_global.csv" --source "//HOST/share/handoff" --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

確認後 `--dry-run` を外して実行します。計画上のダウンロード対象のみを取り込み、残りは同じ計画で `fetch` できます。

## 12. データディレクトリとジャーナル

既定のデータディレクトリは `%LOCALAPPDATA%\azurpromilia-switcher`（`AZP_DATA_DIR` または `--out` で変更可能）です。実行ファイル横に旧版 `out/` がある場合は GUI が移行ダイアログを案内し、過去ジャーナル内のバックアップパスも自動補正します。

| 内容 | パス（データディレクトリ相対） |
|---|---|
| Manjuu 系マニフェスト・中間ファイル | `<リージョン>/manifest.json`、`packageconfig.json`、`index.raw`、`index.csv` |
| 日本版マニフェスト | `jp/manifest.json`、`manifest.raw.json` |
| 計画表 | `plan_<ソース>_to_<ターゲット>.csv` |
| CRC64 キャッシュ | `cache/crc64.json` |
| 書き込みジャーナル | `journal/*.json` |
| 上書きバックアップ | `backup/<日時>/` |
| チャネルソース・バックアップ | `cn_sources/`、`backup/channel/` |
| ローカル設定スナップショット | `profiles/<リージョン>/*.reg`（機密・ローカルのみ） |
| ウィザード・ランチャー・バージョン履歴 | `quickstart.json`、`launchers.json`、`versions.json` |

修復やロールバックに必要なため、データディレクトリ内のファイルはむやみに削除しないでください。

## 13. ロールバック・削除・ハードリンク管理

### 13.1 ロールバック

GUI や `quickstart` をカスタムの `--out` ディレクトリで起動した場合は、CLI の `rollback` でも同じ `--out` を直接指定（または `AZP_DATA_DIR` を設定）してください。

まずドライランで確認：

    python -m azp rollback --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

削除・復元件数を確認後、本実行します：

    python -m azp rollback --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --yes

`--id` で特定のジャーナルを指定できます。外部から変更されたファイルは保護して残します。

不要になったジャーナル履歴とバックアップをまとめて整理する場合（既定では無効ジャーナル・孤立バックアップ・重複した旧チャネルバックアップを整理し各チャネル最新 1 件を保持、`--all` はチャネル切替バックアップも一括削除します。クライアント本体と `cn_sources/` は保持されます。先に `--dry-run` で確認してください）：

    python -m azp journal-clean --dry-run
    python -m azp journal-clean --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
    python -m azp journal-clean --id "20261201-120000-gui.json" --yes
    python -m azp journal-clean --all --dry-run

### 13.2 削除プレビューとゴミ箱移動

共有状況と実際に解放される容量を確認：

    python -m azp remove --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --base "C:/AzurPromilia/AzurPromilia_Game" --dry-run

確認後にゴミ箱へ移動：

    python -m azp remove --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --base "C:/AzurPromilia/AzurPromilia_Game" --trash --yes

注意：CLI の `remove --trash` はゴミ箱移動に失敗した場合、既定では直接削除へフォールバックする場合があります。GUI および再インストール処理は失敗時即時停止です。`remove` はクライアント本体フォルダ専用であり、公式ランチャーのアンインストールには使用しないでください。

### 13.3 ハードリンク診断・複数クライアント重複排除・安全な解除

導入済み全クライアントの共有状況と節約容量を計測：

    python -m azp audit

すでに同一ドライブ上へ 2〜3 リージョン分のクライアントを別々にダウンロード済みの場合、再ダウンロードせずに公式ランチャー一覧内の同一ファイルをハードリンクへ置換して容量を節約できます（ゲーム内ホットアップデートは触れません）。まずドライランで確認してから実行します：

    python -m azp dedupe --dry-run
    python -m azp dedupe --yes

`--base` で読み取り専用として優先保持する基準クライアントを指定でき、`--dir` で対象フォルダを明示指定することもできます。

公式ランチャーで大型アップデートを行う前などに、特定ターゲットのハードリンクを独立ファイルへ複製したい場合は、まず必要容量をプレビューします：

    python -m azp detach --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

空き容量が十分であることを確認してから実行します（ソースリージョンは一切変更されません）：

    python -m azp detach --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --yes

## 14. トラブルシューティング

| 症状 | 対処法 |
|---|---|
| ランチャーが見つからない | `detect` を実行。カスタム配置の場合は GUI から手動追加するか、`--root`／`--launcher` を指定 |
| ランチャーのみ導入でターゲットに選べない | 最新版へ更新して再検出。ソース側は完全インストール済みである必要あり |
| マニフェスト取得に失敗する | `regions` 設定・ネットワーク・対象ランチャーを確認（設定値を推測で書き換えない） |
| 日本版の署名ソルトが見つからない | 日本版公式ランチャーを導入するか `AZP_YOSTAR_SALT` を設定 |
| 日本版のハッシュ照合に失敗する | 7za の利用可否を確認し必要なら `AZP_7ZA` を設定 |
| 別ボリュームでハードリンク不可 | ターゲットをソースと同一の NTFS/ReFS ボリュームへ移動 |
| 検証で欠損や不一致が出る | `repair`（必要なら `--full`）を実行後、`verify` で再確認 |
| ファイルが使用中 | ゲーム本体とランチャーを完全に終了してから再試行 |
| フォルダ名不一致 | マニフェスト指定のフォルダ名を使用（改名による回避は不可） |
| アプデ後にリンクが切れた | `update-game` でインプレース更新＆重複排除、または再計画・再リンク |
| ダウンロードが中断した | 同じコマンド・計画・ターゲットでそのまま再実行 |

修復コマンド例：

    set "OUT=%LOCALAPPDATA%\azurpromilia-switcher"
    python -m azp repair --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --manifest "%OUT%/global/manifest.json" --base "C:/AzurPromilia/AzurPromilia_Game" --full
    python -m azp verify --manifest "%OUT%/global/manifest.json" --dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --sample 50

## 15. 開発・テスト・ビルド

オフラインテスト：

    python -m unittest discover -s tests -v
    node --check azp/ui/static/i18n.js
    node --check azp/ui/static/app.js
    node tests/ui_runtime.js
    python tests/gui_smoke.py --source

ビルド依存パッケージ：

    python -m pip install "pyinstaller==6.22.3" "pycryptodome==4.4.0"

単一実行ファイルビルド：

    python -m PyInstaller --noconfirm --clean --onefile --console --name azp --add-data "azp/ui/static;azp/ui/static" --add-data "azp/tools;azp/tools" --hidden-import Crypto.Cipher.AES --hidden-import Crypto.Util.Padding --hidden-import azp.ui.server --hidden-import azp.ui.backend --hidden-import azp.ui.jobs --hidden-import azp.ui.channels_swap --hidden-import azp.ui.plans run.py

ビルド後スモークテスト：

    dist/azp.exe --version
    python tests/gui_smoke.py

CI の公式ビルド定義は [.github/workflows/build-exe.yml](../.github/workflows/build-exe.yml) を参照してください。

## 16. プライバシーと不具合報告

- アカウント情報・パスワード・Cookie・トークン・鍵・ソルト・`app_config.dat` 内容・`profiles/` ローカル設定スナップショットは、リポジトリ・Issue・公開ログへ絶対に掲載しないでください。
- データディレクトリ、`regions.json`、チャネルソース・バックアップにはローカルパスや設定が含まれる場合があるため、報告前に必ず確認・マスクしてください（GUI の「复制诊断信息（診断情報をコピー）」ボタンの利用を推奨）。
- 日本版の切り分け時は、署名材料を除いた計画表・マニフェスト・CRC64 キャッシュをマスクの上で共有できます。
- エクスポートしたクライアントファイルはゲームデータであり、ご自身の利用範囲内でのみ扱ってください。
- ライセンスおよびサードパーティ表記は [NOTICE](../NOTICE) を参照してください。
