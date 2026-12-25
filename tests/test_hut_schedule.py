# -*- coding: utf-8 -*-
"""Regression tests (unittest) for WafSession reuse, safe HTML caching,
backwards-compatible public APIs, and output parity in both
playwright/hut_schedule.py and selenium/hut_schedule.py.
"""

import contextlib
import importlib.util
import io
import json
import os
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
MAIN_HTML_NO_WEEK = (
    "<!DOCTYPE html><html><head><title>学生个人中心</title></head>"
    "<body><div>首页</div><a href='/logout'>退出</a></body></html>"
)
WAF_CHALLENGE_HTML = (
    "<html><body><script>location.replace(location.href.split('#')[0])</script></body></html>"
)
LOGIN_PAGE_HTML = "<html><body><h1>欢迎登录</h1><input name='RANDOMCODE'/></body></html>"
WEEK_JSON = json.dumps([{"qszc": 1, "jszc": 18}])
SCHEDULE_HTML = """<!DOCTYPE html>
<html><body>
<select id="xnxq01id">
  <option value="2025-2026-2" selected="selected">2025-2026-2</option>
  <option value="2025-2026-1">2025-2026-1</option>
</select>
<table class="qz-weeklyTable">
  <tr>
    <td>第一大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">高等数学A</div>
          <p class="qz-hasCourse-detaillists">老师：张教授 时间：1-16周[1-2节] 地点：崇德楼201 课程编号：MATH101 班级：计科2501 总人数：60 考核方式：考试 总学时：64</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr><td>备注</td><td>大学物理实验(1-8周); 毕业实习</td></tr>
</table>
</body></html>"""
EXAM_JSON = json.dumps({
    "code": 0,
    "count": 1,
    "data": [{
        "xqmc": "河东校区", "ksxq": "河东校区", "kssj": "2026-06-20 08:30-10:30",
        "js_mc": "崇德楼305", "kch": "MATH101", "kskcmc": "高等数学A",
        "jsxm": "张教授", "zwh": "12", "zkzh": "20250012", "ksccmc": "第一场", "bzywmc": "",
    }],
})
GRADE_JSON = json.dumps({
    "code": 0,
    "count": 1,
    "data": [{
        "xnxqid": "2025-2026-2", "kch": "MATH101", "kc_mc": "高等数学A",
        "ksdw": "理学院", "zcjstr": "92", "cjbs": "", "xf": "5.0",
        "zxs": "64", "jd": "4.2", "ksfs": "考试", "ksxz": "正常考试",
        "kcsx": "必修", "kcxzmc": "公共基础课", "bcxq": "", "txklb": "",
    }],
})
MENU_HTML = "<html><body><a href='/jsxsd/xskb/xskb_list.do'>个人课表</a></body></html>"


def _load_crawler(script_path: Path, suffix: str):
    mod_name = f"hut_crawler_{script_path.parent.name}_{suffix}"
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


class MockTransport:
    """Tracks WafSession instances, close() calls, and every HTTP request."""

    def __init__(self, overrides: dict | None = None):
        self.overrides = overrides or {}
        self.sessions: list = []
        self.closed_sessions: list = []
        self.requests: list[dict] = []

    def build_session_class(self, base_waf_cls):
        transport = self

        class MockWafSession(base_waf_cls):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                transport.sessions.append(self)

            def close(self):
                transport.closed_sessions.append(self)
                super().close()

        return MockWafSession

    def handle_request(self, method, url, *args, **kwargs):
        params = kwargs.get("params") or {}
        data = kwargs.get("data") or {}
        self.requests.append({
            "method": method,
            "url": url,
            "params": dict(params),
            "data": dict(data),
        })

        for key, value in self.overrides.items():
            if key in url:
                body = value(url, params, data) if callable(value) else value
                if isinstance(body, requests.Response):
                    return body
                return _make_response(url, body)

        if "/framework/xsMainV.htmlx" in url:
            return _make_response(url, MAIN_HTML)
        if "/xskb/jxzlzc_xnxq_ajax" in url:
            return _make_response(url, WEEK_JSON)
        if "/xskb/xskb_list.do" in url:
            return _make_response(url, SCHEDULE_HTML)
        if "/xsks/xsksap_query" in url:
            return _make_response(url, "<html>exam query</html>")
        if "/xsks/xsksap_list" in url:
            return _make_response(url, EXAM_JSON)
        if "/kscj/cjcx_frm" in url:
            return _make_response(url, "<html>grade frm</html>")
        if "/kscj/cjcx_list" in url:
            return _make_response(url, GRADE_JSON)
        if "/framework/xsMain_left.htmlx" in url:
            return _make_response(url, MENU_HTML)
        return _make_response(url, "", status_code=404)

    def make_session_request_stub(self):
        def _request(_sess, method, url, *args, **kwargs):
            return self.handle_request(method, url, *args, **kwargs)

        return _request


class _MinimalFakeSessionWithoutClose:
    """Matches test doubles (e.g. PR #6 _FakeSession) that omit close()."""

    def __init__(self, responses: dict[str, requests.Response]):
        self._responses = responses

    def get(self, url, params=None, timeout=20, allow_redirects=True):
        for key, resp in self._responses.items():
            if key in url:
                return resp
        return _make_response(url, "", status_code=404)

    def post(self, url, data=None, timeout=20):
        return self.get(url, params=data, timeout=timeout)


def _setup_cached_session(mod, tmp_path: Path):
    session_file = tmp_path / ".hut_session.json"
    session_file.write_text(
        json.dumps({"ts": time.time(), "cookies": {"JSESSIONID": "cached-id"}}),
        encoding="utf-8",
    )
    mod.SESSION_FILE = session_file


def _run_main(mod, argv: list[str], tmp_path: Path, transport: MockTransport):
    prev_cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        with (
            mock.patch.object(mod, "WafSession", transport.build_session_class(mod.WafSession)),
            mock.patch.object(requests.Session, "request", transport.make_session_request_stub()),
            mock.patch.object(sys, "argv", ["hut_schedule.py", *argv]),
        ):
            mod.main()
    finally:
        os.chdir(prev_cwd)


