"""Підсвічування і тригери SSH-термінала: ядро збігів (без Qt), захист від циклів, збереження, інтеграція
з TerminalView на штучному виводі (без справжнього SSH)."""

import time
from typing import ClassVar

import pytest

from ssh import term_rules as core


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clean_rules_settings():
    from core.app_settings import settings

    keys = {k: None for k in core.SETTINGS_KEYS}
    settings.update(**keys)
    yield settings
    settings.update(**keys)


# ------------------------------------------------------------------------------------ збіги
def test_compile_kinds_and_case():
    rx = core.compile_rule(core.new_rule(cond="contains", text="a.b"))
    assert rx.search("xx A.B yy") and not rx.search(
        "aXb"
    )  # текст — без regex-метасимволів
    rx = core.compile_rule(core.new_rule(cond="contains", text="Err", case=True))
    assert rx.search("Err") and not rx.search("err")
    rx = core.compile_rule(core.new_rule(cond="word", text="ok"))
    assert rx.search("all ok.") and not rx.search("token") and not rx.search("ok_1")
    rx = core.compile_rule(core.new_rule(cond="regex", text=r"rst:0x\d+"))
    assert rx.search("rst:0x10 (POWERON)")


def test_invalid_regex_and_empty_text():
    bad = core.new_rule(cond="regex", text="(unclosed")
    assert core.compile_rule(bad) is None
    assert core.rule_error(bad)
    assert core.compile_rule(core.new_rule(text="")) is None
    assert core.rule_error(core.new_rule(cond="regex", text=r"\d+")) == ""


def test_word_match_unicode():
    rx = core.compile_rule(core.new_rule(cond="word", text="помилка"))
    assert rx.search("сталася помилка!") and not rx.search("помилками")


def test_highlighter_priority_and_cache():
    first = core.new_rule(cond="contains", text="error", style="err")
    second = core.new_rule(cond="contains", text="error 42", style="info")
    h = core.Highlighter([first, second])
    text = "fatal error 42 here"
    spans = h.spans(text)
    # перше правило забирає «error», друге — лише решту свого збігу (« 42»)
    assert [(text[s:e], h.rules[i] is first) for s, e, i in spans] == [
        ("error", True),
        (" 42", False),
    ]
    assert h.spans(text) is spans  # другий виклик — з кешу


def test_highlighter_skips_disabled_and_unstyled():
    h = core.Highlighter(
        [
            core.new_rule(text="a", style="err", enabled=False),
            core.new_rule(text="a", action="notify"),
            core.new_rule(text="a", style="custom", color=""),
        ]
    )
    assert not h and h.spans("aaa") == ()


def test_builtin_rules_patterns():
    h = core.Highlighter(core.builtin_rules())

    def found(text):
        return {(text[s:e], h.rules[i]["id"]) for s, e, i in h.spans(text)}

    got = found(
        "[   12.5] eth0 192.168.1.10/24 aa:BB:cc:dd:ee:ff ERROR fail ok Warning"
    )
    assert ("192.168.1.10/24", "b_ip") in got
    assert ("aa:BB:cc:dd:ee:ff", "b_mac") in got
    assert ("ERROR", "b_err") in got and ("fail", "b_err") in got
    assert ("ok", "b_ok") in got and ("Warning", "b_warn") in got
    assert ("[   12.5]", "b_time") in got
    # версії й не-адреси не схожі на IPv4
    assert not any(k == "b_ip" for _, k in found("version 1.2.3.4.5 and 999.1.1.1"))
    assert not any(k == "b_err" for _, k in found("error_codes.h"))


def test_clean_line_ansi_cr_controls():
    assert core.clean_line("\x1b[1;31mERR\x1b[0m done\r") == "ERR done"
    assert core.clean_line("10%\r50%\r100%") == "100%"
    assert core.clean_line("\x1b]0;title\x07a\x07b") == "ab"
    assert core.clean_line("tab\tkept") == "tab\tkept"


