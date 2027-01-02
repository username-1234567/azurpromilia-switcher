# AGENT.md

面向终端用户 AI agent 的 `azurpromilia-switcher` 操作规范。目标是在执行客户端切换、原地更新、硬链接体检/解绑、修复、导出或删除时保持源区安全、操作可解释、结果可回退。

本文件随 Release 与 `azp.exe` 一并发布。信息不足或路径不确定时必须停止并询问用户。下文命令默认使用独立可执行文件 `azp.exe`（已内置依赖，无需 Python 或 7-Zip）；若从源码运行，将 `azp.exe` 替换为 `python -m azp` 即可。

默认数据目录为 `%LOCALAPPDATA%\azurpromilia-switcher`（可用环境变量 `AZP_DATA_DIR` 或命令行 `--out` 自定义）。

## 1. 不可违反的规则

- **源区只读**。所有写入必须指向目标区；`--base`、`--base-dir` 和源目录只用于读取。
- **不猜测路径**。先运行 `detect`，仍无法确定时向用户询问，不要通过反复尝试目录来猜测。
- **删除、回滚、清理账本、去重与解绑先预览**。`remove`、`rollback`、`journal-clean`、`dedupe`、`detach` 必须先执行 `--dry-run`，报告影响与空间变化并取得明确同意后才能正式执行。
- **不绕过确认**。非交互终端要求 `--yes` 时，不得通过管道输入或其他方式规避确认。
- **不修改游戏程序或注入进程**。不得改 `GameAssembly.dll` 或游戏资源包，不得进行 ACE 对抗操作。
- **不泄露敏感信息**。不得在日志、聊天或 Issue 中暴露账号、cookie、token、密钥、盐、`app_config.dat` 内容、本地配置快照（`profiles/`）或未经脱敏的数据目录文件。
- **不伪造配置**。不得编造区服域名、日服签名材料或清单内容。
- **限制失败重试**。同一失败最多重试两次；仍失败即停止并保留原始错误输出。

## 2. 当前区服与目录

| 代号 | 区服 | 标识 | 客户端目录名 |
|---|---|---|---|
| `cn` | 国服官服 | `354/C000` | `AzurPromilia_Game` |
| `bili` | 哔哩哔哩服 | `354/C001` | `AzurPromilia_Game` |
| `global` | 台服 | `434/C500` | `AzurPromilia_TC_game` |
| `jp` | 日服 Yostar | `AZUPRO_JP` | `AZUPRO_JP`，大小写敏感 |

目录名由清单和启动器配置决定，不得自行改名以绕过校验。官服与 B 服共用目录名，两者的渠道热切换（提取、备份、切换）以及本地配置快照管理通过 GUI（`azp.exe gui`）完成，没有独立 CLI 子命令。

自定义区服配置见 `regions.example.json`，也可由 `AZP_REGIONS` 指定。未匹配渠道只能检测，不能抓清单。

## 3. 实际客户端操作前的环境确认

在工具所在目录执行：

    azp.exe --version
    azp.exe detect
    azp.exe regions

要求：

- Windows；独立 `azp.exe` 无需 Python（源码运行需要 Python 3.10+、`pycryptodome` 或 `openssl`、以及日服核对所需的 7za）。
- 四个内置区服均有有效定义。
- `detect` 至少识别一个启动器；源区必须有完整游戏目录。
- 源区与目标区位于同一个支持硬链接的 NTFS/ReFS 卷。

任一必要条件不满足时停止，报告原始输出，不要继续写入客户端。

## 4. 日服附加约束

- 目标目录名必须为 `AZUPRO_JP`，游戏文件直接位于该层。
- 日服清单默认从本机 Yostar 启动器读取签名材料，也可由用户设置 `AZP_YOSTAR_SALT`。不得联网寻找、猜测或写死该值。
- Manjuu 系使用 MD5，日服使用 CRC64。涉及日服的 `plan` 必须通过 `--base-dir` 指定源客户端目录，以实际计算同名同大小文件的校验值。
- `--trust-names` 会跳过跨校验方式的内容核对，只有用户明确接受风险时才可使用。
- `quickstart` 缺少可用 7za 时会提前停止。独立 `plan` 无法核实内容时会将相关文件按下载处理，不得把它描述为已完成内容比对。
- 日服 `finalize` 只传 `--target` 与 `--manifest`，写入 `manifest.json` 和 `game-launcher-config.json`，不传 `--index-csv`。

