"""Betaflight / INAV: опитування MSP (стан, положення, батарея, RC, мотори, GPS) і CLI-консоль
(«#» → команди → «exit»). Під час CLI опитування MSP призупинено: польотник обробляє або те, або інше."""
from core.i18n import _T  # noqa: F401  (рядки для i18n-екстрактора)
import re
import struct
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from serial_tools.protocols.fc import MspDecoder, msp_v1

PROMPT_RE = re.compile(r"(?:^|\n)# ?$")
SAFE_CLI = re.compile(r"^\s*(diff|dump|get|status|version|tasks|help|resource|serial|feature|aux|map|mixer|"
                      r"bl\s*$|timer|dma|vtx|rateprofile|profile|bind_rx|mcu_id|boxnames)\b", re.I)


def parse_diff(text):
    """`diff all` / `dump` → {рядок-ключ: рядок}: порівнюємо за змістом команди, а не за порядком."""
    out = {}
    section = ""
    for ln in text.replace("\r", "").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") and not s.startswith("# "):
            continue
        if s.startswith("# "):
            low = s[2:].lower()
            if low.startswith(("profile", "rateprofile", "master", "feature", "serial", "aux", "beeper", "map",
                               "resources", "timer", "dma", "mixer", "servo", "vtx", "led", "color", "mode_color",
                               "adjrange", "rxrange", "osd")):
                section = s[2:]
            continue
        if s.lower() in ("save", "batch start", "batch end", "defaults nosave", "board_name", "manufacturer_id"):
            continue
        if s.lower().startswith(("profile ", "rateprofile ")):
            section = s
            out[s] = s
            continue
        m = re.match(r"set\s+(\S+)\s*=\s*(.*)$", s, re.I)
        if m:
            out[f"{section}|set {m.group(1)}"] = s
            continue
        parts = s.split()
        key = " ".join(parts[:2]) if parts and parts[0].lower() in ("aux", "serial", "resource", "feature", "map",
                                                                     "beacon", "beeper", "mmix", "smix", "led",
                                                                     "timer", "dma", "vtxtable", "adjrange", "rxrange") \
            else s
        out[f"{section}|{key}"] = s
    return out


def diff_configs(a, b):
    """→ [(ключ, рядок_a|None, рядок_b|None)] для двох текстів diff/dump."""
    da, db = parse_diff(a), parse_diff(b)
    out = []
    for k in sorted(set(da) | set(db)):
        if da.get(k) != db.get(k):
            out.append((k, da.get(k), db.get(k)))
    return out


