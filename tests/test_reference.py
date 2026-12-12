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
    assert len(arts) >= 30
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


def test_page_build_search_and_terminal(qapp):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from PyQt6.QtCore import QUrl
    from reference.page import ReferencePage
    p = ReferencePage()
    sent = []
    p.send_to_terminal.connect(lambda c, r: sent.append((c, r)))
    assert p.tabs.count() == 4 and p.tree_a.topLevelItemCount() > 3
    assert "UART" in p.view_a.toPlainText()          # огляд зі списком статей
    p.open_article("05-esp32")
    assert "esptool" in p.view_a.toPlainText() and p._article_codes
    p._on_link(QUrl("act:run:0"))
    p._toggle_favorite()
    assert "05-esp32" in lib.load_state()["favorites"]
    p._on_link(QUrl("article:02-i2c"))
    assert p._cur_article.id == "02-i2c"
    assert sent and sent[0][1] is True and "chip_id" in sent[0][0]
    p._go_back()
    assert p._cur_article.id == "05-esp32"
    p.show_home()
    assert p._cur_article is None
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


def test_render_article_blocks_and_actions():
    from reference import render
    t = render.theme(True)
    md = ("# Заголовок\n<!-- category: Інтерфейси; tags: a b; summary: Коротко про все -->\n\n"
          "## Перший\nрядок 1\nрядок **2** з `кодом` і [посиланням](article:02-i2c)\n\n"
          "## Другий\n| A | B |\n|---|---|\n| 1 | <x> |\n\n"
          "```bash\nls -la   # список\n```\n\n"
          "## Третій\n> [!WARNING]\n> Не подавайте 5 В\n\n- один\n  - вкладений\n1. перший\n")
    a = lib.parse_article("t", md)
    assert a.summary == "Коротко про все" and a.tags == ["a", "b"] and a.category == "Інтерфейси"
    html, codes = render.render_article(a, t, related=[], prev=None, nxt=None)
    assert codes == ["ls -la   # список"]
    assert 'href="act:run:0"' in html and 'href="act:copy:0"' in html
    assert 'href="article:02-i2c"' in html and 'name="s3"' in html and 'href="#s1"' in html   # зміст
    assert "&lt;x&gt;" in html and "Заголовок" in html and "Коротко про все" in html
    assert "<ul" in html and "<ol" in html and "<th" in html
    html2, _c = render.render_article(a, t, actions=False)
    assert "act:run" not in html2
    assert [n for n, _h in render.toc(md)] == [1, 2, 3]
    assert render.reading_minutes(md) >= 1
    from reference.page import _strip_comments
    assert _strip_comments("# коментар\nls -la   # список\necho '#x'") == "ls -la\necho '#x'"


@pytest.mark.parametrize("lang", ["uk", "en"])
def test_all_articles_render_and_have_summaries(lang):
    from reference import render
    arts = lib.load_articles(lang)
    for a in arts:
        assert a.summary, a.id
        html, _c = render.render_article(a, render.theme(False), related=render.related_articles(a, arts))
        assert a.title.split(":")[0] in html
        assert "```" not in html and "**" not in html, a.id      # уся розмітка розібрана
    home = render.render_home(arts, render.theme(True), 10, [arts[0].id], [arts[1].id])
    assert all(f'article:{a.id}"' in home for a in arts)


def test_reading_state_roundtrip():
    st = lib.load_state()
    assert st == {"favorites": [], "recent": [], "zoom": 1}
    st["favorites"].append("02-i2c")
    lib.save_state(st)
    assert lib.load_state()["favorites"] == ["02-i2c"]


@pytest.mark.parametrize("lang", ["uk", "en"])
def test_article_links_and_categories(lang):
    import re
    from reference import render
    arts = lib.load_articles(lang)
    ids = {a.id for a in arts}
    assert len(arts) >= 30
    for a in arts:
        for target in re.findall(r"\]\(article:([\w-]+)\)", a.body):
            assert target in ids, (a.id, target)
        assert render.category_icon(a.category) != "📄", (a.id, a.category)
        assert ";" not in a.summary


