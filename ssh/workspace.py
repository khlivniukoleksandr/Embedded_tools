import os
import posixpath
import shlex
import time
from datetime import datetime
from functools import partial

from PyQt6 import sip
from PyQt6.QtCore import QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QColor,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    ComboBox,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    RoundMenu,
    StrongBodyLabel,
    SubtitleLabel,
    TextEdit,
    TransparentDropDownPushButton,
    TransparentDropDownToolButton,
    TransparentPushButton,
    TransparentToolButton,
    VerticalSeparator,
)
from qfluentwidgets import FluentIcon as FIF

from core.app_paths import data_file
from core.app_settings import settings
from core.i18n import _T, _TF
from core.notifier import Notifier
from core.styles import TERMINAL_STYLE, apply_theme, terminal_style
from core.theme import FONT_PX, SPACE, color
from core.ui import (
    KIND_COLORS_DARK,
    KIND_COLORS_LIGHT,
    Card,
    EmptyState,
    StatusBadge,
    set_font_px,
    set_secondary,
    theme_changed,
)

from . import ansi_console as ansi_mod
from . import profiles_io, secrets_store
from .ansi_console import AnsiConsole
from .command_bar import CommandBar
from .dialogs import (
    ConnectionStatusDialog,
    ScriptExecutionDialog,
    SudoPasswordDialog,
)
from .docker_panel import DockerPanel
from .file_tools import ChmodDialog, FileSearchDialog
from .gpio_panel import GpioPanel
from .group_status import GroupStatusPanel
from .menu_icons import menu_action, plain
from .metrics_panel import MetricsPanel
from .metrics_store import MetricsStore
from .nano_editor import NanoEditorDialog
from .profile_editor import ProfileEditorDialog
from .profile_sidebar import ProfileSidebar
from .quick_switcher import Entry, QuickSwitcher
from .remote_ops import FsWorker
from .remote_tree import RemoteTreeWidget
from .netctl.models import scrub
from .netctl.runner import build_payload, sudo_wrap
from .service_manager import CmdThread, ServiceManagerPanel
from .system_logs import stream_secrets
from .term_rules_view import TermRulesBar
from .terminal_widget import TerminalView
from .threads import (
    ConnectionMonitorThread,
    ConnectionThread,
    RemoteMoveThread,
    ScriptRunnerThread,
    TerminalSessionThread,
    TransferThread,
)


def _resolve_sessions_file():
    return data_file("ssh_sessions.json")


SESSIONS_FILE = _resolve_sessions_file()
DEFAULT_GROUPS = []
NO_GROUP_LABEL = _T("Без групи")


class _FileItem(QTreeWidgetItem):
    """Рядок дерева файлів: «..» завжди першим, папки перед файлами, розмір сортується як число."""

    def _rank(self):
        name = self.data(1, Qt.ItemDataRole.UserRole)
        if name == "..":
            return -1
        return 0 if self.data(0, Qt.ItemDataRole.UserRole) == "DIR" else 1

    def __lt__(self, other):
        tree = self.treeWidget()
        col = tree.sortColumn() if tree is not None else 0
        if col == 0:
            mine = (
                self._rank(),
                (self.data(1, Qt.ItemDataRole.UserRole) or "").lower(),
            )
            theirs = (
                other._rank(),
                (other.data(1, Qt.ItemDataRole.UserRole) or "").lower(),
            )
            return mine < theirs
        if col == 1:
            return (self.data(2, Qt.ItemDataRole.UserRole) or 0) < (
                other.data(2, Qt.ItemDataRole.UserRole) or 0
            )
        return super().__lt__(other)


