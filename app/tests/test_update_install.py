"""The install side of updates: package checks, staging, copying with rollback. Works in temp folders only."""
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core import updates

PREFIX = "Media-collector-main/"


def make_zip(path, version="0.1.14", extra=None, skip=()):
    files = {
        "app/core/settings.py": f'APP_VERSION = "{version}"\n',
        "app/core/updates.py": "# updates\n",
        "app/ui/collector_app.py": "# ui\n",
        "app/collector.pyw": "# start\n",
        "app/sources/reddit_source.py": "# new reddit\n",
        "app/collector_settings.json": '{"from": "package"}',
        "app/browser_profile/Default/x": "profile",
        "README.md": "readme",
    }
    for s in skip:
        files.pop(s, None)
    files.update(extra or {})
    with zipfile.ZipFile(path, "w") as z:
        for rel, text in files.items():
            z.writestr(PREFIX + rel, text)
    return path


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_good_package_is_accepted(self):
        z = make_zip(self.tmp / "u.zip")
        self.assertEqual(updates.read_package(z, "0.1.13"), (PREFIX, "0.1.14"))

    def test_same_or_older_version_is_refused(self):
        z = make_zip(self.tmp / "u.zip", version="0.1.13")
        with self.assertRaises(updates.UpdateError):
            updates.read_package(z, "0.1.13")

    def test_missing_file_is_refused(self):
        z = make_zip(self.tmp / "u.zip", skip=("app/ui/collector_app.py",))
        with self.assertRaises(updates.UpdateError):
            updates.read_package(z, "0.1.13")

    def test_path_escape_is_refused(self):
        z = make_zip(self.tmp / "u.zip", extra={"../evil.py": "x"})
        with self.assertRaises(updates.UpdateError):
            updates.read_package(z, "0.1.13")

    def test_not_a_zip_is_refused(self):
        bad = self.tmp / "u.zip"
        bad.write_text("<html>not a zip</html>")
        with self.assertRaises(updates.UpdateError):
            updates.read_package(bad, "0.1.13")

    def test_stage_skips_user_files(self):
        z = make_zip(self.tmp / "u.zip")
        staging = updates.stage(z, PREFIX, self.tmp / "staging")
        self.assertTrue((staging / "sources" / "reddit_source.py").exists())
        self.assertTrue((staging / "core" / "settings.py").exists())
        self.assertFalse((staging / "collector_settings.json").exists())
        self.assertFalse((staging / "browser_profile").exists())

    def test_apply_backs_up_and_replaces(self):
        app = self.tmp / "app"
        (app / "sources").mkdir(parents=True)
        (app / "sources" / "reddit_source.py").write_text("# old reddit")
        (app / "collector_settings.json").write_text('{"mine": true}')
        staging = updates.stage(make_zip(self.tmp / "u.zip"), PREFIX, self.tmp / "staging")
        n = updates.apply(staging, app, app / ".update" / "backup")
        self.assertGreater(n, 0)
        self.assertEqual((app / "sources" / "reddit_source.py").read_text(), "# new reddit\n")
        self.assertEqual((app / ".update" / "backup" / "sources" / "reddit_source.py").read_text(), "# old reddit")
        self.assertEqual((app / "collector_settings.json").read_text(), '{"mine": true}')

    def test_apply_rolls_back_on_error(self):
        app = self.tmp / "app"
        (app / "sources").mkdir(parents=True)
        (app / "sources" / "reddit_source.py").write_text("# old reddit")
        staging = updates.stage(make_zip(self.tmp / "u.zip"), PREFIX, self.tmp / "staging")
        real_replace = updates.os.replace
        calls = {"n": 0}

        def failing_replace(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk full")
            return real_replace(src, dst)

        with mock.patch("core.updates.os.replace", side_effect=failing_replace):
            with self.assertRaises(OSError):
                updates.apply(staging, app, app / ".update" / "backup")
        self.assertEqual((app / "sources" / "reddit_source.py").read_text(), "# old reddit")
        self.assertFalse((app / "core" / "settings.py").exists())

    def test_download_refuses_oversized_file(self):
        class Big(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        big = Big(b"x" * (updates.MAX_DOWNLOAD + 10))
        with mock.patch("urllib.request.urlopen", return_value=big):
            with self.assertRaises(updates.UpdateError):
                updates.download_zip(self.tmp / "u.zip")

    def test_download_error_is_update_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("offline")):
            with self.assertRaises(updates.UpdateError):
                updates.download_zip(self.tmp / "u.zip")
