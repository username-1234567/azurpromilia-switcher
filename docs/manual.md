# 详细使用手册

**简体中文** | [繁體中文](manual.zh-TW.md) | [日本語](manual.ja.md)

本文面向需要命令行、分步执行、迁移、导出导入或故障处理的用户。快速入门见 [README](../README.md)。

## 1. 工作原理与边界

工具从官方启动器接口获取逐文件清单，清单包含路径、大小、内容校验值和下载地址。比对源区与目标区清单后，生成以下计划项：

| 计划项 | 含义 |
|---|---|
| `link` | 从源区建立同内容文件的硬链接 |
| `link_local` | 从额外本地目录复用同内容文件 |
| `ready` | 目标区已有大小相符的文件，暂不重复下载 |
| `download` | 下载目标区缺失或需要替换的文件 |

执行阶段依次完成硬链接、差异下载、启动器索引写入、内容抽检和必要修复。`ready` 只代表计划阶段的大小检查，内容正确性由后续校验与修复确认。

安全边界：

- 源区只读，所有正常写入都指向目标区。
- 工具只按官方启动器清单比对与校验，默认不扫描或硬链接游戏内热更新等清单外文件。
- 源区与目标区不能相同，也不能互相包含。
- 硬链接要求源和目标位于同一个支持硬链接的 NTFS/ReFS 卷。
- 硬链接共享同一份数据块，不提供冗余；共享内容损坏会影响所有引用它的区。
- 操作前退出游戏和启动器，不要同时运行不同区的客户端。

## 2. 环境准备

| 项目 | 要求 |
|---|---|
| 操作系统 | Windows；实际客户端操作不支持其他平台 |
| Python | 源码运行需要 3.10+；打包后的 exe 不需要 Python |
| 文件系统 | 源区与目标区位于同一 NTFS/ReFS 卷 |
| 可用空间 | 至少覆盖计划显示的新增占用，并保留后续更新余量 |
| AES 后端 | `pycryptodome`，或 PATH 中可用的 `openssl` |
| 日服 CRC64 | 使用随附的 `azp/tools/7za.exe`，也可通过 `AZP_7ZA` 指定 |
| 网络 | 能访问对应区服的官方接口与 CDN |

安装源码依赖：

    python -m pip install -r requirements.txt

执行环境自检：

    python -m azp check

指定源区和目标区后，还会检查同卷、空间、路径长度和硬链接能力：

    python -m azp check --base "C:/AzurPromilia/AzurPromilia_Game" --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game"

## 3. 区服、目录与自定义配置

| 代号 | 区服 | 标识 | 客户端目录名 |
|---|---|---|---|
| `cn` | 国服官服 | `354/C000` | `AzurPromilia_Game` |
| `bili` | 哔哩哔哩服 | `354/C001` | `AzurPromilia_Game` |
| `global` | 台服 | `434/C500` | `AzurPromilia_TC_game` |
| `jp` | 日服 Yostar | `AZUPRO_JP` | `AZUPRO_JP`，大小写敏感 |

目标目录名由目标清单和启动器配置决定，不要为了规避错误而自行改名。

可通过项目根目录的 `regions.json` 扩展或覆盖渠道配置，格式见 [regions.example.json](../regions.example.json)。也可用 `AZP_REGIONS` 指定配置文件。未匹配到区服表的渠道可以被检测，但不能直接抓清单；应根据实际渠道补齐 `app_id`、`channel_codes` 和 `domains`，不要编造接口地址。

查看当前区服表：

    python -m azp regions

## 4. 图形界面

### 4.1 启动与检测

双击 `start-gui.cmd`，或执行：

    python -m azp gui

服务仅绑定 `127.0.0.1`，默认使用随机端口并打开系统浏览器。页面和 POST API 使用随机令牌。关闭所有浏览器页面超过 5 秒后将自动关闭服务与控制台（若有后台任务正在执行，则等待任务完成后再自动退出）；也可在启动窗口按 `Ctrl+C` 手动停止。

