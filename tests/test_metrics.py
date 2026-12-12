"""Метрики: кеші сховища, статистика по колонках = по рядках, фонове завантаження вкладки, очищення всієї бази."""
import random
import time

import pytest

from conftest import pump


def _fill(store, devices=("a", "b"), n=500, step=60, now=None):
    now = now or time.time()
    rows = []
    for d in devices:
        for i in range(n):
            ts = now - (n - i) * step
            on = (i % 97) != 5
            rows.append((ts, d, 1 if on else 0, random.uniform(5, 50) if on else None, random.uniform(40, 85),
                         random.uniform(0, 3), random.uniform(20, 95), 55.0, 0x50005 if i % 50 == 0 else 0, 0, 1500.0, 0.85))
    store.db.executemany("INSERT INTO samples (ts, device, online, ping, temp, load, mem, disk, throttled, failed, clock,"
                         " volts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    store.db.commit()
    store._load_caches()
    return now


@pytest.fixture
def store(tmp_path):
    from ssh.metrics_store import MetricsStore
    s = MetricsStore(str(tmp_path / "m.db"), retention_days=30)
    yield s
    s.close()


def test_store_caches_and_clear_all(store):
    assert store.devices() == [] and store.last_sample_ts() == 0
    now = _fill(store)
    assert store.devices() == ["a", "b"]
    assert store.count("a") == 500 and store.count() == 1000
    first, last, cnt = store.span("a")
    assert cnt == 500 and last == store.last_ts("a") and first < last
    assert store.first_ts() == pytest.approx(first)
    assert store.last_sample_ts() == pytest.approx(now - 60, abs=1)
    store.add("c", online=True, temp=40.0)
    assert "c" in store.devices() and store.count("c") == 1
    assert store.last_sample_ts() >= now - 1
    store.add_event("a", "offline", "a зник")
    assert store.size_bytes() > 0
    deleted = store.clear_all()
    assert deleted == 1002
    assert store.devices() == [] and store.count() == 0 and store.last_sample_ts() == 0
    assert store.events() == []
    assert store.query_cols("a", 0)["ts"] == []
    store.add("a", online=True, ping=3.0)          # після очищення база працює далі
    assert store.count("a") == 1


def test_stats_columns_equal_rows(store):
    from ssh import metrics_report as mr
    now = _fill(store, ("a",), n=800)
    t0 = now - 900 * 60
    by_rows = mr.compute_stats(store.query("a", t0, now), t0, now)
    by_cols = mr.compute_stats(store.query_cols("a", t0, now), t0, now)
    assert by_rows == by_cols
    assert by_cols["samples"] == 800 and by_cols["offline_episodes"] > 0 and by_cols["undervolt_pct"] > 0
    assert mr.offline_bands(store.query("a", t0, now), now) == mr.offline_bands(store.query_cols("a", t0, now), now)


def test_flag_runs_merge():
    from core.charts import flag_runs
    pts = [(0, 1), (60, 1), (120, 0), (180, 1), (240, None), (300, 4)]
    runs, has = flag_runs(pts, [("u", "#f00", 0), ("t", "#0f0", 2)])
    assert has
    assert runs[0] == [(0, 120), (180, 300)]   # 0..60..120 злиті; рядок без даних (240) пропускається
    assert runs[2] == [(300, 360)]


def test_downsample_keeps_peaks():
    from core.charts import downsample
    pts = [(i, 1.0) for i in range(10000)]
    pts[5000] = (5000, 99.0)
    out = downsample(pts, 500, "max")
    assert len(out) <= 1000 and max(v for _, v in out) == 99.0


def test_latest_job_drops_stale(qapp):
    from core.bg import LatestJob
    job = LatestJob()
    got = []
    job.run(lambda ctx: (time.sleep(0.2), "old")[1], got.append)
    job.run(lambda ctx: "new", got.append)
    job.wait(5)
    pump(0.1)
    assert got == ["new"] and not job.busy()
    errs = []
    job.run(lambda ctx: 1 / 0, got.append, on_error=errs.append)
    job.wait(5)
    pump(0.1)
    assert isinstance(errs[0], ZeroDivisionError)
    job.shutdown()


def test_panel_loads_in_background_and_clears_all(qapp, store, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    from ssh.metrics_panel import MetricsPanel
    _fill(store, ("a", "b", "c", "d", "e"), n=2000, step=30)
    sessions = tmp_path / "sessions.json"
    sessions.write_text('{"a": {"host": "1.2.3.4", "group": "lab"}}', encoding="utf-8")
    p = MetricsPanel(store, str(sessions))
    p.resize(1300, 900)
    p.show()

    def settle():
        for _ in range(100):
            pump(0.05)
            if not (p._ov_job.busy() or p._dev_job.busy()):
                return
        raise AssertionError("фонове завантаження не завершилось")
    settle()
    assert p.ov.rowCount() == 5 and "Пристроїв: 5" in p.ov_summary.text()
    # повторне оновлення бере статистику з кешу
    calls = []
    orig = store.query_cols
    monkeypatch.setattr(store, "query_cols", lambda *a, **k: calls.append(a) or orig(*a, **k))
    p.refresh_all()
    settle()
    assert calls == []
    p.select_device("b")
    settle()
    assert "2000" in p.info.text()
    assert p.ch_temp.points and len(p.ch_temp.points) <= 1400
    # очистити все
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    p.clear_all()
    settle()
    pump(0.1)
    assert store.count() == 0 and store.devices() == []
    p.tabs.setCurrentIndex(0)
    settle()
    assert p.btn_clear_all.isEnabled()
    p.shutdown()
    p.close()
