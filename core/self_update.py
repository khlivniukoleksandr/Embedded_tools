"""Оновлення в один клік: визначити, як встановлено програму, завантажити відповідний файл релізу,
перевірити SHA-256 і замінити себе. Перезапуск робить вікно (restart_command)."""
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

from .app_paths import data_file

UA = {"User-Agent": "dev-toolkit-updater", "Accept": "application/octet-stream"}
CHUNK = 256 * 1024

# вид встановлення → (шаблон файлу релізу, чи можна замінити без участі користувача)
ASSET_RX = {
    "appimage": r"\.AppImage$",
    "onefile": r"\.AppImage$",                  # локальна збірка одним файлом → на її місце стає AppImage
    "deb": r"\.deb$",
    "onedir": r"linux.*\.tar\.gz$",
    "win-installer": r"setup\.exe$",
    "win-portable": r"windows.*portable.*\.zip$|windows.*\.zip$",
    "macos": r"\.dmg$",
}
MAGIC = {"appimage": b"\x7fELF", "onefile": b"\x7fELF", "deb": b"!<arch>", "onedir": b"\x1f\x8b",
         "win-installer": b"MZ", "win-portable": b"PK"}


class UpdateError(Exception):
    pass


# ------------------------------------------------------------------ як встановлено
def install_kind(env=None, frozen=None, exe=None, meipass=None, platform=None):
    env = os.environ if env is None else env
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    # realpath лише для справжнього sys.executable (посилання /usr/bin → /opt): переданий шлях не чіпаємо,
    # інакше на Windows «/opt/…» перетворюється на «D:\opt\…»
    exe = os.path.realpath(sys.executable) if exe is None else exe
    meipass = getattr(sys, "_MEIPASS", "") if meipass is None else meipass
    platform = platform or sys.platform
    if not frozen:
        return "source"
    if platform == "darwin":
        return "macos"
    d = os.path.dirname(exe)
    if platform.startswith("win"):
        return "win-installer" if os.path.exists(os.path.join(d, "unins000.exe")) else "win-portable"
    if env.get("APPIMAGE"):
        return "appimage"
    if exe.startswith("/opt/dev-toolkit/"):          # пакет .deb (/usr/bin/dev-toolkit — посилання сюди)
        return "deb"
    # onefile розпаковується в тимчасову _MEIxxxx; onedir — поруч із бінарником (_internal)
    if meipass and os.path.realpath(meipass).startswith(os.path.realpath(d)):
        return "onedir"
    return "onefile"


def target_path(kind, env=None):
    env = os.environ if env is None else env
    if kind == "appimage":
        return env.get("APPIMAGE", "")
    if kind in ("onefile", "win-installer", "win-portable"):
        return os.path.realpath(sys.executable)
    if kind == "onedir":
        return os.path.dirname(os.path.realpath(sys.executable))
    return ""


def describe(kind):
    from .i18n import _T
    return {"appimage": "AppImage", "onefile": _T("один файл (буде замінено на AppImage)"), "deb": _T("пакет .deb"),
            "onedir": _T("папка (tar.gz)"), "win-installer": _T("інсталятор Windows"),
            "win-portable": _T("портативна версія Windows"), "macos": "macOS (.dmg)",
            "source": _T("з вихідних кодів")}.get(kind, kind)