可选参数：

    python -m azp gui --port 8790
    python -m azp gui --no-browser
    python -m azp gui --disconnect-timeout 0
    python -m azp gui --out "D:/azp-data"

检测不到自定义安装位置时，在「启动器装在其他位置？」中添加启动器 exe、版本目录或安装根。记录保存在数据目录的 `launchers.json`（默认 `%LOCALAPPDATA%\azurpromilia-switcher\launchers.json`）。

### 4.2 计划与执行

1. 在已安装客户端卡片中点击「用作源区」。
2. 选择目标区，核对或填写目标目录（可点「浏览…」调用原生目录选择框）。
3. 如有带宽或代理需求，展开「下载设置」配置并发数、限速、代理模式（跟随系统代理 / 直连 / 自定义 HTTP 或 SOCKS5 代理，CLI 可用 `AZP_PROXY` 环境变量）以及「下载前自动测速选择最快 CDN」，可点「测试代理与 CDN」验证连通性与延迟。
4. 点击「计算计划」。
5. 核对文件数量、下载量、新增占用、目录和环境检查。
6. 确认后点击「开始执行」。

GUI 执行使用已确认的一次性计划快照；修改源区、目标区或目录后，应重新计算计划。执行过程中可查看阶段、进度和日志，并在阶段边界请求取消。

### 4.3 启动游戏与常用工具

右侧「启动游戏」面板支持：

- 免启动器直接启动已安装客户端，游戏运行期间自动切换为「停止」按钮（必要时通过 UAC 提权结束进程）并锁定切服与维护写入操作。
- 常用目录快捷入口：一键打开游戏根目录，以及从 `_index/paths` 解析出的截图、游戏日志与崩溃日志目录。
- 折叠区域「启动参数与配置快照」：可配置 Unity 无边框窗口（`-popupwindow`）、自定义分辨率与附加参数；支持按区服保存、应用和删除本地注册表配置快照（优先从对应客户端 `*_Data/app.info` 自动识别注册表键，快照存于数据目录 `profiles/`），并支持一键「生成桌面快捷方式」（可勾选联动当前选中快照，双击快捷方式自动切换快照并按设定参数直启游戏）。
- 检测到某区本地版本变化时，顶部会弹出可关闭的提醒条，提示核对共享硬链接或刷新渠道源。

### 4.4 维护功能

- 预览更新或「游戏更新到最新版」（原地更新旧文件、与同盘其他已装区共享/去重硬链接、清理旧版启动器废弃包、写入新版索引，不碰热更新）。
- 硬链接体检（只读统计各区总文件数、硬链接数、逻辑/物理占用与节省空间）、多端硬链接去重（纯本地比对同盘已装客户端的启动器清单内文件并原地替换为硬链接，不下载、不碰热更新）与预览/解除硬链接（先校验磁盘剩余空间，再将共享文件原子复制为独立副本）。
- 抽检或全量校验目录。
- 按清单修复，必要时执行全量修复。
- 重抓清单。
- 预览或执行最近/指定账本的回滚。
- 预览删除，或将客户端目录移入回收站。
- 清理账本（支持预览并按失效账本与冗余备份、选中单条、当前目录全部或全部历史账本一并清理对应备份，不动客户端文件与渠道源 `cn_sources/`）。
- 提取国服渠道源并切换官服/B 服。
- 局域网快传：把当前维护目录设为只读局域网分享源（6 位随机口令保护，仅暴露启动器清单内文件与索引），另一台同内网电脑填入地址与口令即可直连接收，接收端会自动复用本机同盘已有区服的硬链接并仅拉取差异文件。

维护目录必须能绑定到正确区服；无法识别时先重新检测或计算计划，不要手动指定不匹配的清单。

## 5. 命令行向导

启动交互式向导：

    python -m azp quickstart

