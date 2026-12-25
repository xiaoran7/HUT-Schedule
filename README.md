# HUT-Schedule | 湖南工业大学教务课表与成绩导出

湖南工业大学（Hunan University of Technology, HUT）强智教务系统的 Python 命令行工具，用于本人课表、考试安排、成绩和学期信息查询及 JSON 导出。提供 Playwright 和 Selenium 两个浏览器登录入口，共用数据解析逻辑。

**English:** A Python CLI for HUT students to export their own timetable, exam schedule, grades and semester information from the university academic affairs system to JSON. Playwright and Selenium share one core.

- [快速开始 / Quick start](#快速开始--quick-start)
- [命令行参数 / CLI](#命令行参数--cli)
- [数据与隐私 / Data and privacy](#数据与隐私--data-and-privacy)
- [开发与测试 / Development](#开发与测试--development)

## 示例输出 / Example output

Playwright 入口的课表解析器读取本地示例课表后产生的 JSON。截图中的课程和教室均为示例数据。

![示例课程名、星期、节次、周次和地点 / Example course name, weekday, period, weeks and room](docs/screenshots/schedule-json.png)

## 快速开始 / Quick start

需要 Python 3.10+ 和可访问学校教务系统的网络环境。Windows、macOS、Linux 均可尝试；浏览器运行环境和校方登录规则会影响实际使用。

在终端执行以下命令：

```bash
git clone https://github.com/xiaoran7/HUT-Schedule.git
cd HUT-Schedule
python -m venv .venv
```

激活虚拟环境（Activate the virtual environment）：

- Windows PowerShell: `.venv\Scripts\Activate.ps1`
- macOS / Linux: `source .venv/bin/activate`

### Playwright（推荐 / Recommended）

```bash
python playwright/hut_schedule.py --help
python playwright/hut_schedule.py --term auto --mode schedule --out schedule.json
```

需要重新登录时，交互终端会提示输入学号，并以不回显方式读取密码。首次实际运行会尝试安装缺少的基础 Python 依赖；需要浏览器登录时再安装 Playwright 和 Chromium。若希望手动准备依赖：

```bash
python -m pip install -r playwright/requirements.txt
python -m playwright install chromium
```

The `--help` command does not log in. For an interactive run, enter your student ID and password when prompted. Keep the default visible browser if the university asks you to complete an additional login check.

### Selenium（可选 / Alternative）

需预先安装 Google Chrome。ChromeDriver 会通过 Selenium 或 webdriver-manager 配置。

```bash
python -m pip install -r selenium/requirements.txt
python selenium/hut_schedule.py --term auto --mode schedule --out schedule.json
```

两种入口的 CLI 参数相同，JSON 数据结构一致；根据本地浏览器和部署环境选择其中一种。

## 命令行参数 / CLI

使用 Playwright 演示。换用 Selenium 时替换入口路径即可。

```bash
# 当前学期课表
python playwright/hut_schedule.py --term auto --mode schedule --out schedule.json

# 当前学期考试安排
python playwright/hut_schedule.py --term auto --mode exam --out exams.json

# 指定学期成绩（学期格式示例）
python playwright/hut_schedule.py --term 2025-2026-2 --mode grade --out grades.json

# 学期信息（含开学日期推算）
python playwright/hut_schedule.py --term auto --mode info --out semester.json

# 指定学期全部模块
python playwright/hut_schedule.py --term 2025-2026-2 --mode all --out result.json
```

| 参数 | 用途 |
| --- | --- |
| `--mode` | `schedule` 课表、`exam` 考试、`grade` 成绩、`info` 学期信息、`all` 全部（默认） |
| `--term` | 学期，例如 `2025-2026-2`；`auto` 自动选当前学期。成绩模块在 `auto` 时不按指定学期过滤。 |
| `--week` | 指定课表周次，如 `第13周`；留空为整学期 |
| `--kbjcmsid` | 节次时间模式 ID，一般留空 |
| `--out` | JSON 文件路径；未指定时只在终端显示结果。自动创建缺少的父目录。 |
| `--user` / `--pwd` | 账号与密码；也支持环境变量 `HUT_USERNAME` / `HUT_PASSWORD`。交互运行建议省略密码参数。 |
| `--relogin` | 忽略 Cookie 缓存，重新登录 |
| `--headless` | 浏览器登录时使用无头模式；需要人工验证时请勿使用 |
| `--dump-menu` | 调试用，输出导航链接到 `scratch/menu_links.txt` |
| `--debug` | 调试用，保存原始分页响应到 `scratch/` 并打印完整错误堆栈 |

脚本可由其他程序通过 CLI 调用。需要机器可读结果时读取 `--out` 文件，而不是把含进度日志的终端输出当 JSON 解析。

## 数据与隐私 / Data and privacy

只查询自己有权限访问的教务数据。本项目不是学校官方客户端；校方接口或登录方式变更可能需要调整解析器。

- 登录会尝试复用本地 Cookie 缓存，再尝试直接登录；必要时打开浏览器，由用户完成额外验证。
- Cookie 缓存在 `~/.hut_session.json`，包含登录会话信息，缓存 TTL 为 4 小时，仍需通过服务端校验。切换账号时建议使用 `--relogin`。
- 成绩、课表、考试安排 JSON 和 `scratch/` 调试文件可能包含个人数据。不要提交到 GitHub 或分享原始文件，分享示例时请先脱敏。
- 自动化场景可从环境变量读取登录凭据，避免写入源码或命令历史。请勿在不受信任的设备上保存会话文件。

Use only your own authorized student account. Never commit passwords, session cookies, personal academic results or debug responses.

## 开发与测试 / Development

共享逻辑位于 [hut_schedule_core.py](hut_schedule_core.py)，包括 Cookie 持久化、登录编排、课表解析、成绩和考试分页、学期信息与 CLI。两个引擎只负责浏览器登录：

- [Playwright 入口](playwright/hut_schedule.py) · [依赖](playwright/requirements.txt)
- [Selenium 入口](selenium/hut_schedule.py) · [依赖](selenium/requirements.txt)

离线单元测试不需要登录、网络或浏览器：

```bash
python -m pip install "requests>=2.31" "beautifulsoup4>=4.12" "pycryptodome>=3.19.0"
python -m compileall -q hut_schedule_core.py playwright selenium tests
python -m unittest discover -s tests -v
```

CI 使用 Python 3.10 和 3.12，贡献规范见 [AGENTS.md](AGENTS.md)。
