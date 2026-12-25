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


# ---- «Ідеї та відгуки» ----
def test_idea_url_encoding_and_label():
    import urllib.parse
    from shell import settings_page as sp
    url = sp.idea_url("feature", "SSH & SFTP", "Експорт  графіків & PNG", "рядок1\nрядок2 #x", True)
    assert url.startswith("https://github.com/khlivniukoleksandr/Embedded_tools/issues/new?")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert q["labels"] == ["idea"]
    assert q["title"] == ["Експорт графіків & PNG"]
    body = q["body"][0]
    assert "**Type:** New feature" in body and "SSH & SFTP" in body and "рядок1\nрядок2 #x" in body
    assert "\n" not in url and " " not in url


def test_idea_url_truncates_long_text():
    import urllib.parse
    from shell import settings_page as sp
    url = sp.idea_url("other", "", "Дуже довга ідея", "ж" * 20000, True)
    assert len(urllib.parse.urlparse(url).query) <= sp.IDEA_MAX_ENCODED + 400
    body = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["body"][0]
    assert "truncated" in body and "**System**" in body      # довідка про систему не втрачається


def test_idea_has_no_personal_data():
    import getpass
    import os
    from shell import settings_page as sp
    text = sp.idea_markdown("improvement", "General", "Назва ідеї", "опис", True)
    assert "Version:" in text and "OS:" in text and "Language:" in text
    home = os.path.expanduser("~")
    assert home not in text and getpass.getuser() not in text.replace("Version", "")
    off = sp.idea_markdown("improvement", "General", "Назва ідеї", "опис", False)
    assert "**System**" not in off and "OS:" not in off


def test_idea_buttons_enable_rule(page):
    assert not page.idea_send.isEnabled() and not page.idea_copy.isEnabled()
    page.idea_title.setText("abcd")
    assert not page.idea_send.isEnabled()
    page.idea_title.setText("  abcde ")
    assert page.idea_send.isEnabled() and page.idea_copy.isEnabled()
    page.idea_title.setText("ab")
    assert not page.idea_send.isEnabled()


def test_idea_send_opens_url_only(page, monkeypatch):
    from PyQt6.QtGui import QDesktopServices
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda u: opened.append(u.toString()) or True)
    page.idea_title.setText("Хочу темну тему для графіків")
    page.idea_text.setPlainText("опис")
    page.idea_send.click()
    assert len(opened) == 1 and "issues/new" in opened[0] and "labels=idea" in opened[0]
    page.idea_list.click()
    assert opened[1].endswith("issues?q=label%3Aidea")


def test_idea_copy_format(page):
    from PyQt6.QtGui import QGuiApplication
    page.idea_title.setText("Експорт у PNG")
    page.idea_text.setPlainText("Зберігати графік у файл")
    page.idea_env.setChecked(False)
    page.idea_copy.click()
    text = QGuiApplication.clipboard().text()
    assert text.startswith("# Експорт у PNG\n\n**Type:** New feature")
    assert "Зберігати графік у файл" in text and "**System**" not in text


def test_idea_section_found_by_search(page):
    counts = page.set_filter("відгук")
    assert counts["feedback"] > 0 and page.current == "feedback"
    for word in ("ідея", "покращення", "idea"):
        assert page.set_filter(word)["feedback"] > 0, word
    page.set_filter("")
