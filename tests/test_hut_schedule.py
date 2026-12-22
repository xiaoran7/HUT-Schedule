# -*- coding: utf-8 -*-
"""Regression tests for WafSession reuse, cached HTML reuse, and output parity
in both playwright/hut_schedule.py and selenium/hut_schedule.py.
"""

import importlib.util
import json
import sys
import time
from pathlib import Path
from unittest import mock

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = [
    pytest.param(REPO_ROOT / "playwright" / "hut_schedule.py", id="playwright"),
    pytest.param(REPO_ROOT / "selenium" / "hut_schedule.py", id="selenium"),
]

MAIN_HTML = (
    "<!DOCTYPE html><html><head><title>学生个人中心</title></head>"
    "<body><div>当前教学周：第13周</div><a href='/logout'>退出</a></body></html>"
)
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
SCHEDULE_NO_TABLE_HTML = """<!DOCTYPE html>
<html><body>
<select id="xnxq01id">
  <option value="2025-2026-2" selected="selected">2025-2026-2</option>
</select>
<div>空壳页</div>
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

            def request(self, method, url, *args, **kwargs):
                # Preserve WafSession.request retry logic by intercepting requests.Session.request
                return super().request(method, url, *args, **kwargs)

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


def _setup_cached_session(mod, tmp_path: Path):
    session_file = tmp_path / ".hut_session.json"
    session_file.write_text(
        json.dumps({"ts": time.time(), "cookies": {"JSESSIONID": "cached-id"}}),
        encoding="utf-8",
    )
    mod.SESSION_FILE = session_file


def _run_main(mod, argv: list[str], tmp_path: Path, transport: MockTransport, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mod, "WafSession", transport.build_session_class(mod.WafSession))
    monkeypatch.setattr(requests.Session, "request", transport.make_session_request_stub())
    monkeypatch.setattr(sys, "argv", ["hut_schedule.py", *argv])
    mod.main()


@pytest.mark.parametrize("script_path", SCRIPTS)
def test_cached_mode_all_explicit_term_uses_one_session_and_seven_requests(script_path, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, "mode_all_explicit")
    _setup_cached_session(mod, tmp_path)
    out_file = tmp_path / "out.json"
    transport = MockTransport()

    _run_main(mod, ["--mode", "all", "--term", "2025-2026-2", "--out", str(out_file)], tmp_path, transport, monkeypatch)

    assert len(transport.sessions) == 1
    assert len(transport.closed_sessions) == 1
    assert len(transport.requests) == 7

    urls = [r["url"] for r in transport.requests]
    assert sum("/framework/xsMainV.htmlx" in u for u in urls) == 1
    assert sum("/xskb/jxzlzc_xnxq_ajax" in u for u in urls) == 1
    assert sum("/xskb/xskb_list.do" in u for u in urls) == 1
    assert sum("/framework/xsMain_left.htmlx" in u for u in urls) == 0
    assert not (tmp_path / "scratch" / "menu_links.txt").exists()

    # Preserve server-side form-context request ordering
    assert urls.index(mod.JWXT_BASE + "/xsks/xsksap_query") < urls.index(mod.JWXT_BASE + "/xsks/xsksap_list")
    assert urls.index(mod.JWXT_BASE + "/kscj/cjcx_frm") < urls.index(mod.JWXT_BASE + "/kscj/cjcx_list")

    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert list(payload.keys()) == ["学期信息", "学期", "课程", "备注", "考试安排", "成绩"]
    assert payload["学期信息"]["当前周次"] == 13
    assert payload["学期"] == "2025-2026-2"
    assert len(payload["课程"]) == 1
    assert len(payload["考试安排"]) == 1
    assert len(payload["成绩"]) == 1


@pytest.mark.parametrize("script_path", SCRIPTS)
def test_cached_mode_schedule_explicit_term_uses_one_session_and_three_requests(script_path, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, "mode_schedule_explicit")
    _setup_cached_session(mod, tmp_path)
    out_file = tmp_path / "schedule.json"
    transport = MockTransport()

    _run_main(mod, ["--mode", "schedule", "--term", "2025-2026-2", "--out", str(out_file)], tmp_path, transport, monkeypatch)

    assert len(transport.sessions) == 1
    assert len(transport.closed_sessions) == 1
    assert len(transport.requests) == 3

    urls = [r["url"] for r in transport.requests]
    assert urls == [mod.MAIN_PAGE, mod.KB_API, mod.WEEK_API]

    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert list(payload.keys()) == ["学期", "课程", "备注", "学期信息"]
    assert payload["学期信息"]["当前周次"] == 13


@pytest.mark.parametrize("script_path", SCRIPTS)
@pytest.mark.parametrize("mode,expected_reqs", [("schedule", 3), ("all", 7)])
def test_term_auto_reuses_kb_html_when_week_and_kbjcmsid_empty(script_path, mode, expected_reqs, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, f"term_auto_{mode}")
    _setup_cached_session(mod, tmp_path)
    out_file = tmp_path / f"{mode}_auto.json"
    transport = MockTransport()

    _run_main(mod, ["--mode", mode, "--term", "auto", "--out", str(out_file)], tmp_path, transport, monkeypatch)

    assert len(transport.sessions) == 1
    assert len(transport.closed_sessions) == 1
    assert len(transport.requests) == expected_reqs
    assert sum(mod.KB_API in r["url"] for r in transport.requests) == 1

    if mode == "all":
        grade_reqs = [r for r in transport.requests if "/kscj/cjcx_list" in r["url"]]
        assert len(grade_reqs) == 1
        assert grade_reqs[0]["params"]["kksj"] == ""

    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["学期"] == "2025-2026-2"
    assert len(payload["课程"]) == 1


@pytest.mark.parametrize("script_path", SCRIPTS)
@pytest.mark.parametrize("extra_args", [["--week", "第13周"], ["--kbjcmsid", "2"]])
def test_term_auto_refetches_kb_when_week_or_kbjcmsid_specified(script_path, extra_args, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, f"term_auto_{extra_args[0].lstrip('-')}")
    _setup_cached_session(mod, tmp_path)
    transport = MockTransport()

    _run_main(mod, ["--mode", "schedule", "--term", "auto", *extra_args], tmp_path, transport, monkeypatch)

    assert len(transport.sessions) == 1
    kb_reqs = [r for r in transport.requests if mod.KB_API in r["url"]]
    assert len(kb_reqs) == 2


@pytest.mark.parametrize("script_path", SCRIPTS)
def test_term_auto_falls_back_when_cached_kb_html_lacks_schedule_markers(script_path, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, "term_auto_fallback")
    _setup_cached_session(mod, tmp_path)
    call_count = {"kb": 0}

    def kb_handler(_url, _params, _data):
        call_count["kb"] += 1
        return SCHEDULE_NO_TABLE_HTML if call_count["kb"] == 1 else SCHEDULE_HTML

    transport = MockTransport(overrides={"/xskb/xskb_list.do": kb_handler})

    _run_main(mod, ["--mode", "schedule", "--term", "auto"], tmp_path, transport, monkeypatch)

    assert len(transport.sessions) == 1
    assert call_count["kb"] == 2


@pytest.mark.parametrize("script_path", SCRIPTS)
def test_dump_menu_opt_in_uses_shared_session_and_writes_file(script_path, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, "dump_menu")
    _setup_cached_session(mod, tmp_path)
    transport = MockTransport()

    _run_main(mod, ["--mode", "info", "--term", "2025-2026-2", "--dump-menu"], tmp_path, transport, monkeypatch)

    assert len(transport.sessions) == 1
    assert len(transport.closed_sessions) == 1
    assert sum("/framework/xsMain_left.htmlx" in r["url"] for r in transport.requests) == 1
    menu_file = tmp_path / "scratch" / "menu_links.txt"
    assert menu_file.exists()
    assert "个人课表: /jsxsd/xskb/xskb_list.do" in menu_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("script_path", SCRIPTS)
def test_browser_fallback_fetches_main_page_once_in_semester_info(script_path, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, "browser_fallback")
    mod.SESSION_FILE = tmp_path / "missing_session.json"
    transport = MockTransport()

    monkeypatch.setattr(mod, "login_by_requests", mock.Mock(side_effect=RuntimeError("captcha required")))
    monkeypatch.setattr(mod, "login_and_get_cookies", mock.Mock(return_value={"JSESSIONID": "browser-id"}))

    _run_main(mod, ["--mode", "info", "--term", "2025-2026-2"], tmp_path, transport, monkeypatch)

    assert len(transport.sessions) == 1
    assert len(transport.closed_sessions) == 1
    assert [r["url"] for r in transport.requests] == [mod.MAIN_PAGE, mod.WEEK_API]


@pytest.mark.parametrize("script_path", SCRIPTS)
def test_login_by_requests_reuses_main_page_html(script_path, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, "login_requests")
    mod.SESSION_FILE = tmp_path / "missing_session.json"
    transport = MockTransport()

    monkeypatch.setattr(mod, "login_by_requests", mock.Mock(return_value=({"JSESSIONID": "req-id"}, MAIN_HTML)))

    _run_main(mod, ["--mode", "info", "--term", "2025-2026-2"], tmp_path, transport, monkeypatch)

    assert len(transport.sessions) == 1
    assert len(transport.closed_sessions) == 1
    assert [r["url"] for r in transport.requests] == [mod.WEEK_API]


@pytest.mark.parametrize("script_path", SCRIPTS)
def test_standalone_helpers_work_without_session_argument(script_path, tmp_path, monkeypatch):
    mod = _load_crawler(script_path, "standalone")
    transport = MockTransport()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mod, "WafSession", transport.build_session_class(mod.WafSession))
    monkeypatch.setattr(requests.Session, "request", transport.make_session_request_stub())

    cookies = {"JSESSIONID": "standalone-id"}
    valid, html = mod.validate_cookies(cookies)
    assert valid is True and "第13周" in html

    term, terms = mod.fetch_server_terms(cookies)
    assert term == "2025-2026-2" and terms == ["2025-2026-2", "2025-2026-1"]

    info = mod.fetch_semester_info(cookies, "2025-2026-2")
    assert info["当前周次"] == 13

    sched_html = mod.fetch_schedule_html(cookies, term="2025-2026-2")
    assert "qz-weeklyTable" in sched_html

    exams = mod.fetch_exams(cookies, "2025-2026-2")
    assert len(exams) == 1

    grades = mod.fetch_grades(cookies, "2025-2026-2")
    assert len(grades) == 1

    mod.dump_menu_links(cookies)
    assert (tmp_path / "scratch" / "menu_links.txt").exists()

    # Every standalone call created and cleanly closed its own session
    assert len(transport.sessions) == 7
    assert len(transport.closed_sessions) == 7


@pytest.mark.parametrize("script_path", SCRIPTS)
def test_waf_session_retry_preserved(script_path, monkeypatch):
    mod = _load_crawler(script_path, "waf_retry")
    attempts = {"count": 0}

    def fake_request(_self, method, url, *args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            return _make_response(url, "<script>location.replace(location.href.split('#')[0])</script>")
        return _make_response(url, MAIN_HTML)

    monkeypatch.setattr(requests.Session, "request", fake_request)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    sess = mod._make_session({"JSESSIONID": "waf-id"})
    try:
        resp = sess.get(mod.MAIN_PAGE)
        assert attempts["count"] == 2
        assert "第13周" in resp.text
    finally:
        sess.close()


@pytest.mark.parametrize("mode", ["all", "schedule", "exam", "grade", "info"])
def test_playwright_and_selenium_json_output_byte_identical(mode, tmp_path, monkeypatch):
    outputs = {}
    for idx, name in enumerate(["playwright", "selenium"]):
        mod = _load_crawler(REPO_ROOT / name / "hut_schedule.py", f"parity_{mode}_{idx}")
        sub = tmp_path / name
        sub.mkdir()
        _setup_cached_session(mod, sub)
        out_file = sub / f"{mode}.json"
        transport = MockTransport()
        _run_main(mod, ["--mode", mode, "--term", "2025-2026-2", "--out", str(out_file)], sub, transport, monkeypatch)
        outputs[name] = out_file.read_bytes()

    assert outputs["playwright"] == outputs["selenium"]