向导覆盖清单获取、计划、环境检查、硬链接、下载、索引写入、校验和必要修复。上次选择保存在数据目录的 `quickstart.json`。

已知路径时可直接传参：

    python -m azp quickstart --base cn --target global --target-dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
    python -m azp quickstart --base cn --target jp --target-dir "C:/AZUPRO_JP" --dry-run

关键参数：

| 参数 | 作用 |
|---|---|
| `--base` / `--target` | 指定源区和目标区代号 |
| `--target-dir` | 指定目标客户端目录 |
| `--launcher` | 手动指定启动器 exe、版本目录、安装根或游戏目录 |
| `--root` | 增加启动器扫描根目录，可重复 |
| `--dry-run` | 只生成计划并检查环境，不写客户端目录 |
| `--yes` | 跳过交互确认；目标已有内容时默认只补差异 |
| `--reinstall` | 将已有目标目录移入回收站后重装 |
| `--jobs` | 下载并发数，默认 16 |
| `--sample` | 内容抽检数量，默认 20 |
| `--force` | 强制重新获取清单 |
| `--out` | 数据目录，默认 `%LOCALAPPDATA%\azurpromilia-switcher`（可用 `AZP_DATA_DIR` 覆盖） |

`--dry-run` 仍会向数据目录写入清单、缓存或计划表，但不会向客户端目录写入文件。

## 6. 分步执行：国服到台服

以下示例使用 cmd 语法。先按实际路径设置变量（优先沿用 `AZP_DATA_DIR`，未设置时使用默认数据目录）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "BASE=C:/AzurPromilia/AzurPromilia_Game"
    set "TGT=C:/AzurPromiliaGlobal/AzurPromilia_TC_game"

### 6.1 检查环境

    python -m azp detect
    python -m azp check --base "%BASE%" --target "%TGT%"

出现致命检查项时先处理，不要继续执行写入。

### 6.2 获取清单

    python -m azp manifests --out "%OUT%" --region cn --region global --force