def test_effective_rules_order_and_builtin_off():
    g = [
        core.new_rule(id="g1", text="x"),
        core.new_rule(id="g2", text="y", enabled=False),
    ]
    p = [core.new_rule(id="p1", text="z")]
    ids = [r["id"] for r in core.effective_rules(g, p, True, ["b_mac"])]
    assert (
        ids[:2] == ["p1", "g1"]
        and "g2" not in ids
        and "b_mac" not in ids
        and "b_err" in ids
    )
    assert [r["id"] for r in core.effective_rules(g, p, False, [])] == ["p1", "g1"]
    many = [core.new_rule(text=str(i)) for i in range(core.MAX_RULES + 20)]
    assert len(core.effective_rules(many, [], True, [])) == core.MAX_RULES


def test_sanitize_rules_fills_fields():
    out = core.sanitize_rules([{"text": "a"}, "junk", 5, {"id": "", "cond": "regex"}])
    assert len(out) == 2 and all(r["id"] and "style" in r for r in out)
    assert core.sanitize_rules({"not": "a list"}) == []


# ----------------------------------------------------------------------------------- тригери
def _engine(*rules, clock=None):
    return core.TriggerEngine(list(rules), clock=clock or FakeClock())


def test_trigger_line_split_across_chunks():
    e = _engine(
        core.new_rule(
            cond="regex", text="BUILD SUCCESSFUL", action="notify", cooldown=0
        )
    )
    assert e.feed(b"BUILD SUCC") == []
    fires = e.feed(b"ESSFUL in 41s\r\nnext")
    assert (
        len(fires) == 1
        and fires[0].line == "BUILD SUCCESSFUL in 41s"
        and not fires[0].partial
    )


def test_trigger_ansi_and_utf8_split_across_chunks():
    e = _engine(core.new_rule(cond="word", text="помилка", action="notify", cooldown=0))
    data = "\x1b[1;31mпомилка\x1b[0m\r\n".encode()
    cut = data.index("и".encode()) + 1  # посеред двобайтового символу
    fires = []
    for part in (data[:3], data[3:cut], data[cut:]):  # ESC-послідовність теж розрізана
        fires += e.feed(part)
    assert len(fires) == 1 and fires[0].line == "помилка"


def test_trigger_partial_prompt_fires_once():
    e = _engine(
        core.new_rule(cond="regex", text=r"login:\s*$", action="notify", cooldown=0)
    )
    fires = e.feed(b"\r\nraspberrypi login: ")
    assert len(fires) == 1 and fires[0].partial
    assert e.feed(b"r") == []  # рядок змінився, але тепер не збігається
    assert e.feed(b"oot\r\n") == []  # завершений рядок не дає повторного спрацювання


def test_trigger_cooldown_once_and_lines_after():
    clock = FakeClock()
    rule = core.new_rule(text="oops", action="marker", cooldown=5)
    e = _engine(rule, clock=clock)
    fires = e.feed(b"a\r\noops 1\r\nb\r\nc\r\n")
    assert len(fires) == 1 and fires[0].lines_after == 2
    assert e.feed(b"oops 2\r\n") == []  # cooldown
    clock.t += 6
    assert len(e.feed(b"oops 3\r\n")) == 1
    assert e.counts[rule["id"]] == 2
    once = core.new_rule(text="ready", action="notify", cooldown=0, once=True)
    e = _engine(once, clock=clock)
    assert len(e.feed(b"ready\r\nready\r\n")) == 1
    e.reset()  # нова сесія — знову можна
    assert len(e.feed(b"ready\r\n")) == 1


def test_trigger_skips_fullscreen_and_ignores_highlight_only_rules():
    e = _engine(core.new_rule(text="err", style="err"))  # без дій — не тригер
    assert not e and e.feed(b"err\r\n") == []
    e = _engine(core.new_rule(text="err", action="notify", cooldown=0))
    e.feed(b"half err")
    e.skip(b" more\x1b[?1049h")  # vim: пакет пропущено, незавершений рядок забуто
    assert e.feed(b"\r\n") == []


