# Build with: python -m PyInstaller --clean --noconfirm ESP32CubeMX-GUI.spec
from pathlib import Path
import sys

root = Path(SPECPATH)
pkg = root / "src" / "esp32cubemx"
a = Analysis(
    [str(root / "packaging" / "launch_gui.py")],
    pathex=[str(root / "src")],
    datas=[(str(pkg / part), "esp32cubemx/" + part) for part in ("assets", "data", "codegen/templates")],
)
pyz = PYZ(a.pure)
options = {"icon": str(pkg / "assets" / "esp32cubemx.ico")} if sys.platform == "win32" else {}
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="ESP32CubeMX",
          debug=False, strip=False, upx=False, console=False, **options)
