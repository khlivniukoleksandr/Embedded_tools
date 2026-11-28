"""Переклад інтерфейсу: каталог повний, плейсхолдери збігаються, пов'язані рядки узгоджені."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "i18n"))
import extract  # noqa: E402

from core import i18n  # noqa: E402

CATALOG = json.load(open(os.path.join(ROOT, "i18n", "en.json"), encoding="utf-8"))


@pytest.fixture
def english():
    prev = i18n.LANG
    i18n.load("en")
    yield
    i18n.load(prev)


def test_catalog_covers_code_and_placeholders_match():
    missing, bad = extract.check(CATALOG, extract.messages())
    assert not missing, f"неперекладені: {missing[:10]}"
    assert not bad, f"плейсхолдери: {bad[:10]}"


def test_edge_whitespace_preserved():
    # рядки клеяться ("Підключено: " + порт) — пробіли по краях мають зберігатися
    for k, v in CATALOG.items():
        assert (k[:1].isspace(), k[-1:].isspace()) == (v[:1].isspace(), v[-1:].isspace()), (k, v)


def test_no_cyrillic_left_in_english():
    allowed = {"Українська"}
    for k, v in CATALOG.items():
        if any(a in v for a in allowed) or "Comment[uk]" in v:
            continue
        bare = extract.PLACEHOLDER.sub("", v)   # імена плейсхолдерів ({W (повзунок)}) лишаються як у коді
        assert not any("Ѐ" <= ch <= "ӿ" for ch in bare), (k, v)


def test_related_strings_consistent(english):
    _T = i18n._T
    # перевірки, що шукають підрядок одного перекладу в іншому
    assert _T("5 В вихід") in _T("5 В вихід!")
    assert _T("Підключено: ").strip() in i18n._TF("Підключено: {0}", "x")
    # ssh/workspace.py фарбує журнал за префіксом: text.startswith(_T("[ПОМИЛКА")) тощо
    for pre in ("[ПОМИЛКА", "[УСПІХ", "[СИСТЕМА"):
        for k, v in CATALOG.items():
            if k.startswith(pre):
                assert v.startswith(_T(pre)), (k, v)
    # там же: _T("підключено") / _T("[безпека]") шукаються в text.lower()
    for k in ("підключено", "відновлено", "[безпека]"):
        assert _T(k) == _T(k).lower()
    assert _T("помилка авторизації") in _T("○ помилка авторизації")


def test_tf_formats_and_falls_back(english):
    assert i18n._TF("Підключено: {0}", "COM3") == "Connected: COM3"
    assert i18n._TF("неіснуючий рядок {0}", 5) == "неіснуючий рядок 5"
    assert i18n._T("неіснуючий рядок") == "неіснуючий рядок"


def test_resolve_language(monkeypatch):
    monkeypatch.setenv("EDT_LANG", "en")
    assert i18n.resolve_language("uk") == "en"
    monkeypatch.delenv("EDT_LANG")
    assert i18n.resolve_language("uk") == "uk"
    monkeypatch.setenv("LANG", "uk_UA.UTF-8")
    monkeypatch.setenv("LC_ALL", "")
    assert i18n.resolve_language("auto") == "uk"


def test_english_ui_smoke(tmp_path):
    """Усі сторінки англійською (UI smoke в окремому процесі, бо мова фіксується при імпорті)."""
    if os.environ.get("EDT_LANG") == "en":
        pytest.skip("уже в англійському прогоні")
    env = dict(os.environ, EDT_LANG="en", QT_QPA_PLATFORM="offscreen", PYTHONPATH="")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        os.path.join(ROOT, "tests", "test_ui_smoke.py")],
                       env=env, capture_output=True, text=True, timeout=600, cwd=ROOT)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
