# 0.2.1 Pre-release

本版本修复 Issue #1 的后续问题：日服启动器安装在自定义目录时无法识别，以及只安装启动器、尚未下载游戏时 GUI 仍阻止计算计划。

## 下载

普通用户只需下载 **azp.exe**，无需安装 Python 或 7-Zip。运行后会打开本地网页界面。

## 修复内容

- 支持 `PlayStation\AzurPromilia` 等常见游戏父目录，以及 `YostarGames\AZUPRO_JP_Gamelauncher` 两层嵌套结构。
- 注册表检测支持子键名和 `DisplayName`，并可从 `InstallLocation`、`DisplayIcon`、`UninstallString` 推断启动器位置。
- 手动添加安装根、启动器目录或 exe 均可识别，并支持同级 `AZUPRO_JP` 游戏目录。
- GUI 区分“启动器已安装”和“游戏已安装”：只装启动器也能选作目标区并计算计划。
- 完全未检测到启动器时仍会禁用计算，避免无效操作。
- `quickstart --launcher` 接受日服启动器，`--launcher` / `--root` 会用于日服签名盐读取。
- `manifests` 不再误读日服启动器的国服渠道配置。

## 使用

1. 下载并运行新版 `azp.exe`，点击「重新检测」。
2. 仍未识别时，展开「启动器装在其他位置」，填写启动器 exe 或安装目录。
3. 选择源区和日服目标区，核对计划后再执行。

如果仍无法识别，请在 Issue #1 回复启动器完整路径和界面日志，不要提供账号凭据或 token。

## 验证

253 项离线测试、前端运行时测试和 GUI 冒烟均已通过，包含用户所给目录结构的端到端检测及自定义日服启动器 quickstart 流程。GitHub Actions 会额外验证打包后 exe 的版本、界面和静态资源。

完整更新记录：
https://github.com/username-1234567/azurpromilia-switcher/compare/v0.2.0-pre...v0.2.1-pre