class HutScheduleRegressionTests(unittest.TestCase):
    def test_cached_mode_all_explicit_term_uses_one_session_and_seven_requests(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"mode_all_explicit_{label}")
                _setup_cached_session(mod, tmp_path)
                out_file = tmp_path / "out.json"
                transport = MockTransport()

                _run_main(
                    mod,
                    ["--mode", "all", "--term", "2025-2026-2", "--out", str(out_file)],
                    tmp_path,
                    transport,
                )

                self.assertEqual(len(transport.sessions), 1)
                self.assertEqual(len(transport.closed_sessions), 1)
                self.assertEqual(len(transport.requests), 7)

                urls = [r["url"] for r in transport.requests]
                self.assertEqual(sum("/framework/xsMainV.htmlx" in u for u in urls), 1)
                self.assertEqual(sum("/xskb/jxzlzc_xnxq_ajax" in u for u in urls), 1)
                self.assertEqual(sum("/xskb/xskb_list.do" in u for u in urls), 1)
                self.assertEqual(sum("/framework/xsMain_left.htmlx" in u for u in urls), 0)
                self.assertFalse((tmp_path / "scratch" / "menu_links.txt").exists())

                # Preserve server-side form-context request ordering
                self.assertLess(
                    urls.index(mod.JWXT_BASE + "/xsks/xsksap_query"),
                    urls.index(mod.JWXT_BASE + "/xsks/xsksap_list"),
                )
                self.assertLess(
                    urls.index(mod.JWXT_BASE + "/kscj/cjcx_frm"),
                    urls.index(mod.JWXT_BASE + "/kscj/cjcx_list"),
                )

                payload = json.loads(out_file.read_text(encoding="utf-8"))
                self.assertEqual(list(payload.keys()), ["学期信息", "学期", "课程", "备注", "考试安排", "成绩"])
                self.assertEqual(payload["学期信息"]["当前周次"], 13)
                self.assertEqual(payload["学期"], "2025-2026-2")
                self.assertEqual(len(payload["课程"]), 1)
                self.assertEqual(len(payload["考试安排"]), 1)
                self.assertEqual(len(payload["成绩"]), 1)

    def test_cached_mode_schedule_explicit_term_uses_one_session_and_three_requests(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"mode_schedule_explicit_{label}")
                _setup_cached_session(mod, tmp_path)
                out_file = tmp_path / "schedule.json"
                transport = MockTransport()

                _run_main(
                    mod,
                    ["--mode", "schedule", "--term", "2025-2026-2", "--out", str(out_file)],
                    tmp_path,
                    transport,
                )

                self.assertEqual(len(transport.sessions), 1)
                self.assertEqual(len(transport.closed_sessions), 1)
                self.assertEqual(len(transport.requests), 3)

                urls = [r["url"] for r in transport.requests]
                self.assertEqual(urls, [mod.MAIN_PAGE, mod.KB_API, mod.WEEK_API])

                payload = json.loads(out_file.read_text(encoding="utf-8"))
                self.assertEqual(list(payload.keys()), ["学期", "课程", "备注", "学期信息"])
                self.assertEqual(payload["学期信息"]["当前周次"], 13)

    def test_term_auto_always_fetches_schedule_with_explicit_term_and_week_params(self):
        for label, script_path in SCRIPTS:
            for mode, expected_reqs in [("schedule", 4), ("all", 8)]:
                with self.subTest(crawler=label, mode=mode), tempfile.TemporaryDirectory() as tmpdir:
                    tmp_path = Path(tmpdir)
                    mod = _load_crawler(script_path, f"term_auto_{mode}_{label}")
                    _setup_cached_session(mod, tmp_path)
                    out_file = tmp_path / f"{mode}_auto.json"
                    transport = MockTransport()

                    _run_main(
                        mod,
                        ["--mode", mode, "--term", "auto", "--out", str(out_file)],
                        tmp_path,
                        transport,
                    )

                    self.assertEqual(len(transport.sessions), 1)
                    self.assertEqual(len(transport.closed_sessions), 1)
                    self.assertEqual(len(transport.requests), expected_reqs)

                    kb_reqs = [r for r in transport.requests if mod.KB_API in r["url"]]
                    self.assertEqual(len(kb_reqs), 2)
                    self.assertEqual(kb_reqs[0]["params"], {"viweType": "0"})
                    self.assertEqual(
                        kb_reqs[1]["params"],
                        {"viweType": "0", "xnxq01id": "2025-2026-2", "zc": ""},
                    )

                    if mode == "all":
                        grade_reqs = [r for r in transport.requests if "/kscj/cjcx_list" in r["url"]]
                        self.assertEqual(len(grade_reqs), 1)
                        self.assertEqual(grade_reqs[0]["params"]["kksj"], "")

                    payload = json.loads(out_file.read_text(encoding="utf-8"))
                    self.assertEqual(payload["学期"], "2025-2026-2")
                    self.assertEqual(len(payload["课程"]), 1)

    def test_dump_menu_opt_in_uses_shared_session_and_writes_file(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"dump_menu_{label}")
                _setup_cached_session(mod, tmp_path)
                transport = MockTransport()

                _run_main(
                    mod,
                    ["--mode", "info", "--term", "2025-2026-2", "--dump-menu"],
                    tmp_path,
                    transport,
                )

                self.assertEqual(len(transport.sessions), 1)
                self.assertEqual(len(transport.closed_sessions), 1)
                self.assertEqual(
                    sum("/framework/xsMain_left.htmlx" in r["url"] for r in transport.requests), 1
                )
                menu_file = tmp_path / "scratch" / "menu_links.txt"
                self.assertTrue(menu_file.exists())
                self.assertIn("个人课表: /jsxsd/xskb/xskb_list.do", menu_file.read_text(encoding="utf-8"))

    def test_browser_fallback_fetches_main_page_once_in_semester_info(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"browser_fallback_{label}")
                mod.SESSION_FILE = tmp_path / "missing_session.json"
                transport = MockTransport()

                with (
                    mock.patch.object(mod, "_login_by_requests_with_html", side_effect=RuntimeError("captcha")),
                    mock.patch.object(mod, "login_and_get_cookies", return_value={"JSESSIONID": "browser-id"}),
                ):
                    _run_main(
                        mod,
                        ["--user", "testuser", "--pwd", "testpwd", "--mode", "info", "--term", "2025-2026-2"],
                        tmp_path,
                        transport,
                    )

                self.assertEqual(len(transport.sessions), 1)
                self.assertEqual(len(transport.closed_sessions), 1)
                self.assertEqual([r["url"] for r in transport.requests], [mod.MAIN_PAGE, mod.WEEK_API])

    def test_login_by_requests_reuses_main_page_html(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"login_requests_{label}")
                mod.SESSION_FILE = tmp_path / "missing_session.json"
                transport = MockTransport()

                with mock.patch.object(
                    mod, "_login_by_requests_with_html", return_value=({"JSESSIONID": "req-id"}, MAIN_HTML)
                ):
                    _run_main(
                        mod,
                        ["--user", "testuser", "--pwd", "testpwd", "--mode", "info", "--term", "2025-2026-2"],
                        tmp_path,
                        transport,
                    )

                self.assertEqual(len(transport.sessions), 1)
                self.assertEqual(len(transport.closed_sessions), 1)
                self.assertEqual([r["url"] for r in transport.requests], [mod.WEEK_API])

    def test_public_apis_preserve_return_types_and_no_truthiness_trap(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"public_api_{label}")
                _setup_cached_session(mod, tmp_path)

                # 1. validate_cookies returns strict bool (False must be falsy!)
                valid_transport = MockTransport()
                with (
                    mock.patch.object(mod, "WafSession", valid_transport.build_session_class(mod.WafSession)),
                    mock.patch.object(requests.Session, "request", valid_transport.make_session_request_stub()),
                ):
                    res_valid = mod.validate_cookies({"JSESSIONID": "ok"})
                self.assertIs(res_valid, True)
                self.assertEqual(len(valid_transport.closed_sessions), 1)

                for bad_name, bad_html in [("login", LOGIN_PAGE_HTML), ("waf", WAF_CHALLENGE_HTML)]:
                    bad_transport = MockTransport(overrides={"/framework/xsMainV.htmlx": bad_html})
                    with (
                        mock.patch.object(mod, "WafSession", bad_transport.build_session_class(mod.WafSession)),
                        mock.patch.object(requests.Session, "request", bad_transport.make_session_request_stub()),
                        mock.patch.object(mod.time, "sleep", lambda _s: None),
                    ):
                        res_invalid = mod.validate_cookies({"JSESSIONID": "expired"})
                    self.assertIs(res_invalid, False, msg=f"validate_cookies must return False for {bad_name}")
                    self.assertFalse(bool(res_invalid))
                    self.assertEqual(len(bad_transport.closed_sessions), 1)

                # 2. get_valid_cookies returns dict and closes its WafSession internally
                gvc_transport = MockTransport()
                with (
                    mock.patch.object(mod, "WafSession", gvc_transport.build_session_class(mod.WafSession)),
                    mock.patch.object(requests.Session, "request", gvc_transport.make_session_request_stub()),
                ):
                    cookies = mod.get_valid_cookies("u", "p")
                self.assertIsInstance(cookies, dict)
                self.assertEqual(cookies, {"JSESSIONID": "cached-id"})
                self.assertEqual(len(gvc_transport.sessions), 1)
                self.assertEqual(len(gvc_transport.closed_sessions), 1)

                # 3. login_by_requests returns dict
                with mock.patch.object(
                    mod, "_login_by_requests_with_html", return_value=({"JSESSIONID": "direct"}, MAIN_HTML)
                ):
                    direct_cookies = mod.login_by_requests("u", "p")
                self.assertIsInstance(direct_cookies, dict)
                self.assertEqual(direct_cookies, {"JSESSIONID": "direct"})

    def test_waf_or_weekless_main_page_html_is_never_cached_and_falls_back(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"waf_cache_guard_{label}")

                # Week-less main page is valid login, but cached HTML must be None
                transport_no_week = MockTransport(overrides={"/framework/xsMainV.htmlx": MAIN_HTML_NO_WEEK})
                with (
                    mock.patch.object(mod, "WafSession", transport_no_week.build_session_class(mod.WafSession)),
                    mock.patch.object(requests.Session, "request", transport_no_week.make_session_request_stub()),
                ):
                    is_valid, cached_html = mod._validate_cookies_with_html({"JSESSIONID": "ok"})
                self.assertTrue(is_valid)
                self.assertIsNone(cached_html)

                # Passing WAF challenge HTML into fetch_semester_info must trigger a fresh WafSession fetch
                transport_fresh = MockTransport()
                with (
                    mock.patch.object(mod, "WafSession", transport_fresh.build_session_class(mod.WafSession)),
                    mock.patch.object(requests.Session, "request", transport_fresh.make_session_request_stub()),
                ):
                    info = mod.fetch_semester_info(
                        {"JSESSIONID": "ok"}, "2025-2026-2", main_page_html=WAF_CHALLENGE_HTML
                    )
                self.assertEqual(info["当前周次"], 13)
                self.assertIsNotNone(info["开学日期"])
                self.assertEqual(
                    [r["url"] for r in transport_fresh.requests], [mod.MAIN_PAGE, mod.WEEK_API]
                )

    def test_login_by_requests_uses_waf_session_and_rejects_persistent_waf(self):
        from Crypto.PublicKey import RSA

        rsa_pem = RSA.generate(1024).publickey().export_key().decode("utf-8")
        cas_html = "<form><input name='execution' value='e1s1'/></form>"

        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label, case="transient_waf"):
                mod = _load_crawler(script_path, f"login_waf_retry_{label}")
                main_calls = {"count": 0}

                def fake_request(sess, method, url, *args, **kwargs):
                    if "cas/login" in url and method.upper() == "GET":
                        return _make_response(url, cas_html)
                    if "jwt/publicKey" in url:
                        return _make_response(url, rsa_pem)
                    if "cas/login" in url and method.upper() == "POST":
                        sess.cookies.set("JSESSIONID", "fresh-login-id", domain="jwxt.hut.edu.cn")
                        return _make_response(url, "<html>ok</html>")
                    if "/framework/xsMainV.htmlx" in url:
                        main_calls["count"] += 1
                        if main_calls["count"] == 1:
                            return _make_response(url, WAF_CHALLENGE_HTML)
                        return _make_response(url, MAIN_HTML)
                    return _make_response(url, "", status_code=404)

                transport = MockTransport()
                with (
                    mock.patch.object(mod, "WafSession", transport.build_session_class(mod.WafSession)),
                    mock.patch.object(requests.Session, "request", fake_request),
                    mock.patch.object(mod.time, "sleep", lambda _s: None),
                ):
                    cookies, cached_html = mod._login_by_requests_with_html("u", "p")
                self.assertEqual(main_calls["count"], 2)
                self.assertEqual(cookies.get("JSESSIONID"), "fresh-login-id")
                self.assertEqual(cached_html, MAIN_HTML)
                self.assertEqual(len(transport.closed_sessions), 1)

            with self.subTest(crawler=label, case="persistent_waf"):
                mod = _load_crawler(script_path, f"login_waf_fail_{label}")

                def fake_request_waf(sess, method, url, *args, **kwargs):
                    if "cas/login" in url and method.upper() == "GET":
                        return _make_response(url, cas_html)
                    if "jwt/publicKey" in url:
                        return _make_response(url, rsa_pem)
                    if "cas/login" in url and method.upper() == "POST":
                        sess.cookies.set("JSESSIONID", "waf-id", domain="jwxt.hut.edu.cn")
                        return _make_response(url, "<html>ok</html>")
                    if "/framework/xsMainV.htmlx" in url:
                        return _make_response(url, WAF_CHALLENGE_HTML)
                    return _make_response(url, "", status_code=404)

                transport = MockTransport()
                with (
                    mock.patch.object(mod, "WafSession", transport.build_session_class(mod.WafSession)),
                    mock.patch.object(requests.Session, "request", fake_request_waf),
                    mock.patch.object(mod.time, "sleep", lambda _s: None),
                ):
                    with self.assertRaises(RuntimeError):
                        mod._login_by_requests_with_html("u", "p")
                self.assertEqual(len(transport.closed_sessions), 1)

    def test_standalone_helpers_work_without_session_argument(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                mod = _load_crawler(script_path, f"standalone_{label}")
                transport = MockTransport()
                prev_cwd = os.getcwd()
                os.chdir(tmp_path)
                try:
                    with (
                        mock.patch.object(mod, "WafSession", transport.build_session_class(mod.WafSession)),
                        mock.patch.object(requests.Session, "request", transport.make_session_request_stub()),
                    ):
                        cookies = {"JSESSIONID": "standalone-id"}
                        self.assertIs(mod.validate_cookies(cookies), True)

                        term, terms = mod.fetch_server_terms(cookies)
                        self.assertEqual(term, "2025-2026-2")
                        self.assertEqual(terms, ["2025-2026-2", "2025-2026-1"])

                        info = mod.fetch_semester_info(cookies, "2025-2026-2")
                        self.assertEqual(info["当前周次"], 13)

                        sched_html = mod.fetch_schedule_html(cookies, term="2025-2026-2")
                        self.assertIn("qz-weeklyTable", sched_html)

                        exams = mod.fetch_exams(cookies, "2025-2026-2")
                        self.assertEqual(len(exams), 1)

                        grades = mod.fetch_grades(cookies, "2025-2026-2")
                        self.assertEqual(len(grades), 1)

                        mod.dump_menu_links(cookies)
                        self.assertTrue((tmp_path / "scratch" / "menu_links.txt").exists())
                finally:
                    os.chdir(prev_cwd)

                self.assertEqual(len(transport.sessions), 7)
                self.assertEqual(len(transport.closed_sessions), 7)

    def test_fake_session_without_close_method_is_supported(self):
        """Compatibility check for PR #6's _FakeSession which does not define close()."""
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"no_close_{label}")
                fake_sess = _MinimalFakeSessionWithoutClose({
                    "/xskb/xskb_list.do": _make_response(mod.KB_API, SCHEDULE_HTML),
                    "/framework/xsMainV.htmlx": _make_response(mod.MAIN_PAGE, MAIN_HTML),
                    "/xskb/jxzlzc_xnxq_ajax": _make_response(mod.WEEK_API, WEEK_JSON),
                })
                with mock.patch.object(mod, "_make_session", return_value=fake_sess):
                    current_term, all_terms = mod.fetch_server_terms({})
                    self.assertEqual(current_term, "2025-2026-2")
                    self.assertEqual(all_terms, ["2025-2026-2", "2025-2026-1"])
                    self.assertIs(mod.validate_cookies({}), True)
                    info = mod.fetch_semester_info({}, "2025-2026-2")
                    self.assertEqual(info["当前周次"], 13)

    def test_waf_session_retry_preserved(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"waf_retry_{label}")
                attempts = {"count": 0}

                def fake_request(_self, method, url, *args, **kwargs):
                    attempts["count"] += 1
                    if attempts["count"] == 1:
                        return _make_response(url, WAF_CHALLENGE_HTML)
                    return _make_response(url, MAIN_HTML)

                with (
                    mock.patch.object(requests.Session, "request", fake_request),
                    mock.patch.object(mod.time, "sleep", lambda _s: None),
                ):
                    sess = mod._make_session({"JSESSIONID": "waf-id"})
                    try:
                        resp = sess.get(mod.MAIN_PAGE)
                        self.assertEqual(attempts["count"], 2)
                        self.assertIn("第13周", resp.text)
                    finally:
                        sess.close()

    def test_playwright_and_selenium_json_output_byte_identical(self):
        for mode in ["all", "schedule", "exam", "grade", "info"]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                outputs = {}
                for idx, (name, script_path) in enumerate(SCRIPTS):
                    mod = _load_crawler(script_path, f"parity_{mode}_{idx}")
                    sub = tmp_path / name
                    sub.mkdir()
                    _setup_cached_session(mod, sub)
                    out_file = sub / f"{mode}.json"
                    transport = MockTransport()
                    _run_main(
                        mod,
                        ["--mode", mode, "--term", "2025-2026-2", "--out", str(out_file)],
                        sub,
                        transport,
                    )
                    outputs[name] = out_file.read_bytes()

                self.assertEqual(outputs["playwright"], outputs["selenium"])

    def test_parse_weeks_edge_cases_and_variants(self):
        cases = [
            ("1-16周[1-2节]", "1-16"),
            ("1-8周[3-4节]", "1-8"),
            ("1,3,5周[1-2节]", "1,3,5"),
            ("1-15(单周)[1-2节]", "1-15(单)"),
            ("2-16（双周）[3-4节]", "2-16(双)"),
            ("1-15单周[9-10节]", "1-15(单)"),
            ("2-16双周[5-6节]", "2-16(双)"),
            ("1-15周(单)[1-2节]", "1-15(单)"),
            ("2-16周（双）[1-2节]", "2-16(双)"),
            ("1-15周(单周)[1-2节]", "1-15(单)"),
            ("1-15(单)[1-2节]", "1-15(单)"),
            ("1-8周,10-16周[1-2节]", "1-8,10-16"),
            ("1-8周，10-16周[3-4节]", "1-8,10-16"),
            ("1-7(单周),9-15(单周)[5-6节]", "1-7(单),9-15(单)"),
            ("1-8周(单),10-16周（双）[7-8节]", "1-8(单),10-16(双)"),
            ("1-8周,9-15单周[1-2节]", "1-8,9-15(单)"),
            ("1-7,9-15(单周)[1-2节]", "1-7,9-15(单)"),
            ("", ""),
            (None, ""),
            ("[1-2节]", ""),
            ("待定[1-2节]", ""),
        ]
        for label, script_path in SCRIPTS:
            mod = _load_crawler(script_path, f"parse_weeks_{label}")
            for raw, expected in cases:
                with self.subTest(crawler=label, raw=raw):
                    self.assertEqual(mod._parse_weeks(raw), expected)

            # _parse_detail on abnormal text without 周 must not crash
            with self.subTest(crawler=label, case="detail_missing_week_char"):
                detail = mod._parse_detail("老师：陈老师 时间：[1-2节] 地点：崇德楼101")
                self.assertEqual(detail["周次"], "")
                self.assertEqual(detail["节次"], "1-2")
                self.assertEqual(detail["教师"], "陈老师")
                self.assertEqual(detail["地点"], "崇德楼101")

    def test_synthetic_schedule_week_parsing_and_parity(self):
        synthetic_html = """<!DOCTYPE html>
<html><body>
<table class="qz-weeklyTable">
  <tr>
    <td>第一大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">高等数学A</div>
          <p class="qz-hasCourse-detaillists">老师：张教授 时间：1-16周[1-2节] 地点：崇德楼201 课程编号：MATH101</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">工程制图</div>
          <p class="qz-hasCourse-detaillists">老师：李老师 时间：1-8周[1-2节] 地点：明德楼102 课程编号：ENG102</p>
        </li>
      </ul>
    </td>
    <td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">大学体育</div>
          <p class="qz-hasCourse-detaillists">老师：王教练 时间：1-7(单周),10-16周（双）[1-2节] 课程编号：PE101</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>第二大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">大学物理实验</div>
          <p class="qz-hasCourse-detaillists">老师：赵老师 时间：1-15(单周)[3-4节] 地点：实验楼301</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">电路实验</div>
          <p class="qz-hasCourse-detaillists">老师：孙老师 时间：2-16（双周）[3-4节] 地点：实验楼302</p>
        </li>
      </ul>
    </td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">形势与政策</div>
          <p class="qz-hasCourse-detaillists">老师：周老师 时间：1,3,5周[3-4节] 地点：报告厅1</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>第三大节</td>
    <td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">概率论与数理统计</div>
          <p class="qz-hasCourse-detaillists">老师：钱教授 时间：1-15周(单)[5-6节] 地点：崇德楼305</p>
        </li>
      </ul>
    </td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">离散数学</div>
          <p class="qz-hasCourse-detaillists">老师：吴教授 时间：2-16周（双）[5-6节] 地点：崇德楼306</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>第四大节</td>
    <td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">数据结构</div>
          <p class="qz-hasCourse-detaillists">老师：郑教授 时间：1-8周,10-16周[7-8节] 地点：信息楼401</p>
        </li>
      </ul>
    </td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">创新创业实践</div>
          <p class="qz-hasCourse-detaillists">时间：1-8周，10-16周[7-8节] 地点：创新中心201</p>
        </li>
      </ul>
    </td>
    <td></td><td></td>
  </tr>
  <tr>
    <td>第五大节</td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">科技论文写作</div>
          <p class="qz-hasCourse-detaillists">老师：冯教授 时间：1-15单周[9-10节] 地点：公共楼501</p>
        </li>
      </ul>
    </td>
  </tr>
  <tr><td>备注</td><td>生产实习(17-18周); 劳动教育；毕业设计动员</td></tr>
</table>
</body></html>"""

        expected_courses = [
            ("高等数学A", "星期一", 1, "第一大节", "1-2", "1-16", "张教授", "崇德楼201"),
            ("工程制图", "星期一", 1, "第一大节", "1-2", "1-8", "李老师", "明德楼102"),
            ("大学体育", "星期三", 3, "第一大节", "1-2", "1-7(单),10-16(双)", "王教练", ""),
            ("大学物理实验", "星期一", 1, "第二大节", "3-4", "1-15(单)", "赵老师", "实验楼301"),
            ("电路实验", "星期一", 1, "第二大节", "3-4", "2-16(双)", "孙老师", "实验楼302"),
            ("形势与政策", "星期二", 2, "第二大节", "3-4", "1,3,5", "周老师", "报告厅1"),
            ("概率论与数理统计", "星期二", 2, "第三大节", "5-6", "1-15(单)", "钱教授", "崇德楼305"),
            ("离散数学", "星期三", 3, "第三大节", "5-6", "2-16(双)", "吴教授", "崇德楼306"),
            ("数据结构", "星期四", 4, "第四大节", "7-8", "1-8,10-16", "郑教授", "信息楼401"),
            ("创新创业实践", "星期五", 5, "第四大节", "7-8", "1-8,10-16", "", "创新中心201"),
            ("科技论文写作", "星期日", 7, "第五大节", "9-10", "1-15(单)", "冯教授", "公共楼501"),
        ]
        expected_remarks = ["生产实习(17-18周)", "劳动教育", "毕业设计动员"]

        serialized = {}
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"synthetic_schedule_{label}")
                courses, remarks = mod.parse_schedule(synthetic_html)
                self.assertEqual(len(courses), len(expected_courses))
                actual = [
                    (
                        c["课程名"],
                        c["星期"],
                        c["星期序号"],
                        c["大节"],
                        c["节次"],
                        c["周次"],
                        c["教师"],
                        c["地点"],
                    )
                    for c in courses
                ]
                self.assertEqual(actual, expected_courses)
                self.assertEqual(remarks, expected_remarks)
                serialized[label] = json.dumps(
                    {"课程": courses, "备注": remarks}, ensure_ascii=False, indent=2
                ).encode("utf-8")

        self.assertEqual(serialized["playwright"], serialized["selenium"])

    def test_parse_parenthesized_weeks_and_fullwidth_periods(self):
        cases = [
            ("1-16(周)[1-2节]", "1-16", "1-2"),
            ("1-16（周）[1-2节]", "1-16", "1-2"),
            ("1-8,10-16(周)[1-2节]", "1-8,10-16", "1-2"),
            ("1-15(单周),16(周)[1-2节]", "1-15(单),16", "1-2"),
            ("1-16周［1-2节］", "1-16", "1-2"),
            ("1-16周［1-4节］", "1-16", "1-4"),
            ("1-16周［1，2，3节］", "1-16", "1,2,3"),
        ]
        for label, script_path in SCRIPTS:
            mod = _load_crawler(script_path, f"paren_weeks_fullwidth_{label}")
            for raw_time, expected_weeks, expected_jc in cases:
                with self.subTest(crawler=label, raw=raw_time):
                    self.assertEqual(mod._parse_weeks(raw_time), expected_weeks)
                    detail = mod._parse_detail(f"老师：张教授 时间：{raw_time} 地点：崇德楼201")
                    self.assertEqual(detail["周次"], expected_weeks)
                    self.assertEqual(detail["节次"], expected_jc)
            with self.subTest(crawler=label, raw="1-16()[1-2节]"):
                self.assertEqual(mod._parse_weeks("1-16()[1-2节]"), "")

    def test_parenthesized_weeks_and_fullwidth_periods_export_parity(self):
        html = """<!DOCTYPE html>
<html><body>
<select id="xnxq01id">
  <option value="2025-2026-2" selected="selected">2025-2026-2</option>
</select>
<table class="qz-weeklyTable">
  <tr>
    <td>第一大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">高等数学A</div>
          <p class="qz-hasCourse-detaillists">老师：张教授 时间：1-16(周)[1-2节] 地点：崇德楼201</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">线性代数</div>
          <p class="qz-hasCourse-detaillists">老师：李教授 时间：1-16（周）[1-2节] 地点：崇德楼202</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">工程制图实验</div>
          <p class="qz-hasCourse-detaillists">老师：王老师 时间：1-16周［1-4节］ 地点：实验楼101</p>
        </li>
      </ul>
    </td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">数据结构</div>
          <p class="qz-hasCourse-detaillists">老师：赵教授 时间：1-8,10-16(周)[1-2节] 地点：信息楼301</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">大学物理实验</div>
          <p class="qz-hasCourse-detaillists">老师：孙老师 时间：1-15(单周),16(周)[1-2节] 地点：实验楼302</p>
        </li>
      </ul>
    </td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">大学英语</div>
          <p class="qz-hasCourse-detaillists">老师：周老师 时间：1-16周［1-2节］ 地点：明德楼201</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">金工实习</div>
          <p class="qz-hasCourse-detaillists">老师：吴老师 时间：1-16周［1，2，3节］ 地点：工程中心102</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td>
  </tr>
</table>
</body></html>"""

        expected = [
            ("线性代数", 1, "1-16", "1-2"),
            ("高等数学A", 1, "1-16", "1-2"),
            ("工程制图实验", 1, "1-16", "1-4"),
            ("大学物理实验", 2, "1-15(单),16", "1-2"),
            ("数据结构", 2, "1-8,10-16", "1-2"),
            ("大学英语", 3, "1-16", "1-2"),
            ("金工实习", 3, "1-16", "1,2,3"),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            outputs = {}
            for idx, (label, script_path) in enumerate(SCRIPTS):
                with self.subTest(crawler=label):
                    mod = _load_crawler(script_path, f"paren_fullwidth_export_{idx}")
                    sub = tmp_path / label
                    sub.mkdir()
                    _setup_cached_session(mod, sub)
                    out_file = sub / "schedule.json"
                    transport = MockTransport(overrides={"/xskb/xskb_list.do": html})

                    _run_main(
                        mod,
                        ["--mode", "schedule", "--term", "2025-2026-2", "--out", str(out_file)],
                        sub,
                        transport,
                    )

                    outputs[label] = out_file.read_bytes()
                    payload = json.loads(outputs[label].decode("utf-8"))
                    actual = [
                        (c["课程名"], c["星期序号"], c["周次"], c["节次"])
                        for c in payload["课程"]
                    ]
                    self.assertEqual(actual, expected)

            self.assertEqual(outputs["playwright"], outputs["selenium"])

    def test_parse_schedule_ignores_header_and_non_first_col_section_text(self):
        html_with_header = """<!DOCTYPE html>
<html><body>
<select id="xnxq01id">
  <option value="2025-2026-2" selected="selected">2025-2026-2</option>
</select>
<table class="qz-weeklyTable">
  <tr>
    <th>大节</th><th>星期一</th><th>星期二</th><th>星期三</th><th>星期四</th><th>星期五</th><th>星期六</th><th>星期日</th>
  </tr>
  <tr><td colspan="8">上午课程大节安排</td></tr>
  <tr>
    <td>说明</td>
    <td>第一大节为早八课程，请准时到课</td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>第一大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">高等数学A</div>
          <p class="qz-hasCourse-detaillists">老师：张教授 时间：1-16周[1-2节] 地点：崇德楼201</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr><td>第二大节</td><td></td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
  <tr><td>第三大节</td><td></td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
  <tr><td>第四大节</td><td></td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
  <tr>
    <td>第五大节</td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">科技论文写作</div>
          <p class="qz-hasCourse-detaillists">老师：冯教授 时间：1-15单周 地点：公共楼501</p>
        </li>
      </ul>
    </td>
  </tr>
  <tr><td>备注</td><td>第五大节停课调至下周</td></tr>
</table>
</body></html>"""

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            outputs = {}
            for idx, (label, script_path) in enumerate(SCRIPTS):
                with self.subTest(crawler=label):
                    mod = _load_crawler(script_path, f"header_section_fix_{idx}")
                    sub = tmp_path / label
                    sub.mkdir()
                    _setup_cached_session(mod, sub)
                    out_file = sub / "schedule.json"
                    transport = MockTransport(overrides={"/xskb/xskb_list.do": html_with_header})

                    _run_main(
                        mod,
                        ["--mode", "schedule", "--term", "2025-2026-2", "--out", str(out_file)],
                        sub,
                        transport,
                    )

                    outputs[label] = out_file.read_bytes()
                    payload = json.loads(outputs[label].decode("utf-8"))
                    courses = payload["课程"]
                    self.assertEqual(len(courses), 2)

                    first = courses[0]
                    self.assertEqual(first["课程名"], "高等数学A")
                    self.assertEqual(first["星期"], "星期一")
                    self.assertEqual(first["大节"], "第一大节")
                    self.assertEqual(first["节次"], "1-2")
                    self.assertEqual(first["上课时间"], "08:00~09:40")

                    last = courses[1]
                    self.assertEqual(last["课程名"], "科技论文写作")
                    self.assertEqual(last["星期"], "星期日")
                    self.assertEqual(last["大节"], "第五大节")
                    self.assertEqual(last["节次"], "9-10")
                    self.assertEqual(last["上课时间"], "19:00~20:40")
                    self.assertEqual(last["周次"], "1-15(单)")

                    self.assertEqual(payload["备注"], ["第五大节停课调至下周"])

            self.assertEqual(outputs["playwright"], outputs["selenium"])

    def test_parse_schedule_matches_section_by_label_and_falls_back_by_index(self):
        skipped_sections_html = """<!DOCTYPE html>
<html><body>
<table class="qz-weeklyTable">
  <tr>
    <th>大节</th><th>星期一</th><th>星期二</th><th>星期三</th><th>星期四</th><th>星期五</th><th>星期六</th><th>星期日</th>
  </tr>
  <tr>
    <td>第一大节<br>(01,02小节)</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">线性代数</div>
          <p class="qz-hasCourse-detaillists">老师：王教授 时间：1-16周 地点：崇德楼101</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>第五大节<br>(09,10小节)</td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">创新创业导论</div>
          <p class="qz-hasCourse-detaillists">老师：赵老师 时间：1-8周 地点：明德楼501</p>
        </li>
      </ul>
    </td>
  </tr>
</table>
</body></html>"""

        fallback_index_html = """<!DOCTYPE html>
<html><body>
<table class="qz-weeklyTable">
  <tr>
    <th>大节</th><th>星期一</th><th>星期二</th><th>星期三</th><th>星期四</th><th>星期五</th><th>星期六</th><th>星期日</th>
  </tr>
  <tr><td>提示</td><td>大节时间以教务处通知为准</td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
  <tr>
    <td>上午大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">大学英语</div>
          <p class="qz-hasCourse-detaillists">老师：陈老师 时间：1-16周 地点：外语楼201</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>下午大节</td>
    <td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">程序设计</div>
          <p class="qz-hasCourse-detaillists">老师：刘老师 时间：1-16周 地点：信息楼302</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td>
  </tr>
</table>
</body></html>"""

        skipped_outputs = {}
        fallback_outputs = {}
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"section_match_fallback_{label}")

                courses_skipped, _ = mod.parse_schedule(skipped_sections_html)
                self.assertEqual(
                    [(c["课程名"], c["大节"], c["节次"], c["上课时间"]) for c in courses_skipped],
                    [
                        ("线性代数", "第一大节", "1-2", "08:00~09:40"),
                        ("创新创业导论", "第五大节", "9-10", "19:00~20:40"),
                    ],
                )
                skipped_outputs[label] = json.dumps(courses_skipped, ensure_ascii=False, indent=2).encode("utf-8")

                courses_fallback, _ = mod.parse_schedule(fallback_index_html)
                self.assertEqual(
                    [(c["课程名"], c["大节"], c["节次"], c["上课时间"]) for c in courses_fallback],
                    [
                        ("大学英语", "第一大节", "1-2", "08:00~09:40"),
                        ("程序设计", "第二大节", "3-4", "10:00~11:40"),
                    ],
                )
                fallback_outputs[label] = json.dumps(courses_fallback, ensure_ascii=False, indent=2).encode("utf-8")

        self.assertEqual(skipped_outputs["playwright"], skipped_outputs["selenium"])
        self.assertEqual(fallback_outputs["playwright"], fallback_outputs["selenium"])

    def test_parse_schedule_maps_numeric_and_mixed_section_labels_with_skipped_rows(self):
        numeric_skipped_html = """<!DOCTYPE html>
<html><body>
<table class="qz-weeklyTable">
  <tr>
    <th>大节</th><th>星期一</th><th>星期二</th><th>星期三</th><th>星期四</th><th>星期五</th><th>星期六</th><th>星期日</th>
  </tr>
  <tr>
    <td>第1大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">大学物理</div>
          <p class="qz-hasCourse-detaillists">老师：周教授 时间：1-16周 地点：理学楼102</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>第5大节</td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">工程伦理</div>
          <p class="qz-hasCourse-detaillists">老师：吴老师 时间：1-8周 地点：明德楼502</p>
        </li>
      </ul>
    </td>
  </tr>
</table>
</body></html>"""

        mixed_skipped_html = """<!DOCTYPE html>
<html><body>
<table class="qz-weeklyTable">
  <tr>
    <th>大节</th><th>星期一</th><th>星期二</th><th>星期三</th><th>星期四</th><th>星期五</th><th>星期六</th><th>星期日</th>
  </tr>
  <tr>
    <td>第一大节<br>(01,02小节)</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">离散数学</div>
          <p class="qz-hasCourse-detaillists">老师：孙教授 时间：1-16周 地点：崇德楼203</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>第5大节</td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">学术规范</div>
          <p class="qz-hasCourse-detaillists">老师：郑老师 时间：2-10周(双) 地点：明德楼503</p>
        </li>
      </ul>
    </td>
  </tr>
</table>
</body></html>"""

        out_of_range_html = """<!DOCTYPE html>
<html><body>
<table class="qz-weeklyTable">
  <tr>
    <th>大节</th><th>星期一</th><th>星期二</th><th>星期三</th><th>星期四</th><th>星期五</th><th>星期六</th><th>星期日</th>
  </tr>
  <tr>
    <td>第6大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">夜间实验</div>
          <p class="qz-hasCourse-detaillists">老师：钱老师 时间：1-4周 地点：实验楼601</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td><td></td>
  </tr>
  <tr>
    <td>第六大节</td>
    <td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">晚间研讨</div>
          <p class="qz-hasCourse-detaillists">老师：冯老师 时间：5-8周 地点：实验楼602</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td>
  </tr>
</table>
</body></html>"""

        cases = [
            (
                "numeric_skipped",
                numeric_skipped_html,
                [
                    ("大学物理", "第一大节", "1-2", "08:00~09:40"),
                    ("工程伦理", "第五大节", "9-10", "19:00~20:40"),
                ],
            ),
            (
                "mixed_skipped",
                mixed_skipped_html,
                [
                    ("离散数学", "第一大节", "1-2", "08:00~09:40"),
                    ("学术规范", "第五大节", "9-10", "19:00~20:40"),
                ],
            ),
            (
                "out_of_range",
                out_of_range_html,
                [
                    ("夜间实验", "", "", ""),
                    ("晚间研讨", "", "", ""),
                ],
            ),
        ]

        for case_name, html, expected in cases:
            outputs = {}
            for label, script_path in SCRIPTS:
                with self.subTest(case=case_name, crawler=label):
                    mod = _load_crawler(script_path, f"section_{case_name}_{label}")
                    courses, _ = mod.parse_schedule(html)
                    self.assertEqual(
                        [(c["课程名"], c["大节"], c["节次"], c["上课时间"]) for c in courses],
                        expected,
                    )
                    outputs[label] = json.dumps(courses, ensure_ascii=False, indent=2).encode("utf-8")
            self.assertEqual(outputs["playwright"], outputs["selenium"])