class SSHFileManager(QMainWindow):
    title_changed = pyqtSignal(str, str)  # текст вкладки, стан: idle|online|lost
    sessions_changed = pyqtSignal()
    profile_used = pyqtSignal(str)
    show_metrics_requested = pyqtSignal(str)
    serial_requested = pyqtSignal(
        str
    )  # Serial-порти цієї плати → Serial-монітор (режим SSH)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("SSH & SFTP manager")
        self.resize(1340, 900)

        self.ssh_client = None
        self.sftp_client = None
        self.current_remote_dir = "/"
        self.initial_home_dir = "/"
        self.sessions = {}
        self.connected_user = None
        self.terminal_thread = None
        self.connection_monitor = None
        self.reconnect_timer = None
        self.reconnect_in_progress = False
        self.connection_credentials = None
        self._closed = False
        self.transfer_threads = []
        self._connection_loss_handled = False
        self.ansi_console = None
        self._terminal_cwd = None
        self._terminal_busy = False
        self._tab_title = _T("Нове підключення")
        self._sudo_pw_cache = None
        self._conn_profile_name = ""
        self._conn_profile = None
        self._post_cmd_pending = False
        self._fs = None
        self._fs_cbs = {}
        self._fs_token = 0
        self._list_gen = 0
        self._list_path = None
        self._dir_cache = {}
        self._sudo_threads = []

        self.init_ui()
        self.load_sessions_from_file()
        self._update_badge()
        self.apply_settings()

    def init_ui(self):
        main_widget = QWidget()
        self.setCentralWidget(main_widget)
        layout = QVBoxLayout(main_widget)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        layout.addWidget(self._build_connection_panel())
        layout.addWidget(self._build_active_connection_panel())

        main_splitter = QSplitter(Qt.Orientation.Vertical)
        self.main_splitter = main_splitter
        self._splitter_sizes = {}
        main_splitter.addWidget(self._build_tabs_section())
        main_splitter.addWidget(self._build_terminal_section())
        main_splitter.setSizes([420, 340])
        self.tab_widget.currentChanged.connect(self._on_main_tab_changed)
        self._last_main_tab = 0

        layout.addWidget(main_splitter)

    SYSTEM_EXACT_PATHS = {
        "/",
        "",
        ".",
        "..",
        "/bin",
        "/usr",
        "/etc",
        "/lib",
        "/lib64",
        "/sbin",
        "/boot",
        "/sys",
        "/proc",
        "/var",
        "/opt",
        "/dev",
        "/run",
        "/mnt",
        "/media",
        "/srv",
        "/snap",
        "/lost+found",
        "/home",
    }
    SYSTEM_PATH_PREFIXES = (
        "/bin/",
        "/usr/",
        "/etc/",
        "/lib/",
        "/lib64/",
        "/sbin/",
        "/boot/",
        "/sys/",
        "/proc/",
        "/var/",
        "/opt/",
        "/dev/",
        "/run/",
        "/mnt/",
        "/media/",
        "/srv/",
        "/snap/",
        "/lost+found/",
    )

    def validate_path_safety(self, path: str) -> bool:
        if not path:
            return False

        norm_path = posixpath.normpath(path.replace("\\", "/"))

        # Каталог юнітів systemd — свідомо дозволений для створення/редагування сервісів.
        if norm_path.startswith("/etc/systemd/system/"):
            return True

        if norm_path in self.SYSTEM_EXACT_PATHS:
            return False

        if any(norm_path.startswith(prefix) for prefix in self.SYSTEM_PATH_PREFIXES):
            return False

        return True

    def remote_join(self, *parts: str) -> str:
        return posixpath.normpath(
            posixpath.join(*(p.replace("\\", "/") for p in parts))
        )

    def _guard_remote_path(
        self, path: str, action_desc: str = _T("виконати операцію")
    ) -> bool:
        if not self.validate_path_safety(path):
            QMessageBox.critical(
                self,
                _T("Помилка безпеки"),
                _TF(
                    "Неможливо {0} — шлях є системним або небезпечним:\n{1}",
                    action_desc,
                    path,
                ),
            )
            self.log(
                _TF(
                    "[БЕЗПЕКА] Заблоковано спробу {0} за шляхом: {1}", action_desc, path
                )
            )
            return False
        return True

    @staticmethod
    def _field(caption, widget_or_layout):
        """Поле з маленьким підписом зверху — охайна сітка форми."""
        box = QVBoxLayout()
        box.setSpacing(SPACE["xs"])
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(set_secondary(CaptionLabel(caption)))
        if isinstance(widget_or_layout, QWidget):
            box.addWidget(widget_or_layout)
        else:
            box.addLayout(widget_or_layout)
        return box

    @staticmethod
    def _section_title(text):
        return set_font_px(
            StrongBodyLabel(text), FONT_PX["subtitle"], QFont.Weight.DemiBold
        )

    def _build_connection_panel(self) -> Card:
        self.conn_panel = Card()
        root = QHBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SPACE["xl"])
        self.conn_panel.body.addLayout(root)

        # ===================== ЛІВА КОЛОНКА: ПРОФІЛІ =====================
        left = QVBoxLayout()
        left.setSpacing(10)
        left.addWidget(self._section_title(_T("ПРОФІЛІ")))

        self.session_search_input = LineEdit()
        self.session_search_input.setPlaceholderText(_T("Назва, host або група…"))
        self.session_search_input.setClearButtonEnabled(True)
        self.session_search_input.textChanged.connect(self.update_session_combo)

        self.group_filter_combo = ComboBox()
        self.group_filter_combo.currentIndexChanged.connect(self.update_session_combo)

        r1 = QHBoxLayout()
        r1.setSpacing(10)
        r1.addLayout(self._field(_T("🔎 Пошук"), self.session_search_input), 3)
        r1.addLayout(self._field(_T("Фільтр за групою"), self.group_filter_combo), 2)
        left.addLayout(r1)

        self.session_combo = ComboBox()
        self.session_combo.currentIndexChanged.connect(self.on_session_selected)
        self.btn_del_session = PushButton(_T("🗑️ Видалити"))
        self.btn_del_session.clicked.connect(self.delete_current_session)
        r2 = QHBoxLayout()
        r2.setSpacing(10)
        r2.addLayout(self._field(_T("Збережений профіль"), self.session_combo), 1)
        r2_btn = QVBoxLayout()
        r2_btn.addStretch()
        r2_btn.addWidget(self.btn_del_session)
        r2.addLayout(r2_btn)
        left.addLayout(r2)

        self.session_name_input = LineEdit()
        self.session_name_input.setPlaceholderText(_T("Напр. Raspberry Pi #1"))
        self.session_group_combo = ComboBox()
        self.session_group_combo.setMinimumWidth(130)
        self.btn_new_group = PushButton("➕")
        self.btn_new_group.setFixedWidth(36)
        self.btn_new_group.setToolTip(
            _T("Створити нову групу профілів (напр. boxes, control)")
        )
        self.btn_new_group.clicked.connect(self.create_new_group)
        self.btn_save_session = PushButton(_T("💾 Зберегти"))
        self.btn_save_session.clicked.connect(self.save_current_session)

        grp_row = QHBoxLayout()
        grp_row.setSpacing(6)
        grp_row.addWidget(self.session_group_combo, 1)
        grp_row.addWidget(self.btn_new_group)
        r3 = QHBoxLayout()
        r3.setSpacing(10)
        r3.addLayout(self._field(_T("Зберегти як"), self.session_name_input), 3)
        r3.addLayout(self._field(_T("Група профілю"), grp_row), 2)
        r3_btn = QVBoxLayout()
        r3_btn.addStretch()
        r3_btn.addWidget(self.btn_save_session)
        r3.addLayout(r3_btn)
        left.addLayout(r3)

        # ===================== ПІДКЛЮЧЕННЯ =====================
        right = QVBoxLayout()
        right.setSpacing(SPACE["md"])
        head = QHBoxLayout()
        head.setSpacing(SPACE["md"])
        head.addWidget(self._section_title(_T("Підключення")))
        self.profile_badge = StatusBadge("", "neutral")
        head.addWidget(self.profile_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        self.btn_edit_profile = TransparentPushButton(FIF.EDIT, _T("Профіль…"))
        self.btn_edit_profile.setToolTip(
            _T("Редагувати профіль (група, теги, колір, jump-хост, стартова папка…)")
        )
        self.btn_edit_profile.clicked.connect(self.edit_current_profile)
        self.btn_save_profile = TransparentPushButton(
            FIF.SAVE, _T("Зберегти як профіль…")
        )
        self.btn_save_profile.clicked.connect(self.save_as_profile)
        head.addWidget(self.btn_edit_profile)
        head.addWidget(self.btn_save_profile)
        right.addLayout(head)

        self.host_input = LineEdit()
        self.host_input.setPlaceholderText("192.168.1.100")
        self.port_input = LineEdit()
        self.port_input.setText("22")
        self.port_input.setFixedWidth(80)
        self.user_input = LineEdit()
        self.user_input.setPlaceholderText("root")

        c_row = QHBoxLayout()
        c_row.setSpacing(SPACE["md"])
        c_row.addLayout(self._field("Host / IP", self.host_input), 3)
        c_row.addLayout(self._field(_T("Порт"), self.port_input))
        c_row.addLayout(self._field(_T("Користувач"), self.user_input), 2)
        right.addLayout(c_row)

        self.auth_bg = QButtonGroup(self)
        self.radio_pass = RadioButton(_T("Пароль"))
        self.radio_key = RadioButton(_T("SSH-ключ"))
        self.radio_pass.setChecked(True)
        self.auth_bg.addButton(self.radio_pass)
        self.auth_bg.addButton(self.radio_key)
        self.radio_pass.toggled.connect(self.toggle_auth_mode)
        radios = QHBoxLayout()
        radios.setContentsMargins(0, 0, 0, 0)
        radios.setSpacing(SPACE["lg"])
        radios.addWidget(self.radio_pass)
        radios.addWidget(self.radio_key)
        radios_box = QWidget()
        radios_box.setLayout(radios)
        radios_box.setFixedHeight(33)

        self.pass_input = PasswordLineEdit()
        self.pass_input.setPlaceholderText(_T("Пароль"))
        self.key_path_input = LineEdit()
        self.key_path_input.setPlaceholderText(_T("Шлях до ключа…"))
        self.key_path_input.hide()
        self.btn_browse_key = TransparentToolButton(FIF.FOLDER)
        self.btn_browse_key.setToolTip(_T("Вибрати файл ключа…"))
        self.btn_browse_key.clicked.connect(self.browse_key_file)
        self.btn_browse_key.hide()
        secret = QHBoxLayout()
        secret.setSpacing(SPACE["xs"])
        secret.addWidget(self.pass_input, 1)
        secret.addWidget(self.key_path_input, 1)
        secret.addWidget(self.btn_browse_key)

        self.btn_connect = PrimaryPushButton(FIF.LINK, _T("Підключитись"))
        self.btn_connect.setMinimumWidth(150)
        self.btn_connect.clicked.connect(self.connect_ssh)
        connect_box = QVBoxLayout()
        connect_box.setSpacing(SPACE["xs"])
        connect_box.addStretch(1)
        connect_box.addWidget(self.btn_connect)

        a_row = QHBoxLayout()
        a_row.setSpacing(SPACE["md"])
        a_row.addLayout(self._field(_T("Авторизація"), radios_box))
        a_row.addLayout(self._field(_T("Пароль / ключ"), secret), 1)
        a_row.addLayout(connect_box)
        right.addLayout(a_row)

        # Старі елементи керування профілями (список/пошук/збереження) замінила бічна панель.
        # Лишаємо їх у прихованому контейнері, щоб не ламати наявний код.
        legacy = QWidget(self.conn_panel)
        legacy.setLayout(left)
        legacy.hide()
        root.addLayout(right, 1)

        self._refresh_group_combos()

        return self.conn_panel

    # ------------------------------ ГРУПИ ПРОФІЛІВ ------------------------------
    def _known_groups(self):
        """Список усіх відомих груп: попередньо задані + ті, що вже використані
        у збережених профілях, відсортовані та без дублікатів."""
        used = {
            s.get("group", "").strip()
            for s in self.sessions.values()
            if s.get("group", "").strip()
        }
        all_groups = sorted(set(DEFAULT_GROUPS) | used, key=str.lower)
        return all_groups

    def _refresh_group_combos(self):
        groups = self._known_groups()

        current_filter = (
            self.group_filter_combo.currentText()
            if self.group_filter_combo.count()
            else _T("Усі групи")
        )
        self.group_filter_combo.blockSignals(True)
        self.group_filter_combo.clear()
        self.group_filter_combo.addItem(_T("Усі групи"))
        self.group_filter_combo.addItems(groups)
        idx = self.group_filter_combo.findText(current_filter)
        self.group_filter_combo.setCurrentIndex(max(idx, 0))
        self.group_filter_combo.blockSignals(False)

        current_save_group = (
            self.session_group_combo.currentText()
            if self.session_group_combo.count()
            else NO_GROUP_LABEL
        )
        self.session_group_combo.blockSignals(True)
        self.session_group_combo.clear()
        self.session_group_combo.addItem(NO_GROUP_LABEL)
        self.session_group_combo.addItems(groups)
        idx2 = self.session_group_combo.findText(current_save_group)
        self.session_group_combo.setCurrentIndex(max(idx2, 0))
        self.session_group_combo.blockSignals(False)

    def create_new_group(self):
        name, ok = QInputDialog.getText(
            self,
            _T("Нова група профілів"),
            _T("Назва групи (напр. lab, drones, servers):"),
        )
        name = (name or "").strip()
        if not ok or not name:
            return

        self._refresh_group_combos()
        idx = self.session_group_combo.findText(name)
        if idx < 0:
            self.session_group_combo.addItem(name)
            idx = self.session_group_combo.count() - 1
        self.session_group_combo.setCurrentIndex(idx)
        self.log(_TF("[СИСТЕМА] Створено групу профілів: {0}", name))

    def _build_active_connection_panel(self) -> Card:
        self.active_conn_panel = Card()
        self.active_conn_panel.body.setContentsMargins(
            SPACE["lg"], SPACE["sm"], SPACE["sm"], SPACE["sm"]
        )
        active_layout = QHBoxLayout()
        active_layout.setSpacing(SPACE["md"])
        self.active_conn_panel.body.addLayout(active_layout)

        self.connection_state_label = StatusBadge(_T("Онлайн"), "success")
        self.active_info_label = StrongBodyLabel("—")
        self.active_info_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )

        self.connection_loader = QProgressBar()
        self.connection_loader.setRange(0, 0)
        self.connection_loader.setTextVisible(False)
        self.connection_loader.setFixedWidth(90)
        self.connection_loader.setFixedHeight(4)
        self.connection_loader.hide()

        self.ping_label = StatusBadge("Ping —", "neutral", dot=False)
        self.ping_label.setToolTip(_T("Затримка до пристрою"))

        self.btn_disconnect = PushButton(FIF.POWER_BUTTON, _T("Відключитись"))
        self.btn_disconnect.clicked.connect(self.disconnect_ssh)

        active_layout.addWidget(
            self.connection_state_label, 0, Qt.AlignmentFlag.AlignVCenter
        )
        active_layout.addWidget(self.active_info_label, 1)
        active_layout.addWidget(
            self.connection_loader, 0, Qt.AlignmentFlag.AlignVCenter
        )
        active_layout.addWidget(self.ping_label, 0, Qt.AlignmentFlag.AlignVCenter)
        active_layout.addWidget(self.btn_disconnect)

        self.active_conn_panel.hide()
        return self.active_conn_panel

    def _set_link_state(self, state):
        """Бейдж стану з'єднання: online | unstable (зв'язок не відповідає) | lost (обрив, перепідключення)."""
        if state == "online":
            self.connection_state_label.set(_T("Онлайн"), "success")
            self.connection_loader.hide()
            return
        text = (
            _T("Зв'язок не відповідає…")
            if state == "unstable"
            else _T("Зв'язок втрачено — перепідключення…")
        )
        self.connection_state_label.set(text, "warning")
        self.connection_loader.show()

    # ------------------ ВКЛАДКИ (Робоча директорія / Сервіси) ------------------
    # іконки вкладок нижньої частини (порядок = індекси вкладок; command_palette відкриває Docker за індексом 3)
    TAB_ICONS = (
        FIF.FOLDER,
        FIF.SETTING,
        FIF.DEVELOPER_TOOLS,
        FIF.APPLICATION,
        FIF.WIFI,
        FIF.SPEED_HIGH,
    )

    def _build_tabs_section(self) -> QWidget:
        self.tab_widget = QTabWidget()
        self.tab_widget.setDocumentMode(True)

        self.work_dir_widget = self._build_files_section()
        self.tab_widget.addTab(self.work_dir_widget, _T("Робоча директорія"))

        self.services_widget = self._build_services_section()
        self.tab_widget.addTab(self._scroll_wrap(self.services_widget), _T("Сервіси"))

        self.gpio_panel = GpioPanel(self)
        self.tab_widget.addTab(self._scroll_wrap(self.gpio_panel), "GPIO")

        self.docker_panel = DockerPanel(self)
        self.tab_widget.addTab(self._scroll_wrap(self.docker_panel), "Docker")

        from .network_panel import NetworkPanel

        self.network_panel = NetworkPanel(self)
        self.tab_widget.addTab(
            self._scroll_wrap(self.network_panel), _T("Мережа і Bluetooth")
        )

        from .system_panel import SystemPanel

        self.system_panel = SystemPanel(self)
        self.tab_widget.addTab(self._scroll_wrap(self.system_panel), _T("Система"))

        return self.tab_widget

    def _apply_icons(self):
        """Fluent-іконки вкладок і дерева в кольорі поточної теми (викликається при старті та зміні теми)."""
        for i, icon in enumerate(self.TAB_ICONS):
            self.tab_widget.setTabIcon(i, icon.icon())
        self.term_tabs.setTabIcon(0, FIF.COMMAND_PROMPT.icon())
        self.term_tabs.setTabIcon(1, FIF.HISTORY.icon())
        cached = self._dir_cache.get(self.current_remote_dir)
        if cached and self._fs is not None:
            self._render_listing(self.current_remote_dir, cached[1])

    @staticmethod
    def _scroll_wrap(widget) -> QScrollArea:
        """Загортає вкладку в прокрутку: її мінімальний розмір більше не розтягує вікно
        за межі екрана (на низьких/масштабованих дисплеях з'являється скрол)."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(widget)
        return area

    def open_gpio_tab(self):
        self.tab_widget.setCurrentIndex(2)

    def _build_services_section(self) -> QWidget:
        self.service_panel = ServiceManagerPanel(self)
        self.service_panel.failed_count.connect(self._on_failed_services)
        return self.service_panel

    def _on_main_tab_changed(self, idx):
        """На вкладці «Сервіси» віддаємо більшу частину висоти логам; у «Файлах» — повертаємо
        попередній розподіл між файлами й терміналом (кожна вкладка пам'ятає свій)."""
        try:
            sizes = self.main_splitter.sizes()
            total = sum(sizes)
            self._splitter_sizes[self._last_main_tab] = sizes
            saved = self._splitter_sizes.get(idx)
            if saved is None:
                saved = (
                    [int(total * 0.80), int(total * 0.20)]
                    if idx in (1, 2, 3, 4, 5)
                    else [int(total * 0.55), int(total * 0.45)]
                )
            self.main_splitter.setSizes(saved)
            self._last_main_tab = idx
        except Exception:
            pass

    def _on_failed_services(self, n):
        try:
            self.tab_widget.setTabText(1, _T("Сервіси") + (f"  ({n})" if n else ""))
        except Exception:
            pass

    def go_to_working_dir(self):
        """Повертає файловий менеджер до початкової робочої директорії"""
        if not self.sftp_client:
            QMessageBox.warning(
                self, _T("Увага"), _T("Спочатку підключіться до сервера!")
            )
            return
        self.load_remote_files(self.initial_home_dir)
        self.tab_widget.setCurrentIndex(0)

    def go_to_services_dir(self):
        """Переходить до папки системних сервісів"""
        if not self.sftp_client:
            QMessageBox.warning(
                self, _T("Увага"), _T("Спочатку підключіться до сервера!")
            )
            return
        self.load_remote_files("/etc/systemd/system")
        self.tab_widget.setCurrentIndex(0)

    @staticmethod
    def _tool(icon, tip, slot):
        """Прозора кнопка-іконка панелі інструментів із підказкою."""
        b = TransparentToolButton(icon)
        b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    @staticmethod
    def _menu_action(menu, icon, text, slot, tip=""):
        a = Action(icon, text, menu)
        if tip:
            a.setToolTip(tip)
        a.triggered.connect(slot)
        menu.addAction(a)
        return a

    def _build_files_section(self) -> QWidget:
        """Вкладка «Робоча директорія»: рядок шляху, панель дій над деревом файлів, порожній стан без з'єднання."""
        files_widget = QWidget()
        files_layout = QVBoxLayout(files_widget)
        files_layout.setContentsMargins(0, SPACE["sm"], 0, 0)
        files_layout.setSpacing(SPACE["sm"])

        # --- рядок шляху: навігація + поле переходу ---
        path_layout = QHBoxLayout()
        path_layout.setSpacing(SPACE["xs"])
        # повний шлях показує поле переходу; мітка лишилась для підказки/сумісності, але не займає місця
        self.path_label = SubtitleLabel("/")
        self.path_label.hide()

        self.btn_path_up = self._tool(
            FIF.UP,
            _T("На рівень вище"),
            lambda: self.load_remote_files(
                posixpath.dirname(self.current_remote_dir.rstrip("/")) or "/",
                sync_terminal=True,
            ),
        )
        self.btn_path_home = self._tool(
            FIF.HOME, _T("Домашня (стартова) папка"), self.go_to_working_dir
        )
        self.btn_path_services = self._tool(
            FIF.SETTING,
            _T("Папка сервісів /etc/systemd/system"),
            self.go_to_services_dir,
        )
        self.path_edit = LineEdit()
        self.path_edit.setPlaceholderText(_T("Перейти до шляху… (Enter)"))
        self.path_edit.setClearButtonEnabled(True)
        self.path_edit.setMinimumWidth(140)
        self.path_edit.returnPressed.connect(
            lambda: self.load_remote_files(
                self.path_edit.text().strip() or "/", sync_terminal=True
            )
        )
        self.btn_refresh = self._tool(
            FIF.SYNC,
            _T("Перечитати вміст папки"),
            lambda: self.load_remote_files(self.current_remote_dir),
        )
        for w in (self.btn_path_up, self.btn_path_home, self.btn_path_services):
            path_layout.addWidget(w)
        path_layout.addWidget(self.path_edit, 1)
        path_layout.addWidget(self.btn_refresh)
        files_layout.addLayout(path_layout)

        # --- панель дій ---
        bar = QHBoxLayout()
        bar.setSpacing(SPACE["xs"])
        self.btn_upload = TransparentDropDownPushButton(FIF.UP, _T("Завантажити"))
        self.btn_upload.setToolTip(_T("Завантажити файл або папку на сервер"))
        upload_menu = RoundMenu(parent=self)
        self._menu_action(
            upload_menu, FIF.DOCUMENT, _T("Файл…"), lambda: self.upload_file()
        )
        self._menu_action(
            upload_menu, FIF.FOLDER, _T("Папку…"), lambda: self.upload_folder()
        )
        self.btn_upload.setMenu(upload_menu)
        self.btn_download = self._tool(
            FIF.DOWNLOAD, _T("Скачати вибраний файл або папку"), self.download_file
        )

        self.btn_new_file = self._tool(
            FIF.ADD, _T("Створити порожній файл у поточній папці"), self.ctx_create_file
        )
        self.btn_new_dir = self._tool(
            FIF.FOLDER_ADD, _T("Створити папку"), self.ctx_create_dir
        )
        self.btn_rename = self._tool(
            FIF.EDIT, _T("Перейменувати вибране (F2)"), self.act_rename
        )
        self.btn_chmod = self._tool(
            FIF.CERTIFICATE, _T("Змінити права доступу (chmod)"), self.act_chmod
        )
        self.btn_copy_path = self._tool(
            FIF.COPY, _T("Скопіювати повний шлях у буфер обміну"), self.act_copy_path
        )
        self.btn_delete = self._tool(
            FIF.DELETE, _T("Видалити вибране (Delete)"), self.delete_remote_item
        )
        self.btn_bookmarks = TransparentToolButton(FIF.TAG)
        self.btn_bookmarks.setToolTip(
            _T("Закладки: швидкі переходи до улюблених папок цього пристрою")
        )
        self.bookmarks_menu = QMenu(self)
        self.bookmarks_menu.aboutToShow.connect(self._build_bookmarks_menu)
        self.btn_bookmarks.clicked.connect(
            lambda: self.bookmarks_menu.exec(
                self.btn_bookmarks.mapToGlobal(self.btn_bookmarks.rect().bottomLeft())
            )
        )
        self.btn_search = self._tool(
            FIF.SEARCH,
            _T("Пошук файлів за назвою або тексту в файлах"),
            self.act_search,
        )
        self.btn_term_here = self._tool(
            FIF.COMMAND_PROMPT,
            _T("Перейти в термінал у цій папці"),
            self.act_terminal_here,
        )
        self.btn_run_sh = self._tool(
            FIF.PLAY,
            _T("Виконати вибраний .sh скрипт із показом виводу"),
            self.run_remote_sh,
        )

        # рідше потрібні системні дії — в одному меню, щоб панель не розпирала сторінку
        self.btn_system = TransparentDropDownToolButton(FIF.MORE)
        self.btn_system.setToolTip(
            _T(
                "Система: створити сервіс, daemon-reload, метрики, GPIO, Serial цієї плати"
            )
        )
        sys_menu = RoundMenu(parent=self)
        self.btn_create_service = self._menu_action(
            sys_menu,
            FIF.ADD_TO,
            _T("Створити сервіс…"),
            self.create_systemd_service,
            _T("Майстер створення systemd-сервісу з усіма параметрами"),
        )
        self.btn_services = self._menu_action(
            sys_menu,
            FIF.SETTING,
            _T("Менеджер сервісів"),
            lambda: self.tab_widget.setCurrentIndex(1),
        )
        self.btn_reload = self._menu_action(
            sys_menu,
            FIF.SYNC,
            "systemctl daemon-reload",
            self._daemon_reload,
        )
        sys_menu.addSeparator()
        self.btn_metrics = self._menu_action(
            sys_menu, FIF.SPEED_HIGH, _T("Метрики пристрою"), self.act_metrics
        )
        self.btn_gpio = self._menu_action(
            sys_menu, FIF.DEVELOPER_TOOLS, _T("Стан пінів GPIO"), self.open_gpio_tab
        )
        self.btn_board_serial = self._menu_action(
            sys_menu,
            FIF.CONNECT,
            _T("Serial-порт плати…"),
            self.act_board_serial,
            _T("Відкрити USB-UART, підключений до цієї плати, у Serial-моніторі"),
        )
        self.btn_system.setMenu(sys_menu)

        def separator():
            line = VerticalSeparator()
            line.setFixedHeight(20)
            return line

        groups = (
            (self.btn_upload, self.btn_download),
            (
                self.btn_new_file,
                self.btn_new_dir,
                self.btn_rename,
                self.btn_chmod,
                self.btn_copy_path,
                self.btn_delete,
            ),
            (self.btn_bookmarks, self.btn_search, self.btn_term_here),
        )
        for i, group in enumerate(groups):
            if i:
                bar.addWidget(separator(), 0, Qt.AlignmentFlag.AlignVCenter)
            for w in group:
                bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(self.btn_run_sh)
        bar.addWidget(self.btn_system)
        files_layout.addLayout(bar)

        self.remote_tree = RemoteTreeWidget()
        self.remote_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.remote_tree.setHeaderLabels(
            [_T("Назва"), _T("Розмір"), _T("Права"), _T("Дата зміни")]
        )

        self.remote_tree.setSortingEnabled(True)
        self.remote_tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)

        header = self.remote_tree.header()
        header.setVisible(True)

        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)

        self.remote_tree.setColumnWidth(1, 100)
        self.remote_tree.setColumnWidth(2, 100)
        self.remote_tree.setColumnWidth(3, 150)

        self.remote_tree.itemDoubleClicked.connect(self.on_remote_item_double_click)
        self.remote_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.remote_tree.customContextMenuRequested.connect(self.show_context_menu)

        self.fs_busy = QProgressBar()
        self.fs_busy.setRange(0, 0)
        self.fs_busy.setTextVisible(False)
        self.fs_busy.setFixedHeight(3)
        self.fs_busy.hide()
        files_layout.addWidget(self.fs_busy)
        self.hold_hint = StatusBadge("", "success", dot=False)
        self.hold_hint.hide()
        files_layout.addWidget(self.hold_hint)
        self.remote_tree.hold_state.connect(self._on_hold_hint)
        self.remote_tree.itemSelectionChanged.connect(self._update_actions_state)
        self.remote_tree.move_requested.connect(self.on_move_requested)

        # без з'єднання замість порожнього дерева — підказка, що робити
        self.files_empty = EmptyState(
            FIF.FOLDER,
            _T("Немає підключення"),
            _T(
                "Виберіть профіль ліворуч або введіть адресу пристрою вгорі й натисніть «Підключитись»."
            ),
        )
        self.files_stack = QStackedWidget()
        self.files_stack.addWidget(self.files_empty)
        self.files_stack.addWidget(self.remote_tree)
        files_layout.addWidget(self.files_stack, 1)
        self._set_files_connected(False)
        return files_widget

    def _set_files_connected(self, connected):
        """Дерево файлів і панель дій — лише з активним з'єднанням; інакше порожній стан."""
        self.files_stack.setCurrentWidget(
            self.remote_tree if connected else self.files_empty
        )
        for w in (
            self.btn_path_up,
            self.btn_path_home,
            self.btn_path_services,
            self.path_edit,
            self.btn_refresh,
            self.btn_upload,
            self.btn_new_file,
            self.btn_new_dir,
            self.btn_bookmarks,
            self.btn_search,
            self.btn_term_here,
            self.btn_run_sh,
            self.btn_system,
        ):
            w.setEnabled(connected)
        self._update_actions_state()

    def _build_terminal_section(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE["xs"])

        macro_scroll = QScrollArea()
        macro_scroll.setWidgetResizable(True)
        macro_scroll.setFrameShape(QFrame.Shape.NoFrame)
        macro_scroll.setFixedHeight(40)
        macro_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        macro_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        macro_bar = CommandBar(
            self.execute_macro_command,
            actions={"gpio": self.open_gpio_tab},
            vars_cb=lambda: {"dir": shlex.quote(self.current_remote_dir)},
        )
        macro_scroll.setWidget(macro_bar)
        layout.addWidget(macro_scroll)

        # Термінал (справжній PTY-емулятор) + окрема вкладка "Журнал" для службових повідомлень програми
        self.term_tabs = QTabWidget()
        self.term_tabs.setDocumentMode(True)
        self.terminal_view = TerminalView()
        self.terminal_view.send_bytes.connect(self._on_term_keys)
        self.terminal_view.resized.connect(self._on_term_resized)
        self.term_tabs.addTab(self.terminal_view, _T("Термінал"))
        # правила підсвічування / тригери: профіль — для його правил і заголовка сповіщень
        self.terminal_view.profile_name_cb = lambda: self._conn_profile_name
        self.terminal_view.connected_cb = lambda: bool(
            self.terminal_thread and self.terminal_thread.isRunning()
        )
        self.term_tabs.setCornerWidget(
            TermRulesBar(self.terminal_view), Qt.Corner.TopRightCorner
        )

        self.console = TextEdit()
        self.console.setReadOnly(True)
        self.console.setFont(QFont("Consolas", 10))
        self.console.setStyleSheet(TERMINAL_STYLE)
        self.console.setAcceptRichText(False)
        self.console.setLineWrapMode(TextEdit.LineWrapMode.WidgetWidth)
        self.term_tabs.addTab(self.console, _T("Журнал"))
        self.term_tabs.currentChanged.connect(self._on_term_tab_changed)
        layout.addWidget(self.term_tabs, stretch=1)
        self.ansi_console = AnsiConsole(self.console)

        transfer_panel = QFrame()
        transfer_layout = QVBoxLayout(transfer_panel)
        transfer_layout.setContentsMargins(4, 2, 4, 2)
        transfer_layout.setSpacing(3)

        self.transfer_status = BodyLabel("")
        self.transfer_status.hide()
        self.transfer_progress = QProgressBar()
        self.transfer_progress.setRange(0, 100)
        self.transfer_progress.setValue(0)
        self.transfer_progress.hide()
        self.transfer_progress.setTextVisible(True)
        self.transfer_speed_label = BodyLabel("")
        self.transfer_speed_label.hide()

        transfer_layout.addWidget(self.transfer_status)
        transfer_layout.addWidget(self.transfer_progress)
        transfer_layout.addWidget(self.transfer_speed_label)
        layout.addWidget(transfer_panel)

        return widget

    def load_sessions_from_file(self):
        try:
            self.sessions = profiles_io.load_profiles(force=True)
            self.update_session_combo()
        except Exception as e:
            self.log(_TF("[ПОМИЛКА] Помилка зчитування профілів: {0}", e))

    def _reload_sessions_dict(self):
        """Підтягує актуальні профілі (їх могла змінити інша вкладка або бічна панель)."""
        try:
            self.sessions = profiles_io.load_profiles()
        except Exception:
            pass

    def reload_sessions(self):
        self._reload_sessions_dict()
        self.update_session_combo()

    # ---------------------- профіль цієї вкладки ----------------------
    def _form_data(self):
        port = self.port_input.text().strip()
        return {
            "host": self.host_input.text().strip(),
            "port": int(port) if port.isdigit() else 22,
            "username": self.user_input.text().strip(),
            "auth_type": "key" if self.radio_key.isChecked() else "password",
            "password": self.pass_input.text()
            if not self.radio_key.isChecked()
            else "",
            "key_path": self.key_path_input.text().strip(),
        }

    def _update_badge(self):
        n = self._conn_profile_name
        if n:
            self.profile_badge.set(n, "accent")
            self.profile_badge.setToolTip(_TF("Профіль: {0}", n))
        else:
            self.profile_badge.set(_T("незбережене підключення"), "neutral")
            self.profile_badge.setToolTip("")
        self.btn_save_profile.setText(
            _T("Зберегти як новий…") if n else _T("Зберегти як профіль…")
        )

    def _groups_and_names(self):
        profs = profiles_io.load_profiles()
        return sorted(
            set(profiles_io.all_groups(profs))
            | set(settings.get("extra_groups") or []),
            key=str.lower,
        ), list(profs)

    def save_as_profile(self):
        base = dict(self._conn_profile or {})
        base.update(self._form_data())
        groups, names = self._groups_and_names()
        dlg = ProfileEditorDialog(self, "", base, groups, names)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            name = dlg.result_name()
            profiles_io.upsert(name, dlg.result_profile())
            self._conn_profile_name = name
            self._conn_profile = profiles_io.get_profile(name)
            self._update_badge()
            self.sessions_changed.emit()
            self.log(_TF("[УСПІХ] Профіль «{0}» збережено", name))

    def edit_current_profile(self):
        name = self._conn_profile_name
        if not name or not profiles_io.get_profile(name):
            self.save_as_profile()
            return
        p = profiles_io.get_profile(name)
        p.update(self._form_data())
        groups, names = self._groups_and_names()
        dlg = ProfileEditorDialog(self, name, p, groups, names)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new = dlg.result_name()
            prof = dlg.result_profile()
            prof["last_used"] = p.get("last_used", 0)
            profiles_io.upsert(new, prof, old_name=name)
            self._conn_profile_name = new
            self._conn_profile = profiles_io.get_profile(new)
            self._apply_profile_to_form(self._conn_profile)
            self._update_badge()
            self.sessions_changed.emit()

    def _apply_profile_to_form(self, p):
        self.host_input.setText(p.get("host", ""))
        self.port_input.setText(str(p.get("port", 22)))
        self.user_input.setText(p.get("username", ""))
        if p.get("auth_type") == "key":
            self.radio_key.setChecked(True)
            self.key_path_input.setText(p.get("key_path", ""))
        else:
            self.radio_pass.setChecked(True)
            self.pass_input.setText(p.get("password", ""))

    def connect_profile(self, name):
        """Заповнити форму з профілю й одразу підключитись (бічна панель, Dashboard, Ctrl+K)."""
        p = profiles_io.get_profile(name)
        if not p:
            self.log(_TF("[ПОМИЛКА] Профіль «{0}» не знайдено", name))
            return
        self._conn_profile_name = name
        self._conn_profile = p
        self._apply_profile_to_form(p)
        self._update_badge()
        QTimer.singleShot(0, self.connect_ssh)

    def save_sessions_to_file(self):
        try:
            profiles_io.save_profiles(self.sessions)
            self.sessions_changed.emit()
        except Exception as e:
            self.log(_TF("[ПОМИЛКА] Не вдалося зберегти профілі: {0}", e))

    def update_session_combo(self):
        """Перебудовує список профілів з урахуванням фільтра за групою
        та тексту пошуку (за назвою / host / групою)."""
        self._refresh_group_combos()

        group_filter = (
            self.group_filter_combo.currentText()
            if self.group_filter_combo.count()
            else _T("Усі групи")
        )
        query = (
            self.session_search_input.text().strip().lower()
            if hasattr(self, "session_search_input")
            else ""
        )

        prev_selected = (
            self.session_combo.currentText() if self.session_combo.count() else None
        )

        self.session_combo.blockSignals(True)
        self.session_combo.clear()
        self.session_combo.addItem(_T("-- Нове підключення --"))

        for name, s in self.sessions.items():
            group = (s.get("group") or NO_GROUP_LABEL).strip() or NO_GROUP_LABEL

            if (
                group_filter
                and group_filter != _T("Усі групи")
                and group != group_filter
            ):
                continue

            if query:
                haystack = f"{name} {s.get('host', '')} {group}".lower()
                if query not in haystack:
                    continue

            label = f"{name}  [{group}]" if group != NO_GROUP_LABEL else name
            self.session_combo.addItem(label, userData=name)

        if prev_selected:
            idx = self.session_combo.findData(
                prev_selected.split("  [")[0]
                if "  [" in prev_selected
                else prev_selected
            )
            if idx < 0:
                idx = self.session_combo.findText(prev_selected)
            if idx >= 0:
                self.session_combo.setCurrentIndex(idx)

        self.session_combo.blockSignals(False)

    def on_session_selected(self, index):
        if index <= 0:
            self.session_name_input.clear()
            self.host_input.clear()
            self.port_input.setText("22")
            self.user_input.clear()
            self.pass_input.clear()
            self.key_path_input.clear()
            idx0 = self.session_group_combo.findText(NO_GROUP_LABEL)
            self.session_group_combo.setCurrentIndex(max(idx0, 0))
            return

        name = self.session_combo.itemData(index) or self.session_combo.currentText()
        s = self.sessions.get(name, {})

        self.session_name_input.setText(name)
        self.host_input.setText(s.get("host", ""))
        self.port_input.setText(str(s.get("port", 22)))
        self.user_input.setText(s.get("username", ""))

        group = (s.get("group") or NO_GROUP_LABEL).strip() or NO_GROUP_LABEL
        g_idx = self.session_group_combo.findText(group)
        self.session_group_combo.setCurrentIndex(max(g_idx, 0))

        if s.get("auth_type") == "key":
            self.radio_key.setChecked(True)
            self.key_path_input.setText(s.get("key_path", ""))
        else:
            self.radio_pass.setChecked(True)
            self.pass_input.setText(s.get("password", ""))

    def _parse_port(self):
        raw = self.port_input.text().strip() or "22"
        try:
            port = int(raw)
        except ValueError:
            QMessageBox.warning(
                self,
                _T("Помилка"),
                _TF("Некоректний порт: '{0}'. Введіть число (напр. 22).", raw),
            )
            return None

        if not (1 <= port <= 65535):
            QMessageBox.warning(
                self,
                _T("Помилка"),
                _TF("Порт має бути в діапазоні 1-65535 (отримано {0}).", port),
            )
            return None

        return port

    def save_current_session(self):
        name = self.session_name_input.text().strip()
        if not name:
            QMessageBox.warning(self, _T("Увага"), _T("Введіть назву профілю!"))
            return

        port = self._parse_port()
        if port is None:
            return

        group = self.session_group_combo.currentText().strip()
        if group == NO_GROUP_LABEL:
            group = ""

        self._reload_sessions_dict()
        self.sessions[name] = {
            "host": self.host_input.text().strip(),
            "port": port,
            "username": self.user_input.text().strip(),
            "auth_type": "key" if self.radio_key.isChecked() else "password",
            "password": self.pass_input.text(),
            "key_path": self.key_path_input.text().strip(),
            "group": group,
        }
        self.save_sessions_to_file()
        self.update_session_combo()
        idx = self.session_combo.findData(name)
        if idx >= 0:
            self.session_combo.setCurrentIndex(idx)
        QMessageBox.information(
            self, _T("Успіх"), _TF("Профіль '{0}' збережено!", name)
        )

    def delete_current_session(self):
        index = self.session_combo.currentIndex()
        name = self.session_combo.itemData(index) or self.session_combo.currentText()
        self._reload_sessions_dict()
        if name in self.sessions:
            del self.sessions[name]
            self.save_sessions_to_file()
            self.update_session_combo()
            self.on_session_selected(0)

    def toggle_auth_mode(self):
        is_pass = self.radio_pass.isChecked()
        self.pass_input.setVisible(is_pass)
        self.key_path_input.setVisible(not is_pass)
        self.btn_browse_key.setVisible(not is_pass)

    def browse_key_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            _T("Оберіть SSH Ключ"),
            "",
            "SSH Keys (*.pem *.id_rsa *);;All Files (*)",
        )
        if path:
            self.key_path_input.setText(path)

    def connect_ssh(self):
        host = self.host_input.text().strip()
        user = self.user_input.text().strip()

        if not host or not user:
            QMessageBox.warning(self, _T("Помилка"), _T("Вкажіть Host та Username!"))
            return

        port = self._parse_port()
        if port is None:
            return

        auth_type = "key" if self.radio_key.isChecked() else "password"
        key_path = self.key_path_input.text().strip()
        password = self.pass_input.text()

        # Профіль вважаємо чинним, лише якщо форму не змінили вручну.
        prof = self._conn_profile
        if prof and not (
            prof.get("host") == host
            and prof.get("username") == user
            and int(prof.get("port", 22)) == port
        ):
            self._conn_profile_name, self._conn_profile, prof = "", None, None
            self._update_badge()
        jump = profiles_io.resolve_jump(prof) if prof else None
        if prof and prof.get("jump") and jump is None:
            QMessageBox.warning(
                self,
                "Jump host",
                _TF("Проміжний профіль «{0}» не знайдено.", prof["jump"]),
            )
            return
        self.connection_credentials = {
            "host": host,
            "port": port,
            "user": user,
            "auth_type": auth_type,
            "password": password,
            "key_path": key_path,
            "jump": jump,
        }

        if auth_type == "key" and not os.path.exists(key_path):
            QMessageBox.warning(
                self, _T("Помилка"), _T("Вказаного файла ключа не існує!")
            )
            return

        status_dialog = ConnectionStatusDialog(self, host, port, user)
        self.conn_thread = ConnectionThread(
            host, port, user, auth_type, password, key_path, jump=jump
        )

        def on_success(ssh, sftp):
            self.ssh_client = ssh
            self.sftp_client = sftp
            self.connected_user = user
            status_dialog.set_success()
            self.log(
                _TF("[СИСТЕМА] Успішно підключено до {0}@{1}:{2}", user, host, port)
            )

            self.conn_panel.hide()
            self.active_info_label.setText(f"{user}@{host}:{port}")
            self.active_info_label.setToolTip(
                _TF("Підключено до {0}", f"{user}@{host}:{port}")
            )
            self._set_link_state("online")
            self.active_conn_panel.show()
            self._set_files_connected(True)
            self._connection_loss_handled = False
            self._start_connection_monitor(host)
            self._tab_title = self._conn_profile_name or f"{user}@{host}"
            self.title_changed.emit(self._tab_title, "online")
            if self._conn_profile_name:
                self.profile_used.emit(self._conn_profile_name)

            try:
                home_dir = self.sftp_client.normalize(".")
            except Exception:
                home_dir = f"/home/{user}" if user != "root" else "/root"
            start_dir = (prof or {}).get("start_dir", "")
            if start_dir:
                try:
                    self.sftp_client.stat(start_dir)
                    home_dir = start_dir
                except Exception:
                    self.log(
                        _TF(
                            "[СИСТЕМА] Стартова папка «{0}» недоступна — відкриваю домашню.",
                            start_dir,
                        )
                    )
            self._post_cmd = (prof or {}).get("post_cmd", "")

            self.initial_home_dir = home_dir
            self.current_remote_dir = home_dir
            self._dir_cache.clear()
            self._start_fs_worker()
            self.load_remote_files(self.current_remote_dir)
            self._start_terminal_session(home_dir)
            self.service_panel.on_connected()
            self.docker_panel.on_connected()
            self.network_panel.on_connected()
            self.system_panel.on_connected()

        def on_failed(error_msg):
            status_dialog.set_error(error_msg)
            self.log(_TF("[ПОМИЛКА] {0}", error_msg))

        self.conn_thread.success.connect(on_success)
        self.conn_thread.failed.connect(on_failed)
        self.conn_thread.start()
        status_dialog.exec()

    # ------------------------------ ПОСТІЙНА ТЕРМІНАЛ-СЕСІЯ ------------------------------
    def _start_terminal_session(self, initial_dir):
        """Запускає ОДНУ постійну bash-сесію (invoke_shell) на весь час з'єднання.
        Клавіші з вікна терміналу йдуть напряму в PTY, а вивід малює емулятор."""
        self._stop_terminal_session()
        self._terminal_cwd = None
        self._terminal_busy = False
        self._post_cmd_pending = bool(getattr(self, "_post_cmd", ""))
        self.terminal_view.reset()

        cols, rows = self.terminal_view.current_size()
        self.terminal_thread = TerminalSessionThread(
            self.ssh_client, initial_dir, cols=cols, rows=rows
        )
        self.terminal_thread.output_bytes.connect(self.terminal_view.feed)
        self.terminal_thread.pwd_signal.connect(self._on_terminal_pwd_changed)
        self.terminal_thread.connection_lost.connect(self.handle_connection_loss)
        self.terminal_thread.finished_signal.connect(
            lambda t=self.terminal_thread: self._on_terminal_finished(t)
        )
        self.terminal_thread.start()
        self.terminal_view.setFocus()

    def _on_term_keys(self, data: bytes):
        t = self.terminal_thread
        if t and t.isRunning():
            if b"\r" in data:
                self._terminal_busy = True  # користувач запустив команду
            t.send_input(data)

    def _on_term_resized(self, cols, rows):
        t = self.terminal_thread
        if t and t.isRunning():
            t.resize(cols, rows)

    def _on_term_tab_changed(self, idx):
        if idx == 1:
            self.term_tabs.setTabText(1, _T("Журнал"))
        elif idx == 0:
            self.terminal_view.setFocus()

    def _on_terminal_finished(self, thread):
        """Якщо bash завершився (напр. користувач ввів `exit`), а зв'язок живий — перезапускаємо сесію."""
        if (
            thread is not self.terminal_thread
            or self._connection_loss_handled
            or not self.ssh_client
        ):
            return
        try:
            tr = self.ssh_client.get_transport()
            if tr and tr.is_active():
                self.log(_T("[СИСТЕМА] Сесію bash завершено — запускаю нову."))
                QTimer.singleShot(
                    300, lambda: self._start_terminal_session(self.current_remote_dir)
                )
        except Exception:
            pass

    def _stop_terminal_session(self):
        if self.terminal_thread:
            try:
                self.terminal_thread.stop()
                self.terminal_thread.wait(1500)
            except Exception:
                pass
            self.terminal_thread = None

    def _on_terminal_pwd_changed(self, new_pwd):
        self._terminal_busy = False
        if (
            self._post_cmd_pending and new_pwd
        ):  # перший промпт — виконуємо «команду після входу»
            self._post_cmd_pending = False
            cmd = self._post_cmd
            QTimer.singleShot(150, lambda: self.terminal_send_line(cmd))
        if new_pwd:
            self._terminal_cwd = new_pwd
        if new_pwd and new_pwd != self.current_remote_dir:
            self.load_remote_files(new_pwd)

    def _start_connection_monitor(self, host):
        self._stop_connection_monitor()
        self.connection_monitor = ConnectionMonitorThread(
            self.ssh_client,
            host,
            busy_check=lambda: any(t.isRunning() for t in list(self.transfer_threads)),
        )
        self.connection_monitor.ping_signal.connect(self._update_ping)
        self.connection_monitor.state_signal.connect(self._on_link_state)
        self.connection_monitor.connection_lost.connect(
            lambda msg: self.handle_connection_loss(msg, force=True)
        )
        self.connection_monitor.start()

    def _stop_connection_monitor(self):
        if self.connection_monitor:
            try:
                self.connection_monitor.stop()
                self.connection_monitor.wait(1000)
            except Exception:
                pass
            self.connection_monitor = None

    def _update_ping(self, ms):
        """Показуємо ЛЮБИЙ пінг (навіть > 1000 мс), без обрізання до 'timeout'."""
        if ms is None or ms < 0:
            self.ping_label.set("Ping —", "danger")
            return
        ms = int(ms)
        if ms < 80:
            kind = "success"
        elif ms < 1000:
            kind = "warning"
        else:
            kind = "danger"
        self.ping_label.set(f"Ping {ms:,} ms".replace(",", " "), kind)

    def _on_link_state(self, state):
        """'ok' | 'unstable' — лоадер з'являється одразу, щойно зв'язок перестав відповідати,
        не чекаючи, поки TCP остаточно впаде."""
        if self._connection_loss_handled:
            return
        self._set_link_state("unstable" if state == "unstable" else "online")

    def handle_connection_loss(self, message, force=False):
        if self._connection_loss_handled:
            return
        # Захист від ХИБНИХ тривог: якщо SSH-транспорт живий, а сигнал прийшов не від
        # монітора (напр. закрився shell, помилка файлу) — це не втрата зв'язку.
        try:
            tr = self.ssh_client.get_transport() if self.ssh_client else None
            if not force and tr is not None and tr.is_active():
                self.log(
                    _TF(
                        "[СИСТЕМА] Ігнорую хибний сигнал обриву (зв'язок живий): {0}",
                        message,
                    )
                )
                return
        except Exception:
            pass
        self._connection_loss_handled = True
        self.title_changed.emit(self._tab_title, "lost")

        self.log(f"[⚠️ CONNECTION LOST] {message}")
        self._set_link_state("lost")
        self.btn_disconnect.setEnabled(False)

        self._stop_connection_monitor()
        self._stop_terminal_session()
        self._stop_fs_worker()
        self.service_panel.stop_stream()
        self.docker_panel.stop_stream()

        if self.reconnect_timer is None:
            self.reconnect_timer = QTimer(self)
            self.reconnect_timer.setInterval(3000)
            self.reconnect_timer.timeout.connect(self._try_reconnect)
        self.reconnect_timer.start()
        self._try_reconnect()

    def _try_reconnect(self):
        if self.reconnect_in_progress or not self.connection_credentials:
            return
        self.reconnect_in_progress = True
        c = self.connection_credentials
        self.log(_T("[СИСТЕМА] Спроба відновити SSH-з'єднання…"))

        thread = ConnectionThread(
            c["host"],
            c["port"],
            c["user"],
            c["auth_type"],
            c["password"],
            c["key_path"],
            jump=c.get("jump"),
        )
        self.reconnect_thread = thread

        def success(ssh, sftp):
            if self._gone():  # вкладку закрили, поки йшло підключення
                for cl in (sftp, ssh):
                    try:
                        cl.close()
                    except Exception:
                        pass
                return
            if self.reconnect_timer:
                self.reconnect_timer.stop()
            self.reconnect_in_progress = False

            # Закриваємо "мертвий" попередній клієнт, якщо він ще існує.
            try:
                if self.sftp_client:
                    self.sftp_client.close()
            except Exception:
                pass
            try:
                if self.ssh_client:
                    self.ssh_client.close()
            except Exception:
                pass

            self.ssh_client = ssh
            self.sftp_client = sftp
            self.connected_user = c["user"]
            self._connection_loss_handled = False

            self.active_info_label.setText(f"{c['user']}@{c['host']}:{c['port']}")
            self._set_link_state("online")
            self._set_files_connected(True)
            self.btn_disconnect.setEnabled(True)

            try:
                self.initial_home_dir = self.sftp_client.normalize(".")
                self.current_remote_dir = self.initial_home_dir
            except Exception:
                pass

            self._start_connection_monitor(c["host"])
            self.title_changed.emit(self._tab_title, "online")
            self._start_fs_worker()
            self.load_remote_files(self.current_remote_dir)
            self._start_terminal_session(self.current_remote_dir)
            self.service_panel.on_reconnected()
            self.docker_panel.on_reconnected()
            self.network_panel.on_reconnected()
            self.system_panel.on_reconnected()
            self.log(_T("[СИСТЕМА] SSH-з'єднання відновлено."))

        def failed(error):
            if self._gone():
                return
            self.reconnect_in_progress = False
            self.log(
                _TF("[RECONNECT] Не вдалося: {0}. Наступна спроба через 3 с.", error)
            )

        thread.success.connect(success)
        thread.failed.connect(failed)
        thread.start()

    def closeEvent(self, event):
        self.shutdown()
        event.accept()

    def _gone(self):
        """Вкладку вже закрито (або C++-об'єкт знищено) — запізнілі сигнали потоків ігноруємо."""
        return self._closed or sip.isdeleted(self)

    def shutdown(self):
        self._closed = True
        # «Система» — першою й окремо: збій іншої панелі не має завадити зупинити читання журналів і процесів
        try:
            self.system_panel.shutdown()
        except Exception:
            pass
        try:
            self.service_panel.shutdown()
            self.gpio_panel.shutdown()
            self.docker_panel.shutdown()
            self.network_panel.shutdown()
        except Exception:
            pass
        self._stop_fs_worker()
        self._stop_connection_monitor()
        if self.reconnect_timer:
            self.reconnect_timer.stop()
        self._stop_terminal_session()
        for t in list(self.transfer_threads):
            try:
                t.stop()
            except Exception:
                pass
            try:
                t.wait(1000)
            except Exception:
                pass
        self.disconnect_ssh()

    def disconnect_ssh(self):
        self._stop_connection_monitor()
        if self.reconnect_timer:
            self.reconnect_timer.stop()
            self.reconnect_timer = None
        self.reconnect_in_progress = False
        self._stop_terminal_session()
        self._stop_fs_worker()
        self._dir_cache.clear()

        if self.sftp_client:
            try:
                self.sftp_client.close()
            except Exception:
                pass
            self.sftp_client = None

        if self.ssh_client:
            try:
                self.ssh_client.close()
            except Exception:
                pass
            self.ssh_client = None

        self.connected_user = None
        self.remote_tree.clear()
        self.path_label.setText("/")
        self.path_label.setToolTip("/")
        self.log(_T("[СИСТЕМА] Відключено від сервера."))

        self.active_conn_panel.hide()
        self.conn_panel.show()
        self._set_files_connected(False)
        self._tab_title = _T("Нове підключення")
        self._sudo_pw_cache = None
        self.service_panel.on_disconnected()
        self.gpio_panel.on_disconnected()
        self.docker_panel.on_disconnected()
        self.network_panel.on_disconnected()
        self.system_panel.on_disconnected()
        self.title_changed.emit(self._tab_title, "idle")

    def _sync_terminal_cd(self, path):
        """UI -> консоль: після переходу по вкладці файлів виконуємо `cd` у bash-сесії."""
        t = self.terminal_thread
        if not t or not t.isRunning() or path == self._terminal_cwd:
            return
        if self._terminal_busy or self.terminal_view.screen.alt_active:
            self.log(
                _T(
                    "[СИСТЕМА] Термінал зараз виконує команду — `cd` не виконано (перервіть її Ctrl+C)."
                )
            )
            return
        self._terminal_busy = True
        # Ctrl+U очищає недодруковане в рядку, щоб `cd` не склеївся з чужим текстом
        t.send_input("\x15cd -- " + shlex.quote(path) + "\r")

    def open_editor(self, remote_path):
        if not self.sftp_client:
            return
        if remote_path.startswith(("/proc/", "/sys/", "/dev/")):
            QMessageBox.warning(
                self, _T("Увага"), _T("Редагування системних псевдо-файлів заборонено.")
            )
            return
        editor = NanoEditorDialog(
            self,
            self.sftp_client,
            remote_path,
            sudo_runner=self.run_sudo_command,
            ssh_client=self.ssh_client,
        )
        editor.exec()
        return getattr(editor, "saved", False)

    # ---------------------- фонове читання каталогів ----------------------
    def _start_fs_worker(self):
        self._stop_fs_worker()
        if not self.ssh_client:
            return
        self._fs = FsWorker(self.ssh_client)
        self._fs.listed.connect(self._on_listed)
        self._fs.op_done.connect(self._on_fs_done)
        self._fs.busy_changed.connect(self._on_fs_busy)
        self._fs.problem.connect(lambda msg: self.handle_connection_loss(msg))
        self._fs.start()

    def _stop_fs_worker(self):
        if self._fs:
            try:
                self._fs.stop()
                self._fs.wait(1500)
            except Exception:
                pass
            self._fs = None
        self._fs_cbs.clear()
        self.fs_busy.hide()

    def _on_fs_busy(self, n):
        self.fs_busy.setVisible(n > 0)

    def fs_submit(self, fn, on_ok=None, on_err=None):
        """Виконати fn(sftp, ssh) у фоновому потоці; результат — у головному потоці через on_ok/on_err."""
        if not self._fs:
            if on_err:
                on_err(_T("Немає активного SSH-з'єднання"))
            return
        self._fs_token += 1
        self._fs_cbs[self._fs_token] = (on_ok, on_err)
        self._fs.submit(self._fs_token, fn)

    def _on_fs_done(self, token, ok, result, err):
        on_ok, on_err = self._fs_cbs.pop(token, (None, None))
        try:
            if ok and on_ok:
                on_ok(result)
            elif not ok and on_err:
                on_err(err)
            elif not ok:
                self.log(_TF("[ПОМИЛКА] {0}", err))
        except Exception as e:
            self.log(_TF("[ПОМИЛКА] {0}", e))

    def sudo_async(self, cmd, done):
        """sudo-команда у фоні (пароль — з профілю/кешу/діалогу). done(code, output)."""
        pw = self._get_sudo_password()
        if pw is None:
            return False
        t = CmdThread(self.ssh_client, cmd, tag="sudo", sudo_password=pw, timeout=600)
        self._sudo_threads.append(t)

        def finished(code, out, tag, th=t):
            if th in self._sudo_threads:
                self._sudo_threads.remove(th)
            low = out.lower()
            if "incorrect password" in low or "sorry, try again" in low:
                self._sudo_pw_cache = None
            done(code, out)

        t.done.connect(finished)
        t.start()
        return True

    def load_remote_files(self, path, sync_terminal=False):
        if not self._fs:
            return

        if sync_terminal:
            self._sync_terminal_cd(path)

        self._list_gen += 1
        self._list_path = path
        cached = self._dir_cache.get(path)
        if cached:
            self._render_listing(
                path, cached[1]
            )  # миттєво показуємо кеш, свіжі дані прийдуть у фоні
        else:
            self.path_label.setText(path)
        self._fs.list(self._list_gen, path)

    def _on_listed(self, gen, path, entries, err):
        if gen != self._list_gen:
            return  # застаріла відповідь (користувач уже пішов далі)
        if entries is None:
            self.path_label.setText(self.current_remote_dir)
            self.path_label.setToolTip(self.current_remote_dir)
            self.log(_TF("[ПОМИЛКА читання папки] {0}: {1}", path, err))
            if "ermission" in (err or ""):
                QMessageBox.warning(
                    self,
                    _T("Немає доступу"),
                    _TF("Не вдалося відкрити «{0}»:\n{1}", path, err),
                )
            return
        self._dir_cache[path] = (time.time(), entries)
        if len(self._dir_cache) > 60:
            self._dir_cache.pop(next(iter(self._dir_cache)))
        self._render_listing(path, entries)

    @staticmethod
    def _fmt_size(size):
        if size < 1024:
            return f"{size} B"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        if size < 1024**3:
            return f"{size / (1024 * 1024):.1f} MB"
        return f"{size / (1024**3):.1f} GB"

    def _render_listing(self, path, entries):
        tree = self.remote_tree
        same_dir = path == self.current_remote_dir
        selected = (
            {i.data(1, Qt.ItemDataRole.UserRole) for i in tree.selectedItems()}
            if same_dir
            else set()
        )
        scroll = tree.verticalScrollBar().value() if same_dir else 0
        hdr = tree.header()
        sort_col, sort_order = hdr.sortIndicatorSection(), hdr.sortIndicatorOrder()

        tree.setUpdatesEnabled(False)
        tree.setSortingEnabled(False)
        tree.clear()
        self.current_remote_dir = path
        self.path_label.setText(path)
        self.path_label.setToolTip(path)
        if hasattr(self, "path_edit") and not self.path_edit.hasFocus():
            self.path_edit.setText(path)

        items = []
        icon_dir, icon_file, icon_link = (
            FIF.FOLDER.icon(),
            FIF.DOCUMENT.icon(),
            FIF.LINK.icon(),
        )
        if path != "/":
            up = _FileItem([_T(".. (на рівень вище)"), "", "", ""])
            up.setIcon(0, FIF.UP.icon())
            up.setData(0, Qt.ItemDataRole.UserRole, "DIR")
            up.setData(1, Qt.ItemDataRole.UserRole, "..")
            items.append(up)

        for e in entries:
            is_dir = e["is_dir"]
            size_str = "<DIR>" if is_dir else self._fmt_size(e["size"])
            mtime = (
                datetime.fromtimestamp(e["mtime"]).strftime("%Y-%m-%d %H:%M:%S")
                if e["mtime"]
                else ""
            )
            item = _FileItem([e["name"], size_str, e["perm"], mtime])
            if is_dir:
                item.setIcon(0, icon_dir)
            else:
                item.setIcon(0, icon_link if e["is_link"] else icon_file)
            item.setTextAlignment(
                1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            item.setTextAlignment(2, Qt.AlignmentFlag.AlignCenter)
            item.setTextAlignment(3, Qt.AlignmentFlag.AlignCenter)
            item.setData(0, Qt.ItemDataRole.UserRole, "DIR" if is_dir else "FILE")
            item.setData(1, Qt.ItemDataRole.UserRole, e["name"])
            item.setData(2, Qt.ItemDataRole.UserRole, -1 if is_dir else e["size"])
            if e["is_link"] and e["target"]:
                item.setToolTip(0, _TF("Символічне посилання → {0}", e["target"]))
            items.append(item)
        tree.addTopLevelItems(items)
        tree.setSortingEnabled(True)
        tree.sortByColumn(sort_col, sort_order)
        for it in items:
            if it.data(1, Qt.ItemDataRole.UserRole) in selected:
                it.setSelected(True)
        tree.verticalScrollBar().setValue(scroll)
        tree.setUpdatesEnabled(True)
        self._update_actions_state()
        if getattr(self, "_reveal_name", None):
            self._select_reveal()

    def _update_actions_state(self):
        sel = [
            i
            for i in self.remote_tree.selectedItems()
            if i.data(1, Qt.ItemDataRole.UserRole) != ".."
        ]
        has = bool(sel) and self._fs is not None
        one = len(sel) == 1 and self._fs is not None
        for b in (self.btn_download, self.btn_delete):
            b.setEnabled(has)
        for b in (self.btn_rename, self.btn_chmod, self.btn_copy_path):
            b.setEnabled(one)

    # ----------------------- нові дії панелі «Швидкі дії» -----------------------
    def _sel_one(self):
        sel = [
            i
            for i in self.remote_tree.selectedItems()
            if i.data(1, Qt.ItemDataRole.UserRole) != ".."
        ]
        if len(sel) != 1:
            return None
        return (
            sel[0].data(1, Qt.ItemDataRole.UserRole),
            sel[0].data(0, Qt.ItemDataRole.UserRole),
            sel[0].text(2),
        )

    def act_rename(self):
        s = self._sel_one()
        if s:
            self.ctx_rename(s[0])

    def act_copy_path(self):
        s = self._sel_one()
        if s:
            self.ctx_copy_path(s[0])

    def act_chmod(self):
        s = self._sel_one()
        if s:
            self.ctx_chmod(s[0], s[1] == "DIR", s[2] or "0644")

    def ctx_chmod(self, name, is_dir=False, perm="0644"):
        path = self.remote_join(self.current_remote_dir, name)
        if not self._guard_remote_path(path, _T("змінити права для")):
            return
        dlg = ChmodDialog(self, name, perm, is_dir)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.mode():
            return
        mode, recursive = dlg.mode(), dlg.recursive.isChecked() and is_dir

        def work(sftp, ssh):
            if recursive:
                i, o, e = ssh.exec_command(f"chmod -R {mode} {shlex.quote(path)}")
                err = e.read().decode("utf-8", errors="replace").strip()
                if o.channel.recv_exit_status() != 0:
                    raise RuntimeError(err or _T("chmod завершився з помилкою"))
            else:
                sftp.chmod(path, int(mode, 8))

        def err(e):
            if ("ermission" in e or "not permitted" in e) and QMessageBox.question(
                self,
                _T("Немає прав"),
                _T("Недостатньо прав змінити права. Спробувати через sudo?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            ) == QMessageBox.StandardButton.Yes:
                cmd = f"chmod {'-R ' if recursive else ''}{mode} {shlex.quote(path)}"
                self.sudo_async(
                    cmd,
                    lambda c, o: (
                        self.load_remote_files(self.current_remote_dir),
                        None if c == 0 else self.log(_TF("[ПОМИЛКА] {0}", o.strip())),
                    ),
                )
            else:
                QMessageBox.critical(self, _T("Помилка"), e)

        self.fs_submit(
            work,
            on_ok=lambda _: (
                self.log(_TF("[УСПІХ] Права {0}: {1}", name, mode)),
                self.load_remote_files(self.current_remote_dir),
            ),
            on_err=err,
        )

    def act_search(self):
        if not self.ssh_client:
            return
        FileSearchDialog(self).exec()

    def reveal_path(self, path):
        """Перейти до папки файлу й виділити його."""
        self._reveal_name = posixpath.basename(path.rstrip("/"))
        parent = posixpath.dirname(path.rstrip("/")) or "/"
        self.tab_widget.setCurrentIndex(0)
        if parent == self.current_remote_dir:
            self._select_reveal()
        else:
            self.load_remote_files(parent, sync_terminal=True)

    def _select_reveal(self):
        name = getattr(self, "_reveal_name", None)
        if not name:
            return
        self._reveal_name = None
        for i in range(self.remote_tree.topLevelItemCount()):
            it = self.remote_tree.topLevelItem(i)
            if it.data(1, Qt.ItemDataRole.UserRole) == name:
                self.remote_tree.clearSelection()
                it.setSelected(True)
                self.remote_tree.scrollToItem(it)
                break

    def act_terminal_here(self):
        if (
            self._terminal_cwd
            and self._terminal_cwd != self.current_remote_dir
            and not self._terminal_busy
        ):
            self._sync_terminal_cd(self.current_remote_dir)
        self.term_tabs.setCurrentWidget(self.terminal_view)
        self.terminal_view.setFocus()

    def act_metrics(self):
        name = self._conn_profile_name
        if not name:
            QMessageBox.information(
                self,
                _T("Метрики"),
                _T(
                    "Збережіть підключення як профіль («Зберегти як профіль…»), "
                    "щоб збирати й дивитись метрики пристрою."
                ),
            )
            return
        self.show_metrics_requested.emit(name)

    def act_board_serial(self):
        name = self._conn_profile_name
        if not name:
            QMessageBox.information(
                self,
                "Serial",
                _T(
                    "Збережіть підключення як профіль («Зберегти як профіль…») — "
                    "Serial-монітор підключається до плати за профілем."
                ),
            )
            return
        self.serial_requested.emit(name)

    # ------------------------------ закладки ------------------------------
    def _bookmark_key(self):
        return (
            self._conn_profile_name
            or f"{self.user_input.text().strip()}@{self.host_input.text().strip()}"
        )

    def _build_bookmarks_menu(self):
        menu = self.bookmarks_menu
        menu.clear()
        key = self._bookmark_key()
        marks = list((settings.get("bookmarks") or {}).get(key, []))
        cur = self.current_remote_dir
        a_add = menu_action(_TF("➕ Додати поточну папку ({0})", cur), menu)
        a_add.setEnabled(cur not in marks)
        a_add.triggered.connect(lambda: self._add_bookmark(cur))
        menu.addAction(a_add)
        if marks:
            menu.addSeparator()
        for p in marks:
            a = menu_action("📁 " + p, menu)
            a.triggered.connect(
                lambda _=False, path=p: self.load_remote_files(path, sync_terminal=True)
            )
            menu.addAction(a)
        if marks:
            menu.addSeparator()
            rm = menu.addMenu(FIF.DELETE.icon(), plain(_T("🗑 Видалити закладку")))
            for p in marks:
                ra = QAction(p, rm)
                ra.triggered.connect(
                    lambda _=False, path=p: self._remove_bookmark(path)
                )
                rm.addAction(ra)

    def _add_bookmark(self, path):
        data = dict(settings.get("bookmarks") or {})
        key = self._bookmark_key()
        data[key] = list(data.get(key, [])) + [path]
        settings.put(bookmarks=data)
        self.log(_TF("[УСПІХ] Закладку додано: {0}", path))

    def _remove_bookmark(self, path):
        data = dict(settings.get("bookmarks") or {})
        key = self._bookmark_key()
        data[key] = [p for p in data.get(key, []) if p != path]
        settings.put(bookmarks=data)

    def on_remote_item_double_click(self, item, column):
        file_type = item.data(0, Qt.ItemDataRole.UserRole)
        raw_name = item.data(1, Qt.ItemDataRole.UserRole)

        if raw_name == "..":
            new_path = posixpath.dirname(self.current_remote_dir.rstrip("/"))
            self.load_remote_files(new_path if new_path else "/", sync_terminal=True)
        elif file_type == "DIR":
            new_path = self.remote_join(self.current_remote_dir, raw_name)
            self.load_remote_files(new_path, sync_terminal=True)
        elif file_type == "FILE":
            remote_file_path = self.remote_join(self.current_remote_dir, raw_name)
            self.open_editor(remote_file_path)

    # ------------------ КОНТЕКСТНЕ МЕНЮ ТА SUDO NANO ------------------
    def show_context_menu(self, position):
        if not self.sftp_client:
            return

        item = self.remote_tree.itemAt(position)
        menu = QMenu(self)

        action_new_file = menu_action(_T("📄 Новий файл"), self)
        action_new_dir = menu_action(_T("📁 Нова папка"), self)
        action_new_file.triggered.connect(self.ctx_create_file)
        action_new_dir.triggered.connect(self.ctx_create_dir)

        menu.addAction(action_new_file)
        menu.addAction(action_new_dir)

        if item:
            raw_name = item.data(1, Qt.ItemDataRole.UserRole)
            file_type = item.data(0, Qt.ItemDataRole.UserRole)

            if raw_name != "..":
                menu.addSeparator()

                if file_type == "DIR":
                    action_dl_dir = menu_action(_T("⬇️ Скачати папку"), self)
                    action_dl_dir.triggered.connect(
                        lambda: self.download_folder(raw_name)
                    )
                    menu.addAction(action_dl_dir)
                    menu.addSeparator()

                if file_type == "FILE":
                    action_dl_file = menu_action(_T("⬇️ Скачати файл"), self)
                    action_dl_file.triggered.connect(self.download_file)
                    menu.addAction(action_dl_file)
                    action_edit = menu_action(
                        _T(
                            "📝 Редагувати (nano-редактор, запис через sudo при потребі)"
                        ),
                        self,
                    )
                    action_edit.triggered.connect(
                        lambda: self.open_file_sudo_nano(raw_name)
                    )
                    menu.addAction(action_edit)
                    action_sudo_nano = menu_action(
                        _T("⌨️ Відкрити в терміналі: sudo nano"), self
                    )
                    action_sudo_nano.triggered.connect(
                        lambda: self.open_interactive_terminal(
                            "sudo nano "
                            + shlex.quote(
                                self.remote_join(self.current_remote_dir, raw_name)
                            )
                        )
                    )
                    menu.addAction(action_sudo_nano)
                    menu.addSeparator()

                action_rename = menu_action(_T("✏️ Перейменувати"), self)
                action_copy_path = menu_action(_T("📋 Скопіювати шлях"), self)
                action_delete = menu_action(_T("🗑️ Видалити"), self)

                action_rename.triggered.connect(lambda: self.ctx_rename(raw_name))
                action_copy_path.triggered.connect(lambda: self.ctx_copy_path(raw_name))
                action_delete.triggered.connect(self.delete_remote_item)

                menu.addAction(action_rename)
                menu.addAction(action_copy_path)
                action_chmod = menu_action(_T("🔐 Права доступу…"), self)
                action_chmod.triggered.connect(
                    lambda: self.ctx_chmod(
                        raw_name, file_type == "DIR", item.text(2) or "0644"
                    )
                )
                menu.addAction(action_chmod)
                menu.addAction(action_delete)

        menu.exec(self.remote_tree.viewport().mapToGlobal(position))

    def open_file_sudo_nano(self, filename):
        if not self.sftp_client:
            QMessageBox.warning(
                self, _T("Увага"), _T("Спочатку підключіться до сервера!")
            )
            return

        remote_path = self.remote_join(self.current_remote_dir, filename)

        try:
            self.open_editor(remote_path)
            self.load_remote_files(self.current_remote_dir)
        except Exception as e:
            QMessageBox.critical(
                self, _T("Помилка"), _TF("Не вдалося відкрити файл: {0}", e)
            )

    def ctx_create_file(self):
        name, ok = QInputDialog.getText(self, _T("Новий файл"), _T("Назва файлу:"))
        if not (ok and name.strip()):
            return
        path = self.remote_join(self.current_remote_dir, name.strip())
        if not self._guard_remote_path(path, _T("створити файл за шляхом")):
            return

        def work(sftp, ssh):
            sftp.open(path, "w").close()
            sftp.chmod(path, 0o644)

        def err(_e):
            # Немає прав на запис у каталог (напр. /etc/systemd/system) — створюємо через sudo.
            q = shlex.quote(path)
            self.sudo_async(
                f"sh -c {shlex.quote('touch ' + q + ' && chmod 644 ' + q)}",
                lambda c, o: (
                    self.load_remote_files(self.current_remote_dir),
                    None
                    if c == 0
                    else QMessageBox.critical(self, _T("Помилка"), o.strip()),
                ),
            )

        self.fs_submit(
            work,
            on_ok=lambda _: self.load_remote_files(self.current_remote_dir),
            on_err=err,
        )

    def ctx_create_dir(self):
        name, ok = QInputDialog.getText(self, _T("Нова папка"), _T("Назва папки:"))
        if not (ok and name.strip()):
            return
        path = self.remote_join(self.current_remote_dir, name.strip())
        if not self._guard_remote_path(path, _T("створити папку за шляхом")):
            return

        def work(sftp, ssh):
            sftp.mkdir(path)
            sftp.chmod(path, 0o755)

        def err(e):
            if (
                "ermission" in e
                and QMessageBox.question(
                    self,
                    _T("Немає прав"),
                    _T("Недостатньо прав створити папку тут. Спробувати через sudo?"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                == QMessageBox.StandardButton.Yes
            ):
                self.sudo_async(
                    f"mkdir -p {shlex.quote(path)}",
                    lambda c, o: (
                        self.load_remote_files(self.current_remote_dir),
                        None if c == 0 else self.log(_TF("[ПОМИЛКА] {0}", o.strip())),
                    ),
                )
            else:
                QMessageBox.critical(self, _T("Помилка"), e)

        self.fs_submit(
            work,
            on_ok=lambda _: self.load_remote_files(self.current_remote_dir),
            on_err=err,
        )

    def ctx_rename(self, old_name):
        new_name, ok = QInputDialog.getText(
            self, _T("Перейменування"), _T("Нова назва:"), text=old_name
        )
        if not (ok and new_name.strip() and new_name != old_name):
            return
        old_path = self.remote_join(self.current_remote_dir, old_name)
        new_path = self.remote_join(self.current_remote_dir, new_name.strip())
        if not self._guard_remote_path(
            old_path, _T("перейменувати")
        ) or not self._guard_remote_path(new_path, _T("перейменувати у")):
            return
        self.fs_submit(
            lambda sftp, ssh: sftp.rename(old_path, new_path),
            on_ok=lambda _: self.load_remote_files(self.current_remote_dir),
            on_err=lambda e: QMessageBox.critical(self, _T("Помилка"), e),
        )

    def ctx_copy_path(self, name):
        path = self.remote_join(self.current_remote_dir, name)
        QApplication.clipboard().setText(path)
        self.log(_TF("[СИСТЕМА] Скопійовано: {0}", path))

    def terminal_send_line(self, cmd):
        """Виконати команду в терміналі так, ніби її надруковано (швидкі команди, меню)."""
        if (
            not self.ssh_client
            or not self.terminal_thread
            or not self.terminal_thread.isRunning()
        ):
            self.log(
                _T(
                    "[ПОМИЛКА] Немає активної SSH-сесії. Спочатку підключіться до сервера!"
                )
            )
            return
        self.term_tabs.setCurrentWidget(self.terminal_view)
        self._terminal_busy = True
        self.terminal_thread.send_input("\x15" + cmd + "\r")
        self.terminal_view.setFocus()

    def terminal_ready(self):
        return bool(
            self.ssh_client
            and self.terminal_thread
            and self.terminal_thread.isRunning()
        )

    def terminal_insert(self, cmd, run=False):
        """Вставити текст у термінал (Ctrl+U спершу очищає рядок); run — одразу натиснути Enter."""
        if not self.terminal_ready():
            return False
        self.term_tabs.setCurrentWidget(self.terminal_view)
        cmd = cmd.replace("\r\n", "\n")
        if run:
            self._terminal_busy = True
            self.terminal_thread.send_input("\x15" + cmd.replace("\n", "\r") + "\r")
        else:
            # багаторядковий текст без запуску: bracketed paste, щоб оболонка не виконала рядки по одному
            body = cmd if "\n" not in cmd else "\x1b[200~" + cmd + "\x1b[201~"
            self.terminal_thread.send_input("\x15" + body)
        self.terminal_view.setFocus()
        return True

    def execute_macro_command(self, cmd):
        self.terminal_send_line(cmd)

    def _daemon_reload(self):
        """Пункт меню «Система»: перечитати unit-файли systemd у терміналі пристрою (як стара кнопка)."""
        self.execute_macro_command("sudo systemctl daemon-reload")

    def open_interactive_terminal(self, command):
        """nano / sudo nano / vim / htop ... тепер працюють просто в головному терміналі."""
        self.terminal_send_line(command)

    def send_terminal_interrupt(self):
        if self.terminal_thread and self.terminal_thread.isRunning():
            self.terminal_thread.interrupt()

    def clear_console(self):
        self.terminal_view.clear_scrollback()

    def _get_sudo_password(self):
        """Пароль для sudo: з профілю, з кешу сесії або через діалог (None — скасовано)."""
        pw = self.pass_input.text()
        if pw:
            return pw
        if self._sudo_pw_cache:
            return self._sudo_pw_cache
        dialog = SudoPasswordDialog(
            self, "[sudo] password for user:", self.connected_user or ""
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        self._sudo_pw_cache = dialog.password()
        return self._sudo_pw_cache

    def run_sudo_command(self, cmd):
        """
        Синхронна sudo-операція для службових функцій.
        Якщо пароль не заданий у профілі — показуємо нормальний діалог.
        """
        if not self.ssh_client:
            raise ConnectionError("SSH connection is not active")

        sudo_pass = self._get_sudo_password()
        if sudo_pass is None:
            raise RuntimeError(_T("Введення sudo-пароля скасовано"))

        # без pty: пароль sudo — лише у stdin каналу, не в argv (інакше його видно в `ps` на платі);
        # `exec </dev/null` — щоб непрочитаний пароль не став stdin самої команди
        stdin, stdout, stderr = self.ssh_client.exec_command(sudo_wrap("exec </dev/null\n" + cmd))
        try:  # швидка команда може завершитись до запису stdin
            stdin.write(build_payload(sudo_pass, True, None))
            stdin.flush()
            stdin.channel.shutdown_write()
        except OSError:
            pass
        exit_code = stdout.channel.recv_exit_status()
        secrets = stream_secrets(sudo_pass, True)
        out = scrub(stdout.read().decode("utf-8", errors="replace"), secrets).strip()
        err = scrub(stderr.read().decode("utf-8", errors="replace"), secrets).strip()
        return exit_code, out, err

    def grant_remote_permissions(self, remote_dir):
        if not self._guard_remote_path(remote_dir, _T("рекурсивно змінити права для")):
            return False

        user = self.connected_user
        if not user:
            QMessageBox.critical(
                self,
                _T("Помилка безпеки"),
                _T(
                    "Не вдалося визначити користувача активного SSH-з'єднання. "
                    "Зміну власника скасовано, щоб не призначити його помилково."
                ),
            )
            return False

        reply = QMessageBox.question(
            self,
            "Permission Denied",
            _TF(
                "Немає прав на запис у: {0}\n\nБуде виконано (тільки в межах цієї папки, без переходу на інші змонтовані диски):\n  • власник → {1}:{2}\n  • папки → 755, файли → 644 (окрім .sh/.py/.exe/.bat → 755)\n\nПродовжити через sudo?",
                remote_dir,
                user,
                user,
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False

        q_user = shlex.quote(user)
        q_dir = shlex.quote(remote_dir)

        chown_cmd = f"find {q_dir} -xdev -exec chown {q_user}:{q_user} {{}} +"
        chmod_dirs_cmd = f"find {q_dir} -xdev -type d -exec chmod 755 {{}} +"
        chmod_scripts_cmd = (
            f"find {q_dir} -xdev -type f "
            f"\\( -name '*.sh' -o -name '*.py' -o -name '*.exe' -o -name '*.bat' \\) "
            f"-exec chmod 755 {{}} +"
        )
        chmod_other_files_cmd = (
            f"find {q_dir} -xdev -type f "
            f"! \\( -name '*.sh' -o -name '*.py' -o -name '*.exe' -o -name '*.bat' \\) "
            f"-exec chmod 644 {{}} +"
        )

        full_cmd = f"{chown_cmd} && {chmod_dirs_cmd} && {chmod_scripts_cmd} && {chmod_other_files_cmd}"
        code, out, err = self.run_sudo_command(full_cmd)
        if code == 0:
            self.log(_TF("[СИСТЕМА] Права успішно надано на {0}", remote_dir))
            return True

        QMessageBox.critical(self, _T("Помилка"), err)
        return False

    def create_systemd_service(self):
        if not self.ssh_client:
            QMessageBox.warning(
                self, _T("Увага"), _T("Спочатку підключіться до сервера!")
            )
            return
        from .service_wizard import ServiceWizardDialog

        dlg = ServiceWizardDialog(
            self, self.current_remote_dir, self.user_input.text().strip()
        )
        if dlg.exec() != ServiceWizardDialog.DialogCode.Accepted:
            return
        self.service_panel.install_unit(dlg.get_result())

    def _show_transfer(self, title):
        self.transfer_status.setText(title)
        self.transfer_status.show()
        self.transfer_progress.setValue(0)
        self.transfer_progress.show()
        self.transfer_speed_label.setText(_T("Підготовка…"))
        self.transfer_speed_label.show()

    def _finish_transfer(self, thread, success, message):
        if thread in self.transfer_threads:
            self.transfer_threads.remove(thread)
        self.transfer_status.setText(message)
        self.transfer_progress.setValue(
            100 if success else self.transfer_progress.value()
        )
        self.transfer_speed_label.setText(
            _T("Готово") if success else _T("Передачу перервано")
        )
        QTimer.singleShot(2500, self._hide_transfer)
        if success:
            self.load_remote_files(self.current_remote_dir)
        try:
            thread.deleteLater()
        except Exception:
            pass

    def _hide_transfer(self):
        self.transfer_status.hide()
        self.transfer_progress.hide()
        self.transfer_speed_label.hide()

    def _transfer_progress(self, transferred, total, speed, filename):
        if total > 0:
            percent = int((transferred / total) * 100)
            self.transfer_progress.setValue(max(0, min(100, percent)))
            self.transfer_status.setText(
                f"{filename} — {self._format_bytes(transferred)} / {self._format_bytes(total)}"
            )
        else:
            self.transfer_status.setText(filename)
        self.transfer_speed_label.setText(_TF("{0}/с", self._format_bytes(speed)))

    @staticmethod
    def _format_bytes(value):
        value = float(value or 0)
        units = ("B", "KB", "MB", "GB", "TB")
        for unit in units:
            if value < 1024 or unit == units[-1]:
                return f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.1f} TB"

    def _start_transfer(self, mode, local_path, remote_path, label):
        if not self.ssh_client or not self.sftp_client:
            QMessageBox.warning(
                self, _T("Увага"), _T("Немає активного SSH/SFTP з'єднання!")
            )
            return

        self._show_transfer(label)
        thread = TransferThread(self.ssh_client, mode, local_path, remote_path)
        self.transfer_threads.append(thread)
        thread.progress_signal.connect(self._transfer_progress)
        thread.log_signal.connect(self.log)
        thread.connection_lost.connect(lambda msg: self.handle_connection_loss(msg))
        thread.finished_signal.connect(
            lambda ok, msg, t=thread: self._finish_transfer(t, ok, msg)
        )
        thread.start()

    def upload_file(self, local_path=None):
        if not self.sftp_client:
            return

        if not local_path:
            local_path, _ = QFileDialog.getOpenFileName(
                self, _T("Оберіть файл для завантаження")
            )
        if not local_path:
            return

        filename = os.path.basename(local_path)
        remote_path = self.remote_join(self.current_remote_dir, filename)

        if not self._guard_remote_path(remote_path, _T("завантажити файл у")):
            return

        self._start_transfer(
            "upload", local_path, remote_path, _TF("⬆️ Завантаження: {0}", filename)
        )

    def upload_folder(self, local_folder=None):
        if not self.sftp_client:
            return

        if not local_folder:
            local_folder = QFileDialog.getExistingDirectory(
                self, _T("Оберіть папку для завантаження")
            )
        if not local_folder:
            return

        folder_name = os.path.basename(local_folder)
        remote_target_dir = self.remote_join(self.current_remote_dir, folder_name)

        if not self._guard_remote_path(remote_target_dir, _T("завантажити папку у")):
            return

        self._show_transfer(_TF("⬆️ Завантаження папки: {0}", folder_name))
        thread = TransferThread(
            self.ssh_client, "upload_dir", local_folder, remote_target_dir
        )
        self.transfer_threads.append(thread)
        thread.progress_signal.connect(self._transfer_progress)
        thread.log_signal.connect(self.log)
        thread.connection_lost.connect(lambda msg: self.handle_connection_loss(msg))
        thread.finished_signal.connect(
            lambda ok, msg, t=thread: self._finish_transfer(t, ok, msg)
        )
        thread.start()

    def download_file(self):
        selected = [
            i
            for i in self.remote_tree.selectedItems()
            if i.data(1, Qt.ItemDataRole.UserRole) != ".."
        ]
        if not selected:
            QMessageBox.warning(
                self, _T("Увага"), _T("Оберіть файл або папку для скачування!")
            )
            return

        item = selected[0]
        kind = item.data(0, Qt.ItemDataRole.UserRole)
        name = item.data(1, Qt.ItemDataRole.UserRole)
        remote_path = self.remote_join(self.current_remote_dir, name)

        if kind == "DIR":
            self.download_folder(name)
            return

        local_path, _ = QFileDialog.getSaveFileName(
            self, _T("Зберегти файл як..."), name
        )
        if local_path:
            self._start_transfer(
                "download", local_path, remote_path, _TF("⬇️ Скачування: {0}", name)
            )

    def download_folder(self, folder_name):
        """Скачує цілу папку (рекурсивно) з сервера з загальним прогресом."""
        if not self.ssh_client:
            return
        dest_parent = QFileDialog.getExistingDirectory(
            self, _TF("Куди скачати папку «{0}»?", folder_name)
        )
        if not dest_parent:
            return
        local_dir = os.path.join(dest_parent, folder_name)
        if os.path.exists(local_dir):
            r = QMessageBox.question(
                self,
                _T("Папка вже існує"),
                _TF(
                    "«{0}» вже існує.\nПродовжити та перезаписати файли з однаковими іменами?",
                    local_dir,
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                return
        remote_dir = self.remote_join(self.current_remote_dir, folder_name)
        self._start_transfer(
            "download_dir",
            local_dir,
            remote_dir,
            _TF("⬇️ Скачування папки: {0}", folder_name),
        )

    # ---------------- Перенесення файлів/папок (drag & drop) ----------------
    def apply_settings(self):
        """Застосовує тему/кольори/шрифт консолі з налаштувань до цієї вкладки."""
        if theme_changed(self):
            self._apply_icons()
        try:
            ansi_mod.set_theme_colors(
                settings.get("console_fg"), settings.get("console_bg")
            )
            self.console.setStyleSheet(terminal_style())
            f = QFont(settings.get("console_font"))
            f.setPointSize(max(8, int(settings.get("console_font_size") * 0.75)))
            self.console.setFont(f)
            self.terminal_view.apply_settings()
            if self.ansi_console:
                self.ansi_console._reset_state()
            self.remote_tree.HOLD_MS = int(settings.get("hold_seconds")) * 1000
        except Exception:
            pass

    def _on_hold_hint(self, text):
        if text:
            self.hold_hint.set(plain(text), "success")
            self.hold_hint.show()
        else:
            self.hold_hint.hide()

    def on_move_requested(self, names, target_name):
        if not self.sftp_client or self._connection_loss_handled:
            return
        cur = self.current_remote_dir.rstrip("/") or "/"
        if target_name == "..":
            target_dir = posixpath.dirname(cur) or "/"
        else:
            target_dir = self.remote_join(cur, target_name)

        pairs = []
        for n in names:
            src = self.remote_join(cur, n)
            dst = self.remote_join(target_dir, n)
            if src == dst:
                continue
            if target_dir == src or target_dir.startswith(src.rstrip("/") + "/"):
                self.log(_TF("[ПОМИЛКА] Не можна перемістити «{0}» саму в себе.", n))
                continue
            if not self._guard_remote_path(
                src, _T("перемістити")
            ) or not self._guard_remote_path(dst, _T("перемістити в")):
                return
            pairs.append((src, dst))
        if not pairs:
            return

        self.log(
            _TF("[СИСТЕМА] Переміщення {0} елемент(ів) → {1}", len(pairs), target_dir)
        )
        thread = RemoteMoveThread(self.ssh_client, pairs)
        self._move_thread = thread
        thread.connection_lost.connect(lambda msg: self.handle_connection_loss(msg))
        thread.finished_signal.connect(self._on_move_finished)
        thread.start()

    def _on_move_finished(self, results):
        ok = [r for r in results if r[2] == "ok"]
        perm = [r for r in results if r[2] == "perm"]
        bad = [r for r in results if r[2] in ("exists", "error")]
        for src, dst, st, msg in bad:
            self.log(_TF("[ПОМИЛКА] {0}: {1}", posixpath.basename(src), msg))
        if ok:
            self.log(_TF("[УСПІХ] Переміщено: {0}", len(ok)))

        if perm:
            names = ", ".join(posixpath.basename(r[0]) for r in perm[:5])
            r = QMessageBox.question(
                self,
                _T("Немає прав"),
                _TF(
                    "Недостатньо прав, щоб перемістити: {0}.\nСпробувати через sudo?",
                    names,
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if r == QMessageBox.StandardButton.Yes:
                for src, dst, _, _ in perm:
                    try:
                        code, out, err = self.run_sudo_command(
                            f"mv -n -- {shlex.quote(src)} {shlex.quote(dst)}"
                        )
                        if code == 0:
                            self.log(
                                _TF(
                                    "[УСПІХ] (sudo) Переміщено: {0}",
                                    posixpath.basename(src),
                                )
                            )
                        else:
                            self.log(
                                _TF(
                                    "[ПОМИЛКА] sudo mv {0}: {1}",
                                    posixpath.basename(src),
                                    err or out,
                                )
                            )
                    except Exception as e:
                        self.log(_TF("[ПОМИЛКА] sudo mv: {0}", e))
        self.load_remote_files(self.current_remote_dir)

    def run_remote_sh(self):
        if not self.ssh_client:
            QMessageBox.warning(
                self, _T("Увага"), _T("Спочатку підключіться до сервера!")
            )
            return

        script_name = None
        selected = self.remote_tree.selectedItems()

        if selected and selected[0].data(0, Qt.ItemDataRole.UserRole) == "FILE":
            raw_filename = selected[0].data(1, Qt.ItemDataRole.UserRole)
            if raw_filename.endswith(".sh"):
                script_name = raw_filename

        if not script_name:
            sh_files = [
                f.filename
                for f in self.sftp_client.listdir_attr(self.current_remote_dir)
                if not str(f.st_mode).startswith("d") and f.filename.endswith(".sh")
            ]
            if not sh_files:
                QMessageBox.warning(
                    self, _T("Увага"), _T("В поточній папці немає .sh файлів!")
                )
                return

            item, ok = QInputDialog.getItem(
                self, _T("Вибір .sh скрипта"), _T("Скрипт:"), sh_files, 0, False
            )
            if ok and item:
                script_name = item
            else:
                return

        exec_dialog = ScriptExecutionDialog(self, script_name)
        self.runner_thread = ScriptRunnerThread(
            self.ssh_client, self.current_remote_dir, script_name
        )

        self.runner_thread.log_signal.connect(exec_dialog.append_log)
        self.runner_thread.log_signal.connect(self.log)
        self.runner_thread.finished_signal.connect(exec_dialog.set_finished)
        self.runner_thread.finished_signal.connect(
            lambda: self.load_remote_files(self.current_remote_dir)
        )

        self.runner_thread.start()
        exec_dialog.exec()

    def delete_remote_item(self):
        selected = self.remote_tree.selectedItems()
        items_to_delete = [
            i for i in selected if i.data(1, Qt.ItemDataRole.UserRole) != ".."
        ]
        if not items_to_delete:
            return

        if len(items_to_delete) == 1:
            msg = _TF(
                "Видалити '{0}'?", items_to_delete[0].data(1, Qt.ItemDataRole.UserRole)
            )
        else:
            msg = _TF("Видалити обрані елементи ({0} шт.)?", len(items_to_delete))
        if (
            QMessageBox.question(
                self,
                _T("Видалення"),
                msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return

        targets = []
        for item in items_to_delete:
            name = item.data(1, Qt.ItemDataRole.UserRole)
            kind = item.data(0, Qt.ItemDataRole.UserRole)
            path = self.remote_join(self.current_remote_dir, name)
            if self._guard_remote_path(path, _T("видалити")):
                targets.append((name, kind, path))
        if not targets:
            return

        def work(sftp, ssh):
            failed = []
            for name, kind, path in targets:
                try:
                    if kind == "DIR":
                        i, o, e = ssh.exec_command(f"rm -rf {shlex.quote(path)}")
                        err = e.read().decode("utf-8", errors="replace").strip()
                        if o.channel.recv_exit_status() != 0:
                            raise RuntimeError(err or _T("rm завершився з помилкою"))
                    else:
                        sftp.remove(path)
                except Exception as ex:
                    failed.append((name, kind, path, str(ex)))
            return failed

        self.log(_TF("[СИСТЕМА] Видалення {0} елемент(ів)…", len(targets)))
        self.fs_submit(
            work,
            on_ok=lambda failed, n=len(targets): self._after_delete(failed, n),
            on_err=lambda e: self.log(_TF("[ПОМИЛКА] Видалення: {0}", e)),
        )

    def _after_delete(self, failed, total):
        perm = [f for f in failed if "ermission" in f[3]]
        other = [f for f in failed if "ermission" not in f[3]]
        for name, _, _, err in other:
            self.log(_TF("[ПОМИЛКА] {0}: {1}", name, err))
        ok = total - len(failed)
        if ok:
            self.log(_TF("[УСПІХ] Видалено: {0}", ok))
        self.load_remote_files(self.current_remote_dir)
        if perm:
            names = ", ".join(f[0] for f in perm[:5])
            if (
                QMessageBox.question(
                    self,
                    _T("Немає прав"),
                    _TF(
                        "Недостатньо прав, щоб видалити: {0}.\nСпробувати через sudo?",
                        names,
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                == QMessageBox.StandardButton.Yes
            ):
                cmd = "rm -rf " + " ".join(shlex.quote(f[2]) for f in perm)

                def done(code, out):
                    self.log(
                        _T("[УСПІХ] (sudo) Видалено")
                        if code == 0
                        else _TF("[ПОМИЛКА] sudo rm: {0}", out.strip())
                    )
                    self.load_remote_files(self.current_remote_dir)

                self.sudo_async(cmd, done)

    def log(self, text):
        """Службові повідомлення менеджера (не сирий вивід термінала) -
        кольорові, завжди з нового рядка, як системні рядки в реальних клієнтах."""
        if not text or self._gone():
            return

        low = text.lower()
        kind = "dim"
        if (
            text.startswith(_T("[ПОМИЛКА"))
            or "connection lost" in low
            or _T("[безпека]") in low
        ):
            kind = "err"
        elif (
            text.startswith(_T("[УСПІХ"))
            or _T("відновлено") in low
            or _T("підключено") in low
        ):
            kind = "ok"
        elif text.startswith(_T("[СИСТЕМА")):
            kind = "info"
        elif text.startswith("[RECONNECT"):
            kind = "warn"
        # журнал має тло консолі (налаштовується окремо від теми) — палітру беремо під його яскравість
        light_console = (
            QColor(settings.get("console_bg") or "#000000").lightness() > 128
        )
        palette = KIND_COLORS_LIGHT if light_console else KIND_COLORS_DARK
        color = palette[kind]

        if self.ansi_console:
            self.ansi_console.write_system_line(text, color=color)
        else:
            self.console.append(text)

        # Помилки не губимо: якщо відкрито вкладку "Термінал" — позначаємо "Журнал".
        try:
            if kind == "err" and self.term_tabs.currentWidget() is not self.console:
                self.term_tabs.setTabText(1, _T("Журнал") + " •")
        except Exception:
            pass


def _dot_icon(col):
    """Кругла кольорова позначка стану вкладки підключення (замість емодзі-кружечків)."""
    size, dpr = 12, 2
    pm = QPixmap(QSize(size * dpr, size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(col))
    p.drawEllipse(QRectF(2, 2, size - 4, size - 4))
    p.end()
    return QIcon(pm)


class SshWorkspace(QMainWindow):
    """SSH-робоче середовище: Dashboard + метрики + кілька незалежних SSH-підключень.

    Вбудовується в головне вікно програми як сторінка (Qt.WindowType.Widget). Живе весь час роботи
    програми, тож моніторинг груп і збір метрик працюють, навіть коли відкрито інший розділ."""

    activate_requested = pyqtSignal()  # попросити оболонку показати SSH-розділ
    serial_requested = pyqtSignal(
        str
    )  # профіль → Serial-монітор у режимі «порт плати по SSH»

    def __init__(self, notifier=None):
        super().__init__()
        self.global_palette = None  # головне вікно підставляє спільний пошук (Ctrl+K)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setWindowTitle("SSH & SFTP manager")

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        # Ліворуч — бічна панель профілів, праворуч — вкладки
        self.sidebar = ProfileSidebar()
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.addWidget(self.sidebar)
        self.split.addWidget(self.tabs)
        self.split.setStretchFactor(0, 0)
        self.split.setStretchFactor(1, 1)
        self.split.setChildrenCollapsible(False)
        w = int(settings.get("sidebar_width") or 290)
        self.split.setSizes([w, max(600, 1400 - w)])
        self.sidebar.setMinimumWidth(220)
        self.sidebar.setVisible(bool(settings.get("sidebar_visible")))
        self.split.splitterMoved.connect(
            lambda *_: (
                settings.put(sidebar_width=self.sidebar.width())
                if self.sidebar.isVisible()
                else None
            )
        )
        self.setCentralWidget(self.split)

        corner = TransparentPushButton(FIF.ADD, _T("Нове підключення"))
        corner.setToolTip(_T("Нова вкладка підключення (Ctrl+T)"))
        corner.clicked.connect(lambda: self.new_connection_tab())
        self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)

        # Кнопка у лівому куті: сховати / показати бічну панель профілів
        self.btn_sidebar = TransparentToolButton(FIF.PAGE_LEFT)
        self.btn_sidebar.clicked.connect(lambda: self.toggle_sidebar())
        self.tabs.setCornerWidget(self.btn_sidebar, Qt.Corner.TopLeftCorner)

        self.store = MetricsStore(
            data_file("metrics.db"),
            retention_days=int(settings.get("metrics_retention_days") or 30),
        )
        self._own_notifier = notifier is None
        self.notifier = notifier if notifier is not None else Notifier(self)
        if self._own_notifier:
            self.notifier.open_requested.connect(self.show_dashboard)
        self._migrate_passwords()

        self.dashboard = GroupStatusPanel(
            SESSIONS_FILE, DEFAULT_GROUPS, NO_GROUP_LABEL, store=self.store
        )
        self.dashboard.open_profile.connect(self.open_profile_in_new_tab)
        self.dashboard.notify.connect(partial(self.notifier.show_message, source="ssh"))
        self.dashboard.notify.connect(self._badge_dashboard)
        self.dashboard.status_changed.connect(self.sidebar.set_status)
        self.tabs.addTab(self.dashboard, _T("Стан груп"))

        self.metrics = MetricsPanel(self.store, SESSIONS_FILE)
        self.dashboard.sample_added.connect(self.metrics.on_sample)
        self.dashboard.sample_added.connect(lambda _n: self.metrics._update_banner())
        self.metrics.collect_now.connect(lambda: self.dashboard.refresh())
        self.metrics.enable_monitoring.connect(
            lambda: self.dashboard.chk_monitor.setChecked(True)
        )
        self.tabs.addTab(self.metrics, _T("Метрики"))
        from .report_scheduler import ReportScheduler

        self.report_scheduler = ReportScheduler(self.store, SESSIONS_FILE, self)
        self.report_scheduler.message.connect(
            partial(self.notifier.show_message, source="ssh")
        )
        self.tabs.currentChanged.connect(self._on_top_tab)

        QShortcut(QKeySequence("Ctrl+B"), self, activated=self.toggle_sidebar)
        QShortcut(
            QKeySequence("Ctrl+T"), self, activated=lambda: self.new_connection_tab()
        )
        QShortcut(
            QKeySequence("Ctrl+W"),
            self,
            activated=lambda: self.close_tab(self.tabs.currentIndex()),
        )

        # налаштування програми тепер — окрема сторінка оболонки (shell/settings_page.py), див. show_settings()
        for i in (0, 1):
            self.tabs.tabBar().setTabButton(
                i, self.tabs.tabBar().ButtonPosition.RightSide, None
            )
            self.tabs.tabBar().setTabButton(
                i, self.tabs.tabBar().ButtonPosition.LeftSide, None
            )

        settings.changed.connect(self._apply_all)
        self._style_tabs()

        self.sidebar.hide_requested.connect(lambda: self.toggle_sidebar(False))
        self._update_sidebar_button()
        self.sidebar.open_requested.connect(self.open_profiles)
        self.sidebar.metrics_requested.connect(self.show_metrics_for)
        self.sidebar.check_requested.connect(self.dashboard.presence_tick)
        self.sidebar.data_changed.connect(
            lambda: self._on_sessions_changed(None, skip_sidebar=True)
        )

        # Легка перевірка доступності (лише TCP) — щоб кольорові крапки в списку профілів були актуальні
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(45_000)
        self._status_timer.timeout.connect(self._light_status_check)
        self._status_timer.start()
        QTimer.singleShot(1200, self.dashboard.presence_tick)

        self._open_queue_names = []
        self._open_queue_wait = None
        self.new_connection_tab()
        self.tabs.setCurrentIndex(2)

    def _migrate_passwords(self):
        try:
            n = profiles_io.migrate_plaintext_passwords()
            if n:
                self.notifier.show_message(
                    _T("🔐 Паролі захищено"),
                    _TF(
                        "{0} паролів перенесено з файлу в системне сховище ({1}).",
                        n,
                        secrets_store.backend_name(),
                    ),
                    "info",
                )
        except Exception:
            pass

    def _light_status_check(self):
        if not self.dashboard.chk_monitor.isChecked():
            self.dashboard.presence_tick()

    def toggle_sidebar(self, visible=None):
        vis = self.sidebar.isHidden() if visible is None else bool(visible)
        self.sidebar.setVisible(vis)
        settings.put(sidebar_visible=vis)
        self._update_sidebar_button()

    def _update_sidebar_button(self):
        vis = not self.sidebar.isHidden()
        self.btn_sidebar.setIcon(FIF.PAGE_LEFT if vis else FIF.PAGE_RIGHT)
        self.btn_sidebar.setToolTip(
            (_T("Сховати") if vis else _T("Показати")) + _T(" панель профілів (Ctrl+B)")
        )

    def _current_page(self):
        w = self.tabs.currentWidget()
        return w if isinstance(w, SSHFileManager) else None

    def show_metrics_for(self, name):
        self.tabs.setCurrentIndex(1)
        self.metrics.reload_devices()
        self.metrics.select_device(name)

    # ------------------------- відкриття профілів -------------------------
    def open_profiles(self, names):
        """Відкрити кілька профілів у вкладках по черзі (щоб діалоги підключення не накладались)."""
        self._open_queue_names.extend(
            n for n in names if n not in self._open_queue_names
        )
        self._open_queue_step()

    def _open_queue_step(self):
        if not self._open_queue_names:
            self._open_queue_wait = None
            return
        if self._open_queue_wait is not None:
            page, t0 = self._open_queue_wait
            if page.ssh_client is None and time.time() - t0 < 20:
                QTimer.singleShot(300, self._open_queue_step)
                return
        name = self._open_queue_names.pop(0)
        page = self.open_profile_in_new_tab(name)
        self._open_queue_wait = (page, time.time())
        QTimer.singleShot(300, self._open_queue_step)

    def _on_profile_used(self, name):
        try:
            profiles_io.touch_used(name)
            self.sidebar.reload()
        except Exception:
            pass

    # --------------------------- Ctrl+K ---------------------------------
    def _switcher_entries(self):
        profs = profiles_io.load_profiles()
        st = self.sidebar.status
        dot = {"online": "🟢", "offline": "🔴", "auth": "🟠", "unknown": "⚪"}
        entries = []
        order = sorted(
            profs,
            key=lambda n: (
                not profs[n].get("favorite"),
                -profs[n].get("last_used", 0),
                n.lower(),
            ),
        )
        for n in order:
            p = profs[n]
            detail = " · ".join(
                x
                for x in [
                    p.get("host", ""),
                    p.get("group", ""),
                    " ".join("#" + t for t in p.get("tags", [])),
                ]
                if x
            )
            kw = f"{p.get('username', '')} {p.get('notes', '')}"
            entries.append(
                Entry(
                    n,
                    detail,
                    kw,
                    lambda n=n: self.open_profile_in_new_tab(n),
                    icon=(
                        "⭐"
                        if p.get("favorite")
                        else dot.get(st.get(n, "unknown"), "⚪")
                    ),
                )
            )
        entries += [
            Entry(
                _T("Новий профіль"),
                "",
                _T("новий створити додати profile new"),
                lambda: self.sidebar.new_profile(),
                icon="➕",
            ),
            Entry(
                _T("Стан груп"),
                _T("панель моніторингу"),
                _T("стан груп dashboard монітор"),
                lambda: self.tabs.setCurrentIndex(0),
                icon="📊",
            ),
            Entry(
                _T("Метрики"),
                _T("графіки і живлення"),
                _T("метрики графіки живлення temperature"),
                lambda: self.tabs.setCurrentIndex(1),
                icon="📈",
            ),
            Entry(
                _T("Налаштування"),
                "",
                _T("налаштування тема кольори settings"),
                self.show_settings,
                icon="⚙️",
            ),
            Entry(
                _T("Показати / сховати бічну панель"),
                "Ctrl+B",
                _T("бічна панель профілі sidebar"),
                self.toggle_sidebar,
                icon="🗂",
            ),
        ]
        for n in order:
            p = profs[n]
            entries.append(
                Entry(
                    _TF("Метрики: {0}", n),
                    _T("графіки температури, RAM, живлення"),
                    _T("метрики графіки температура живлення metrics"),
                    lambda n=n: self.show_metrics_for(n),
                    icon="📈",
                    hidden_until_match=True,
                )
            )
            entries.append(
                Entry(
                    _TF("Редагувати: {0}", n),
                    "",
                    _T("редагувати змінити профіль edit"),
                    lambda n=n: self.sidebar.edit_profile(n),
                    icon="✏️",
                    hidden_until_match=True,
                )
            )
            fav = p.get("favorite")
            entries.append(
                Entry(
                    (_T("Прибрати з обраних: ") if fav else _T("Додати в обрані: "))
                    + n,
                    "",
                    _T("обрані обране зірка favorite"),
                    lambda n=n: self.sidebar.toggle_favorite([n]),
                    icon="⭐",
                    hidden_until_match=True,
                )
            )
        page = self._current_page()
        if page and page.ssh_client is not None:
            tab = self.tabs.tabText(self.tabs.currentIndex())
            entries.append(
                Entry(
                    _T("Відключити поточну вкладку"),
                    tab,
                    _T("відключити disconnect вийти"),
                    page.disconnect_ssh,
                    icon="🔌",
                    hidden_until_match=True,
                )
            )
            for unit in sorted(page.service_panel.units):
                kw = unit.lower()
                for label, act, words, ic in (
                    (
                        _T("Перезапустити"),
                        "restart",
                        _T("перезапустити перезапуск рестарт restart"),
                        "🔄",
                    ),
                    (_T("Зупинити"), "stop", _T("зупинити стоп stop"), "⏹️"),
                    (_T("Запустити"), "start", _T("запустити старт start"), "▶️"),
                ):
                    entries.append(
                        Entry(
                            f"{label} {unit}",
                            tab,
                            _TF("{0} {1} сервіс service", words, kw),
                            lambda a=act, u=unit, pg=page: pg.service_panel.do_action(
                                a, name=u
                            ),
                            icon=ic,
                            hidden_until_match=True,
                        )
                    )
                entries.append(
                    Entry(
                        _TF("Логи {0}", unit),
                        tab,
                        _TF("логи журнал logs journal {0} сервіс service", kw),
                        lambda u=unit, pg=page: self._show_service_logs(pg, u),
                        icon="📜",
                        hidden_until_match=True,
                    )
                )
        return entries

    def _show_service_logs(self, page, unit):
        self.tabs.setCurrentWidget(page)
        page.tab_widget.setCurrentIndex(1)
        page.service_panel.select_unit(unit)

    def _on_app_shortcut(self, name):
        """Комбінація клавіш, перехоплена терміналом: switcher — пошук; notifications / settings — у вікно оболонки."""
        win = self.window()
        if name == "notifications" and hasattr(win, "toggle_notifications"):
            win.toggle_notifications()
        elif name == "settings" and hasattr(win, "open_settings"):
            win.open_settings()
        elif name == "switcher":
            self.open_switcher()

    def open_switcher(self):
        if (
            self.global_palette
        ):  # у головному вікні — спільний пошук по всій програмі (Ctrl+K)
            self.global_palette()
            return
        dlg = QuickSwitcher(self, self._switcher_entries())
        dlg.exec()

    def _badge_dashboard(self, *_):
        if self.tabs.currentIndex() != 0:
            self.tabs.setTabText(0, _T("Стан груп") + " •")

    def _on_top_tab(self, idx):
        if idx == 0:
            self.tabs.setTabText(0, _T("Стан груп"))
        elif idx == 1:
            self.metrics.reload_devices()
        if idx in (0, 1):
            self.dashboard.collect_if_stale()

    def show_dashboard(self):
        self.activate_requested.emit()
        if self.isWindow():
            self.showNormal()
            self.raise_()
            self.activateWindow()
        self.tabs.setCurrentIndex(0)

    def show_settings(self):
        """Сумісність: налаштування переїхали на сторінку оболонки — відкриваємо її, якщо є вікно оболонки."""
        win = self.window()
        if win is not self and hasattr(win, "open_settings"):
            win.open_settings()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._own_notifier:
            try:
                self.notifier.reposition()
            except Exception:
                pass

    def _style_tabs(self):
        """Вкладки стилізує глобальна тема; тут — лише іконки в кольорі поточної теми та відступи кутових кнопок."""
        self.tabs.setTabIcon(0, FIF.TILES.icon())
        self.tabs.setTabIcon(1, FIF.PIE_SINGLE.icon())
        for p in self._pages():
            self._on_title(p, p._tab_title, getattr(p, "_tab_state", "idle"))

    def _apply_all(self):
        try:
            apply_theme(QApplication.instance())
            if theme_changed(self):
                self._style_tabs()
            for p in self._pages():
                p.apply_settings()
        except Exception:
            pass

    def _pages(self):
        return [
            self.tabs.widget(i)
            for i in range(self.tabs.count())
            if isinstance(self.tabs.widget(i), SSHFileManager)
        ]

    def new_connection_tab(self):
        page = SSHFileManager()
        page.setWindowFlags(Qt.WindowType.Widget)
        idx = self.tabs.addTab(page, _T("Нове підключення"))
        self._on_title(page, page._tab_title, "idle")
        # власна кнопка закриття у стилі теми (стандартна Qt — червоний квадрат, що вибивається з дизайну)
        close = TransparentToolButton(FIF.CLOSE)
        close.setFixedSize(22, 22)
        close.setIconSize(QSize(10, 10))
        close.setToolTip(_T("Закрити вкладку (Ctrl+W)"))
        close.clicked.connect(
            lambda _=False, p=page: self.close_tab(self.tabs.indexOf(p))
        )
        # setTabButton не забирає Python-обгортку у власність: без посилання її збирає GC,
        # і кнопка втрачає Fluent-малювання (лишається порожній квадрат)
        page._close_button = close
        self.tabs.tabBar().setTabButton(
            idx, self.tabs.tabBar().ButtonPosition.RightSide, close
        )
        page.apply_settings()
        page.profile_used.connect(self._on_profile_used)
        page.show_metrics_requested.connect(self.show_metrics_for)
        page.serial_requested.connect(self.serial_requested.emit)
        page.terminal_view.app_shortcut.connect(self._on_app_shortcut)
        page.terminal_view.rule_notify.connect(
            partial(self.notifier.show_message, source="ssh")
        )
        page.title_changed.connect(
            lambda text, state, p=page: self._on_title(p, text, state)
        )
        page.sessions_changed.connect(lambda p=page: self._on_sessions_changed(p))
        self.tabs.setCurrentIndex(idx)
        return page

    def _on_title(self, page, text, state):
        i = self.tabs.indexOf(page)
        if i < 0:
            return
        page._tab_state = state
        token = {"online": "success", "lost": "warning"}.get(state, "text_disabled")
        self.tabs.setTabIcon(i, _dot_icon(color(token)))
        self.tabs.setTabText(i, text)
        self.tabs.setTabToolTip(i, text)

    def _on_sessions_changed(self, source, skip_sidebar=False):
        if not skip_sidebar:
            self.sidebar.reload()
        for p in self._pages():
            if p is not source:
                try:
                    p.reload_sessions()
                except Exception:
                    pass
        self.dashboard.reload_groups()
        self.metrics.reload_devices()

    def open_profile_in_new_tab(self, name):
        """Профіль відкривається в порожній вкладці, якщо така є, інакше — у новій."""
        page = self._current_page()
        if not (
            page
            and page.ssh_client is None
            and not page.host_input.text().strip()
            and not page.reconnect_in_progress
        ):
            page = self.new_connection_tab()
        self.tabs.setCurrentWidget(page)
        page.connect_profile(name)
        return page

    def close_tab(self, index):
        w = self.tabs.widget(index)
        if not isinstance(w, SSHFileManager):
            return
        if w.ssh_client is not None:
            r = QMessageBox.question(
                self,
                _T("Закрити вкладку"),
                _TF("Закрити активне підключення «{0}»?", self.tabs.tabText(index)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                return
        try:
            w.shutdown()
        except Exception:
            pass
        self.tabs.removeTab(index)
        w.deleteLater()
        if not self._pages():
            self.new_connection_tab()

    def summary(self):
        """Короткий стан для головного меню: скільки профілів онлайн / офлайн, чи активний моніторинг."""
        st = dict(getattr(self.sidebar, "status", {}) or {})
        return {
            "online": sum(1 for v in st.values() if v == "online"),
            "offline": sum(1 for v in st.values() if v in ("offline", "auth")),
            "total": len(profiles_io.load_profiles()),
            "monitor": bool(self.dashboard.chk_monitor.isChecked()),
            "sessions": sum(1 for p in self._pages() if p.ssh_client is not None),
        }

    def shutdown(self):
        """Коректно зупинити потоки моніторингу, сесії та закрити базу метрик (викликає оболонка)."""
        if getattr(self, "_shut", False):
            return
        self._shut = True
        if not self.sidebar.isHidden():
            settings.put(sidebar_width=self.sidebar.width())
        self._status_timer.stop()
        self.dashboard.shutdown()
        if self._own_notifier:
            self.notifier.shutdown()
        for p in self._pages():
            try:
                p.shutdown()
            except Exception:
                pass
        try:
            self.metrics.shutdown()
        except Exception:
            pass
        self.report_scheduler.stop()
        self.store.close()

    def closeEvent(self, event):
        self.shutdown()
        event.accept()


MainWindow = SshWorkspace  # сумісність зі старим кодом
