"""Редактор віддалених файлів у стилі GNU nano (палітра Ubuntu-терміналу).

Головне: якщо звичайний запис через SFTP заборонений (наприклад,
/etc/systemd/system/myservice.service), редактор САМ записує файл через sudo.
"""
from core.i18n import _T, _TF
import os
import uuid
import shlex
import posixpath

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont, QTextCursor, QColor, QPalette
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPlainTextEdit, QMessageBox, QInputDialog, QWidget
)

from .terminal_widget import pick_mono_font, ctrl_letter, IS_MAC
from core.app_settings import settings



class _NanoEdit(QPlainTextEdit):
    shortcut = pyqtSignal(str)

    _MAP = {"o": "write", "s": "write", "x": "exit", "w": "search", "k": "cut", "u": "paste", "g": "goto"}

    @staticmethod
    def _ctrl(e):
        # macOS: Cmd = ControlModifier, фізичний Control = MetaModifier — приймаємо обидва
        mods = e.modifiers()
        return bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)) \
            and not (mods & Qt.KeyboardModifier.ShiftModifier)

    def keyPressEvent(self, e):
        if self._ctrl(e):
            letter = ctrl_letter(e)       # працює і з українською розкладкою
            if letter in self._MAP:
                self.shortcut.emit(self._MAP[letter])
                e.accept()
                return
        super().keyPressEvent(e)

    def event(self, e):
        from PyQt6.QtCore import QEvent
        if e.type() == QEvent.Type.ShortcutOverride and self._ctrl(e):
            if ctrl_letter(e) in self._MAP:
                e.accept()
                return True
        return super().event(e)


