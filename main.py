"""Embedded Dev Toolkit — точка входу.

Структура:
    core/          спільне: шляхи даних, налаштування, тема, сповіщення, UI-цеглинки
    ssh/           уся SSH/SFTP-логіка (термінали, файли, сервіси, GPIO, моніторинг груп, метрики)
    serial_tools/  Serial-монітор, графіки, пакети, CRC, інструменти розробника, визначення портів
    firmware/      прошивка ESP32 (esptool) і STM32 (UART-загрузчик / ST-Link / DFU)
    shell/         головне вікно з навігацією і головне меню
"""
from core.i18n import _T, _TF
import datetime
import faulthandler
import os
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
_prev_fatal = ""


def report_issue(title, details="", parent=None):
    """Відкрити в браузері новий issue з уже заповненим, знеособленим текстом."""
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QDesktopServices
    from core import crash_report
    QDesktopServices.openUrl(QUrl(crash_report.issue_url(title, details)))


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
        from core import crash_report
        box = QMessageBox(QMessageBox.Icon.Critical, _T("Помилка"),
                          _TF('{0}: {1}\n\nДеталі записано в:\n{2}', exc_type.__name__, exc, CRASH_LOG))
        box.setDetailedText(text)
        b_report = box.addButton(_T("🐞 Повідомити на GitHub"), QMessageBox.ButtonRole.ActionRole)
        b_report.setToolTip(crash_report.explain())
        b_copy = box.addButton(_T("Копіювати"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is b_report:
            report_issue(crash_report.title_for(text), text)
        elif box.clickedButton() is b_copy:
            QApplication.clipboard().setText(crash_report.issue_body(text))
    finally:
        _in_dialog = False


def _thread_excepthook(args):
    # Python-потоки (threading.Thread): тільки лог, GUI з чужого потоку чіпати не можна
    _log_exception(args.exc_type, args.exc_value, args.exc_traceback,
                   where=f"thread {args.thread.name if args.thread else '?'}")


def install_crash_handlers():
    global _fault_file, _prev_fatal
    from core import crash_report
    _prev_fatal = crash_report.last_session_fatal(CRASH_LOG)   # минулий запуск завершився аварійно (SIGSEGV тощо)?
    crash_report.mark_session_start(CRASH_LOG, datetime.datetime.now().isoformat(timespec="seconds"))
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


def self_test():
    """dev-toolkit --self-test: чи всі компоненти потрапили в збірку (для діагностики на іншій машині)."""
    checks = []

    def check(name, fn):
        try:
            checks.append((name, True, str(fn() or "ok")))
        except Exception as e:
            checks.append((name, False, f"{type(e).__name__}: {e}"))
    check("esptool", lambda: __import__("esptool").__version__)
    check("espefuse", lambda: __import__("espefuse") and "ok")
    check("esp_coredump", lambda: __import__("esp_coredump.corefile.loader") and "ok")
    check("nvs_partition_gen", lambda: __import__("esp_idf_nvs_partition_gen.nvs_partition_gen") and "ok")
    def pyocd_plugins():
        from pyocd.core.plugin import load_plugin_classes_of_type
        found = {}
        load_plugin_classes_of_type("pyocd.probe", found, object)
        if not found:
            raise RuntimeError(_T("плагіни програматорів не знайдено (метадані pyocd не в збірці?)"))
        return ", ".join(sorted(found))
    check("pyocd probes", pyocd_plugins)
    check("pyocd svd", lambda: _TF('{0} файлів', len(__import__('debug.svd', fromlist=['x']).builtin_list())))
    check("libusb", lambda: __import__("libusb_package").find_library("libusb-1.0") or _T("не знайдено"))
    check("bleak", lambda: __import__("bleak") and "ok")
    check("zeroconf", lambda: __import__("zeroconf").__version__)
    check("paho-mqtt", lambda: __import__("paho.mqtt").mqtt.__version__)
    check("cbor2", lambda: __import__("cbor2") and "ok")
    check("pyftdi", lambda: __import__("pyftdi").__version__)
    if sys.platform.startswith("linux"):           # smbus2 = Linux i2c-dev (на Windows немає fcntl)
        check("smbus2", lambda: __import__("smbus2") and "ok")
    check("pyelftools", lambda: __import__("elftools").__version__)
    def qt_multimedia():
        import glob
        from PyQt6 import QtMultimedia  # noqa: F401  — камери: USB (QCamera) і RTSP (QMediaPlayer)
        from PyQt6.QtCore import QLibraryInfo
        d = os.path.join(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath), "multimedia")
        found = [os.path.basename(p) for p in glob.glob(os.path.join(d, "*"))]
        if not any("ffmpeg" in f for f in found):
            raise RuntimeError(_TF('немає плагіна FFmpeg у {0}', d))
        return ", ".join(found)
    check("qt multimedia", qt_multimedia)
    check("luckfox stub", lambda: _TF('{0} байт', len(__import__('linux_boards.stublib', fromlist=['x']).empty_shared_object())))
    check("ssh-serial agent", lambda: _TF('{0} байт', len(__import__('serial_tools.ssh_serial', fromlist=['x']).agent_command("list"))))

    def reference_articles():
        from reference.library import load_articles
        n = (len(load_articles("uk")), len(load_articles("en")))
        if min(n) < 10:
            raise RuntimeError(f"articles uk/en = {n}")
        return f"uk {n[0]}, en {n[1]}"
    check("reference", reference_articles)

    def drones_tools():
        """Декодер Blackbox, FFT, прошивальник, симулятор логу DataFlash — без зовнішніх утиліт."""
        from drones import blackbox, fft, flasher, forward, mission  # noqa: F401
        from serial_tools.sim.df_sample import build
        img = bytes(range(256)) * 4
        fw = flasher.load_firmware(flasher.make_firmware(img, 140))
        if fw["image"] != img:
            raise RuntimeError("apj roundtrip")
        import math
        t = [i / 1000 for i in range(2048)]
        peak = fft.spectrum(t, [math.sin(2 * math.pi * 100 * x) for x in t])["peaks"][0][0]
        if abs(peak - 100) > 2:
            raise RuntimeError(f"fft peak {peak}")
        return f"df {len(build(short=True)) // 1024} KB, fft {peak:.0f} Hz"
    check("drones", drones_tools)

    def reports():
        """Звіт метрик PDF / Excel / HTML з синтетичних даних (QPdfWriter, openpyxl, аналітика)."""
        import tempfile
        import time
        if QApplication.instance() is None and not os.environ.get("QT_QPA_PLATFORM") and not (
                os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and sys.platform.startswith("linux"):
            os.environ["QT_QPA_PLATFORM"] = "offscreen"             # перевірка без дисплея (CI, SSH)
        app = QApplication.instance() or QApplication(["self-test"])  # noqa: F841 — QPdfWriter потребує застосунку
        from ssh import metrics_report as mr
        from ssh.metrics_store import MetricsStore
        d = tempfile.mkdtemp(prefix="edt_rep_")
        st = MetricsStore(os.path.join(d, "m.db"), retention_days=30)
        now = time.time()
        for i in range(300):
            st.add("dev", online=i % 50 != 7, ts=now - (300 - i) * 300, temp=50 + i % 20, mem=40 + i / 30, disk=60,
                   ping=10, uptime=1000 + i * 300, net_rx=1000.0)
        reps = mr.collect(st, [mr.ReportItem("dev", now - 86400, now)], {})
        sizes = []
        for ext, fn in (("pdf", mr.export_pdf), ("xlsx", mr.export_xlsx), ("html", mr.export_html)):
            p = fn(reps, os.path.join(d, "r." + ext))
            sizes.append(f"{ext} {os.path.getsize(p) // 1024} KB")
        st.close()
        return ", ".join(sizes) + f", score {reps[0].analysis['score']}"
    check("reports", reports)
    lines = [f"{'OK ' if ok else 'ERR'}  {name:<18} {info}" for name, ok, info in checks]
    out = os.environ.get("EDT_SELFTEST_OUT")       # Windows-збірка без консолі: stdout = None → пишемо у файл
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    if sys.stdout is not None:
        print("\n".join(lines))
    return 0 if all(ok for _, ok, _ in checks) else 1


def _install_qt_translator(app):
    """Стандартні кнопки Qt (Yes/No/Cancel у QMessageBox, діалоги файлів) — мовою інтерфейсу."""
    from PyQt6.QtCore import QLibraryInfo, QTranslator
    from core import i18n
    tr = QTranslator(app)
    if tr.load(f"qtbase_{i18n.LANG}", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(tr)
        app._qt_translator = tr


def main():
    if "--self-test" in sys.argv:
        sys.exit(self_test())
    install_crash_handlers()
    app = QApplication(sys.argv)
    app.setApplicationName("SSH-SFTP-Manager")     # не змінювати: від цього залежить папка з профілями
    app.setApplicationDisplayName("Embedded Dev Toolkit")
    app.setDesktopFileName("dev-toolkit")          # = packaging/linux/dev-toolkit.desktop (іконка в панелі)
    # Іконку ставимо ДО створення вікна — тоді вона одразу є в панелі задач
    app.setWindowIcon(make_icon())
    _install_qt_translator(app)
    setup_app_theme(app)

    from shell.window import ShellWindow   # імпорт після QApplication (віджети створюються при імпорті налаштувань)
    window = ShellWindow()
    window.setWindowIcon(app.windowIcon())
    fit_to_screen(window)
    window.show()
    if _prev_fatal:
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(1500, lambda: _offer_fatal_report(window))
    sys.exit(app.exec())


def _offer_fatal_report(parent):
    from core import crash_report
    crash_report.acknowledge(CRASH_LOG)
    box = QMessageBox(QMessageBox.Icon.Warning, _T("Минулий запуск"),
                      _T("Минулого разу програма аварійно завершилась. Повідомити розробнику?") + "\n\n" +
                      crash_report.explain(), parent=parent)
    box.setDetailedText(crash_report.sanitize(_prev_fatal[-6000:]))
    b = box.addButton(_T("🐞 Повідомити на GitHub"), QMessageBox.ButtonRole.AcceptRole)
    box.addButton(_T("Не треба"), QMessageBox.ButtonRole.RejectRole)
    box.exec()
    if box.clickedButton() is b:
        report_issue(crash_report.title_for(_prev_fatal), _prev_fatal)


if __name__ == "__main__":
    main()
