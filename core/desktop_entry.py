"""Linux: ярлик у меню програм для бінарника, запущеного не з .deb (onefile з Робочого столу, AppImage, з коду).
Пише ~/.local/share/applications/dev-toolkit.desktop і іконку в ~/.local/share/icons — без root."""
from core.i18n import _TF
import os
import shlex
import sys

DESKTOP_NAME = "dev-toolkit.desktop"
SYSTEM_ENTRY = f"/usr/share/applications/{DESKTOP_NAME}"


def _data_home():
    return os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")


def user_entry_path():
    return os.path.join(_data_home(), "applications", DESKTOP_NAME)


def supported():
    """Пропонувати лише на Linux і коли пакет .deb ще не поставив системний ярлик."""
    return sys.platform.startswith("linux") and not os.path.exists(SYSTEM_ENTRY)


def installed():
    return os.path.isfile(user_entry_path())


def exec_command():
    if os.environ.get("APPIMAGE"):                       # запуск з AppImage: шлях до самого .AppImage
        return shlex.quote(os.environ["APPIMAGE"])
    if getattr(sys, "frozen", False):
        return shlex.quote(sys.executable)
    main = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    return f"{shlex.quote(sys.executable)} {shlex.quote(main)}"


def entry_text(exec_cmd, icon_path):
    return (_TF('[Desktop Entry]\nType=Application\nName=Embedded Dev Toolkit\nComment=Serial, ESP32/STM32/RP2040 flashing, SWD debugging, I2C/SPI, MQTT/BLE\nComment[uk]=Serial, прошивка ESP32/STM32/RP2040, налагодження SWD, I2C/SPI, MQTT/BLE\nExec={0}\nIcon={1}\nTerminal=false\nCategories=Development;Electronics;Engineering;\nKeywords=esp32;stm32;serial;uart;firmware;embedded;arduino;rp2040;mqtt;ble;\n', exec_cmd, icon_path))


def install():
    """→ шлях до створеного .desktop. Потребує QApplication (іконка малюється Qt)."""
    from core.appicon import app_pixmap
    icon_dir = os.path.join(_data_home(), "icons", "hicolor", "256x256", "apps")
    os.makedirs(icon_dir, exist_ok=True)
    icon = os.path.join(icon_dir, "dev-toolkit.png")
    app_pixmap(256).save(icon)
    path = user_entry_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(entry_text(exec_command(), icon))
    os.chmod(path, 0o755)
    return path


def uninstall():
    try:
        os.remove(user_entry_path())
    except FileNotFoundError:
        pass
