"""Відкрити головне вікно, пройти всі розділи, згорнути панель, перемкнути тему — без жодного винятку."""
import sys

from conftest import pump


def test_all_pages_open_without_errors(qapp, monkeypatch):
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda t, e, tb: errors.append(f"{t.__name__}: {e}"))
    from core.app_settings import settings
    from shell.window import NAV, ShellWindow
    w = ShellWindow()
    w.resize(1400, 900)
    w.show()
    for key, *_ in NAV:
        w.go(key)
        pump(0.15)
    w.set_collapsed(True)
    pump(0.1)
    assert all(b.text() == "" for b in w.nav.values())
    w.set_collapsed(False)
    settings.put(theme="light")
    pump(0.2)
    settings.put(theme="dark")
    pump(0.2)
    w.close()
    pump(0.3)
    assert errors == []


def test_self_test_passes(capsys):
    import main
    rc = main.self_test()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "ERR" not in out


def test_global_palette(qapp, monkeypatch):
    """Ctrl+K: розділи, вкладки, довідник, дії — пошук і виконання вибраного."""
    import os
    import pytest
    if os.environ.get("EDT_LANG") == "en":
        pytest.skip("запити в тесті українські")
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda t, e, tb: errors.append(f"{t.__name__}: {e}"))
    from shell.command_palette import build_entries
    from shell.window import ShellWindow
    from ssh.quick_switcher import QuickSwitcher, score
    w = ShellWindow()
    w.show()
    pump(0.1)
    entries = build_entries(w)
    labels = [e.label for e in entries]
    assert "SSH & SFTP" in labels and any("›" in l for l in labels)

    def best(q):
        toks = q.lower().split()
        ranked = sorted((score(e, toks), i, e) for i, e in enumerate(entries) if score(e, toks) is not None)
        return ranked[0][2]

    e = best("калькулятори")
    assert "Калькулятори" in e.label
    e.callback()
    pump(0.1)
    assert w.stack.currentWidget() is w._holders["tools"] and "Калькулятори" in w.tools.tabs.tabText(w.tools.tabs.currentIndex())
    e = best("i2c адреси")
    assert e.icon == "📖"
    e.callback()
    pump(0.1)
    assert w.stack.currentWidget() is w._holders["reference"] and "I2C" in w.reference.view_a.toPlainText()
    # діалог: Enter виконує перший результат
    dlg = QuickSwitcher(w, entries)
    dlg.input.setText("wake-on-lan")
    assert dlg._shown and "Wake-on-LAN" in dlg._shown[0].label
    dlg._run()
    pump(0.1)
    assert w.stack.currentWidget() is w._holders["iot"]
    w.close()
    pump(0.3)
    assert errors == []


def test_log_error_suggests_reference_wizard(qapp):
    from core import hints
    from shell.window import ShellWindow
    from core.ui import LogView
    w = ShellWindow()
    w.go("mcu")
    hints.hub()._last.clear()
    LogView().log("A fatal error occurred: Failed to connect to ESP32: Timed out waiting for packet header", "err")
    pump(0.2)
    bar = w._hint_bar
    from qfluentwidgets import PushButton
    btn = next(b for b in bar.findChildren(PushButton))
    btn.click()
    pump(0.2)
    assert w.stack.currentWidget() is w._holders["reference"]
    assert w.reference._cur_loc == "ts:flash/chip,esp_port,esp_err,esp_boot"
    w.close()


def test_stable_update_offered_on_start(qapp, monkeypatch):
    """Новий стабільний реліз → діалог «Оновити зараз / Пізніше / Пропустити цю версію»; nightly — лише плашка."""
    from PyQt6.QtWidgets import QMessageBox
    from core.app_settings import settings
    from shell.window import ShellWindow
    shown = []

    def fake_exec(box):
        shown.append(box.text())
        skip = next(b for b in box.buttons() if box.buttonRole(b) == QMessageBox.ButtonRole.DestructiveRole)
        skip.click()
        return 0
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    w = ShellWindow()
    w._on_update("9.9.9", "https://x/rel", "", "", "notes", manual=False)
    assert len(shown) == 1 and "9.9.9" in shown[0]
    assert settings.get("skipped_version") == "9.9.9"
    w._on_update("9.9.9", "https://x/rel", "", "", "notes", manual=False)      # пропущену не пропонуємо
    w._on_update("nightly abc1234", "https://x/n", "", "", "", manual=False)
    assert len(shown) == 1
    settings.put(skipped_version="")
    w.close()
