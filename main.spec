# -*- mode: python ; coding: utf-8 -*-
# Збірка: pyinstaller main.spec   (з папки ssh_manager, у venv проєкту)
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

# esptool підвантажує stub-прошивки (targets/stub_flasher/*.json) і модулі чипів динамічно
datas = (collect_data_files('esptool') + collect_data_files('esp_pylib') + collect_data_files('qfluentwidgets')
         + collect_data_files('espefuse') + collect_data_files('esp_coredump')
         # pyOCD знаходить драйвери програматорів через entry points → потрібні метадані пакета
         + collect_data_files('pyocd') + copy_metadata('pyocd') + collect_data_files('libusb_package')
         + collect_data_files('cmsis_pack_manager')
         + [('serial_tools/protocols/mavlink_defs.json', 'serial_tools/protocols')])   # описи MAVLink-повідомлень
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

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='dev-toolkit',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # icon='app.ico',   # для Windows/macOS: додайте файл іконки і розкоментуйте
)

# ---- Після збірки: копія бінарника на Робочий стіл (Linux: xdg-user-dir DESKTOP, інакше ~/Desktop) ----
import os, shutil, subprocess, sys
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
_dst_dir = _desktop_dir()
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
