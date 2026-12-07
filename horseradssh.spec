# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['scripts/frozen_entry.py'],
    pathex=['.'],
    binaries=[],
    datas=[('radssh/plugins', 'radssh/plugins'), ('radssh/extra_plugins', 'radssh/extra_plugins')],
    hiddenimports=[
        # Tool modules for `horseradssh <tool>` (radssh.cli dispatch, via
        # scripts/frozen_entry.py): they are reached only through runpy's string argument, which static
        # analysis cannot follow - without these the verbs die at runtime.
        "radssh.__main__",
        "radssh.authmgr",
        "radssh.config",
        "radssh.pkcs",
        "radssh.setup",
        "radssh.plugins.__main__",
    ],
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
    name='horseradssh',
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