class NanoEditorDialog(QDialog):
    def __init__(self, parent, sftp_client, remote_path, sudo_runner=None, ssh_client=None):
        super().__init__(parent)
        UBUNTU_BG = settings.get("console_bg")
        UBUNTU_FG = settings.get("console_fg")
        REV_STYLE = f"background:{UBUNTU_FG};color:{UBUNTU_BG};"
        _c = QColor(UBUNTU_BG)
        HANDLE = _c.lighter(170).name() if _c.lightness() < 128 else _c.darker(135).name()
        self.sftp = sftp_client
        self.remote_path = remote_path
        self.sudo_runner = sudo_runner
        self.ssh = ssh_client
        self.sudo_mode = False
        self._clip = ""
        self._last_search = ""
        self.loaded = False
        self.saved = False

        self.setWindowTitle(f"GNU nano — {posixpath.basename(remote_path)}")
        self.resize(980, 660)
        self.setStyleSheet(f"QDialog {{ background:{UBUNTU_BG}; }}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        font = pick_mono_font(11)

        # ---- верхній рядок (reverse video, як у nano)
        head = QWidget()
        head.setStyleSheet(REV_STYLE)
        hl = QHBoxLayout(head)
        hl.setContentsMargins(8, 2, 8, 2)
        self.h_left = QLabel("  GNU nano 7.2")
        self.h_mid = QLabel(remote_path)
        self.h_right = QLabel("")
        for lb in (self.h_left, self.h_mid, self.h_right):
            lb.setFont(font)
            lb.setStyleSheet("background:transparent;")
        self.h_mid.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.h_right.setAlignment(Qt.AlignmentFlag.AlignRight)
        hl.addWidget(self.h_left, 1)
        hl.addWidget(self.h_mid, 3)
        hl.addWidget(self.h_right, 1)
        lay.addWidget(head)

        # ---- редактор
        self.edit = _NanoEdit()
        self.edit.setFont(font)
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.edit.setTabStopDistance(self.edit.fontMetrics().horizontalAdvance(" ") * 8)
        self.edit.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.edit.setStyleSheet(
            f"QPlainTextEdit {{ background:{UBUNTU_BG}; color:{UBUNTU_FG}; padding:4px 8px;"
            f" selection-background-color:{UBUNTU_FG}; selection-color:{UBUNTU_BG}; }}"
            f"QScrollBar:vertical {{ background:{UBUNTU_BG}; width:10px; }}"
            f"QScrollBar::handle:vertical {{ background:{HANDLE}; border-radius:4px; min-height:30px; }}"
            f"QScrollBar::add-line, QScrollBar::sub-line {{ height:0; }}"
            f"QScrollBar:horizontal {{ background:{UBUNTU_BG}; height:10px; }}"
            f"QScrollBar::handle:horizontal {{ background:{HANDLE}; border-radius:4px; }}"
        )
        self.edit.shortcut.connect(self._on_shortcut)
        self.edit.document().modificationChanged.connect(self._update_header)
        self.edit.cursorPositionChanged.connect(self._update_pos)
        lay.addWidget(self.edit, 1)

        # ---- статусний рядок
        self.status = QLabel("")
        self.status.setFont(font)
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setStyleSheet(f"background:{UBUNTU_BG};color:{UBUNTU_FG};padding:2px;")
        lay.addWidget(self.status)

        # ---- нижня панель підказок
        foot = QWidget()
        foot.setStyleSheet(f"background:{UBUNTU_BG};")
        fl = QVBoxLayout(foot)
        fl.setContentsMargins(8, 2, 8, 6)
        fl.setSpacing(2)
        rows = [
            [("^O", "Write Out"), ("^W", "Where Is"), ("^K", "Cut"), ("^G", "Go To Line")],
            [("^X", "Exit"), ("^S", "Save"), ("^U", "Paste"), ("Ctrl+Z", "Undo")],
        ]
        for row in rows:
            rl = QHBoxLayout()
            rl.setSpacing(18)
            for key, name in row:
                lb = QLabel(f'<span style="{REV_STYLE}">&nbsp;{key}&nbsp;</span>&nbsp;{name}')
                lb.setFont(font)
                lb.setStyleSheet(f"color:{UBUNTU_FG};background:transparent;")
                rl.addWidget(lb)
            rl.addStretch()
            fl.addLayout(rl)
        lay.addWidget(foot)

        self._load()
        self._update_header()
        self._update_pos()
        self.edit.setFocus()

    # ------------------------------------------------------------ helpers
    def _say(self, text):
        self.status.setText(f"[ {text} ]")

    def _update_header(self, *_):
        parts = []
        if self.sudo_mode:
            parts.append("sudo")
        if self.edit.document().isModified():
            parts.append("Modified")
        self.h_right.setText("   ".join(parts))

    def _update_pos(self):
        c = self.edit.textCursor()
        self.h_left.setText(f"  GNU nano 7.2   Ln {c.blockNumber() + 1}, Col {c.positionInBlock() + 1}")

    # --------------------------------------------------------------- load
    def _load(self):
        content = None
        try:
            with self.sftp.open(self.remote_path, "r") as f:
                content = f.read().decode("utf-8", errors="replace")
        except FileNotFoundError:
            content = ""
            self._say("New File")
        except Exception as e:
            if self.sudo_runner:
                try:
                    code, out, err = self.sudo_runner(f"cat {shlex.quote(self.remote_path)}")
                    if code == 0:
                        content = out.replace("\r\n", "\n")
                        self.sudo_mode = True
                    else:
                        raise RuntimeError(err or out or str(e))
                except Exception as e2:
                    QMessageBox.critical(self, _T("Помилка читання"), _TF('Не вдалося відкрити файл:\n{0}', e2))
                    QTimerClose(self)
                    return
            else:
                QMessageBox.critical(self, _T("Помилка читання"), _TF('Не вдалося відкрити файл:\n{0}', e))
                QTimerClose(self)
                return
        self.edit.setPlainText(content)
        self.edit.document().setModified(False)
        self.loaded = True
        n = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
        if self.status.text() == "":
            self._say(f"Read {n} lines" + (_T(" (через sudo)") if self.sudo_mode else ""))

    # --------------------------------------------------------------- save
    def _write_direct(self, data: bytes):
        with self.sftp.open(self.remote_path, "w") as f:
            f.write(data)

    def _write_sudo(self, data: bytes):
        if not self.sudo_runner:
            raise PermissionError(_T("Немає прав на запис, а sudo недоступний"))
        tmp = f"/tmp/.sshfm_{uuid.uuid4().hex[:10]}"
        with self.sftp.open(tmp, "w") as f:
            f.write(data)
        try:
            self.sftp.chmod(tmp, 0o600)
        except Exception:
            pass
        try:
            cmd = ("sh -c " + shlex.quote('cat "$1" > "$2"') + " _ "
                   + shlex.quote(tmp) + " " + shlex.quote(self.remote_path))
            code, out, err = self.sudo_runner(cmd)
            if code != 0:
                raise PermissionError(err or out or _TF('sudo повернув код {0}', code))
        finally:
            try:
                self.sftp.remove(tmp)
            except Exception:
                pass
        self.sudo_mode = True

    def save(self) -> bool:
        data = self.edit.toPlainText().encode("utf-8")
        try:
            if self.sudo_mode:
                self._write_sudo(data)
            else:
                try:
                    self._write_direct(data)
                except Exception:
                    self._say(_T("Немає прав на запис — зберігаю через sudo…"))
                    self._write_sudo(data)
        except Exception as e:
            QMessageBox.critical(self, _T("Помилка запису"), _TF('Не вдалося зберегти файл:\n{0}', e))
            self._say("Error writing file")
            return False
        n = data.count(b"\n")
        self.edit.document().setModified(False)
        self.saved = True
        self._say(f"Wrote {n} lines" + (" (sudo)" if self.sudo_mode else ""))
        self._update_header()
        return True

    # ----------------------------------------------------------- shortcuts
    def _on_shortcut(self, name):
        if name == "write":
            self.save()
        elif name == "exit":
            self.try_close()
        elif name == "cut":
            c = self.edit.textCursor()
            c.select(QTextCursor.SelectionType.BlockUnderCursor)
            c.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            c.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            self._clip = c.selectedText()
            c.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor)
            c.removeSelectedText()
            self.edit.setTextCursor(c)
            self._say("Cut 1 line")
        elif name == "paste":
            if self._clip:
                c = self.edit.textCursor()
                c.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                c.insertText(self._clip + "\n")
                self.edit.setTextCursor(c)
        elif name == "search":
            text, ok = QInputDialog.getText(self, "Search", "Search:", text=self._last_search)
            if ok and text:
                self._last_search = text
                if not self.edit.find(text):
                    c = self.edit.textCursor()
                    c.movePosition(QTextCursor.MoveOperation.Start)
                    self.edit.setTextCursor(c)
                    if not self.edit.find(text):
                        self._say(f'"{text}" not found')
        elif name == "goto":
            n, ok = QInputDialog.getInt(self, "Go To Line", "Line number:", 1, 1, 10_000_000)
            if ok:
                blk = self.edit.document().findBlockByNumber(n - 1)
                if blk.isValid():
                    c = self.edit.textCursor()
                    c.setPosition(blk.position())
                    self.edit.setTextCursor(c)

    def try_close(self):
        if self.edit.document().isModified():
            r = QMessageBox.question(
                self, "Save modified buffer?", _T("Зберегти зміни перед виходом?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel)
            if r == QMessageBox.StandardButton.Cancel:
                return
            if r == QMessageBox.StandardButton.Yes and not self.save():
                return
        self.reject()

    def closeEvent(self, e):
        if self.edit.document().isModified():
            r = QMessageBox.question(
                self, "Save modified buffer?", _T("Зберегти зміни перед виходом?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel)
            if r == QMessageBox.StandardButton.Cancel:
                e.ignore()
                return
            if r == QMessageBox.StandardButton.Yes and not self.save():
                e.ignore()
                return
        e.accept()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.try_close()
            return
        super().keyPressEvent(e)


def QTimerClose(dlg):
    from PyQt6.QtCore import QTimer
    QTimer.singleShot(0, dlg.reject)
