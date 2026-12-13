"""Розширений моніторинг (мережа, диск, перезавантаження, власні метрики, сервіси), сповіщення назовні,
аналітика звітів, PDF / Excel / HTML, розклад автозвітів, діалог звіту та вкладка «Моніторинг» профілю."""
import http.server
import json
import math
import os
import random
import sqlite3
import threading
import time

import pytest

DEVS = {"gw": (52, 0.2, "Lab"), "cam": (61, 2.0, "Cams"), "hot": (76, 0.0, "Lab")}


def _fill(store, days=4, step=600, extra=True):
    rnd = random.Random(1)
    now = time.time()
    n = int(days * 86400 / step)
    for dev, (tbase, offp, _g) in DEVS.items():
        down, up = 0, 50000
        for i in range(n):
            ts = now - (n - i) * step
            day = math.sin((ts % 86400) / 86400 * 2 * math.pi)
            if down:
                down -= 1
            elif rnd.random() < offp / 100:
                down = rnd.randint(1, 6)
            up += step
            if dev == "cam" and i == 3 * n // 4:
                up = 100                                   # перезавантаження посеред періоду
            if down:
                store.add(dev, online=False, ts=ts)
                continue
            vals = dict(ping=rnd.uniform(5, 30), temp=tbase + 6 * day, load=0.5, mem=40 + 25 * i / n,
                        disk=50 + 20 * i / n, throttled=0, failed=0)
            if extra:
                vals.update(uptime=up, net_rx=20000.0, net_tx=4096.0, disk_w=1024.0, jerr=1,
                            custom=json.dumps({"CO2": 400 + 50 * day}) if dev == "gw" else None)
            store.add(dev, online=True, ts=ts, **vals)
    return now


@pytest.fixture
def store(tmp_path):
    from ssh.metrics_store import MetricsStore
    s = MetricsStore(str(tmp_path / "m.db"), retention_days=30)
    yield s
    s.close()


@pytest.fixture
def sessions(tmp_path):
    p = tmp_path / "ssh_sessions.json"
    prof = {d: {"host": f"10.0.0.{i}", "username": "pi", "group": g} for i, (d, (_t, _o, g)) in enumerate(DEVS.items())}
    prof["gw"]["custom_metrics"] = [{"name": "CO2", "cmd": "cat co2", "unit": "ppm", "warn": 430, "crit": 600}]
    prof["hot"]["thresholds"] = {"temp": [85, 95]}
    p.write_text(json.dumps(prof), encoding="utf-8")
    return str(p)


def _reports(store, sessions, days=2, now=None):
    from ssh import metrics_report as mr
    now = now or time.time()
    meta = mr.read_profiles_meta(sessions)
    return mr.collect(store, [mr.ReportItem(d, now - days * 86400, now) for d in DEVS], meta)


# ------------------------------------------------------------------ збір метрик
def test_parse_extra_and_build_cmd():
    from ssh import monitor_extra as me
    prof = {"custom_metrics": [{"name": "CO2", "cmd": "echo 'co2=512.5 ppm'"}, {"name": "", "cmd": "x"}],
            "watch_services": ["nginx", "my app"], "watch_containers": ["db"]}
    cmd = me.build_cmd("echo BASE", prof, 60)
    assert cmd.startswith("echo BASE") and "/proc/net/dev" in cmd and "--since -60s" in cmd
    assert "systemctl is-active 'my app'" in cmd and "X1=" not in cmd
    r = me.parse_extra({"NET": "1000 2000", "IO": "10 20", "J": "3", "X0": "co2=512,5 ppm", "S0": "active",
                        "S1": "failed", "K0": ""}, prof)
    assert r["net"] == (1000.0, 2000.0) and r["io"] == (10.0, 20.0) and r["jerr"] == 3
    assert r["custom"] == {"CO2": 512.5}
    assert r["services"] == {"nginx": "active", "my app": "failed"} and r["containers"] == {"db": "missing"}
    assert me.parse_extra({"NET": "garbage"}, {})["net"] is None


def test_rate_tracker_rates_and_reboot():
    from ssh.monitor_extra import RateTracker
    rt = RateTracker()
    rates, rb = rt.update("a", 1000, 500, (0, 0), (0, 0))
    assert rb is None and rates["net_rx"] is None
    rates, rb = rt.update("a", 1060, 560, (6000, 600), (120, 60))
    assert rb is None and rates["net_rx"] == 100 and rates["net_tx"] == 10 and rates["disk_r"] == 2
    rates, rb = rt.update("a", 1120, 30, (10, 10), (1, 1))          # аптайм скинувся → перезавантаження
    assert rb == pytest.approx(1090) and rates["net_rx"] is None    # лічильники скинулись — без від'ємних швидкостей
    rt2 = RateTracker()
    rt2.seed("b", 1000, 900)                                         # з бази, програма була закрита
    _r, rb = rt2.update("b", 5000, 60, None, None)
    assert rb == pytest.approx(4940)


