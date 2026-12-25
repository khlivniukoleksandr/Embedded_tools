"""Дизайн-токени, вибір теми (system / light / dark), глобальний стиль і нові UI-цеглинки."""

import pytest
from PyQt6.QtGui import QColor, QPalette

from core import theme
from core.app_settings import settings


@pytest.fixture
def restore_theme():
    old = settings.get("theme"), settings.get("accent")
    yield
    settings.update(theme=old[0], accent=old[1])


@pytest.mark.parametrize(
    "choice, system, expected",
    [
        ("light", True, False),
        ("light", None, False),
        ("dark", False, True),
        ("dark", None, True),
        ("system", True, True),
        ("system", False, False),
        ("system", None, True),  # ОС не каже схему — темна, як було до появи "system"
        ("щось інше", False, False),  # невідоме значення трактується як "system"
        (None, False, False),
    ],
)
def test_resolve_dark(choice, system, expected):
    assert theme.resolve_dark(choice, system) is expected


def test_token_sets_match_and_are_valid_colors():
    light, dark = theme.tok(False, "#0078d4"), theme.tok(True, "#0078d4")
    assert light.keys() == dark.keys()
    for name in (
        "bg_window",
        "bg_rail",
        "surface",
        "elevated",
        "hover",
        "border",
        "text",
        "text_secondary",
        "text_disabled",
        "accent",
        "accent_hover",
        "accent_pressed",
        "accent_soft",
        "accent_text",
        "on_accent",
        "success",
        "warning",
        "danger",
        "info",
        "success_soft",
        "danger_border",
    ):
        assert name in light, name
    for tokens in (light, dark):
        for name, value in tokens.items():
            if value.startswith("rgba("):
                parts = value[5:-1].split(",")
                assert len(parts) == 4 and 0 <= float(parts[3]) <= 1, (name, value)
            else:
                assert QColor(value).isValid(), (name, value)


@pytest.mark.parametrize("dark", [False, True])
def test_text_contrast_meets_wcag_aa(dark):
    t = theme.tok(dark, "#0078d4")
    for bg in ("bg_window", "surface", "bg_rail"):
        assert theme.contrast(t["text"], t[bg]) >= theme.AA_CONTRAST, bg
        assert theme.contrast(t["text_secondary"], t[bg]) >= theme.AA_CONTRAST, bg
    assert theme.contrast(t["accent_text"], t["bg_window"]) >= theme.AA_CONTRAST
    for name in ("success", "warning", "danger", "info"):
        assert theme.contrast(t[name], t["surface"]) >= 3.0, (
            name
        )  # текст бейджів — жирний і з крапкою


@pytest.mark.parametrize("accent", ["#0078d4", "#fbbf24", "#22c55e", "#a855f7"])
def test_accent_derivatives(accent):
    for dark in (False, True):
        t = theme.tok(dark, accent)
        assert t["accent"] == accent
        assert t["accent_hover"] != accent and t["accent_pressed"] != accent
        assert theme.contrast(t["accent_text"], t["bg_window"]) >= theme.AA_CONTRAST
        other = "#000000" if t["on_accent"] == "#ffffff" else "#ffffff"
        assert theme.contrast(t["on_accent"], accent) >= theme.contrast(other, accent)


def test_invalid_accent_falls_back():
    assert theme.tok(True, "не колір")["accent"] == "#0078d4"


def test_tok_returns_independent_copy():
    t = theme.tok(True, "#0078d4")
    t["text"] = "#ff0000"
    assert theme.tok(True, "#0078d4")["text"] != "#ff0000"


def test_mix_and_rgba():
    assert theme.mix("#000000", "#ffffff", 0) == "#000000"
    assert theme.mix("#000000", "#ffffff", 1) == "#ffffff"
    assert theme.rgba("#ff8000", 0.5) == "rgba(255,128,0,0.50)"