class _PagedFakeSession:
    """Offline session double for testing _fetch_all_pages across page scenarios."""

    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []

    def get(self, url, params=None, timeout=20):
        page_num = int((params or {}).get("pageNum", "1"))
        self.calls.append({"method": "GET", "url": url, "params": dict(params or {})})
        return self._handler(page_num, url, params or {})

    def post(self, url, data=None, timeout=20):
        page_num = int((data or {}).get("pageNum", "1"))
        self.calls.append({"method": "POST", "url": url, "data": dict(data or {})})
        return self._handler(page_num, url, data or {})


class PaginationIntegrityTests(unittest.TestCase):
    def _build_items(self, total: int) -> list[dict]:
        return [{"id": idx, "kch": f"COURSE{idx:03d}"} for idx in range(1, total + 1)]

    def _paginated_handler(self, items: list[dict], count_value=None):
        reported_count = len(items) if count_value is None else count_value

        def _handle(page_num: int, url: str, params: dict):
            page_size = int(params.get("pageSize", "20"))
            start = (page_num - 1) * page_size
            chunk = items[start : start + page_size]
            body = json.dumps({"code": 0, "count": reported_count, "data": chunk})
            return _make_response(url, body, status_code=200)

        return _handle

    def test_normal_pagination_counts_order_uniqueness_requests_and_parity(self):
        cases = [
            ("zero_items", 0, 0, 1),
            ("exact_one_page_20", 20, 20, 1),
            ("two_pages_21", 21, 21, 2),
            ("three_pages_41", 41, 41, 3),
            ("string_count_41", 41, "41", 3),
        ]
        url = "http://jwxt.hut.edu.cn/jsxsd/kscj/cjcx_list"

        for case_name, total, count_val, expected_reqs in cases:
            with self.subTest(case=case_name):
                expected_items = self._build_items(total)
                results_by_crawler = {}
                for label, script_path in SCRIPTS:
                    mod = _load_crawler(script_path, f"page_ok_{case_name}_{label}")
                    sess = _PagedFakeSession(self._paginated_handler(expected_items, count_value=count_val))
                    items = mod._fetch_all_pages(sess, url, {"kksj": "2025-2026-2"})

                    self.assertEqual(len(sess.calls), expected_reqs)
                    self.assertEqual(items, expected_items)
                    ids = [item["id"] for item in items]
                    self.assertEqual(len(ids), len(set(ids)))
                    results_by_crawler[label] = items

                self.assertEqual(results_by_crawler["playwright"], results_by_crawler["selenium"])

    def test_pagination_failure_scenarios_raise_explicitly_without_partial_return(self):
        url = "http://jwxt.hut.edu.cn/jsxsd/kscj/cjcx_list"
        items_41 = self._build_items(41)

        def _empty_last_page(page_num, req_url, params):
            if page_num == 3:
                return _make_response(req_url, json.dumps({"code": 0, "count": 41, "data": []}))
            return self._paginated_handler(items_41)(page_num, req_url, params)

        def _page2_code_500(page_num, req_url, params):
            if page_num == 2:
                return _make_response(
                    req_url,
                    json.dumps({"code": 500, "msg": "server error", "data": None}),
                )
            return self._paginated_handler(items_41)(page_num, req_url, params)

        def _page2_network_error(page_num, req_url, params):
            if page_num == 2:
                raise requests.ConnectionError("connection reset on page 2")
            return self._paginated_handler(items_41)(page_num, req_url, params)

        def _page2_http_500_html(page_num, req_url, params):
            if page_num == 2:
                return _make_response(req_url, "<html><body>500 Internal Server Error</body></html>", status_code=500)
            return self._paginated_handler(items_41)(page_num, req_url, params)

        def _page1_code_401(page_num, req_url, params):
            return _make_response(req_url, json.dumps({"code": 401, "msg": "unauthorized", "data": []}))

        def _short_total_mismatch(page_num, req_url, params):
            if page_num == 2:
                # 19 items instead of 20 -> total 40 != 41
                return _make_response(
                    req_url,
                    json.dumps({"code": 0, "count": 41, "data": items_41[20:39]}),
                )
            return self._paginated_handler(items_41)(page_num, req_url, params)

        scenarios = [
            ("empty_last_page", _empty_last_page, RuntimeError, 3),
            ("page2_code_500", _page2_code_500, RuntimeError, 2),
            ("page2_network_error", _page2_network_error, requests.ConnectionError, 2),
            ("page2_http_500_html", _page2_http_500_html, RuntimeError, 2),
            ("page1_code_401", _page1_code_401, RuntimeError, 1),
            ("short_total_mismatch", _short_total_mismatch, RuntimeError, 3),
        ]

        for scenario_name, handler, expected_exc, expected_reqs in scenarios:
            for label, script_path in SCRIPTS:
                with self.subTest(scenario=scenario_name, crawler=label):
                    mod = _load_crawler(script_path, f"page_fail_{scenario_name}_{label}")
                    sess = _PagedFakeSession(handler)
                    with self.assertRaises(expected_exc):
                        mod._fetch_all_pages(sess, url, {"kksj": "2025-2026-2"})
                    self.assertEqual(len(sess.calls), expected_reqs)

    def test_invalid_or_missing_count_raises_runtime_error(self):
        url = "http://jwxt.hut.edu.cn/jsxsd/kscj/cjcx_list"
        invalid_payloads = [
            ("missing_count", {"code": 0, "data": [{"id": 1}]}),
            ("none_count", {"code": 0, "count": None, "data": [{"id": 1}]}),
            ("non_numeric_count", {"code": 0, "count": "abc", "data": [{"id": 1}]}),
            ("float_count", {"code": 0, "count": 1.5, "data": [{"id": 1}]}),
            ("bool_count", {"code": 0, "count": True, "data": [{"id": 1}]}),
            ("negative_count", {"code": 0, "count": -1, "data": []}),
            ("positive_count_empty_page1", {"code": 0, "count": 5, "data": []}),
        ]

        for case_name, payload in invalid_payloads:
            for label, script_path in SCRIPTS:
                with self.subTest(case=case_name, crawler=label):
                    mod = _load_crawler(script_path, f"bad_count_{case_name}_{label}")
                    sess = _PagedFakeSession(
                        lambda _p, req_url, _params, body=json.dumps(payload): _make_response(req_url, body)
                    )
                    with self.assertRaises(RuntimeError):
                        mod._fetch_all_pages(sess, url, {"kksj": "2025-2026-2"})
                    self.assertEqual(len(sess.calls), 1)

    def test_fetch_exams_and_fetch_grades_propagate_page2_failure_and_prevent_partial_export(self):
        exam_items = [
            {
                "xqmc": "河东校区", "ksxq": "河东校区", "kssj": f"2026-06-{idx:02d} 08:30-10:30",
                "js_mc": f"崇德楼{idx}", "kch": f"EX{idx:03d}", "kskcmc": f"考试{idx}",
                "jsxm": "张教授", "zwh": str(idx), "zkzh": f"ZK{idx:03d}", "ksccmc": "第一场", "bzywmc": "",
            }
            for idx in range(1, 22)
        ]
        grade_items = [
            {
                "xnxqid": "2025-2026-2", "kch": f"GR{idx:03d}", "kc_mc": f"课程{idx}",
                "ksdw": "理学院", "zcjstr": "90", "cjbs": "", "xf": "3.0",
                "zxs": "48", "jd": "4.0", "ksfs": "考试", "ksxz": "正常考试",
                "kcsx": "必修", "kcxzmc": "专业课", "bcxq": "", "txklb": "",
            }
            for idx in range(1, 22)
        ]

        def _make_page2_fail_override(items):
            def _override(req_url, params, _data):
                page_num = int(params.get("pageNum", "1"))
                if page_num == 1:
                    return _make_response(
                        req_url,
                        json.dumps({"code": 0, "count": 21, "data": items[:20]}),
                    )
                return _make_response(
                    req_url,
                    json.dumps({"code": 500, "msg": "page 2 failed", "data": []}),
                )

            return _override

        for label, script_path in SCRIPTS:
            # 1. Direct fetch_exams page 2 failure raises and closes owned session
            with self.subTest(crawler=label, target="fetch_exams"):
                mod = _load_crawler(script_path, f"exam_fail_{label}")
                transport = MockTransport(overrides={"/xsks/xsksap_list": _make_page2_fail_override(exam_items)})
                with (
                    mock.patch.object(mod, "WafSession", transport.build_session_class(mod.WafSession)),
                    mock.patch.object(requests.Session, "request", transport.make_session_request_stub()),
                ):
                    with self.assertRaises(RuntimeError):
                        mod.fetch_exams({"JSESSIONID": "ok"}, "2025-2026-2")
                self.assertEqual(len(transport.sessions), 1)
                self.assertEqual(len(transport.closed_sessions), 1)

            # 2. Direct fetch_grades page 2 failure raises and closes owned session
            with self.subTest(crawler=label, target="fetch_grades"):
                mod = _load_crawler(script_path, f"grade_fail_{label}")
                transport = MockTransport(overrides={"/kscj/cjcx_list": _make_page2_fail_override(grade_items)})
                with (
                    mock.patch.object(mod, "WafSession", transport.build_session_class(mod.WafSession)),
                    mock.patch.object(requests.Session, "request", transport.make_session_request_stub()),
                ):
                    with self.assertRaises(RuntimeError):
                        mod.fetch_grades({"JSESSIONID": "ok"}, "2025-2026-2")
                self.assertEqual(len(transport.sessions), 1)
                self.assertEqual(len(transport.closed_sessions), 1)

            # 3. main() with --out must not write partial JSON file when page 2 fails
            for mode, override_key, items in [
                ("exam", "/xsks/xsksap_list", exam_items),
                ("grade", "/kscj/cjcx_list", grade_items),
            ]:
                with self.subTest(crawler=label, target=f"main_{mode}"), tempfile.TemporaryDirectory() as tmpdir:
                    tmp_path = Path(tmpdir)
                    mod = _load_crawler(script_path, f"main_fail_{mode}_{label}")
                    _setup_cached_session(mod, tmp_path)
                    out_file = tmp_path / f"{mode}.json"
                    transport = MockTransport(overrides={override_key: _make_page2_fail_override(items)})
                    with self.assertRaises(RuntimeError):
                        _run_main(
                            mod,
                            ["--mode", mode, "--term", "2025-2026-2", "--out", str(out_file)],
                            tmp_path,
                            transport,
                        )
                    self.assertFalse(out_file.exists())
                    self.assertEqual(len(transport.sessions), 1)
                    self.assertEqual(len(transport.closed_sessions), 1)

    def test_error_messages_and_default_logs_never_leak_sensitive_data(self):
        grade_record = {
            "xnxqid": "2025-2026-2",
            "kch": "SEC_COURSE_001",
            "kc_mc": "SENSITIVE_GRADE_COURSE_NAME",
            "zcjstr": "SENSITIVE_SCORE_98_5",
            "jd": "SENSITIVE_GPA_4_8",
        }
        exam_record = {
            "kch": "SEC_EXAM_001",
            "kskcmc": "SENSITIVE_EXAM_COURSE_NAME",
            "js_mc": "SENSITIVE_ROOM_305",
            "zwh": "SENSITIVE_SEAT_42",
            "zkzh": "SENSITIVE_ZKZH_20259999",
        }
        sensitive_tokens = [
            "SEC_COURSE_001",
            "SENSITIVE_GRADE_COURSE_NAME",
            "SENSITIVE_SCORE_98_5",
            "SENSITIVE_GPA_4_8",
            "SEC_EXAM_001",
            "SENSITIVE_EXAM_COURSE_NAME",
            "SENSITIVE_ROOM_305",
            "SENSITIVE_SEAT_42",
            "SENSITIVE_ZKZH_20259999",
            "SENSITIVE_MSG_LEAK",
            "SENSITIVE_COUNT_LEAK",
        ]

        cases = [
            (
                "page1_business_error_with_grade_data",
                {"code": 500, "msg": "SENSITIVE_MSG_LEAK", "count": 1, "data": [grade_record]},
                1,
                ["第 1 页", "HTTP=200", "code=500", "code"],
            ),
            (
                "page1_non_list_data_with_exam_dict",
                {"code": 0, "count": 1, "data": exam_record},
                1,
                ["第 1 页", "HTTP=200", "code=0", "data"],
            ),
            (
                "page1_missing_count_with_grade_data",
                {"code": 0, "data": [grade_record]},
                1,
                ["第 1 页", "HTTP=200", "code=0", "count"],
            ),
            (
                "page1_invalid_count_with_exam_data",
                {"code": 0, "count": "SENSITIVE_COUNT_LEAK", "data": [exam_record]},
                1,
                ["第 1 页", "HTTP=200", "code=0", "count"],
            ),
            (
                "page2_business_error_with_exam_data",
                {"code": 403, "msg": "SENSITIVE_MSG_LEAK", "count": 21, "data": [exam_record]},
                2,
                ["第 2 页", "HTTP=200", "code=403", "code"],
            ),
        ]

        url = "http://jwxt.hut.edu.cn/jsxsd/kscj/cjcx_list"
        page1_valid_items = self._build_items(20)

        for case_name, failing_payload, fail_page, expected_substrings in cases:
            for label, script_path in SCRIPTS:
                with self.subTest(case=case_name, crawler=label):
                    mod = _load_crawler(script_path, f"no_leak_{case_name}_{label}")

                    def _handler(page_num, req_url, _params, fp=fail_page, fp_payload=failing_payload):
                        if page_num == fp:
                            return _make_response(req_url, json.dumps(fp_payload), status_code=200)
                        return _make_response(
                            req_url,
                            json.dumps({"code": 0, "count": 21, "data": page1_valid_items}),
                            status_code=200,
                        )

                    sess = _PagedFakeSession(_handler)
                    stdout_buf = io.StringIO()
                    stderr_buf = io.StringIO()
                    with (
                        contextlib.redirect_stdout(stdout_buf),
                        contextlib.redirect_stderr(stderr_buf),
                        self.assertRaises(RuntimeError) as ctx,
                    ):
                        mod._fetch_all_pages(sess, url, {"kksj": "2025-2026-2"}, debug=False)

                    err_msg = str(ctx.exception)
                    combined_logs = stdout_buf.getvalue() + "\n" + stderr_buf.getvalue()

                    for expected in expected_substrings:
                        self.assertIn(expected, err_msg)
                    for token in sensitive_tokens:
                        self.assertNotIn(token, err_msg)
                        self.assertNotIn(token, combined_logs)

        # Also verify end-to-end fetch_exams and fetch_grades with debug=False
        for label, script_path in SCRIPTS:
            for target_name, endpoint, fn_name, payload in [
                ("fetch_exams_missing_count", "/xsks/xsksap_list", "fetch_exams", {"code": 0, "data": [exam_record]}),
                ("fetch_grades_biz_error", "/kscj/cjcx_list", "fetch_grades", {"code": 500, "msg": "SENSITIVE_MSG_LEAK", "data": [grade_record]}),
            ]:
                with self.subTest(crawler=label, target=target_name):
                    mod = _load_crawler(script_path, f"e2e_no_leak_{target_name}_{label}")
                    transport = MockTransport(
                        overrides={
                            endpoint: lambda req_url, _p, _d, p=payload: _make_response(
                                req_url, json.dumps(p), status_code=200
                            )
                        }
                    )
                    stdout_buf = io.StringIO()
                    stderr_buf = io.StringIO()
                    with (
                        mock.patch.object(mod, "WafSession", transport.build_session_class(mod.WafSession)),
                        mock.patch.object(requests.Session, "request", transport.make_session_request_stub()),
                        contextlib.redirect_stdout(stdout_buf),
                        contextlib.redirect_stderr(stderr_buf),
                        self.assertRaises(RuntimeError) as ctx,
                    ):
                        getattr(mod, fn_name)({"JSESSIONID": "ok"}, "2025-2026-2", debug=False)

                    err_msg = str(ctx.exception)
                    combined_logs = stdout_buf.getvalue() + "\n" + stderr_buf.getvalue()
                    for token in sensitive_tokens:
                        self.assertNotIn(token, err_msg)
                        self.assertNotIn(token, combined_logs)
                    self.assertEqual(len(transport.closed_sessions), 1)


    def test_section_sort_key_edge_cases(self):
        for label, script_path in SCRIPTS:
            with self.subTest(crawler=label):
                mod = _load_crawler(script_path, f"sort_key_{label}")
                self.assertEqual(
                    mod._section_sort_key({"星期序号": 1, "节次": "11-12", "课程名": "晚课"}),
                    (1, 11, 12, "11-12", "晚课"),
                )
                self.assertEqual(
                    mod._section_sort_key({"星期序号": 1, "节次": "01-02", "课程名": "早课"}),
                    (1, 1, 2, "01-02", "早课"),
                )
                self.assertEqual(
                    mod._section_sort_key({"星期序号": 1, "节次": "9", "课程名": "单节"}),
                    (1, 9, 9, "9", "单节"),
                )
                self.assertEqual(
                    mod._section_sort_key({"星期序号": 1, "节次": "1,2,3", "课程名": "连堂"}),
                    (1, 1, 3, "1,2,3", "连堂"),
                )
                self.assertEqual(
                    mod._section_sort_key({"星期序号": 1, "节次": "", "课程名": "无节次"}),
                    (1, 999, 999, "", "无节次"),
                )
                self.assertEqual(
                    mod._section_sort_key({"星期序号": 1, "节次": "待定", "课程名": "实验"}),
                    (1, 999, 999, "待定", "实验"),
                )
                self.assertEqual(
                    mod._section_sort_key({"星期序号": 1, "节次": None, "课程名": None}),
                    (1, 999, 999, "", ""),
                )

                sample = [
                    {"星期序号": 1, "节次": "待定", "课程名": "实验课"},
                    {"星期序号": 1, "节次": "11-12", "课程名": "公选课"},
                    {"星期序号": 1, "节次": "3-4", "课程名": "线性代数"},
                    {"星期序号": 1, "节次": "1,2,3", "课程名": "工程制图"},
                    {"星期序号": 1, "节次": "1-2", "课程名": "数据结构"},
                    {"星期序号": 1, "节次": "01-02", "课程名": "大学英语"},
                    {"星期序号": 1, "节次": "9", "课程名": "形势与政策"},
                    {"星期序号": 1, "节次": "9-10", "课程名": "概率论"},
                    {"星期序号": 1, "节次": "1-2", "课程名": "高等数学"},
                ]
                ordered = sorted(sample, key=mod._section_sort_key)
                self.assertEqual(
                    [(c["节次"], c["课程名"]) for c in ordered],
                    [
                        ("01-02", "大学英语"),
                        ("1-2", "数据结构"),
                        ("1-2", "高等数学"),
                        ("1,2,3", "工程制图"),
                        ("3-4", "线性代数"),
                        ("9", "形势与政策"),
                        ("9-10", "概率论"),
                        ("11-12", "公选课"),
                        ("待定", "实验课"),
                    ],
                )

    def test_schedule_export_sorts_sections_numerically_and_matches_across_crawlers(self):
        multi_section_html = """<!DOCTYPE html>
<html><body>
<select id="xnxq01id">
  <option value="2025-2026-2" selected="selected">2025-2026-2</option>
</select>
<table class="qz-weeklyTable">
  <tr>
    <td>第一大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">高等数学A</div>
          <p class="qz-hasCourse-detaillists">老师：张教授 时间：1-8周[1-2节] 地点：崇德楼201</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">大学物理A</div>
          <p class="qz-hasCourse-detaillists">老师：李教授 时间：9-16周[1-2节] 地点：崇德楼202</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">周末早课</div>
          <p class="qz-hasCourse-detaillists">老师：周老师 时间：1-16周[01-02节] 地点：明德楼101</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">周末连堂</div>
          <p class="qz-hasCourse-detaillists">老师：吴老师 时间：1-16周[1,2,3节] 地点：明德楼102</p>
        </li>
      </ul>
    </td>
  </tr>
  <tr>
    <td>第二大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">线性代数</div>
          <p class="qz-hasCourse-detaillists">老师：王教授 时间：1-16周[3-4节] 地点：崇德楼301</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">周末实验</div>
          <p class="qz-hasCourse-detaillists">老师：郑老师 时间：1-8周[3-4节] 地点：实验楼201</p>
        </li>
      </ul>
    </td>
  </tr>
  <tr>
    <td>第五大节</td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">创新创业导论</div>
          <p class="qz-hasCourse-detaillists">老师：赵老师 时间：1-8周[11-12节] 地点：崇德楼501</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">概率论与数理统计</div>
          <p class="qz-hasCourse-detaillists">老师：钱老师 时间：1-16周[9-10节] 地点：崇德楼401</p>
        </li>
      </ul>
    </td>
    <td></td><td></td><td></td><td></td><td></td>
    <td>
      <ul class="courselists">
        <li class="courselists-item">
          <div class="qz-hasCourse-title">周末晚课</div>
          <p class="qz-hasCourse-detaillists">老师：孙老师 时间：1-8周[11-12节] 地点：明德楼301</p>
        </li>
        <li class="courselists-item">
          <div class="qz-hasCourse-title">周末单节</div>
          <p class="qz-hasCourse-detaillists">老师：陈老师 时间：1-8周[9节] 地点：明德楼302</p>
        </li>
      </ul>
    </td>
  </tr>
</table>
</body></html>"""

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            outputs = {}
            for idx, (label, script_path) in enumerate(SCRIPTS):
                with self.subTest(crawler=label):
                    mod = _load_crawler(script_path, f"numeric_sort_{idx}")
                    sub = tmp_path / label
                    sub.mkdir()
                    _setup_cached_session(mod, sub)
                    out_file = sub / "schedule.json"
                    transport = MockTransport(overrides={"/xskb/xskb_list.do": multi_section_html})

                    _run_main(
                        mod,
                        ["--mode", "schedule", "--term", "2025-2026-2", "--out", str(out_file)],
                        sub,
                        transport,
                    )

                    outputs[label] = out_file.read_bytes()
                    payload = json.loads(outputs[label].decode("utf-8"))
                    courses = payload["课程"]

                    monday = [(c["节次"], c["课程名"]) for c in courses if c["星期序号"] == 1]
                    sunday = [(c["节次"], c["课程名"]) for c in courses if c["星期序号"] == 7]

                    self.assertEqual(
                        monday,
                        [
                            ("1-2", "大学物理A"),
                            ("1-2", "高等数学A"),
                            ("3-4", "线性代数"),
                            ("9-10", "概率论与数理统计"),
                            ("11-12", "创新创业导论"),
                        ],
                    )
                    self.assertEqual(
                        sunday,
                        [
                            ("01-02", "周末早课"),
                            ("1,2,3", "周末连堂"),
                            ("3-4", "周末实验"),
                            ("9", "周末单节"),
                            ("11-12", "周末晚课"),
                        ],
                    )

            self.assertEqual(outputs["playwright"], outputs["selenium"])


if __name__ == "__main__":
    unittest.main()
