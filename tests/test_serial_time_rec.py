"""Час прийому рядків/пакетів, запис у файл з кнопки у шапці, справжній час при відтворенні запису."""
import datetime
import os
import time

from serial_tools import timefmt
from serial_tools.session_rec import ReplayWorker, SessionRecorder, read_session


def test_timefmt_modes():
    ts = datetime.datetime(2026, 12, 12, 15, 4, 5, 123456).timestamp()
    assert timefmt.fmt(ts, "time") == "15:04:05.123"
    assert timefmt.fmt(ts, "us") == "15:04:05.123456"
    assert timefmt.fmt(ts, "datetime") == "2026-12-12 15:04:05.123"
    assert timefmt.fmt(ts, "rel", t0=ts - 12.5).strip() == "+12.500"
    assert timefmt.fmt(ts, "delta", prev=ts - 0.02).strip() == "Δ+0.020"
    assert timefmt.fmt(ts, "off") == ""
    assert timefmt.smart(time.time()).count(":") == 2 and "-" not in timefmt.smart(time.time())
    old = datetime.datetime(2024, 1, 2, 3, 4, 5).timestamp()
    assert timefmt.smart(old).startswith("2024-01-02")


def test_timemap_segments():
    m = timefmt.TimeMap()
    assert m(100.0) == 100.0
    m.add(100.0, 5000.0)
    m.add(101.0, 5007.5)
    m.end(102.0)
    assert m(99.0) == 99.0 and m(100.5) == 5000.0 and m(101.2) == 5007.5 and m(103.0) == 103.0
    assert not m.active


def test_recorder_stores_absolute_start(tmp_path):
    p = tmp_path / "a.serrec"
    rec = SessionRecorder(str(p), {"port": "COM3"})
    rec.add("rx", b"x\n", 1_700_000_000.25)
    rec.add("rx", b"y\n", 1_700_000_001.0)
    rec.close()
    meta, recs = read_session(str(p))
    assert meta["t0"] == 1_700_000_000.25 and recs[1][0] == 0.75
    empty = tmp_path / "e.serrec"
    SessionRecorder(str(empty), {}).close()
    assert read_session(str(empty))[1] == []


def test_text_log_with_timestamps_replays_with_real_timing(tmp_path):
    p = tmp_path / "s.log"
    p.write_bytes(b"[2026-12-12 10:00:00.000] boot\n[2026-12-12 10:00:00.250] TX: AT\n"
                  b"[2026-12-12 10:00:01.500] ok\ncontinuation\n")
    meta, recs = read_session(str(p))
    assert meta["t0"] == datetime.datetime(2026, 12, 12, 10).timestamp()
    assert recs[0] == (0.0, 0, b"boot\n") and recs[1] == (0.25, 1, b"AT\n") and recs[2] == (1.5, 0, b"ok\n")
    assert recs[3] == (1.5, 0, b"continuation\n")
    # старий формат без дати — день береться з дати файлу, північ не ламає порядок
    q = tmp_path / "old.log"
    q.write_bytes(b"[23:59:59.900] a\n[00:00:00.100] b\n")
    _m, r = read_session(str(q))
    assert abs(r[1][0] - 0.2) < 1e-6


def _pump(app, sec, until=lambda: False):
    end = time.time() + sec
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)


def test_replay_shows_original_receive_time(qapp, tmp_path):
    """Запис зроблено «вчора» — у терміналі й таблиці пакетів має бути той час, а не час програвання."""
    from serial_tools.monitor import SerialMonitorPage
    p = tmp_path / "y.serrec"
    t0 = datetime.datetime(2025, 3, 4, 8, 30, 0).timestamp()
    rec = SessionRecorder(str(p), {"port": "/dev/ttyUSB0", "baud": 115200})
    for i in range(5):
        rec.add("rx", f"line {i}\n".encode(), t0 + i * 0.5)
    rec.close()
    pg = SerialMonitorPage()
    pg.ts_combo.setCurrentIndex(pg.ts_combo.findData("datetime"))
    pg.mode_combo.setCurrentIndex(pg.mode_combo.findData("replay"))
    pg.replay_edit.setText(str(p))
    pg.replay_speed.setCurrentIndex(pg.replay_speed.findData(0.0))
    pg.toggle_connection()
    _pump(qapp, 5, lambda: pg.worker is None and "line 4" in pg.term.toPlainText())
    _pump(qapp, 0.2)
    text = pg.term.toPlainText()
    assert "2025-03-04 08:30:00.000  line 0" in text, text
    assert "2025-03-04 08:30:02.000  line 4" in text, text
    # «між рядками» — справжні паузи запису
    pg.ts_combo.setCurrentIndex(pg.ts_combo.findData("delta"))
    assert "Δ+0.500  line 3" in pg.term.toPlainText()
    # живі дані після відтворення — знову поточний час
    now = time.time()
    pg._on_data(b"live\n", now)
    pg._flush()
    pg.ts_combo.setCurrentIndex(pg.ts_combo.findData("time"))
    assert f"{timefmt.hms(now)}  live" in pg.term.toPlainText()
    pg.shutdown()
    pg.deleteLater()


