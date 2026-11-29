"""Довідник: статті, шпаргалки, нотатки, пошук, підсвітка, сторінка."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# модулі імпортуються в фікстурі, а не під час збору тестів: core.ui ініціалізує налаштування,
# і ранній імпорт зафіксував би справжню теку даних для інших тестів
lib = None


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    global lib
    from reference import library
    lib = library
    monkeypatch.setattr(lib, "data_file", lambda name: str(tmp_path / name))


@pytest.mark.parametrize("lang", ["uk", "en"])
def test_articles_load_with_metadata(lang):
    arts = lib.load_articles(lang)
    assert len(arts) >= 14
    for a in arts:
        assert a.title and a.category and a.tags, a.id
        assert "<!--" not in a.body
    # обидві мови мають однаковий набір статей
    assert [a.id for a in lib.load_articles("uk")] == [a.id for a in lib.load_articles("en")]


def test_search_ranks_and_requires_all_words():
    arts = lib.load_articles("uk")
    res = lib.search("i2c адреса", arts, lib.builtin_snippets(), [])
    assert res and res[0][2].id == "02-i2c"
    assert lib.search("i2c zzzznotfound", arts, [], []) == []
    res = lib.search("dd", [], lib.builtin_snippets(), [])
    assert any("dd if=" in r[2].code for r in res)
    assert lib.search("BOOT0", arts, [], [])[0][2].id == "06-stm32"


def test_placeholders_and_fill():
    code = "sudo dd if=<image.img> of=/dev/<sdX> bs=4M\ncat <<'EOF' >> f\nx\nEOF\na <b> <b>"
    assert lib.placeholders(code) == ["image.img", "sdX", "b"]
    assert lib.fill("esptool.py -p <port> flash <port>", {"port": "/dev/ttyUSB0"}) == \
        "esptool.py -p /dev/ttyUSB0 flash /dev/ttyUSB0"
    assert lib.fill("x <port>", {"port": ""}) == "x <port>"
    for s in lib.builtin_snippets():
        assert s.title and s.code and s.lang in ("bash", "python", "c")


def test_user_snippets_and_notes_roundtrip():
    s = lib.new_snippet("Мої", "flash", "bash", "echo 1")
    lib.save_user_snippets([s] + lib.builtin_snippets()[:2])     # вбудовані не зберігаються
    got = lib.user_snippets()
    assert [(x.title, x.code) for x in got] == [("flash", "echo 1")]
    n = lib.new_note("плата", "# Нотатка\nUART3 = ttyS3")
    lib.save_notes([n])
    assert lib.load_notes()[0].text.endswith("ttyS3")
    assert lib.search("ttys3", [], [], lib.load_notes())


def test_highlight_spans():
    from reference.highlight import spans
    kinds = {k for _s, _l, k in spans('sudo dd if=<img> of=/dev/sdX # comment "x"', "bash")}
    assert not any(s == 8 for s, _l, k in spans("sudo dd if=<img>", "bash") if k == "kw")   # if= — не ключове слово
    assert {"kw", "ph", "com"} <= kinds
    c = spans("#include <stdio.h>\nstatic int x = 0x10; // c", "c")
    assert any(k == "pre" for *_x, k in c) and any(k == "num" for *_x, k in c)
    assert any(k == "kw" for *_x, k in spans("def f(): return None", "py"))


def test_page_build_search_and_terminal(qtbot=None):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from reference.page import ReferencePage
    p = ReferencePage()
    assert p.tabs.count() == 3 and p.tree_a.topLevelItemCount() > 3
    assert "UART" in p.view_a.toPlainText()
    sent = []
    p.send_to_terminal.connect(lambda c, r: sent.append((c, r)))
    p.search.setText("esptool erase")
    counts = p.apply_search()
    assert counts[1] >= 1 and counts[0] >= 1
    p.tabs.setCurrentIndex(1)
    p._ph_edits["port"].setText("/dev/ttyUSB0")
    assert p.filled_code() == "esptool.py -p /dev/ttyUSB0 erase_flash"
    p.search.setText("")
    p.apply_search()
    p._snippet_from("ls -la /dev")
    assert p.mine and p.mine[0].code == "ls -la /dev" and lib.user_snippets()
    p._new_note()
    p.n_edit.setPlainText("# Моя плата\nIP 10.0.0.5")
    p._save_notes()
    assert lib.load_notes()[0].title == "Моя плата"
    p.search.setText("моя плата")
    assert p.apply_search()[2] == 1
    p.shutdown()
    app.processEvents()
