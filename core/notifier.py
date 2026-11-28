"""Сповіщення: системні (іконка в треї — Windows / macOS / Linux) + вбудовані «тости» як запасний варіант
(наприклад, у GNOME без трею або коли вікно активне)."""
from PyQt6.QtCore import Qt, QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap, QAction
from PyQt6.QtWidgets import QApplication, QFrame, QLabel, QMenu, QSystemTrayIcon, QVBoxLayout, QWidget

from .app_settings import settings

KIND_COLOR = {"online": "#22c55e", "offline": "#ef4444", "alert": "#f59e0b", "info": "#38bdf8"}


def make_icon(accent="#0078d4"):
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(accent))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    p.setPen(QColor("#ffffff"))
    f = QFont()
    f.setBold(True)
    f.setPixelSize(30)
    p.setFont(f)
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "SSH")
    p.end()
    return QIcon(pm)


class ToastHost(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window_ = window
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(8)
        self.hide()

    def add(self, title, text, kind, ms=9000):
        card = QFrame()
        color = KIND_COLOR.get(kind, KIND_COLOR["info"])
        light = QApplication.palette().window().color().lightness() > 140
        bg, fg = ("#ffffff", "#1f1f1f") if light else ("#262626", "#f5f5f5")
        card.setStyleSheet(f"QFrame {{ background:{bg}; border:1px solid {color}; border-left:5px solid {color};"
                           f" border-radius:8px; }} QLabel {{ border:none; color:{fg}; background:transparent; }}")
        l = QVBoxLayout(card)
        l.setContentsMargins(12, 8, 12, 8)
        t = QLabel(f"<b>{title}</b>")
        b = QLabel(text)
        b.setWordWrap(True)
        l.addWidget(t)
        l.addWidget(b)
        card.setFixedWidth(380)
        card.mousePressEvent = lambda e, c=card: self._remove(c)
        self._lay.addWidget(card)
        while self._lay.count() > 5:
            old = self._lay.takeAt(0).widget()
            if old:
                old.deleteLater()
        self.show()
        self.reposition()
        self.raise_()
        QTimer.singleShot(ms, lambda c=card: self._remove(c))
        return card

    def _remove(self, card):
        try:
            self._lay.removeWidget(card)
            card.deleteLater()
        except RuntimeError:
            pass
        self.reposition()

    def reposition(self):
        self.adjustSize()
        if self._lay.count() == 0:
            self.hide()
            return
        w = self.window_
        self.move(max(0, w.width() - self.width() - 18), max(0, w.height() - self.height() - 18))


class Notifier(QObject):
    shown = pyqtSignal(str, str, str)
    open_requested = pyqtSignal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.history = []
        self.toasts = ToastHost(window)
        self.tray = None
        try:
            if QSystemTrayIcon.isSystemTrayAvailable():
                self.tray = QSystemTrayIcon(make_icon(settings.get("accent")), window)
                self.tray.setToolTip("SSH & SFTP manager")
                menu = QMenu()
                a_open = QAction("Відкрити", menu)
                a_open.triggered.connect(self.open_requested.emit)
                a_quit = QAction("Вийти", menu)
                a_quit.triggered.connect(window.close)
                menu.addAction(a_open)
                menu.addSeparator()
                menu.addAction(a_quit)
                self._menu = menu
                self.tray.setContextMenu(menu)
                self.tray.messageClicked.connect(self.open_requested.emit)
                self.tray.activated.connect(
                    lambda reason: self.open_requested.emit()
                    if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
                    else None)
                self.tray.show()
        except Exception:
            self.tray = None

    @property
    def has_system_tray(self):
        return self.tray is not None and QSystemTrayIcon.supportsMessages()

    def show_message(self, title, text, kind="info"):
        self.history.append((title, text, kind))
        sent_system = False
        if self.has_system_tray:
            try:
                icon = {"alert": QSystemTrayIcon.MessageIcon.Warning,
                        "offline": QSystemTrayIcon.MessageIcon.Critical}.get(kind, QSystemTrayIcon.MessageIcon.Information)
                self.tray.showMessage(title, text, icon, 8000)
                sent_system = True
            except Exception:
                sent_system = False
        # у вікні показуємо тост, якщо системного сповіщення нема або програма зараз на екрані
        if not sent_system or self.window.isActiveWindow():
            self.toasts.add(title, text, kind)
        self.shown.emit(title, text, kind)

    def reposition(self):
        self.toasts.reposition()

    def shutdown(self):
        try:
            if self.tray:
                self.tray.hide()
        except Exception:
            pass
