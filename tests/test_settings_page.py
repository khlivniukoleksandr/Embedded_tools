"""Сторінка «Налаштування» оболонки: запис ключів, пошук, перенесення з розділу SSH, відкриття з бічної панелі."""
import pytest
from conftest import pump

from core.app_settings import settings

KEYS = ("theme", "accent", "notify_group", "notify_mode", "console_font_size", "hold_seconds", "update_channel",
        "nav_collapsed", "check_updates")


@pytest.fixture
def saved_settings(qapp):
    old = {k: settings.get(k) for k in KEYS}
    yield
    settings.update(**old)


@pytest.fixture
def page(qapp, saved_settings):
    from shell.settings_page import SettingsPage
    p = SettingsPage()
    p.resize(1100, 700)
    yield p
    p.close()
    p.deleteLater()


def test_page_writes_setting_keys(page):
    page.theme_tiles["light"].click()
    assert settings.get("theme") == "light"
    page.theme_tiles["dark"].click()
    assert settings.get("theme") == "dark"
    page.accent_btns[2].click()
    assert settings.get("accent") == page.accent_btns[2].color
    assert page.accent_btns[2].isChecked() and not page.accent_btns[0].isChecked()
    page.n_group.setChecked(not settings.get("notify_group"))
    assert settings.get("notify_group") == page.n_group.isChecked()
    page.n_mode.setCurrentIndex(page.n_mode.findData("app"))
    assert settings.get("notify_mode") == "app"
    page.size_spin.setValue(19)
    assert settings.get("console_font_size") == 19
    page.hold_spin.setValue(5)
    assert settings.get("hold_seconds") == 5
    page.chk_nightly.setChecked(True)
    assert settings.get("update_channel") == "nightly"
    page.collapsed_row.setChecked(True)          # без вікна оболонки — просто ключ
    assert settings.get("nav_collapsed") is True


def test_page_follows_external_changes(page):
    settings.update(theme="system", check_updates=False, hold_seconds=7)
    assert page.theme_tiles["system"].isChecked() and not page.theme_tiles["dark"].isChecked()
    assert not page.chk_updates.isChecked() and page.hold_spin.value() == 7


def test_test_notification_signal(page):
    from qfluentwidgets import PushButton
    got = []
    page.test_notification.connect(lambda: got.append(1))
    btn = next(b for b in page.findChildren(PushButton) if b.text() == "Показати тестове")
    btn.click()
    assert got == [1]


def test_search_filters_rows_and_categories(page):
    from shell.settings_page import CATEGORY_KEYS
    total = len(page._entries)
    counts = page.set_filter("шрифт")
    assert counts["console"] == 2 and sum(counts.values()) == 2
    assert page.current == "console" and page.nav_buttons["console"].isChecked()
    assert not page.nav_buttons["appearance"].isEnabled()
    assert page.nav_buttons["console"].shortcut_hint == "2"
    assert page.size_spin.parentWidget().isHidden() is False
    hidden = [row for _c, _card, row, _h in page._entries if row.isHidden()]
    assert len(hidden) == total - 2
    counts = page.set_filter("zzzz-немає")
    assert not any(counts.values()) and page.stack.currentWidget() is page.no_results
    page.set_filter("")
    assert not any(row.isHidden() for _c, _card, row, _h in page._entries)
    assert all(page.nav_buttons[k].isEnabled() for k in CATEGORY_KEYS)
    assert page.stack.currentIndex() == CATEGORY_KEYS.index(page.current)


def test_matches_helper():
    from shell.settings_page import matches
    assert matches("", "будь-що")
    assert matches("Тема світла", "тема: світла, темна")
    assert not matches("тема зелена", "тема світла")


def test_settings_panel_alias():
    from shell.settings_page import SettingsPage
    from ssh.settings_panel import SettingsPanel
    assert SettingsPanel is SettingsPage


def test_shell_opens_settings_page_not_ssh_tab(qapp, saved_settings, monkeypatch):
    monkeypatch.setitem(settings.data, "monitor_enabled", False)
    from shell.window import ShellWindow
    w = ShellWindow()
    try:
        w.show()
        w.btn_settings.click()
        pump(0.05)
        assert w.stack.currentWidget() is w._holders["settings"]
        assert w.btn_settings.isChecked() and w.pages.is_built("settings")
        w.open_settings("notifications")
        assert w.settings_page.current == "notifications"
        # SSH більше не має вкладки налаштувань, а старий виклик перенаправляє на сторінку оболонки
        w.go("ssh")
        tabs = w.ssh.tabs
        assert not any("Налаштування" in tabs.tabText(i) for i in range(tabs.count()))
        assert not hasattr(w.ssh, "settings_panel")
        assert not w.btn_settings.isChecked()
        w.ssh.show_settings()
        assert w.stack.currentWidget() is w._holders["settings"]
        # пункти палітри ведуть на нову сторінку
        from shell.command_palette import build_entries
        entries = {e.label: e for e in build_entries(w)}
        w.go("home")
        entries["Налаштування › Безпека"].callback()
        assert w.stack.currentWidget() is w._holders["settings"] and w.settings_page.current == "security"
        assert "Центр сповіщень" in entries
    finally:
        w.close()
        w.deleteLater()