## 5. 标准分步流程

以下以国服到台服为例（cmd 语法，优先沿用已设置的 `AZP_DATA_DIR`）：

    if defined AZP_DATA_DIR (set "OUT=%AZP_DATA_DIR%") else (set "OUT=%LOCALAPPDATA%\azurpromilia-switcher")
    set "BASE=C:/AzurPromilia/AzurPromilia_Game"
    set "TGT=C:/AzurPromiliaGlobal/AzurPromilia_TC_game"

按顺序执行并在每步检查结果：

| 步骤 | 命令 | 通过标准 |
|---|---|---|
| 1 | `azp.exe check --base "%BASE%" --target "%TGT%"` | 无致命检查项 |
| 2 | `azp.exe manifests --out "%OUT%" --region cn --region global --force` | 两区清单均成功生成 |
| 3 | `azp.exe plan --out "%OUT%" --base cn --target global` | 链接、下载和新增占用合理 |
| 4 | `azp.exe link --plan "%OUT%/plan_cn_to_global.csv" --base "%BASE%" --target "%TGT%"` | 失败数为 0 |
| 5 | `azp.exe fetch --plan "%OUT%/plan_cn_to_global.csv" --target "%TGT%" --workers 16` | 失败数为 0 |
| 6 | `azp.exe finalize --target "%TGT%" --manifest "%OUT%/global/manifest.json" --index-csv "%OUT%/global/index.csv" --paths-from "%BASE%"` | 索引写入成功 |
| 7 | `azp.exe verify --manifest "%OUT%/global/manifest.json" --dir "%TGT%" --sample 20` | 缺失、大小不符和抽检失败均为 0 |

切换到其他区时替换区服代号、计划名、清单路径和目标目录。目标为日服时按第 4 节调整。

`quickstart` 可以组合执行完整流程，但 agent 操作时优先分步，以便单独检查和重试。已知路径时可使用预演：

    azp.exe quickstart --base cn --target global --target-dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run

`--dry-run` 只写数据目录中的清单、缓存和计划，不写客户端目录。`--yes` 表示用户已经授权正式写入，不代表可以跳过第 6 节的首次链接确认。

原地更新已有客户端并与同盘其他区共享硬链接，可先预览再执行：

    azp.exe update-game --target "%TGT%" --dry-run

## 6. 确认、账本与备份

### 6.1 首次建立链接前

在正式 `link` 或等价组合流程之前，一次性报告：

- 源区和目标区的完整路径。
- 硬链接、复用、已就绪和下载的文件数。
- 下载量与新增占用。
- 目标目录是否已有内容。
- 是否需要额外备份。

获得明确同意后才正式执行。默认账本与覆盖备份不需要额外询问。

### 6.2 自动记录

| 机制 | 位置（相对数据目录） | 覆盖范围 |
|---|---|---|
| 写入账本 | `journal/*.json` | 本次新建或覆盖的文件 |
| 覆盖备份 | `backup/<时间>/` | 被覆盖的索引或其他受保护文件 |
| 渠道备份 | `backup/channel/` | 国服渠道切换前的原始文件 |
| 配置快照 | `profiles/<区服>/` | 本地注册表配置快照（敏感，仅存本机） |

`link`、`fetch`、`finalize`、`repair`、`update-game`、`quickstart`、GUI 主任务和 GUI 渠道切换会根据实际操作生成记录。不要清理后续修复或回滚仍需要的数据目录。

### 6.3 体检、去重、解绑、回滚与删除

只读硬链接体检：

    azp.exe audit

已有多个同盘客户端纯本地硬链接去重（仅比对各区启动器清单内文件，不下载、不碰热更新）：

    azp.exe dedupe --dry-run

