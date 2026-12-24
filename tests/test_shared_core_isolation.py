# -*- coding: utf-8 -*-
"""Unit tests for hut_schedule_core extraction, per-module monkeypatch isolation,
parameterized engine strings, and CLI entrypoint behavior.
"""

import ast
import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
PLAYWRIGHT_SCRIPT = REPO_ROOT / "playwright" / "hut_schedule.py"
SELENIUM_SCRIPT = REPO_ROOT / "selenium" / "hut_schedule.py"


def _load_module(script_path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _StubResp:
    def __init__(self, text: str):
        self.text = text
        self.apparent_encoding = "utf-8"
        self.encoding = "utf-8"


class _StubSession:
    def __init__(self, text: str = ""):
        self._text = text

    def get(self, url, params=None, timeout=20, allow_redirects=True):
        return _StubResp(self._text)

    def close(self):
        pass


class SharedCoreIsolationTests(unittest.TestCase):
    def test_entrypoint_ast_has_no_duplicated_shared_definitions(self):
        pw_tree = ast.parse(PLAYWRIGHT_SCRIPT.read_text(encoding="utf-8"))
        se_tree = ast.parse(SELENIUM_SCRIPT.read_text(encoding="utf-8"))

        pw_defs = {
            node.name
            for node in pw_tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        se_defs = {
            node.name
            for node in se_tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }

        self.assertEqual(pw_defs, {"check_and_install_base_dependencies", "login_and_get_cookies"})
        self.assertEqual(se_defs, {"login_and_get_cookies"})

    def test_monkeypatch_isolation_between_playwright_and_selenium_modules(self):
        pw_mod = _load_module(PLAYWRIGHT_SCRIPT, "iso_pw_mod")
        se_mod = _load_module(SELENIUM_SCRIPT, "iso_se_mod")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            pw_session_file = tmp_path / "pw_session.json"
            se_session_file = tmp_path / "se_session.json"

            # 1. SESSION_FILE isolation
            with (
                mock.patch.object(pw_mod, "SESSION_FILE", pw_session_file),
                mock.patch.object(se_mod, "SESSION_FILE", se_session_file),
            ):
                pw_mod.save_cookies({"JSESSIONID": "pw-only"})
                self.assertEqual(pw_mod.load_cookies(), {"JSESSIONID": "pw-only"})
                self.assertIsNone(se_mod.load_cookies())

            # 2. json module replacement isolation
            fake_json = types.SimpleNamespace(
                dump=mock.Mock(side_effect=RuntimeError("pw-json-boom")),
                load=pw_mod.json.load,
            )
            with (
                mock.patch.object(pw_mod, "SESSION_FILE", pw_session_file),
                mock.patch.object(se_mod, "SESSION_FILE", se_session_file),
                mock.patch.object(pw_mod, "json", fake_json),
            ):
                with self.assertRaisesRegex(RuntimeError, "pw-json-boom"):
                    pw_mod.save_cookies({"JSESSIONID": "fail"})
                se_mod.save_cookies({"JSESSIONID": "se-ok"})
                self.assertEqual(se_mod.load_cookies(), {"JSESSIONID": "se-ok"})

            # 3. _make_session and WafSession isolation
            fake_pw_sess = _StubSession("<select id='xnxq01id'><option value='2025-2026-2' selected>2025-2026-2</option></select>")
            fake_se_sess = _StubSession("<select id='xnxq01id'><option value='2024-2025-1' selected>2024-2025-1</option></select>")
            with (
                mock.patch.object(pw_mod, "_make_session", return_value=fake_pw_sess),
                mock.patch.object(se_mod, "_make_session", return_value=fake_se_sess),
            ):
                self.assertEqual(pw_mod.fetch_server_terms({})[0], "2025-2026-2")
                self.assertEqual(se_mod.fetch_server_terms({})[0], "2024-2025-1")

            self.assertIsNot(pw_mod.WafSession, se_mod.WafSession)

            # 4. _login_by_requests_with_html and login_and_get_cookies isolation
            with (
                mock.patch.object(pw_mod, "_login_by_requests_with_html", return_value=({"JSESSIONID": "pw-req"}, None)),
                mock.patch.object(se_mod, "_login_by_requests_with_html", return_value=({"JSESSIONID": "se-req"}, None)),
            ):
                self.assertEqual(pw_mod.login_by_requests("u", "p"), {"JSESSIONID": "pw-req"})
                self.assertEqual(se_mod.login_by_requests("u", "p"), {"JSESSIONID": "se-req"})

            # 5. time module replacement isolation on WafSession.request
            pw_sleeps = []
            se_sleeps = []
            fake_pw_time = types.SimpleNamespace(sleep=lambda s: pw_sleeps.append(s), time=pw_mod.time.time)
            fake_se_time = types.SimpleNamespace(sleep=lambda s: se_sleeps.append(s), time=se_mod.time.time)

            waf_resp = _StubResp("<html><script>location.replace(location.href.split('#')[0])</script></html>")
            with (
                mock.patch.object(pw_mod, "time", fake_pw_time),
                mock.patch.object(se_mod, "time", fake_se_time),
                mock.patch.object(pw_mod.requests.Session, "request", return_value=waf_resp),
            ):
                pw_sess = pw_mod.WafSession()
                try:
                    pw_sess.request("GET", "http://jwxt.hut.edu.cn/test")
                finally:
                    pw_sess.close()
                self.assertEqual(len(pw_sleeps), 3)
                self.assertEqual(len(se_sleeps), 0)

    def test_get_valid_session_logs_engine_specific_fallback_label(self):
        expected_labels = [
            (PLAYWRIGHT_SCRIPT, "pw_fallback_log", "将使用 Playwright 兜底登录 ..."),
            (SELENIUM_SCRIPT, "se_fallback_log", "将使用 Selenium 兜底登录 ..."),
        ]
        for script_path, mod_name, expected_msg in expected_labels:
            with self.subTest(script=script_path.parent.name), tempfile.TemporaryDirectory() as tmpdir:
                mod = _load_module(script_path, mod_name)
                buf = io.StringIO()
                with (
                    mock.patch.object(mod, "SESSION_FILE", Path(tmpdir) / "missing.json"),
                    mock.patch.object(mod, "_login_by_requests_with_html", side_effect=RuntimeError("captcha")),
                    mock.patch.object(mod, "login_and_get_cookies", return_value={"JSESSIONID": "browser"}),
                    mock.patch.object(mod, "_make_session", return_value=_StubSession()),
                    contextlib.redirect_stdout(buf),
                ):
                    cookies, main_html, sess = mod._get_valid_session("u", "p")
                self.assertEqual(cookies, {"JSESSIONID": "browser"})
                self.assertIsNone(main_html)
                self.assertIn(expected_msg, buf.getvalue())

    def test_fetch_server_terms_delegates_fallback_to_get_default_term(self):
        for label, script_path in [("playwright", PLAYWRIGHT_SCRIPT), ("selenium", SELENIUM_SCRIPT)]:
            with self.subTest(crawler=label):
                mod = _load_module(script_path, f"fallback_delegate_{label}")
                with (
                    mock.patch.object(mod, "_make_session", return_value=_StubSession("<html>no select</html>")),
                    mock.patch.object(mod, "_get_default_term", return_value="2099-2100-2") as mock_default,
                ):
                    current_term, all_terms = mod.fetch_server_terms({})
                mock_default.assert_called_once_with()
                self.assertEqual(current_term, "2099-2100-2")
                self.assertEqual(all_terms, ["2099-2100-2"])

    def test_cli_help_works_from_repo_root_and_subdirectories(self):
        cases = [
            (PLAYWRIGHT_SCRIPT, REPO_ROOT, "湖南工业大学教务爬虫 (Playwright 版)"),
            (PLAYWRIGHT_SCRIPT, REPO_ROOT / "playwright", "湖南工业大学教务爬虫 (Playwright 版)"),
            (SELENIUM_SCRIPT, REPO_ROOT, "湖南工业大学教务爬虫"),
            (SELENIUM_SCRIPT, REPO_ROOT / "selenium", "湖南工业大学教务爬虫"),
        ]
        for script_path, cwd, expected_desc in cases:
            with self.subTest(script=str(script_path), cwd=str(cwd)):
                proc = subprocess.run(
                    [sys.executable, str(script_path), "--help"],
                    cwd=str(cwd),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertIn(expected_desc, proc.stdout)
                if script_path == SELENIUM_SCRIPT:
                    self.assertNotIn("(Playwright 版)", proc.stdout)
                for flag in ("--user", "--pwd", "--term", "--week", "--kbjcmsid", "--headless", "--relogin", "--dump-menu", "--mode", "--out", "--debug"):
                    self.assertIn(flag, proc.stdout)

    def test_explicit_core_term_override_preserved_across_both_entrypoints(self):
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        import hut_schedule_core

        explicit_term = "2000-2001-2"

        class _RecordingSession:
            def __init__(self):
                self.calls = []

            def get(self, url, params=None, timeout=20, allow_redirects=True):
                self.calls.append((url, dict(params or {})))
                return _StubResp('<table class="qz-weeklyTable"></table>')

            def close(self):
                pass

        with mock.patch.object(hut_schedule_core, "TERM", explicit_term):
            # 1. Direct bind_entrypoint + empty args parsing for both engines
            for engine, desc in [
                ("Playwright", "湖南工业大学教务爬虫 (Playwright 版)"),
                ("Selenium", "湖南工业大学教务爬虫"),
            ]:
                with self.subTest(mode="bind_entrypoint", engine=engine):
                    ns = {"__name__": f"bound_{engine.lower()}"}
                    hut_schedule_core.bind_entrypoint(
                        ns,
                        fallback_engine=engine,
                        cli_description=desc,
                    )
                    self.assertEqual(ns["TERM"], explicit_term)
                    parsed_empty = ns["_build_arg_parser"]().parse_args([])
                    self.assertEqual(parsed_empty.term, explicit_term)
                    parsed_cli = ns["_build_arg_parser"]().parse_args(["--term", "2025-2026-1"])
                    self.assertEqual(parsed_cli.term, "2025-2026-1")

            # 2. Loading real entrypoint modules preserves core.TERM in CLI parser & fetch_schedule_html
            for label, script_path in [("playwright", PLAYWRIGHT_SCRIPT), ("selenium", SELENIUM_SCRIPT)]:
                with self.subTest(mode="entrypoint_module", crawler=label):
                    mod = _load_module(script_path, f"term_override_{label}")
                    self.assertEqual(mod.TERM, explicit_term)
                    self.assertEqual(mod._build_arg_parser().parse_args([]).term, explicit_term)

                    rec_sess = _RecordingSession()
                    mod.fetch_schedule_html({"JSESSIONID": "ok"}, session=rec_sess)
                    self.assertEqual(len(rec_sess.calls), 1)
                    self.assertEqual(rec_sess.calls[0][1].get("xnxq01id"), explicit_term)


if __name__ == "__main__":
    unittest.main()
