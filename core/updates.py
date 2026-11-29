"""Перевірка оновлень через GitHub Releases — без жодних даних про користувача; вимикається в Налаштуваннях.

1. GET …/releases/latest — останній стабільний реліз (тег vX.Y.Z). 404 означає, що стабільних релізів ще немає.
2. Якщо стабільного немає або в Налаштуваннях увімкнено nightly — GET …/releases/tags/nightly: CI перезбирає його
   з кожного коміту в main. Він пропонується, коли його коміт інший, а опублікований він пізніше, ніж зібрано цю
   програму (локальна збірка з новішого коду не отримає «оновлення» на старіший nightly)."""
from core.i18n import _T, _TF
import json
import urllib.error
import platform
import re
import sys
import time
import urllib.request

from PyQt6.QtCore import QThread, pyqtSignal

from .version import REPO, VERSION, build_info

API_BASE = f"https://api.github.com/repos/{REPO}/releases"
API = f"{API_BASE}/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
CHECK_EVERY_S = 24 * 3600


def parse_version(text):
    """'v1.2.10' → (1, 2, 10); '1.3.0-rc1' → (1, 3, 0). Нерозпізнане → ()."""
    m = re.match(r"^\s*v?(\d+(?:\.\d+)*)", text or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def is_newer(remote, local=VERSION):
    r, l_ = parse_version(remote), parse_version(local)
    if not r or not l_:
        return False
    n = max(len(r), len(l_))
    return r + (0,) * (n - len(r)) > l_ + (0,) * (n - len(l_))


def asset_for_platform(assets, plat=None, machine=None):
    """Найзручніший для цієї ОС файл релізу → (назва, url) або None."""
    plat = plat or sys.platform
    machine = (machine or platform.machine()).lower()
    names = {a.get("name", ""): a.get("browser_download_url", "") for a in assets or []}
    if plat.startswith("win"):
        prefs = [r"setup\.exe$", r"windows.*\.zip$"]
    elif plat == "darwin":
        arch = "arm64" if machine in ("arm64", "aarch64") else "x86_64"
        prefs = [rf"macos-{arch}\.dmg$", r"\.dmg$"]
    else:
        prefs = [r"\.deb$", r"\.AppImage$", r"linux.*\.tar\.gz$"]
    for rx in prefs:
        for n, url in names.items():
            if re.search(rx, n, re.I):
                return n, url
    return None


def _get(url, timeout):
    """JSON або None, якщо 404 (немає такого релізу)."""
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "dev-toolkit-update-check"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def fetch_latest(timeout=8):
    return _get(API, timeout)


def fetch_nightly(timeout=8):
    return _get(f"{API_BASE}/tags/nightly", timeout)


def _iso_ts(text):
    import calendar
    try:
        return calendar.timegm(time.strptime((text or "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def nightly_commit(rel):
    """Коміт nightly з назви «Nightly (abc1234)» або з повного SHA в описі."""
    m = re.search(r"\b([0-9a-f]{40})\b", rel.get("body") or "") or \
        re.search(r"\(([0-9a-f]{7,40})\)", rel.get("name") or "")
    return m.group(1) if m else ""


def nightly_is_newer(rel, info=None):
    """True, якщо nightly — інший коміт і опублікований пізніше, ніж зібрано цю програму."""
    info = build_info() if info is None else info
    sha = nightly_commit(rel)
    if not sha or rel.get("draft"):
        return False
    mine = info.get("commit", "")
    if mine and (mine.startswith(sha) or sha.startswith(mine)):
        return False
    built = int(info.get("time") or 0)
    published = _iso_ts(rel.get("published_at") or rel.get("created_at"))
    return not built or published > built


class UpdateChecker(QThread):
    """found(версія, сторінка релізу, назва файлу, пряме посилання, нотатки); checked(повідомлення) — для ручної перевірки."""
    found = pyqtSignal(str, str, str, str, str)
    checked = pyqtSignal(str)

    def __init__(self, parent=None, nightly=None):
        super().__init__(parent)
        if nightly is None:
            from core.app_settings import settings
            nightly = settings.get("update_channel") == "nightly"
        self.nightly = nightly

    def _emit(self, version, rel):
        self.release = rel
        asset = asset_for_platform(rel.get("assets"))
        self.found.emit(version, rel.get("html_url") or RELEASES_PAGE, asset[0] if asset else "",
                        asset[1] if asset else "", (rel.get("body") or "")[:1500])

    def run(self):
        try:
            rel = fetch_latest()
            if rel and not rel.get("draft") and not rel.get("prerelease") and is_newer(rel.get("tag_name", "")):
                self._emit(rel["tag_name"].lstrip("v"), rel)
                return
            night = fetch_nightly() if (self.nightly or rel is None) else None
        except Exception as e:  # мережа, ліміт API — не заважаємо роботі
            self.checked.emit(_TF('Не вдалося перевірити оновлення: {0}', e))
            return
        if night and nightly_is_newer(night):
            self._emit(f"nightly {nightly_commit(night)[:7]}", night)
            return
        if rel is None:
            self.checked.emit(_T("Стабільних релізів ще немає, а новішої nightly-збірки, ніж у вас, теж немає.")
                              if night else _T("На GitHub ще немає жодного релізу."))
        else:
            self.checked.emit(_TF('У вас остання версія ({0})', VERSION))


def due(last_check, now=None):
    return (now or time.time()) - (last_check or 0) >= CHECK_EVERY_S
