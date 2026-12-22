# -*- coding: utf-8 -*-
"""Unit tests for session cookie cache persistence and permissions."""

import importlib.util
import io
import os
import stat
import sys
import tempfile
import types
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_schedule_module(rel_path: str, module_name: str):
    """Load a hut_schedule.py script without triggering pip installs for optional deps."""
    stubs_added = []
    for dep_name in ("requests", "bs4", "Crypto"):
        if dep_name not in sys.modules and importlib.util.find_spec(dep_name) is None:
            stub = types.ModuleType(dep_name)
            if dep_name == "requests":
                stub.Session = object
            elif dep_name == "bs4":
                stub.BeautifulSoup = object
            sys.modules[dep_name] = stub
            stubs_added.append(dep_name)

    try:
        spec = importlib.util.spec_from_file_location(module_name, REPO_ROOT / rel_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for dep_name in stubs_added:
            sys.modules.pop(dep_name, None)


PLAYWRIGHT_MOD = _load_schedule_module("playwright/hut_schedule.py", "hut_schedule_playwright")
SELENIUM_MOD = _load_schedule_module("selenium/hut_schedule.py", "hut_schedule_selenium")
MODULES = [
    ("playwright", PLAYWRIGHT_MOD),
    ("selenium", SELENIUM_MOD),
]


class TestSessionCookies(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "POSIX file mode checks require a POSIX platform")
    def test_posix_new_and_existing_file_permissions_0600(self):
        """New and pre-existing 0o644 session files should both end up with mode 0o600."""
        old_umask = os.umask(0o022)
        try:
            for name, mod in MODULES:
                with self.subTest(backend=name), tempfile.TemporaryDirectory() as tmpdir:
                    session_file = Path(tmpdir) / ".hut_session.json"
                    with mock.patch.object(mod, "SESSION_FILE", session_file):
                        # 1. Fresh creation under umask 0022
                        first_cookies = {"JSESSIONID": "fresh-token", "CASTGC": "tgt-1"}
                        mod.save_cookies(first_cookies)

                        mode = stat.S_IMODE(os.stat(session_file).st_mode)
                        self.assertEqual(mode, 0o600)
                        self.assertEqual(mod.load_cookies(), first_cookies)

                        # 2. Overwrite pre-existing 0o644 file
                        os.chmod(session_file, 0o644)
                        self.assertEqual(stat.S_IMODE(os.stat(session_file).st_mode), 0o644)

                        updated_cookies = {"JSESSIONID": "updated-token", "CASTGC": "tgt-2"}
                        mod.save_cookies(updated_cookies)

                        mode_after = stat.S_IMODE(os.stat(session_file).st_mode)
                        self.assertEqual(mode_after, 0o600)
                        self.assertEqual(mod.load_cookies(), updated_cookies)
                        self.assertEqual(os.listdir(tmpdir), [".hut_session.json"])
        finally:
            os.umask(old_umask)

    @unittest.skipUnless(os.name == "posix", "fchmod/chmod OSError fallback applies on POSIX")
    def test_posix_chmod_oserror_warns_without_failing(self):
        """fchmod/chmod OSError (e.g. WSL/SMB/FAT/FUSE) should warn and still save cookies."""
        for name, mod in MODULES:
            with self.subTest(backend=name), tempfile.TemporaryDirectory() as tmpdir:
                session_file = Path(tmpdir) / ".hut_session.json"
                cookies = {"JSESSIONID": "wsl-token"}
                buf = io.StringIO()
                with (
                    mock.patch.object(mod, "SESSION_FILE", session_file),
                    mock.patch.object(os, "fchmod", side_effect=OSError("Operation not permitted")),
                    redirect_stdout(buf),
                ):
                    mod.save_cookies(cookies)
                    self.assertEqual(mod.load_cookies(), cookies)

                self.assertIn("警告", buf.getvalue())
                self.assertIn("0600", buf.getvalue())

    def test_fdopen_failure_closes_fd_and_preserves_existing_file(self):
        """If os.fdopen fails, the raw fd is closed, temp file is removed, and old file stays intact."""
        for name, mod in MODULES:
            with self.subTest(backend=name), tempfile.TemporaryDirectory() as tmpdir:
                session_file = Path(tmpdir) / ".hut_session.json"
                original_cookies = {"JSESSIONID": "original"}
                with mock.patch.object(mod, "SESSION_FILE", session_file):
                    mod.save_cookies(original_cookies)

                    closed_fds = []
                    real_close = os.close

                    def tracking_close(fd):
                        closed_fds.append(fd)
                        return real_close(fd)

                    with (
                        mock.patch.object(os, "fdopen", side_effect=OSError("fdopen failed")),
                        mock.patch.object(os, "close", side_effect=tracking_close),
                    ):
                        with self.assertRaises(OSError):
                            mod.save_cookies({"JSESSIONID": "broken"})

                    self.assertEqual(len(closed_fds), 1)
                    self.assertEqual(mod.load_cookies(), original_cookies)
                    self.assertEqual(os.listdir(tmpdir), [".hut_session.json"])

    def test_write_failure_preserves_existing_file_atomically(self):
        """If json.dump fails mid-write, the existing session file is not truncated or corrupted."""
        for name, mod in MODULES:
            with self.subTest(backend=name), tempfile.TemporaryDirectory() as tmpdir:
                session_file = Path(tmpdir) / ".hut_session.json"
                original_cookies = {"JSESSIONID": "intact"}
                with mock.patch.object(mod, "SESSION_FILE", session_file):
                    mod.save_cookies(original_cookies)

                    with mock.patch.object(mod.json, "dump", side_effect=RuntimeError("write error")):
                        with self.assertRaises(RuntimeError):
                            mod.save_cookies({"JSESSIONID": "partial"})

                    self.assertEqual(mod.load_cookies(), original_cookies)
                    self.assertEqual(os.listdir(tmpdir), [".hut_session.json"])

    @unittest.skipUnless(hasattr(os, "symlink"), "symlink support required")
    def test_symlink_rejected_without_touching_target(self):
        """Symlinks at SESSION_FILE must be rejected without modifying the symlink target."""
        for name, mod in MODULES:
            with self.subTest(backend=name), tempfile.TemporaryDirectory() as tmpdir:
                target = Path(tmpdir) / "target.txt"
                target.write_text("do-not-overwrite", encoding="utf-8")
                session_file = Path(tmpdir) / ".hut_session.json"
                try:
                    os.symlink(target, session_file)
                except OSError as exc:
                    self.skipTest(f"Cannot create symlink in this environment: {exc}")

                with mock.patch.object(mod, "SESSION_FILE", session_file):
                    with self.assertRaises(OSError):
                        mod.save_cookies({"JSESSIONID": "evil"})

                self.assertEqual(target.read_text(encoding="utf-8"), "do-not-overwrite")

    def test_windows_read_write_and_overwrite(self):
        """Verify create, read, and overwrite behavior on Windows (native on nt, simulated on POSIX)."""
        for name, mod in MODULES:
            with self.subTest(backend=name), tempfile.TemporaryDirectory() as tmpdir:
                session_file = Path(tmpdir) / ".hut_session.json"
                os_name_ctx = (
                    mock.patch.object(os, "name", "nt")
                    if os.name != "nt"
                    else nullcontext()
                )
                with mock.patch.object(mod, "SESSION_FILE", session_file), os_name_ctx:
                    first = {"JSESSIONID": "win-1"}
                    mod.save_cookies(first)
                    self.assertEqual(mod.load_cookies(), first)

                    second = {"JSESSIONID": "win-2", "CASTGC": "win-tgt"}
                    mod.save_cookies(second)
                    self.assertEqual(mod.load_cookies(), second)
                    self.assertEqual(os.listdir(tmpdir), [".hut_session.json"])


if __name__ == "__main__":
    unittest.main()
