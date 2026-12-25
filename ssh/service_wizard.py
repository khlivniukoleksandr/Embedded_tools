"""Майстер створення / редагування systemd-сервісу (+ опційно .timer)."""
from core.i18n import _T, _TF
from core.ui import kind_color
from .menu_icons import plain
import re

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QTabWidget, QWidget, QFormLayout, QLineEdit,
                             QComboBox, QCheckBox, QPlainTextEdit, QLabel, QPushButton, QSpinBox, QMessageBox,
                             QDialogButtonBox)

NAME_RE = re.compile(r"^[A-Za-z0-9:_.@\\-]+$")

TYPES = ["simple", "exec", "forking", "oneshot", "notify", "idle"]
RESTARTS = ["no", "always", "on-failure", "on-abnormal", "on-success", "on-abort", "on-watchdog"]
KILLMODES = ["", "control-group", "process", "mixed", "none"]
STDOUTS = ["", "journal", "inherit", "null", "append:/var/log/", "file:/var/log/"]
PROTECT_SYS = ["", "true", "full", "strict"]
PROTECT_HOME = ["", "true", "read-only", "tmpfs"]

# Шаблони: ключ -> значення полів
TEMPLATES = {
    _T("— порожній —"): {},
    _T("Python-скрипт"): {"Type": "simple", "ExecStart": "/usr/bin/python3 -u /home/pi/app/main.py",
                      "Restart": "always", "RestartSec": "5", "Environment": "PYTHONUNBUFFERED=1",
                      "After": "network.target"},
    "Node.js": {"Type": "simple", "ExecStart": "/usr/bin/node /home/pi/app/index.js", "Restart": "always",
                "RestartSec": "5", "Environment": "NODE_ENV=production", "After": "network.target"},
    _T("Bash-скрипт (одноразовий)"): {"Type": "oneshot", "ExecStart": "/bin/bash /home/pi/script.sh",
                                  "RemainAfterExit": True, "Restart": "no", "After": "network.target"},
    _T("GPIO / апаратний (Raspberry)"): {"Type": "simple", "ExecStart": "/usr/bin/python3 -u /home/pi/gpio.py",
                                     "Restart": "always", "RestartSec": "3",
                                     "SupplementaryGroups": "gpio i2c spi dialout video",
                                     "After": "network.target"},
    _T("Сервіс після мережі (network-online)"): {"Type": "simple", "ExecStart": "/usr/bin/python3 /home/pi/app.py",
                                             "Restart": "on-failure", "RestartSec": "10", "netonline": True},
    _T("Таймер (запуск за розкладом)"): {"Type": "oneshot", "ExecStart": "/bin/bash /home/pi/job.sh",
                                     "Restart": "no", "timer": True, "OnCalendar": "*-*-* 03:00:00",
                                     "Persistent": True},
}

# (section, key) -> порядок для генерації
SERVICE_KEYS = ["Type", "User", "Group", "SupplementaryGroups", "WorkingDirectory", "EnvironmentFile",
                "ExecStartPre", "ExecStart", "ExecStartPost", "ExecReload", "ExecStop", "ExecStopPost",
                "RemainAfterExit", "Restart", "RestartSec", "TimeoutStartSec", "TimeoutStopSec",
                "KillMode", "KillSignal", "Nice", "LimitNOFILE", "MemoryMax", "CPUQuota",
                "StandardOutput", "StandardError", "SyslogIdentifier",
                "NoNewPrivileges", "PrivateTmp", "ProtectSystem", "ProtectHome", "ReadWritePaths"]
UNIT_KEYS = ["Description", "Documentation", "After", "Wants", "Requires", "Before", "Conflicts",
             "StartLimitIntervalSec", "StartLimitBurst"]
INSTALL_KEYS = ["WantedBy", "RequiredBy", "Alias"]
BOOL_KEYS = {"RemainAfterExit", "NoNewPrivileges", "PrivateTmp"}
MULTI_KEYS = {"ExecStartPre", "ExecStartPost", "ExecStop", "ExecStopPost", "ExecReload"}


def esc_env(k, v):
    return f'Environment="{(k + "=" + v).replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}"'


_ENV_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|(\S+)')