清单位于 `%OUT%\cn\` 和 `%OUT%\global\`。接口失败时先检查 `regions` 配置、启动器识别和网络。

### 6.3 生成计划

    python -m azp plan --out "%OUT%" --base cn --target global

默认生成 `%OUT%\plan_cn_to_global.csv`。可通过 `--csv` 指定其他计划文件。独立 `plan` 的 `--dry-run` 不会改变其只写计划、不写客户端目录的行为。

### 6.4 建立硬链接

    python -m azp link --plan "%OUT%/plan_cn_to_global.csv" --base "%BASE%" --target "%TGT%"

可先加 `--dry-run` 查看计划执行情况。正式执行会写入目标区并生成账本。

### 6.5 下载差异

    python -m azp fetch --plan "%OUT%/plan_cn_to_global.csv" --target "%TGT%" --workers 16

下载支持断点续传和逐文件内容校验。中断后使用相同命令继续，不要更换计划或目标目录。

### 6.6 写入启动器索引

    python -m azp finalize --target "%TGT%" --manifest "%OUT%/global/manifest.json" --index-csv "%OUT%/global/index.csv" --paths-from "%BASE%"

Manjuu 系客户端需要 `--index-csv`，写入 `_index/version`、版本索引和路径文件。

### 6.7 校验

    python -m azp verify --manifest "%OUT%/global/manifest.json" --dir "%TGT%" --sample 20

最后打开目标区官方启动器，再执行一次其内置校验或修复。

## 7. 日服的特殊规则

日服客户端目录名必须为 `AZUPRO_JP`，游戏文件直接位于该目录。日服使用 CRC64，Manjuu 系使用 MD5，不能直接比较两种校验值字符串。

抓取日服清单需要签名材料。默认从本机 Yostar 启动器的资源文件中读取，也可通过 `AZP_YOSTAR_SALT` 提供。不要把该值写入仓库、文档、日志或问题反馈。

分步示例：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "BASE=C:/AzurPromilia/AzurPromilia_Game"
    set "JP=C:/AZUPRO_JP"

    python -m azp manifests --out "%OUT%" --region cn --region jp
    python -m azp plan --out "%OUT%" --base cn --target jp --base-dir "%BASE%"
    python -m azp link --plan "%OUT%/plan_cn_to_jp.csv" --base "%BASE%" --target "%JP%"
    python -m azp fetch --plan "%OUT%/plan_cn_to_jp.csv" --target "%JP%"
    python -m azp finalize --target "%JP%" --manifest "%OUT%/jp/manifest.json"
    python -m azp verify --manifest "%OUT%/jp/manifest.json" --dir "%JP%" --sample 20

注意事项：

- 跨区服计划的 `--base-dir` 用于实际计算同名同大小文件的内容校验值，不能省略。
- `--trust-names` 会跳过跨校验方式的内容核对，只有明确接受误判风险时才使用。
- `quickstart` 在缺少可用 7za 时会提前停止；分步 `plan` 无法核实内容时会将相关文件按下载处理。
- 日服 `finalize` 写入 `manifest.json` 和 `game-launcher-config.json`，不使用 `--index-csv`。
- CRC64 缓存位于数据目录的 `cache/crc64.json`。

以日服为源添加其他区时，同样需要在 `plan` 中通过 `--base-dir` 指定日服客户端目录。

## 8. 添加第三个区

添加第三个区与添加第二个区相同：选择一个已经完整安装的区作为源，重新获取清单、计算计划并执行。每个区使用独立目录，所有需要互相硬链接的目录必须位于同一卷。

例如以台服为源添加日服：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "GL=C:/AzurPromiliaGlobal/AzurPromilia_TC_game"
    set "JP=C:/AZUPRO_JP"

    python -m azp manifests --out "%OUT%" --region global --region jp
    python -m azp plan --out "%OUT%" --base global --target jp --base-dir "%GL%"
    python -m azp link --plan "%OUT%/plan_global_to_jp.csv" --base "%GL%" --target "%JP%"
    python -m azp fetch --plan "%OUT%/plan_global_to_jp.csv" --target "%JP%"
    python -m azp finalize --target "%JP%" --manifest "%OUT%/jp/manifest.json"

客户端更新后，硬链接可能断开。优先使用 `update-game` 原地更新并自动重新共享，或重新执行清单获取、计划、链接和校验，不要通过移动或改名目录来适配。

## 9. CLI 命令参考

统一入口为 `python -m azp <命令>`；独立打包版使用 `azp.exe <命令>`，安装项目后也可使用 `azp <命令>`。全局版本查询为 `python -m azp --version`。

| 命令 | 用途 | 主要参数 |
|---|---|---|
| `detect` | 检测启动器与游戏目录 | `--root` 可重复 |
| `regions` | 查看区服表和本地覆盖 | 无 |
| `check` | 检查环境、同卷、空间和硬链接 | `--base`、`--target`、`--manifest`、`--plan`、`--need` |
| `audit` | 只读统计各区客户端硬链接共享与节省空间 | `--dir` 可重复（默认自动检测全部） |
| `dedupe` | 对同盘多个已装客户端的启动器清单文件执行纯本地硬链接去重 | `--dir` 可重复、`--base`、`--out`、`--dry-run`、`--yes` |
| `detach` | 将指定客户端硬链接复制为独立副本（先检查空间） | `--target`、`--dry-run`、`--yes` |
| `manifests` | 获取官方逐文件清单 | `--region` 可重复、`--force`、`--out` |
| `plan` | 生成链接、复用和下载计划 | `--base`、`--target`、`--local`、`--base-dir`、`--csv` |
| `link` | 按计划建立硬链接 | `--plan`、`--base`、`--target`、`--local`、`--workers`、`--out`、`--dry-run` |
| `fetch` | 并发下载并校验缺失文件 | `--plan`、`--target`、`--workers`、`--out` |
| `finalize` | 写启动器识别的索引文件 | `--target`、`--manifest`、`--index-csv`、`--paths-from`、`--out` |
| `verify` | 检查缺失、大小和内容校验 | `--manifest`、`--dir`、`--sample`、`--out` |
| `update-game` | 原地更新到最新启动器版本并与同卷其他区共享硬链接 | `--region`、`--target`、`--share`、`--no-share`、`--no-clean`、`--out`、`--dry-run` |
| `repair` | 只修复损坏或缺失文件 | `--target`、`--manifest`、`--base`、`--full`、`--out`、`--dry-run` |
| `rollback` | 按账本撤销写入 | `--target`、`--id`、`--out`、`--dry-run`、`--yes` |
| `journal-clean` | 清理写入账本及关联备份（不动客户端与 `cn_sources/`） | `--invalid`、`--id`、`--target`、`--all`、`--out`、`--dry-run`、`--yes` |
| `remove` | 删除或移入回收站 | `--target`、`--base`、`--dry-run`、`--trash`、`--yes` |
| `export` | 增量或完整导出 | `--plan` 或 `--full`、`--source`、`--dest`、`--hardlink` |
| `import` | 从共享目录导入所需文件 | `--plan`、`--source`、`--target`、`--dry-run` |
| `quickstart` | 交互式完整流程 | 见第 5 节 |
| `launch` | 直启客户端（可选先应用配置快照，供桌面快捷方式调用） | `--target`、`--region`、`--profile`、`--out` |
| `gui` | 启动本地图形界面 | `--out`、`--port`、`--no-browser`、`--disconnect-timeout` |

`repair` 优先从源区寻找同内容文件并重建硬链接，找不到时才下载。`export` 必须明确选择 `--plan` 增量导出或 `--full` 完整导出。

## 10. 国服官服与 B 服切换

官服和 B 服的渠道差异包括渠道配置与登录组件。GUI 将其放在同一个国服客户端卡片中管理，并支持：

- **双特征校验**：同时比对 `app_config.dat` 与 `BLPlatform64` 目录，识别半切换导致的混合异常态。
- **切换前自动保鲜**：切换前若当前渠道状态一致，自动刷新该渠道源缓存，防止官方大版本更新后切回旧版 SDK。
- **极速差异同步**：`CefView`（约 250MB）指纹一致时跳过重复拷贝，不一致时自动回退全量同步。

使用顺序：

1. 在官服客户端中选择「提取当前渠道源」。
2. 在 B 服客户端中执行同样操作。
3. 退出游戏和启动器，选择目标渠道并确认切换。
4. 需要还原时，使用对应渠道备份。

渠道源保存在数据目录的 `cn_sources/official/` 或 `cn_sources/bilibili/`，切换前备份位于 `backup/channel/`。这些目录可能包含原始渠道配置文件，不要上传到仓库或公开问题反馈。

渠道切换是 GUI 功能，没有独立的 CLI 子命令。

## 11. 导出、导入与迁移

硬链接仅在本机有效，复制到其他磁盘或机器后不会继续共享数据块。

### 11.1 增量导出

发送端先初始化数据目录变量 `OUT`（`--source` 需指向已装好的目标区客户端，例如国服到台服的计划应从台服客户端导出）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    python -m azp export --plan "%OUT%/plan_cn_to_global.csv" --source "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dest "D:/handoff"

同分区暂存可加 `--hardlink`，减少额外占用。导出目录中的 `_handoff.csv` 用于记录交接信息。

### 11.2 完整导出

    python -m azp export --full --source "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dest "D:/AzurPromilia_TC_game"

完整导出包含客户端及对应启动器索引。目标磁盘空间不足时不要开始整目录复制。

### 11.3 导入

`export` 只会输出差异文件与 `_handoff.csv`，不会自动复制计划 CSV。请将发送端生成的原始 `plan_cn_to_global.csv` 一并拷到接收端（例如放进接收端的 `%OUT%` 目录或随交接目录一起共享），再将 `--plan` 指向该文件（仅在接收端初始化 `OUT` 并不会自动生成计划 CSV）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    python -m azp import --plan "%OUT%/plan_cn_to_global.csv" --source "//HOST/share/handoff" --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

确认无误后去掉 `--dry-run`。导入只处理计划中需要下载的部分，之后仍可使用相同计划执行 `fetch` 补齐其他文件。

## 12. 输出与账本

默认数据目录位于 `%LOCALAPPDATA%\azurpromilia-switcher`（可通过 `AZP_DATA_DIR` 或 `--out` 覆盖）。若程序旁检测到旧版 `out/` 目录，GUI 会弹窗提示一键迁移并自动修正历史账本中的备份路径。以下路径均相对数据目录：

| 内容 | 位置 |
|---|---|
| Manjuu 清单与索引中间文件 | `<区服>/manifest.json`、`packageconfig.json`、`index.raw`、`index.csv` |
| 日服清单 | `jp/manifest.json`、`manifest.raw.json` |
| 计划表 | `plan_<源区>_to_<目标区>.csv` |
| CRC64 缓存 | `cache/crc64.json` |
| 写入账本 | `journal/*.json` |
| 覆盖备份 | `backup/<时间>/` |
| 渠道源与备份 | `cn_sources/`、`backup/channel/` |
| 本地配置快照 | `profiles/<区服>/*.reg`（敏感，仅存本机） |
| 向导、启动器与版本记录 | `quickstart.json`、`launchers.json`、`versions.json` |

`link`、`fetch`、`finalize`、`repair`、`update-game`、向导、GUI 主任务和 GUI 渠道切换会按实际写入生成账本或备份。不要清理后续修复和回滚仍需使用的数据目录内容。

## 13. 回滚、删除与硬链接管理

### 13.1 回滚

若 GUI 或 `quickstart` 使用了自定义 `--out` 目录，运行命令行 `rollback` 时可直接传入相同的 `--out`（或预先设置 `AZP_DATA_DIR`）。

先预览：

    python -m azp rollback --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

确认删除和还原数量后，再执行正式回滚：

    python -m azp rollback --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --yes

可用 `--id` 指定账本。回滚只处理本工具记录的写入；已经被外部程序再次修改的文件会保留。部分文件无法处理时账本会被保留，以便继续处理。

清理不再需要的历史账本及关联备份（默认清理失效账本、无主覆盖备份及多余旧渠道备份并每渠道保留最新 1 份；`--all` 会一并清空渠道切换备份，绝不动客户端文件与渠道源 `cn_sources/`；建议先 `--dry-run` 预览）：

    python -m azp journal-clean --dry-run
    python -m azp journal-clean --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
    python -m azp journal-clean --id "20261201-120000-gui.json" --yes
    python -m azp journal-clean --all --dry-run

### 13.2 删除预览与回收站

先评估共享关系：

    python -m azp remove --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --base "C:/AzurPromilia/AzurPromilia_Game" --dry-run

确认后移入回收站：

    python -m azp remove --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --base "C:/AzurPromilia/AzurPromilia_Game" --trash --yes

之后可从 Windows 回收站还原。注意：CLI 在移入回收站失败时默认可能回退为直接删除；GUI 和重装流程使用失败即停止的策略。执行前应确认提示中的实际处理方式和释放空间。

`remove` 只处理客户端目录，不用于卸载官方启动器。

### 13.3 硬链接体检、多端去重与安全解除

只读查看所有已安装客户端的共享文件数、逻辑占用、物理占用与实际节省空间：

    python -m azp audit

如果已经独立下载了 2～3 个同盘客户端，希望不重新下载、直接把重复的启动器清单文件替换为硬链接释放空间（不触碰游戏内热更新），先预览再执行：

    python -m azp dedupe --dry-run
    python -m azp dedupe --yes

可用 `--base` 指定优先保持只读的基准客户端目录，或用 `--dir` 手动指定参与去重的目录。

如果希望在用官方启动器执行大版本更新前，将某个目标区的硬链接文件复制为独立副本，先预览所需新增空间：

    python -m azp detach --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

确认磁盘可用空间充足后再正式执行（源区文件保持只读，不受影响）：

    python -m azp detach --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --yes

## 14. 故障处理

| 现象 | 处理方式 |
|---|---|
| 找不到启动器 | 运行 `detect`；自定义位置用 GUI 手动添加，或向 `detect`/`quickstart` 传 `--root`、`--launcher` |
| 只装启动器无法选作目标 | 更新到当前版本并重新检测；源区仍必须是完整客户端 |
| 清单获取失败 | 检查 `regions`、网络、接口域名和对应启动器；不要编造配置 |
| 日服缺少签名材料 | 安装日服启动器，或设置 `AZP_YOSTAR_SALT`；不要从不可信来源获取 |
| 日服内容核对失败 | 检查 7za 是否可用，必要时设置 `AZP_7ZA`；不要直接用 `--trust-names` 掩盖问题 |
| 硬链接跨卷失败 | 将目标区调整到与源区相同的支持硬链接的分区 |
| 校验发现缺失或内容不符 | 执行 `repair`，必要时加 `--full`，随后重新 `verify` |
| 文件被占用 | 完全退出游戏和启动器后重试 |
| 目录名不符 | 使用清单要求的目录名，不要修改代码或随意改名绕过 |
| 更新后链接断开 | 使用 `update-game` 原地更新去重，或重新执行清单获取、计划、链接和校验 |
| 下载中断 | 使用相同命令、计划和目标目录继续下载 |

修复命令示例：

    set "OUT=%LOCALAPPDATA%\azurpromilia-switcher"
    python -m azp repair --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --manifest "%OUT%/global/manifest.json" --base "C:/AzurPromilia/AzurPromilia_Game" --full
    python -m azp verify --manifest "%OUT%/global/manifest.json" --dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --sample 50

## 15. 开发、测试与打包

离线测试：

    python -m unittest discover -s tests -v
    node --check azp/ui/static/i18n.js
    node --check azp/ui/static/app.js
    node tests/ui_runtime.js
    python tests/gui_smoke.py --source

构建依赖：

    python -m pip install "pyinstaller==6.22.3" "pycryptodome==4.4.0"

单文件构建：

    python -m PyInstaller --noconfirm --clean --onefile --console --name azp --add-data "azp/ui/static;azp/ui/static" --add-data "azp/tools;azp/tools" --hidden-import Crypto.Cipher.AES --hidden-import Crypto.Util.Padding --hidden-import azp.ui.server --hidden-import azp.ui.backend --hidden-import azp.ui.jobs --hidden-import azp.ui.channels_swap --hidden-import azp.ui.plans run.py

打包后验证：

    dist/azp.exe --version
    python tests/gui_smoke.py

CI 的权威构建流程见 [.github/workflows/build-exe.yml](../.github/workflows/build-exe.yml)。

## 16. 隐私与发布反馈

- 不要在仓库、Issue 或日志中发布账号、密码、cookie、token、密钥、盐、`app_config.dat` 内容或 `profiles/` 本地注册表配置快照。
- 数据目录、`regions.json`、渠道源和备份可能包含本机路径或渠道配置，提交反馈前先检查并脱敏（推荐使用 GUI「复制诊断信息」按钮）。
- 日服排障可在脱敏后提供计划表、清单和 CRC64 缓存；不要提供签名材料。
- 导出的客户端文件属于游戏资源，仅在本机或你有权使用的环境之间传输。
- 许可范围和第三方组件见 [NOTICE](../NOTICE)。