def test_is_dark_and_color_follow_settings(qapp, restore_theme, monkeypatch):
    settings.update(theme="light")
    assert theme.is_dark() is False
    assert theme.color("text") == theme.tok(False)["text"]
    settings.update(theme="dark")
    assert theme.is_dark() is True
    monkeypatch.setattr(theme, "system_dark", lambda: False)
    settings.update(theme="system")
    assert theme.is_dark() is False
    monkeypatch.setattr(theme, "system_dark", lambda: True)
    assert theme.is_dark() is True
    hover = theme.qcolor("hover")
    assert hover.alpha() < 255


def test_apply_theme_switches_palette_live(qapp, restore_theme):
    settings.update(theme="light")
    assert qapp.palette().color(QPalette.ColorRole.Window) == QColor(
        theme.tok(False)["bg_window"]
    )
    assert theme.tok(False)["bg_window"] in qapp.styleSheet()
    settings.update(theme="dark")
    assert qapp.palette().color(QPalette.ColorRole.Window) == QColor(
        theme.tok(True)["bg_window"]
    )
    settings.update(accent="#22c55e")
    assert qapp.palette().color(QPalette.ColorRole.Highlight) == QColor("#22c55e")


def test_system_scheme_change_restyles_when_following_os(
    qapp, restore_theme, monkeypatch
):
    from core import styles

    calls = []

    def on_changed():
        calls.append(1)

    settings.changed.connect(on_changed)
    try:
        monkeypatch.setattr(theme, "system_dark", lambda: True)
        settings.update(theme="system")
        monkeypatch.setattr(theme, "system_dark", lambda: False)
        calls.clear()
        styles._on_system_scheme()
        assert calls == [1]
        assert qapp.palette().color(QPalette.ColorRole.Window) == QColor(
            theme.tok(False)["bg_window"]
        )
        settings.update(theme="dark")  # явний вибір — зміна схеми ОС ігнорується
        calls.clear()
        styles._on_system_scheme()
        assert calls == []
    finally:
        settings.changed.disconnect(on_changed)


def test_status_badge_kinds(qapp, restore_theme):
    from core.ui import StatusBadge

    b = StatusBadge("Онлайн", "ok")
    assert b.kind() == "success" and "Онлайн" in b.text()
    b.set("Помилка", "err")
    assert b.kind() == "danger"
    b.set("?", "unknown-kind")
    assert b.kind() == "neutral"
    settings.update(theme="light")
    assert theme.tok(False)["neutral"] in b.styleSheet()


def test_toggle_row_and_settings_card(qapp):
    from qfluentwidgets import FluentIcon as F

    from core.ui import SettingRow, SettingsCard, ToggleRow

    card = SettingsCard("Bluetooth", "Адаптер hci0")
    row = card.add_row(ToggleRow(F.BLUETOOTH, "Bluetooth", "Видимий", checked=False))
    card.add_row(SettingRow(F.WIFI, "Wi-Fi", "Опис"))
    assert card.rows.count() == 3  # рядок, роздільник, рядок
    got = []
    row.toggled.connect(got.append)
    row.setChecked(True)
    assert got == [True] and row.isChecked()
    row.setChecked(False, silent=True)
    assert got == [True] and not row.isChecked()


def test_empty_state_action(qapp):
    from core.ui import EmptyState

    e = EmptyState(title="Порожньо", hint="Підказка", action_text="Додати")
    got = []
    e.action_clicked.connect(lambda: got.append(1))
    e.button.click()
    assert got == [1]
    assert EmptyState(title="Без кнопки").button is None


def test_theme_toggle_writes_setting(qapp, restore_theme):
    from core.ui import ThemeToggle

    t = ThemeToggle()
    t.buttons["light"].click()
    assert settings.get("theme") == "light"
    t.buttons["dark"].click()
    assert settings.get("theme") == "dark"
    settings.update(theme="system")  # зовнішня зміна відображається
    assert t.buttons["system"].isChecked() and not t.buttons["dark"].isChecked()
    t.set_compact(True)  # одна кнопка, клік — наступна тема по колу
    t.buttons["system"].click()
    assert settings.get("theme") == "light"


