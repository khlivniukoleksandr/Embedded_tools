"""Безпечне зберігання паролів у системному сховищі:
Windows — Credential Manager, macOS — Keychain, Linux — Secret Service (GNOME Keyring / KWallet).
Якщо сховища немає (мінімальний Linux без D-Bus, не встановлено `keyring`) — програма чесно працює
у старому режимі (пароль у JSON) і показує про це попередження в Налаштуваннях."""
from core.i18n import _T, _TF
SERVICE = "SSH-SFTP-Manager"

_kr = None
_checked = False
_ok = False
_reason = ""


def _probe():
    global _kr, _checked, _ok, _reason
    if _checked:
        return
    _checked = True
    try:
        import keyring
        from keyring.backends import fail
    except Exception as e:
        _ok, _reason = False, _TF('бібліотека keyring не встановлена ({0}): pip install keyring', e.__class__.__name__)
        return
    try:
        kr = keyring.get_keyring()
        if isinstance(kr, fail.Keyring) or getattr(kr, "priority", 1) <= 0:
            _ok, _reason = False, _T("системне сховище недоступне на цьому комп'ютері")
            return
        keyring.set_password(SERVICE, "__probe__", "1")
        if keyring.get_password(SERVICE, "__probe__") != "1":
            raise RuntimeError(_T("перевірка запису/читання не пройшла"))
        try:
            keyring.delete_password(SERVICE, "__probe__")
        except Exception:
            pass
        _kr = keyring
        _ok = True
        _reason = f"{type(kr).__module__.rsplit('.', 1)[-1]}.{type(kr).__name__}"
    except Exception as e:
        _ok, _reason = False, _TF('сховище не відповідає: {0}', e)


def available():
    _probe()
    return _ok


def backend_name():
    _probe()
    if not _ok:
        return _reason
    n = _reason
    # у keyring класи macOS і Secret Service обидва звуться «Keyring» — розрізняємо за модулем
    names = {"Windows": "Windows Credential Manager", "macOS": "macOS Keychain",
             "SecretService": "Linux Secret Service (GNOME Keyring / KWallet)", "kwallet": "KWallet",
             "libsecret": "Linux Secret Service (libsecret)"}
    mod, _, cls = n.partition(".")
    return names.get(mod) or {"WinVaultKeyring": "Windows Credential Manager"}.get(cls) or cls or n


def reset_for_tests(keyring_module=None):
    """Для тестів: підставити інший backend / повторити перевірку."""
    global _kr, _checked, _ok, _reason
    _checked = False
    _ok = False
    _kr = None
    _reason = ""
    if keyring_module is not None:
        import keyring as k
        k.set_keyring(keyring_module)


def set_password(name, password):
    if not available():
        return False
    try:
        _kr.set_password(SERVICE, name, password)
        return True
    except Exception:
        return False


def get_password(name):
    if not available():
        return None
    try:
        return _kr.get_password(SERVICE, name)
    except Exception:
        return None


def delete_password(name):
    if not available():
        return
    try:
        _kr.delete_password(SERVICE, name)
    except Exception:
        pass
