"""Мова інтерфейсу. Вихідні рядки в коді — українською; переклад береться з i18n/<мова>.json.

    _T("Підключити")                     → "Connect"
    _TF("Знайдено {0} пристроїв", n)    → "Found 5 devices"   (для f-рядків: шаблон з {0}, {1:.2f} …)

Мова визначається ОДИН раз при запуску, до імпорту сторінок (рядки на рівні модулів перекладаються при імпорті):
EDT_LANG=uk|en → налаштування «language» (auto|uk|en) → мова системи (uk → українська, інакше англійська).
Зміна мови в Налаштуваннях діє після перезапуску."""
import json
import locale
import os
import sys

LANGUAGES = {"uk": "Українська", "en": "English"}
SOURCE_LANG = "uk"

_catalog = {}
LANG = SOURCE_LANG


def _i18n_dir():
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "i18n")


def _configured():
    try:
        from .app_paths import data_file
        with open(data_file("ssh_manager_config.json"), encoding="utf-8") as f:
            return json.load(f).get("language", "auto")
    except Exception:
        return "auto"


def system_language():
    cands = [os.environ.get(k, "") for k in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE")]
    try:
        cands.append(locale.getlocale()[0] or "")
    except Exception:
        pass
    if sys.platform.startswith("win"):
        try:
            import ctypes
            lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            cands.append(locale.windows_locale.get(lcid, ""))
        except Exception:
            pass
    for c in cands:
        if c and c.split(":")[0].lower().startswith(("uk", "ukrainian")):
            return "uk"
    return "en" if any(cands) else SOURCE_LANG


def resolve_language(setting=None):
    env = os.environ.get("EDT_LANG", "").strip().lower()
    if env in LANGUAGES:
        return env
    setting = setting if setting is not None else _configured()
    if setting in LANGUAGES:
        return setting
    return system_language()


def load(lang):
    """Завантажити каталог (викликається один раз при імпорті; повторно — лише в тестах)."""
    global LANG, _catalog
    LANG = lang if lang in LANGUAGES else SOURCE_LANG
    _catalog = {}
    if LANG != SOURCE_LANG:
        try:
            with open(os.path.join(_i18n_dir(), f"{LANG}.json"), encoding="utf-8") as f:
                _catalog = {k: v for k, v in json.load(f).items() if v}
        except (OSError, ValueError):
            _catalog = {}
    return LANG


def _T(text):
    return _catalog.get(text, text) if _catalog else text


def _TF(template, *args):
    t = _catalog.get(template, template) if _catalog else template
    try:
        return t.format(*args)
    except (IndexError, KeyError, ValueError):
        return template.format(*args)


def catalog():
    return _catalog


load(resolve_language())