def test_record_button_toggles_files_any_time(qapp, tmp_path):
    from core.app_settings import settings
    from serial_tools.monitor import SerialMonitorPage
    settings.put(serial_rec_dir=str(tmp_path), serial_rec_fmt="serrec+log")
    pg = SerialMonitorPage()
    assert not pg.is_recording()
    pg.btn_rec.click()                                   # без підключення — теж можна
    assert pg.is_recording() and len(pg._rec_paths) == 2 and "REC" in pg.btn_rec.text()
    t = time.time()
    pg._on_data(b"temp=21.5\n", t)
    pg._on_data(b"temp=22.0\n", t + 0.3)
    pg._flush()
    pg._update_stats()
    pg.btn_rec.click()
    assert not pg.is_recording() and "REC" not in pg.btn_rec.text()
    serrec = next(x for x in pg._rec_paths if x.endswith(".serrec"))
    log = next(x for x in pg._rec_paths if x.endswith(".log"))
    assert os.path.dirname(serrec) == str(tmp_path)
    lines = open(log, encoding="utf-8").read().splitlines()
    assert lines == [f"[{timefmt.full(t)}] temp=21.5", f"[{timefmt.full(t + 0.3)}] temp=22.0"]
    meta, recs = read_session(serrec)
    assert meta["t0"] == t and recs[0][0] == 0.0 and abs(recs[1][0] - 0.3) < 1e-6
    # повторний запуск — нові файли; формат .bin
    settings.put(serial_rec_fmt="bin")
    pg.start_recording()
    pg._on_data(b"\x01\x02", time.time())
    pg._flush()
    pg.stop_recording()
    assert pg._rec_paths[0].endswith(".bin") and open(pg._rec_paths[0], "rb").read() == b"\x01\x02"
    # «💾» → усі рядки з датою й часом
    out = tmp_path / "all.log"
    pg._save_timed_log(str(out))
    assert f"[{timefmt.full(t)}] temp=21.5" in out.read_text(encoding="utf-8")
    pg.shutdown()
    pg.deleteLater()


def test_replay_worker_emits_timebase(qapp, tmp_path):
    p = tmp_path / "z.serrec"
    rec = SessionRecorder(str(p), {})
    rec.add("rx", b"a", 1000.0)
    rec.add("rx", b"b", 1000.001)
    rec.add("rx", b"c", 1003.0)
    rec.close()
    w = ReplayWorker(str(p), speed=0.0)
    tb, data = [], []
    w.timebase.connect(lambda wall, orig: tb.append(orig))
    w.data.connect(lambda d, ts: data.append(d))
    w.start()
    _pump(qapp, 5, lambda: w.isFinished())
    _pump(qapp, 0.1)
    assert data == [b"ab", b"c"] and tb == [1000.0, 1003.0]


def test_replay_coarse_clock_keeps_chunk_times(qapp, tmp_path, monkeypatch):
    """Windows: time.time() крокує по ~15 мс — порції в одному «тіку» не повинні отримати однаковий час."""
    import types
    from serial_tools import session_rec
    real_time = time.time
    fake = types.SimpleNamespace(time=lambda: int(real_time() * 64) / 64, sleep=time.sleep,
                                 strftime=time.strftime, localtime=time.localtime)
    monkeypatch.setattr(session_rec, "time", fake)
    p = tmp_path / "c.serrec"
    rec = SessionRecorder(str(p), {})
    for i in range(6):
        rec.add("rx", b"x", 500.0 + i)
    rec.close()
    w = ReplayWorker(str(p), speed=0.0)
    pairs = []
    w.timebase.connect(lambda wall, orig: pairs.append((wall, orig)))
    w.start()
    _pump(qapp, 5, lambda: w.isFinished())
    _pump(qapp, 0.1)
    m = timefmt.TimeMap()
    for wall, orig in pairs:
        m.add(wall, orig)
    assert [m(wall) for wall, _ in pairs] == [500.0 + i for i in range(6)]
