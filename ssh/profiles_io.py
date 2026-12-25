"""Єдине місце роботи з профілями: читання/запис JSON (атомарно, з резервною копією), нові поля профілю,
паролі — у системному сховищі (secrets_store), якщо воно доступне та ввімкнене."""
from core.i18n import _T, _TF
import copy
import json
import os
import shutil
import threading
import time

from . import secrets_store, term_rules
from core.app_paths import data_file
from core.app_settings import settings

DEFAULT_PROFILE = {
    "host": "", "port": 22, "username": "", "auth_type": "password", "password": "", "key_path": "",
    "group": "", "tags": [], "color": "", "notes": "", "start_dir": "", "post_cmd": "", "jump": "",
    "favorite": False, "last_used": 0,
}
SECRET_MARK = "keyring"

_lock = threading.RLock()
_cache = {"sig": None, "data": None}
_pw_cache = {}


def sessions_path():
    return data_file("ssh_sessions.json")


def _normalize(p):
    out = dict(DEFAULT_PROFILE)
    if isinstance(p, dict):
        out.update(p)
    try:
        out["port"] = int(out.get("port") or 22)
    except Exception:
        out["port"] = 22
    if not isinstance(out.get("tags"), list):
        out["tags"] = [t.strip() for t in str(out.get("tags") or "").split(",") if t.strip()]
    out["favorite"] = bool(out.get("favorite"))
    try:
        out["last_used"] = float(out.get("last_used") or 0)
    except Exception:
        out["last_used"] = 0
    return out


def _use_keyring():
    return bool(settings.get("secure_passwords")) and secrets_store.available()


def _signature(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def load_profiles(force=False):
    """{имя: профіль} з уже підставленими паролями (з системного сховища). Повертає копію."""
    path = sessions_path()
    with _lock:
        sig = _signature(path)
        if not force and _cache["data"] is not None and _cache["sig"] == sig:
            return copy.deepcopy(_cache["data"])
        raw = {}
        if sig is not None:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if not isinstance(raw, dict):
                    raise ValueError(_T("очікувався об'єкт JSON"))
            except Exception:
                raw = _recover(path)
        data = {}
        for name, p in raw.items():
            prof = _normalize(p)
            if not prof["password"] and prof["auth_type"] == "password":
                if name not in _pw_cache:
                    _pw_cache[name] = secrets_store.get_password(name) or ""
                prof["password"] = _pw_cache[name]
            data[name] = prof
        _cache["sig"], _cache["data"] = sig, data
        return copy.deepcopy(data)


def _recover(path):
    """Файл профілів пошкоджено: зберігаємо його як .corrupt і, якщо можна, відновлюємо з .bak —
    щоб наступне збереження не затерло все порожнім списком."""
    try:
        shutil.copy2(path, f"{path}.corrupt-{int(time.time())}")
    except Exception:
        pass
    bak = path + ".bak"
    try:
        with open(bak, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            shutil.copy2(bak, path)
            return data
    except Exception:
        pass
    return {}


def _backup_once(path):
    """Перед кожним записом зберігаємо останню ПРАВИЛЬНУ версію файлу як .bak."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            ok = isinstance(json.load(f), dict)
        if ok:
            shutil.copy2(path, path + ".bak")
    except Exception:
        pass


def save_profiles(profiles):
    """Записує профілі. Паролі йдуть у системне сховище, у JSON лишається порожній рядок."""
    path = sessions_path()
    with _lock:
        _backup_once(path)
        secure = _use_keyring()
        out = {}
        for name, p in profiles.items():
            prof = _normalize(p)
            pw = prof.get("password", "")
            if secure and prof["auth_type"] == "password":
                if pw:
                    if secrets_store.set_password(name, pw):
                        _pw_cache[name] = pw
                        prof["password"] = ""
                    # якщо запис у сховище не вдався — лишаємо пароль у JSON, щоб його не втратити
                elif not pw:
                    prof["password"] = ""
            out[name] = prof
        # видалені профілі — прибираємо їхні секрети
        try:
            old = json.load(open(path, "r", encoding="utf-8")) if os.path.exists(path) else {}
        except Exception:
            old = {}
        for gone in set(old) - set(out):
            secrets_store.delete_password(gone)
            _pw_cache.pop(gone, None)

        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=4, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        try:
            shutil.copy2(path, path + ".bak")      # .bak = остання успішно збережена версія
        except Exception:
            pass
        _cache["sig"] = None


def migrate_plaintext_passwords():
    """Переносить паролі з JSON у системне сховище. Повертає кількість перенесених."""
    if not _use_keyring():
        return 0
    path = sessions_path()
    with _lock:
        try:
            raw = json.load(open(path, "r", encoding="utf-8")) if os.path.exists(path) else {}
        except Exception:
            return 0
        n = 0
        for name, p in list(raw.items()):
            if isinstance(p, dict) and p.get("password") and p.get("auth_type", "password") == "password":
                n += 1
        if n:
            save_profiles(load_profiles(force=True))
        return n


def plaintext_count():
    try:
        raw = json.load(open(sessions_path(), "r", encoding="utf-8"))
        return sum(1 for p in raw.values() if isinstance(p, dict) and p.get("password"))
    except Exception:
        return 0


# ----------------------------------------------------------------- операції
def get_profile(name):
    return load_profiles().get(name)


def upsert(name, profile, old_name=None):
    profs = load_profiles()
    if old_name and old_name != name and old_name in profs:
        profs.pop(old_name)
        secrets_store.delete_password(old_name)
        _pw_cache.pop(old_name, None)
        for p in profs.values():           # оновлюємо посилання jump
            if p.get("jump") == old_name:
                p["jump"] = name
    profs[name] = _normalize(profile)
    save_profiles(profs)
    if old_name and old_name != name:
        term_rules.rename_profile_rules(old_name, name)   # правила підсвічування / тригерів профілю


def update_fields(names, **fields):
    profs = load_profiles()
    for n in names:
        if n in profs:
            profs[n].update(fields)
    save_profiles(profs)


def delete(names):
    profs = load_profiles()
    for n in names:
        profs.pop(n, None)
    for p in profs.values():
        if p.get("jump") in names:
            p["jump"] = ""
    save_profiles(profs)
    term_rules.drop_profile_rules(names)


def duplicate(name):
    profs = load_profiles()
    if name not in profs:
        return None
    base = _TF('{0} (копія)', name)
    new = base
    i = 2
    while new in profs:
        new = f"{base} {i}"
        i += 1
    p = copy.deepcopy(profs[name])
    p["favorite"] = False
    p["last_used"] = 0
    profs[new] = p
    save_profiles(profs)
    return new


def touch_used(name):
    profs = load_profiles()
    if name in profs:
        profs[name]["last_used"] = time.time()
        save_profiles(profs)


def all_groups(profiles=None):
    profs = profiles if profiles is not None else load_profiles()
    return sorted({(p.get("group") or "").strip() for p in profs.values()} - {""}, key=str.lower)


def all_tags(profiles=None):
    profs = profiles if profiles is not None else load_profiles()
    return sorted({t for p in profs.values() for t in p.get("tags", [])}, key=str.lower)


def resolve_jump(profile, profiles=None):
    """Повертає dict з'єднання для jump-хоста (або None)."""
    j = (profile.get("jump") or "").strip()
    if not j:
        return None
    profs = profiles if profiles is not None else load_profiles()
    jp = profs.get(j)
    if not jp:
        return None
    return {"host": jp["host"], "port": jp["port"], "username": jp["username"], "auth_type": jp["auth_type"],
            "password": jp.get("password", ""), "key_path": jp.get("key_path", "")}