def test_send_rate_limit_trips_rule():
    clock = FakeClock()
    rule = core.new_rule(
        text="x", action="send", payload="echo x", cooldown=0, max_per_min=3
    )
    e = _engine(rule, clock=clock)
    assert [e.allow_send(rule) for _ in range(4)] == [True, True, True, False]
    assert rule["id"] in e.tripped
    assert e.feed(b"x\r\n") == []  # призупинене правило більше не спрацьовує
    e.set_rules([rule])  # збереження правил знімає блокування
    clock.t += 61
    assert e.allow_send(rule)


def test_send_total_limit_across_rules():
    clock = FakeClock()
    rules = [
        core.new_rule(text=str(i), action="send", payload="a", max_per_min=60)
        for i in range(20)
    ]
    e = _engine(*rules, clock=clock)
    allowed = sum(e.allow_send(r) for r in rules)
    assert allowed == core.TOTAL_SENDS_PER_MIN


def test_trigger_performance_fast_output():
    """`yes`-подібний потік: 1 МБ коротких рядків з кількома regex-правилами — без помітного гальмування."""
    rules = [core.preset_rule(k) for k in core.PRESETS]
    e = core.TriggerEngine(rules)
    chunk = b"y\n" * 32768
    t0 = time.perf_counter()
    for _ in range(16):
        e.feed(chunk)
    assert time.perf_counter() - t0 < 2.0


def test_presets_are_valid():
    for key in core.PRESETS:
        r = core.preset_rule(key)
        assert core.compile_rule(r) is not None and core.rule_actions(r)
    assert core.compile_rule(core.preset_rule("build")).search(
        "make: *** [all] Error 2"
    )
    assert core.compile_rule(core.preset_rule("oom")).search(
        "Out of memory: Killed process 1312 (node)"
    )


# -------------------------------------------------------------------------- збереження, імпорт
def test_persistence_round_trip(qapp, clean_rules_settings):
    from ssh import term_rules_view as v

    g = [core.new_rule(text="global", style="ok")]
    p = [core.new_rule(text="board", style="err")]
    v.save("board-1", g, p, False, ["b_ip"])
    g2, p2, on, off = v.stored("board-1")
    assert g2 == g and p2 == p and on is False and off == ["b_ip"]
    assert v.stored("other")[1] == []
    v.save(
        "board-1", g, [], True, []
    )  # порожні правила профілю — ключ профілю прибирається
    assert "board-1" not in clean_rules_settings.get("ssh_term_rules_profiles")
    assert v.stored("")[2] is True


def test_defaults_without_settings(qapp, clean_rules_settings):
    from ssh import term_rules_view as v

    g, p, on, off = v.stored("x")
    assert g == [] and p == [] and on is True and off == []


def test_import_rules_formats(qapp):
    from ssh.term_rules_view import import_rules

    target = [core.new_rule(id="dup", text="a")]
    exported = {
        "format": "edt-ssh-term-rules",
        "rules": [{"id": "dup", "text": "b", "style": "ok"}],
    }
    assert import_rules(exported, target) == (1, 0, 0)
    assert len({r["id"] for r in target}) == 2  # повторний id замінено
    serial = [
        {"cond": "contains", "text": "login:", "action": "send", "payload": "root"},
        {"cond": "silence", "seconds": 5, "action": "notify"},
    ]
    assert import_rules(serial, target) == (1, 1, 1)  # «тиша» терміналу не підходить
    assert target[-1]["payload"] == "root" and core.rule_actions(target[-1]) == ["send"]


