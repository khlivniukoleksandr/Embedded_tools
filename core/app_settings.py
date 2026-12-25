"""Налаштування програми (тема, кольори, шрифти) із збереженням у config-файл."""
import json
import os
import sys

from PyQt6.QtCore import QObject, pyqtSignal


def config_path():
    from .app_paths import data_file
    return data_file("ssh_manager_config.json")


CONSOLE_PRESETS = {
    "Ubuntu":          {"console_bg": "#300a24", "console_fg": "#eeeeec"},
    "Темний (GitHub)": {"console_bg": "#0d1117", "console_fg": "#c9d1d9"},
    "Чорний":          {"console_bg": "#000000", "console_fg": "#e5e5e5"},
    "Matrix":          {"console_bg": "#001a00", "console_fg": "#33ff66"},
    "Solarized Dark":  {"console_bg": "#002b36", "console_fg": "#93a1a1"},
    "Світлий":         {"console_bg": "#ffffff", "console_fg": "#1f2328"},
}

ACCENT_PRESETS = ["#0078d4", "#38bdf8", "#22c55e", "#f59e0b", "#ef4444", "#a855f7", "#ec4899"]

DEFAULTS = {
    "theme": "system",               # system (як в ОС) | dark | light
    "accent": "#0078d4",
    "console_preset": "Темний (GitHub)",  # нейтральний фон, що пасує до обох тем
    "console_bg": "#0d1117",
    "console_fg": "#c9d1d9",
    "console_font": "Ubuntu Mono",
    "console_font_size": 16,
    "config_version": 2,
    "secure_passwords": True,
    "custom_commands": [],
    "bookmarks": {},
    "sidebar_visible": True,
    "sidebar_width": 290,
    "collapsed_groups": [],
    "extra_groups": [],
    "monitor_enabled": False,
    "monitor_presence": 1,
    "monitor_metrics": 1,
    "notify_online": True,
    "notify_offline": True,
    "notify_alerts": True,
    "hold_seconds": 3,
    "metrics_retention_days": 30,    # скільки днів зберігати історію метрик (для звітів)
    "report_dir": "",
    "report_formats": ["pdf", "xlsx"],
    # ---- оболонка ----
    "remember_last_page": False,     # False → при запуску завжди головне меню
    "last_page": "home",
    "nav_collapsed": False,
    "notify_usb": True,              # сповіщення про підключення / відключення USB-пристроїв
    "notify_mode": "auto",           # auto (системні, коли вікно неактивне, інакше у вікні) | system | app | off
    "notify_timeout": 8,             # секунд до автоматичного зникнення; 0 — висить, доки не закриють
    "notify_transient": True,        # не залишати сповіщення в центрі сповіщень системи
    "context_hints": True, "notify_group": True,            # об'єднувати сплеск подій в одне сповіщення
    "language": "auto",              # auto | uk | en — застосовується після перезапуску (core/i18n.py)
    "check_updates": True,           # при запуску (і раз на добу) питати GitHub Releases про нову версію
    "last_update_check": 0,
    "update_channel": "stable",      # stable | nightly (збірка кожного коміту в main)
    "skipped_version": "",
    # ---- Serial-монітор ----
    "serial_last_port": "",
    "serial_baud": 115200,
    "serial_databits": 8,
    "serial_parity": "N",
    "serial_stopbits": 1,
    "serial_flow": "none",
    "serial_line_ending": "LF",
    "serial_timestamps": True,
    "serial_ts_mode": "time",
    "serial_rec_fmt": "serrec+log",
    "serial_rec_dir": "",
    "serial_rec_auto": False,
    "serial_view": "text",
    "serial_highlight": True,
    "serial_max_lines": 20000,
    "serial_history": [],
    "serial_macros": [
        {"name": "AT", "data": "AT", "hex": False},
        {"name": "help", "data": "help", "hex": False},
        {"name": "reboot", "data": "reboot", "hex": False},
    ],
    "serial_frame_gap_ms": 20,
    "serial_plot_points": 500,
    "serial_protocol": "",
    "serial_conn_mode": "serial",
    "serial_net_host": "",
    "serial_net_hosts": [],
    "serial_net_port": 23,
    "serial_net_local": 14550,
    "serial_ssh_profile": "",        # порт плати по SSH (serial_tools/ssh_serial.py)
    "serial_ssh_port": "",
    # ---- Камери (cameras/) ----
    "cameras": [],                   # [{id, kind: esp32|rpi|usb|rtsp|mjpeg, name, …}] — паролі в системному сховищі
    "cam_tiles": [],                 # які камери в плитках сітки
    "cam_layout": 1,                 # 1 або 4 (2×2)
    "cam_dir": "",                   # папка знімків і записів ("" — ~/Pictures/Dev Toolkit)
    "cam_burn_overlay": False,       # час і FPS на знімках і в записі
    "cam_fw_dir": "",
    "lf_via": "adb",                 # Linux-плати: adb | ssh:<профіль>
    "lf_adb_host": "172.32.0.93",
    "lf_autoconnect": True,
    "lf_autotime": True,
    "lf_image": "",
    "lf_upgrade_tool": "",
    "lf_setup_after_flash": True,    # «Прошити й налаштувати»
    "net_scan_last": "",             # Мережа: остання підмережа сканування
    "net_ping_host": "",
    "wol_targets": [],               # [{name, mac, ip}]
    "serial_elf": "",
    "serial_elf_recent": [],
    "serial_crash_decode": True,
    "serial_custom_protocols": [],
    "serial_sim_scenarios": [],
    "serial_sim_last": "",
    "serial_replay_file": "",
    "serial_replay_recent": [],
    "tools_elf_a": "",
    "tools_elf_b": "",
    "tools_elf_preset": "",
    "emu_paths": {},
    "board_show_projects": True,
    "board_split": [],
    "board_tour_done": False,
    "board_last_project": "",
    # ---- прошивка ----
    "esp_baud": 460800,
    "esp_rows": [],
    "esp_after": "hard-reset",
    "esp_flash_mode": "keep",
    "esp_open_monitor": True,
    "stm32_baud": 115200,
    "stm32_backend": "uart",
    "stm32_last_file": "",
    "stm32_address": "0x08000000",
    "stm32_boot_ctrl": "none",
    "stm32_verify": True,
}