def test_shell_rail_theme_toggle_and_collapse(qapp, restore_theme):
    from shell.window import RAIL_COLLAPSED_W, RAIL_EXPANDED_W, ShellWindow

    w = ShellWindow()
    try:
        w.theme_toggle.buttons["light"].click()
        assert settings.get("theme") == "light"
        assert theme.tok(False)["bg_rail"] in w.rail.styleSheet()
        w.set_collapsed(True)
        assert w.rail.maximumWidth() == RAIL_COLLAPSED_W and w.nav["ssh"].text() == ""
        assert w.nav["ssh"].toolTip() == w.nav["ssh"].label
        w.set_collapsed(False)
        assert w.rail.maximumWidth() == RAIL_EXPANDED_W and "SSH" in w.nav["ssh"].text()
        assert w.btn_bell.isHidden()  # місце для центру сповіщень (наступний етап)
    finally:
        w.close()
        w.deleteLater()


def test_qss_image_urls_are_quoted():
    import re

    from core import styles

    qss = styles.app_qss(theme.tok(True, "#0078d4"))
    assert 'url("' in qss
    assert not re.search(r'url\((?!")', qss)          # шляхи з пробілами (Windows) не ламають QSS


def test_glyph_falls_back_when_data_dir_unwritable(tmp_path, monkeypatch):
    from core import styles

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")                           # makedirs під файлом → OSError
    fallback = tmp_path / "fallback"
    monkeypatch.setattr(styles, "_glyph_folders", lambda: (str(blocker / "theme"), str(fallback)))
    path = styles._glyph_path("check", "#123456")
    assert path is not None and path.startswith(str(fallback).replace("\\", "/"))
    assert path.endswith(f"check_v{styles._GLYPH_VERSION}_123456.png")
    assert [p.name for p in fallback.iterdir()] == [path.rsplit("/", 1)[1]]   # без .tmp-залишків

    monkeypatch.setattr(styles, "_glyph_folders", lambda: (str(blocker / "a"), str(blocker / "b")))
    assert styles._glyph_path("check", "#654321") is None
    assert styles._image(None) == ""
    monkeypatch.setattr(styles, "_glyph_path", lambda *_a: None)
    qss = styles.app_qss(theme.tok(False, "#0078d4"))
    assert "image:" not in qss and ".QCheckBox::indicator" in qss


def test_apply_theme_reports_changes(qapp, restore_theme):
    from core import styles

    settings.update(theme="dark")
    assert styles.apply_theme(qapp) is False           # уже застосовано через settings.changed
    settings.data["theme"] = "light"                   # без сигналу — apply_theme сам помітить різницю
    assert styles.apply_theme(qapp) is True
    settings.update(theme="dark")


def test_status_badge_escapes_text(qapp):
    from PyQt6.QtCore import Qt

    from core.ui import StatusBadge

    b = StatusBadge("<unknown> & co", "info")
    assert b.textFormat() == Qt.TextFormat.RichText
    assert "&lt;unknown&gt; &amp; co" in b.text()
    plain = StatusBadge("<unknown> & co", "info", dot=False)
    assert plain.textFormat() == Qt.TextFormat.PlainText and plain.text() == "<unknown> & co"


def test_no_restyle_on_unrelated_setting(qapp, restore_theme, monkeypatch):
    from core.ui import Card, Chip, SettingsCard, StatusBadge
    from shell.home import HomePage

    settings.update(theme="dark")
    widgets = [Card("x"), Chip("x", "ok"), StatusBadge("x", "ok")]
    card = SettingsCard("x")
    home = HomePage()
    calls = []
    for w in widgets:
        monkeypatch.setattr(w, "setStyleSheet", lambda s, c=calls: c.append(s))
    monkeypatch.setattr(card.card, "setStyleSheet", lambda s, c=calls: c.append(s))
    rebuilds = []
    monkeypatch.setattr(home, "_rebuild_devices", lambda: rebuilds.append(1))
    old = settings.get("notify_timeout")
    try:
        settings.update(notify_timeout=int(old or 8) + 1)
        assert calls == [] and rebuilds == []
        settings.update(theme="light")
        assert len(calls) == 4 and rebuilds == [1]
    finally:
        settings.update(notify_timeout=old)
        home.deleteLater()