def test_import_disarms_command_rules_and_rejects_bad_patterns(qapp):
    from ssh.term_rules_view import import_rules, import_summary

    target = []
    items = [
        {
            "text": "x",
            "action": "send",
            "payload": "reboot",
            "confirm": False,
            "max_per_min": 999,
            "cooldown": 0,
            "enabled": True,
        },
        {
            "text": "y",
            "action": "send",
            "payload": "ls",
            "max_per_min": "junk",
            "cooldown": "junk",
        },
        {"cond": "regex", "text": "(a+)+$", "style": "err"},
        {"cond": "regex", "text": "(unclosed", "style": "err"},
        {"cond": "regex", "text": "a" * 400, "style": "err"},
        {"text": 42, "style": "err"},
        {"cond": "regex", "text": r"rst:0x\d+", "style": "warn", "action": "notify"},
    ]
    assert import_rules(items, target) == (3, 2, 4)
    for r in target[:2]:
        assert r["enabled"] is False and r["confirm"] is True
        assert (
            r["max_per_min"] <= core.DEFAULT_MAX_PER_MIN
            and r["cooldown"] >= core.DEFAULT_COOLDOWN_S
        )
    assert target[2]["enabled"] is True  # без команди — як є
    text = import_summary(3, 2, 4)
    assert "3" in text and "2" in text and "4" in text


# ---------------------------------------------------------------------- TerminalView (без SSH)
@pytest.fixture
def view(qapp, clean_rules_settings):
    from ssh.terminal_widget import TerminalView

    tv = TerminalView(cols=80, rows=12)
    tv.resize(int(tv.cw * 80) + 2, tv.ch * 12)
    tv.profile_name_cb = lambda: "board-1"
    yield tv
    tv.deleteLater()


def _set_rules(settings, view, rules, builtin=False):
    settings.update(ssh_term_rules=rules, ssh_term_rules_builtin=builtin)
    view.rules.reload()


def test_view_trigger_notify_marker_and_copy(view, clean_rules_settings):
    from PyQt6.QtGui import QGuiApplication

    rule = core.new_rule(
        name="OOM",
        cond="regex",
        text=r"Out of memory",
        style="err",
        action="notify",
        also=["marker", "copy"],
        cooldown=0,
    )
    _set_rules(clean_rules_settings, view, [rule])
    got = []
    view.rule_notify.connect(lambda *a: got.append(a))
    view.feed(
        b"line 1\r\nline 2\r\n[ 1.0] Out of memory: Killed process 7\r\nline 4\r\n$ "
    )
    assert got and got[0][0] == "board-1 · OOM" and got[0][2] == "error"
    rows = view.marker_rows()
    assert len(rows) == 1
    assert "Out of memory" in view._row_text(rows[0][0], 0, 80)
    assert QGuiApplication.clipboard().text() == "Out of memory"


def test_view_marker_row_with_wrapped_lines(view, clean_rules_settings):
    _set_rules(
        clean_rules_settings,
        view,
        [core.new_rule(text="PANIC", action="marker", cooldown=0)],
    )
    long_line = (
        b"x" * 200
    )  # займає 3 рядки екрана: оцінка від курсора уточнюється пошуком тексту
    view.feed(b"PANIC here\r\n" + long_line + b"\r\n" + long_line + b"\r\n")
    ((row, _m),) = view.marker_rows()
    assert view._row_text(row, 0, 80).startswith("PANIC")


def test_view_send_action_and_loop_protection(view, clean_rules_settings):
    rule = core.new_rule(
        cond="contains",
        text="Password:",
        action="send",
        payload="secret",
        confirm=False,
        cooldown=0,
        max_per_min=2,
    )
    _set_rules(clean_rules_settings, view, [rule])
    sent, warned = [], []
    view.send_bytes.connect(sent.append)
    view.rule_notify.connect(lambda t, text, kind: warned.append(kind))
    for _ in range(4):
        view.feed(b"Password:\r\n")
    assert sent == [b"secret\r", b"secret\r"]
    assert warned == ["warning"]  # одне попередження — далі правило призупинене


