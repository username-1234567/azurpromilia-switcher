## 改动概述

<!-- 简述本次 PR 解决的问题或新增的功能，如有对应 Issue 请使用 Closes #xxx 关联。 -->

## 改动范围

- [ ] 核心逻辑（清单 / 计划 / 硬链接 / 下载 / 修复 / 回滚）
- [ ] 本地图形界面（`azp/ui/`）
- [ ] 命令行入口（`azp/cli.py`）
- [ ] 测试用例（`tests/`）
- [ ] 文档与社区配置（`README.md` / `docs/` / `.github/`）
- [ ] 构建与 CI 工作流（`.github/workflows/`）

## 测试与验证清单

提交前请确认以下离线验证均已通过：

- [ ] `python -m unittest discover -s tests -v`
- [ ] `node --check azp/ui/static/app.js`
- [ ] `node tests/ui_runtime.js`
- [ ] `python tests/gui_smoke.py --source`

## 安全与规范自查

- [ ] 源区目录全程只读，未引入对源区的写入或改名操作
- [ ] 未提交个人路径、账号凭据、Token、渠道密钥、盐、`profiles/` 配置快照或 `out/` 临时产物
- [ ] 如涉及发版或打包配置改动，已确认版本号与 CI 流程一致
