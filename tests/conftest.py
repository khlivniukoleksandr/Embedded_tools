"""Спільні налаштування тестів: корінь проєкту в sys.path, окрема тимчасова папка даних, Qt без дисплея."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Мова не має залежати від локалі машини (на CI раннери англійські) — за замовчуванням українська.
os.environ.setdefault("EDT_LANG", "uk")


@pytest.fixture(scope="session", autouse=True)
def _data_home(tmp_path_factory):
    """Профілі, налаштування й crash.log тестів не змішуються з даними користувача."""
    home = tmp_path_factory.mktemp("app_home")
    os.environ["SSHFM_HOME"] = str(home)
    yield home


@pytest.fixture(scope="session")
def qapp(_data_home):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from core.styles import setup_app_theme
    setup_app_theme(app)
    yield app


def pump(seconds):
    from PyQt6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec()
