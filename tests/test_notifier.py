"""Сповіщення: групування сплесків, вибір способу показу, тости з автозникненням; збір метрик на вимогу."""
import time

import pytest


def _pump(app, sec, until=None):
    """Крутити цикл подій sec секунд; з until — до виконання умови (на повільних CI-раннерах таймери запізнюються)."""
    t0 = time.time()
    while time.time() - t0 < sec:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.02)
    return until() if until is not None else True


def test_summarize_groups_bursts():
    from core.notifier import summarize
    one = [("Пристрій зник", "a зник", "offline")]
    assert summarize(one) == one[0]
    t, x, k = summarize([("Пристрій зник", f"dev{i} зник", "offline") for i in range(8)])
    assert t == "Пристрій зник · 8" and k == "offline"
    assert "…" in x and "dev7" in x and "dev0" not in x        # лише останні 5 + «і ще 3»
    t, x, k = summarize([("A", "1", "online"), ("B", "2", "warn")])
    assert "A: 1" in x and k == "warning"


@pytest.fixture
def notifier(qapp, monkeypatch):
    from PyQt6.QtWidgets import QWidget
    from core import notifier as nm
    from core.app_settings import settings
    monkeypatch.setattr(nm.sys, "platform", "test")         # без справжнього D-Bus у тестах
    monkeypatch.setattr(nm.QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    monkeypatch.setattr(nm.Toast, "underMouse", lambda self: False)   # офскрін-курсор «висить» над тостом
    saved = {k: settings.get(k) for k in ("notify_mode", "notify_timeout", "notify_group")}
    w = QWidget()
    w.resize(800, 600)
    w.show()
    n = nm.Notifier(w)
    yield n, settings
    settings.data.update(saved)
    n.shutdown()
    w.close()


def test_burst_becomes_one_toast_and_expires(qapp, notifier):
    n, settings = notifier
    settings.data.update(notify_mode="app", notify_timeout=1, notify_group=True)
    for i in range(6):
        n.show_message("Пристрій зник", f"dev{i}", "offline")
    _pump(qapp, 1.4)                         # вікно групування
    toasts = n.toasts.toasts()
    assert len(toasts) == 1 and len(n.history) == 6
    assert _pump(qapp, 8, until=lambda: not n.toasts.toasts())     # таймаут 1 с + анімація


def test_off_mode_and_clear_all(qapp, notifier):
    n, settings = notifier
    settings.data.update(notify_mode="off", notify_group=False)
    n.show_message("x", "y", "info")
    assert not n.toasts.toasts() and n.history
    settings.data.update(notify_mode="app", notify_timeout=0)
    for i in range(6):
        n.show_message(f"t{i}", "y", "err")
    _pump(qapp, 0.3)
    live = [t for t in n.toasts.toasts() if not t._closing]
    assert len(live) <= 4                    # не більше MAX_TOASTS
    n.clear_all()
    _pump(qapp, 0.5)
    assert not n.toasts.toasts()


def test_dbus_channel_replaces_and_closes(qapp, notifier):
    n, settings = notifier
    settings.data.update(notify_mode="system", notify_timeout=1, notify_group=False)

    class FakeBus:
        def __init__(self):
            self.sent, self.closed, self.next = [], [], 10

        def notify(self, title, text, kind, replaces=0, ms=0, transient=True):
            self.sent.append((title, replaces, ms, transient))
            if replaces:
                return replaces
            self.next += 1
            return self.next

        def close(self, nid):
            self.closed.append(nid)

    n.dbus = FakeBus()
    n.show_message("A", "1", "offline")
    n.show_message("B", "2", "offline")          # той самий канал → заміна, а не нове
    n.show_message("C", "3", "online")
    assert [s[1] for s in n.dbus.sent] == [0, 11, 0]
    _pump(qapp, 1.3)
    assert sorted(n.dbus.closed) == [11, 12] and not n._slots


def test_metrics_collect_if_stale(qapp, tmp_path, monkeypatch):
    from ssh.group_status import GroupStatusPanel
    from ssh.metrics_store import MetricsStore
    store = MetricsStore(str(tmp_path / "m.db"))
    assert store.last_sample_ts() == 0
    p = GroupStatusPanel(str(tmp_path / "s.json"), [], "—", store=store)
    calls = []
    monkeypatch.setattr(p, "refresh", lambda auto=False: calls.append(auto))
    p.collect_if_stale()
    assert calls == [True]                                    # даних немає → збираємо
    store.add("dev", online=True, temp=40.0)
    p.collect_if_stale()
    assert calls == [True]                                    # свіжий вимір → не чіпаємо
    from ssh.metrics_panel import MetricsPanel
    from core.app_settings import settings
    mp = MetricsPanel(store, str(tmp_path / "s.json"))
    settings.data["monitor_enabled"] = False
    mp._update_banner()
    assert not mp.banner.isHidden() and "Останній вимір" in mp.banner_text.text()