def parse_env_line(value):
    """Розбір значення Environment= (кілька токенів, лапки, \\" та \\\\)."""
    out = []
    for q, bare in _ENV_TOKEN.findall(value):
        tok = q if q or not bare else bare
        if q:
            tok = re.sub(r'\\(["\\\\])', r"\1", q)
        if "=" in tok:
            out.append(tok)
    return out


def parse_unit(text):
    """-> {section: [(key, value), ...]}"""
    res, cur = {}, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1]
            res.setdefault(cur, [])
        elif "=" in line and cur is not None:
            k, v = line.split("=", 1)
            res[cur].append((k.strip(), v.strip()))
    return res


class ServiceWizardDialog(QDialog):
    def __init__(self, parent, default_dir="/home/pi", default_user="pi", existing_text=None, name=None):
        super().__init__(parent)
        self.setWindowTitle(_T("Майстер сервісу systemd") if not name else _TF('Редагування {0}', name))
        self.resize(780, 640)
        self._edit = name is not None
        self._manual = False
        self._f = {}
        self._extra = {}
        self._loading = False

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel(_T("Шаблон:")))
        self.tpl = QComboBox()
        self.tpl.addItems(list(TEMPLATES))
        self.tpl.activated.connect(lambda i: self.apply_template(self.tpl.itemText(i)))
        top.addWidget(self.tpl, 1)
        root.addLayout(top)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self._build_basic(default_dir, default_user, name)
        self._build_env()
        self._build_deps()
        self._build_limits()
        self._build_security()
        self._build_timer()
        self._build_extra()
        self._build_preview()

        opts = QHBoxLayout()
        self.cb_reload = QCheckBox("daemon-reload")
        self.cb_reload.setChecked(True)
        self.cb_enable = QCheckBox(_T("enable (автозапуск)"))
        self.cb_start = QCheckBox("start / restart")
        self.cb_verify = QCheckBox("systemd-analyze verify")
        self.cb_verify.setChecked(True)
        for c in (self.cb_reload, self.cb_enable, self.cb_start, self.cb_verify):
            opts.addWidget(c)
        opts.addStretch(1)
        root.addLayout(opts)

        self.err = QLabel("")
        self.err.setStyleSheet(f"color: {kind_color('err')};")
        self.err.setWordWrap(True)
        root.addWidget(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(_T("Зберегти на пристрій") if not self._edit else _T("Застосувати"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(_T("Скасувати"))
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

        if existing_text:
            self.load_text(existing_text)
        if self._edit:
            self.f_name.setReadOnly(True)
            self.tpl.setEnabled(False)
        self.tabs.currentChanged.connect(lambda i: self._refresh_preview() if i == self.tabs.count() - 1 else None)

    # ----------------------------------------------------------------- UI
    def _form(self, title):
        w = QWidget()
        fl = QFormLayout(w)
        fl.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.tabs.addTab(w, title)
        return fl

    def _line(self, fl, label, key, placeholder="", tip=""):
        e = QLineEdit()
        e.setPlaceholderText(placeholder)
        if tip:
            e.setToolTip(tip)
        fl.addRow(label, e)
        self._f[key] = e
        return e

    def _combo(self, fl, label, key, items, editable=False):
        c = QComboBox()
        c.setEditable(editable)
        c.addItems(items)
        fl.addRow(label, c)
        self._f[key] = c
        return c

    def _check(self, fl, label, key):
        c = QCheckBox(label)
        fl.addRow("", c)
        self._f[key] = c
        return c

    def _build_basic(self, default_dir, default_user, name):
        fl = self._form(_T("Основне"))
        self.f_name = QLineEdit(name or "")
        self.f_name.setPlaceholderText(_T("myservice  (без .service)"))
        fl.addRow(_T("Назва *"), self.f_name)
        self._line(fl, _T("Опис"), "Description", _T("Що робить цей сервіс"))
        self._combo(fl, "Type", "Type", TYPES)
        self._line(fl, "ExecStart *", "ExecStart", _T("/usr/bin/python3 /home/pi/app.py  (абсолютний шлях)"))
        self._line(fl, "ExecStartPre", "ExecStartPre", _T("команди перед запуском (кілька — через ;;)"))
        self._line(fl, "ExecStartPost", "ExecStartPost", _T("після запуску"))
        self._line(fl, "ExecReload", "ExecReload", "/bin/kill -HUP $MAINPID")
        self._line(fl, "ExecStop", "ExecStop", _T("власна команда зупинки"))
        self._line(fl, "User", "User", default_user or "")
        self._f["User"].setText(default_user or "")
        self._line(fl, "Group", "Group")
        self._line(fl, "SupplementaryGroups", "SupplementaryGroups", "gpio i2c spi dialout video")
        self._line(fl, "WorkingDirectory", "WorkingDirectory", default_dir or "")
        self._f["WorkingDirectory"].setText(default_dir or "")
        self._check(fl, _T("RemainAfterExit (для oneshot)"), "RemainAfterExit")

    def _build_env(self):
        fl = self._form(_T("Середовище"))
        self.env = QPlainTextEdit()
        self.env.setPlaceholderText(_T("KEY=value\nPYTHONUNBUFFERED=1\n(по одній змінній на рядок)"))
        fl.addRow("Environment", self.env)
        self._line(fl, "EnvironmentFile", "EnvironmentFile", _T("-/etc/default/myservice  ('-' = необовʼязковий)"))

    def _build_deps(self):
        fl = self._form(_T("Залежності"))
        self._line(fl, "After", "After", "network.target")
        self._line(fl, "Wants", "Wants")
        self._line(fl, "Requires", "Requires")
        self._line(fl, "Before", "Before")
        self._line(fl, "Conflicts", "Conflicts")
        self._check(fl, _T("Чекати network-online.target"), "netonline")
        self._line(fl, "WantedBy", "WantedBy", "multi-user.target")
        self._f["WantedBy"].setText("multi-user.target")
        self._line(fl, "Documentation", "Documentation")

    def _build_limits(self):
        fl = self._form(_T("Запуск і ліміти"))
        self._combo(fl, "Restart", "Restart", RESTARTS)
        self._f["Restart"].setCurrentText("always")
        self._line(fl, "RestartSec", "RestartSec", "5")
        self._f["RestartSec"].setText("5")
        self._line(fl, "TimeoutStartSec", "TimeoutStartSec", _T("90s / 0 = без ліміту"))
        self._line(fl, "TimeoutStopSec", "TimeoutStopSec", "90s")
        self._line(fl, "StartLimitIntervalSec", "StartLimitIntervalSec", _T("10 (0 = без ліміту перезапусків)"))
        self._line(fl, "StartLimitBurst", "StartLimitBurst", "5")
        self._combo(fl, "KillMode", "KillMode", KILLMODES)
        self._line(fl, "KillSignal", "KillSignal", "SIGTERM")
        self._line(fl, "Nice", "Nice", "-20 … 19")
        self._line(fl, "LimitNOFILE", "LimitNOFILE", "65535")
        self._line(fl, "MemoryMax", "MemoryMax", "200M")
        self._line(fl, "CPUQuota", "CPUQuota", "50%")

    def _build_security(self):
        fl = self._form(_T("Журнал і безпека"))
        self._combo(fl, "StandardOutput", "StandardOutput", STDOUTS, editable=True)
        self._combo(fl, "StandardError", "StandardError", STDOUTS, editable=True)
        self._line(fl, "SyslogIdentifier", "SyslogIdentifier")
        self._check(fl, "NoNewPrivileges", "NoNewPrivileges")
        self._check(fl, "PrivateTmp", "PrivateTmp")
        self._combo(fl, "ProtectSystem", "ProtectSystem", PROTECT_SYS)
        self._combo(fl, "ProtectHome", "ProtectHome", PROTECT_HOME)
        self._line(fl, "ReadWritePaths", "ReadWritePaths", "/home/pi/data /var/lib/app")

    def _build_timer(self):
        fl = self._form(_T("Таймер"))
        self.cb_timer = QCheckBox(_T("Створити .timer для цього сервісу"))
        fl.addRow("", self.cb_timer)
        self._line(fl, "OnCalendar", "OnCalendar", "*-*-* 03:00:00  /  hourly  /  Mon *-*-* 08:00")
        self._line(fl, "OnBootSec", "OnBootSec", "2min")
        self._line(fl, "OnUnitActiveSec", "OnUnitActiveSec", "15min")
        self._check(fl, "Persistent", "Persistent")

    def _build_extra(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel(_T("Додаткові рядки (Key=Value) — додаються у відповідну секцію як є:")))
        for sec in ("Unit", "Service", "Install"):
            lay.addWidget(QLabel(f"[{sec}]"))
            ed = QPlainTextEdit()
            ed.setMaximumHeight(90)
            lay.addWidget(ed)
            self._extra[sec] = ed
        self.tabs.addTab(w, _T("Інше"))

    def _build_preview(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.cb_manual = QCheckBox(_T("Редагувати текст вручну (поля майстра ігноруються)"))
        self.cb_manual.toggled.connect(self._on_manual)
        lay.addWidget(self.cb_manual)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setStyleSheet("font-family:monospace;")
        lay.addWidget(self.preview, 1)
        self.timer_preview = QPlainTextEdit()
        self.timer_preview.setReadOnly(True)
        self.timer_preview.setMaximumHeight(130)
        self.timer_preview.setStyleSheet("font-family:monospace;")
        lay.addWidget(self.timer_preview)
        self.tabs.addTab(w, plain(_T("👁 Перегляд")))

    def _on_manual(self, on):
        self._manual = on
        self.preview.setReadOnly(not on)
        if not on:
            self._refresh_preview()

    # --------------------------------------------------------------- values
    def _val(self, key):
        w = self._f[key]
        if isinstance(w, QCheckBox):
            return w.isChecked()
        if isinstance(w, QComboBox):
            return w.currentText().strip()
        return w.text().strip()

    def _set(self, key, v):
        w = self._f.get(key)
        if w is None:
            return
        if isinstance(w, QCheckBox):
            w.setChecked(bool(v))
        elif isinstance(w, QComboBox):
            w.setCurrentText(str(v))
        else:
            w.setText(str(v))

    def apply_template(self, name):
        t = TEMPLATES.get(name, {})
        if not t:
            return
        for k, v in t.items():
            if k == "Environment":
                self.env.setPlainText("\n".join(v.split(";;")))
            elif k == "timer":
                self.cb_timer.setChecked(bool(v))
            else:
                self._set(k, v)

    # ------------------------------------------------------------ generate
    def _lines_for(self, keys, extra_key=None):
        L = []
        for k in keys:
            if k in ("WantedBy",):
                pass
            if k not in self._f:
                continue
            v = self._val(k)
            if k in BOOL_KEYS:
                if v:
                    L.append(f"{k}=yes")
                continue
            if not v or (k == "Type" and False):
                continue
            if k in MULTI_KEYS:
                for part in [p.strip() for p in v.split(";;") if p.strip()]:
                    L.append(f"{k}={part}")
            else:
                L.append(f"{k}={v}")
        return L

    def generate(self):
        unit = ["[Unit]"]
        if not self._val("Description"):
            unit.append(f"Description={self.f_name.text().strip() or 'Service'}")
        unit += self._lines_for(["Description", "Documentation"])
        after = self._val("After")
        wants = self._val("Wants")
        if self._val("netonline"):
            if "network-online.target" not in after:
                after = (after + " network-online.target").strip()
            if "network-online.target" not in wants:
                wants = (wants + " network-online.target").strip()
        for k, v in (("After", after), ("Wants", wants)):
            if v:
                unit.append(f"{k}={v}")
        unit += self._lines_for(["Requires", "Before", "Conflicts", "StartLimitIntervalSec", "StartLimitBurst"])
        unit += [l for l in self._extra["Unit"].toPlainText().splitlines() if l.strip()]

        svc = ["", "[Service]"]
        pre = [k for k in SERVICE_KEYS if k in ("Type", "User", "Group", "SupplementaryGroups", "WorkingDirectory")]
        svc += self._lines_for(pre)
        for line in self.env.toPlainText().splitlines():
            line = line.strip()
            if line and "=" in line:
                k, v = line.split("=", 1)
                svc.append(esc_env(k.strip(), v))
        rest = [k for k in SERVICE_KEYS if k not in pre]
        svc += self._lines_for(rest)
        svc += [l for l in self._extra["Service"].toPlainText().splitlines() if l.strip()]

        inst = ["", "[Install]"]
        inst += self._lines_for(["WantedBy"])
        inst += [l for l in self._extra["Install"].toPlainText().splitlines() if l.strip()]
        return "\n".join(unit + svc + inst) + "\n"

    def generate_timer(self):
        if not self.cb_timer.isChecked():
            return ""
        L = ["[Unit]", f"Description=Timer for {self.f_name.text().strip() or 'service'}", "", "[Timer]"]
        L += self._lines_for(["OnCalendar", "OnBootSec", "OnUnitActiveSec"])
        if self._val("Persistent"):
            L.append("Persistent=true")
        L += ["", "[Install]", "WantedBy=timers.target"]
        return "\n".join(L) + "\n"

    def _refresh_preview(self):
        if not self._manual:
            self.preview.setPlainText(self.generate())
        self.timer_preview.setPlainText(self.generate_timer() or _T("(таймер вимкнено)"))

    # ---------------------------------------------------------------- load
    def _loaded_unit_key(self, k):
        return k in self._seen

    def load_text(self, text):
        data = parse_unit(text)
        self._seen = set()
        for k in ("After", "Wants"):
            self._set(k, "")
        for k, v in data.get("Unit", []):
            if k in self._f and not isinstance(self._f[k], QCheckBox):
                cur = self._val(k)
                self._set(k, f"{cur} {v}".strip() if cur and k in ("After", "Wants") and self._loaded_unit_key(k) else v)
                self._seen.add(k)
            else:
                self._extra["Unit"].appendPlainText(f"{k}={v}")
        envs, extra_s, multi = [], [], {}
        for k, v in data.get("Service", []):
            if k == "Environment":
                for tok in parse_env_line(v):
                    envs.append(tok)
            elif k in MULTI_KEYS:
                multi.setdefault(k, []).append(v)
            elif k in self._f and k not in ("netonline",):
                if k in BOOL_KEYS:
                    self._set(k, v.lower() in ("yes", "true", "1", "on"))
                else:
                    self._set(k, v)
            else:
                extra_s.append(f"{k}={v}")
        for k, vals in multi.items():
            self._set(k, " ;; ".join(vals))
        self.env.setPlainText("\n".join(envs))
        self._extra["Service"].setPlainText("\n".join(extra_s))
        extra_i = []
        for k, v in data.get("Install", []):
            if k == "WantedBy":
                self._set(k, v)
            else:
                extra_i.append(f"{k}={v}")
        self._extra["Install"].setPlainText("\n".join(extra_i))
        # те, що не потрапило у відомі секції
        self._orig_text = text

    # ------------------------------------------------------------ validate
    def _validate(self):
        name = self.f_name.text().strip()
        if name.endswith(".service"):
            name = name[:-8]
        if not name or not NAME_RE.match(name) or name.startswith("."):
            return _T("Некоректна назва сервісу (літери, цифри, - _ . @).")
        if self._manual:
            if "ExecStart=" not in self.preview.toPlainText() and "[Service]" in self.preview.toPlainText():
                return _T("У тексті немає ExecStart=.")
            return ""
        ex = self._val("ExecStart")
        if not ex:
            return _T("ExecStart обовʼязковий.")
        first = ex.lstrip("-@:+!").split()[0] if ex.lstrip("-@:+!").split() else ""
        if not first.startswith("/"):
            return _T("ExecStart має починатися з абсолютного шляху (напр. /usr/bin/python3).")
        if self.cb_timer.isChecked() and not (self._val("OnCalendar") or self._val("OnBootSec")
                                              or self._val("OnUnitActiveSec")):
            return _T("Для таймера вкажіть OnCalendar / OnBootSec / OnUnitActiveSec.")
        return ""

    def _accept(self):
        msg = self._validate()
        self.err.setText(msg)
        if msg:
            return
        self.accept()

    def get_result(self):
        name = self.f_name.text().strip()
        if name.endswith(".service"):
            name = name[:-8]
        unit = self.preview.toPlainText() if self._manual else self.generate()
        if not unit.endswith("\n"):
            unit += "\n"
        timer = self.generate_timer()
        return {"name": name, "unit_text": unit, "timer_text": timer, "timer_name": name + ".timer",
                "reload": self.cb_reload.isChecked(), "enable": self.cb_enable.isChecked(),
                "start": self.cb_start.isChecked(), "verify": self.cb_verify.isChecked(),
                "edit": self._edit}
