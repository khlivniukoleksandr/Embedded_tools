"""Спільні налаштування тестів: корінь проєкту в sys.path, окрема тимчасова папка даних, Qt без дисплея."""
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Мова не має залежати від локалі машини (на CI раннери англійські) — за замовчуванням українська.
os.environ.setdefault("EDT_LANG", "uk")
# Без запитів до GitHub і діалогу «Вийшла нова версія» посеред тестів.
os.environ["EDT_NO_UPDATE_CHECK"] = "1"
# Окрема папка даних — ДО збору тестів: тестові модулі імпортують core.* на верхньому рівні, а core.app_settings
# створює settings (і кешує папку даних) під час імпорту. Якщо задати її лише у фікстурі, тести читали б і змінювали
# справжні налаштування користувача (~/.config/ssh-sftp-manager).
# (conftest можуть імпортувати вдруге як tests.conftest — тоді та сама папка)
_TEST_HOME = os.environ.get("EDT_TEST_HOME") or tempfile.mkdtemp(prefix="edt_test_home_")
os.environ["EDT_TEST_HOME"] = os.environ["SSHFM_HOME"] = _TEST_HOME


def _print_excepthook(exc_type, exc, tb):
    """Виняток у Qt-слоті/подієвому обробнику з типовим sys.excepthook PyQt6 перетворює на abort() усього процесу
    (на CI видно лише «Fatal Python error: Aborted»). Друкуємо traceback, щоб було видно винний слот."""
    import traceback
    traceback.print_exception(exc_type, exc, tb)


sys.excepthook = _print_excepthook


@pytest.fixture(scope="session", autouse=True)
def _data_home():
    """Профілі, налаштування й crash.log тестів не змішуються з даними користувача."""
    from core import app_paths
    from core.app_settings import config_path
    assert app_paths.data_dir() == _TEST_HOME, f"тести бачать не тестову папку даних: {app_paths.data_dir()}"
    assert config_path().startswith(_TEST_HOME)
    yield _TEST_HOME


@pytest.fixture(scope="session")
def qapp(_data_home):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from core.styles import setup_app_theme
    setup_app_theme(app)
    yield app
    # Закрити й знищити всі вікна до завершення інтерпретатора: інакше на Windows Python прибирає їх уже після
    # QApplication, і процес падає нативно (0xC0000409) — тест «зелений», а pytest повертає не 0.
    from PyQt6.QtCore import QCoreApplication, QEvent
    for w in app.topLevelWidgets():
        try:
            w.close()
            w.deleteLater()
        except RuntimeError:
            pass
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def pump(seconds):
    from PyQt6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec()
