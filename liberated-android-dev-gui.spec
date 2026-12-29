# -*- mode: python ; coding: utf-8 -*-
import sys

_name = (
    'Liberated-Android-Dev-Windows' if sys.platform.startswith('win')
    else 'Liberated-Android-Dev-macOS' if sys.platform == 'darwin'
    else 'Liberated-Android-Dev-Linux'
)
_icon = (
    'assets/icon.ico' if sys.platform.startswith('win')
    else 'assets/icon.icns' if sys.platform == 'darwin'
    else None
)

a = Analysis(
    ['main.py'],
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
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
