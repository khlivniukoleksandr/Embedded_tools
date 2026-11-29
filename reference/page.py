"""Розділ «Довідник»: статті, шпаргалки команд (з підстановкою <параметрів> і вставкою в термінал), нотатки."""
from core.i18n import _T, _TF
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (QFormLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                             QPlainTextEdit, QSplitter, QStackedWidget, QTabWidget, QTextBrowser, QTextEdit,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import ComboBox, LineEdit, PrimaryPushButton, PushButton, SearchLineEdit

from core.ui import PageHeader, copy_text, mono_font
from . import library as lib
from .highlight import CodeHighlighter, MarkdownCodeHighlighter, shade_code_blocks

ROLE = Qt.ItemDataRole.UserRole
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
            fmt.setBackground(QColor("#facc15"))
            fmt.setForeground(QColor("#111"))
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
        self.articles = lib.load_articles()
        self.snippets = lib.builtin_snippets()
        self.mine = lib.user_snippets()
        self.notes = lib.load_notes()
        self._query = ""
        self._cur_snippet = None
        self._cur_note = None
        self._ph_edits = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        head = PageHeader("📚", _T("Довідник"),
                          _T("Шпаргалки по інтерфейсах, платах і командах; ваші фрагменти коду й нотатки. "
                             "Команди можна одразу вставити в SSH-термінал."))
        root.addWidget(head)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(_T("Пошук по статтях, командах і нотатках (наприклад: i2c адреса, dd, BOOT0)"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _: self._search_timer.start())
        root.addWidget(self.search)
        self._search_timer = QTimer(self, singleShot=True, interval=180)
        self._search_timer.timeout.connect(self.apply_search)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._build_articles(), "")
        self.tabs.addTab(self._build_snippets(), "")
        self.tabs.addTab(self._build_notes(), "")
        root.addWidget(self.tabs, 1)
        self.apply_search()
        self._select_first(self.tree_a)

    # ================================================================ статті
    def _build_articles(self):
        w = QSplitter()
        self.tree_a = QTreeWidget()
        self.tree_a.setHeaderHidden(True)
        self.tree_a.setMinimumWidth(230)
        self.tree_a.currentItemChanged.connect(lambda cur, _p: self._show_article(cur))
        w.addWidget(self.tree_a)
        self.view_a = QTextBrowser()
        self.view_a.setOpenExternalLinks(True)
        self.view_a.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view_a.customContextMenuRequested.connect(self._article_menu)
        self._md_hl = MarkdownCodeHighlighter(self.view_a.document())
        w.addWidget(self.view_a)
        w.setStretchFactor(1, 1)
        w.setSizes([260, 800])
        return w

    def _fill_articles(self, items):
        self.tree_a.blockSignals(True)
        cur_id = self._cur_id(self.tree_a)
        self.tree_a.clear()
        cats = {}
        for a in items:
            parent = cats.get(a.category)
            if parent is None:
                parent = cats[a.category] = QTreeWidgetItem(self.tree_a, [a.category or _T("Інше")])
                parent.setFlags(parent.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                f = parent.font(0)
                f.setBold(True)
                parent.setFont(0, f)
            it = QTreeWidgetItem(parent, [a.title])
            it.setData(0, ROLE, a.id)
        self.tree_a.expandAll()
        self.tree_a.blockSignals(False)
        self._reselect(self.tree_a, cur_id)

    def _show_article(self, item):
        aid = item.data(0, ROLE) if item else None
        a = next((x for x in self.articles if x.id == aid), None)
        if not a:
            return
        doc = self.view_a.document()
        doc.setDefaultFont(self.font())
        self.view_a.setMarkdown(a.body)
        shade_code_blocks(doc)
        _mark_matches(self.view_a, self._query)
        if not self._query:
            self.view_a.moveCursor(QTextCursor.MoveOperation.Start)

    def _article_menu(self, pos):
        m = self.view_a.createStandardContextMenu(pos)
        sel = self.view_a.textCursor().selectedText().replace(" ", "\n").strip()
        if sel:
            m.addSeparator()
            m.addAction(_T("⌨ Вставити виділене в SSH-термінал"), lambda: self.send_to_terminal.emit(sel, False))
            m.addAction(_T("📌 Зберегти виділене як мою шпаргалку"), lambda: self._snippet_from(sel))
        m.exec(self.view_a.mapToGlobal(pos))

    # ================================================================ шпаргалки
    def _build_snippets(self):
        w = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.tree_s = QTreeWidget()
        self.tree_s.setHeaderHidden(True)
        self.tree_s.setMinimumWidth(230)
        self.tree_s.currentItemChanged.connect(lambda cur, _p: self._show_snippet(cur))
        ll.addWidget(self.tree_s, 1)
        row = QHBoxLayout()
        b_new = PushButton(_T("＋ Нова"))
        b_new.clicked.connect(lambda: self._snippet_from(""))
        row.addWidget(b_new)
        self.b_del = PushButton(_T("🗑 Видалити"))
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
        self.s_lang.currentIndexChanged.connect(lambda _: self._hl.set_lang(self.s_lang.currentData()))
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
        self.s_note.setStyleSheet("color:#7d8590;")
        self.s_note.setWordWrap(True)
        rl.addWidget(self.s_note)
        btns = QHBoxLayout()
        b_copy = PushButton(_T("📋 Копіювати"))
        b_copy.clicked.connect(lambda: (copy_text(self.filled_code()),
                                        self.notify.emit(_T("Довідник"), _T("Скопійовано"), "success")))
        btns.addWidget(b_copy)
        b_ins = PushButton(_T("⌨ Вставити в термінал"))
        b_ins.setToolTip(_T("Вставити в поточний SSH-термінал без запуску — можна ще відредагувати"))
        b_ins.clicked.connect(lambda: self.send_to_terminal.emit(self.filled_code(), False))
        btns.addWidget(b_ins)
        b_run = PrimaryPushButton(_T("▶ Виконати в терміналі"))
        b_run.clicked.connect(lambda: self.send_to_terminal.emit(self.filled_code(), True))
        btns.addWidget(b_run)
        btns.addStretch()
        self.b_save = PushButton(_T("💾 Зберегти"))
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
        self.b_save.setText(_T("📌 Копія в мої") if ro else _T("💾 Зберегти"))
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

    # ================================================================ нотатки
    def _build_notes(self):
        w = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.list_n = QListWidget()
        self.list_n.setMinimumWidth(230)
        self.list_n.currentItemChanged.connect(lambda cur, _p: self._show_note(cur))
        ll.addWidget(self.list_n, 1)
        row = QHBoxLayout()
        b_new = PushButton(_T("＋ Нова"))
        b_new.clicked.connect(self._new_note)
        row.addWidget(b_new)
        self.b_ndel = PushButton(_T("🗑 Видалити"))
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
        self.n_title.textEdited.connect(lambda _: self._note_changed())
        top.addWidget(self.n_title, 1)
        self.b_preview = PushButton(_T("👁 Перегляд"))
        self.b_preview.setCheckable(True)
        self.b_preview.toggled.connect(self._toggle_preview)
        top.addWidget(self.b_preview)
        rl.addLayout(top)
        self.n_stack = QStackedWidget()
        self.n_edit = QPlainTextEdit()
        self.n_edit.setPlaceholderText(_T("Markdown: # заголовок, **жирний**, - список, ```код```, | таблиці |"))
        self.n_edit.textChanged.connect(self._note_changed)
        self.n_stack.addWidget(self.n_edit)
        self.n_view = QTextBrowser()
        self.n_view.setOpenExternalLinks(True)
        self._n_hl = MarkdownCodeHighlighter(self.n_view.document())
        self.n_stack.addWidget(self.n_view)
        rl.addWidget(self.n_stack, 1)
        self.n_status = QLabel("")
        self.n_status.setStyleSheet("color:#7d8590;")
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
        for wdg in (self.n_title, self.n_edit, self.b_preview, self.b_ndel):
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
        self._loading_note = False
        for wdg in (self.n_title, self.n_edit, self.b_preview, self.b_ndel):
            wdg.setEnabled(True)
        self.n_status.setText(_TF("Змінено: {0}", time.strftime("%Y-%m-%d %H:%M", time.localtime(n.updated)))
                              if n.updated else "")
        if self.b_preview.isChecked():
            self._toggle_preview(True)
        _mark_matches(self.n_edit, self._query)

    def _toggle_preview(self, on):
        if on:
            self.n_view.setMarkdown(self.n_edit.toPlainText())
            shade_code_blocks(self.n_view.document())
            _mark_matches(self.n_view, self._query)
        self.n_stack.setCurrentIndex(1 if on else 0)

    def _note_changed(self):
        if self._loading_note or not self._cur_note:
            return
        n = self._cur_note
        n.title = self.n_title.text()
        n.text = self.n_edit.toPlainText()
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
        labels = (_T("📖 Статті"), _T("⌨ Шпаргалки команд"), _T("📝 Мої нотатки"))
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
        self.tabs.setCurrentIndex(0)
        self._reselect(self.tree_a, aid)

    # ================================================================ допоміжне
    @staticmethod
    def _cur_id(tree):
        it = tree.currentItem()
        return it.data(0, ROLE) if it else None

    @staticmethod
    def _walk(tree):
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            for j in range(top.childCount()):
                yield top.child(j)

    def _reselect(self, tree, item_id):
        for it in self._walk(tree):
            if it.data(0, ROLE) == item_id:
                tree.setCurrentItem(it)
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
