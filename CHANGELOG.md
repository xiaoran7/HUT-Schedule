# 更新日志

## [Unreleased]

- 新增 `.github/workflows/ci.yml`（Python 3.10 / 3.12 离线单测与字节码编译检查）与 `AGENTS.md` 开发验证规范（`#10`）。
- 抽离根目录共享核心模块 `hut_schedule_core.py` 并收敛 Playwright / Selenium 双引擎薄入口，整合 CLI 预检、环境变量/交互式凭据引导、`--out` 目录前置校验、统一异常脱敏（含交互密码与 `argparse` 等价解析）及 `TERM` 显式覆盖保留，补充 55 项离线单测并更新 `README.md`（`#12`，完整涵盖 `#11`）。
- README 新增课表解析器处理本地示例课表后输出的 JSON 截图。
