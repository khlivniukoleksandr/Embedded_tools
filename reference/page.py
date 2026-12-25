"""Розділ «Довідник»: статті, шпаргалки команд (з підстановкою <параметрів> і вставкою в термінал), нотатки."""
from core.i18n import _T, _TF
import re
import time

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QTextCharFormat, QTextCursor, QTextDocument
from PyQt6.QtWidgets import (QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QListWidget,
                             QListWidgetItem, QPlainTextEdit, QProgressBar, QScrollArea, QSplitter, QStackedWidget,
                             QTabWidget, QTextBrowser, QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (CheckBox, ComboBox, EditableComboBox, FluentIcon as FIF, LineEdit, PrimaryPushButton,
                            PushButton, SearchLineEdit, TransparentToolButton)

from core.app_settings import settings
from core.theme import color, mix, qcolor
from core.ui import PageHeader, copy_text, is_dark, mono_font
from . import library as lib
from . import pinouts, render
from . import troubleshoot as ts
from .calc_panel import CalcPanel
from .highlight import CodeHighlighter

ROLE = Qt.ItemDataRole.UserRole
HOME = "__home__"
READ_WIDTH = 860        # ширина колонки тексту статті, px
OUTLINE_MIN = 3         # панель «На цій сторінці» — для статей із щонайменше стількома розділами
OUTLINE_ROOM = 860      # мінімальна ширина аркуша (без калькуляторів) для змісту збоку; вужче — зміст у тексті
CALC_W = 320            # ширина колонки калькуляторів, px
# іконки категорій у дереві (емодзі з render.CATEGORY_ICONS лишаються для HTML і палітри команд)
CATEGORY_FLUENT = {
    "Інтерфейси": FIF.CONNECT, "Interfaces": FIF.CONNECT,
    "Мікроконтролери": FIF.IOT, "Microcontrollers": FIF.IOT,
    "Одноплатні комп'ютери": FIF.TILES, "Single-board computers": FIF.TILES,
    "Електроніка": FIF.DEVELOPER_TOOLS, "Electronics": FIF.DEVELOPER_TOOLS,
    "Програмне": FIF.CODE, "Software": FIF.CODE,
    "Мережі": FIF.GLOBE, "Networking": FIF.GLOBE,
    "Протоколи": FIF.SEND, "Protocols": FIF.SEND,
    "Налагодження": FIF.SEARCH, "Debugging": FIF.SEARCH,
    "Живлення": FIF.POWER_BUTTON, "Power": FIF.POWER_BUTTON,
    "Датчики": FIF.SPEED_MEDIUM, "Sensors": FIF.SPEED_MEDIUM,
    "Embedded Linux": FIF.COMMAND_PROMPT,
    "ROS 2": FIF.ROBOT,
    "Дрони": FIF.AIRPLANE, "Drones": FIF.AIRPLANE,
    "Мої статті": FIF.EDIT, "My articles": FIF.EDIT,
}


def _rgba(color, alpha):
    c = QColor(color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha})"


def _pane_qss(t):
    """Картка-«аркуш», на якій лежить стаття з панеллю інструментів."""
    return (f"QFrame#refPane {{ background: {t['page']}; border: 1px solid {t['border']}; border-radius: 10px; }}"
            f"QFrame#refBar {{ background: transparent; border: none; border-bottom: 1px solid {t['border']};"
            f" border-radius: 0px; }}"
            f"QLabel#refCrumb {{ color: {t['muted']}; background: transparent; border: none; }}"
            f"QLabel#refSide {{ color: {t['muted']}; background: transparent; border: none; font-weight: 600;"
            f" font-size: 11px; letter-spacing: 1px; padding: 4px 8px 2px 8px; }}"
            f"QProgressBar#refProgress {{ background: transparent; border: none; min-height: 2px; max-height: 2px;"
            f" border-radius: 0px; }}"
            f"QProgressBar#refProgress::chunk {{ background: {t['accent']}; border-radius: 0px; }}")


def _side_qss(t):
    """Списки ліворуч (статті, шпаргалки, нотатки) і зміст праворуч — без рамок, з м'яким виділенням."""
    sel = _rgba(t["accent"], 0.22)
    hover = _rgba(t["text"], 0.06)
    return (f"QTreeWidget, QListWidget {{ background: transparent; border: none; outline: 0; color: {t['text']};"
            f" show-decoration-selected: 0; }}"
            f"QTreeWidget::item, QListWidget::item {{ padding: 4px 6px; border: none; border-radius: 6px;"
            f" margin: 1px 0px; }}"
            f"QTreeWidget::item:hover, QListWidget::item:hover {{ background: {hover}; }}"
            f"QTreeWidget::item:selected, QListWidget::item:selected {{ background: {sel}; color: {t['heading']}; }}"
            # у дереві виділення малюється окремими шматками (відступ, колонка назви, колонка лічильника) —
            # без заокруглень вони зливаються в одну смугу
            f"QTreeWidget::item {{ border-radius: 0px; margin: 0px; padding: 5px 6px; }}"
            f"QTreeWidget::branch {{ background: transparent; }}")


def _side_pane_qss(t):
    return (f"QFrame#refSidePane {{ background: {_rgba(t['text'], 0.025)}; border: 1px solid {t['border']};"
            f" border-radius: 10px; }}")


def _strip_comments(code):
    """Для вставки в термінал: без рядків-коментарів і хвостових « # …» (там пояснення, не команди)."""
    out = []
    for ln in code.split("\n"):
        if ln.lstrip().startswith("#"):
            continue
        out.append(re.sub(r"\s{2,}#\s.*$", "", ln).rstrip())
    return "\n".join(x for x in out if x.strip())


