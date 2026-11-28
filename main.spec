# -*- mode: python ; coding: utf-8 -*-
# Збірка: pyinstaller main.spec   (з папки ssh_manager, у venv проєкту)
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# esptool підвантажує stub-прошивки (targets/stub_flasher/*.json) і модулі чипів динамічно
datas = (collect_data_files('esptool') + collect_data_files('esp_pylib') + collect_data_files('qfluentwidgets')
         + [('serial_tools/protocols/mavlink_defs.json', 'serial_tools/protocols')])   # описи MAVLink-повідомлень
hiddenimports = (collect_submodules('esptool') + collect_submodules('esp_pylib')
                 + collect_submodules('serial.tools') + collect_submodules('serial.urlhandler')
                 + collect_submodules('elftools') + ['keyring.backends', 'openpyxl'])

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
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
