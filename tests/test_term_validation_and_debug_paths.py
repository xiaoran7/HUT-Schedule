import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_crawler_module(name: str, rel_path: str):
    module_path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


CRAWLER_MODULES = {
    "playwright": _load_crawler_module("hut_schedule_playwright", "playwright/hut_schedule.py"),
    "selenium": _load_crawler_module("hut_schedule_selenium", "selenium/hut_schedule.py"),
}


class _FakeResponse:
    def __init__(self, text: str, json_data=None):
        self.text = text
        self.apparent_encoding = "utf-8"
        self.encoding = "utf-8"
        self._json_data = json_data

    def json(self):
        return self._json_data


class _FakeSession:
    def __init__(self, response: _FakeResponse):
        self._response = response

    def get(self, url, params=None, timeout=20):
        return self._response

    def post(self, url, data=None, timeout=20):
        return self._response

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


class TermValidationAndDebugPathTests(unittest.TestCase):
    def test_fetch_server_terms_accepts_valid_terms(self):
        html = """
        <select id="xnxq01id">
            <option value="2024-2025-2">2024-2025-2</option>
            <option value="2025-2026-2" selected="selected">2025-2026-2</option>
            <option value="2025-2026-1">2025-2026-1</option>
        </select>
        """
        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                fake_sess = _FakeSession(_FakeResponse(html))
                with mock.patch.object(mod, "_make_session", return_value=fake_sess):
                    current_term, all_terms = mod.fetch_server_terms({})
                self.assertEqual(current_term, "2025-2026-2")
                self.assertEqual(all_terms, ["2024-2025-2", "2025-2026-2", "2025-2026-1"])

    def test_fetch_server_terms_ignores_invalid_unicode_and_traversal_options(self):
        html = """
        <select id="xnxq01id">
            <option value="../../evil" selected="selected">evil</option>
            <option value="..\\..\\win_evil">win_evil</option>
            <option value="2025-2026-2/../../escape">escape</option>
            <option value="２０２５-２０２６-２">fullwidth</option>
            <option value="">empty</option>
            <option value="2025-2026-2">2025-2026-2</option>
            <option value="2024-2025-1">2024-2025-1</option>
        </select>
        """
        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                fake_sess = _FakeSession(_FakeResponse(html))
                with mock.patch.object(mod, "_make_session", return_value=fake_sess):
                    current_term, all_terms = mod.fetch_server_terms({})
                self.assertEqual(current_term, "2025-2026-2")
                self.assertEqual(all_terms, ["2025-2026-2", "2024-2025-1"])

    def test_fetch_server_terms_falls_back_and_logs_warning_when_all_options_filtered(self):
        html = """
        <select id="xnxq01id">
            <option value="../../evil" selected="selected">evil</option>
            <option value="..\\..\\outside">outside</option>
            <option value="２０２５-２０２６-２">fullwidth</option>
            <option value="not-a-term">invalid</option>
            <option value="">empty</option>
        </select>
        """
        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                expected_fallback = mod._get_default_term()
                fake_sess = _FakeSession(_FakeResponse(html))
                stdout = io.StringIO()
                with mock.patch.object(mod, "_make_session", return_value=fake_sess):
                    with contextlib.redirect_stdout(stdout):
                        current_term, all_terms = mod.fetch_server_terms({})
                self.assertEqual(current_term, expected_fallback)
                self.assertEqual(all_terms, [expected_fallback])
                self.assertIn("[!]", stdout.getvalue())
                self.assertIn("5", stdout.getvalue())

    def test_fetch_all_pages_does_not_write_debug_files_by_default(self):
        payload_json = {"code": 0, "count": 1, "data": [{"id": 1}]}
        response_text = json.dumps(payload_json)

        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                with tempfile.TemporaryDirectory() as tmpdir:
                    prev_cwd = os.getcwd()
                    os.chdir(tmpdir)
                    try:
                        sess = _FakeSession(_FakeResponse(response_text, payload_json))
                        items = mod._fetch_all_pages(
                            sess,
                            "http://jwxt.hut.edu.cn/jsxsd/kscj/cjcx_list",
                            {"kksj": "2025-2026-2"},
                        )
                        self.assertEqual(items, [{"id": 1}])
                        self.assertFalse((Path(tmpdir) / "scratch").exists())
                    finally:
                        os.chdir(prev_cwd)

    def test_fetch_all_pages_debug_path_valid_and_empty_terms(self):
        payload_json = {"code": 0, "count": 1, "data": [{"id": 1}]}
        response_text = json.dumps(payload_json)

        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                with tempfile.TemporaryDirectory() as tmpdir:
                    prev_cwd = os.getcwd()
                    os.chdir(tmpdir)
                    try:
                        sess = _FakeSession(_FakeResponse(response_text, payload_json))
                        # Valid term (exam) with debug=True
                        items = mod._fetch_all_pages(
                            sess,
                            "http://jwxt.hut.edu.cn/jsxsd/xsks/xsksap_list",
                            {"xnxqid": "2025-2026-2"},
                            debug=True,
                        )
                        self.assertEqual(items, [{"id": 1}])
                        expected_exam = Path(tmpdir).resolve() / "scratch" / "debug_exam_2025-2026-2_page1.html"
                        self.assertTrue(expected_exam.is_file())
                        self.assertEqual(expected_exam.read_text(encoding="utf-8"), response_text)

                        # Empty term (grade with --term auto -> kksj="") with debug=True
                        mod._fetch_all_pages(
                            sess,
                            "http://jwxt.hut.edu.cn/jsxsd/kscj/cjcx_list",
                            {"kksj": ""},
                            debug=True,
                        )
                        expected_grade = Path(tmpdir).resolve() / "scratch" / "debug_grade_all_page1.html"
                        self.assertTrue(expected_grade.is_file())
                        self.assertFalse(
                            (Path(tmpdir).resolve() / "scratch" / "debug_grade_None_page1.html").exists()
                        )
                    finally:
                        os.chdir(prev_cwd)

    def test_fetch_all_pages_confines_traversal_terms_to_scratch(self):
        payload_json = {"code": 0, "count": 1, "data": [{"id": 1}]}
        response_text = json.dumps(payload_json)
        malicious_terms = [
            "../../outside",
            "..\\..\\outside",
            "../..\\..",
            "2025-2026-2/../../escape",
            "2025-2026-2\\..\\..\\escape",
            "C:\\Windows\\Temp\\evil",
            "...",
            "/",
            "\\",
        ]

        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                with tempfile.TemporaryDirectory() as tmpdir:
                    workdir = Path(tmpdir) / "run"
                    workdir.mkdir()
                    prev_cwd = os.getcwd()
                    os.chdir(workdir)
                    try:
                        sess = _FakeSession(_FakeResponse(response_text, payload_json))
                        for term in malicious_terms:
                            mod._fetch_all_pages(
                                sess,
                                "http://jwxt.hut.edu.cn/jsxsd/xsks/xsksap_list",
                                {"xnxqid": term},
                                debug=True,
                            )

                        scratch_dir = (workdir / "scratch").resolve()
                        self.assertTrue(scratch_dir.is_dir())

                        # Verify every created file under tmpdir is directly inside scratch_dir.
                        all_files = [p.resolve() for p in Path(tmpdir).rglob("*") if p.is_file()]
                        self.assertGreater(len(all_files), 0)
                        for file_path in all_files:
                            self.assertEqual(file_path.parent, scratch_dir)
                            self.assertTrue(file_path.name.startswith("debug_exam_"))
                            self.assertTrue(file_path.name.endswith("_page1.html"))
                            self.assertNotIn("..", file_path.name)
                            self.assertNotIn("/", file_path.name)
                            self.assertNotIn("\\", file_path.name)
                    finally:
                        os.chdir(prev_cwd)

    def test_resolve_debug_html_path_rejects_symlink_file_escape(self):
        payload_json = {"code": 0, "count": 1, "data": [{"id": 1}]}
        response_text = json.dumps(payload_json)

        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                with tempfile.TemporaryDirectory() as tmpdir:
                    workdir = Path(tmpdir) / "run"
                    scratch_dir = workdir / "scratch"
                    scratch_dir.mkdir(parents=True)
                    outside_file = Path(tmpdir) / "outside.html"
                    outside_file.write_text("original", encoding="utf-8")

                    symlink_path = scratch_dir / "debug_exam_2025-2026-2_page1.html"
                    try:
                        symlink_path.symlink_to(outside_file)
                    except OSError as exc:
                        self.skipTest(f"当前环境不支持创建符号链接: {exc}")

                    prev_cwd = os.getcwd()
                    os.chdir(workdir)
                    try:
                        with self.assertRaises(ValueError):
                            mod._resolve_debug_html_path("exam", "2025-2026-2")

                        sess = _FakeSession(_FakeResponse(response_text, payload_json))
                        items = mod._fetch_all_pages(
                            sess,
                            "http://jwxt.hut.edu.cn/jsxsd/xsks/xsksap_list",
                            {"xnxqid": "2025-2026-2"},
                            debug=True,
                        )
                        self.assertEqual(items, [{"id": 1}])
                        self.assertEqual(outside_file.read_text(encoding="utf-8"), "original")
                    finally:
                        os.chdir(prev_cwd)

    def test_resolve_debug_html_path_rejects_symlink_scratch_dir(self):
        payload_json = {"code": 0, "count": 1, "data": [{"id": 1}]}
        response_text = json.dumps(payload_json)

        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                with tempfile.TemporaryDirectory() as tmpdir:
                    workdir = Path(tmpdir) / "run"
                    workdir.mkdir()
                    outside_dir = Path(tmpdir) / "outside_dir"
                    outside_dir.mkdir()

                    scratch_symlink = workdir / "scratch"
                    try:
                        scratch_symlink.symlink_to(outside_dir, target_is_directory=True)
                    except OSError as exc:
                        self.skipTest(f"当前环境不支持创建目录符号链接: {exc}")

                    prev_cwd = os.getcwd()
                    os.chdir(workdir)
                    try:
                        with self.assertRaises(ValueError):
                            mod._resolve_debug_html_path("exam", "2025-2026-2")

                        sess = _FakeSession(_FakeResponse(response_text, payload_json))
                        items = mod._fetch_all_pages(
                            sess,
                            "http://jwxt.hut.edu.cn/jsxsd/xsks/xsksap_list",
                            {"xnxqid": "2025-2026-2"},
                            debug=True,
                        )
                        self.assertEqual(items, [{"id": 1}])
                        self.assertEqual(list(outside_dir.iterdir()), [])
                    finally:
                        os.chdir(prev_cwd)

    def test_resolve_debug_html_path_rejects_dangling_symlink_scratch_without_mkdir(self):
        for label, mod in CRAWLER_MODULES.items():
            with self.subTest(crawler=label):
                with tempfile.TemporaryDirectory() as tmpdir:
                    workdir = Path(tmpdir) / "run"
                    workdir.mkdir()
                    nonexistent_outside = Path(tmpdir) / "must_not_be_created"

                    scratch_symlink = workdir / "scratch"
                    try:
                        scratch_symlink.symlink_to(nonexistent_outside, target_is_directory=True)
                    except OSError as exc:
                        self.skipTest(f"当前环境不支持创建目录符号链接: {exc}")

                    prev_cwd = os.getcwd()
                    os.chdir(workdir)
                    try:
                        with self.assertRaises(ValueError):
                            mod._resolve_debug_html_path("exam", "2025-2026-2")
                        self.assertFalse(nonexistent_outside.exists())
                    finally:
                        os.chdir(prev_cwd)


if __name__ == "__main__":
    unittest.main()
