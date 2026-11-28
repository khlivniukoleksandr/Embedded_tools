"""Перевірка оновлень через GitHub Releases (останній стабільний реліз; nightly-пререлізи не пропонуються).

Запит один: GET api.github.com/repos/<REPO>/releases/latest — без жодних даних про користувача. Вимикається в
Налаштуваннях. Помилки мережі/404 (приватний репозиторій, немає релізів) мовчки ігноруються."""
from core.i18n import _TF
import json
import platform
import re
import sys
import time
import urllib.request

from PyQt6.QtCore import QThread, pyqtSignal

from .version import REPO, VERSION

API = f"https://api.github.com/repos/{REPO}/releases/latest"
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


def fetch_latest(timeout=8):
    req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "dev-toolkit-update-check"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class UpdateChecker(QThread):
    """found(версія, сторінка релізу, назва файлу, пряме посилання, нотатки); checked(повідомлення) — для ручної перевірки."""
    found = pyqtSignal(str, str, str, str, str)
    checked = pyqtSignal(str)

    def run(self):
        try:
            rel = fetch_latest()
        except Exception as e:  # мережа, 404, ліміт API — не заважаємо роботі
            self.checked.emit(_TF('Не вдалося перевірити оновлення: {0}', e))
            return
        tag = rel.get("tag_name", "")
        if rel.get("draft") or rel.get("prerelease") or not is_newer(tag):
            self.checked.emit(_TF('У вас остання версія ({0})', VERSION))
            return
        asset = asset_for_platform(rel.get("assets"))
        self.found.emit(tag.lstrip("v"), rel.get("html_url") or RELEASES_PAGE, asset[0] if asset else "",
                        asset[1] if asset else "", (rel.get("body") or "")[:1500])


def due(last_check, now=None):
    return (now or time.time()) - (last_check or 0) >= CHECK_EVERY_S
