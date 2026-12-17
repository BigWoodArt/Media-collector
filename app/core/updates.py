"""Updates: a start-up check against GitHub, and the install of a newer version.

Install flow: download the main branch as a zip from GitHub, check it (a safe layout, a newer APP_VERSION,
the expected files), unpack the program files into app/.update/staging, close the program, and let a small
helper (this file, run with --apply) copy them over the installed ones and start the program again.
The old files are kept in app/.update/backup. Settings, logins, browser profile and logs are never touched.
"""
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

REPO = "BigWoodArt/Media-collector"
BRANCH = "main"
PAGE_URL = f"https://github.com/{REPO}"
VERSION_URL = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/app/core/settings.py"
ZIP_URL = f"https://github.com/{REPO}/archive/refs/heads/{BRANCH}.zip"

APP_DIR = Path(__file__).resolve().parent.parent
UPDATE_DIR = APP_DIR / ".update"
LOG_FILE = APP_DIR / "update_log.txt"
MAX_DOWNLOAD = 80 * 1024 * 1024
# Never overwritten by an update: the user's own files.
KEEP_FILES = {"collector_settings.json", "collector_crash.log", "update_log.txt"}
KEEP_DIRS = {"browser_profile", "__pycache__", ".update"}
# A package must contain these, or it is not Media Collector.
REQUIRED = ("app/collector.pyw", "app/core/settings.py", "app/core/updates.py", "app/ui/collector_app.py")


class UpdateError(Exception):
    pass


def parse_version(text):
    """'APP_VERSION = "0.1.12"' somewhere in text -> (0, 1, 12), or None."""
    m = re.search(r'APP_VERSION\s*=\s*"(\d+(?:\.\d+)*)"', text or "")
    return tuple(int(p) for p in m.group(1).split(".")) if m else None


def latest_version(timeout=6):
    """The version on GitHub as a tuple, or None if it can't be read. Never raises."""
    try:
        req = urllib.request.Request(VERSION_URL, headers={"User-Agent": "MediaCollector-update-check"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return parse_version(resp.read(65536).decode("utf-8", "replace"))
    except Exception:
        return None


def newer_available(current, fetch=latest_version):
    """'0.1.12' if GitHub has a newer release than `current` (a 'x.y.z' string), else None."""
    latest, mine = fetch(), parse_version(f'APP_VERSION = "{current}"')
    if latest and mine and latest > mine:
        return ".".join(map(str, latest))
    return None


# ---------------------------------------------------------------- download and check

def download_zip(dest, url=ZIP_URL, timeout=60):
    """Save the branch zip to dest. Raises UpdateError on a network problem or a file over MAX_DOWNLOAD."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "MediaCollector-updater"})
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as f:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_DOWNLOAD:
                    raise UpdateError("the download is larger than expected")
                f.write(chunk)
    except UpdateError:
        raise
    except Exception as ex:
        raise UpdateError(f"could not download the update ({ex})") from ex
    return dest


def _safe_name(name):
    """No absolute paths, drive letters or '..' parts."""
    return not (name.startswith(("/", "\\")) or ":" in name or ".." in name.replace("\\", "/").split("/"))


def read_package(zip_path, current):
    """Check the zip and return (prefix, new_version). prefix is the folder inside the zip, e.g. 'Media-collector-main/'."""
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as ex:
        raise UpdateError("the download is not a zip file") from ex
    with z:
        names = z.namelist()
        if not all(_safe_name(n) for n in names):
            raise UpdateError("the package has unsafe file names")
        found = [re.fullmatch(r"([^/]+/)app/core/settings\.py", n) for n in names]
        found = [m.group(1) for m in found if m]
        if len(found) != 1:
            raise UpdateError("the package does not look like Media Collector")
        prefix = found[0]
        for rel in REQUIRED:
            if prefix + rel not in names:
                raise UpdateError(f"the package is missing {rel}")
        text = z.read(prefix + "app/core/settings.py").decode("utf-8", "replace")
    new, mine = parse_version(text), parse_version(f'APP_VERSION = "{current}"')
    if not new:
        raise UpdateError("the package has no version number")
    if not (mine and new > mine):
        raise UpdateError("the package is not newer than this version")
    return prefix, ".".join(map(str, new))


def stage(zip_path, prefix, staging):
    """Unpack the program files of the package into staging (never the user's own files). Returns the staging path."""
    staging = Path(staging)
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    root = prefix + "app/"
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir() or not info.filename.startswith(root):
                continue
            parts = info.filename[len(root):].split("/")
            if parts[-1] in KEEP_FILES or any(p in KEEP_DIRS for p in parts[:-1]) or parts[0] in KEEP_DIRS:
                continue
            target = staging.joinpath(*parts)
            if not str(target.resolve()).startswith(str(staging.resolve())):
                raise UpdateError("the package tries to write outside the program folder")
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    return staging


# ---------------------------------------------------------------- install (runs in the helper)

def apply(staging, app_dir, backup_dir):
    """Copy every staged file over the installed one. The old file goes to backup_dir first; on an error all changes are undone."""
    staging, app_dir, backup_dir = Path(staging), Path(app_dir), Path(backup_dir)
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    backup_dir.mkdir(parents=True)
    done = []
    try:
        for src in sorted(p for p in staging.rglob("*") if p.is_file()):
            rel = src.relative_to(staging).parts
            dst = app_dir.joinpath(*rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                bak = backup_dir.joinpath(*rel)
                bak.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bak)
            done.append(rel)
            tmp = dst.with_name(dst.name + ".new")
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
    except OSError:
        for rel in reversed(done):
            dst = app_dir.joinpath(*rel)
            bak = backup_dir.joinpath(*rel)
            if bak.exists():
                shutil.copy2(bak, dst)
            else:
                dst.unlink(missing_ok=True)
        raise
    return len(done)


def _log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except OSError:
        pass


def _pythonw():
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").exists():
        return str(exe.parent / "pythonw.exe")
    return str(exe)


def _no_window_flags():
    return 0x00000008 | 0x00000200 if os.name == "nt" else 0      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def start_helper(staging):
    """Start the copy helper in its own process. The caller closes the program straight after."""
    subprocess.Popen([_pythonw(), "-I", str(Path(__file__).resolve()), "--apply", str(staging), str(APP_DIR),
                      str(os.getpid())], cwd=str(APP_DIR), creationflags=_no_window_flags(), close_fds=True)


def _wait_for_exit(pid, timeout=90):
    if os.name != "nt":
        time.sleep(2)
        return
    import ctypes
    handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)      # SYNCHRONIZE
    if handle:
        ctypes.windll.kernel32.WaitForSingleObject(handle, timeout * 1000)
        ctypes.windll.kernel32.CloseHandle(handle)


def _helper_main(argv):
    staging, app_dir, pid = Path(argv[0]), Path(argv[1]), int(argv[2])
    try:
        _wait_for_exit(pid)
        n = apply(staging, app_dir, app_dir / ".update" / "backup")
        _log(f"installed {n} files from {staging}")
    except Exception as ex:
        _log(f"update failed: {ex!r}")
    finally:
        shutil.rmtree(app_dir / ".update" / "staging", ignore_errors=True)
        (app_dir / ".update" / "update.zip").unlink(missing_ok=True)
        try:
            subprocess.Popen([_pythonw(), str(app_dir / "collector.pyw")], cwd=str(app_dir),
                             creationflags=_no_window_flags(), close_fds=True)
        except OSError as ex:
            _log(f"could not restart the program: {ex!r}")


if __name__ == "__main__" and len(sys.argv) == 5 and sys.argv[1] == "--apply":
    _helper_main(sys.argv[2:])