def test_view_highlight_preserves_remote_colours(view, clean_rules_settings):
    from PyQt6.QtGui import QColor

    from core.ui import KIND_COLORS_DARK

    clean_rules_settings.update(console_bg="#0d1117", console_fg="#c9d1d9")
    _set_rules(
        clean_rules_settings,
        view,
        [core.new_rule(text="ERROR", style="err", case=True)],
    )
    view.feed(b"\x1b[32mERROR\x1b[0m ERROR\r\n")
    overlay = view.rules.row_overlay(view._row(len(view.screen.scrollback)), 80)
    assert set(overlay) == set(range(5)) | set(range(6, 11))
    img = view.grab().toImage()
    red = QColor(KIND_COLORS_DARK["err"])

    def has_colour(col0, col1, target):
        for x in range(int(col0 * view.cw), int(col1 * view.cw)):
            for y in range(view.ch):
                c = img.pixelColor(x, y)
                if (
                    abs(c.red() - target.red())
                    + abs(c.green() - target.green())
                    + abs(c.blue() - target.blue())
                    < 40
                ):
                    return True
        return False

    assert has_colour(6, 11, red)  # без кольору від сервера — колір правила
    assert not has_colour(
        0, 5, red
    )  # сервер сам пофарбував у зелений — не перекриваємо


def test_view_highlight_off_in_fullscreen(view, clean_rules_settings):
    _set_rules(clean_rules_settings, view, [core.new_rule(text="x", style="err")])
    view.feed(b"\x1b[?1049hx")
    assert view.screen.alt_active
    view.grab()  # малювання без накладки не падає


def test_view_markers_navigation_and_scrollback(view):
    from collections import deque

    view.screen.scrollback = deque(maxlen=10)
    for i in range(8):
        view.feed(f"row {i}\r\n".encode())
    view.add_marker(1, "a")
    view.add_marker(1, "duplicate")
    assert len(view.markers) == 1
    for i in range(8, 30):
        view.feed(f"row {i}\r\n".encode())
    assert (
        view.screen.dropped > 0 and view.marker_rows() == []
    )  # рядок випав із прокрутки
    total = view._abs_total()
    view.add_marker(total - 15, "b")
    view.add_marker(total - 5, "c")
    view.goto_marker(-1)  # знизу вгору: найближча позначка вище рядка в фокусі
    assert view._flash_g - view.screen.dropped == total - 15 and view._offset > 0
    view.goto_marker(1)
    assert view._flash_g - view.screen.dropped == total - 5
    view.clear_scrollback()  # позначка на екрані лишається на своєму рядку, з прокрутки — зникає
    assert [view._row_text(r, 0, 80) for r, _m in view.marker_rows()] == ["row 26"]
    view.reset()
    assert view.markers == []


def test_view_settings_change_reloads(view, clean_rules_settings):
    assert view.rules.highlighter  # вбудований набір за замовчуванням
    clean_rules_settings.update(ssh_term_rules_builtin=False)
    assert not view.rules.highlighter
    clean_rules_settings.update(
        ssh_term_rules_profiles={"board-1": [core.new_rule(text="b", style="ok")]}
    )
    assert len(view.rules.highlighter.rules) == 1


def test_rules_dialog_edit_and_save(view, clean_rules_settings):
    from ssh.term_rules_view import TermRulesDialog

    view.feed(b"hello 10.0.0.1\r\n")
    dlg = TermRulesDialog(view)
    assert dlg.scope == "global" and dlg.list_stack.currentWidget() is dlg.empty
    dlg._add(dict(core.PRESETS["oom"], name="OOM"))
    dlg.ed_text.setText("Killed process")
    dlg.ed_acts["send"].setChecked(True)
    assert dlg.send_box.isVisibleTo(dlg)
    dlg.ed_payload.setText("dmesg | tail")
    dlg._set_scope("profile")
    dlg._add()
    dlg.ed_cond.setCurrentIndex(dlg.ed_cond.findData("regex"))
    dlg.ed_text.setText("(bad")
    assert dlg.ed_error.text()
    dlg._set_scope("builtin")
    dlg.list.itemWidget(dlg.list.item(0)).check.setChecked(False)
    dlg.pv_src.setCurrentItem("term")
    dlg._refresh_preview()
    assert "10.0.0.1" in dlg.preview.full_text()
    dlg._save()
    from ssh.term_rules_view import stored

    g, p, _on, off = stored("board-1")
    assert g[0]["text"] == "Killed process" and g[0]["payload"] == "dmesg | tail"
    assert (
        "send" in core.rule_actions(g[0])
        and p[0]["text"] == "(bad"
        and off == ["b_err"]
    )
    dlg.deleteLater()


