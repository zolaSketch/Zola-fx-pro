# PyInstaller spec — builds the `zack-pilot` sidecar binary for the Tauri shell
# (and a standalone CLI on Windows). Run: pyinstaller packaging/zack_pilot.spec
# Produces dist/zack-pilot/zack-pilot(.exe). Copy it to
# rust-tauri/binaries/zack-pilot-<target-triple>(.exe) for the Tauri bundle.
from PyInstaller.utils.hooks import collect_data_files
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # zack-pilot/
datas = [(os.path.join(ROOT, "web"), "web")]
try:
    datas += collect_data_files("zack_pilot")
except Exception:
    pass

a = Analysis(
    [os.path.join(ROOT, "src", "zack_pilot", "app.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=[],
    datas=datas,
    hiddenimports=["PIL.ImageGrab"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter"],
)
pyz = PYZ(a.pure, a.zipped_data, cipher=None)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="zack-pilot", console=True, disable_windowed_traceback=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=True, name="zack-pilot")