def pick_asset(assets, kind, machine=None):
    """Файл релізу для цього виду встановлення: {name, url, size, digest} або None."""
    rx = ASSET_RX.get(kind)
    if not rx:
        return None
    import platform as pf
    machine = (machine or pf.machine()).lower()
    arch = {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    cands = [a for a in assets or [] if re.search(rx, a.get("name", ""), re.I)]
    if kind == "macos":
        cands.sort(key=lambda a: arch not in a.get("name", ""))
    elif kind in ("appimage", "onefile", "onedir", "deb"):
        deb_arch = {"x86_64": "amd64"}.get(arch, arch)
        cands.sort(key=lambda a: not (arch in a["name"] or deb_arch in a["name"]))
    if not cands:
        return None
    a = cands[0]
    return {"name": a.get("name", ""), "url": a.get("browser_download_url", ""), "size": int(a.get("size") or 0),
            "digest": a.get("digest") or ""}


def supported(kind):
    """Чи може програма сама поставити оновлення (macOS — лише відкрити .dmg)."""
    return kind in ("appimage", "onefile", "deb", "onedir", "win-installer", "win-portable", "macos")


# ------------------------------------------------------------------ контрольні суми
def parse_sums(text):
    """SHA256SUMS → {ім'я: hex}."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line.strip())
        if m:
            out[os.path.basename(m.group(2).strip())] = m.group(1).lower()
    return out


def expected_sha256(asset, assets, fetch=None):
    """SHA-256 з поля digest GitHub або з файлу SHA256SUMS у релізі; '' — нема з чим звірити."""
    d = asset.get("digest", "")
    if d.startswith("sha256:"):
        return d[7:].lower()
    sums = next((a for a in assets or [] if a.get("name", "").upper() in ("SHA256SUMS", "SHA256SUMS.TXT")), None)
    if not sums:
        return ""
    fetch = fetch or (lambda url: urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20)
                      .read().decode("utf-8", "replace"))
    try:
        return parse_sums(fetch(sums["browser_download_url"])).get(asset["name"], "")
    except Exception:
        return ""


# ------------------------------------------------------------------ завантаження
def download(url, dest, size=0, sha256="", progress=None, stopped=None, opener=None):
    """Завантажити у dest(.part) з прогресом; перевірити розмір і SHA-256."""
    opener = opener or (lambda u: urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30))
    part = dest + ".part"
    h = hashlib.sha256()
    got = 0
    with opener(url) as r, open(part, "wb") as f:
        total = size or int(r.headers.get("Content-Length") or 0)
        while True:
            if stopped and stopped():
                f.close()
                os.remove(part)
                raise UpdateError("cancelled")
            b = r.read(CHUNK)
            if not b:
                break
            f.write(b)
            h.update(b)
            got += len(b)
            if progress:
                progress(got, total)
    if size and got != size:
        os.remove(part)
        raise UpdateError(f"size mismatch: {got} != {size}")
    if sha256 and h.hexdigest() != sha256.lower():
        os.remove(part)
        raise UpdateError("SHA-256 mismatch — the file is damaged or was substituted")
    os.replace(part, dest)
    return h.hexdigest()


def check_magic(path, kind):
    m = MAGIC.get(kind)
    if not m:
        return
    with open(path, "rb") as f:
        head = f.read(16)
    if not head.startswith(m):
        raise UpdateError(f"unexpected file format ({head[:8]!r})")
    if kind in ("appimage", "onefile") and head[8:11] != b"AI\x02":
        raise UpdateError("not an AppImage")


def updates_dir():
    d = data_file("updates")
    os.makedirs(d, exist_ok=True)
    return d


# ------------------------------------------------------------------ встановлення
def _replace_file(new, target):
    """Атомарно замінити виконуваний файл (запущений процес продовжує працювати зі старим inode)."""
    tmp = target + ".new"
    shutil.copyfile(new, tmp)
    os.chmod(tmp, os.stat(tmp).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH | stat.S_IRUSR)
    os.replace(tmp, target)


def _safe_extract_tar(path, dest):
    with tarfile.open(path) as t:
        base = os.path.realpath(dest)
        for m in t.getmembers():
            p = os.path.realpath(os.path.join(dest, m.name))
            if not (p == base or p.startswith(base + os.sep)) or m.issym() and os.path.isabs(m.linkname):
                raise UpdateError(f"unsafe path in archive: {m.name}")
        try:
            t.extractall(dest, filter="tar")        # Python 3.12+: без пристроїв і setuid; посилання — як є
        except TypeError:
            t.extractall(dest)


def _safe_extract_zip(path, dest):
    with zipfile.ZipFile(path) as z:
        base = os.path.realpath(dest)
        for n in z.namelist():
            p = os.path.realpath(os.path.join(dest, n))
            if not (p == base or p.startswith(base + os.sep)):
                raise UpdateError(f"unsafe path in archive: {n}")
        z.extractall(dest)


def _app_folder(root):
    """Тека з програмою всередині розпакованого архіву (dev-toolkit/ або корінь)."""
    for cand in (os.path.join(root, "dev-toolkit"), root):
        if os.path.exists(os.path.join(cand, "dev-toolkit")) or os.path.exists(os.path.join(cand, "dev-toolkit.exe")):
            return cand
    raise UpdateError("no dev-toolkit inside the archive")


def apply(kind, path, target="", pid=None, args=()):
    """Поставити завантажений файл. → ('restart', [команда]) | ('script', [команда-помічник]) | ('open', path).
    'script' — помічник сам дочекається виходу програми, замінить файли й запустить нову версію."""
    pid = pid or os.getpid()
    args = list(args)
    if kind in ("appimage", "onefile"):
        check_magic(path, kind)
        _replace_file(path, target)
        return "restart", [target] + args
    if kind == "deb":
        check_magic(path, kind)
        r = subprocess.run(["pkexec", "apt-get", "install", "-y", "--allow-downgrades", os.path.abspath(path)],
                           capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise UpdateError((r.stderr or r.stdout).strip()[-600:] or f"apt-get exit {r.returncode}")
        return "restart", ["/usr/bin/dev-toolkit"] + args
    if kind == "onedir":
        check_magic(path, kind)
        new = tempfile.mkdtemp(prefix=".dev-toolkit-new-", dir=os.path.dirname(target))
        _safe_extract_tar(path, new)
        src = _app_folder(new)
        script = os.path.join(updates_dir(), "apply_update.sh")
        with open(script, "w") as f:
            f.write(LINUX_SCRIPT)
        os.chmod(script, 0o755)
        return "script", ["/bin/sh", script, str(pid), src, target, os.path.join(target, "dev-toolkit"), new] + args
    if kind == "win-installer":
        check_magic(path, kind)
        script = os.path.join(updates_dir(), "apply_update.bat")
        with open(script, "w", encoding="utf-8") as f:
            f.write(WIN_INSTALLER_SCRIPT)
        return "script", ["cmd", "/c", script, str(pid), path, target]
    if kind == "win-portable":
        check_magic(path, kind)
        new = tempfile.mkdtemp(prefix="dev-toolkit-new-", dir=updates_dir())
        _safe_extract_zip(path, new)
        src = _app_folder(new)
        script = os.path.join(updates_dir(), "apply_update.bat")
        with open(script, "w", encoding="utf-8") as f:
            f.write(WIN_PORTABLE_SCRIPT)
        return "script", ["cmd", "/c", script, str(pid), src, os.path.dirname(target), target, new]
    if kind == "macos":
        return "open", path
    raise UpdateError(f"cannot update a {kind} install automatically")


# Linux, папка: дочекатися виходу → скопіювати нові файли поверх (дані в теці програми лишаються) → запустити
LINUX_SCRIPT = r"""#!/bin/sh
PID="$1"; SRC="$2"; DIR="$3"; EXE="$4"; TMP="$5"; shift 5
i=0
while kill -0 "$PID" 2>/dev/null && [ $i -lt 120 ]; do sleep 0.5; i=$((i+1)); done
cp -a "$SRC"/. "$DIR"/ && rm -rf "$TMP"
nohup "$EXE" "$@" >/dev/null 2>&1 &
"""

WIN_INSTALLER_SCRIPT = r"""@echo off
set PID=%1
:wait
tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul && (timeout /t 1 /nobreak >nul & goto wait)
start /wait "" "%~2" /SILENT /SUPPRESSMSGBOXES /NORESTART /SP-
start "" "%~3"
"""

WIN_PORTABLE_SCRIPT = r"""@echo off
set PID=%1
:wait
tasklist /FI "PID eq %PID%" 2>nul | find "%PID%" >nul && (timeout /t 1 /nobreak >nul & goto wait)
robocopy "%~2" "%~3" /E /NFL /NDL /NJH /NJS /NP >nul
rmdir /S /Q "%~5"
start "" "%~4"
"""


def final_command(how, what, pid=None):
    """Що запустити при виході: помічник сам чекає; новий бінарник — через очікування виходу цього процесу."""
    pid = str(pid or os.getpid())
    if how == "script":
        return list(what)
    if sys.platform.startswith("win"):
        return list(what)
    return ["/bin/sh", "-c", 'while kill -0 "$0" 2>/dev/null; do sleep 0.3; done; exec "$@"', pid] + list(what)


def launch_detached(cmd):
    """Запустити команду незалежно від програми (вона переживе вихід)."""
    if sys.platform.startswith("win"):
        flags = 0x00000008 | 0x00000200 | 0x08000000      # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
        subprocess.Popen(cmd, creationflags=flags, close_fds=True)
    else:
        subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True)
