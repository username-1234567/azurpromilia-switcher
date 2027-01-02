# 1.0.0-pre-1

`1.0.0-pre-1` 是基于 `1.0.0-pre` 的问题修复预发布版本，重点修复 [#15](https://github.com/username-1234567/azurpromilia-switcher/issues/15) 反馈的客户端检测权限报错与打包版目录选择弹窗无法弹出的问题。

## 下载

普通用户只需下载 **azp.exe**，无需安装 Python 或 7-Zip。运行后会打开本地网页界面。

Release 同时附带 **azp.exe.sha256** 校验文件与 **AGENT.md**（供 AI Agent 使用者直接下载配合 `azp.exe` 执行操作），下载后可用 PowerShell 核对完整性：

```powershell
Get-FileHash .\azp.exe -Algorithm SHA256
```

## 本次修复（相对 `1.0.0-pre`）

- **修复检测阶段 `[WinError 5] 拒绝访问`（如 `C:\Documents and Settings`）中断问题。** 重构扫描与目录探测逻辑：扫描盘符根及子目录时先按名称过滤再做文件系统检查，并对所有 `is_dir` / `is_file` / `exists` / `iterdir` / `glob` / `resolve` 增加容错，单个受限目录或系统联接点不再中断整体检测；同时跳过误指向盘符根目录的注册表项。
- **修复打包版 `azp.exe` 点击「浏览…」无弹窗问题。** 将 Windows 目录选择器改为进程内直接调用原生 COM `IFileOpenDialog`（`FOS_PICKFOLDERS`），不再依赖子进程静默拉起 `powershell.exe`（避免安全软件拦截），弹出时自带任务栏图标并主动置顶/提至前台；保留并加固 PowerShell 回退路径，同时修正前端 `<label>` 嵌套「浏览…」按钮的标记问题。

## 包含的 `1.0.0-pre` 主要特性

- **工具内自动下载校验并无缝重启更新（`self-update`）。**
- **网络代理配置与 CDN 节点自动测速择优。**
- **局域网 P2P 快传（发送端 / 接收端）。**
- **多端清单硬链接去重（`dedupe`）。**
- **桌面直启快捷方式（`launch`）。**
- **浏览器断连自动退出与浅色/深色主题优化。**

## 使用

1. 下载并运行 `azp.exe`，浏览器会自动打开本地管理界面。
2. 若在 `1.0.0-pre` 遇到检测报错或「浏览…」无弹窗，请直接换用本版本复测；如有其他异常可点击页面右上角「反馈问题」或「复制诊断信息」提交 Issue。
