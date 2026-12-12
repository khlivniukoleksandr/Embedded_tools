"""Serial-монітор: копіювання байтів, відправка (+CRC, попередній перегляд, макрос), тригери, скрипти,
кілька портів, шкала часу."""
import time

import pytest
from PyQt6.QtCore import QObject, pyqtSignal

from serial_tools import bytefmt
from serial_tools.scripts import ScriptError, ScriptRunner, check_expr, compile_script
from serial_tools.triggers import TriggerEngine, new_rule


def _pump(app, sec, until=lambda: False):
    end = time.time() + sec
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.005)


class FakeWorker(QObject):
    data = pyqtSignal(bytes, float)
    error = pyqtSignal(str)
    closed = pyqtSignal(str)

    def __init__(self, port="/dev/ttyFAKE0"):
        super().__init__()
        self.ser = True
        self.port = port
        self.params = {"baud": 115200}
        self.written = []

    def write(self, d):
        self.written.append(bytes(d))

    def stop(self):
        self.closed.emit("")

    def describe(self):
        return self.port


def test_bytefmt_formats_roundtrip():
    from core.ui import escape_text_to_bytes, parse_hex_bytes
    d = bytes([0xAA, 0x55, 0x01, 0x0A, 0x5C, 0x41])
    assert bytefmt.fmt(d, "hex") == "AA 55 01 0A 5C 41"
    assert bytefmt.fmt(d, "hex0") == "AA55010A5C41"
    assert parse_hex_bytes(bytefmt.fmt(d, "hex0x")) == d
    assert eval(bytefmt.fmt(d, "py")) == d
    assert escape_text_to_bytes(bytefmt.fmt(d, "esc")) == d
    c = bytefmt.fmt([d, b"\x01"], "c")
    assert "const uint8_t data0[6]" in c and "0xAA, 0x55" in c and "data1[1]" in c
    assert bytefmt.fmt(d, "b64") == "qlUBClxB"
    assert bytefmt.fmt(b"\x05", "bin") == "00000101"


@pytest.fixture
def page(qapp):
    from serial_tools.monitor import SerialMonitorPage
    pg = SerialMonitorPage()
    pg.worker = FakeWorker()
    yield pg
    pg.worker = None
    pg.shutdown()
    pg.deleteLater()


def test_send_bar_crc_preview_and_macro(page, monkeypatch):
    page.send_mode.setCurrentIndex(page.send_mode.findData("hex"))
    page.send_crc.setCurrentIndex(page.send_crc.findData("crc|CRC-16/MODBUS"))
    page.send_crc_order.setCurrentIndex(0)
    page.send_edit.setText("01 03 00 00 00 0A")
    assert "8 байт" in page.send_preview.text() and "C5 CD" in page.send_preview.text()
    page.send_current()
    assert page.worker.written[-1] == bytes.fromhex("01030000000AC5CD")
    page.send_crc.setCurrentIndex(0)
    page.send_edit.setText("zz")
    assert "⚠" in page.send_preview.text()
    # зберегти як макрос
    from PyQt6.QtWidgets import QInputDialog
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("ping", True)))
    page.send_mode.setCurrentIndex(page.send_mode.findData("text"))
    page.send_edit.setText("PING")
    page._save_as_macro()
    from core.app_settings import settings
    assert settings.get("serial_macros")[-1] == {"name": "ping", "data": "PING", "hex": False}
    page.put_to_input(b"\x01\x02")
    assert page.send_edit.text() == "01 02" and page.send_mode.currentData() == "hex"


def test_packets_copy_and_resend(page):
    from core.ui import copy_text  # noqa: F401  (буфер обміну в offscreen працює)
    from PyQt6.QtWidgets import QApplication
    t = time.time()
    page.gap_spin.setValue(5)
    page._add_packet(t, b"\xAA\x01\x02")
    page._add_packet(t + 0.1, b"\xAA\x03")
    page._commit_packets()
    page.pk_table.selectAll()
    assert page.selected_packets() == [b"\xAA\x01\x02", b"\xAA\x03"]
    from PyQt6.QtWidgets import QMenu
    m = QMenu()
    bytefmt.fill_menu(m, page.selected_packets(), send=lambda f: page._send_bytes(f))
    acts = {a.text(): a for a in m.actions()}
    acts["📋 Копіювати HEX"].trigger()
    assert QApplication.clipboard().text() == "AA 01 02\nAA 03"
    acts["📤 Надіслати знову в порт"].trigger()
    assert page.worker.written[-2:] == [b"\xAA\x01\x02", b"\xAA\x03"]


