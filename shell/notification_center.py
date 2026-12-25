"""Центр сповіщень: висувна панель біля бічної навігації з історією подій Notifier.

Групи за днями (Сьогодні / Вчора / дата), фільтр за видом, пошук, «прочитати все», очищення, прибирання окремих подій;
клік по події з відомим розділом (Notice.source) відкриває цей розділ."""

import html
import time
from datetime import date, datetime

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QKeySequence, QPainter, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    SearchLineEdit,
    StrongBodyLabel,
    TransparentPushButton,
    TransparentToolButton,
)
from qfluentwidgets import FluentIcon as FIF

from core.app_settings import settings
from core.i18n import _T, _TF
from core.notifier import kind_info
from core.theme import FONT_PX, RADIUS, rgba, tok
from core.ui import EmptyState, set_font_px, set_secondary, theme_changed

PANEL_W = 420
MAX_SHOWN = 200  # більше карток за раз не будуємо — історія до 500, а пошук звужує
SLIDE_MS = 170
FILTER_KEYS = ("all", "error", "warning", "success", "info")
# вид Notifier (після kind_info) → група фільтра і токен кольору
_GROUP = {
    "error": "error",
    "offline": "error",
    "warning": "warning",
    "success": "success",
    "online": "success",
    "info": "info",
}
_GROUP_TOKEN = {
    "error": "danger",
    "warning": "warning",
    "success": "success",
    "info": "info",
}
_GROUP_ICON = {
    "error": FIF.CLOSE,
    "warning": FIF.INFO,
    "success": FIF.ACCEPT,
    "info": FIF.RINGER,
}


def kind_group(kind):
    """Вид сповіщення ("err", "offline", "ok"…) → група фільтра: error | warning | success | info."""
    return _GROUP.get(kind_info(kind)[0], "info")


def filter_notices(items, group="all", query=""):
    """Події з потрібної групи, що містять усі слова запиту (у назві, тексті чи розділі) — новіші спочатку."""
    words = query.lower().split()
    out = []
    for n in sorted(items, key=lambda x: x.ts, reverse=True):
        if group != "all" and kind_group(n.kind) != group:
            continue
        hay = f"{n.title} {n.text} {source_title(n.source)}".lower()
        if all(w in hay for w in words):
            out.append(n)
    return out


def group_counts(items):
    """{група фільтра: кількість} для чипів; "all" — усього."""
    counts = dict.fromkeys(FILTER_KEYS, 0)
    for n in items:
        counts[kind_group(n.kind)] += 1
    counts["all"] = len(items)
    return counts


def day_label(ts, now=None):
    """Заголовок групи дня: «Сьогодні», «Вчора», «Пн, 22.12» (цей рік) або «22.12.2025»."""
    now = time.time() if now is None else now
    d, today = date.fromtimestamp(ts), date.fromtimestamp(now)
    delta = (today - d).days
    if delta == 0:
        return _T("Сьогодні")
    if delta == 1:
        return _T("Вчора")
    if d.year != today.year:
        return d.strftime("%d.%m.%Y")
    weekdays = (_T("Пн"), _T("Вт"), _T("Ср"), _T("Чт"), _T("Пт"), _T("Сб"), _T("Нд"))
    return f"{weekdays[d.weekday()]}, {d.strftime('%d.%m')}"


