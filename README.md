# azurpromilia-switcher

**简体中文** | [繁體中文](README.zh-TW.md) | [日本語](README.ja.md)

[![Release](https://img.shields.io/github/v/release/username-1234567/azurpromilia-switcher)](https://github.com/username-1234567/azurpromilia-switcher/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/username-1234567/azurpromilia-switcher/total)](https://github.com/username-1234567/azurpromilia-switcher/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/username-1234567/azurpromilia-switcher/build-exe.yml?branch=main)](https://github.com/username-1234567/azurpromilia-switcher/actions/workflows/build-exe.yml)
[![License](https://img.shields.io/github/license/username-1234567/azurpromilia-switcher)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)

面向 Windows 的《蓝色星原：旅谣》多区客户端共存工具。各区保留独立客户端目录，相同内容通过硬链接复用，只下载目标区缺少或不同的文件。

支持国服官服、哔哩哔哩服、台服和日服，提供本地图形界面与命令行两种使用方式。

## 核心特性

- **节省磁盘空间**：按官方逐文件清单比对内容，相同文件建立硬链接。
- **增量安装**：复用目标区已有文件，断点续传缺失文件，并逐文件校验下载结果。
- **可检查、可回退**：执行前展示计划与环境检查；写入操作生成账本和必要的覆盖备份。
- **多区与渠道管理**：支持三区共存，以及国服官服与哔哩哔哩服之间的渠道切换。
- **本地界面**：GUI 仅监听 `127.0.0.1`，页面和写操作接口使用随机令牌保护。
- 无需处理复杂环境依赖

## 快速开始

### 1. 准备环境

- 一个已经完整安装、可正常使用的客户端作为源区。
- 源区与目标区位于同一个支持硬链接的 **NTFS 或 ReFS 分区**。
- 足够的可用空间；实际新增占用以「计算计划」的结果为准。
- 源码运行需要 Python 3.10 或更高版本；使用打包后的 `azp.exe` 则不需要安装 Python。

目标区通常需要先安装对应的官方启动器，但不必先下载完整游戏。日服目标目录可以自行指定，名称必须是 `AZUPRO_JP`。

### 2. 启动界面

**方式一：直接运行 `azp.exe`（推荐）**

前往 [Releases](https://github.com/username-1234567/azurpromilia-switcher/releases/latest) 下载 `azp.exe` 双击运行，无需安装 Python 或 7-Zip。Release 同时附带 `azp.exe.sha256` 校验文件与 `AGENT.md`（可交给 AI 助手按规范代为操作）。

**方式二：从源码运行**

双击项目目录中的 `start-gui.cmd`，或在项目目录执行：

```
python -m azp gui
```

浏览器打开本地界面后，点击「重新检测」。未自动识别时，展开「启动器装在其他位置？」，添加启动器 exe 或安装目录。

### 3. 计算并执行计划

1. 在客户端卡片中选择源区。
2. 选择目标区并核对目标目录。
3. 点击「计算计划」，检查硬链接、复用、已就绪、下载量和新增占用。
4. 确认环境检查通过后，点击「开始执行」。
5. 完成后打开目标区官方启动器，再执行一次启动器自带的校验或修复。

计算计划不会向客户端目录写入文件；只有确认执行后才会建立链接、下载差异并写入启动器索引。

## 区服与目录

| 代号       | 区服        | 默认客户端目录名               |
| -------- | --------- | ---------------------- |
| `cn`     | 国服官服      | `AzurPromilia_Game`    |
| `bili`   | 哔哩哔哩服     | `AzurPromilia_Game`    |
| `global` | 台服        | `AzurPromilia_TC_game` |
| `jp`     | 日服 Yostar | `AZUPRO_JP`            |

国服官服与哔哩哔哩服共用目录名，但不能把同一个已安装目录同时当作两个独立目标区。两者的渠道切换需要先在相应客户端中提取渠道源。

## 界面预览

支持深色 / 浅色双主题切换，顶部实时展示「源区 → 目标区」路线，内置原生文件夹选择、下载并发/限速配置与脱敏诊断报告一键复制。

| 深色主题 | 浅色主题 |
| :---: | :---: |
| ![深色主题界面](docs/images/ui-dark.png) | ![浅色主题界面](docs/images/ui-light.png) |

## 图形界面功能

| 分类    | 功能                                          |
| ----- | ------------------------------------------- |
| 客户端   | 自动检测（注册表 / 盘符 / 运行中进程）、手动添加启动器、原生目录选择、打开安装包或官方下载页 |
| 计划与执行 | 选择源区与目标区、可视化构成条与空间预览、环境检查、建硬链接、可配置并发/限速下载、写索引与抽检修复 |
| 启动游戏  | 免启动器直启与强制停止（防多开锁定）、Unity 启动参数（无边框/自定义分辨率/附加参数）、游戏/截图/日志目录直达、本地配置快照 |
| 维护    | 游戏原地更新与同盘共享去重、全局硬链接体检、带空间预检的解除硬链接、抽检、全量校验、按清单修复、重抓清单 |
| 回滚与删除 | 预览或执行账本回滚、删除预览、移入回收站、清理失效账本                 |
| 国服渠道  | 提取官服/B 服渠道源、极速热切（跳过一致 `CefView`、自动保鲜与双特征校验）、还原备份 |
| 诊断与更新 | 一键复制脱敏诊断报告、深浅主题切换、本地版本变更提醒、自动或手动检查新版本与更新弹窗提醒 |

关闭浏览器不会停止本地服务；需要停止时，在启动窗口按 `Ctrl+C`。

## 命令行入口

交互式向导：

```
python -m azp quickstart
```

已知路径时，先进行只写计划、不写客户端目录的预演：

```
python -m azp quickstart --base cn --target global --target-dir "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
```

常用只读检查：

```
python -m azp detect
python -m azp regions
python -m azp audit
python -m azp check --base "C:/AzurPromilia/AzurPromilia_Game" --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game"
```

完整的分步命令、日服差异、迁移、导出导入和故障处理见 [详细使用手册](docs/manual.md)。

## 输出、回滚与数据安全

默认数据目录位于 `%LOCALAPPDATA%\azurpromilia-switcher`（可用环境变量 `AZP_DATA_DIR` 或 `--out` 自定义；顶栏点「数据目录」可一键打开）。若程序旁存在旧版 `out/` 目录，GUI 启动后会弹窗提示一键迁移：

| 内容         | 位置（相对数据目录）                                         |
| ---------- | ------------------------------------------ |
| 清单与索引中间文件  | `<区服>/`                                |
| 计划表        | `plan_<源区>_to_<目标区>.csv`               |
| 写入账本       | `journal/`                             |
| 覆盖备份       | `backup/`                              |
| 渠道源        | `cn_sources/`                          |
| 本地配置快照     | `profiles/`（敏感，仅存本机）                     |
| 向导、启动器与版本记录 | `quickstart.json`、`launchers.json`、`versions.json` |

不要随意清理数据目录；其中的清单、计划、账本和备份是后续修复与回滚的依据。硬链接不是额外副本，共享文件损坏会同时影响多个区。操作前不要移动、改名或删除源区。

## 常见问题

### 没有检测到客户端

先安装任意一个区的官方启动器，再点击「重新检测」。安装在自定义位置时，手动添加启动器 exe、版本目录或安装根。

### 只安装了启动器，能否作为目标区

可以。GUI 会区分「启动器已安装」和「游戏已安装」，只有启动器也可以计算目标区计划。源区仍必须是已完整安装的客户端。

### 提示跨卷或无法建立硬链接

源区和目标区不在同一分区，或文件系统不支持所需硬链接。将目标区调整到与源区相同的 NTFS/ReFS 分区后重新检查。

### 计划显示仍需下载很多文件

核对源区、目标区和目录名。目标区已有且大小符合清单的文件会计为「已就绪」，内容再由后续抽检或修复流程核对。

### 如何撤销最近一次写入

在 GUI 的维护区域先预览回滚，再选择对应账本执行。命令行可先运行：

```
python -m azp rollback --target "C:/AzurPromiliaGlobal/AzurPromilia_TC_game" --dry-run
```

确认影响后再去掉 `--dry-run` 并按提示确认。

如果有建议或未来展望，请到 [讨论区](https://github.com/username-1234567/azurpromilia-switcher/discussions) 参与讨论。

## 开发与验证

核心测试离线运行，不访问真实游戏目录：

```
python -m unittest discover -s tests -v
node --check azp/ui/static/app.js
node tests/ui_runtime.js
python tests/gui_smoke.py --source
```

Node.js 仅用于前端开发检查。打包配置与完整 CI 流程见 `.github/workflows/build-exe.yml`。

## 文档与许可

- [详细使用手册](docs/manual.md)
- [讨论区](https://github.com/username-1234567/azurpromilia-switcher/discussions)
- [Agent 操作规范](AGENT.md)
- [许可与第三方说明](NOTICE)
- [MIT License](LICENSE)

本项目是非官方第三方工具，与开发商、发行商及官方渠道无关。工具会写入目标客户端目录，修改本地文件可能违反游戏用户协议；账号与数据风险由使用者自行评估和承担。仓库不内置游戏客户端资源、渠道密钥或账号凭据。

> 如果这个项目对你有帮助，欢迎分享给有需要的玩家，或点一个 Star ⭐ 支持。