def test_trigger_engine_conditions():
    eng = TriggerEngine([new_rule(id="a", cond="contains", text="panic", cooldown=0),
                         new_rule(id="b", cond="field", field="temp", op=">", value=50, cooldown=10),
                         new_rule(id="c", cond="silence", seconds=2),
                         new_rule(id="d", cond="regex", text=r"rst:0x\d", cooldown=0),
                         new_rule(id="e", cond="level", level="warn", cooldown=0),
                         new_rule(id="f", cond="proto", text="HEARTBEAT", cooldown=0),
                         new_rule(id="g", cond="crc", cooldown=0, enabled=False)])
    got = []
    eng.fired.connect(lambda r, ctx: got.append(r["id"]))
    eng.on_line(1.0, "Kernel PANIC here")
    eng.on_line(2.0, "temp=55.5", None, [("temp", 55.5)])
    eng.on_line(3.0, "temp=60", None, [("temp", 60)])          # cooldown 10 с
    eng.on_line(4.0, "ets rst:0x1 boot")
    eng.on_line(5.0, "W (1) x", "warn")
    eng.on_proto(6.0, "HEARTBEAT", "")
    eng.on_crc_error(7.0)                                       # вимкнене правило
    eng.on_data(10.0)
    eng.tick(11.0, 10.0)
    eng.tick(13.0, 10.0)
    eng.tick(20.0, 10.0)                                        # тиша — лише раз на період
    assert got == ["a", "b", "d", "e", "f", "c"]
    assert eng.counts["b"] == 1


def test_triggers_in_monitor_actions(page, qapp):
    notes = []
    page.notify.connect(lambda t, x, k: notes.append(t))
    page.trig_panel.add_rule(name="Boot", cond="contains", text="READY", action="send", payload="hello",
                             also=["notify", "marker"], cooldown=0)
    assert "(1)" in page.tabs.tabText(page.tabs.indexOf(page.trig_panel))
    page._on_data(b"device READY\n", time.time())
    page._flush()
    page._flush()
    assert page.worker.written and page.worker.written[-1].startswith(b"hello")
    assert notes == ["⚡ Boot"]
    assert "⚡ Boot" in page.term.toPlainText()
    assert page.trig_panel.log.count() == 1


def test_script_compile_errors_and_check():
    assert len(compile_script("send AT\nexpect OK\nrepeat 2\n wait 10ms\nend")) == 5
    for bad in ("foo", "repeat x", "end", "repeat 2\nsend a", "expect ([", "wait abc"):
        with pytest.raises(ScriptError):
            compile_script(bad)
    assert check_expr("21.5 > 20") and not check_expr("5 == 6") and check_expr("abc ~ b") and check_expr("x != y")


class _IO:
    def __init__(self):
        self.sent, self.marks, self.lines = [], [], []
        self.on_send = None

    def send(self, data, shown=None):
        self.sent.append(data)
        if self.on_send:
            self.on_send(data)
        return True

    def encode(self, text, op):
        from core.ui import escape_text_to_bytes, parse_hex_bytes
        return parse_hex_bytes(text) if op == "hex" else escape_text_to_bytes(text) + (b"\n" if op == "send" else b"")

    def set_line(self, name, on):
        self.lines.append((name, on))

    def reset(self, style):
        self.lines.append(("reset", style))

    def mark(self, t):
        self.marks.append(t)