class MspSession(QObject):
    send = pyqtSignal(bytes)
    message = pyqtSignal(object)
    state_changed = pyqtSignal()
    cli_text = pyqtSignal(str)            # сирий текст консолі (для показу)
    cli_done = pyqtSignal(str, str)       # команда, повна відповідь (до запрошення «# »)
    cli_mode = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.dec = MspDecoder()
        self.in_cli = False
        self._cli_buf = ""
        self._cli_cmd = None
        self._cli_queue = []
        self._poll = QTimer(self, interval=100, timeout=self._tick)
        self.motor_test = None            # [8 значень] або None

    def start(self):
        self._poll.start()

    def stop(self):
        self._poll.stop()

    def reset(self):
        self.dec.reset()
        self.in_cli = False
        self._cli_buf = ""
        self._cli_cmd = None
        self._cli_queue = []

    @property
    def state(self):
        return self.dec.state

    def _tick(self):
        if self.in_cli:
            return
        if self.motor_test is not None:
            self.send.emit(msp_v1(214, struct.pack("<8H", *self.motor_test)))
        self.send.emit(self.dec.poll() + msp_v1(104))

    def feed(self, data, ts=None):
        if self.in_cli:
            text = data.decode("utf-8", "replace")
            self.cli_text.emit(text)
            self._cli_buf += text
            if self._cli_cmd is not None and PROMPT_RE.search(self._cli_buf.replace("\r", "")):
                body = self._cli_buf.replace("\r", "")
                # прибрати відлуння команди й завершальне запрошення
                lines = body.split("\n")
                if lines and lines[0].strip() == self._cli_cmd.strip():
                    lines = lines[1:]
                while lines and lines[-1].strip() in ("#", ""):
                    lines.pop()
                cmd, self._cli_cmd = self._cli_cmd, None
                self._cli_buf = ""
                if cmd:                       # "" — лише вхід у CLI (вітання), не відповідь на команду
                    self.cli_done.emit(cmd, "\n".join(lines).strip("\n"))
                self._next_cli()
            elif "Rebooting" in self._cli_buf or "Leaving CLI mode" in self._cli_buf:
                self._leave_cli()
            return []
        msgs = self.dec.feed(data, ts)
        for m in msgs:
            self.message.emit(m)
        if msgs:
            self.state_changed.emit()
        return msgs

    # ------------------------------ CLI ------------------------------
    def enter_cli(self):
        if self.in_cli:
            return
        self.in_cli = True
        self.motor_test = None
        self._cli_buf = ""
        self._cli_cmd = ""                    # чекаємо на перше запрошення
        self.cli_mode.emit(True)
        self.send.emit(b"#")

    def cli(self, cmd):
        """Поставити команду в чергу (відповідь — сигнал cli_done)."""
        if not self.in_cli:
            self.enter_cli()
        self._cli_queue.append(cmd)
        if self._cli_cmd is None:
            self._next_cli()

    def _next_cli(self):
        if self._cli_cmd is not None or not self._cli_queue:
            return
        cmd = self._cli_queue.pop(0)
        self._cli_cmd = cmd
        self._cli_buf = ""
        self.send.emit((cmd + "\r\n").encode())

    def exit_cli(self, save=False):
        """exit — вийти без збереження (польотник перезавантажиться); save — зберегти й перезавантажити."""
        if not self.in_cli:
            return
        self._cli_queue = []
        self._cli_cmd = None
        self.send.emit(b"save\r\n" if save else b"exit\r\n")
        QTimer.singleShot(1500, self._leave_cli)

    def _leave_cli(self):
        if self.in_cli:
            self.in_cli = False
            self._cli_cmd = None
            self._cli_queue = []
            self.cli_mode.emit(False)

    def cli_busy(self):
        return self._cli_cmd is not None or bool(self._cli_queue)

    # ------------------------------ дії ------------------------------
    def cmd(self, code, payload=b""):
        self.send.emit(msp_v1(code, payload))

    def reboot(self):
        self.cmd(68)

    def calibrate_acc(self):
        self.cmd(205)

    def calibrate_mag(self):
        self.cmd(206)

    def save_eeprom(self):
        self.cmd(250)

    def set_motors(self, values):
        """Тест моторів (MSP_SET_MOTOR). Лише без пропелерів! None — вимкнути (усі 1000)."""
        if values is None:
            self.motor_test = None
            self.send.emit(msp_v1(214, struct.pack("<8H", *([1000] * 8))))
        else:
            self.motor_test = [int(max(1000, min(2000, v))) for v in (list(values) + [1000] * 8)[:8]]

    def summary(self):
        st = self.state
        fc = st.get("fc") or {}
        out = {"connected": bool(fc) or bool(st.get("cycle")), "variant": fc.get("variant"), "version": fc.get("version"),
               "board": fc.get("board"), "name": fc.get("name"), "api": fc.get("api"), "armed": st.get("armed"),
               "mode": st.get("mode"), "cycle": st.get("cycle"), "motors": st.get("motors") or [],
               "rc": st.get("channels") or [],
               "rssi": st.get("rssi_pct"), "gps": st.get("gps") or {}, "baro": st.get("baro"), "vario": st.get("vario"),
               "imu": st.get("imu") or {}}
        att = st.get("attitude") or {}
        out.update(roll=att.get("roll"), pitch=att.get("pitch"), yaw=att.get("yaw"))
        b = st.get("battery") or {}
        out.update(vbat=b.get("voltage"), ibat=b.get("current"), mah=b.get("mah"), cells=b.get("cells"),
                   bat_pct=b.get("remaining"))
        return out


def cli_is_safe(cmd):
    """Команди лише для читання — можна виконувати без підтвердження."""
    return bool(SAFE_CLI.match(cmd or ""))


def now():
    return time.time()
