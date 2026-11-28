"""Embedded Dev Toolkit — точка входу.

Структура:
    core/          спільне: шляхи даних, налаштування, тема, сповіщення, UI-цеглинки
    ssh/           уся SSH/SFTP-логіка (термінали, файли, сервіси, GPIO, моніторинг груп, метрики)
    serial_tools/  Serial-монітор, графіки, пакети, CRC, інструменти розробника, визначення портів
    firmware/      прошивка ESP32 (esptool) і STM32 (UART-загрузчик / ST-Link / DFU)
    shell/         головне вікно з навігацією і головне меню
"""
import sys

from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication

from core.notifier import make_icon
from core.styles import setup_app_theme


def fit_to_screen(window, pref_w=1600, pref_h=960):
    """Розмір вікна не більший за доступну площу екрана (без панелі задач) + центрування."""
    screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    w = min(pref_w, int(avail.width() * 0.95))
    h = min(pref_h, int(avail.height() * 0.92))
    window.resize(w, h)
    frame = window.frameGeometry()
    frame.moveCenter(avail.center())
    window.move(max(avail.left(), frame.left()), max(avail.top(), frame.top()))


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("SSH-SFTP-Manager")     # не змінювати: від цього залежить папка з профілями
    app.setApplicationDisplayName("Embedded Dev Toolkit")
    app.setDesktopFileName("ssh-sftp-manager")
    # Іконку ставимо ДО створення вікна — тоді вона одразу є в панелі задач
    app.setWindowIcon(make_icon())
    setup_app_theme(app)

    from shell.window import ShellWindow   # імпорт після QApplication (віджети створюються при імпорті налаштувань)
    window = ShellWindow()
    window.setWindowIcon(app.windowIcon())
    fit_to_screen(window)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
