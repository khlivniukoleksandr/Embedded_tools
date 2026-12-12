"""Скрипти й автотести Serial-монітора.

Мова — по команді на рядок (# — коментар):
    send AT              надіслати текст + обраний кінець рядка (\\n, \\r, \\xNN працюють)
    sendraw AT\\r         надіслати без кінця рядка
    hex AA 55 01         надіслати байти
    expect OK            чекати рядок, що відповідає regex (за замовч. 3 с, див. timeout)
    expect 10s READY     те саме з власним таймаутом
    timeout 5            таймаут expect за замовчуванням, с
    wait 500ms | wait 2s пауза
    fail_on panic|error  будь-який такий рядок до кінця скрипту — провал
    set n 5              змінна; ${n} підставляється всюди
    check ${temp} > 20   перевірка (числа або рядки), провал — якщо хибно
    log текст            запис у журнал
    mark текст           мітка в терміналі
    dtr 1 | rts 0        лінії порту
    reset esp|arduino    перезапуск плати
    repeat 3 … end       повторити блок
    pass / fail текст    завершити з результатом
Групи з expect потрапляють у змінні: ${1}, ${2}… і іменовані (?P<temp>…) → ${temp}."""
import re
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from core.i18n import _T, _TF

DEFAULT_TIMEOUT = 3.0

EXAMPLES = [
    (_T("AT-модем: базова перевірка"), "# Перевірка модема\ntimeout 2\nsend AT\nexpect ^OK\nsend ATI\nexpect (?P<model>\\S+)\n"
                                         "log модель: ${model}\nsend AT+CSQ\nexpect \\+CSQ: (?P<rssi>\\d+)\ncheck ${rssi} > 5\n"),
    (_T("ESP32: перезапуск і завантаження"), "fail_on Guru Meditation|abort\\(\\)|Brownout\nreset esp\n"
                                            "expect 10s (?i)(ready|main_task|app_main)\nlog плата завантажилась\n"),
    (_T("Заводський тест: датчик"), "timeout 2\nrepeat 5\n  send read\n  expect temp=(?P<t>[-\\d.]+)\n"
                                   "  check ${t} > 0\n  check ${t} < 80\n  wait 200ms\nend\npass датчик у нормі\n"),
    (_T("Логін у Linux-консоль"), "send\nexpect 5s login:\nsend root\nexpect 3s (Password:|#)\n"),
]


class ScriptError(Exception):
    pass


def parse_duration(tok, default_unit="s"):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m)?", tok.strip())
    if not m:
        raise ScriptError(_TF("не тривалість: {0}", tok))
    v = float(m.group(1))
    u = m.group(2) or default_unit
    return v / 1000 if u == "ms" else v * 60 if u == "m" else v


