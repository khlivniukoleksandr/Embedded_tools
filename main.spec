# -*- mode: python ; coding: utf-8 -*-
# Збірка: pyinstaller main.spec   (з папки ssh_manager, у venv проєкту)
#   Linux локально: один файл dist/dev-toolkit (+ копія на Робочий стіл).
#   EDT_ONEDIR=1 (CI) або macOS: папка dist/dev-toolkit/ — з неї пакуються AppImage, .deb, інсталятор Windows, .app.
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

sys.path.insert(0, os.path.abspath('.'))
from core.version import APP_ID, BUILD_INFO_NAME, VERSION  # noqa: E402


def _write_build_info():
    """Коміт і час збірки → build_info.json у бінарнику (перевірка nightly-оновлень). У CI — GITHUB_SHA."""
    import json
    import subprocess
    import time
    commit = os.environ.get('GITHUB_SHA', '')
    if not commit:
        try:
            commit = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:
            commit = ''
    os.makedirs('build', exist_ok=True)
    path = os.path.join('build', BUILD_INFO_NAME)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'commit': commit, 'time': int(time.time()), 'version': VERSION}, f)
    return path


BUILD_INFO = _write_build_info()

ONEDIR = os.environ.get('EDT_ONEDIR') == '1' or sys.platform == 'darwin'
ICON = {'win32': 'packaging/icons/app.ico', 'darwin': 'packaging/icons/app.icns'}.get(sys.platform)
if ICON and not os.path.isfile(ICON):
    ICON = None          # спершу: python packaging/make_icons.py

# esptool підвантажує stub-прошивки (targets/stub_flasher/*.json) і модулі чипів динамічно
datas = (collect_data_files('esptool') + collect_data_files('esp_pylib') + collect_data_files('qfluentwidgets')
         + collect_data_files('espefuse') + collect_data_files('esp_coredump')
         # pyOCD знаходить драйвери програматорів через entry points → потрібні метадані пакета
         + collect_data_files('pyocd') + copy_metadata('pyocd') + collect_data_files('libusb_package')
         + collect_data_files('cmsis_pack_manager')
         + [('serial_tools/protocols/mavlink_defs.json', 'serial_tools/protocols'),
            ('i18n/en.json', 'i18n'),
            ('reference/articles', 'reference/articles'),
            ('serial_tools/remote_agent.py', 'serial_tools'),
            ('ros_tools/agent.py', 'ros_tools'),
            (BUILD_INFO, '.')])   # агент Serial по SSH: передається на плату як текст   # переклад інтерфейсу (core/i18n.py)   # описи MAVLink-повідомлень
hiddenimports = (collect_submodules('esptool') + collect_submodules('esp_pylib') + collect_submodules('espefuse')
                 + collect_submodules('esp_coredump') + collect_submodules('esp_idf_nvs_partition_gen')
                 + collect_submodules('serial.tools') + collect_submodules('serial.urlhandler')
                 + collect_submodules('elftools') + collect_submodules('bleak') + collect_submodules('zeroconf')
                 + collect_submodules('paho') + collect_submodules('cbor2') + collect_submodules('pyocd')
                 + collect_submodules('usb') + collect_submodules('pylink') + collect_submodules('pyftdi')
                 + collect_submodules('smbus2') + ['keyring.backends', 'openpyxl'])
binaries = (collect_dynamic_libs('libusb_package') + collect_dynamic_libs('capstone')
            + collect_dynamic_libs('cmsis_pack_manager'))

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

_exe_opts = dict(name='dev-toolkit', debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
                 console=False, disable_windowed_traceback=False, argv_emulation=False, target_arch=None,
                 codesign_identity=None, entitlements_file=None, icon=ICON)

if ONEDIR:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **_exe_opts)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='dev-toolkit')
    if sys.platform == 'darwin':
        app = BUNDLE(
            coll, name='Dev Toolkit.app', icon=ICON, bundle_identifier=APP_ID, version=VERSION,
            info_plist={
                'CFBundleDisplayName': 'Embedded Dev Toolkit',
                'CFBundleShortVersionString': VERSION,
                'NSHighResolutionCapable': True,
                'LSMinimumSystemVersion': '11.0',
                'NSBluetoothAlwaysUsageDescription': 'BLE-сканер і GATT-клієнт на сторінці «IoT і мережа».',
                'NSLocalNetworkUsageDescription': 'Пошук пристроїв (mDNS), MQTT і оновлення ESP по Wi-Fi.',
            })
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], upx_exclude=[], runtime_tmpdir=None, **_exe_opts)

# ---- Після збірки: копія бінарника на Робочий стіл (Linux: xdg-user-dir DESKTOP, інакше ~/Desktop) ----
import shutil, subprocess
def _desktop_dir():
    try:
        d = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=5).stdout.strip()
        if d and os.path.isdir(d) and os.path.realpath(d) != os.path.realpath(os.path.expanduser("~")):
            return d
    except Exception:
        pass
    d = os.path.join(os.path.expanduser("~"), "Desktop")
    return d if os.path.isdir(d) else None

_name = os.path.basename(exe.name)   # у PyInstaller 6 exe.name — повний шлях у dist/ (з .exe на Windows)
_src = os.path.join(DISTPATH, _name)
_dst_dir = None if (ONEDIR or os.environ.get('CI')) else _desktop_dir()
if _dst_dir and os.path.isfile(_src):
    _dst = os.path.join(_dst_dir, _name)
    _tmp = _dst + ".new"
    try:
        # копія у тимчасовий файл + атомарна заміна: працює, навіть якщо стара версія зараз запущена
        shutil.copy2(_src, _tmp)
        os.replace(_tmp, _dst)
        print(f"[main.spec] Скопійовано на Робочий стіл: {_dst}")
    except Exception as e:
        print(f"[main.spec] Не вдалося скопіювати на Робочий стіл: {e}")
