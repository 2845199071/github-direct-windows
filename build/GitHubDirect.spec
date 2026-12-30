# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置。

    python -m PyInstaller build/GitHubDirect.spec --noconfirm --clean

产物: dist/GitHubDirect/GitHubDirect.exe（目录形态，启动快）
"""
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821
ICON = os.path.join(ROOT, "resources", "app.ico")
VERSION_FILE = os.path.join(SPECPATH, "version_info.txt")  # noqa: F821

EXCLUDES = [
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQuickControls2",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel", "PySide6.QtWebSockets", "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets", "PySide6.Qt3DCore", "PySide6.Qt3DRender",
    "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtGraphs",
    "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtDesigner", "PySide6.QtHelp",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning", "PySide6.QtSerialPort",
    "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "PySide6.QtNetwork", "PySide6.QtSvg", "PySide6.QtSvgWidgets",
    # 与本程序无关的大件
    "tkinter", "numpy", "pandas", "scipy", "matplotlib", "PIL", "cv2", "unittest",
    "setuptools", "pip", "wheel", "pytest", "pydoc", "doctest", "IPython", "jedi",
]

a = Analysis(
    [os.path.join(ROOT, "app", "main.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[
        (ICON, "resources"),
        (os.path.join(ROOT, "resources", "app.png"), "resources"),
    ],
    hiddenimports=[
        "app", "app.config", "app.theme", "app.ui_main", "app.netcore",
        "app.ip_probe", "app.hosts_manager", "app.url_parser", "app.downloader", "app.latency",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

# ---- 精简产物：去掉软件 OpenGL 渲染器与多余语言包 ----
DROP_FILE_NAMES = {"opengl32sw.dll"}
DROP_DIR_PARTS = {"qt6quick.dll", "qt6qml.dll", "qt6webenginecore.dll", "qt6pdf.dll", "qt6svg.dll"}
KEEP_TRANSLATIONS = ("zh_cn", "zh_tw")


def _keep(dest: str) -> bool:
    d = dest.replace("\\", "/")
    name = d.rsplit("/", 1)[-1].lower()
    if name in DROP_FILE_NAMES or name in DROP_DIR_PARTS:
        return False
    if "translations/" in d and name.endswith(".qm"):
        return any(k in name for k in KEEP_TRANSLATIONS)
    return True


a.binaries = [b for b in a.binaries if _keep(b[0])]
a.datas = [d for d in a.datas if _keep(d[0])]

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GitHubDirect",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON,
    version=VERSION_FILE,
    uac_admin=False,   # 默认不提权；写入 hosts 时按需单独提权
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="GitHubDirect",
)
