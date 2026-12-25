"""Бічна панель профілів: дерево груп, пошук (назва, IP, #тег, @група), ⭐ обрані, 🕘 нещодавні,
кольорові індикатори доступності, перетягування між групами та дії з кількома профілями."""
from core.i18n import _T, _TF
import time

from PyQt6 import sip
from PyQt6.QtCore import Qt, QPoint, pyqtSignal, QTimer
from PyQt6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget, QTreeWidgetItem, QMenu, QMessageBox, QInputDialog,
    QAbstractItemView, QHeaderView
)
from qfluentwidgets import CaptionLabel, LineEdit, PushButton, StrongBodyLabel, TransparentToolButton
from qfluentwidgets import FluentIcon as FIF

from . import profiles_io
from core.app_settings import settings
from core.theme import FONT_PX, SPACE, qcolor
from core.theme import color as theme_color
from core.ui import set_font_px, set_secondary, theme_changed
from .menu_icons import menu_action
from .profile_editor import ProfileEditorDialog, BulkEditDialog

NO_GROUP = _T("Без групи")
# стан доступності → токен теми (колір крапки)
STATE_TOKEN = {"online": "success", "offline": "danger", "auth": "warning", "unknown": "text_disabled"}
STATE_TEXT = {"online": _T("онлайн"), "offline": _T("недоступний"), "auth": _T("проблема входу"), "unknown": _T("статус невідомий")}
ROLE = Qt.ItemDataRole.UserRole
_icon_cache = {}


def make_icon(state, color):
    dot = theme_color(STATE_TOKEN.get(state, STATE_TOKEN["unknown"]))
    key = (state, color, dot)
    if key in _icon_cache:
        return _icon_cache[key]
    pm = QPixmap(22, 14)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if color:
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(0, 1, 4, 12, 2, 2)
    p.setBrush(QColor(dot))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(9, 2, 10, 10)
    p.end()
    ic = QIcon(pm)
    _icon_cache[key] = ic
    return ic


class ProfileTree(QTreeWidget):
    profiles_dropped = pyqtSignal(list, str, bool)    # імена, група, в_обрані

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setColumnCount(2)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setIndentation(14)
        self.setUniformRowHeights(True)
        self.setExpandsOnDoubleClick(False)
        h = self.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)

    def fit_columns(self):
        """Колонка адреси не ширша за ~40% панелі — інакше на вузькій панелі назви профілів зникають."""
        width = min(self.sizeHintForColumn(1), int(self.viewport().width() * 0.42))
        self.setColumnWidth(1, max(0, width))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit_columns()

    @staticmethod
    def kind(item):
        d = item.data(0, ROLE) if item else None
        return d[0] if d else None

    def selected_profile_names(self):
        out = []
        for it in self.selectedItems():
            if self.kind(it) == "profile" and it.data(0, ROLE)[1] not in out:
                out.append(it.data(0, ROLE)[1])
        return out

    def _drop_target(self, item):
        """-> (група, в_обрані) або None, якщо сюди кидати не можна."""
        k = self.kind(item)
        if k == "group":
            g = item.data(0, ROLE)[1]
            return ("" if g == NO_GROUP else g), False
        if k == "virtual":
            return (None, True) if item.data(0, ROLE)[1] == "fav" else None
        if k == "profile":
            parent = item.parent()
            if parent is not None and self.kind(parent) == "group":
                g = parent.data(0, ROLE)[1]
                return ("" if g == NO_GROUP else g), False
        return None

    def dragEnterEvent(self, e):
        if e.source() is self:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        item = self.itemAt(e.position().toPoint())
        if e.source() is self and item is not None and self._drop_target(item) is not None:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        item = self.itemAt(e.position().toPoint())
        names = self.selected_profile_names()
        tgt = self._drop_target(item) if item is not None else None
        if e.source() is self and names and tgt is not None:
            self.profiles_dropped.emit(names, tgt[0] if tgt[0] is not None else "", tgt[1])
        e.ignore()          # перенесення робимо самі (оновлюємо дані й перебудовуємо дерево)