def relative_time(ts, now=None):
    """Час події для картки: «щойно», «5 хв тому», «3 год тому» (сьогодні), інакше «ГГ:ХХ» (дата — у заголовку групи)."""
    now = time.time() if now is None else now
    sec = max(0, int(now - ts))
    if sec < 60:
        return _T("щойно")
    if sec < 3600:
        return _TF("{0} хв тому", sec // 60)
    if date.fromtimestamp(ts) == date.fromtimestamp(now):
        return _TF("{0} год тому", sec // 3600)
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def source_title(source):
    """Ключ розділу → назва для картки ("" — розділ невідомий)."""
    if not source:
        return ""
    if source == "settings":
        return _T("Налаштування")
    from core.icons import BY_KEY

    entry = BY_KEY.get(source)
    return entry[1] if entry else ""


def _kind_badge(group, size=32):
    """Іконка виду в м'якому колі кольору групи."""
    t = tok()
    col = t[_GROUP_TOKEN[group]]
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    soft = QColor(col)
    soft.setAlphaF(0.16)
    p.setBrush(soft)
    p.drawEllipse(QRectF(0, 0, size, size))
    pad = 9
    _GROUP_ICON[group].icon(color=QColor(col)).paint(
        p, pad, pad, size - 2 * pad, size - 2 * pad
    )
    p.end()
    return pm


class NoticeCard(QFrame):
    """Картка однієї події. activated(id) — клік по картці, dismissed(id) — хрестик."""

    activated = pyqtSignal(int)
    dismissed = pyqtSignal(int)

    def __init__(self, notice, fresh, now, parent=None):
        super().__init__(parent)
        self.notice_id = notice.id
        self.source = notice.source
        self.setObjectName("nccard")
        self.setProperty("fresh", bool(fresh))
        if notice.source:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        group = kind_group(notice.kind)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 8, 10)
        lay.setSpacing(12)
        badge = QLabel()
        badge.setPixmap(_kind_badge(group))
        badge.setFixedSize(32, 32)
        lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(6)
        title = StrongBodyLabel(notice.title)
        title.setWordWrap(True)
        if not fresh:
            f = title.font()
            f.setWeight(QFont.Weight.Normal)
            title.setFont(f)
        head.addWidget(title, 1)
        self.when = set_secondary(CaptionLabel(relative_time(notice.ts, now)))
        self.when.setToolTip(
            datetime.fromtimestamp(notice.ts).strftime("%d.%m.%Y %H:%M:%S")
        )
        head.addWidget(self.when, 0, Qt.AlignmentFlag.AlignTop)
        self.btn_x = TransparentToolButton(FIF.CLOSE)
        self.btn_x.setFixedSize(24, 24)
        self.btn_x.setIconSize(self.btn_x.iconSize() * 0.75)
        self.btn_x.setToolTip(_T("Прибрати"))
        self.btn_x.clicked.connect(lambda: self.dismissed.emit(self.notice_id))
        self.btn_x.hide()
        head.addWidget(self.btn_x, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(head)
        if notice.text:
            body = set_secondary(
                BodyLabel(html.escape(notice.text).replace("\n", "<br>"))
            )
            body.setTextFormat(Qt.TextFormat.RichText)
            body.setWordWrap(True)
            col.addWidget(body)
        where = source_title(notice.source)
        if where:
            link = CaptionLabel(f"{where}  ›")
            link.setObjectName("ncsource")
            # Fluent-мітка фарбує себе сама — QSS батька її не перекриває
            link.setTextColor(QColor(tok(False)["accent_text"]), QColor(tok(True)["accent_text"]))
            col.addWidget(link)
        lay.addLayout(col, 1)
        if fresh:
            self.setAccessibleDescription(_T("нове"))

    def enterEvent(self, e):
        self.when.hide()
        self.btn_x.show()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.btn_x.hide()
        self.when.show()
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            e.position().toPoint()
        ):
            self.activated.emit(self.notice_id)
        super().mouseReleaseEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.property("fresh"):  # крапка «нове» ліворуч
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(tok()["accent"]))
            p.drawEllipse(QRectF(3, 24, 6, 6))
            p.end()


class _Scrim(QWidget):
    """Напівпрозоре затемнення вмісту під панеллю; клік — закрити панель."""

    clicked = pyqtSignal()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 70))
        p.end()

    def mousePressEvent(self, _e):
        self.clicked.emit()


