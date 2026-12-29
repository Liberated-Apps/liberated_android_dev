# -*- mode: python ; coding: utf-8 -*-
import sys

_name = (
    'liberated-android-dev-cli-windows' if sys.platform.startswith('win')
    else 'liberated-android-dev-cli-macos' if sys.platform == 'darwin'
    else 'liberated-android-dev-cli-linux'
)
_icon = (
    'assets/icon.ico' if sys.platform.startswith('win')
    else 'assets/icon.icns' if sys.platform == 'darwin'
    else None
)

a = Analysis(
    ['cli_entry.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name=_name,
    icon=_icon,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
