# AGENTS.md

Guidelines for contributors and coding agents working on `xiaoran7/HUT-Schedule`.

## Environment

- **Python**: `3.10+` (CI tests on Python `3.10` and `3.12`).
- **Base test dependencies**:
  ```bash
  python -m pip install "requests>=2.31" "beautifulsoup4>=4.12" "pycryptodome>=3.19.0"
  ```
- Install the three base dependencies above before running tests so importing `playwright/hut_schedule.py` does not trigger its import-time `pip install` helper.
- Playwright, Selenium, and browser binaries (Chromium/Chrome) are **not** required for unit tests.

## Local Verification

Run the same checks executed by `.github/workflows/ci.yml`:

```bash
python -m compileall -q playwright selenium tests
python -m unittest discover -s tests -v
```

- All unit tests under `tests/` use the standard-library `unittest` framework and run completely offline without network access or browser binaries.
- Note: The repository does not ship a `.gitignore`; remove any generated `__pycache__/` directories before committing.

## Architecture & Parity Rules

- **Dual-engine parity**: `playwright/hut_schedule.py` and `selenium/hut_schedule.py` must maintain parity in CLI arguments, parsing behavior, session/cookie handling, and JSON output structure. Any shared bug fix or behavior change should be applied consistently to both engines and verified with unit tests.
- **No unrequested runtime changes**: Keep CI, documentation, and tooling updates isolated from crawler runtime logic unless explicitly scoped.
