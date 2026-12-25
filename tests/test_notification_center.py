"""Центр сповіщень: збереження історії, обмеження, непрочитані, фільтри, панель і дзвіночок у бічній панелі."""
import json
import time

import pytest
from conftest import pump


@pytest.fixture
def make_notifier(qapp, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QWidget

    from core import notifier as nm
    from core.app_settings import settings
    monkeypatch.setattr(nm.sys, "platform", "test")         # без справжнього D-Bus у тестах
    monkeypatch.setattr(nm.QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    monkeypatch.setitem(settings.data, "notify_mode", "off")  # лише історія, без тостів
    made = []

    def make(path=None):
        w = QWidget()
        w.resize(900, 640)
        n = nm.Notifier(w, history_path=path)
        made.append((w, n))
        return w, n
    yield make, tmp_path
    for w, n in made:
        n.shutdown()
        w.close()


def test_history_persists_between_runs(make_notifier):
    make, tmp = make_notifier
    path = str(tmp / "notifications.json")
    _w, n = make(path)
    n.show_message("A", "1")                                 # старий позиційний виклик працює
    n.show_message("B", "2", "warn")
    n.show_message("C", "3", "error", source="esp32")
    n.mark_all_read()
    n.show_message("D", "4", "ok", source="ssh")
    n.flush_history()
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    assert [r["title"] for r in raw] == ["A", "B", "C", "D"]
    _w2, n2 = make(path)
    assert [x.title for x in n2.history] == ["A", "B", "C", "D"]
    assert n2.history[2].source == "esp32" and n2.history[2].read and not n2.history[3].read
    assert n2.unread_count() == 1
    n2.show_message("E", "5")
    assert n2.history[-1].id > max(x.id for x in n2.history[:-1])      # id не повторюються після перезапуску


def test_history_is_capped(make_notifier):
    from core.notifier import HISTORY_LIMIT, load_history, save_history
    make, tmp = make_notifier
    _w, n = make()
    for i in range(HISTORY_LIMIT + 15):
        n.show_message("t", str(i))
    assert len(n.history) == HISTORY_LIMIT and n.history[0].text == "15"
    path = str(tmp / "big.json")
    save_history(path, n.history + n.history)
    assert len(load_history(path)) == HISTORY_LIMIT


def test_broken_history_file_is_ignored(make_notifier, capsys):
    from core.notifier import load_history
    make, tmp = make_notifier
    bad = tmp / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert load_history(str(bad)) == []
    mixed = tmp / "mixed.json"
    mixed.write_text(json.dumps([{"id": 1, "ts": 1.0, "title": "ok", "text": "", "kind": "info"}, {"oops": 1}, 5]),
                     encoding="utf-8")
    items = load_history(str(mixed))
    assert [x.title for x in items] == ["ok"] and items[0].source == "" and not items[0].read
    assert "skipped" in capsys.readouterr().err
    assert load_history(str(tmp / "missing.json")) == []
    _w, n = make(str(bad))                                   # пошкоджений файл не заважає запуску
    assert n.history == []


def test_unread_dismiss_clear_and_signal(make_notifier):
    make, _tmp = make_notifier
    _w, n = make()
    changes = []
    n.history_changed.connect(lambda: changes.append(1))
    for i in range(3):
        n.show_message(f"t{i}", "x", "info")
    assert n.unread_count() == 3 and len(changes) == 3
    n.mark_all_read()
    assert n.unread_count() == 0 and len(changes) == 4
    n.mark_all_read()                                        # нічого не змінилось — без сигналу
    assert len(changes) == 4
    n.dismiss(n.history[0].id)
    assert [x.title for x in n.history] == ["t1", "t2"]
    n.dismiss(99999)
    assert len(n.history) == 2 and len(changes) == 5
    n.clear_history()
    assert n.history == [] and len(changes) == 6


def _notice(i, ts, kind, title="t", text="", source=""):
    from core.notifier import Notice
    return Notice(i, ts, title, text, kind, source)


def test_filters_groups_and_counts():
    from shell.notification_center import filter_notices, group_counts, kind_group
    assert [kind_group(k) for k in ("err", "offline", "warn", "alert", "ok", "online", "info", "???")] == \
        ["error", "error", "warning", "warning", "success", "success", "info", "info"]
    items = [_notice(1, 100, "error", "Помилка прошивки", "Failed to connect", "esp32"),
             _notice(2, 300, "online", "rpi онлайн", "", "ssh"),
             _notice(3, 200, "warn", "Пристрій відключено", "CP2102"),
             _notice(4, 400, "info", "Оновлення", "версія 2.0")]
    assert [x.id for x in filter_notices(items)] == [4, 2, 3, 1]          # новіші спочатку
    assert [x.id for x in filter_notices(items, "error")] == [1]
    assert [x.id for x in filter_notices(items, "success")] == [2]
    assert [x.id for x in filter_notices(items, "all", "failed")] == [1]
    assert [x.id for x in filter_notices(items, "all", "ssh")] == [2]     # пошук і за назвою розділу
    assert filter_notices(items, "warning", "оновлення") == []
    assert group_counts(items) == {"all": 4, "error": 1, "warning": 1, "success": 1, "info": 1}


def test_day_label_and_relative_time():
    from datetime import datetime

    from shell.notification_center import day_label, relative_time
    now = datetime(2026, 12, 25, 15, 0).timestamp()
    assert day_label(now - 60, now) == "Сьогодні"
    assert day_label(datetime(2026, 12, 24, 23, 0).timestamp(), now) == "Вчора"
    assert day_label(datetime(2026, 12, 22, 9, 0).timestamp(), now) == "Вт, 22.12"
    assert day_label(datetime(2025, 3, 1, 9, 0).timestamp(), now) == "01.03.2025"
    assert relative_time(now - 5, now) == "щойно"
    assert relative_time(now + 30, now) == "щойно"                         # годинник «пішов назад»
    assert relative_time(now - 600, now) == "10 хв тому"
    assert relative_time(now - 3 * 3600, now) == "3 год тому"
    assert relative_time(datetime(2026, 12, 24, 8, 5).timestamp(), now) == "08:05"


def test_center_panel_marks_read_filters_and_navigates(make_notifier):
    from shell.notification_center import NoticeCard, NotificationCenter
    make, _tmp = make_notifier
    w, n = make()
    w.show()
    c = NotificationCenter(w, n)
    c.open_panel()
    pump(0.05)
    assert c.is_open() and c.empty.isVisible() and not c.list_area.isVisible()
    c.close_panel()
    now = time.time()
    n.show_message("Помилка", "esptool", "error", source="esp32")
    n.show_message("Онлайн", "rpi", "online", source="ssh")
    n.show_message("Інфо", "без розділу", "info")
    n.history[0].ts = now - 2 * 86400
    assert n.unread_count() == 3
    c.open_panel()
    pump(0.05)
    assert n.unread_count() == 0 and c.btn_read.isEnabled()                # відкриття позначає прочитаними
    cards = c.list_body.findChildren(NoticeCard)
    assert len(cards) == 3 and all(card.property("fresh") for card in cards)
    c.set_group("error")
    pump(0.01)                                                             # старі картки — deleteLater
    cards = c.list_body.findChildren(NoticeCard)
    assert [x.source for x in cards] == ["esp32"]
    c.mark_all_read()
    pump(0.01)
    assert not any(x.property("fresh") for x in c.list_body.findChildren(NoticeCard))
    went = []
    c.open_source.connect(went.append)
    c._activate(cards[0].notice_id)
    assert went == ["esp32"] and not c.is_open()
    c.open_panel()
    c.set_group("all")
    c._activate(n.history[2].id)                                           # подія без розділу — панель лишається
    assert went == ["esp32"] and c.is_open()
    card = c.list_body.findChildren(NoticeCard)[0]
    card.btn_x.click()
    pump(0.05)
    assert len(n.history) == 2
    c.clear()
    pump(0.05)
    assert n.history == [] and c.empty.isVisible()
    c.close_panel()


def test_shell_bell_badge_and_shortcut(qapp, monkeypatch):
    from core.app_settings import settings
    monkeypatch.setitem(settings.data, "monitor_enabled", False)
    monkeypatch.setitem(settings.data, "notify_mode", "off")
    # спільний PortWatcher після попередніх вікон може «побачити» всі USB-пристрої машини як нові
    monkeypatch.setitem(settings.data, "notify_usb", False)
    from shell.window import ShellWindow
    w = ShellWindow()
    try:
        w.show()
        w.notifier.clear_history()
        assert not w.btn_bell.isHidden() and w.btn_bell.badge_count == 0
        w.notifier.show_message("USB", "ESP32", "info", source="usb")
        w.notifier.show_message("USB", "STM32", "info", source="usb")
        assert w.btn_bell.badge_count == 2 and "2" in w.btn_bell.toolTip()
        w.set_collapsed(True)
        assert not w.btn_bell.isHidden()                                   # і в згорнутій панелі
        w.set_collapsed(False)
        w.toggle_notifications()
        pump(0.4)                                                          # висувна анімація
        assert w.notification_center.is_open() and w.btn_bell.badge_count == 0
        assert w.notification_center.x() == w.rail.width()
        w.notification_center._activate(w.notifier.history[-1].id)
        assert w.stack.currentWidget() is w._holders["usb"]
        w.btn_bell.click()
        assert w.notification_center.is_open()
        w.btn_bell.click()
        assert not w.notification_center.is_open()
        # термінал SSH перехоплює всі клавіші — комбінації доходять до вікна через app_shortcut
        w.go("ssh")
        term = w.ssh._current_page().terminal_view
        term.app_shortcut.emit("settings")
        assert w.stack.currentWidget() is w._holders["settings"]
        term.app_shortcut.emit("notifications")
        assert w.notification_center.is_open()
        w.notification_center.close_panel()
    finally:
        w.close()
        w.deleteLater()


def test_history_rejects_wrong_types(make_notifier):
    from core.notifier import load_history
    _make, tmp = make_notifier
    path = tmp / "types.json"
    path.write_text(json.dumps([
        {"id": "x", "ts": "abc", "title": "bad"},
        {"id": True, "ts": 1.0, "title": "bool id"},
        {"id": 2, "ts": 5, "title": 42, "text": None, "kind": 7, "source": None, "read": 1},
    ]), encoding="utf-8")
    items = load_history(str(path))
    assert len(items) == 1
    n = items[0]
    assert (n.id, n.ts, n.title, n.text, n.kind, n.source, n.read) == (2, 5.0, "42", "None", "7", "", True)


def test_show_message_from_worker_thread_is_queued(make_notifier, qapp):
    import threading
    make, _tmp = make_notifier
    _w, n = make()
    t = threading.Thread(target=lambda: n.show_message("bg", "from thread", "ok", source="ssh"))
    t.start()
    t.join()
    assert n.history == []                                       # не чіпаємо список з чужого потоку
    pump(0.3)                                                    # черга подій потоку GUI
    assert [(x.title, x.source) for x in n.history] == [("bg", "ssh")]


def test_new_notice_while_center_open_is_read(make_notifier):
    from shell.notification_center import NoticeCard, NotificationCenter
    make, _tmp = make_notifier
    w, n = make()
    w.show()
    c = NotificationCenter(w, n)
    c.open_panel()
    n.show_message("Нове", "під час перегляду", "info")
    pump(0.1)
    assert n.unread_count() == 0
    cards = c.list_body.findChildren(NoticeCard)
    assert len(cards) == 1 and cards[0].property("fresh")           # у списку позначене як нове
    c.close_panel()


def test_terminal_passes_shell_shortcuts(qapp):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    from ssh.terminal_widget import TerminalView
    term = TerminalView()
    got, sent = [], []
    term.app_shortcut.connect(got.append)
    term.send_bytes.connect(sent.append)
    ctrl = Qt.KeyboardModifier.ControlModifier
    QTest.keyClick(term, Qt.Key.Key_N, ctrl | Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(term, Qt.Key.Key_Comma, ctrl)
    QTest.keyClick(term, Qt.Key.Key_N, ctrl)                     # звичайний Ctrl+N лишається bash-у
    assert got == ["notifications", "settings"]
    term.deleteLater()