# ------------------------------------------------------------------ калькулятори, розпіновки, майстри, свої статті
def test_wizards_consistent_and_urls_sanitized():
    from reference import troubleshoot as ts
    assert ts.lint() == []
    assert ts.parse_url("ts:flash/chip,esp_port,bogus,esp_err") == ("flash", ["chip", "esp_port"])
    assert ts.parse_url("ts:nope") == (None, [])
    assert ts.parse_url("ts:i2c")[1] == ["scan"]
    from reference import render
    t = render.theme(True)
    html, _c = ts.render_wizard("flash", ["chip"], t, lib.load_articles())
    assert "ts:flash/chip,esp_port" in html and "ts:flash/chip,stm_how" in html
    html, codes = ts.render_wizard("flash", ["chip", "esp_port", "esp_err", "perm"], t, lib.load_articles())
    assert "dialout" in html and codes and 'href="article:11-linux"' in html
    for wid, w in ts.WIZARDS.items():            # кожне посилання «докладніше» веде на існуючу статтю
        ids = {a.id for a in lib.load_articles()}
        for n in w["nodes"].values():
            assert set(n.get("see", [])) <= ids, (wid, n.get("see"))


def test_context_hints_match_and_cooldown(qapp):
    from core import hints
    from reference import troubleshoot as ts
    assert hints.match("A fatal error occurred: Failed to connect to ESP32: No serial data received.")[0].startswith(
        "ts:flash/")
    assert hints.match("avrdude: stk500_recv(): programmer is not responding")[0].endswith("avr_sync")
    assert hints.match("all good, temp=24.5") is None
    for _rx, url, _t, _w in hints.RULES:          # кожна підказка відкриває реальний крок майстра
        wid, path = ts.parse_url(url)
        assert wid and url in (f"ts:{wid}", ts.url(wid, path)), url
    got = []
    h = hints.hub()
    h.suggest.connect(lambda *a: got.append(a))
    h._last.clear()
    hints.check("Wrong boot mode detected (0x13)")
    hints.check("Wrong boot mode detected (0x13)")
    assert len(got) == 1


def test_directives_calcs_and_pinouts(qapp):
    from reference import pinouts, render
    from reference.calc_panel import calcs, compute
    t = render.theme(False)
    md = "# T\n\n:::pinout pico\n\n## A\n:::calc div\n\n:::wizard i2c\n\n:::calc nope\n"
    assert render.directives(md, "calc") == ["div", "nope"]
    html, _c = render.render_body(md, t, with_toc=True)
    assert 'src="pinout:pico@light"' in html and 'href="calc:div"' in html and 'href="ts:i2c"' in html
    for key, c in calcs().items():                # усі калькулятори рахуються з типовими значеннями
        rows, _note = compute(key, {i[0]: i[2] for i in c["inputs"]})
        assert rows, key
    rows, _n = compute("stepper", {"drv": "drv8825", "i": "1.5", "pct": "100", "rs": ""})
    assert any("0.750" in r[1] for r in rows)     # DRV8825: Vref = I / 2
    for bid in pinouts.BOARDS:
        img = pinouts.render_image(bid)
        assert img is not None and img.width() > 600
        for side in ("left", "right"):
            for i in range(len(pinouts.BOARDS[bid][side])):
                assert pinouts.tooltip(pinouts.BOARDS[bid], side, i)
    assert len(pinouts.BOARDS["rpi-40"]["left"]) == len(pinouts.BOARDS["pico"]["right"]) == 20
    assert pinouts.pin_category("GND", []) == "gnd" and pinouts.category("I2C1 SDA") == "i2c"
    # усі директиви у вбудованих статтях посилаються на існуюче
    from reference import troubleshoot as ts
    for lang in ("uk", "en"):
        for a in lib.load_articles(lang):
            assert set(render.directives(a.body, "calc")) <= set(calcs()), a.id
            assert set(render.directives(a.body, "pinout")) <= set(pinouts.BOARDS), a.id
            assert set(render.directives(a.body, "wizard")) <= set(ts.WIZARDS), a.id