class ProfileSidebar(QWidget):
    open_requested = pyqtSignal(list)       # відкрити профілі в нових вкладках
    metrics_requested = pyqtSignal(str)
    check_requested = pyqtSignal()
    data_changed = pyqtSignal()
    hide_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.profiles = {}
        self.status = {}
        self._building = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(SPACE["sm"], SPACE["sm"], SPACE["xs"], SPACE["sm"])
        lay.setSpacing(SPACE["sm"])

        head = QHBoxLayout()
        head.setContentsMargins(SPACE["xs"], 0, 0, 0)
        head.setSpacing(SPACE["xxs"])
        title = set_font_px(StrongBodyLabel(_T("Профілі")), FONT_PX["body_strong"], QFont.Weight.DemiBold)
        head.addWidget(title)
        head.addStretch()
        self.btn_new = TransparentToolButton(FIF.ADD)
        self.btn_new.setToolTip(_T("Новий профіль"))
        self.btn_group = TransparentToolButton(FIF.FOLDER_ADD)
        self.btn_group.setToolTip(_T("Нова група"))
        self.btn_check = TransparentToolButton(FIF.SYNC)
        self.btn_check.setToolTip(_T("Перевірити доступність усіх пристроїв"))
        self.btn_fold = TransparentToolButton(FIF.CHEVRON_DOWN_MED)
        self.btn_fold.setToolTip(_T("Згорнути / розгорнути всі групи"))
        self.btn_hide = TransparentToolButton(FIF.PAGE_LEFT)
        self.btn_hide.setToolTip(_T("Сховати панель профілів (Ctrl+B)"))
        self.btn_hide.clicked.connect(self.hide_requested.emit)
        for b in (self.btn_new, self.btn_group, self.btn_check, self.btn_fold, self.btn_hide):
            b.setFixedSize(30, 30)
            head.addWidget(b)
        lay.addLayout(head)

        self.search = LineEdit()
        self.search.setPlaceholderText(_T("Пошук: назва, IP, #тег, @група"))
        self.search.setClearButtonEnabled(True)
        lay.addWidget(self.search)

        self.tree = ProfileTree()
        lay.addWidget(self.tree, 1)

        self.btn_discover = PushButton(FIF.SEARCH, _T("Знайти пристрої в мережі"))
        self.btn_discover.setToolTip(_T("Знайти плати й комп'ютери в локальній мережі та додати їх як SSH-профілі"))
        self.btn_discover.clicked.connect(lambda: self.show_discovery())
        lay.addWidget(self.btn_discover)
        self._discovery = None

        self.footer = set_secondary(CaptionLabel(""))
        lay.addWidget(self.footer)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(120)
        self._debounce.timeout.connect(self.rebuild)
        self.search.textChanged.connect(lambda *_: self._debounce.start())
        self.btn_new.clicked.connect(self.new_profile)
        self.btn_group.clicked.connect(self.new_group)
        self.btn_check.clicked.connect(self.check_requested.emit)
        self.btn_fold.clicked.connect(self._toggle_all)
        self.tree.itemDoubleClicked.connect(self._on_double)
        self.tree.itemExpanded.connect(self._on_expand_changed)
        self.tree.itemCollapsed.connect(self._on_expand_changed)
        self.tree.profiles_dropped.connect(self.move_profiles)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.keyPressEvent = self._tree_key

        self.reload()
        theme_changed(self)
        settings.changed.connect(self._on_settings_changed)

    def _on_settings_changed(self):
        if theme_changed(self):
            self.rebuild()

    # -------------------------------------------------------------- data
    def reload(self):
        self.profiles = profiles_io.load_profiles()
        self.rebuild()

    def set_status(self, name, state):
        if self.status.get(name) == state:
            return
        self.status[name] = state
        self._debounce.start()

    @staticmethod
    def _tokens(q):
        return [t for t in q.lower().split() if t]

    def _match(self, name, p, tokens):
        if not tokens:
            return True
        hay = " ".join([name, p.get("host", ""), f":{p.get('port', 22)}", p.get("username", ""), p.get("group", ""),
                        " ".join(p.get("tags", [])), p.get("notes", "")]).lower()
        for t in tokens:
            if t.startswith("#"):
                if not any(tag.lower().startswith(t[1:]) for tag in p.get("tags", [])):
                    return False
            elif t.startswith("@"):
                if t[1:] not in (p.get("group") or NO_GROUP).lower():
                    return False
            elif t not in hay:
                return False
        return True

    def _make_item(self, name, p, suffix=""):
        it = QTreeWidgetItem([name, p.get("host", "") + suffix])
        it.setData(0, ROLE, ("profile", name))
        it.setIcon(0, make_icon(self.status.get(name, "unknown"), p.get("color", "")))
        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsDragEnabled)
        it.setForeground(1, QBrush(qcolor("text_secondary")))
        st = self.status.get(name, "unknown")
        tip = [f"<b>{name}</b> — {STATE_TEXT[st]}", f"{p.get('username', '')}@{p.get('host', '')}:{p.get('port', 22)}"]
        if p.get("group"):
            tip.append(_TF('Група: {0}', p['group']))
        if p.get("tags"):
            tip.append(_T("Теги: ") + ", ".join(p["tags"]))
        if p.get("jump"):
            tip.append(_TF('Через: {0}', p['jump']))
        if p.get("notes"):
            tip.append("<i>" + p["notes"][:200].replace("\n", "<br>") + "</i>")
        it.setToolTip(0, "<br>".join(tip))
        return it

    def _header(self, key, text, kind="group", icon=None):
        it = QTreeWidgetItem([text, ""])
        if icon is not None:
            it.setIcon(0, icon.icon())
        it.setData(0, ROLE, (kind, key))
        f = QFont()
        f.setBold(True)
        it.setFont(0, f)
        it.setFlags((it.flags() | Qt.ItemFlag.ItemIsDropEnabled) & ~Qt.ItemFlag.ItemIsDragEnabled)
        return it

    def rebuild(self):
        sel = set(self.tree.selected_profile_names())
        tokens = self._tokens(self.search.text())
        collapsed = set(settings.get("collapsed_groups") or [])
        self._building = True
        self.tree.clear()
        items = {n: p for n, p in self.profiles.items() if self._match(n, p, tokens)}
        searching = bool(tokens)

        if not searching:
            favs = sorted((n for n, p in items.items() if p.get("favorite")), key=str.lower)
            if favs:
                h = self._header("fav", _T("Обрані"), "virtual", FIF.HEART)
                self.tree.addTopLevelItem(h)
                for n in favs:
                    h.addChild(self._make_item(n, items[n]))
                h.setExpanded("virtual:fav" not in collapsed)
            recent = sorted((n for n, p in items.items() if p.get("last_used")),
                            key=lambda n: -items[n]["last_used"])[:5]
            if recent:
                h = self._header("recent", _T("Нещодавні"), "virtual", FIF.HISTORY)
                self.tree.addTopLevelItem(h)
                for n in recent:
                    ago = self._ago(items[n]["last_used"])
                    h.addChild(self._make_item(n, items[n], f"  · {ago}"))
                h.setExpanded("virtual:recent" not in collapsed)

        groups = {}
        for n, p in items.items():
            groups.setdefault((p.get("group") or "").strip() or NO_GROUP, []).append(n)
        if not searching:
            for g in settings.get("extra_groups") or []:
                groups.setdefault(g, [])
        ordered = sorted((g for g in groups if g != NO_GROUP), key=str.lower) + ([NO_GROUP] if NO_GROUP in groups else [])
        for g in ordered:
            names = sorted(groups[g], key=str.lower)
            on = sum(1 for n in names if self.status.get(n) == "online")
            known = sum(1 for n in names if self.status.get(n) in ("online", "offline", "auth"))
            label = f"{g}  ({on}/{len(names)})" if known else f"{g}  ({len(names)})"
            h = self._header(g, label, icon=FIF.FOLDER)
            self.tree.addTopLevelItem(h)
            for n in names:
                h.addChild(self._make_item(n, items[n]))
            h.setExpanded(searching or f"group:{g}" not in collapsed)

        for it in self._all_profile_items():
            if it.data(0, ROLE)[1] in sel:
                it.setSelected(True)
        self._building = False
        total = len(self.profiles)
        online = sum(1 for n in self.profiles if self.status.get(n) == "online")
        shown = _TF(' • показано {0}', len(items)) if searching else ""
        self.footer.setText(_TF('{0} профілів • онлайн {1}{2}', total, online, shown))
        self.tree.fit_columns()

    @staticmethod
    def _ago(ts):
        d = max(0, time.time() - ts)
        if d < 90:
            return _T("щойно")
        if d < 3600:
            return _TF('{0} хв тому', int(d // 60))
        if d < 86400:
            return _TF('{0} год тому', int(d // 3600))
        return _TF('{0} дн тому', int(d // 86400))

    def _all_profile_items(self):
        out = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                out.append(top.child(j))
        return out

    # ------------------------------------------------------------- events
    def _on_expand_changed(self, item):
        if self._building:
            return
        d = item.data(0, ROLE)
        if not d or d[0] == "profile":
            return
        key = f"{'virtual' if d[0] == 'virtual' else 'group'}:{d[1]}"
        coll = set(settings.get("collapsed_groups") or [])
        (coll.discard if item.isExpanded() else coll.add)(key)
        settings.put(collapsed_groups=sorted(coll))

    def _toggle_all(self):
        any_open = any(self.tree.topLevelItem(i).isExpanded() for i in range(self.tree.topLevelItemCount()))
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setExpanded(not any_open)

    def _on_double(self, item, col):
        d = item.data(0, ROLE)
        if not d:
            return
        if d[0] == "profile":
            self.open_requested.emit([d[1]])
        else:
            item.setExpanded(not item.isExpanded())

    def _tree_key(self, e):
        names = self.tree.selected_profile_names()
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and names:
            self.open_requested.emit(names)
        elif e.key() == Qt.Key.Key_Delete and names:
            self.delete_profiles(names)
        elif e.key() == Qt.Key.Key_F2 and len(names) == 1:
            self.edit_profile(names[0])
        else:
            QTreeWidget.keyPressEvent(self.tree, e)

    # ---------------------------------------------------------- operations
    def _groups_for_dialog(self):
        return sorted(set(profiles_io.all_groups(self.profiles)) | set(settings.get("extra_groups") or []), key=str.lower)

    def new_profile(self, preset=None, group=""):
        data = dict(preset or {})
        if group and not data.get("group"):
            data["group"] = group
        dlg = ProfileEditorDialog(self, "", data, self._groups_for_dialog(), list(self.profiles))
        if dlg.exec() == dlg.DialogCode.Accepted:
            profiles_io.upsert(dlg.result_name(), dlg.result_profile())
            self._changed()
            return dlg.result_name()
        return None

    def edit_profile(self, name):
        p = self.profiles.get(name) or profiles_io.get_profile(name)
        if not p:
            return
        dlg = ProfileEditorDialog(self, name, p, self._groups_for_dialog(), list(self.profiles))
        if dlg.exec() == dlg.DialogCode.Accepted:
            new = dlg.result_name()
            prof = dlg.result_profile()
            prof["last_used"] = p.get("last_used", 0)
            profiles_io.upsert(new, prof, old_name=name)
            if new != name and name in self.status:
                self.status[new] = self.status.pop(name)
            self._changed()

    def show_discovery(self):
        """Вікно пошуку пристроїв у мережі (одне на панель): нові профілі одразу з'являються в дереві,
        «Підключитись» відкриває вкладку так само, як подвійний клік по профілю."""
        from .discovery_dialog import open_discovery
        dlg = self._discovery
        if dlg is not None and not sip.isdeleted(dlg) and dlg.isVisible():
            dlg.raise_()
            dlg.activateWindow()
            return dlg
        self._discovery = open_discovery(self.window(), on_added=lambda _n: self._changed(),
                                         on_connect=lambda n: self.open_requested.emit([n]))
        return self._discovery

    def new_group(self):
        name, ok = QInputDialog.getText(self, _T("Нова група"), _T("Назва групи:"))
        name = (name or "").strip()
        if ok and name:
            extra = set(settings.get("extra_groups") or [])
            extra.add(name)
            settings.put(extra_groups=sorted(extra))
            self.rebuild()

    def rename_group(self, group):
        name, ok = QInputDialog.getText(self, _T("Перейменувати групу"), _T("Нова назва:"), text=group)
        name = (name or "").strip()
        if not ok or not name or name == group:
            return
        names = [n for n, p in self.profiles.items() if (p.get("group") or "") == group]
        profiles_io.update_fields(names, group=name)
        extra = set(settings.get("extra_groups") or [])
        if group in extra:
            extra.discard(group)
            extra.add(name)
            settings.put(extra_groups=sorted(extra))
        self._changed()

    def delete_group(self, group):
        names = [n for n, p in self.profiles.items() if (p.get("group") or "") == group]
        if QMessageBox.question(self, _T("Видалити групу"),
                                _TF('Видалити групу «{0}»?\nПрофілі ({1}) НЕ видаляються — вони перейдуть у «{2}».', group, len(names), NO_GROUP),
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if names:
            profiles_io.update_fields(names, group="")
        extra = set(settings.get("extra_groups") or [])
        extra.discard(group)
        settings.put(extra_groups=sorted(extra))
        self._changed()

    def move_profiles(self, names, group, favorite=False):
        if favorite:
            profiles_io.update_fields(names, favorite=True)
        else:
            profiles_io.update_fields(names, group=group)
        self._changed()

    def toggle_favorite(self, names):
        profs = profiles_io.load_profiles()
        make_fav = not all(profs.get(n, {}).get("favorite") for n in names)
        profiles_io.update_fields(names, favorite=make_fav)
        self._changed()

    def duplicate_profiles(self, names):
        new = [profiles_io.duplicate(n) for n in names]
        self._changed()
        return new

    def delete_profiles(self, names):
        msg = (_TF('Видалити профіль «{0}»?', names[0]) if len(names) == 1 else _TF('Видалити {0} профілів?', len(names)))
        if QMessageBox.question(self, _T("Видалити"), msg + _T("\nПароль також буде видалено із системного сховища."),
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        profiles_io.delete(names)
        self._changed()

    def bulk_edit(self, names):
        dlg = BulkEditDialog(self, len(names), self._groups_for_dialog())
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        changes, add_tags = dlg.changes()
        if not changes and not add_tags:
            return
        profs = profiles_io.load_profiles()
        for n in names:
            if n in profs:
                profs[n].update(changes)
                if add_tags:
                    profs[n]["tags"] = sorted(set(profs[n].get("tags", [])) | set(add_tags), key=str.lower)
        profiles_io.save_profiles(profs)
        self._changed()

    def move_dialog(self, names):
        groups = self._groups_for_dialog()
        g, ok = QInputDialog.getItem(self, _T("Перемістити в групу"), _T("Група (можна ввести нову):"), [NO_GROUP] + groups, 0, True)
        if ok:
            g = g.strip()
            profiles_io.update_fields(names, group="" if g == NO_GROUP else g)
            self._changed()

    def _changed(self):
        self.reload()
        self.data_changed.emit()

    # ---------------------------------------------------------- context menu
    def _context_menu(self, pos: QPoint):
        item = self.tree.itemAt(pos)
        menu = QMenu(self)
        names = self.tree.selected_profile_names()
        kind = self.tree.kind(item) if item else None

        def act(text, fn):
            menu.addAction(menu_action(text, self, lambda _=False: fn()))

        if kind == "profile" and item.data(0, ROLE)[1] not in names:
            self.tree.clearSelection()
            item.setSelected(True)
            names = [item.data(0, ROLE)[1]]
        if kind == "profile" and names:
            if len(names) == 1:
                n = names[0]
                act(_T("🔌 Підключитись (нова вкладка)"), lambda: self.open_requested.emit([n]))
                act(_T("✏️ Редагувати…"), lambda: self.edit_profile(n))
                act(_T("📈 Метрики пристрою"), lambda: self.metrics_requested.emit(n))
                menu.addSeparator()
                fav = self.profiles.get(n, {}).get("favorite")
                act(_T("☆ Прибрати з обраних") if fav else _T("⭐ Додати в обрані"), lambda: self.toggle_favorite([n]))
                act(_T("📄 Дублювати"), lambda: self.duplicate_profiles([n]))
                act(_T("📁 Перемістити в групу…"), lambda: self.move_dialog([n]))
                menu.addSeparator()
                act(_T("🗑 Видалити"), lambda: self.delete_profiles([n]))
            else:
                act(_TF('🔌 Відкрити вибрані ({0}) вкладками', len(names)), lambda: self.open_requested.emit(names))
                act(_TF('🛠 Змінити поля у {0} профілях…', len(names)), lambda: self.bulk_edit(names))
                act(_T("📁 Перемістити в групу…"), lambda: self.move_dialog(names))
                act(_T("⭐ Обрані: додати/прибрати"), lambda: self.toggle_favorite(names))
                act(_T("📄 Дублювати вибрані"), lambda: self.duplicate_profiles(names))
                menu.addSeparator()
                act(_TF('🗑 Видалити {0} профілів', len(names)), lambda: self.delete_profiles(names))
        elif kind == "group":
            g = item.data(0, ROLE)[1]
            members = [item.child(i).data(0, ROLE)[1] for i in range(item.childCount())]
            if members:
                act(_TF('🔌 Відкрити всю групу ({0}) вкладками', len(members)), lambda: self.open_requested.emit(members))
                act(_T("🛠 Змінити поля в усій групі…"), lambda: self.bulk_edit(members))
            act(_T("➕ Новий профіль у цій групі"), lambda: self.new_profile(group="" if g == NO_GROUP else g))
            if g != NO_GROUP:
                menu.addSeparator()
                act(_T("✏️ Перейменувати групу…"), lambda: self.rename_group(g))
                act(_T("🗑 Видалити групу"), lambda: self.delete_group(g))
        else:
            act(_T("➕ Новий профіль"), self.new_profile)
            act(_T("📁 Нова група"), self.new_group)
            menu.addSeparator()
            act(_T("🔎 Знайти пристрої в мережі…"), self.show_discovery)
        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(pos))
