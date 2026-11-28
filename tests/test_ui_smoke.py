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