def test_script_runner_pass_fail(qapp):
    io = _IO()
    r = ScriptRunner(io)
    res = []
    r.finished.connect(lambda ok, why, d: res.append((ok, why)))
    # «пристрій» відповідає на кожну команду
    io.on_send = lambda d: qapp_call(lambda: r.feed_line(time.time(), "temp=%d OK" % (20 + len(io.sent))))
    r.start("timeout 1\nrepeat 3\n send read\n expect temp=(?P<t>\\d+)\n check ${t} > 20\nend\nhex AA 55\ndtr 1\nmark done\n"
            "log t=${t}\nset x 7\ncheck ${x} == 7\n")
    _pump(qapp, 5, lambda: bool(res))
    assert res == [(True, "")] and io.sent[:3] == [b"read\n"] * 3 and io.sent[3] == b"\xAA\x55"
    assert ("dtr", True) in io.lines and io.marks == ["done"]
    # провал: таймаут expect
    res.clear()
    io.on_send = None
    r.start("send x\nexpect 200ms NEVER\n")
    _pump(qapp, 3, lambda: bool(res))
    assert res and not res[0][0] and "NEVER" in res[0][1]
    # провал: fail_on
    res.clear()
    r.start("fail_on Guru\nwait 2s\n")
    _pump(qapp, 0.1)
    r.feed_line(time.time(), "Guru Meditation Error")
    _pump(qapp, 1, lambda: bool(res))
    assert res and not res[0][0]


_queued = []


def qapp_call(fn):
    from PyQt6.QtCore import QTimer
    QTimer.singleShot(5, fn)


def test_script_panel_runs_on_monitor(page, qapp):
    sp = page.script_panel
    sp.new("t", "send AT\nexpect OK\n")
    page.worker.write = lambda d: (page.worker.written.append(d), qapp_call(
        lambda: (page._on_data(b"OK\r\n", time.time()), page._flush())))
    sp.run()
    _pump(qapp, 3, lambda: not sp.runner.running)
    assert "PASS" in sp.summary.text(), sp.summary.text()


def test_multiport_merged_view(qapp, tmp_path):
    from serial_tools.multiport import MultiPortPanel
    sent_main = []
    mp = MultiPortPanel(send_main=lambda d: sent_main.append(d) or True)
    w1, w2 = FakeWorker("/dev/ttyA"), FakeWorker("/dev/ttyB")
    assert mp.add_port("/dev/ttyA", 115200, "GPS", worker=w1) == "GPS"
    assert mp.add_port("/dev/ttyB", 9600, None, worker=w2) == "ttyB"
    mp.set_main("ttyUSB0")
    t = time.time()
    w2.data.emit(b"pong\n", t + 0.2)
    w1.data.emit(b"$GPGGA,1\r\n$GP", t)
    mp.feed_main(t + 0.1, "main line")
    mp._flush()
    txt = mp.view.toPlainText().splitlines()
    data_lines = [x for x in txt if "│" in x and "──" not in x]
    assert ["GPS" in data_lines[0], "ttyUSB0" in data_lines[1], "ttyB" in data_lines[2]] == [True, True, True]
    mp.target.setCurrentIndex(mp.target.findData("GPS"))
    mp.edit.setText("hi")
    mp.send_current()
    assert w1.written[-1].startswith(b"hi")
    assert mp.send_to(mp.MAIN, b"x") and sent_main == [b"x"]
    # незавершений хвіст — після паузи
    for e in mp.ports.values():
        e["split"].ts = time.time() - 1
    mp._flush()
    assert any(x.endswith("$GP") for x in mp.view.toPlainText().splitlines())
    out = tmp_path / "m.log"
    mp.save(str(out))
    assert "[GPS] $GPGGA,1" in out.read_text(encoding="utf-8")
    mp.remove_port("GPS")
    assert "GPS" not in mp.ports
    mp.shutdown()


def test_timeline_rebuild_and_jump(page, qapp):
    t = time.time() - 50
    for i in range(50):
        page._on_data((f"E (1) boom {i}\n" if i == 30 else f"line {i}\n").encode(), t + i)
    page.add_marker()
    page._flush()
    page.timeline.resize(600, 30)
    page.timeline.rebuild()
    assert len(page.timeline.ts) >= 50
    states = {s for _t, s in page.timeline.events}
    assert {2, 3} <= states
    page.timeline.grab()
    # клік на 60 % шкали → рядок близько line 30
    n = page.timeline.block_at(4 + 0.6 * (page.timeline.width() - 8))
    page.timeline._jump(4 + 0.6 * (page.timeline.width() - 8))
    assert "boom 30" in page.term.document().findBlockByNumber(n).text() or \
        "line 29" in page.term.document().findBlockByNumber(n).text() or "line 31" in page.term.document().findBlockByNumber(n).text()
    assert not page.chk_autoscroll.isChecked()
