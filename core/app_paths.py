"""Де зберігати профілі, конфіг і історію метрик — коректно для Windows, macOS і Linux.

- Портативний режим: якщо файли вже лежать поруч із програмою (або поруч є файл `portable`),
  використовуємо цю папку (так працювало раніше, ваші профілі підхоплюються).
- Інакше — стандартна папка користувача:
    Windows: %APPDATA%/SSH-SFTP-Manager
    macOS:   ~/Library/Application Support/SSH-SFTP-Manager
    Linux:   $XDG_CONFIG_HOME/ssh-sftp-manager (або ~/.config/ssh-sftp-manager)
  Це важливо, бо папка програми (Program Files, /usr, .app) часто недоступна для запису.
"""
import os
import sys

APP_NAME = "SSH-SFTP-Manager"
_MARKERS = ("ssh_sessions.json", "ssh_manager_config.json", "portable")
_cached = None


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    # модуль лежить у core/ — коренем програми є батьківська папка
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def user_dir():
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        return os.path.join(base, APP_NAME)
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", APP_NAME)
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return os.path.join(base, "ssh-sftp-manager")


def _writable(path):
    try:
        os.makedirs(path, exist_ok=True)
        test = os.path.join(path, ".write_test")
        with open(test, "w") as f:
            f.write("x")
        os.remove(test)
        return True
    except Exception:
        return False


def data_dir():
    global _cached
    if _cached:
        return _cached
    override = os.environ.get("SSHFM_HOME")
    if override and _writable(override):
        _cached = override
        return _cached
    a = app_dir()
    if any(os.path.exists(os.path.join(a, m)) for m in _MARKERS) and _writable(a):
        _cached = a
        return _cached
    cwd = os.getcwd()
    if os.path.exists(os.path.join(cwd, "ssh_sessions.json")) and _writable(cwd):
        _cached = cwd
        return _cached
    u = user_dir()
    if _writable(u):
        _cached = u
        return _cached
    _cached = a
    return _cached


def data_file(name):
    return os.path.join(data_dir(), name)
