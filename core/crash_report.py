"""Звіти про збої: знеособлений текст для GitHub issue, пошук аварійного завершення минулого запуску.

У звіт не потрапляють ім'я користувача, домашня тека, адреси й паролі: шляхи замінюються на ~, IP — на x.x.x.x.
Нічого не надсилається саме — відкривається сторінка нового issue в браузері, текст користувач бачить і правит."""
from core.i18n import _T
import getpass
import os
import platform
import re
import sys
import urllib.parse

from .version import REPO, version_label

SESSION_MARK = "===== session "
FATAL_MARKERS = ("Fatal Python error", "Segmentation fault", "Aborted", "Bus error")
ISSUE_URL = f"https://github.com/{REPO}/issues/new"
MAX_URL_BODY = 5500          # GitHub обрізає дуже довгі URL — тримаємо запас


def sanitize(text):
    home = os.path.expanduser("~")
    if home and home not in ("/", "~"):
        text = text.replace(home, "~")
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    if user and len(user) > 2:
        text = re.sub(rf"\b{re.escape(user)}\b", "<user>", text)
    text = re.sub(r"/tmp/_MEI\w+", "<bundle>", text)
    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "x.x.x.x", text)
    text = re.sub(r"(?i)(password|passwd|pw|token|secret|psk)(\s*[=:]\s*)\S+", r"\1\2***", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>", text)
    return text


def system_info():
    qt = ""
    try:
        from PyQt6.QtCore import QT_VERSION_STR, PYQT_VERSION_STR
        qt = f"Qt {QT_VERSION_STR}, PyQt {PYQT_VERSION_STR}"
    except Exception:
        pass
    frozen = "binary" if getattr(sys, "frozen", False) else "source"
    return (f"- Version: {version_label()} ({frozen})\n"
            f"- OS: {platform.system()} {platform.release()} ({platform.machine()})\n"
            f"- Python: {platform.python_version()}" + (f"\n- {qt}" if qt else ""))


def issue_body(details="", what=""):
    parts = ["**What happened**", what or "<!-- describe what you were doing -->", "",
             "**System**", system_info()]
    if details:
        d = sanitize(details.strip())
        parts += ["", "**Details**", "```", d[-4000:], "```"]
    return "\n".join(parts)


def issue_url(title, details="", what=""):
    body = issue_body(details, what)
    if len(body) > MAX_URL_BODY:
        body = body[:MAX_URL_BODY - 200] + "\n```\n(truncated — attach crash.log)"
    q = urllib.parse.urlencode({"title": title, "body": body, "labels": "bug"})
    return f"{ISSUE_URL}?{q}"


def title_for(details):
    """Короткий заголовок issue з останнього рядка трасування."""
    lines = [l.strip() for l in (details or "").strip().splitlines() if l.strip()]
    for l in reversed(lines):
        if re.match(r"^[A-Za-z_.]+(Error|Exception|Interrupt)\b", l) or l.startswith(FATAL_MARKERS):
            return sanitize(l)[:120]
    return "Crash report"


# ------------------------------------------------------------------ сесії в crash.log
def mark_session_start(path, stamp):
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"\n{SESSION_MARK}{stamp} {version_label()} =====\n")
    except OSError:
        pass


def last_session_fatal(path):
    """Текст аварії з ОСТАННЬОЇ сесії (до нинішнього запуску), якщо вона завершилась збоєм на рівні C."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()[-200000:]
    except OSError:
        return ""
    blocks = text.split(SESSION_MARK)
    if len(blocks) < 2:
        return ""
    last = blocks[-1]
    if "(acknowledged)" in last:
        return ""
    if any(m in last for m in FATAL_MARKERS):
        return last.split("=====", 1)[1].strip() if "=====" in last else last.strip()
    return ""


def acknowledge(path):
    """Позначити, що про аварію вже спитали (щоб не питати при кожному запуску)."""
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n(acknowledged)\n")
    except OSError:
        pass


def explain():
    return _T("Нічого не надсилається автоматично: відкриється сторінка нового issue на GitHub з уже заповненим "
              "текстом, де шляхи, ім'я користувача, адреси й паролі прибрано. Ви побачите текст перед надсиланням.")
