# PyInstaller build spec. Build with:  pyinstaller stool.spec
#
# Produces a single dist/ServiceControl.exe. config.json is deliberately NOT
# bundled: the app reads and writes it (services are added and removed from the
# UI), so it has to stay an ordinary file next to the exe.

block_cipher = None


a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    # The row-button glyphs. Without this the packaged exe has blank buttons.
    datas=[("res", "res")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Test-only and unused-backend packages that would otherwise be pulled in
    # through transitive imports and bloat the exe.
    excludes=["pytest", "pytestqt", "tkinter", "PySide6.QtWebEngineCore"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="ServiceControl",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    # No console window: this is a GUI app, and after an elevated relaunch a
    # console would flash up and vanish.
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # Ask for elevation up front via the exe's manifest. Controlling services
    # needs admin rights, and letting Windows prompt before the process starts is
    # cleaner than starting unprivileged and relaunching. main.py keeps its
    # ShellExecuteW relaunch as a fallback for the unmanifested source run.
    uac_admin=True,
)
