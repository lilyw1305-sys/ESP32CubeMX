# Build with: python -m PyInstaller --clean --noconfirm ESP32CubeMX-CLI.spec
from pathlib import Path

root = Path(SPECPATH)
pkg = root / "src" / "esp32cubemx"
a = Analysis(
    [str(root / "packaging" / "launch_cli.py")],
    pathex=[str(root / "src")],
    datas=[(str(pkg / part), "esp32cubemx/" + part) for part in ("data", "codegen/templates")],
    excludes=["PySide6", "shiboken6"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="esp32cubemx-cli",
          debug=False, strip=False, upx=False, console=True)