def test_rules_dialog_from_selection(view, clean_rules_settings):
    from ssh.term_rules_view import TermRulesDialog

    dlg = TermRulesDialog(view, new_text="brcmfmac")
    assert (
        dlg.lists["global"][-1]["text"] == "brcmfmac"
        and dlg.ed_text.text() == "brcmfmac"
    )
    dlg.deleteLater()


def test_toolbar_and_context_menu(view):
    from PyQt6.QtWidgets import QMenu

    from ssh.term_rules_view import TermRulesBar

    bar = TermRulesBar(view)
    assert bar.btn_marks.text() == "0" and not bar.btn_next.isEnabled()
    view.feed(b"a\r\nb\r\n")
    view.add_marker(0, "a")
    assert bar.btn_marks.text() == "1" and bar.btn_next.isEnabled()
    m = QMenu()
    view.rules.extend_menu(m, 1)
    texts = [a.text() for a in m.actions()]
    assert any("тригери" in t for t in texts)
    bar.deleteLater()


def test_view_overlay_columns_with_wide_chars(view, clean_rules_settings):
    _set_rules(
        clean_rules_settings,
        view,
        [core.new_rule(text="ERROR", style="err", case=True)],
    )
    view.feed("中文 ERROR\r\n".encode())
    row = view._row(len(view.screen.scrollback))
    overlay = view.rules.row_overlay(row, 80)
    assert sorted(overlay) == [5, 6, 7, 8, 9]  # кожен ієрогліф займає два стовпчики


# --------------------------------------------------------------------- безпека шаблонів і команд
@pytest.mark.parametrize(
    "pattern",
    [r"(a+)+$", r"(\w+\s?)*$", r"(.*a){10}", r"(a|b)\1", r"(?=(x+)+)y", "a" * 301],
)
def test_dangerous_patterns_rejected(pattern):
    rule = core.new_rule(cond="regex", text=pattern, style="err", action="notify")
    assert core.rule_error(rule) and core.compile_rule(rule) is None
    assert not core.Highlighter([rule]) and not core.TriggerEngine([rule])


def test_safe_patterns_and_builtins_allowed():
    for pattern in (
        r"(?::[0-9a-f]{2}){5}",
        r"make.*Error",
        r"((a|b)+)?x",
        r"\d+\.\d+\.\d+\.\d+",
    ):
        assert core.pattern_problem(pattern) == "", pattern
    for rule in core.builtin_rules() + [core.preset_rule(k) for k in core.PRESETS]:
        assert core.rule_error(rule) == "" and core.compile_rule(rule) is not None
    assert (
        core.compile_rule(core.new_rule(text="x" * 400)) is None
    )  # і простий текст має межу


