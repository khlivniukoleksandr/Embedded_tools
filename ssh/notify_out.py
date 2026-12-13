"""Сповіщення моніторингу назовні: webhook (HTTP POST JSON — Slack, Discord, ntfy, Home Assistant, n8n…) та email (SMTP).

Надсилання — у фонових потоках, помилка мережі не зачіпає моніторинг; результат останньої спроби видно в налаштуваннях.
Пароль SMTP зберігається в системному сховищі паролів (як паролі SSH-профілів), а не у файлі налаштувань."""
from core.i18n import _T, _TF
import json
import smtplib
import ssl
import threading
import time
import urllib.request
from email.message import EmailMessage

from core.app_settings import settings

KINDS = [("offline", _T("пристрій зник")), ("online", _T("пристрій з'явився")), ("alert", _T("тривоги")),
         ("reboot", _T("перезавантаження"))]
SECRET = "notify:smtp"
last_result = {"text": "", "ok": None, "ts": 0}
_lock = threading.Lock()


def config():
    g = settings.get
    return {"webhook_on": bool(g("notify_webhook_on")), "webhook_url": g("notify_webhook_url") or "",
            "webhook_format": g("notify_webhook_format") or "json",
            "email_on": bool(g("notify_email_on")), "smtp_host": g("notify_smtp_host") or "",
            "smtp_port": int(g("notify_smtp_port") or 587), "smtp_tls": g("notify_smtp_tls") or "starttls",
            "smtp_user": g("notify_smtp_user") or "", "smtp_from": g("notify_smtp_from") or "",
            "smtp_to": g("notify_smtp_to") or "",
            "kinds": list(g("notify_out_kinds") or ["offline", "alert", "reboot"])}


def payload(device, kind, title, text, fmt="json"):
    """Тіло запиту: «json» — повний об'єкт; «text» — поле text (Slack, Mattermost), «content» — Discord."""
    base = {"device": device, "kind": kind, "title": title, "text": text, "ts": int(time.time()),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "Embedded Dev Toolkit"}
    if fmt == "text":
        return {"text": f"*{title}*\n{text}"}
    if fmt == "content":
        return {"content": f"**{title}**\n{text}"}
    return base


def send_webhook(url, body, timeout=10):
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError(_T("адреса webhook має починатися з http:// або https://"))
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8",
                                          "User-Agent": "EmbeddedDevToolkit"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status


def send_email(cfg, subject, text, password=None, timeout=15):
    to = [a.strip() for a in cfg["smtp_to"].replace(";", ",").split(",") if a.strip()]
    if not cfg["smtp_host"] or not to:
        raise ValueError(_T("вкажіть SMTP-сервер і отримувача"))
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["smtp_from"] or cfg["smtp_user"] or "dev-toolkit@localhost"
    msg["To"] = ", ".join(to)
    msg.set_content(text)
    ctx = ssl.create_default_context()
    if cfg["smtp_tls"] == "ssl":
        srv = smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"], timeout=timeout, context=ctx)
    else:
        srv = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=timeout)
    try:
        if cfg["smtp_tls"] == "starttls":
            srv.starttls(context=ctx)
        if cfg["smtp_user"]:
            srv.login(cfg["smtp_user"], password or "")
        srv.send_message(msg)
    finally:
        try:
            srv.quit()
        except Exception:
            pass


def _record(ok, text):
    with _lock:
        last_result.update(ok=ok, text=text, ts=time.time())


def deliver(cfg, device, kind, title, text, password=None):
    """Синхронно надіслати всіма увімкненими каналами → [(канал, ok, текст)]."""
    res = []
    if cfg["webhook_on"] and cfg["webhook_url"]:
        try:
            code = send_webhook(cfg["webhook_url"], payload(device, kind, title, text, cfg["webhook_format"]))
            res.append(("webhook", True, f"HTTP {code}"))
        except Exception as e:
            res.append(("webhook", False, f"{type(e).__name__}: {e}"))
    if cfg["email_on"]:
        try:
            pw = password if password is not None else _password()
            send_email(cfg, f"[{device}] {title}", text, pw)
            res.append(("email", True, "OK"))
        except Exception as e:
            res.append(("email", False, f"{type(e).__name__}: {e}"))
    for ch, ok, t in res:
        _record(ok, f"{ch}: {t}")
    return res


def _password():
    try:
        from . import secrets_store
        return secrets_store.get_password(SECRET)
    except Exception:
        return None


def dispatch(device, kind, title, text):
    """Подія моніторингу → фонове надсилання, якщо цей тип увімкнено."""
    cfg = config()
    if kind not in cfg["kinds"] or not ((cfg["webhook_on"] and cfg["webhook_url"]) or cfg["email_on"]):
        return False
    threading.Thread(target=deliver, args=(cfg, device, kind, title, text), daemon=True, name="notify-out").start()
    return True