class Settings(QObject):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.data = dict(DEFAULTS)
        self.load()

    def load(self):
        try:
            with open(config_path(), "r", encoding="utf-8") as f:
                stored = json.load(f)
            if isinstance(stored, dict):
                # усі збережені ключі, а не лише ті, що мають значення за замовчуванням: розділи зберігають власні
                # стани (ROS 2, MQTT, налагоджувач, тригери, сесії…) без реєстрації в DEFAULTS
                self.data.update(stored)
                # міграція: старий розмір за замовчуванням (13) був замалим
                if int(stored.get("config_version", 1)) < 2:
                    if int(self.data.get("console_font_size", 16)) == 13:
                        self.data["console_font_size"] = 16
                    self.data["config_version"] = 2
                    self.save()
        except Exception:
            pass

    def save(self):
        try:
            with open(config_path(), "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=4, ensure_ascii=False)
        except Exception:
            pass

    def get(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def update(self, **kwargs):
        changed = False
        for k, v in kwargs.items():
            if self.data.get(k) != v:
                self.data[k] = v
                changed = True
        if changed:
            self.save()
            self.changed.emit()

    def put(self, **kwargs):
        """Зберегти без сигналу changed (для станів, що не потребують перемальовки теми)."""
        self.data.update(kwargs)
        self.save()

    def apply_preset(self, name):
        p = CONSOLE_PRESETS.get(name)
        if p:
            self.update(console_preset=name, **p)

    def reset(self):
        self.data = dict(DEFAULTS)
        self.save()
        self.changed.emit()


settings = Settings()