def compile_script(text):
    """Текст → список інструкцій (op, arg, номер рядка). repeat/end розгортаються в переходи."""
    prog, stack = [], []
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        op, _, arg = line.partition(" ")
        op = op.lower()
        if op == "repeat":
            try:
                n = int(arg.strip())
            except ValueError:
                raise ScriptError(_TF("рядок {0}: repeat N — потрібне ціле число", no))
            stack.append(len(prog))
            prog.append(["repeat", n, no])
            continue
        if op == "end":
            if not stack:
                raise ScriptError(_TF("рядок {0}: end без repeat", no))
            start = stack.pop()
            prog.append(["end", start, no])
            prog[start].append(len(prog))          # куди стрибати після останньої ітерації
            continue
        if op not in ("send", "sendraw", "hex", "expect", "timeout", "wait", "delay", "fail_on", "set", "check", "log",
                      "mark", "dtr", "rts", "reset", "pass", "fail"):
            raise ScriptError(_TF("рядок {0}: невідома команда «{1}»", no, op))
        if op in ("expect", "fail_on") and arg:
            pat = arg.strip()
            if op == "expect":
                m = re.match(r"(\d+(?:\.\d+)?(?:ms|s|m))\s+(.*)", pat)
                if m:
                    pat = m.group(2)
            try:
                re.compile(pat)
            except re.error as e:
                if "${" not in pat:
                    raise ScriptError(_TF("рядок {0}: regex — {1}", no, e))
        if op in ("wait", "delay", "timeout") and arg:
            parse_duration(arg.split()[0], "ms" if op == "delay" else ("s" if op == "timeout" else "ms"))
        prog.append([op, arg, no])
    if stack:
        raise ScriptError(_T("repeat без end"))
    return prog


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def check_expr(expr):
    m = re.fullmatch(r"\s*(.+?)\s*(==|!=|>=|<=|>|<|~)\s*(.+?)\s*", expr)
    if not m:
        raise ScriptError(_TF("check: не вираз «{0}»", expr))
    a, op, b = m.groups()
    if op == "~":
        return re.search(b, a) is not None
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        a, b = na, nb
    return {"==": a == b, "!=": a != b, ">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op] \
        if not (isinstance(a, str) and op in (">", "<", ">=", "<=")) else False


class ScriptRunner(QObject):
    """Виконує скрипт крок за кроком (не блокує інтерфейс). Рядки порту подаються через feed_line()."""
    step = pyqtSignal(float, str, str)          # час, вид (send|recv|ok|fail|log|info), текст
    finished = pyqtSignal(bool, str, float)     # успіх, причина, тривалість, с

    def __init__(self, io, parent=None):
        """io — об'єкт з методами send(bytes, shown) → bool, encode(text, eol) → bytes, set_line(name, on),
        reset(style), mark(text)."""
        super().__init__(parent)
        self.io = io
        self.running = False
        self.timer = QTimer(self)
        self.timer.setInterval(10)
        self.timer.timeout.connect(self._tick)

    def start(self, text):
        self.prog = compile_script(text)
        self.vars = {}
        self.pc = 0
        self.loops = {}
        self.timeout = DEFAULT_TIMEOUT
        self.fail_on = []
        self.lines = []
        self.wait_until = None
        self.expect = None
        self.t0 = time.time()
        self.running = True
        self.step.emit(time.time(), "info", _TF("▶ старт, {0} команд", len(self.prog)))
        self.timer.start()

    def stop(self, why=None):
        if self.running:
            self._finish(False, why or _T("зупинено"))

    def feed_line(self, ts, text):
        if not self.running:
            return
        for rx in self.fail_on:
            if rx.search(text):
                self.step.emit(ts, "fail", _TF("заборонений рядок: {0}", text))
                self._finish(False, _TF("fail_on: {0}", rx.pattern))
                return
        self.lines.append((ts, text))
        if len(self.lines) > 2000:
            del self.lines[:1000]

    def _sub(self, s):
        return re.sub(r"\$\{(\w+)\}", lambda m: str(self.vars.get(m.group(1), m.group(0))), s or "")

    def _finish(self, ok, why):
        self.running = False
        self.timer.stop()
        dur = time.time() - self.t0
        self.step.emit(time.time(), "ok" if ok else "fail", ("✅ PASS" if ok else "❌ FAIL") + (f": {why}" if why else ""))
        self.finished.emit(ok, why, dur)

    def _tick(self):
        if not self.running:
            return
        now = time.time()
        if self.wait_until is not None:
            if now < self.wait_until:
                return
            self.wait_until = None
        if self.expect is not None:
            rx, deadline, pat = self.expect
            while self.lines:
                ts, text = self.lines.pop(0)
                m = rx.search(text)
                if m:
                    self.vars.update({str(i + 1): g for i, g in enumerate(m.groups()) if g is not None})
                    self.vars.update({k: v for k, v in m.groupdict().items() if v is not None})
                    self.step.emit(ts, "recv", f"✓ «{text[:200]}»")
                    self.expect = None
                    break
            else:
                if now > deadline:
                    self._finish(False, _TF("не дочекались /{0}/", pat))
                return
            if self.expect is not None:
                return
        # виконати кілька миттєвих інструкцій за тік
        for _ in range(50):
            if not self.running or self.wait_until is not None or self.expect is not None:
                return
            if self.pc >= len(self.prog):
                self._finish(True, "")
                return
            try:
                self._exec(self.prog[self.pc])
            except ScriptError as e:
                self._finish(False, str(e))
                return
            except Exception as e:      # noqa: BLE001
                self._finish(False, f"{type(e).__name__}: {e}")
                return

    def _exec(self, ins):
        op, arg, no = ins[0], ins[1], ins[2]
        self.pc += 1
        a = self._sub(arg) if isinstance(arg, str) else arg
        if op == "repeat":
            self.loops[no] = arg
            if arg <= 0:
                self.pc = ins[3] + 1 if len(ins) > 3 else self.pc
        elif op == "end":
            start = arg
            sno = self.prog[start][2]
            self.loops[sno] -= 1
            if self.loops[sno] > 0:
                self.pc = start + 1
        elif op in ("send", "sendraw", "hex"):
            data = self.io.encode(a, op)
            if not self.io.send(data, a if op != "hex" else "HEX " + data.hex(" ").upper()):
                raise ScriptError(_T("порт не відкрито"))
            self.lines.clear()            # expect дивиться лише на відповіді після відправки
            self.step.emit(time.time(), "send", f"→ {a}")
        elif op == "expect":
            m = re.match(r"(\d+(?:\.\d+)?(?:ms|s|m))\s+(.*)", a)
            to, pat = (parse_duration(m.group(1)), m.group(2)) if m else (self.timeout, a)
            try:
                rx = re.compile(pat)
            except re.error as e:
                raise ScriptError(_TF("рядок {0}: regex — {1}", no, e))
            self.expect = (rx, time.time() + to, pat)
            self.step.emit(time.time(), "info", _TF("… чекаю /{0}/ до {1:g} с", pat, to))
        elif op == "timeout":
            self.timeout = parse_duration(a.split()[0], "s")
        elif op in ("wait", "delay"):
            self.wait_until = time.time() + parse_duration(a.split()[0] if a else "100", "ms")
        elif op == "fail_on":
            self.fail_on.append(re.compile(a))
        elif op == "set":
            k, _, v = a.partition(" ")
            self.vars[k.strip()] = v.strip()
        elif op == "check":
            ok = check_expr(a)
            self.step.emit(time.time(), "ok" if ok else "fail", f"check {a}: {'✓' if ok else '✗'}")
            if not ok:
                raise ScriptError(_TF("рядок {0}: check {1}", no, a))
        elif op == "log":
            self.step.emit(time.time(), "log", a)
        elif op == "mark":
            self.io.mark(a)
        elif op in ("dtr", "rts"):
            self.io.set_line(op, a.strip() not in ("0", "off", "false"))
        elif op == "reset":
            self.io.reset(a.strip() or "esp")
            self.lines.clear()
        elif op == "pass":
            self._finish(True, a)
        elif op == "fail":
            self._finish(False, a or _T("fail"))