报告参与去重的客户端、可去重文件数、预计释放空间及跨盘/缺清单跳过项；取得用户明确同意后才能加 `--yes` 正式执行（可用 `--base` 指定保持只读的源区客户端）。

解除硬链接（将共享文件复制为独立副本，供官方启动器独立更新前使用）：

    azp.exe detach --target "%TGT%" --dry-run

报告共享文件数、新增空间需求与磁盘可用空间；确认空间充足且用户明确同意后才能加 `--yes` 正式执行。

`rollback`：

    azp.exe rollback --target "%TGT%" --out "%OUT%" --dry-run

若此前通过 GUI、`quickstart`、`update-game` 或其他命令传入了自定义 `--out`，预览与执行 `rollback` 时传入同一 `--out`（或设置 `AZP_DATA_DIR`）即可命中同一份账本。报告将删除、还原和保留的数量，用户明确同意后才能加 `--yes` 正式执行。部分文件无法处理时保留账本，不要强行删除。

`journal-clean`（清理 `journal/*.json` 并一并清理对应备份，绝不动客户端文件与渠道源 `cn_sources/`；默认清理失效账本、无主覆盖备份及多余旧渠道备份并每渠道保留最新 1 份，也可指定 `--id`、`--target` 或 `--all`）：

    azp.exe journal-clean --out "%OUT%" --dry-run
    azp.exe journal-clean --target "%TGT%" --out "%OUT%" --dry-run

报告匹配条数与文件名并取得用户明确同意后，才能加 `--yes` 正式执行。

`remove`：

    azp.exe remove --target "%TGT%" --base "%BASE%" --dry-run

报告共享文件、独占文件和实际释放空间，并提供直接删除、移入回收站或取消的选择。用户未明确选择时不得执行。

注意：CLI 的 `remove --trash` 在回收站失败时默认可能回退为直接删除；GUI 和重装流程使用失败即停止策略。执行前必须说明这一差异。`remove` 只用于客户端目录，不能用于卸载启动器。

额外备份不得位于源区或目标区内部。整目录复制前先报告体积与目标剩余空间，空间不足时不要开始。

## 7. 执行期间

- 操作前确认游戏和启动器已经退出，不要同时运行两个区的客户端。
- 不要移动、改名或删除源区；这会破坏硬链接关系和后续修复来源。
- 不要手动复制、移动或改名来“协助”工具，避免链接、清单和索引状态不一致。
- 下载中断后使用相同命令、计划和目标目录继续，不要随意更换参数。
- 不要清理数据目录中的清单、计划、账本、缓存和备份。
- 文件被占用或读取失败时不能当成缺失文件直接重建。
- 大版本更新后优先使用 `update-game` 原地更新，或重新执行清单、计划、链接和校验，不要通过整目录改名适配。

## 8. 导出与迁移

- `export` 必须选择 `--plan` 增量导出或 `--full` 完整导出。
- 同分区暂存可使用 `--hardlink`；跨分区会退化为实际复制。
- 硬链接不会随迁移保留，目标机器需要真实文件数据。
- 导出文件属于游戏资源，不得发布到仓库或公开 Issue。
- `import` 先用 `--dry-run` 核对来源、计划和目标目录。

## 9. 汇报要求

每步只报告一行结论；失败时附必要原始错误。完成客户端操作后至少说明：

1. 目标目录和实际新增占用。
2. 最终校验结果。
3. 账本或备份位置，以及是否使用了回收站。
4. 下一步需要用目标区官方启动器完成一次校验或修复。
5. 任何未覆盖的真实场景或未完成的验证。
6. **问题与优化反馈提醒**：如果在操作或排查过程中发现了漏洞、程序 Bug、兼容性异常或其他可优化内容，务必在汇报中提醒使用者前往项目的 GitHub Issues（`https://github.com/username-1234567/azurpromilia-switcher/issues`）提交 Issue 反馈（可附带 GUI「复制诊断信息」生成的脱敏报告，切勿上传账号凭据、Cookie、密钥或本地配置快照）。