def test_block_cap_checks_only_tail_of_huge_chunk():
    e = _engine(core.new_rule(text="MARK", action="notify", cooldown=0))
    huge = b"MARK early\n" + b"y\n" * (core.MAX_BLOCK_CHARS // 2 + 10) + b"MARK late\n"
    fires = e.feed(huge)
    assert [f.line for f in fires] == ["MARK late"]


def test_partial_with_unfinished_escape():
    e = _engine(
        core.new_rule(cond="regex", text=r"login:\s*$", action="notify", cooldown=0)
    )
    fires = e.feed(b"board login: \x1b[")  # решта \x1b[0m прийде наступним пакетом
    assert len(fires) == 1 and fires[0].line == "board login: "
    assert e.feed(b"0m") == []


def test_show_controls_and_forget():
    assert (
        core.show_controls("ls\r\n\x03\x7f\x1c") == "ls[Enter][LF][Ctrl+C][Del][0x1C]"
    )
    clock = FakeClock()
    rule = core.new_rule(text="go", action="send", payload="x", cooldown=60, once=True)
    e = _engine(rule, clock=clock)
    assert len(e.feed(b"go\r\n")) == 1
    e.forget(rule)  # користувач відмовився — cooldown і «лише раз» не витрачено
    assert len(e.feed(b"go\r\n")) == 1


class _FakeBox:
    """Замість модального MessageBox: запам'ятовує стан кнопок і повертає заданий результат."""

    result = True
    seen: ClassVar[list] = []

    def __init__(self, title, content, parent=None):
        from PyQt6.QtCore import QObject
        from qfluentwidgets import PushButton

        self._obj = QObject()
        self.yesButton, self.cancelButton = PushButton(), PushButton()
        self.content = content

    def exec(self):
        _FakeBox.seen.append(
            (self.content, self.yesButton.isEnabled(), self.cancelButton.isDefault())
        )
        return _FakeBox.result


@pytest.fixture
def fake_box(monkeypatch):
    from PyQt6.QtCore import QObject, QTimer

    from ssh import term_rules_view

    class Box(_FakeBox, QObject):
        def __init__(self, title, content, parent=None):
            QObject.__init__(self)
            _FakeBox.__init__(self, title, content, parent)

    monkeypatch.setattr(term_rules_view, "MessageBox", Box)
    monkeypatch.setattr(
        QTimer, "singleShot", lambda _ms, fn: fn()
    )  # підтвердження — одразу
    _FakeBox.seen = []
    _FakeBox.result = True
    return _FakeBox


def test_confirm_dialog_safe_defaults(view, clean_rules_settings, fake_box):
    rule = core.new_rule(text="Hit any key", action="send", payload="\\x03", cooldown=0)
    _set_rules(clean_rules_settings, view, [rule])
    sent = []
    view.send_bytes.connect(sent.append)
    fake_box.result = False
    view.feed(b"Hit any key to stop autoboot\r\n")
    content, yes_enabled, cancel_default = fake_box.seen[-1]
    assert "[Ctrl+C][Enter]" in content and not yes_enabled and cancel_default
    assert (
        sent == [] and rule["id"] not in view.rules.engine.last
    )  # відмова не витратила cooldown
    fake_box.result = True
    view.feed(b"Hit any key to stop autoboot\r\n")
    assert sent == [b"\x03\r"]


def test_confirm_skipped_after_reconnect_or_disconnect(
    view, clean_rules_settings, monkeypatch
):
    from ssh import term_rules_view

    rule = core.new_rule(text="prompt", action="send", payload="root", cooldown=0)
    _set_rules(clean_rules_settings, view, [rule])
    sent, queued = [], []
    view.send_bytes.connect(sent.append)
    monkeypatch.setattr(
        term_rules_view.QTimer, "singleShot", lambda _ms, fn: queued.append(fn)
    )
    monkeypatch.setattr(
        term_rules_view, "MessageBox", lambda *a: pytest.fail("діалог не мав з'явитись")
    )
    view.feed(b"prompt\r\n")
    view.reset()  # нове підключення до того, як підтвердження показалось
    queued.pop()()
    view.connected_cb = lambda: False
    view.feed(b"prompt\r\n")
    assert queued == [] and sent == []


def test_profile_rules_follow_rename_and_delete(
    view, clean_rules_settings, monkeypatch
):
    from ssh import profiles_io, secrets_store

    # перейменування прибирає пароль старого профілю з системного сховища — у тесті його не чіпаємо
    monkeypatch.setattr(secrets_store, "delete_password", lambda name: None)

    profiles_io.upsert("board-1", {"host": "10.0.0.2", "username": "root"})
    clean_rules_settings.update(
        ssh_term_rules_builtin=False,
        ssh_term_rules_profiles={"board-1": [core.new_rule(text="b", style="ok")]},
    )
    assert len(view.rules.highlighter.rules) == 1
    profiles_io.upsert(
        "board-2", {"host": "10.0.0.2", "username": "root"}, old_name="board-1"
    )
    assert list(clean_rules_settings.get("ssh_term_rules_profiles")) == ["board-2"]
    view.profile_name_cb = lambda: "board-2"  # вкладка теж перейменувала підключення
    view.grab()
    assert len(view.rules.highlighter.rules) == 1
    profiles_io.delete(["board-2"])
    assert clean_rules_settings.get("ssh_term_rules_profiles") == {}
    assert not view.rules.highlighter
