"""Serial-монітор: швидкий шлях даних (нарізка пакетів, модель таблиці), статистика, рядок стану,
перехід до помилок, мітки, перемальовка лише при зміні «своїх» налаштувань."""
import time

from conftest import pump


def test_frame_splitter_by_delimiter_and_gap():
    from serial_tools.monitor import FrameSplitter
    fs = FrameSplitter()
    fs.delim = b"\n"
    out = fs.feed(b"ab\ncd", 1.0) + fs.feed(b"e\nf", 1.1)
    assert [f for _, f in out] == [b"ab\n", b"cde\n"]
    fs2 = FrameSplitter()
    fs2.gap = 0.02
    assert fs2.feed(b"\x01\x02", 1.0) == []
    out = fs2.feed(b"\x03", 1.005) + fs2.feed(b"\x04", 1.5)        # пауза 0.5 с → межа пакета
    assert out == [(1.0, b"\x01\x02\x03")]
    assert fs2.idle(3.0) == (1.5, b"\x04")


def test_hex_rows_chunks():
    from serial_tools.monitor import HexRows
    h = HexRows(gap=1)
    rows = h.feed(bytes(range(40)), 1.0)
    assert len(rows) == 2 and rows[0][1].startswith("00 01 02") and h.tail()[1].startswith("20 21")


def test_stream_stats():
    from serial_tools.stats import StreamStats
    s = StreamStats()
    t = time.time() - 10
    s.on_connected()
    for i in range(50):
        s.on_rx(b"temp=1\n", t + i * 0.1)
    s.on_line(6, t, "err")
    s.on_line(6, t, "rx")
    s.on_tx(5, t)
    s.on_frame(True)
    s.on_frame(False)
    snap = s.snapshot()
    assert snap["rx"] == 350 and snap["tx"] == 5 and snap["chunks"] == 50
    assert snap["levels"] == {"err": 1, "rx": 1} and snap["crc_ok"] == 1 and snap["crc_bad"] == 1
    assert sum(snap["gaps"]) == 49 and snap["peak"] > 0 and snap["text_pct"] == 100.0
    assert snap["connected_for"] is not None
    assert len(s.series(1, span=60)) == 60


def test_packet_model_ring_and_crc(qapp):
    from serial_tools.packet_model import PacketModel
    m = PacketModel(cap=100)
    m.checker = lambda fr: (fr[-1] == 0, "ok" if fr[-1] == 0 else "bad")
    for i in range(250):
        m.add(i * 0.01, bytes([0xAA, i & 0xFF, i % 2]))
    assert m.commit() == 100 and m.rowCount() == 100 and m.n == 250
    assert m.crc_ok == 125 and m.crc_bad == 125
    assert m.data(m.index(0, 0)) == "151" and m.data(m.index(99, 4)).startswith("AA F9")
    m.checker = None
    m.recheck()
    assert m.crc_ok == m.crc_bad == 0 and m.data(m.index(0, 6)) == ""
    m.clear()
    assert m.rowCount() == 0


def test_monitor_stats_jump_marker_and_settings(qapp):
    from core.app_settings import settings
    from serial_tools.monitor import SerialMonitorPage
    p = SerialMonitorPage()
    p.resize(1300, 800)
    p.show()
    ts = time.time()
    data = b"".join((b"E (1) app: failed %d\n" % i) if i % 5 == 0 else (b"I (1) app: ok %d\n" % i) for i in range(30))
    p._on_data(data, ts)
    p._flush()
    p._update_stats()
    assert p.stats.lines == 30 and "⛔ 6" in p.sb_err.text()
    # перехід до помилки
    cur = p.term.textCursor()
    cur.movePosition(cur.MoveOperation.Start)
    p.term.setTextCursor(cur)
    assert p.jump_to("err")
    assert "failed 5" in p.term.textCursor().block().text()
    assert p.jump_to("err") and "failed 10" in p.term.textCursor().block().text()
    assert p.jump_to("err", backward=True) and "failed 5" in p.term.textCursor().block().text()
    # мітка
    p.add_marker()
    p._flush()
    assert "Мітка 1" in p.term.toPlainText()
    # стороннє налаштування не перемальовує термінал, тема — так
    calls = []
    orig = p._rerender
    p._rerender = lambda: calls.append(1) or orig()
    settings.update(metrics_retention_days=int(settings.get("metrics_retention_days") or 30) % 90 + 7)
    assert calls == []
    old = settings.get("theme")
    settings.update(theme="light" if old != "light" else "dark")
    assert calls == [1]
    settings.update(theme=old)
    # вкладка статистики
    p.tabs.setCurrentWidget(p.stats_view)
    p._update_stats()
    assert p.stats_view.tiles["lines"].value.text() == "30"      # мітка — службовий рядок, не дані
    assert "RX" in p.stats_view.report()
    p.shutdown()
    p.close()
    pump(0.05)
