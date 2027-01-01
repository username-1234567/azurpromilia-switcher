# azurpromilia-switcher

**简体中文** | [繁體中文](README.zh-TW.md) | [日本語](README.ja.md)

[![Release](https://img.shields.io/github/v/release/username-1234567/azurpromilia-switcher)](https://github.com/username-1234567/azurpromilia-switcher/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/username-1234567/azurpromilia-switcher/total)](https://github.com/username-1234567/azurpromilia-switcher/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/username-1234567/azurpromilia-switcher/build-exe.yml?branch=main)](https://github.com/username-1234567/azurpromilia-switcher/actions/workflows/build-exe.yml)
[![License](https://img.shields.io/license/username-1234567/azurpromilia-switcher)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)

面向 Windows 的《蓝色星原：旅谣》多区服客户端共存工具。支持**国服官服、哔哩哔哩服、台服、日服**，各区保留独立客户端目录，相同文件通过 NTFS/ReFS 硬链接复用，只下载差异部分。

## 界面预览

支持深色 / 浅色双主题与简体中文 / 繁體中文 / 日本語自动切换，内置原生目录选择、下载并发/限速设置与脱敏诊断报告一键复制。

| 深色主题 | 浅色主题 |
| :---: | :---: |
| ![深色主题界面](docs/images/ui-dark.png) | ![浅色主题界面](docs/images/ui-light.png) |

## 快速开始

### 使用前准备

- 本机已完整安装任意一个区的客户端作为**源区**（全程只读）。
- 源区与目标区位于同一个 **NTFS 或 ReFS 分区**（硬链接不能跨盘）。
- 目标区先安装对应官方启动器（无需先下载游戏本体）；日服目录名必须为 `AZUPRO_JP`。

### 3 步完成多区共存

1. **启动工具**：前往 [Releases](https://github.com/username-1234567/azurpromilia-switcher/releases/latest) 下载 `azp.exe` 双击运行（内置全部依赖，无需安装 Python 或 7-Zip）。浏览器会自动打开本地页面。
2. **计算计划**：在界面中选择**源区**与**目标区**，核对目标目录后点击「计算计划」，查看硬链接数量、下载量与新增空间占用（此步骤不会修改游戏目录）。
3. **执行并校验**：确认环境检查通过后点击「开始执行」。完成后打开目标区官方启动器，做一次启动器自带的校验/修复即可进入游戏。

> 关闭浏览器页面超过 5 秒后控制台会自动退出（若有后台任务仍在执行，则等任务完成后自动退出）；也可随时在控制台窗口按 `Ctrl+C` 手动停止。仅监听 `127.0.0.1` 并使用随机令牌保护。

## 主要功能

- **多区硬链接共存与跨区下载优化**：按官方逐文件清单比对内容，相同文件直接硬链接复用，支持断点续传、HTTP/SOCKS5 代理配置与下载前自动 CDN 测速择优。
- **多端硬链接去重与原地更新**：已完整下载 2～3 个区时，可直接在同盘按各区启动器清单纯本地去重释放空间（不下载、不更新、不碰热更新）；也支持按最新官方清单原地更新旧文件并共享硬链接。
- **免启动器直启、桌面快捷方式与工具**：直接启动或停止游戏（防多开锁定）、自定义 Unity 分辨率/无边框参数、管理本地配置快照并一键生成桌面直启快捷方式（支持联动快照）。
- **国服官服 / B 服热切与局域网快传**：提取渠道源后极速切换，跳过一致的 `CefView`；内置只读局域网快传（6 位口令保护、接收端自动复用同盘硬链接只拉差异）。
- **可回滚、可解绑、可安全删除**：写入操作自动记入账本支持预览/回滚；提供全局硬链接体检、解除硬链接和移入回收站。

## 常见问题

**没有检测到客户端怎么办？**  
确认已安装官方启动器后点「重新检测」；装在自定义路径时，展开「启动器装在其他位置？」手动添加启动器目录或 exe。

**只安装了启动器、没下游戏，能当目标区吗？**  
可以。只有启动器也能计算并执行目标区计划，但源区必须是已完整安装的客户端。

**提示跨卷或无法建立硬链接？**  
源区和目标区不在同一个 NTFS/ReFS 分区，把目标目录改到源区所在分区即可。

**已经下好两个/三个完整客户端，想直接硬链接省空间怎么办？**  
确认它们位于同一个 NTFS/ReFS 分区后，先退出游戏和启动器，在界面「维护 → 硬链接」中点「预览去重」查看预计释放空间，确认后点「多端去重」（命令行用 `azp.exe dedupe --dry-run` / `azp.exe dedupe`）。该功能仅比对各区启动器清单内文件，不下载也不触碰游戏内热更新。

**想撤销写入或删掉某个区怎么办？**  
在界面「维护」区域可先「预览回滚」再按账本撤销，或点「预览删除 / 删除到回收站」安全清理（不会影响源区）。请勿随意清理数据目录（顶栏点「数据目录」可查看），硬链接也并非独立备份，操作前不要移动或删除源区。

## 进阶文档与许可

需要**命令行（CLI）、源码运行、日服特殊说明、离线导出/导入、数据目录结构、故障排查或开发打包**，请阅读：

- [详细使用手册](docs/manual.md)
- [AI 助手操作规范 (AGENT.md)](AGENT.md)
- [讨论区 (Discussions)](https://github.com/username-1234567/azurpromilia-switcher/discussions)
- [第三方说明 (NOTICE)](NOTICE) · [MIT License](LICENSE)

本项目是非官方第三方工具，与开发商、发行商及官方渠道无关。工具会写入目标客户端目录，修改本地文件可能违反游戏用户协议，账号与数据风险由使用者自行评估和承担。仓库不内置任何游戏资源、渠道密钥或账号凭据。

> 如果这个项目对你有帮助，欢迎分享给有需要的玩家，或点一个 Star ⭐ 支持。
