# -*- coding: utf-8 -*-
"""Unit tests for unified pre-flight CLI validation, credential resolution,
interactive onboarding, deferred dependency checks, --out validation,
docstring accuracy, and top-level error handling across both scripts.
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = [
    ("playwright", REPO_ROOT / "playwright" / "hut_schedule.py"),
    ("selenium", REPO_ROOT / "selenium" / "hut_schedule.py"),
]

MAIN_HTML = (
    "<!DOCTYPE html><html><head><title>学生个人中心</title></head>"
    "<body><div>当前教学周：第13周</div><a href='/logout'>退出</a></body></html>"
)
WEEK_JSON = json.dumps([{"qszc": 1, "jszc": 18}])


def _load_crawler(script_path: Path, suffix: str):
    mod_name = f"hut_preflight_{script_path.parent.name}_{suffix}"
    spec = importlib.util.spec_from_file_location(mod_name, script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _make_response(url: str, text: str, status_code: int = 200) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status_code
    resp.url = url
    resp._content = text.encode("utf-8")
    resp.encoding = "utf-8"
    return resp


def _setup_cached_session(mod, tmp_path: Path):
    session_file = tmp_path / ".hut_session.json"
    session_file.write_text(
        json.dumps({"ts": time.time(), "cookies": {"JSESSIONID": "cached-id"}}),
        encoding="utf-8",
    )
    mod.SESSION_FILE = session_file


class _FakeTTYStdin:
    def __init__(self, is_tty: bool):
        self._is_tty = is_tty

    def isatty(self) -> bool:
        return self._is_tty


class CliPreflightValidationTests(unittest.TestCase):
    def test_credential_resolution_priority_order(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"cred_prio_{label}")
                with (
                    mock.patch.object(mod, "USERNAME", "const_user"),
                    mock.patch.object(mod, "PASSWORD", "const_pwd"),
                ):
                    # 1. CLI flags override env vars and module constants
                    with mock.patch.dict(
                        os.environ,
                        {"HUT_USERNAME": "env_user", "HUT_PASSWORD": "env_pwd"},
                        clear=False,
                    ):
                        self.assertEqual(
                            mod._resolve_credentials("cli_user", "cli_pwd"),
                            ("cli_user", "cli_pwd"),
                        )
                        # 2. Env vars override module constants
                        self.assertEqual(
                            mod._resolve_credentials("", ""),
                            ("env_user", "env_pwd"),
                        )
                        # Mixed: CLI user + env password
                        self.assertEqual(
                            mod._resolve_credentials("cli_only", ""),
                            ("cli_only", "env_pwd"),
                        )

                    # 3. Module constants used when CLI and env vars are unset
                    clean_env = {
                        k: v for k, v in os.environ.items()
                        if k not in ("HUT_USERNAME", "HUT_PASSWORD")
                    }
                    with mock.patch.dict(os.environ, clean_env, clear=True):
                        self.assertEqual(
                            mod._resolve_credentials("", ""),
                            ("const_user", "const_pwd"),
                        )

    def test_env_var_credentials_authenticate_without_cli_flags(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"env_auth_{label}")
                mod.SESSION_FILE = tmp_path / "missing_session.json"
                captured = {}

                def fake_login(username, password):
                    captured["username"] = username
                    captured["password"] = password
                    return {"JSESSIONID": "env-id"}, MAIN_HTML

                def fake_request(_sess, method, url, *args, **kwargs):
                    if "/xskb/jxzlzc_xnxq_ajax" in url:
                        return _make_response(url, WEEK_JSON)
                    return _make_response(url, MAIN_HTML)

                with (
                    mock.patch.dict(
                        os.environ,
                        {"HUT_USERNAME": "20250001", "HUT_PASSWORD": "env_secret_value"},
                        clear=False,
                    ),
                    mock.patch.object(mod, "_login_by_requests_with_html", side_effect=fake_login),
                    mock.patch.object(requests.Session, "request", fake_request),
                    mock.patch.object(sys, "argv", ["hut_schedule.py", "--mode", "info", "--term", "2025-2026-2"]),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    mod.main()

                self.assertEqual(captured, {"username": "20250001", "password": "env_secret_value"})

    def test_valid_cached_cookies_skip_credential_prompt_and_error(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"cached_skip_{label}")
                _setup_cached_session(mod, tmp_path)

                def fake_request(_sess, method, url, *args, **kwargs):
                    if "/xskb/jxzlzc_xnxq_ajax" in url:
                        return _make_response(url, WEEK_JSON)
                    return _make_response(url, MAIN_HTML)

                clean_env = {
                    k: v for k, v in os.environ.items()
                    if k not in ("HUT_USERNAME", "HUT_PASSWORD")
                }
                with (
                    mock.patch.dict(os.environ, clean_env, clear=True),
                    mock.patch.object(sys, "stdin", _FakeTTYStdin(False)),
                    mock.patch("builtins.input", side_effect=AssertionError("should not prompt")),
                    mock.patch.object(mod.getpass, "getpass", side_effect=AssertionError("should not prompt")),
                    mock.patch.object(mod, "_login_by_requests_with_html", side_effect=AssertionError("should not login")),
                    mock.patch.object(requests.Session, "request", fake_request),
                    mock.patch.object(sys, "argv", ["hut_schedule.py", "--mode", "info", "--term", "2025-2026-2"]),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    mod.main()

    def test_noninteractive_missing_credentials_fails_fast_before_cas_or_browser(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"non_tty_fail_{label}")
                mod.SESSION_FILE = tmp_path / "missing_session.json"

                clean_env = {
                    k: v for k, v in os.environ.items()
                    if k not in ("HUT_USERNAME", "HUT_PASSWORD")
                }
                stderr = io.StringIO()
                with (
                    mock.patch.dict(os.environ, clean_env, clear=True),
                    mock.patch.object(sys, "stdin", _FakeTTYStdin(False)),
                    mock.patch.object(mod, "_login_by_requests_with_html", side_effect=AssertionError("CAS must not run")),
                    mock.patch.object(mod, "login_and_get_cookies", side_effect=AssertionError("Browser must not launch")),
                    mock.patch.object(sys, "argv", ["hut_schedule.py", "--mode", "info", "--term", "2025-2026-2"]),
                    contextlib.redirect_stderr(stderr),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        mod.main()

                self.assertNotEqual(ctx.exception.code, 0)
                err_output = stderr.getvalue()
                for token in ("--user", "--pwd", "HUT_USERNAME", "HUT_PASSWORD"):
                    self.assertIn(token, err_output)

    def test_relogin_with_valid_cache_still_requires_credentials(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"relogin_req_{label}")
                _setup_cached_session(mod, tmp_path)

                clean_env = {
                    k: v for k, v in os.environ.items()
                    if k not in ("HUT_USERNAME", "HUT_PASSWORD")
                }
                stderr = io.StringIO()
                with (
                    mock.patch.dict(os.environ, clean_env, clear=True),
                    mock.patch.object(sys, "stdin", _FakeTTYStdin(False)),
                    mock.patch.object(mod, "_login_by_requests_with_html", side_effect=AssertionError("CAS must not run")),
                    mock.patch.object(mod, "login_and_get_cookies", side_effect=AssertionError("Browser must not launch")),
                    mock.patch.object(sys, "argv", ["hut_schedule.py", "--relogin", "--mode", "info", "--term", "2025-2026-2"]),
                    contextlib.redirect_stderr(stderr),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        mod.main()

                self.assertNotEqual(ctx.exception.code, 0)
                self.assertIn("HUT_USERNAME", stderr.getvalue())

    def test_interactive_tty_prompts_with_input_and_getpass(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"tty_prompt_{label}")
                mod.SESSION_FILE = tmp_path / "missing_session.json"
                captured = {}

                def fake_login(username, password):
                    captured["username"] = username
                    captured["password"] = password
                    return {"JSESSIONID": "tty-id"}, MAIN_HTML

                def fake_request(_sess, method, url, *args, **kwargs):
                    if "/xskb/jxzlzc_xnxq_ajax" in url:
                        return _make_response(url, WEEK_JSON)
                    return _make_response(url, MAIN_HTML)

                clean_env = {
                    k: v for k, v in os.environ.items()
                    if k not in ("HUT_USERNAME", "HUT_PASSWORD")
                }
                stdout = io.StringIO()
                with (
                    mock.patch.dict(os.environ, clean_env, clear=True),
                    mock.patch.object(sys, "stdin", _FakeTTYStdin(True)),
                    mock.patch("builtins.input", return_value="20259999") as m_input,
                    mock.patch.object(mod.getpass, "getpass", return_value="tty_secret_pass") as m_getpass,
                    mock.patch.object(mod, "_login_by_requests_with_html", side_effect=fake_login),
                    mock.patch.object(requests.Session, "request", fake_request),
                    mock.patch.object(sys, "argv", ["hut_schedule.py", "--mode", "info", "--term", "2025-2026-2"]),
                    contextlib.redirect_stdout(stdout),
                ):
                    mod.main()

                m_input.assert_called_once()
                m_getpass.assert_called_once()
                self.assertEqual(captured, {"username": "20259999", "password": "tty_secret_pass"})
                self.assertNotIn("tty_secret_pass", stdout.getvalue())

    def test_out_rejects_directory_before_login_and_creates_nested_parent_dirs(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"out_validate_{label}")
                _setup_cached_session(mod, tmp_path)

                # 1. Existing directory rejected before login/session
                existing_dir = tmp_path / "existing_dir"
                existing_dir.mkdir()
                stderr = io.StringIO()
                with (
                    mock.patch.object(mod, "_get_valid_session", side_effect=AssertionError("must fail before login")),
                    mock.patch.object(sys, "argv", ["hut_schedule.py", "--out", str(existing_dir)]),
                    contextlib.redirect_stderr(stderr),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        mod.main()
                self.assertNotEqual(ctx.exception.code, 0)
                self.assertIn("--out", stderr.getvalue())

                # 2. Trailing-slash directory path rejected before login
                trailing_dir = str(tmp_path / "new_dir") + "/"
                stderr2 = io.StringIO()
                with (
                    mock.patch.object(mod, "_get_valid_session", side_effect=AssertionError("must fail before login")),
                    mock.patch.object(sys, "argv", ["hut_schedule.py", "--out", trailing_dir]),
                    contextlib.redirect_stderr(stderr2),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        mod.main()
                self.assertNotEqual(ctx.exception.code, 0)
                self.assertFalse((tmp_path / "new_dir").exists())

                # 3. Nested parent directories created before login and valid JSON written
                nested_out = tmp_path / "nested" / "2026" / "result.json"
                parent_existed_before_login = {"value": False}
                orig_get_valid_session = mod._get_valid_session

                def spy_get_valid_session(*args, **kwargs):
                    parent_existed_before_login["value"] = nested_out.parent.is_dir()
                    return orig_get_valid_session(*args, **kwargs)

                def fake_request(_sess, method, url, *args, **kwargs):
                    if "/xskb/jxzlzc_xnxq_ajax" in url:
                        return _make_response(url, WEEK_JSON)
                    return _make_response(url, MAIN_HTML)

                with (
                    mock.patch.object(mod, "_get_valid_session", side_effect=spy_get_valid_session),
                    mock.patch.object(requests.Session, "request", fake_request),
                    mock.patch.object(
                        sys,
                        "argv",
                        ["hut_schedule.py", "--mode", "info", "--term", "2025-2026-2", "--out", str(nested_out)],
                    ),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    mod.main()

                self.assertTrue(parent_existed_before_login["value"])
                self.assertTrue(nested_out.is_file())
                payload = json.loads(nested_out.read_text(encoding="utf-8"))
                self.assertEqual(payload["学期信息"]["当前周次"], 13)

    def test_playwright_import_and_help_do_not_trigger_pip_install(self):
        # Verify importing playwright/hut_schedule.py does not call check_and_install_base_dependencies
        with mock.patch("subprocess.check_call", side_effect=AssertionError("pip install must not run")):
            mod = _load_crawler(REPO_ROOT / "playwright" / "hut_schedule.py", "no_pip_on_import")
            with (
                mock.patch.object(
                    mod,
                    "check_and_install_base_dependencies",
                    side_effect=AssertionError("deps check must not run for --help"),
                ),
                mock.patch.object(sys, "argv", ["hut_schedule.py", "--help"]),
                contextlib.redirect_stdout(io.StringIO()) as buf,
            ):
                with self.assertRaises(SystemExit) as ctx:
                    mod.main()
            self.assertEqual(ctx.exception.code, 0)
            self.assertIn("--mode", buf.getvalue())

        # Also verify in a clean subprocess with third-party imports blocked
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                runner = (
                    "import builtins, subprocess, sys, runpy\n"
                    "real_import = builtins.__import__\n"
                    "def guarded_import(name, *args, **kwargs):\n"
                    "    top = name.split('.')[0]\n"
                    "    if top in ('requests', 'bs4', 'Crypto', 'playwright', 'selenium'):\n"
                    "        raise ImportError(f'blocked {name}')\n"
                    "    return real_import(name, *args, **kwargs)\n"
                    "builtins.__import__ = guarded_import\n"
                    "subprocess.check_call = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('pip called'))\n"
                    f"sys.argv = [{str(script_path)!r}, '--help']\n"
                    f"runpy.run_path({str(script_path)!r}, run_name='__main__')\n"
                )
                proc = subprocess.run(
                    [sys.executable, "-c", runner],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertIn("--mode", proc.stdout)
                self.assertIn("--out", proc.stdout)

    def test_module_docstrings_state_mode_all_is_default(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"docstring_{label}")
                doc = mod.__doc__ or ""
                self.assertIn("--mode all", doc)
                self.assertNotIn("(--mode schedule)  —— 默认", doc)
                self.assertNotIn("# 课表（默认）", doc)

    def test_top_level_exception_formatting_and_secret_redaction(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"top_err_{label}")

                # 1. Non-debug: concise error summary, no traceback, secrets redacted
                stderr_concise = io.StringIO()
                with (
                    mock.patch.dict(os.environ, {"HUT_PASSWORD": "env_top_secret"}, clear=False),
                    mock.patch.object(
                        mod,
                        "main",
                        side_effect=RuntimeError("auth failed with cli_secret_pw and env_top_secret"),
                    ),
                    contextlib.redirect_stderr(stderr_concise),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        mod._run_cli(["--user", "20250001", "--pwd", "cli_secret_pw"])

                self.assertEqual(ctx.exception.code, 1)
                concise_out = stderr_concise.getvalue()
                self.assertIn("RuntimeError", concise_out)
                self.assertIn("--debug", concise_out)
                self.assertNotIn("Traceback (most recent call last):", concise_out)
                self.assertNotIn("cli_secret_pw", concise_out)
                self.assertNotIn("env_top_secret", concise_out)
                self.assertIn("***", concise_out)

                # 2. --debug: prints full traceback, still redacts secrets
                stderr_debug = io.StringIO()
                with (
                    mock.patch.dict(os.environ, {"HUT_PASSWORD": "env_top_secret"}, clear=False),
                    mock.patch.object(
                        mod,
                        "main",
                        side_effect=RuntimeError("boom with cli_secret_pw and env_top_secret"),
                    ),
                    contextlib.redirect_stderr(stderr_debug),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        mod._run_cli(["--pwd=cli_secret_pw", "--debug"])

                self.assertEqual(ctx.exception.code, 1)
                debug_out = stderr_debug.getvalue()
                self.assertIn("Traceback (most recent call last):", debug_out)
                self.assertIn("RuntimeError", debug_out)
                self.assertNotIn("cli_secret_pw", debug_out)
                self.assertNotIn("env_top_secret", debug_out)

    def test_interactive_password_is_redacted_on_downstream_exception(self):
        for label, script_path in SCRIPTS:
            for debug_flag in (False, True):
                with (
                    self.subTest(crawler=label, debug=debug_flag),
                    tempfile.TemporaryDirectory() as tmpdir,
                ):
                    tmp_path = Path(tmpdir)
                    mod = _load_crawler(script_path, f"tty_err_{label}_{debug_flag}")
                    mod.SESSION_FILE = tmp_path / "missing_session.json"
                    interactive_secret = "tty_only_secret_98765"

                    clean_env = {
                        k: v for k, v in os.environ.items()
                        if k not in ("HUT_USERNAME", "HUT_PASSWORD")
                    }
                    argv = ["--mode", "info", "--term", "2025-2026-2"]
                    if debug_flag:
                        argv.append("--debug")

                    stdout = io.StringIO()
                    stderr = io.StringIO()
                    with (
                        mock.patch.dict(os.environ, clean_env, clear=True),
                        mock.patch.object(sys, "stdin", _FakeTTYStdin(True)),
                        mock.patch("builtins.input", return_value="20259999"),
                        mock.patch.object(mod.getpass, "getpass", return_value=interactive_secret),
                        mock.patch.object(
                            mod,
                            "_login_by_requests_with_html",
                            side_effect=RuntimeError(f"requests auth failed: {interactive_secret}"),
                        ),
                        mock.patch.object(
                            mod,
                            "login_and_get_cookies",
                            side_effect=RuntimeError(f"browser login failed: {interactive_secret}"),
                        ),
                        contextlib.redirect_stdout(stdout),
                        contextlib.redirect_stderr(stderr),
                    ):
                        with self.assertRaises(SystemExit) as ctx:
                            mod._run_cli(argv)

                    self.assertEqual(ctx.exception.code, 1)
                    out_text = stdout.getvalue()
                    err_text = stderr.getvalue()
                    self.assertNotIn(interactive_secret, out_text)
                    self.assertNotIn(interactive_secret, err_text)
                    self.assertIn("***", err_text)
                    if debug_flag:
                        self.assertIn("Traceback (most recent call last):", err_text)
                    else:
                        self.assertNotIn("Traceback (most recent call last):", err_text)

                    # Verify no shared global secret state leaks into a subsequent call
                    stderr_next = io.StringIO()
                    with (
                        mock.patch.dict(os.environ, clean_env, clear=True),
                        mock.patch.object(
                            mod,
                            "main",
                            side_effect=RuntimeError(f"unrelated message {interactive_secret}"),
                        ),
                        contextlib.redirect_stderr(stderr_next),
                    ):
                        with self.assertRaises(SystemExit) as ctx_next:
                            mod._run_cli(["--mode", "info", "--term", "2025-2026-2"])
                    self.assertEqual(ctx_next.exception.code, 1)
                    self.assertIn(interactive_secret, stderr_next.getvalue())

    def test_run_cli_matches_argparse_for_abbreviated_pwd_and_debug_flags(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"arg_equiv_{label}")
                clean_env = {
                    k: v for k, v in os.environ.items()
                    if k not in ("HUT_USERNAME", "HUT_PASSWORD")
                }

                # 1. Abbreviated --pw and --deb match argparse semantics
                for pwd_argv in (
                    ["--pw", "abbr_secret_pw", "--deb"],
                    ["--pw=abbr_secret_pw", "--deb"],
                ):
                    stderr = io.StringIO()
                    with (
                        mock.patch.dict(os.environ, clean_env, clear=True),
                        mock.patch.object(
                            mod,
                            "main",
                            side_effect=RuntimeError("boom abbr_secret_pw"),
                        ),
                        contextlib.redirect_stderr(stderr),
                    ):
                        with self.assertRaises(SystemExit) as ctx:
                            mod._run_cli(pwd_argv)
                    self.assertEqual(ctx.exception.code, 1)
                    err_text = stderr.getvalue()
                    self.assertIn("Traceback (most recent call last):", err_text)
                    self.assertNotIn("abbr_secret_pw", err_text)
                    self.assertIn("***", err_text)

                # 2. Option value "--out=--debug" must not enable --debug traceback
                stderr_val = io.StringIO()
                with (
                    mock.patch.dict(os.environ, clean_env, clear=True),
                    mock.patch.object(
                        mod,
                        "main",
                        side_effect=RuntimeError("boom cli_val_pw"),
                    ),
                    contextlib.redirect_stderr(stderr_val),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        mod._run_cli(["--out=--debug", "--pw", "cli_val_pw"])
                self.assertEqual(ctx.exception.code, 1)
                err_val_text = stderr_val.getvalue()
                self.assertNotIn("Traceback (most recent call last):", err_val_text)
                self.assertNotIn("cli_val_pw", err_val_text)
                self.assertIn("***", err_val_text)


if __name__ == "__main__":
    unittest.main()