class NotificationCenter(QFrame):
    """Висувна панель центру сповіщень. Створюється вікном оболонки: NotificationCenter(window, notifier).

    open_source(key) — клік по події з відомим розділом; open_settings() — посилання «Налаштування сповіщень»."""

    open_source = pyqtSignal(str)
    open_settings = pyqtSignal()

    def __init__(self, window, notifier):
        super().__init__(window)
        self.win = window
        self.notifier = notifier
        self.group = "all"
        self._marking = False  # захист від повторного входу: mark_all_read сам шле history_changed
        self._fresh = (
            set()
        )  # непрочитані на момент відкриття — лишаються позначені, доки панель відкрита
        self.setObjectName("ncpanel")
        self.scrim = _Scrim(window)
        self.scrim.clicked.connect(self.close_panel)
        self.scrim.hide()
        self.hide()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        top = QVBoxLayout()
        top.setContentsMargins(20, 18, 14, 10)
        top.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(
            set_font_px(
                StrongBodyLabel(_T("Сповіщення")),
                FONT_PX["subtitle"] + 2,
                QFont.Weight.DemiBold,
            )
        )
        self.lbl_count = set_secondary(CaptionLabel(""))
        head.addWidget(self.lbl_count, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        b_settings = TransparentToolButton(FIF.SETTING)
        b_settings.setToolTip(_T("Налаштування сповіщень"))
        b_settings.clicked.connect(
            lambda: (self.close_panel(), self.open_settings.emit())
        )
        head.addWidget(b_settings)
        b_close = TransparentToolButton(FIF.CLOSE)
        b_close.setToolTip(_T("Закрити (Esc)"))
        b_close.clicked.connect(self.close_panel)
        head.addWidget(b_close)
        top.addLayout(head)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(_T("Пошук у сповіщеннях"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self.rebuild())
        top.addWidget(self.search)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.chips = {}
        names = {
            "all": _T("Усі"),
            "error": _T("Помилки"),
            "warning": _T("Увага"),
            "success": _T("Успіх"),
            "info": _T("Інфо"),
        }
        for key in FILTER_KEYS:
            b = QPushButton(names[key])
            b.setObjectName("ncchip")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setProperty("base", names[key])
            b.clicked.connect(lambda _=False, k=key: self.set_group(k))
            chips.addWidget(b)
            self.chips[key] = b
        chips.addStretch(1)
        top.addLayout(chips)
        lay.addLayout(top)

        self.list_area = QScrollArea()
        self.list_area.setWidgetResizable(True)
        self.list_area.setFrameShape(QFrame.Shape.NoFrame)
        self.list_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.list_body = QWidget()
        self.list_body.setObjectName("nclist")
        self.list_lay = QVBoxLayout(self.list_body)
        self.list_lay.setContentsMargins(12, 4, 12, 12)
        self.list_lay.setSpacing(4)
        self.list_area.setWidget(self.list_body)
        lay.addWidget(self.list_area, 1)
        self.empty = EmptyState(
            FIF.RINGER,
            _T("Сповіщень немає"),
            _T(
                "Тут збиратимуться події: підключення пристроїв, стан SSH-груп, результати "
                "прошивки й оновлення."
            ),
        )
        lay.addWidget(self.empty, 1)

        foot = QFrame()
        foot.setObjectName("ncfoot")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(12, 8, 12, 8)
        self.btn_read = TransparentPushButton(
            FIF.ACCEPT, _T("Позначити все прочитаним")
        )
        self.btn_read.clicked.connect(self.mark_all_read)
        fl.addWidget(self.btn_read)
        fl.addStretch(1)
        self.btn_clear = TransparentPushButton(FIF.DELETE, _T("Очистити"))
        self.btn_clear.clicked.connect(self.clear)
        fl.addWidget(self.btn_clear)
        lay.addWidget(foot)

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(36)
        shadow.setOffset(6, 0)
        shadow.setColor(QColor(0, 0, 0, 90))
        self.setGraphicsEffect(shadow)
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.setDuration(SLIDE_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        QShortcut(
            QKeySequence("Escape"),
            self,
            activated=self.close_panel,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        self._rebuild_timer = QTimer(self, singleShot=True, interval=0)
        self._rebuild_timer.timeout.connect(self.rebuild)
        self._clock = QTimer(
            self, interval=30_000
        )  # «5 хв тому» старіє, поки панель відкрита
        self._clock.timeout.connect(self.rebuild)
        notifier.history_changed.connect(self._on_history)
        settings.changed.connect(self._restyle)
        self._restyle()
        self._update_chips()

    # ------------------------------------------------------------------ відкриття / закриття
    def is_open(self):
        return self.isVisible()

    def toggle(self):
        if self.is_open():
            self.close_panel()
        else:
            self.open_panel()

    def open_panel(self):
        """Показати панель: непрочитані позначаються прочитаними (лічильник на дзвіночку зникає)."""
        self._fresh = {n.id for n in self.notifier.history if not n.read}
        self.notifier.mark_all_read()
        self.rebuild()
        self.reposition()
        self.scrim.show()
        self.scrim.raise_()
        self.show()
        self.raise_()
        end = self.pos()
        self._anim.stop()
        self._anim.setStartValue(end - QPoint(32, 0))
        self._anim.setEndValue(end)
        self._anim.start()
        self._clock.start()
        self.search.setFocus()

    def close_panel(self):
        self._clock.stop()
        self._anim.stop()
        self.hide()
        self.scrim.hide()
        self._fresh = set()

    def reposition(self):
        """Панель — праворуч від бічної навігації, на всю висоту вікна; затемнення — на весь вміст."""
        rail = getattr(self.win, "rail", None)
        x = rail.width() if rail is not None else 0
        h = self.win.height()
        self.scrim.setGeometry(x, 0, max(0, self.win.width() - x), h)
        self.setGeometry(x, 0, min(PANEL_W, max(320, self.win.width() - x)), h)

    # ------------------------------------------------------------------ дії
    def set_group(self, key):
        self.group = key if key in FILTER_KEYS else "all"
        self.rebuild()

    def mark_all_read(self):
        self._fresh = set()
        self.notifier.mark_all_read()
        self.rebuild()

    def clear(self):
        self._fresh = set()
        self.notifier.clear_history()

    def _on_history(self):
        if self.is_open():
            # користувач уже дивиться на список: нові події — «нові» в списку, але не на дзвіночку
            if not self._marking:
                self._marking = True
                try:
                    self._fresh.update(n.id for n in self.notifier.history if not n.read)
                    self.notifier.mark_all_read()
                finally:
                    self._marking = False
            self._rebuild_timer.start()  # сплеск подій → одна перебудова
        else:
            self._update_chips()

    def _activate(self, notice_id):
        n = next((x for x in self.notifier.history if x.id == notice_id), None)
        if n is None or not n.source:
            return
        self.close_panel()
        self.open_source.emit(n.source)

    # ------------------------------------------------------------------ вміст
    def _update_chips(self):
        counts = group_counts(self.notifier.history)
        for key, b in self.chips.items():
            n = counts[key]
            b.setText(
                f"{b.property('base')}  {n}"
                if n and key != "all"
                else b.property("base")
            )
            b.setChecked(key == self.group)
        unread = self.notifier.unread_count() + len(self._fresh)
        total = len(self.notifier.history)
        self.lbl_count.setText(
            _TF("{0} нових", unread)
            if unread
            else (_TF("усього {0}", total) if total else "")
        )
        self.btn_read.setEnabled(bool(unread))
        self.btn_clear.setEnabled(bool(total))

    def rebuild(self):
        """Перемалювати список за поточними фільтром і пошуком."""
        while self.list_lay.count():
            item = self.list_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._update_chips()
        items = filter_notices(self.notifier.history, self.group, self.search.text())
        has_any = bool(self.notifier.history)
        self.list_area.setVisible(bool(items))
        self.empty.setVisible(not items)
        if not items:
            if has_any:
                self.empty.title_label.setText(_T("Нічого не знайдено"))
                self.empty.hint_label.setText(_T("Змініть фільтр або пошуковий запит."))
            else:
                self.empty.title_label.setText(_T("Сповіщень немає"))
                self.empty.hint_label.setText(
                    _T(
                        "Тут збиратимуться події: підключення пристроїв, стан SSH-груп, "
                        "результати прошивки й оновлення."
                    )
                )
            return
        now = time.time()
        last_day = None
        for n in items[:MAX_SHOWN]:
            day = day_label(n.ts, now)
            if day != last_day:
                hdr = set_secondary(CaptionLabel(day))
                hdr.setObjectName("ncday")
                set_font_px(hdr, FONT_PX["caption"], QFont.Weight.DemiBold)
                self.list_lay.addWidget(hdr)
                last_day = day
            card = NoticeCard(n, n.id in self._fresh or not n.read, now)
            card.activated.connect(self._activate)
            card.dismissed.connect(self.notifier.dismiss)
            self.list_lay.addWidget(card)
        if len(items) > MAX_SHOWN:
            more = set_secondary(
                CaptionLabel(
                    _TF("Показано {0} з {1} — уточніть пошук", MAX_SHOWN, len(items))
                )
            )
            more.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.list_lay.addWidget(more)
        self.list_lay.addStretch(1)

    def _restyle(self):
        if not theme_changed(self):
            return
        t = tok()
        r = RADIUS["md"] + 2
        self.setStyleSheet(
            f"QFrame#ncpanel {{ background: {t['bg_window']}; border-right: 1px solid {t['border']}; }}"
            f"QScrollArea, QWidget#nclist {{ background: transparent; }}"
            f"QFrame#nccard {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: {r}px; }}"
            f"QFrame#nccard:hover {{ border-color: {t['border_strong']}; }}"
            f'QFrame#nccard[fresh="true"] {{ background: {t["surface"]}; border-color: {rgba(t["accent"], 0.45)}; }}'
            f"QLabel {{ background: transparent; }}"
            f"QLabel#ncday {{ padding: 10px 4px 2px 4px; }}"
            f"QLabel#ncsource {{ padding-top: 2px; }}"
            f"QPushButton#ncchip {{ border: 1px solid {t['border']}; border-radius: 13px; padding: 3px 11px;"
            f" background: {t['surface']}; color: {t['text']}; font-size: {FONT_PX['caption']}px; min-height: 18px; }}"
            f"QPushButton#ncchip:hover {{ border-color: {t['border_strong']}; }}"
            f"QPushButton#ncchip:checked {{ background: {t['accent']}; border-color: {t['accent']};"
            f" color: {t['on_accent']}; font-weight: 600; }}"
            f"QPushButton#ncchip:focus {{ outline: none; border-color: {t['accent']}; }}"
            f"QFrame#ncfoot {{ background: transparent; border-top: 1px solid {t['divider']}; }}"
        )
        if self.is_open():
            self.rebuild()
