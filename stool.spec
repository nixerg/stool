# PyInstaller build spec. Build with:  pyinstaller stool.spec
#
# Produces a single dist/ServiceControl.exe. config.json is deliberately NOT
# bundled: the app reads and writes it (services are added and removed from the
# UI), so it has to stay an ordinary file next to the exe.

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
    # through transitive imports and bloat the exe. The Qt modules listed here are
    # ones nothing in this app imports: it is QtWidgets drawing PNGs, with no QML,
    # no networking and no 3D.
    excludes=[
        "pytest",
        "pytestqt",
        "tkinter",
        "PySide6.QtWebEngineCore",
        "PySide6.QtNetwork",
        "PySide6.QtOpenGL",
        "PySide6.QtPdf",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtSvg",
    ],
    noarchive=False,
)

# PyInstaller's Qt hook collects the entire Qt runtime -- every image-format,
# platform and input plugin, plus whatever libraries those plugins drag in. Most
# of it is dead weight here and accounts for roughly half the exe, so each plugin
# directory the app never reaches into is dropped along with the Qt libraries that
# only those plugins kept alive.
#
# Anything removed here is a runtime failure rather than a build one: Qt looks its
# plugins up by scanning, so a missing one surfaces as a blank window or a "could
# not load the Qt platform plugin" abort, not a traceback. Re-check the packaged
# exe after touching this list.
_DROP_EXACT = {
    # Software OpenGL fallback, and the biggest single file in the bundle at 20MB.
    # A widgets-only app never creates a GL context.
    "PySide6/opengl32sw.dll",
    # Kept alive solely by the plugins dropped below.
    "PySide6/Qt6Network.dll",
    "PySide6/Qt6OpenGL.dll",
    "PySide6/Qt6Pdf.dll",
    "PySide6/Qt6Qml.dll",
    "PySide6/Qt6QmlMeta.dll",
    "PySide6/Qt6QmlModels.dll",
    "PySide6/Qt6QmlWorkerScript.dll",
    "PySide6/Qt6Quick.dll",
    "PySide6/Qt6Svg.dll",
    "PySide6/Qt6VirtualKeyboard.dll",
    "libcrypto-3.dll",
    "libssl-3.dll",
    # The other platform plugins. qwindows is the only one a real desktop run uses;
    # the offscreen and minimal ones are for headless testing, which happens
    # against the venv rather than the exe.
    "PySide6/plugins/platforms/qdirect2d.dll",
    "PySide6/plugins/platforms/qminimal.dll",
    "PySide6/plugins/platforms/qoffscreen.dll",
}

_DROP_PREFIX = (
    # Qt reads PNG without a plugin; res/ holds nothing else.
    "PySide6/plugins/imageformats/",
    # No SVG anywhere, so the SVG icon engine has nothing to engine.
    "PySide6/plugins/iconengines/",
    # TLS and network-reachability backends for QtNetwork, which is excluded above.
    "PySide6/plugins/tls/",
    "PySide6/plugins/networkinformation/",
    # The on-screen keyboard and the TUIO touch bridge.
    "PySide6/plugins/platforminputcontexts/",
    "PySide6/plugins/generic/",
    # The UI is English-only and installs no QTranslator.
    "PySide6/translations/",
)


def _wanted(entry):
    dest = entry[0].replace("\\", "/")
    return dest not in _DROP_EXACT and not dest.startswith(_DROP_PREFIX)


a.binaries = [entry for entry in a.binaries if _wanted(entry)]
a.datas = [entry for entry in a.datas if _wanted(entry)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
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