def test_page_wizard_pinout_calc_and_own_article(qapp):
    from PyQt6.QtCore import QUrl
    from reference.page import ReferencePage
    p = ReferencePage()
    p.open_article("16-adc")
    assert p.calc_panel.keys == ["adc", "div"]
    p._on_link(QUrl("ts:flash/chip,esp_port"))
    assert p._cur_article is None and "esptool" in p.view_a.toPlainText()
    p._on_link(QUrl("ts:flash/chip,esp_port,esp_err,perm"))
    p._go_back()
    assert p._cur_loc == "ts:flash/chip,esp_port"
    p._go_back()
    assert p._cur_article.id == "16-adc"
    p._on_link(QUrl("pinout:bluepill"))
    assert p.tabs.currentIndex() == 3 and p.pin_view.bid == "bluepill"
    p.new_article()
    nid = p._cur_note.id
    assert p.tabs.currentIndex() == 2 and any(a.id == "my:" + nid for a in p.articles)
    p.n_title.setText("Мій модуль")
    p.n_edit.setPlainText("Опис\n\n## Розділ\n:::calc led\n")
    p._save_notes()
    saved = next(n for n in lib.load_notes() if n.id == nid)
    assert saved.article and saved.title == "Мій модуль" and saved.category
    p._open_note_article()
    assert p._cur_article.own and p.calc_panel.keys == ["led"] and not p.b_edit.isHidden()
    p._edit_own()
    assert p.tabs.currentIndex() == 2 and p._cur_note.id == nid
    p.n_is_article.setChecked(False)
    assert not any(a.id == "my:" + nid for a in p.articles)
    p.shutdown()


def test_page_outline_tree_state_and_theme(qapp):
    """Зміст «На цій сторінці» з підсвіткою розділу, згортання категорій із запам'ятовуванням, зміна теми."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    from core.app_settings import settings
    from reference.page import ReferencePage
    p = ReferencePage()
    p.resize(1400, 900)
    p.show()
    QApplication.processEvents()
    tops = {p.tree_a.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole + 1): p.tree_a.topLevelItem(i)
            for i in range(p.tree_a.topLevelItemCount())}
    drones = tops["Дрони"]
    assert drones.text(1) == str(drones.childCount()) and not drones.isExpanded()   # спершу все згорнуто
    p.open_article("44-mavlink")
    assert drones.isExpanded() and "Дрони" in lib.load_state()["open_cats"]
    assert p.outline_box.isVisible() and p.outline.count() == 6
    assert 'href="#s1"' not in p.view_a.toHtml()          # зміст — збоку, а не в тексті
    pos = dict((n, y) for y, n in p._anchor_positions())
    assert list(pos) == [f"s{i}" for i in range(1, 7)]
    p.view_a.verticalScrollBar().setValue(int(pos["s4"]))
    assert p.outline.currentItem().data(Qt.ItemDataRole.UserRole) == "s4" and p.progress.value() > 0
    p._outline_clicked(p.outline.item(1))
    assert p.view_a.verticalScrollBar().value() > 0
    p.b_outline.setChecked(False)
    p._toggle_outline()
    assert not p.outline_box.isVisible() and lib.load_state()["outline"] is False
    p._tree_clicked(drones, 0)                            # клік по категорії згортає її
    assert not drones.isExpanded() and "Дрони" not in lib.load_state()["open_cats"]
    p._expand_all(True)
    assert all(t.isExpanded() for t in tops.values() if t.childCount())
    old = settings.get("theme")
    try:
        settings.update(theme="light" if old != "light" else "dark")
        assert p._style_sig[0] == (settings.get("theme") != "light")
        assert p._cur_article.id == "44-mavlink"           # відкрита стаття перемальована в новій темі
    finally:
        settings.update(theme=old)
    p.shutdown()