class ArticleView(QTextBrowser):
    """Текст статті вузькою колонкою по центру — як у журналі, а не на всю ширину монітора."""

    def loadResource(self, typ, url):
        u = url.toString()
        if u.startswith("pinout:"):            # картинка розпіновки малюється на льоту: pinout:<плата>@dark|light
            bid, _s, th = u[7:].partition("@")
            img = pinouts.render_image(bid, dark=th != "light")
            if img is not None:
                return img
        return super().loadResource(typ, url)

    def apply_theme(self, t):
        self.setStyleSheet(f"QTextBrowser {{ background: transparent; color: {t['text']}; border: none; }}")
        self.viewport().setStyleSheet(f"background: {t['page']}; color: {t['text']}; border-radius: 10px;")

    def resizeEvent(self, e):
        m = max(0, (self.width() - READ_WIDTH) // 2)
        self.setViewportMargins(m, 0, m, 0)
        super().resizeEvent(e)
LANGS = (("bash", "Bash / shell"), ("python", "Python"), ("c", "C / C++"))


def _mark_matches(view, query):
    """Підсвітити всі збіги слів запиту у QTextEdit і прокрутити до першого."""
    sels = []
    first = None
    for tok in lib.tokens(query):
        cur = view.document().find(tok, 0)
        while not cur.isNull():
            s = QTextEdit.ExtraSelection()
            s.cursor = cur
            fmt = QTextCharFormat()
            fmt.setBackground(QColor(mix(color("surface"), color("warning"), 0.45)))
            fmt.setForeground(QColor(color("text")))
            s.format = fmt
            sels.append(s)
            if first is None or cur.position() < first.position():
                first = QTextCursor(cur)
            cur = view.document().find(tok, cur)
    view.setExtraSelections(sels)
    if first is not None:
        view.setTextCursor(first)
        view.ensureCursorVisible()
    return len(sels)


class ReferencePage(QWidget):
    notify = pyqtSignal(str, str, str)
    send_to_terminal = pyqtSignal(str, bool)     # команда, виконати одразу

    def __init__(self, parent=None):
        super().__init__(parent)
        self.builtin_articles = lib.load_articles()
        self.notes = lib.load_notes()
        self.articles = self.builtin_articles + lib.note_articles(self.notes)
        self._own_sig = self._own_signature()
        self.snippets = lib.builtin_snippets()
        self.mine = lib.user_snippets()
        self.state = lib.load_state()
        self._query = ""
        self._cur_snippet = None
        self._cur_note = None
        self._ph_edits = {}
        self._shown_articles = self.articles

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        head = PageHeader("📚", _T("Довідник"),
                          _T("Шпаргалки по інтерфейсах, платах і командах; ваші фрагменти коду й нотатки. "
                             "Команди можна одразу вставити в SSH-термінал."))
        root.addWidget(head)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(_T("Пошук по статтях, командах і нотатках (наприклад: i2c адреса, dd, BOOT0)"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._restart_search)
        root.addWidget(self.search)
        self._search_timer = QTimer(self, singleShot=True, interval=180)
        self._search_timer.timeout.connect(self.apply_search)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_articles(), FIF.LIBRARY.icon(), "")
        self.tabs.addTab(self._build_snippets(), FIF.COMMAND_PROMPT.icon(), "")
        self.tabs.addTab(self._build_notes(), FIF.EDIT.icon(), "")
        self.tabs.addTab(self._build_pinouts(), FIF.PIN.icon(), _T("Розпіновки"))
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)
        self._style_sig = (is_dark(), settings.get("accent"))
        self._restyle()
        # метод, а не lambda: PyQt від'єднає його разом зі сторінкою
        settings.changed.connect(self._on_settings_changed)
        self.apply_search()
        self._select_first(self.tree_s)
        self.show_home()

    # Слоти замість lambda у connect: lambda тримає сильне посилання на сторінку, і та переживає тест/закриття,
    # а потім руйнується посеред чужої обробки подій (на macOS — segfault). Зв'язаний метод PyQt від'єднає сам.
    def _restart_search(self, *_):
        self._search_timer.start()

    def _on_tab_changed(self, i):
        if i == 3:
            self.pin_view.set_dark(is_dark())

    def _expand_all_on(self, *_):
        self._expand_all(True)

    def _expand_all_off(self, *_):
        self._expand_all(False)

    def _on_article_current(self, cur, _prev=None):
        self._show_article(cur)

    def _on_item_expanded(self, it):
        self._remember_expanded(it, True)

    def _on_item_collapsed(self, it):
        self._remember_expanded(it, False)

    def _zoom_out(self, *_):
        self._zoom(-1)

    def _zoom_in(self, *_):
        self._zoom(+1)

    def _on_snippet_current(self, cur, _prev=None):
        self._show_snippet(cur)

    def _new_snippet(self, *_):
        self._snippet_from("")

    def _on_snippet_lang(self, *_):
        self._hl.set_lang(self.s_lang.currentData())

    def _copy_filled(self, *_):
        copy_text(self.filled_code())
        self.notify.emit(_T("Довідник"), _T("Скопійовано"), "success")

    def _insert_filled(self, *_):
        self.send_to_terminal.emit(self.filled_code(), False)

    def _run_filled(self, *_):
        self.send_to_terminal.emit(self.filled_code(), True)

    def _on_note_current(self, cur, _prev=None):
        self._show_note(cur)

    # ================================================================ статті
    def _build_articles(self):
        w = QSplitter()
        w.setChildrenCollapsible(False)
        left = QFrame()
        left.setObjectName("refSidePane")
        self._side_panes = [left]
        ll = QVBoxLayout(left)
        ll.setContentsMargins(6, 6, 2, 6)
        ll.setSpacing(2)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        self.side_title = QLabel(_T("СТАТТІ"))
        self.side_title.setObjectName("refSide")
        head.addWidget(self.side_title, 1)
        b_exp = TransparentToolButton(FIF.DOWN)
        b_exp.setToolTip(_T("Розгорнути всі категорії"))
        b_exp.setFixedSize(26, 26)
        b_exp.clicked.connect(self._expand_all_on)
        head.addWidget(b_exp)
        b_col = TransparentToolButton(FIF.UP)
        b_col.setToolTip(_T("Згорнути всі категорії"))
        b_col.setFixedSize(26, 26)
        b_col.clicked.connect(self._expand_all_off)
        head.addWidget(b_col)
        ll.addLayout(head)
        self.tree_a = QTreeWidget()
        self.tree_a.setHeaderHidden(True)
        self.tree_a.setColumnCount(2)
        self.tree_a.header().setStretchLastSection(False)
        self.tree_a.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree_a.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree_a.setMinimumWidth(250)
        self.tree_a.setIndentation(12)
        self.tree_a.setAnimated(True)
        self.tree_a.setUniformRowHeights(True)
        self.tree_a.setSelectionBehavior(QTreeWidget.SelectionBehavior.SelectItems)
        self.tree_a.currentItemChanged.connect(self._on_article_current)
        self.tree_a.itemClicked.connect(self._tree_clicked)
        self.tree_a.itemExpanded.connect(self._on_item_expanded)
        self.tree_a.itemCollapsed.connect(self._on_item_collapsed)
        ll.addWidget(self.tree_a, 1)
        w.addWidget(left)

        right = QFrame()
        right.setObjectName("refPane")
        self._pane = right
        rl = QVBoxLayout(right)
        rl.setContentsMargins(1, 1, 1, 1)
        rl.setSpacing(0)
        barw = QFrame()
        barw.setObjectName("refBar")
        bar = QHBoxLayout(barw)
        bar.setContentsMargins(8, 4, 8, 4)
        bar.setSpacing(2)
        self.b_home = TransparentToolButton(FIF.HOME)
        self.b_home.setToolTip(_T("Огляд усіх статей"))
        self.b_home.clicked.connect(self.show_home)
        bar.addWidget(self.b_home)
        self.b_back = TransparentToolButton(FIF.LEFT_ARROW)
        self.b_back.setToolTip(_T("Назад"))
        self.b_back.clicked.connect(self._go_back)
        bar.addWidget(self.b_back)
        bar.addSpacing(6)
        self.crumb = QLabel("")
        self.crumb.setObjectName("refCrumb")
        bar.addWidget(self.crumb, 1)
        self.b_edit = TransparentToolButton(FIF.EDIT)
        self.b_edit.setToolTip(_T("Редагувати свою статтю"))
        self.b_edit.clicked.connect(self._edit_own)
        self.b_edit.hide()
        bar.addWidget(self.b_edit)
        self.b_outline = TransparentToolButton(FIF.MENU)
        self.b_outline.setCheckable(True)
        self.b_outline.setChecked(self.state.get("outline", True))
        self.b_outline.setToolTip(_T("Показати / сховати зміст «На цій сторінці»"))
        self.b_outline.clicked.connect(self._toggle_outline)
        self.b_outline.hide()
        bar.addWidget(self.b_outline)
        self.b_calc = TransparentToolButton(FIF.DEVELOPER_TOOLS)
        self.b_calc.setCheckable(True)
        self.b_calc.setChecked(self.state.get("calc_panel", True))
        self.b_calc.setToolTip(_T("Показати / сховати калькулятори до статті"))
        self.b_calc.clicked.connect(self._toggle_calc_panel)
        self.b_calc.hide()
        bar.addWidget(self.b_calc)
        self.b_fav = TransparentToolButton(FIF.HEART)
        self.b_fav.setCheckable(True)
        self.b_fav.setToolTip(_T("Додати в обране"))
        self.b_fav.clicked.connect(self._toggle_favorite)
        bar.addWidget(self.b_fav)
        b_minus = TransparentToolButton(FIF.ZOOM_OUT)
        b_minus.setToolTip(_T("Дрібніший шрифт"))
        b_minus.clicked.connect(self._zoom_out)
        bar.addWidget(b_minus)
        b_plus = TransparentToolButton(FIF.ZOOM_IN)
        b_plus.setToolTip(_T("Більший шрифт"))
        b_plus.clicked.connect(self._zoom_in)
        bar.addWidget(b_plus)
        self.b_pdf = TransparentToolButton(FIF.SAVE_AS)
        self.b_pdf.setToolTip(_T("Зберегти статтю в PDF"))
        self.b_pdf.clicked.connect(self._export_pdf)
        bar.addWidget(self.b_pdf)
        rl.addWidget(barw)
        self.progress = QProgressBar()
        self.progress.setObjectName("refProgress")
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1000)
        self.progress.setFixedHeight(2)
        rl.addWidget(self.progress)
        self.view_a = ArticleView()
        self.view_a.setOpenLinks(False)
        self.view_a.setFrameShape(QFrame.Shape.NoFrame)
        self.view_a.anchorClicked.connect(self._on_link)
        self.view_a.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view_a.customContextMenuRequested.connect(self._article_menu)
        self.view_a.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.view_a.verticalScrollBar().rangeChanged.connect(self._on_scroll)
        body = QSplitter()
        body.setChildrenCollapsible(False)
        body.addWidget(self.view_a)
        self.outline_box = QWidget()
        ol = QVBoxLayout(self.outline_box)
        ol.setContentsMargins(4, 10, 6, 6)
        ol.setSpacing(2)
        cap = QLabel(_T("НА ЦІЙ СТОРІНЦІ"))
        cap.setObjectName("refSide")
        ol.addWidget(cap)
        self.outline = QListWidget()
        self.outline.setWordWrap(True)
        self.outline.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.outline.itemClicked.connect(self._outline_clicked)
        ol.addWidget(self.outline, 1)
        self.outline_box.setMinimumWidth(190)
        self.outline_box.setMaximumWidth(260)
        self.outline_box.hide()
        body.addWidget(self.outline_box)
        self.calc_panel = CalcPanel()
        self.calc_panel.hide()
        body.addWidget(self.calc_panel)
        body.setStretchFactor(0, 1)
        rl.addWidget(body, 1)
        w.addWidget(right)
        w.setStretchFactor(1, 1)
        w.setSizes([280, 1000])
        self._article_codes = []
        self._cur_article = None
        self._cur_loc = None
        self._history = []
        self._anchors = None
        self._filling = False
        return w

    # ---------------------------------------------------------------- оформлення
    def _restyle(self):
        """Стилі панелей під поточну тему й акцент; перемалювати відкрите (тема могла змінитися)."""
        t = self._theme()
        self._pane.setStyleSheet(_pane_qss(t))
        for p in self._side_panes:
            p.setStyleSheet(_side_pane_qss(t) + _pane_qss(t))
        side = _side_qss(t)
        for v in (self.tree_a, self.tree_s, self.list_n, self.outline):
            v.setStyleSheet(side)
        for lbl in (self.s_note, self.n_status):
            lbl.setStyleSheet(f"color: {t['muted']};")

    def _on_settings_changed(self):
        sig = (is_dark(), settings.get("accent"))
        if sig == getattr(self, "_style_sig", None):
            return
        self._style_sig = sig
        self._restyle()
        self.pin_view.set_dark(sig[0])
        self._fill_articles(self._shown_articles)
        self._rerender()
        if self.b_preview.isChecked():
            self._toggle_preview(True)

    # ---------------------------------------------------------------- дерево
    def _tree_clicked(self, item, _col):
        """Клік по рядку категорії згортає / розгортає її."""
        if item.data(0, ROLE) is None and item.childCount():
            item.setExpanded(not item.isExpanded())

    def _remember_expanded(self, item, on):
        if self._filling or self._query or item.data(0, ROLE) is not None:
            return
        key = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if not key:
            return
        opened = self.state.setdefault("open_cats", [])
        if on and key not in opened:
            opened.append(key)
        elif not on and key in opened:
            opened.remove(key)
        self._save_state()

    def _expand_all(self, on):
        for i in range(self.tree_a.topLevelItemCount()):
            it = self.tree_a.topLevelItem(i)
            if it.childCount():
                it.setExpanded(on)

    # ---------------------------------------------------------------- зміст і прогрес читання
    def _toggle_outline(self):
        self.state["outline"] = self.b_outline.isChecked()
        self._save_state()
        self._rerender()

    def _outline_fits(self, article):
        """Чи вміститься зміст збоку, не стискаючи колонку тексту (на 1366×768 з калькуляторами — ні)."""
        room = self._pane.width()
        if article is not None and render.directives(article.body, "calc") and self.b_calc.isChecked():
            room -= CALC_W
        return room >= OUTLINE_ROOM

    def _outline_on(self, article):
        return (self.b_outline.isChecked() and len(render.toc(article.body)) >= OUTLINE_MIN
                and self._outline_fits(article))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        a = self._cur_article
        if a is None or len(render.toc(a.body)) < OUTLINE_MIN:
            return
        fits = self._outline_fits(a)
        if fits != getattr(self, "_fits", None):
            self._fits = fits
            self._rerender()

    def _fill_outline(self, article):
        self.outline.clear()
        heads = render.toc(article.body) if article else []
        show = bool(article) and len(heads) >= OUTLINE_MIN
        self.b_outline.setVisible(show)
        for n, title in heads:
            it = QListWidgetItem(title)
            it.setData(ROLE, f"s{n}")
            it.setToolTip(title)
            self.outline.addItem(it)
        self._fits = self._outline_fits(article) if article else None
        self.outline_box.setVisible(show and self.b_outline.isChecked() and bool(self._fits))

    def _outline_clicked(self, item):
        self.view_a.scrollToAnchor(item.data(ROLE))

    def _anchor_positions(self):
        """[(y, «sN»)] — де в документі починаються розділи (для підсвітки поточного в змісті)."""
        if self._anchors is None:
            doc = self.view_a.document()
            lay = doc.documentLayout()
            out = []
            b = doc.begin()
            while b.isValid():
                # порожній <a name> Qt зберігає у форматі блоку заголовка, а не у фрагментах тексту
                names = list(b.charFormat().anchorNames())
                it = b.begin()
                while not it.atEnd():
                    names += it.fragment().charFormat().anchorNames()
                    it += 1
                for name in names:
                    if name[:1] == "s" and name[1:].isdigit():
                        out.append((lay.blockBoundingRect(b).top(), name))
                b = b.next()
            self._anchors = out
        return self._anchors

    def _on_scroll(self, *_):
        bar = self.view_a.verticalScrollBar()
        self.progress.setValue(int(1000 * bar.value() / bar.maximum()) if bar.maximum() > 0 else 0)
        if not self.outline_box.isVisible() or not self.outline.count():
            return
        y = bar.value() + 40
        cur = None
        for top, name in self._anchor_positions():
            if top <= y:
                cur = name
        if bar.maximum() > 0 and bar.value() >= bar.maximum() - 2:
            cur = self.outline.item(self.outline.count() - 1).data(ROLE)   # дочитали до кінця — останній розділ
        for i in range(self.outline.count()):
            it = self.outline.item(i)
            if it.data(ROLE) == cur:
                if self.outline.currentItem() is not it:
                    self.outline.blockSignals(True)
                    self.outline.setCurrentItem(it)
                    self.outline.blockSignals(False)
                return
        self.outline.clearSelection()

    def _theme(self):
        return render.theme(is_dark(), settings.get("accent") or "#0078d4")

    def _fill_articles(self, items):
        self._shown_articles = items
        self._filling = True
        self.tree_a.blockSignals(True)
        cur_id = self._cur_id(self.tree_a)
        self.tree_a.clear()
        muted = QColor(self._theme()["muted"])
        opened = set(self.state.get("open_cats", []))
        if not self._query:
            home = QTreeWidgetItem(self.tree_a, [_T("Огляд")])
            home.setIcon(0, FIF.HOME.icon())
            home.setData(0, ROLE, HOME)
            favs = [a for a in self.articles if a.id in self.state["favorites"]]
            if favs:
                parent = self._group(self.tree_a, _T("Обране"), len(favs), muted, "__fav__")
                parent.setIcon(0, FIF.HEART.icon())
                for a in favs:
                    it = QTreeWidgetItem(parent, [render.short_title(a)])
                    it.setData(0, ROLE, a.id)
                    it.setToolTip(0, a.title)
        cats = {}
        for a in items:
            cats.setdefault(a.category, []).append(a)
        for cat, arts in cats.items():
            parent = self._group(self.tree_a, cat or _T("Інше"), len(arts), muted, cat)
            parent.setIcon(0, CATEGORY_FLUENT.get(cat, FIF.DOCUMENT).icon())
            for a in arts:
                it = QTreeWidgetItem(parent, [("✍ " if a.own else "") + render.short_title(a)])
                it.setData(0, ROLE, a.id)
                it.setToolTip(0, a.title + ("\n" + a.summary if a.summary else ""))
        for i in range(self.tree_a.topLevelItemCount()):
            top = self.tree_a.topLevelItem(i)
            key = top.data(0, Qt.ItemDataRole.UserRole + 1)
            # під час пошуку видно всі знайдені; інакше — лише розгорнуті користувачем (і обране)
            top.setExpanded(bool(self._query) or key == "__fav__" or key in opened)
        self.tree_a.blockSignals(False)
        self._reselect(self.tree_a, cur_id)
        self._filling = False

    @staticmethod
    def _group(tree, label, count=None, muted=None, key=None):
        parent = QTreeWidgetItem(tree, [label, str(count) if count is not None else ""])
        parent.setFlags(parent.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        parent.setData(0, Qt.ItemDataRole.UserRole + 1, key)
        f = parent.font(0)
        f.setBold(True)
        parent.setFont(0, f)
        if muted is not None:
            parent.setForeground(1, muted)
            parent.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return parent

    def _article_font(self):
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() + self.state.get("zoom", 1)))
        return f

    def _show_article(self, item, remember=True):
        aid = item.data(0, ROLE) if item else None
        if aid == HOME:
            self.show_home()
            return
        a = next((x for x in self.articles if x.id == aid), None)
        if not a:
            return
        self._go_to(a.id, remember)
        self._cur_article = a
        order = render.reading_order(self.articles)
        idx = order.index(a)
        prev = order[idx - 1] if idx > 0 else None
        nxt = order[idx + 1] if idx + 1 < len(order) else None
        fav = a.id in self.state["favorites"]
        html_, self._article_codes = render.render_article(
            a, self._theme(), mono_font().family(), render.related_articles(a, self.articles), prev, nxt, fav,
            with_toc=not self._outline_on(a))
        self._fill_outline(a)
        self._set_html(html_)
        self.crumb.setText(f"{a.category}   ›   {a.title}")
        self.b_fav.setEnabled(True)
        self.b_fav.setChecked(fav)
        self.b_fav.setIcon(FIF.HEART if not fav else FIF.HEART.colored(qcolor("danger"), qcolor("danger")))
        self.b_pdf.setEnabled(True)
        self.b_back.setEnabled(bool(self._history))
        self.b_edit.setVisible(a.own)
        self._set_calcs(render.directives(a.body, "calc"))
        rec = [x for x in self.state["recent"] if x != a.id]
        self.state["recent"] = [a.id] + rec[:7]
        self._save_state()
        _mark_matches(self.view_a, self._query)
        if not self._query:
            self.view_a.moveCursor(QTextCursor.MoveOperation.Start)

    def _set_html(self, html_):
        self.view_a.apply_theme(self._theme())
        doc = self.view_a.document()
        doc.setDefaultFont(self._article_font())
        doc.setDocumentMargin(22)
        self.view_a.setHtml(html_)
        self._anchors = None          # setHtml сам смикає прокрутку, поки документ ще порожній — кеш скинути
        self._on_scroll()

    def _go_to(self, loc, remember=True):
        """Запам'ятати поточне місце (стаття, огляд, крок майстра) для «Назад»."""
        if remember and self._cur_loc and self._cur_loc != loc:
            self._history.append(self._cur_loc)
            del self._history[:-50]
        self._cur_loc = loc

    def _set_calcs(self, keys):
        self.calc_panel.set_calcs(keys)
        self.b_calc.setVisible(bool(keys))
        self.calc_panel.setVisible(bool(keys) and self.b_calc.isChecked())

    def _toggle_calc_panel(self):
        self.state["calc_panel"] = self.b_calc.isChecked()
        self._save_state()
        self.calc_panel.setVisible(bool(self.calc_panel.keys) and self.b_calc.isChecked())
        a = self._cur_article
        if a is not None and self._outline_fits(a) != getattr(self, "_fits", None):
            self._rerender()          # калькулятори зайняли / звільнили місце — зміст переходить збоку ↔ у текст

    def _plain_page(self):
        """Сторінка, що не є статтею (огляд, майстер): без обраного, PDF і редагування."""
        self._cur_article = None
        self._article_codes = []
        for b in (self.b_fav, self.b_pdf):
            b.setEnabled(False)
        self.b_edit.hide()
        self._fill_outline(None)

    def _home_extra(self, t):
        a = f'style="color:{t["accent"]}; text-decoration:none;"'
        boards = " &nbsp;·&nbsp; ".join(f'<a href="pinout:{bid}" {a}>{pinouts.board_name(bid)}</a>'
                                        for bid in pinouts.BOARDS)
        return (ts.render_index(t)
                + f'<h2 style="color:{t["heading"]}; margin-top:20px; margin-bottom:2px; font-size:15pt;">'
                  f'📌 {_T("Розпіновки плат")}</h2><p style="margin-top:2px;">{boards}</p>'
                  f'<p style="color:{t["muted"]}; margin-top:10px;">✍ <a href="new:article" {a}><b>'
                  f'{_T("Написати свою статтю")}</b></a> — '
                  f'{_T("з такими самими розділами, таблицями, командами, калькуляторами й розпіновками; "
                        "з'являється в дереві поруч із вбудованими.")}</p>')

    def show_home(self, remember=True):
        self._go_to(HOME, remember)
        self._plain_page()
        self._set_calcs([])
        t = self._theme()
        self._set_html(render.render_home(self.articles, t, len(self.all_snippets()),
                                          self.state["favorites"], self.state["recent"], self._home_extra(t)))
        self.crumb.setText(_TF("{0} статей у {1} категоріях", len(self.articles),
                               len({a.category for a in self.articles})))
        self.b_back.setEnabled(bool(self._history))
        self.tree_a.blockSignals(True)
        self._reselect(self.tree_a, HOME)
        self.tree_a.blockSignals(False)
        self.view_a.moveCursor(QTextCursor.MoveOperation.Start)

    def _go_back(self):
        while self._history:
            loc = self._history.pop()
            if loc == HOME:
                self.show_home(remember=False)
                return
            if loc.startswith("ts:"):
                self.show_wizard(loc, remember=False)
                return
            if any(a.id == loc for a in self.articles):
                self._open_article_id(loc, remember=False)
                return
        self.show_home(remember=False)

    def show_wizard(self, url, remember=True):
        """Майстер «Що робити, якщо…»: ts:<майстер>/<шлях> або ts: — список майстрів."""
        self.tabs.setCurrentIndex(0)
        wid, path = ts.parse_url(url)
        t = self._theme()
        loc = ts.url(wid, path) if wid else "ts:"
        self._go_to(loc, remember)
        self._plain_page()
        self.tree_a.blockSignals(True)
        self.tree_a.setCurrentItem(None)
        self.tree_a.blockSignals(False)
        if not wid:
            self._set_calcs([])
            self._set_html(ts.render_index(t))
            self.crumb.setText("🩺 " + _T("Що робити, якщо…"))
        else:
            html_, self._article_codes = ts.render_wizard(wid, path, t, self.articles, mono_font().family())
            self._set_html(html_)
            node = ts.WIZARDS[wid]["nodes"][path[-1]]
            self._set_calcs(render.directives(node.get("fix", ""), "calc"))
            self.crumb.setText(f"🩺 {_T('Що робити, якщо…')}  ›  {ts.WIZARDS[wid]['title']}")
        self.b_back.setEnabled(bool(self._history))
        self.view_a.moveCursor(QTextCursor.MoveOperation.Start)

    def open_url(self, url):
        """Відкрити місце довідника за внутрішнім посиланням (для підказок з інших розділів)."""
        self._on_link(QUrl(url))

    def show_pinout(self, bid):
        if bid in pinouts.BOARDS:
            self.search.clear()
            self.tabs.setCurrentIndex(3)
            self.pin_board.setCurrentIndex(list(pinouts.BOARDS).index(bid))

    def _edit_own(self):
        a = self._cur_article
        if a and a.own:
            self.open_item("note", a.id[len(lib.MY_PREFIX):])
            self.b_preview.setChecked(False)

    def _open_article_id(self, aid, remember=True):
        self.tabs.setCurrentIndex(0)
        if self._query:
            self.search.clear()
            self.apply_search()
        self.tree_a.blockSignals(True)
        found = self._reselect(self.tree_a, aid)
        self.tree_a.blockSignals(False)
        if found:
            self._show_article(self.tree_a.currentItem(), remember=remember)

    def _on_link(self, url):
        u = url.toString()
        if u.startswith("#"):
            self.view_a.scrollToAnchor(u[1:])
        elif u.startswith("article:"):
            self._open_article_id(u.split(":", 1)[1])
        elif u.startswith("ts:"):
            self.show_wizard(u)
        elif u.startswith("pinout:"):
            self.show_pinout(u[7:].partition("@")[0])
        elif u.startswith("calc:"):
            self.b_calc.setChecked(True)
            self._toggle_calc_panel()
            self.calc_panel.focus_calc(u[5:])
        elif u == "new:article":
            self.new_article()
        elif u.startswith("act:"):
            _a, act, n = u.split(":", 2)
            try:
                code = self._article_codes[int(n)]
            except (ValueError, IndexError):
                return
            if act == "copy":
                copy_text(code)
                self.notify.emit(_T("Довідник"), _T("Скопійовано"), "success")
            else:
                self.send_to_terminal.emit(_strip_comments(code), act == "run")
        else:
            QDesktopServices.openUrl(url)

    def _toggle_favorite(self):
        a = self._cur_article
        if not a:
            return
        favs = self.state["favorites"]
        if a.id in favs:
            favs.remove(a.id)
        else:
            favs.append(a.id)
        self._save_state()
        self.apply_search()
        self._reselect(self.tree_a, a.id)

    def _zoom(self, step):
        self.state["zoom"] = max(-3, min(8, self.state.get("zoom", 1) + step))
        self._save_state()
        bar = self.view_a.verticalScrollBar()
        frac = bar.value() / max(1, bar.maximum())
        self._rerender()
        bar.setValue(int(frac * bar.maximum()))

    def _rerender(self):
        """Перемалювати поточне місце (після зміни масштабу, теми чи своєї статті)."""
        loc = self._cur_loc
        if loc and loc.startswith("ts:"):
            self.show_wizard(loc, remember=False)
        elif self._cur_article and any(a.id == self._cur_article.id for a in self.articles):
            self._open_article_id(self._cur_article.id, remember=False)
        else:
            self.show_home(remember=False)

    def _export_pdf(self):
        a = self._cur_article
        if not a:
            return
        from PyQt6.QtPrintSupport import QPrinter
        path, _f = QFileDialog.getSaveFileName(self, _T("Зберегти статтю в PDF"), f"{a.id}.pdf", "PDF (*.pdf)")
        if not path:
            return
        # для друку — світла тема незалежно від інтерфейсу
        html_, _c = render.render_article(a, render.theme(False), mono_font().family(), actions=False, with_toc=True)
        doc = QTextDocument()
        doc.setDefaultFont(self.font())
        for bid in render.directives(a.body, "pinout"):
            img = pinouts.render_image(bid, dark=False)
            if img is not None:
                doc.addResource(QTextDocument.ResourceType.ImageResource.value, QUrl(f"pinout:{bid}@light"), img)
        doc.setHtml(html_)
        pr = QPrinter(QPrinter.PrinterMode.HighResolution)
        pr.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        pr.setOutputFileName(path)
        doc.print(pr)
        self.notify.emit(_T("Довідник"), _TF("Збережено: {0}", path), "success")

    def _save_state(self):
        try:
            lib.save_state(self.state)
        except OSError:
            pass

    def _article_menu(self, pos):
        m = self.view_a.createStandardContextMenu(pos)
        sel = self.view_a.textCursor().selectedText().replace("\u2029", "\n").strip()
        if sel:
            m.addSeparator()
            m.addAction(_T("⌨ Вставити виділене в SSH-термінал"), lambda: self.send_to_terminal.emit(sel, False))
            m.addAction(_T("📌 Зберегти виділене як мою шпаргалку"), lambda: self._snippet_from(sel))
        m.exec(self.view_a.mapToGlobal(pos))

    # ================================================================ шпаргалки
    def _build_snippets(self):
        w = QSplitter()
        w.setChildrenCollapsible(False)
        left = QFrame()
        left.setObjectName("refSidePane")
        self._side_panes.append(left)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(6, 6, 6, 6)
        self.tree_s = QTreeWidget()
        self.tree_s.setHeaderHidden(True)
        self.tree_s.setIndentation(12)
        self.tree_s.setMinimumWidth(230)
        self.tree_s.currentItemChanged.connect(self._on_snippet_current)
        ll.addWidget(self.tree_s, 1)
        row = QHBoxLayout()
        b_new = PushButton(FIF.ADD, _T("Нова"))
        b_new.clicked.connect(self._new_snippet)
        row.addWidget(b_new)
        self.b_del = PushButton(FIF.DELETE, _T("Видалити"))
        self.b_del.clicked.connect(self._delete_snippet)
        row.addWidget(self.b_del)
        ll.addLayout(row)
        w.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        form = QFormLayout()
        self.s_title = LineEdit()
        self.s_cat = LineEdit()
        self.s_cat.setPlaceholderText(_T("Наприклад: Linux, ESP32, мій проєкт"))
        self.s_lang = ComboBox()
        for code, name in LANGS:
            self.s_lang.addItem(name, userData=code)
        self.s_lang.currentIndexChanged.connect(self._on_snippet_lang)
        form.addRow(_T("Назва"), self.s_title)
        form.addRow(_T("Категорія"), self.s_cat)
        form.addRow(_T("Мова"), self.s_lang)
        rl.addLayout(form)
        self.s_code = QPlainTextEdit()
        self.s_code.setFont(mono_font())
        self.s_code.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._hl = CodeHighlighter(self.s_code.document())
        self.s_code.textChanged.connect(self._rebuild_placeholders)
        rl.addWidget(self.s_code, 1)
        self.ph_box = QWidget()
        self.ph_form = QFormLayout(self.ph_box)
        self.ph_form.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.ph_box)
        self.s_note = QLabel("")
        self.s_note.setWordWrap(True)
        rl.addWidget(self.s_note)
        btns = QHBoxLayout()
        b_copy = PushButton(FIF.COPY, _T("Копіювати"))
        b_copy.clicked.connect(self._copy_filled)
        btns.addWidget(b_copy)
        b_ins = PushButton(FIF.COMMAND_PROMPT, _T("Вставити в термінал"))
        b_ins.setToolTip(_T("Вставити в поточний SSH-термінал без запуску — можна ще відредагувати"))
        b_ins.clicked.connect(self._insert_filled)
        btns.addWidget(b_ins)
        b_run = PrimaryPushButton(FIF.PLAY, _T("Виконати в терміналі"))
        b_run.clicked.connect(self._run_filled)
        btns.addWidget(b_run)
        btns.addStretch()
        self.b_save = PushButton(FIF.SAVE, _T("Зберегти"))
        self.b_save.clicked.connect(self._save_snippet)
        btns.addWidget(self.b_save)
        rl.addLayout(btns)
        w.addWidget(right)
        w.setStretchFactor(1, 1)
        w.setSizes([260, 800])
        return w

    def all_snippets(self):
        return self.mine + self.snippets

    def _fill_snippets(self, items):
        self.tree_s.blockSignals(True)
        cur_id = self._cur_id(self.tree_s)
        self.tree_s.clear()
        cats = {}
        for s in items:
            key = (not s.builtin, s.category)
            parent = cats.get(key)
            if parent is None:
                label = (("★ " + (s.category or _T("Мої"))) if not s.builtin else s.category)
                parent = cats[key] = QTreeWidgetItem(self.tree_s, [label])
                parent.setFlags(parent.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                f = parent.font(0)
                f.setBold(True)
                parent.setFont(0, f)
            it = QTreeWidgetItem(parent, [s.title or _T("(без назви)")])
            it.setData(0, ROLE, s.id)
        self.tree_s.expandAll()
        self.tree_s.blockSignals(False)
        self._reselect(self.tree_s, cur_id)

    def _show_snippet(self, item):
        sid = item.data(0, ROLE) if item else None
        s = next((x for x in self.all_snippets() if x.id == sid), None)
        if not s:
            return
        self._cur_snippet = s
        self.s_title.setText(s.title)
        self.s_cat.setText(s.category)
        idx = max(0, [c for c, _ in LANGS].index(s.lang) if s.lang in [c for c, _ in LANGS] else 0)
        self.s_lang.setCurrentIndex(idx)
        self._hl.set_lang(s.lang)
        self.s_code.setPlainText(s.code)
        ro = s.builtin
        for wdg in (self.s_title, self.s_cat):
            wdg.setReadOnly(ro)
        self.s_lang.setEnabled(not ro)
        self.s_code.setReadOnly(ro)
        self.b_del.setEnabled(not ro)
        self.b_save.setText(_T("Копія в мої") if ro else _T("Зберегти"))
        self.b_save.setIcon(FIF.PIN if ro else FIF.SAVE)
        self.s_note.setText(_T("Вбудована шпаргалка. Щоб змінити — збережіть копію в мої.") if ro else "")
        _mark_matches(self.s_code, self._query)

    def _rebuild_placeholders(self):
        old = {k: e.text() for k, e in self._ph_edits.items()}
        while self.ph_form.rowCount():
            self.ph_form.removeRow(0)
        self._ph_edits = {}
        for name in lib.placeholders(self.s_code.toPlainText()):
            e = LineEdit()
            e.setPlaceholderText(name)
            e.setText(old.get(name, ""))
            self.ph_form.addRow(f"<{name}>", e)
            self._ph_edits[name] = e
        self.ph_box.setVisible(bool(self._ph_edits))

    def filled_code(self):
        return lib.fill(self.s_code.toPlainText(), {k: e.text().strip() for k, e in self._ph_edits.items()})

    def _snippet_from(self, code):
        s = lib.new_snippet(_T("Мої"), _T("Нова шпаргалка") if not code else code.splitlines()[0][:50], "bash", code)
        self.mine.insert(0, s)
        lib.save_user_snippets(self.mine)
        self.tabs.setCurrentIndex(1)
        self.search.clear()
        self.apply_search()
        self._reselect(self.tree_s, s.id)
        self.s_title.setFocus()
        self.s_title.selectAll()

    def _save_snippet(self):
        s = self._cur_snippet
        if s is None:
            return
        if s.builtin:
            copy = lib.new_snippet(s.category, s.title, s.lang, s.code)
            copy.tags = s.tags
            self.mine.insert(0, copy)
            s = copy
        else:
            s.title = self.s_title.text().strip()
            s.category = self.s_cat.text().strip()
            s.lang = self.s_lang.currentData()
            s.code = self.s_code.toPlainText()
        lib.save_user_snippets(self.mine)
        self.apply_search()
        self._reselect(self.tree_s, s.id)
        self.notify.emit(_T("Довідник"), _T("Шпаргалку збережено"), "success")

    def _delete_snippet(self):
        s = self._cur_snippet
        if s is None or s.builtin:
            return
        self.mine = [x for x in self.mine if x.id != s.id]
        lib.save_user_snippets(self.mine)
        self._cur_snippet = None
        self.apply_search()
        self._select_first(self.tree_s)

    # ================================================================ розпіновки
    def _build_pinouts(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        top = QHBoxLayout()
        self.pin_board = ComboBox()
        for bid in pinouts.BOARDS:
            self.pin_board.addItem(pinouts.board_name(bid), userData=bid)
        self.pin_board.currentIndexChanged.connect(self._pin_board_changed)
        top.addWidget(self.pin_board)
        top.addSpacing(10)
        self.pin_filters = {}
        for key, name, col in pinouts.CATEGORIES:
            if key in ("gnd", "gpio", "ctrl"):
                continue
            b = PushButton(name)
            b.setCheckable(True)
            b.setToolTip(_T("Підсвітити піни з цією функцією"))
            b.setStyleSheet(f"PushButton {{ min-width: 0px; padding: 5px 9px; }}"
                            f"PushButton:checked {{ background: {col}; color: white; border-color: {col}; }}")
            b.toggled.connect(self._pin_filter_changed)
            self.pin_filters[key] = b
            top.addWidget(b)
        top.addStretch()
        b_png = TransparentToolButton(FIF.IMAGE_EXPORT)
        b_png.setToolTip(_T("Зберегти розпіновку як PNG"))
        b_png.clicked.connect(self._save_pinout_png)
        top.addWidget(b_png)
        lay.addLayout(top)
        sp = QSplitter()
        self.pin_view = pinouts.PinoutWidget(dark=is_dark())
        self.pin_view.pin_hovered.connect(self._pin_hover)
        scroll = QScrollArea()
        scroll.setWidget(self.pin_view)
        scroll.setWidgetResizable(True)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        sp.addWidget(scroll)
        self.pin_info = QLabel("")
        self.pin_info.setWordWrap(True)
        self.pin_info.setTextFormat(Qt.TextFormat.RichText)
        self.pin_info.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.pin_info.setMinimumWidth(240)
        self.pin_info.setMaximumWidth(340)
        self.pin_info.setStyleSheet("padding: 6px 10px;")
        sp.addWidget(self.pin_info)
        sp.setStretchFactor(0, 1)
        lay.addWidget(sp, 1)
        self._pin_board_changed()
        return w

    def _pin_board_changed(self, *_):
        bid = self.pin_board.currentData() or next(iter(pinouts.BOARDS))
        self.pin_view.set_dark(is_dark())
        self.pin_view.set_board(bid)
        self._pin_hover("")

    def _pin_filter_changed(self, *_):
        self.pin_view.set_filter([k for k, b in self.pin_filters.items() if b.isChecked()])

    def _pin_hover(self, _label):
        b = self.pin_view.board
        info = f"<h3>{pinouts.board_name(self.pin_view.bid)}</h3><p>{b.get('note', '')}</p>"
        if self.pin_view.hover:
            info += "<hr>" + pinouts.tooltip(b, *self.pin_view.hover)
        else:
            info += f"<p style='color:gray'>{_T('Наведіть на пін — тут з’являться всі його функції.')}</p>"
        self.pin_info.setText(info)

    def _save_pinout_png(self):
        bid = self.pin_view.bid
        path, _f = QFileDialog.getSaveFileName(self, _T("Зберегти розпіновку"), f"pinout-{bid}.png", "PNG (*.png)")
        if path:
            img = pinouts.render_image(bid, dark=is_dark(), max_width=4000)
            from PyQt6.QtGui import QImage, QPainter
            out = QImage(img.size(), QImage.Format.Format_RGB32)
            out.fill(QColor(self._theme()["page"]))
            p = QPainter(out)
            img.setDevicePixelRatio(1.0)
            p.drawImage(0, 0, img)
            p.end()
            out.save(path)
            self.notify.emit(_T("Довідник"), _TF("Збережено: {0}", path), "success")

    # ================================================================ нотатки
    def _build_notes(self):
        w = QSplitter()
        w.setChildrenCollapsible(False)
        left = QFrame()
        left.setObjectName("refSidePane")
        self._side_panes.append(left)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(6, 6, 6, 6)
        self.list_n = QListWidget()
        self.list_n.setMinimumWidth(230)
        self.list_n.currentItemChanged.connect(self._on_note_current)
        ll.addWidget(self.list_n, 1)
        row = QHBoxLayout()
        b_new = PushButton(FIF.ADD, _T("Нова"))
        b_new.clicked.connect(self._new_note)
        row.addWidget(b_new)
        b_art = PushButton(FIF.DOCUMENT, _T("Стаття"))
        b_art.setToolTip(_T("Нова власна стаття для довідника — за шаблоном"))
        b_art.clicked.connect(self.new_article)
        row.addWidget(b_art)
        self.b_ndel = PushButton(FIF.DELETE, _T("Видалити"))
        self.b_ndel.clicked.connect(self._delete_note)
        row.addWidget(self.b_ndel)
        ll.addLayout(row)
        w.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(6, 0, 0, 0)
        top = QHBoxLayout()
        self.n_title = LineEdit()
        self.n_title.setPlaceholderText(_T("Назва нотатки"))
        self.n_title.textEdited.connect(self._note_changed)
        top.addWidget(self.n_title, 1)
        self.b_preview = PushButton(FIF.VIEW, _T("Перегляд"))
        self.b_preview.setCheckable(True)
        self.b_preview.toggled.connect(self._toggle_preview)
        top.addWidget(self.b_preview)
        rl.addLayout(top)
        art = QHBoxLayout()
        self.n_is_article = CheckBox(_T("Стаття в довіднику"))
        self.n_is_article.setToolTip(_T("Показувати нотатку в «Статтях» з тим самим оформленням, у вибраній категорії"))
        self.n_is_article.toggled.connect(self._article_flag_changed)
        art.addWidget(self.n_is_article)
        self.n_cat = EditableComboBox()
        self.n_cat.setPlaceholderText(_T("Категорія"))
        self.n_cat.setMinimumWidth(200)
        self.n_cat.currentTextChanged.connect(self._note_changed)
        art.addWidget(self.n_cat)
        self.n_tags = LineEdit()
        self.n_tags.setPlaceholderText(_T("теги через пробіл"))
        self.n_tags.textEdited.connect(self._note_changed)
        art.addWidget(self.n_tags, 1)
        self.n_summary = LineEdit()
        self.n_summary.setPlaceholderText(_T("Опис одним реченням (для огляду)"))
        self.n_summary.textEdited.connect(self._note_changed)
        art.addWidget(self.n_summary, 2)
        self.b_open_art = PushButton(_T("Відкрити як статтю"))
        self.b_open_art.clicked.connect(self._open_note_article)
        art.addWidget(self.b_open_art)
        rl.addLayout(art)
        self.n_stack = QStackedWidget()
        self.n_edit = QPlainTextEdit()
        self.n_edit.setPlaceholderText(_T("Markdown: # заголовок, **жирний**, - список, ```код```, | таблиці |"))
        self.n_edit.textChanged.connect(self._note_changed)
        self.n_stack.addWidget(self.n_edit)
        self.n_view = ArticleView()
        self.n_view.setOpenLinks(False)
        self.n_view.anchorClicked.connect(self._on_note_link)
        self._note_codes = []
        prev = QSplitter()
        prev.setChildrenCollapsible(False)
        prev.addWidget(self.n_view)
        self.n_calc = CalcPanel()
        self.n_calc.hide()
        prev.addWidget(self.n_calc)
        prev.setStretchFactor(0, 1)
        self.n_stack.addWidget(prev)
        rl.addWidget(self.n_stack, 1)
        self.n_status = QLabel("")
        rl.addWidget(self.n_status)
        w.addWidget(right)
        w.setStretchFactor(1, 1)
        w.setSizes([260, 800])
        self._note_timer = QTimer(self, singleShot=True, interval=700)
        self._note_timer.timeout.connect(self._save_notes)
        self._loading_note = False
        return w

    def _fill_notes(self, items):
        self.list_n.blockSignals(True)
        cur = self.list_n.currentItem()
        cur_id = cur.data(ROLE) if cur else (self._cur_note.id if self._cur_note else None)
        self.list_n.clear()
        for n in sorted(items, key=lambda n: -n.updated):
            it = QListWidgetItem(n.title or _T("(без назви)"))
            it.setData(ROLE, n.id)
            self.list_n.addItem(it)
            if n.id == cur_id:
                self.list_n.setCurrentItem(it)
        self.list_n.blockSignals(False)
        enabled = self.list_n.count() > 0 or self._cur_note is not None
        for wdg in (self.n_title, self.n_edit, self.b_preview, self.b_ndel, self.n_is_article):
            wdg.setEnabled(enabled)
        if not self.list_n.count() and not self._query:
            self.n_status.setText(_T("Нотаток ще немає — натисніть «＋ Нова». Зберігаються автоматично."))
        if self.list_n.currentItem() is None and self.list_n.count():
            self.list_n.setCurrentRow(0)

    def _show_note(self, item):
        nid = item.data(ROLE) if item else None
        n = next((x for x in self.notes if x.id == nid), None)
        if not n:
            return
        self._save_notes()
        self._cur_note = n
        self._loading_note = True
        self.n_title.setText(n.title)
        self.n_edit.setPlainText(n.text)
        self._fill_note_article(n)
        self._loading_note = False
        for wdg in (self.n_title, self.n_edit, self.b_preview, self.b_ndel, self.n_is_article):
            wdg.setEnabled(True)
        self.n_status.setText(_TF("Змінено: {0}", time.strftime("%Y-%m-%d %H:%M", time.localtime(n.updated)))
                              if n.updated else "")
        if self.b_preview.isChecked():
            self._toggle_preview(True)
        _mark_matches(self.n_edit, self._query)

    def _fill_note_article(self, n):
        cats = list(dict.fromkeys([a.category for a in self.articles if a.category] + [lib.own_category()]))
        self.n_cat.blockSignals(True)
        self.n_cat.clear()
        self.n_cat.addItems(cats)
        self.n_cat.setText(n.category or lib.own_category())
        self.n_cat.blockSignals(False)
        self.n_tags.setText(n.tags)
        self.n_summary.setText(n.summary)
        self.n_is_article.blockSignals(True)
        self.n_is_article.setChecked(n.article)
        self.n_is_article.blockSignals(False)
        self._show_article_fields(n.article)

    def _show_article_fields(self, on):
        for wdg in (self.n_cat, self.n_tags, self.n_summary, self.b_open_art):
            wdg.setVisible(on)

    def _article_flag_changed(self, on):
        self._show_article_fields(on)
        if self._cur_note and not self._loading_note:
            self._cur_note.article = on
            if on and not self._cur_note.category:
                self._cur_note.category = self.n_cat.text().strip() or lib.own_category()
            self._note_changed()
            self._save_notes()

    def _open_note_article(self):
        if self._cur_note:
            self._save_notes()
            self._open_article_id(lib.MY_PREFIX + self._cur_note.id)

    def new_article(self):
        """Нова власна стаття: нотатка за шаблоном, одразу позначена як стаття."""
        self._new_note()
        n = self._cur_note
        n.title, n.text, n.article, n.category = _T("Нова стаття"), lib.article_template(), True, lib.own_category()
        self._loading_note = True
        self.n_title.setText(n.title)
        self.n_edit.setPlainText(n.text)
        self._fill_note_article(n)
        self._loading_note = False
        self._note_changed()
        self._save_notes()
        self.tabs.setCurrentIndex(2)
        self.n_title.setFocus()
        self.n_title.selectAll()

    def _own_signature(self):
        return tuple((n.id, n.title, n.text, n.category, n.tags, n.summary) for n in self.notes if n.article)

    def _sync_own_articles(self):
        """Після змін у нотатках-статтях оновити список статей (дерево, огляд, пошук)."""
        sig = self._own_signature()
        if sig == self._own_sig:
            return
        self._own_sig = sig
        self.articles = self.builtin_articles + lib.note_articles(self.notes)
        if not self._query:
            self._fill_articles(self.articles)
        cur = self._cur_article
        if (cur is None and self._cur_loc == HOME) or (cur is not None and cur.own):
            self._rerender()

    def _toggle_preview(self, on):
        if on:
            text = self.n_edit.toPlainText()
            self.n_calc.set_calcs(render.directives(text, "calc"))
            html_, self._note_codes = render.render_body(text, self._theme(), mono_font().family())
            self.n_view.apply_theme(self._theme())
            self.n_view.document().setDefaultFont(self._article_font())
            self.n_view.document().setDocumentMargin(18)
            self.n_view.setHtml(html_)
            _mark_matches(self.n_view, self._query)
        self.n_stack.setCurrentIndex(1 if on else 0)

    def _on_note_link(self, url):
        u = url.toString()
        if u.startswith("act:"):
            _a, act, n = u.split(":", 2)
            if n.isdigit() and int(n) < len(self._note_codes):
                code = self._note_codes[int(n)]
                if act == "copy":
                    copy_text(code)
                    self.notify.emit(_T("Довідник"), _T("Скопійовано"), "success")
                else:
                    self.send_to_terminal.emit(_strip_comments(code), act == "run")
        elif u.startswith("#"):
            self.n_view.scrollToAnchor(u[1:])
        elif u.startswith("calc:"):
            self.n_calc.focus_calc(u[5:])
        elif u.startswith(("article:", "ts:", "pinout:")):
            self._on_link(url)
        else:
            QDesktopServices.openUrl(url)

    def _note_changed(self, *_):
        if self._loading_note or not self._cur_note:
            return
        n = self._cur_note
        n.title = self.n_title.text()
        n.text = self.n_edit.toPlainText()
        if n.article:
            n.category = self.n_cat.text().strip()
            n.tags = self.n_tags.text().strip()
            n.summary = self.n_summary.text().replace(";", ",").strip()
        if not n.title.strip():
            first = n.text.strip().splitlines()[0] if n.text.strip() else ""
            n.title = first.lstrip("# ").strip()[:60]
        n.updated = time.time()
        it = self.list_n.currentItem()
        if it and it.data(ROLE) == n.id:
            it.setText(n.title or _T("(без назви)"))
        self.n_status.setText(_T("Зберігається…"))
        self._note_timer.start()

    def _save_notes(self):
        if self._note_timer.isActive():
            self._note_timer.stop()
        try:
            lib.save_notes(self.notes)
            if self._cur_note:
                self.n_status.setText(_T("Збережено"))
        except OSError as e:
            self.n_status.setText(_TF("Не вдалося зберегти: {0}", e))
        self._sync_own_articles()

    def _new_note(self):
        self._save_notes()
        n = lib.new_note()
        self.notes.append(n)
        self._cur_note = n
        self.search.clear()
        self.apply_search()
        for i in range(self.list_n.count()):
            if self.list_n.item(i).data(ROLE) == n.id:
                self.list_n.setCurrentRow(i)
        self.b_preview.setChecked(False)
        self.n_title.setFocus()

    def _delete_note(self):
        n = self._cur_note
        if not n:
            return
        self.notes = [x for x in self.notes if x.id != n.id]
        self._cur_note = None
        lib.save_notes(self.notes)
        self._sync_own_articles()
        self.n_title.clear()
        self.n_edit.clear()
        self.apply_search()

    # ================================================================ пошук
    def apply_search(self):
        self._query = self.search.text().strip()
        res = lib.search(self._query, self.articles, self.all_snippets(), self.notes)
        if self._query:
            arts = [i for _s, k, i in res if k == "article"]
            snips = [i for _s, k, i in res if k == "snippet"]
            notes = [i for _s, k, i in res if k == "note"]
        else:
            arts, snips, notes = self.articles, self.all_snippets(), self.notes
        self._fill_articles(arts)
        self._fill_snippets(snips)
        self._fill_notes(notes)
        n = (len(arts), len(snips), len(notes))
        labels = (_T("Статті"), _T("Шпаргалки команд"), _T("Мої нотатки"))
        for i, (lbl, cnt) in enumerate(zip(labels, n)):
            self.tabs.setTabText(i, f"{lbl} ({cnt})" if self._query else lbl)
        if self._query:
            if n[self.tabs.currentIndex()] == 0 and any(n):
                self.tabs.setCurrentIndex(next(i for i, c in enumerate(n) if c))
            for tree in (self.tree_a, self.tree_s):
                if tree.currentItem() is None or tree.currentItem().data(0, ROLE) is None:
                    self._select_first(tree)
            # перерисувати збіги в уже відкритому
            self._show_article(self.tree_a.currentItem())
            self._show_snippet(self.tree_s.currentItem())
        else:
            for v in (self.view_a, self.s_code, self.n_edit):
                v.setExtraSelections([])
        return n

    def focus_search(self, text=""):
        if text:
            self.search.setText(text)
        self.search.setFocus()
        self.search.selectAll()

    def open_article(self, aid):
        self._open_article_id(aid)

    # ================================================================ допоміжне
    @staticmethod
    def _cur_id(tree):
        it = tree.currentItem()
        return it.data(0, ROLE) if it else None

    @staticmethod
    def _walk(tree):
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            if top.data(0, ROLE) is not None:
                yield top
            for j in range(top.childCount()):
                yield top.child(j)

    def _reselect(self, tree, item_id):
        for it in self._walk(tree):
            if it.data(0, ROLE) == item_id:
                if it.parent() is not None and not it.parent().isExpanded():
                    it.parent().setExpanded(True)        # стаття в згорнутій категорії — показати її
                    if tree is self.tree_a:
                        self._remember_expanded(it.parent(), True)   # сигнали дерева тут бувають заблоковані
                tree.setCurrentItem(it)
                tree.scrollToItem(it)
                return True
        return False

    def _select_first(self, tree):
        for it in self._walk(tree):
            tree.setCurrentItem(it)
            return

    def search_entries(self):
        """Для глобального пошуку (Ctrl+K): (назва, категорія, id, вид)."""
        out = [(a.title, a.category, a.id, "article") for a in self.articles]
        out += [(s.title, s.category, s.id, "snippet") for s in self.all_snippets()]
        out += [(n.title, _T("Мої нотатки"), n.id, "note") for n in self.notes]
        return out

    def open_item(self, kind, item_id):
        idx = {"article": 0, "snippet": 1, "note": 2}[kind]
        self.search.clear()
        self.apply_search()
        self.tabs.setCurrentIndex(idx)
        if kind == "note":
            for i in range(self.list_n.count()):
                if self.list_n.item(i).data(ROLE) == item_id:
                    self.list_n.setCurrentRow(i)
        else:
            self._reselect(self.tree_a if kind == "article" else self.tree_s, item_id)

    def shutdown(self):
        self._save_notes()
