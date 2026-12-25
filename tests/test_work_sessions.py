"""Робочі сесії: знімок стану (розділ, Serial, ROS 2, SSH) → відновлення; автозбереження при виході."""
import sys

from conftest import pump


def test_capture_and_restore_session(qapp, monkeypatch):
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda t, e, tb: errors.append(f"{t.__name__}: {e}"))
    from core.app_settings import settings
    from shell import work_sessions as ws
    from shell.window import ShellWindow
    settings.put(work_sessions={}, restore_last_session=False)
    w = ShellWindow()
    w.show()
    pump(0.1)
    # стан: розділ ROS 2, вкладка «Карта», Serial — порт і швидкість, вкладка «Пакети», вигляд HEX
    w.go("ros2")
    w.ros2.tabs.setCurrentWidget(w.ros2.t_map)
    w.ros2.ws.setText("~/robot_ws")
    w.ros2.domain.setValue(42)
    w.serial.port_combo.setText("/dev/ttyFAKE9")
    w.serial.baud_combo.setText("921600")
    w.serial.tabs.setCurrentIndex(2)
    settings.put(serial_view="hex")
    sess = ws.capture(w, "Робот на столі")
    assert sess["page"] == "ros2" and sess["ros2"]["workspace"] == "~/robot_ws" and sess["ros2"]["domain"] == 42
    assert sess["serial"]["device"] == "/dev/ttyFAKE9" and sess["serial"]["baud"] == "921600"
    assert sess["serial"]["open"] is False and sess["serial"]["settings"]["serial_view"] == "hex"
    ws.save(sess)
    assert "Робот на столі" in ws.load_all()
    # усе змінюємо
    w.go("home")
    w.ros2.tabs.setCurrentIndex(0)
    w.ros2.ws.setText("")
    w.ros2.domain.setValue(3)
    w.serial.port_combo.setText("/dev/other")
    w.serial.baud_combo.setText("9600")
    w.serial.tabs.setCurrentIndex(0)
    settings.put(serial_view="text")
    # відновлення через меню
    w.sessions_menu._fill()
    acts = {a.text(): a for a in w.sessions_menu.actions()}
    acts["💼 Робот на столі"].trigger()
    pump(0.2)
    assert w.stack.currentWidget() is w._holders["ros2"]
    assert w.ros2.tabs.currentWidget() is w.ros2.t_map and w.ros2.ws.text() == "~/robot_ws" and w.ros2.domain.value() == 42
    assert w.serial.port_combo.text() == "/dev/ttyFAKE9" and w.serial.baud_combo.text() == "921600"
    assert w.serial.tabs.currentIndex() == 2 and settings.get("serial_view") == "hex"
    assert "ROS 2" not in ws.describe(sess)                        # ROS не був підключений — не підключаємо
    # палітра: є пункти збереження й відновлення
    from shell.command_palette import build_entries
    labels = [e.label for e in build_entries(w)]
    assert any("Робот на столі" in l for l in labels) and any("Зберегти робочу сесію" in l for l in labels)
    # вихід → знімок «last»
    w.go("serial")
    w.close()
    pump(0.3)
    last = ws.load_all().get(ws.LAST)
    assert last and last["page"] == "serial"
    ws.delete("Робот на столі")
    assert "Робот на столі" not in ws.load_all()
    assert not errors, errors


def test_settings_persist_keys_without_defaults():
    """Регресія: ключі розділів (ros2_target, mqtt_hosts, serial_triggers…) губилися після перезапуску,
    бо зберігалися лише ключі з DEFAULTS."""
    from core.app_settings import DEFAULTS, Settings, settings
    assert "ros2_workspace" not in DEFAULTS
    keys = ("ros2_workspace", "serial_triggers", "ros2_domain")
    saved = {k: settings.data[k] for k in keys if k in settings.data}
    try:
        settings.put(ros2_workspace="~/ws_regress", serial_triggers=[{"name": "t"}])
        settings.put(ros2_domain=17)
        fresh = Settings()                                   # як після перезапуску програми
        assert fresh.get("ros2_workspace") == "~/ws_regress"
        assert fresh.get("serial_triggers") == [{"name": "t"}] and fresh.get("ros2_domain") == 17
        assert fresh.get("theme") == settings.get("theme")   # звичайні ключі — як були
    finally:
        # не залишати тестові значення наступним тестам (Serial-монітор читає serial_triggers)
        for k in keys:
            settings.data.pop(k, None)
        settings.data.update(saved)
        settings.save()
