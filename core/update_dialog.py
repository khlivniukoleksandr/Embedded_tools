"""Діалог «Оновити зараз»: завантаження з прогресом, перевірка SHA-256, встановлення, перезапуск."""
from core.i18n import _T, _TF
import os
import sys
import threading

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout
from qfluentwidgets import PrimaryPushButton, PushButton

from . import self_update as su


class UpdateWorker(QThread):
    progress = pyqtSignal(int, int)
    stage = pyqtSignal(str)
    done = pyqtSignal(str, object)       # 'restart' | 'script' | 'open', команда або шлях
    fail = pyqtSignal(str)

    def __init__(self, kind, asset, assets):
        super().__init__()
        self.kind, self.asset, self.assets = kind, asset, assets
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        try:
            self.stage.emit(_T("Перевірка контрольної суми…"))
            sha = su.expected_sha256(self.asset, self.assets)
            dest = os.path.join(su.updates_dir(), self.asset["name"])
            self.stage.emit(_TF("Завантаження {0}…", self.asset["name"]))
            su.download(self.asset["url"], dest, self.asset.get("size", 0), sha,
                        progress=lambda g, t: self.progress.emit(g, t), stopped=self._stop.is_set)
            self.stage.emit(_T("Файл перевірено (SHA-256) ✓") if sha else _T("Файл завантажено (контрольної суми в "
                                                                            "релізі немає — перевірено розмір)"))
            self.stage.emit(_T("Встановлення…"))
            how, what = su.apply(self.kind, dest, su.target_path(self.kind), args=sys.argv[1:])
            self.done.emit(how, what)
        except su.UpdateError as e:
            self.fail.emit(_T("Скасовано") if str(e) == "cancelled" else str(e))
        except Exception as e:
            self.fail.emit(f"{type(e).__name__}: {e}")


class UpdateDialog(QDialog):
    restart_requested = pyqtSignal(str, object)

    def __init__(self, version, release, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_TF("Оновлення до {0}", version))
        self.setMinimumWidth(520)
        self.kind = su.install_kind()
        self.assets = (release or {}).get("assets") or []
        self.asset = su.pick_asset(self.assets, self.kind)
        self.worker = None
        self._result = None

        lay = QVBoxLayout(self)
        self.lbl = QLabel()
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        lay.addWidget(self.bar)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#7d8590;")
        lay.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch()
        self.btn_go = PrimaryPushButton(_T("⬆ Оновити"))
        self.btn_go.clicked.connect(self.start)
        row.addWidget(self.btn_go)
        self.btn_cancel = PushButton(_T("Скасувати"))
        self.btn_cancel.clicked.connect(self._cancel)
        row.addWidget(self.btn_cancel)
        lay.addLayout(row)

        if not self.asset:
            self.lbl.setText(_TF("Для цього способу встановлення ({0}) у релізі немає файлу — відкрийте сторінку "
                                 "релізу й завантажте вручну.", su.describe(self.kind)))
            self.btn_go.setEnabled(False)
            self.bar.hide()
        else:
            size = self.asset.get("size") or 0
            how = {"macos": _T("Після завантаження відкриється образ .dmg — перетягніть програму в «Програми»."),
                   "deb": _T("Пакет встановиться через apt (потрібен пароль адміністратора)."),
                   "onefile": _T("Файл програми буде замінено на AppImage з релізу."),
                   }.get(self.kind, _T("Після встановлення програма перезапуститься. Налаштування й профілі "
                                       "зберігаються."))
            self.lbl.setText(_TF("Встановлено як: <b>{0}</b><br>Файл: {1} ({2:.1f} МБ)<br>{3}",
                                 su.describe(self.kind), self.asset["name"], size / 1e6, how))

    def start(self):
        self.btn_go.setEnabled(False)
        self.worker = UpdateWorker(self.kind, self.asset, self.assets)
        self.worker.progress.connect(self._progress)
        self.worker.stage.connect(self.status.setText)
        self.worker.done.connect(self._done)
        self.worker.fail.connect(self._fail)
        self.worker.start()

    def _progress(self, got, total):
        if total:
            self.bar.setValue(int(got * 100 / total))
            self.status.setText(_TF("Завантажено {0:.1f} з {1:.1f} МБ", got / 1e6, total / 1e6))

    def _done(self, how, what):
        self.bar.setValue(100)
        self._result = (how, what)
        self.btn_cancel.setText(_T("Пізніше"))
        if how == "open":
            self.status.setText(_T("Образ завантажено — відкриваю…"))
            from PyQt6.QtCore import QUrl
            from PyQt6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(what))
            self.btn_cancel.setText(_T("Закрити"))
            return
        self.status.setText(_T("Оновлення готове. Перезапустити програму зараз?"))
        self.btn_go.setText(_T("🔄 Перезапустити"))
        self.btn_go.setEnabled(True)
        self.btn_go.clicked.disconnect()
        self.btn_go.clicked.connect(lambda: (self.accept(), self.restart_requested.emit(how, what)))

    def _fail(self, msg):
        self.status.setText(_TF("Не вдалося: {0}", msg))
        self.status.setStyleSheet("color:#f87171;")
        self.btn_go.setText(_T("Спробувати ще"))
        self.btn_go.setEnabled(True)

    def _cancel(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(3000)
        self.reject()