def test_custom_alerts_and_thresholds():
    from ssh import monitor_extra as me
    prof = {"custom_metrics": [{"name": "CO2", "cmd": "x", "unit": "ppm", "warn": 800, "crit": 1200}],
            "thresholds": {"temp": [60, 70], "bogus": [1, 2]}}
    al = me.custom_alerts("dev", prof, {"CO2": 1300})
    assert al["x:CO2"][0] is True and "1300" in al["x:CO2"][1]
    assert me.custom_alerts("dev", prof, {"CO2": 900})["x:CO2"][0] is False
    th = me.thresholds_for(prof)
    assert th["temp"] == (60.0, 70.0) and "bogus" not in th and th["mem"] == (80.0, 90.0)


def test_store_migrates_old_schema(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE samples (ts REAL NOT NULL, device TEXT NOT NULL, online INTEGER NOT NULL, ping REAL,"
                " temp REAL, load REAL, mem REAL, disk REAL, throttled INTEGER, failed INTEGER, clock REAL, volts REAL)")
    con.execute("INSERT INTO samples (ts, device, online, temp) VALUES (?, 'x', 1, 50)", (time.time() - 10,))
    con.commit()
    con.close()
    from ssh.metrics_store import MetricsStore
    s = MetricsStore(str(db), retention_days=30)
    try:
        s.add("x", online=True, uptime=123.0, net_rx=5.0, jerr=2, custom='{"a":1}')
        rows = s.query("x", 0)
        assert len(rows) == 2 and rows[0]["temp"] == 50 and rows[0]["uptime"] is None
        assert rows[1]["uptime"] == 123.0 and rows[1]["jerr"] == 2 and s.latest("x", "uptime")[1] == 123.0
    finally:
        s.close()


# ------------------------------------------------------------------ сповіщення назовні
class _Hook(http.server.BaseHTTPRequestHandler):
    got = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        _Hook.got.append(json.loads(self.rfile.read(n).decode("utf-8")))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


def test_webhook_delivery_and_formats(monkeypatch):
    from ssh import notify_out
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/hook"
        cfg = dict(notify_out.config(), webhook_on=True, webhook_url=url, webhook_format="json", email_on=False)
        res = notify_out.deliver(cfg, "gw", "offline", "Зник", "gw зник з мережі")
        assert res == [("webhook", True, "HTTP 204")]
        assert _Hook.got[-1]["device"] == "gw" and _Hook.got[-1]["kind"] == "offline"
        assert notify_out.last_result["ok"] is True
        assert notify_out.payload("d", "alert", "T", "x", "content") == {"content": "**T**\nx"}
        assert notify_out.payload("d", "alert", "T", "x", "text")["text"].startswith("*T*")
        bad = notify_out.deliver(dict(cfg, webhook_url="ftp://x"), "gw", "alert", "t", "x")
        assert bad[0][1] is False
        # dispatch: лише увімкнені типи подій
        from core.app_settings import settings
        for k, v in dict(notify_webhook_on=True, notify_webhook_url=url, notify_out_kinds=["reboot"]).items():
            monkeypatch.setitem(settings.data, k, v)
        assert notify_out.dispatch("gw", "offline", "t", "x") is False
        n = len(_Hook.got)
        assert notify_out.dispatch("gw", "reboot", "t", "x") is True
        for _ in range(100):
            if len(_Hook.got) > n:
                break
            time.sleep(0.05)
        assert _Hook.got[-1]["kind"] == "reboot"
    finally:
        srv.shutdown()


# ------------------------------------------------------------------ аналітика
def test_analysis_score_forecast_reboots(store, sessions):
    now = _fill(store)
    reps = {r.device: r for r in _reports(store, sessions, now=now)}
    for r in reps.values():
        a = r.analysis
        assert 0 <= a["score"] <= 100 and a["grade"] and a["summary"]
        assert r.prev is not None and r.prev["samples"]                    # є попередній період для ▲▼
        assert len(a["daily"]) >= 2 and len(a["heat_temp"]["rows"][0]) == 24
    assert reps["cam"].analysis["reboots"] == 1                            # з аптайму, без події
    assert any(i["kind"] == "reboot" for i in reps["cam"].analysis["incidents"])
    fc = reps["gw"].analysis["forecast"]
    assert "disk" in fc and fc["disk"]["slope"] > 0 and fc["disk"]["days_crit"] is not None
    # власні метрики й пороги профілю
    st = reps["gw"].stats
    assert st["custom"]["CO2"]["unit"] == "ppm" and st["custom"]["CO2"]["max"] > 430
    assert any("CO2" in x for x in st["reasons"])
    assert st["net_rx"]["avg"] == pytest.approx(20000 / 1024)             # Б/с → КБ/с
    hot = reps["hot"].stats
    assert hot["th"]["temp"] == (85.0, 95.0) and not any("Температура" in x for x in hot["reasons"])
    # оцінка не суперечить вердикту
    for r in reps.values():
        if r.stats["verdict"] == "bad":
            assert r.analysis["score"] <= 69
    from ssh import report_analysis as ra
    fl = ra.fleet(list(reps.values()))
    assert fl["devices"] == 3 and fl["reboots"] >= 1 and fl["summary"] and fl["prev"]


def test_level_uses_device_thresholds():
    from ssh import metrics_report as mr
    assert mr.level("temp", 75) == "warn"
    assert mr.level("temp", 75, {"temp": (80, 90)}) == "ok"
    assert mr.level("temp", 91, {"temp": (80, 90)}) == "bad"
    assert mr.level("net_rx", 1e6) is None


def test_exports_pdf_xlsx_html(qapp, store, sessions, tmp_path):
    from ssh import metrics_report as mr
    now = _fill(store)
    reps = _reports(store, sessions, now=now)
    pdf = mr.export_pdf(reps, str(tmp_path / "r.pdf"))
    data = open(pdf, "rb").read()
    assert data.startswith(b"%PDF") and data.count(b"/Type /Page") - data.count(b"/Type /Pages") >= 4
    xlsx = mr.export_xlsx(reps, str(tmp_path / "r.xlsx"), {"raw": True})
    import openpyxl
    wb = openpyxl.load_workbook(xlsx)
    assert wb.sheetnames[:3] == ["Дашборд", "Календар", "Зведення"] and "gw" in wb.sheetnames
    dash = wb["Дашборд"]
    assert dash.cell(row=11, column=1).value in DEVS and isinstance(dash.cell(row=11, column=2).value, int)
    html = mr.export_html(reps, str(tmp_path / "r.html"))
    text = open(html, encoding="utf-8").read()
    assert text.startswith("<!DOCTYPE html>") and "http" not in text.split("<script>")[1][:200]
    payload = json.loads(text.split('id="data">')[1].split("</script>")[0])
    assert len(payload["devices"]) == 3 and any(c["key"] == "c:CO2" for c in payload["devices"][0]["charts"])
    # без даних і з порожнім списком — теж не падає
    empty = mr.collect(store, [mr.ReportItem("nobody", now - 3600, now)], {})
    mr.export_pdf(empty, str(tmp_path / "e.pdf"))
    mr.export_html(empty, str(tmp_path / "e.html"))
    mr.export_xlsx(empty, str(tmp_path / "e.xlsx"))


def test_old_rows_without_extra_columns(qapp, store, sessions, tmp_path):
    from ssh import metrics_report as mr
    now = _fill(store, extra=False)
    reps = _reports(store, sessions, now=now)
    assert all(r.stats["custom"] == {} and r.stats["net_rx"] is None for r in reps)
    mr.export_pdf(reps, str(tmp_path / "o.pdf"))


# ------------------------------------------------------------------ розклад
def test_schedule_due_and_next_run():
    from ssh import report_scheduler as sc
    t = time.mktime((2026, 12, 14, 9, 30, 0, 0, 0, -1))          # понеділок 09:30
    cfg = dict(sc.DEFAULT, enabled=True, freq="weekly", weekday=0, time="08:00", last_run=0)
    assert sc.due(cfg, t)
    cfg["last_run"] = t
    assert not sc.due(cfg, t + 60)
    nr = sc.next_run(cfg, t)
    assert time.localtime(nr).tm_wday == 0 and nr - t == pytest.approx(7 * 86400 - 5400, abs=3700)
    d = dict(cfg, freq="daily", last_run=t)
    assert time.localtime(sc.next_run(d, t)).tm_mday == 15
    m = dict(cfg, freq="monthly", day=3, last_run=t)
    assert time.localtime(sc.next_run(m, t))[:3] == (2027, 1, 3)
    assert not sc.due(dict(cfg, enabled=False, last_run=0), t)
    assert "08:00" in sc.describe(cfg)


def test_scheduler_runs_report(qapp, store, sessions, tmp_path, monkeypatch):
    from core.app_settings import settings
    from ssh import report_scheduler as sc
    now = _fill(store, days=2)
    cfg = dict(sc.DEFAULT, enabled=True, freq="daily", time="00:00", period=86400, formats=["html"],
               folder=str(tmp_path / "auto"), last_run=0, devices=["gw"])
    monkeypatch.setitem(settings.data, sc.KEY, cfg)
    s = sc.ReportScheduler(store, sessions)
    got = []
    s.message.connect(lambda *a: got.append(a))
    assert s.check(now) is True
    s._thread.wait(60000)
    qapp.processEvents()
    assert os.listdir(tmp_path / "auto") and got and got[0][2] == "info"
    assert s.check(now) is False                                  # слот уже відпрацьовано
    s.stop()


# ------------------------------------------------------------------ UI
def test_export_dialog_cards_and_items(qapp, store, sessions, monkeypatch):
    from ssh.metrics_export import MetricsExportDialog, PRESETS
    _fill(store, days=2)
    d = MetricsExportDialog(store, sessions, preselect=["gw"])
    try:
        assert [c.name for c in d.cards] == ["cam", "gw", "hot"] and d.selected() == ["gw"]
        d.set_span(86400)
        d._load_stats()
        d._job.wait(20000)
        for _ in range(50):
            qapp.processEvents()
            if all(c.stats is not None for c in d.cards):
                break
            time.sleep(0.02)
        assert all(c.stats and c.stats["score"] is not None for c in d.cards)
        d.search.setText("10.0.0.2")                               # пошук за хостом
        assert [c.name for c in d.cards if not c.filtered] == ["hot"]
        d.search.setText("")
        d._quick("all")
        assert d.selected() == ["cam", "gw", "hot"]
        d._quick("none")
        d._quick("bad")
        assert set(d.selected()) == {c.name for c in d.cards if c.verdict in ("warn", "bad")}
        d._quick("all")
        it = d.items()
        assert len(it) == 3 and all(abs((i.t1 - i.t0) - 86400) < 5 for i in it)
        d.chk_each.setChecked(True)
        d.cards[0].e0.setDateTime(d.cards[0].e0.dateTime().addSecs(3600))
        it = {i.device: i for i in d.items()}
        assert abs((it["cam"].t1 - it["cam"].t0) - 82800) < 5 and abs((it["gw"].t1 - it["gw"].t0) - 86400) < 5
        for k, t in d.tiles.items():
            t.set_on(k == "html")
        assert d.formats() == ["html"] and d.btn_go.isEnabled()
        assert d._preset_span() == 86400 and PRESETS[d.preset_btns.checkedId()][1] == 86400
    finally:
        d.done(0)


def test_profile_editor_monitoring_fields(qapp):
    from ssh.profile_editor import ProfileEditorDialog
    prof = {"host": "h", "username": "u", "thresholds": {"temp": [60, 75]},
            "custom_metrics": [{"name": "CO2", "cmd": "cat x", "unit": "ppm", "warn": 800.0, "crit": None}],
            "watch_services": ["nginx"], "watch_containers": ["db", "mqtt"]}
    d = ProfileEditorDialog(None, "p", prof)
    try:
        out = d.result_profile()
        assert out["thresholds"] == {"temp": [60.0, 75.0]}
        assert out["custom_metrics"] == [{"name": "CO2", "cmd": "cat x", "unit": "ppm", "warn": 800.0, "crit": None}]
        assert out["watch_services"] == ["nginx"] and out["watch_containers"] == ["db", "mqtt"]
        d.th_in["mem"][1].setText("95,5")
        d.svc_in.setText("a; b ,c")
        d._add_metric_row({})                                        # порожній рядок не зберігається
        out = d.result_profile()
        assert out["thresholds"]["mem"] == [None, 95.5] and out["watch_services"] == ["a", "b", "c"]
        assert len(out["custom_metrics"]) == 1
    finally:
        d.done(0)


def test_notify_dialog_saves(qapp, monkeypatch):
    from core.app_settings import settings
    from ssh.notify_dialog import NotifyOutDialog
    monkeypatch.setattr(settings, "put", lambda **kw: settings.data.update(kw))
    for k in ("notify_webhook_on", "notify_webhook_url", "notify_out_kinds"):
        monkeypatch.setitem(settings.data, k, settings.data.get(k))
    d = NotifyOutDialog()
    d.wh_on.setChecked(True)
    d.wh_url.setText("https://ntfy.sh/test")
    d.kinds["online"].setChecked(True)
    d._save()
    assert settings.data["notify_webhook_url"] == "https://ntfy.sh/test" and "online" in settings.data["notify_out_kinds"]
