"""Налаштування зовнішніх сповіщень моніторингу: webhook і email, які події надсилати, перевірка."""
from core.i18n import _T, _TF
import time

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QSpinBox, QVBoxLayout
from qfluentwidgets import ComboBox, LineEdit, PasswordLineEdit, PrimaryPushButton, PushButton, SubtitleLabel

from core.app_settings import settings
from core.ui import Card, kind_color
from .menu_icons import icon_button, plain
from . import notify_out

FORMATS = [("json", _T("JSON (усі поля: device, kind, title, text, time)")), ("text", _T("Slack / Mattermost (поле text)")),
           ("content", _T("Discord (поле content)"))]
TLS = [("starttls", "STARTTLS (587)"), ("ssl", "SSL/TLS (465)"), ("none", _T("без шифрування (25)"))]


class _TestThread(QThread):
    done = pyqtSignal(list)

    def __init__(self, cfg, password):
        super().__init__()
        self.cfg, self.password = cfg, password

    def run(self):
        self.done.emit(notify_out.deliver(self.cfg, "test-device", "alert", _T("Перевірка сповіщень"),
                                          _TF("Тестове повідомлення від Embedded Dev Toolkit ({0})",
                                              time.strftime("%H:%M:%S")), self.password))


class NotifyOutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Сповіщення назовні"))
        self.resize(620, 640)
        self._thread = None
        cfg = notify_out.config()
        v = QVBoxLayout(self)
        v.addWidget(SubtitleLabel(plain(_T("📨 Сповіщення назовні"))))
        hint = QLabel(_T("Події фонового моніторингу можна пересилати у вебхук (Slack, Discord, ntfy, Home Assistant, n8n…) "
                         "або на пошту. Працює, поки запущена програма."))
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {kind_color('dim')};")
        v.addWidget(hint)

        c = Card(_T("Webhook"))
        self.wh_on = QCheckBox(_T("Надсилати HTTP POST"))
        self.wh_on.setChecked(cfg["webhook_on"])
        c.body.addWidget(self.wh_on)
        f = QFormLayout()
        self.wh_url = LineEdit()
        self.wh_url.setPlaceholderText("https://ntfy.sh/my-devices  ·  https://hooks.slack.com/…")
        self.wh_url.setText(cfg["webhook_url"])
        f.addRow(_T("Адреса"), self.wh_url)
        self.wh_fmt = ComboBox()
        for k, t in FORMATS:
            self.wh_fmt.addItem(t, userData=k)
        self.wh_fmt.setCurrentIndex(max(0, [k for k, _ in FORMATS].index(cfg["webhook_format"])
                                        if cfg["webhook_format"] in dict(FORMATS) else 0))
        f.addRow(_T("Формат"), self.wh_fmt)
        c.body.addLayout(f)
        v.addWidget(c)

        c = Card(_T("Email (SMTP)"))
        self.em_on = QCheckBox(_T("Надсилати листи"))
        self.em_on.setChecked(cfg["email_on"])
        c.body.addWidget(self.em_on)
        f = QFormLayout()
        r = QHBoxLayout()
        self.host = LineEdit()
        self.host.setPlaceholderText("smtp.gmail.com")
        self.host.setText(cfg["smtp_host"])
        r.addWidget(self.host, 1)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(cfg["smtp_port"])
        r.addWidget(self.port)
        f.addRow(_T("Сервер"), r)
        self.tls = ComboBox()
        for k, t in TLS:
            self.tls.addItem(t, userData=k)
        self.tls.setCurrentIndex(max(0, [k for k, _ in TLS].index(cfg["smtp_tls"]) if cfg["smtp_tls"] in dict(TLS) else 0))
        self.tls.currentIndexChanged.connect(self._tls_port)
        f.addRow(_T("Шифрування"), self.tls)
        self.user = LineEdit()
        self.user.setText(cfg["smtp_user"])
        self.user.setPlaceholderText(_T("логін (порожньо — без входу)"))
        f.addRow(_T("Користувач"), self.user)
        self.pw = PasswordLineEdit()
        self.pw.setPlaceholderText(_T("зберігається в системному сховищі паролів"))
        f.addRow(_T("Пароль"), self.pw)
        self.frm = LineEdit()
        self.frm.setText(cfg["smtp_from"])
        self.frm.setPlaceholderText(_T("від кого (порожньо — як користувач)"))
        f.addRow(_T("Від"), self.frm)
        self.to = LineEdit()
        self.to.setText(cfg["smtp_to"])
        self.to.setPlaceholderText(_T("кому, через кому"))
        f.addRow(_T("Кому"), self.to)
        c.body.addLayout(f)
        v.addWidget(c)

        c = Card(_T("Які події надсилати"))
        r = QHBoxLayout()
        self.kinds = {}
        for k, t in notify_out.KINDS:
            cb = QCheckBox(t)
            cb.setChecked(k in cfg["kinds"])
            self.kinds[k] = cb
            r.addWidget(cb)
        r.addStretch(1)
        c.body.addLayout(r)
        v.addWidget(c)

        self.result = QLabel("")
        self.result.setWordWrap(True)
        lr = notify_out.last_result
        if lr["ts"]:
            self.result.setText(_TF("Остання спроба {0}: {1}", time.strftime("%H:%M:%S", time.localtime(lr["ts"])),
                                    lr["text"]))
        v.addWidget(self.result)
        v.addStretch(1)
        r = QHBoxLayout()
        self.b_test = icon_button(_T("📨 Надіслати тест"))
        self.b_test.clicked.connect(self._test)
        r.addWidget(self.b_test)
        r.addStretch(1)
        b = PushButton(_T("Скасувати"))
        b.clicked.connect(self.reject)
        r.addWidget(b)
        b = icon_button(_T("💾 Зберегти"), PrimaryPushButton)
        b.clicked.connect(self._save)
        r.addWidget(b)
        v.addLayout(r)

    def _tls_port(self, *_):
        self.port.setValue({"starttls": 587, "ssl": 465, "none": 25}[self.tls.currentData()])

    def current(self):
        return {"webhook_on": self.wh_on.isChecked(), "webhook_url": self.wh_url.text().strip(),
                "webhook_format": self.wh_fmt.currentData(), "email_on": self.em_on.isChecked(),
                "smtp_host": self.host.text().strip(), "smtp_port": self.port.value(), "smtp_tls": self.tls.currentData(),
                "smtp_user": self.user.text().strip(), "smtp_from": self.frm.text().strip(), "smtp_to": self.to.text().strip(),
                "kinds": [k for k, cb in self.kinds.items() if cb.isChecked()]}

    def _password(self):
        return self.pw.text() if self.pw.text() else notify_out._password()

    def _test(self):
        cfg = self.current()
        if not ((cfg["webhook_on"] and cfg["webhook_url"]) or cfg["email_on"]):
            self.result.setText(_T("Увімкніть webhook або email."))
            return
        self.b_test.setEnabled(False)
        self.result.setText(_T("Надсилаю…"))
        self._thread = _TestThread(cfg, self._password())
        self._thread.done.connect(self._tested)
        self._thread.start()

    def _tested(self, res):
        self.b_test.setEnabled(True)
        self.result.setText("<br>".join(
            f"<span style='color:{kind_color('ok' if ok else 'err')}'>{'✓' if ok else '✗'} {ch}: {t}</span>"
            for ch, ok, t in res))

    def _save(self):
        cfg = self.current()
        settings.put(notify_webhook_on=cfg["webhook_on"], notify_webhook_url=cfg["webhook_url"],
                     notify_webhook_format=cfg["webhook_format"], notify_email_on=cfg["email_on"],
                     notify_smtp_host=cfg["smtp_host"], notify_smtp_port=cfg["smtp_port"], notify_smtp_tls=cfg["smtp_tls"],
                     notify_smtp_user=cfg["smtp_user"], notify_smtp_from=cfg["smtp_from"], notify_smtp_to=cfg["smtp_to"],
                     notify_out_kinds=cfg["kinds"])
        if self.pw.text():
            from . import secrets_store
            if not secrets_store.set_password(notify_out.SECRET, self.pw.text()):
                self.result.setText(plain(_T("⚠ Системне сховище паролів недоступне — пароль SMTP не збережено.")))
                return
        self.accept()

    def done(self, r):
        if self._thread and self._thread.isRunning():
            self._thread.wait(20000)
        super().done(r)
