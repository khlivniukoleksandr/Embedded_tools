"""Embedded Dev Toolkit — точка входу.

Структура:
    core/          спільне: шляхи даних, налаштування, тема, сповіщення, UI-цеглинки
    ssh/           уся SSH/SFTP-логіка (термінали, файли, сервіси, GPIO, моніторинг груп, метрики)
    serial_tools/  Serial-монітор, графіки, пакети, CRC, інструменти розробника, визначення портів
    firmware/      прошивка ESP32 (esptool) і STM32 (UART-загрузчик / ST-Link / DFU)
    shell/         головне вікно з навігацією і головне меню
"""
import datetime
import faulthandler
import sys
import threading
import traceback

from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication, QMessageBox

from core.app_paths import data_file
from core.notifier import make_icon
from core.styles import setup_app_theme

CRASH_LOG = data_file("crash.log")
_fault_file = None
_in_dialog = False


def _log_exception(exc_type, exc, tb, where="main"):
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    try:
        with open(CRASH_LOG, "a", encoding="utf-8") as f:
            f.write(f"\n===== {stamp} [{where}] =====\n{text}")
    except Exception:
        pass
    if sys.stderr:
        sys.stderr.write(text)
    return text


def _excepthook(exc_type, exc, tb):
    """PyQt6 за замовчуванням робить abort() на будь-якому неперехопленому винятку в слоті.
    Логуємо і показуємо помилку, але програма продовжує працювати."""
    global _in_dialog
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    text = _log_exception(exc_type, exc, tb)
    if _in_dialog or QApplication.instance() is None:
        return
    _in_dialog = True
    try:
        box = QMessageBox(QMessageBox.Icon.Critical, "Помилка",
                          f"{exc_type.__name__}: {exc}\n\nДеталі записано в:\n{CRASH_LOG}")
        box.setDetailedText(text)
        box.exec()
    finally:
        _in_dialog = False


def _thread_excepthook(args):
    # Python-потоки (threading.Thread): тільки лог, GUI з чужого потоку чіпати не можна
    _log_exception(args.exc_type, args.exc_value, args.exc_traceback,
                   where=f"thread {args.thread.name if args.thread else '?'}")


def install_crash_handlers():
    global _fault_file
    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    try:
        # SIGSEGV/SIGABRT на рівні C — хоча б Python-стек у лог
        _fault_file = open(CRASH_LOG, "a", encoding="utf-8")
        faulthandler.enable(_fault_file, all_threads=True)
    except Exception:
        pass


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
    install_crash_handlers()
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
