# AGENTS.md

Guidelines for contributors and coding agents working on `xiaoran7/HUT-Schedule`.

## Environment

- **Python**: `3.10+` (CI tests on Python `3.10` and `3.12`).
- **Base test dependencies**:
  ```bash
  python -m pip install "requests>=2.31" "beautifulsoup4>=4.12" "pycryptodome>=3.19.0"
  ```
- Install the three base dependencies above before running full unit tests (`playwright/hut_schedule.py` now defers dependency auto-install until after CLI pre-flight parsing).
- Playwright, Selenium, and browser binaries (Chromium/Chrome) are **not** required for unit tests.

## Local Verification

Run the same checks executed by `.github/workflows/ci.yml`:

```bash
python -m compileall -q hut_schedule_core.py playwright selenium tests
python -m unittest discover -s tests -v
```

- All unit tests under `tests/` use the standard-library `unittest` framework and run completely offline without network access or browser binaries.
- Note: The repository does not ship a `.gitignore`; remove any generated `__pycache__/` directories before committing.

## Architecture & Parity Rules

- **Shared core & dual-engine parity**: Shared non-browser logic lives in `hut_schedule_core.py`; `playwright/hut_schedule.py` and `selenium/hut_schedule.py` remain thin browser-fallback entrypoints bound via `bind_entrypoint()`. Keep shared fixes in `hut_schedule_core.py` and verify both entrypoints with unit tests.
- **No unrequested runtime changes**: Keep CI, documentation, and tooling updates isolated from crawler runtime logic unless explicitly scoped.
