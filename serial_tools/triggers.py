"""Тригери Serial-монітора: «якщо в потоці сталося X — зробити Y».

Умови: рядок містить текст / regex, числове поле рядка (temp=21.5) порівняно зі значенням, рядок рівня ERROR/WARN,
тиша довша за N с, тип повідомлення протоколу, помилка CRC пакета.
Дії: сповіщення, звук, мітка в терміналі, надіслати команду, почати / зупинити запис, пауза термінала."""
import re
import uuid

from PyQt6.QtCore import QObject, pyqtSignal

from core.i18n import _T, _TF

COND_KINDS = [
    ("contains", _T("рядок містить текст")),
    ("regex", _T("рядок відповідає regex")),
    ("field", _T("числове поле рядка")),
    ("level", _T("рядок рівня ERROR / WARN")),
    ("silence", _T("тиша (немає даних) довше")),
    ("proto", _T("повідомлення протоколу (тип)")),
    ("crc", _T("пакет з помилкою CRC")),
]
ACTION_KINDS = [
    ("notify", _T("сповіщення")),
    ("sound", _T("звук")),
    ("marker", _T("мітка в терміналі")),
    ("send", _T("надіслати в порт")),
    ("rec_start", _T("почати запис у файл")),
    ("rec_stop", _T("зупинити запис")),
    ("pause", _T("пауза термінала")),
]
OPS = {">": lambda a, b: a > b, "<": lambda a, b: a < b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b,
       "==": lambda a, b: a == b, "!=": lambda a, b: a != b}


def new_rule(**kw):
    r = {"id": uuid.uuid4().hex[:8], "name": "", "enabled": True, "cond": "contains", "text": "", "field": "",
         "op": ">", "value": 0.0, "seconds": 5.0, "level": "err", "action": "notify", "payload": "", "hex": False,
         "cooldown": 2.0, "also": []}
    r.update(kw)
    return r


def describe_cond(r):
    c = r.get("cond")
    if c == "contains":
        return _TF("містить «{0}»", r.get("text", ""))
    if c == "regex":
        return f"regex /{r.get('text', '')}/"
    if c == "field":
        return f"{r.get('field', '?')} {r.get('op', '>')} {r.get('value', 0):g}"
    if c == "level":
        return "ERROR" if r.get("level") == "err" else "ERROR / WARN"
    if c == "silence":
        return _TF("тиша > {0:g} с", float(r.get("seconds", 5)))
    if c == "proto":
        return _TF("протокол: {0}", r.get("text") or "*")
    if c == "crc":
        return _T("помилка CRC")
    return c


def describe_action(r):
    names = dict(ACTION_KINDS)
    out = []
    for a in [r.get("action")] + list(r.get("also") or []):
        if not a:
            continue
        s = names.get(a, a)
        if a == "send":
            s += f" «{r.get('payload', '')}»" + (" (HEX)" if r.get("hex") else "")
        out.append(s)
    return " + ".join(out)


class TriggerEngine(QObject):
    """Перевіряє правила; fired(rule, context) — коли умова виконалась (з урахуванням паузи cooldown)."""
    fired = pyqtSignal(dict, str)

    def __init__(self, rules=None, parent=None):
        super().__init__(parent)
        self.counts = {}
        self.last = {}
        self._silence_armed = {}
        self.set_rules(rules or [])

    def set_rules(self, rules):
        self.rules = [dict(r) for r in rules]
        self._re = {}
        for r in self.rules:
            if r.get("cond") == "regex":
                try:
                    self._re[r["id"]] = re.compile(r.get("text") or "", re.I)
                except re.error:
                    self._re[r["id"]] = None

    def active(self):
        return [r for r in self.rules if r.get("enabled", True)]

    def _fire(self, r, ctx, now):
        if now - self.last.get(r["id"], -1e9) < float(r.get("cooldown") or 0):
            return False
        self.last[r["id"]] = now
        self.counts[r["id"]] = self.counts.get(r["id"], 0) + 1
        self.fired.emit(r, ctx)
        return True

    def on_line(self, ts, text, level=None, pairs=None):
        """text — рядок без ANSI; level — err | warn | …; pairs — [(ім'я, число)] з parse_line."""
        fired = 0
        for r in self.active():
            c = r.get("cond")
            ok = False
            if c == "contains":
                t = r.get("text") or ""
                ok = bool(t) and t.lower() in text.lower()
            elif c == "regex":
                rx = self._re.get(r["id"])
                ok = bool(rx and rx.search(text))
            elif c == "level":
                ok = level == "err" or (r.get("level") == "warn" and level == "warn")
            elif c == "field" and pairs:
                want = (r.get("field") or "").strip().lower()
                op = OPS.get(r.get("op") or ">", OPS[">"])
                for name, val in pairs:
                    if name.lower() == want:
                        try:
                            ok = op(float(val), float(r.get("value") or 0))
                        except (TypeError, ValueError):
                            ok = False
                        break
            if ok:
                fired += self._fire(r, text, ts)
        return fired

    def on_proto(self, ts, mtype, summary=""):
        for r in self.active():
            if r.get("cond") == "proto":
                want = (r.get("text") or "").strip().lower()
                if not want or want in mtype.lower():
                    self._fire(r, f"{mtype} {summary}".strip(), ts)

    def on_crc_error(self, ts, frame_hex=""):
        for r in self.active():
            if r.get("cond") == "crc":
                self._fire(r, frame_hex, ts)

    def on_data(self, ts):
        for r in self.active():
            if r.get("cond") == "silence":
                self._silence_armed[r["id"]] = True

    def tick(self, now, last_rx):
        """Раз на секунду: тиша. Спрацьовує один раз на кожен період тиші (знову — після нових даних)."""
        if last_rx is None:
            return
        for r in self.active():
            if r.get("cond") == "silence" and self._silence_armed.get(r["id"], True):
                if now - last_rx >= float(r.get("seconds") or 5):
                    self._silence_armed[r["id"]] = False
                    self.last.pop(r["id"], None)
                    self._fire(r, _TF("тиша {0:.0f} с", now - last_rx), now)


def beep():
    try:
        from PyQt6.QtWidgets import QApplication
        QApplication.beep()
    except Exception:
        pass
