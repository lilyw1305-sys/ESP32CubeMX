"""Local project I/O shared by the headless CLI and its rooted MCP server."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import tempfile

from pydantic import ValidationError

from ..codegen.generator import IdfV61CodeGenerator
from ..core.contracts import ProjectConfig, TargetType
from ..core.hardware_db import HardwareDB
from ..core.project_model import create_default_project, load_project, save_project
from ..core.router import SignalRouter


class ProjectIOError(ValueError):
    """A user-safe error. Do not echo validation inputs, paths or file contents."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def make_project(db: HardwareDB, *, module: str | None = None, chip: str | None = None,
                 variant: str | None = None, name: str | None = None) -> ProjectConfig:
    if chip is not None:
        if module is not None or variant is not None or chip not in db.list_chips():
            raise ProjectIOError("invalid_hardware", "裸芯片不能指定模组或变体；请检查芯片 ID。")
        args = TargetType.CHIP, chip, None, None
    else:
        module = module if module is not None else "esp32s3_wroom1"
        if module not in db.list_modules():
            raise ProjectIOError("invalid_hardware", "未知模组 ID。")
        spec = db.get_module(module)
        variant = spec.default_variant if variant is None else variant
        if variant not in spec.variants:
            raise ProjectIOError("invalid_hardware", "变体与模组不匹配。")
        args = TargetType.MODULE, spec.chip_id, module, variant
    try:
        return create_default_project(db, *args, project_name=name if name is not None else f"{args[1]}_app",
                                      validate_name=True)
    except ValueError:
        raise ProjectIOError("invalid_project", "无效的工程名称或硬件配置。") from None


class ProjectFiles:
    """A project directory capability. An unrestricted instance is only for the local CLI."""

    def __init__(self, root: Path | None = None):
        self.root = root.resolve(strict=True) if root is not None else None
        if self.root is not None and not self.root.is_dir():
            raise ProjectIOError("invalid_root", "工作目录不存在或不是目录。")

    def path(self, path: Path | str, *, project=False) -> Path:
        if not isinstance(path, (str, Path)) or not str(path).strip() or "\x00" in str(path):
            raise ProjectIOError("invalid_path", "路径无效。")
        candidate = Path(path)
        if self.root is not None:
            if ".." in candidate.parts or candidate.drive and not candidate.is_absolute():
                raise ProjectIOError("outside_root", "路径必须位于 MCP 工作目录中。")
            candidate = self.root / candidate
            try:
                rel = candidate.relative_to(self.root)
            except ValueError:
                raise ProjectIOError("outside_root", "路径超出了 MCP 工作目录。") from None
            # Reject links/junctions (even those that currently resolve inside the root), plus
            # NTFS ADS/device names under Windows. Do not follow a link before checking it.
            current = self.root
            for part in rel.parts:
                current = current / part
                if (part.casefold() in {".git", ".hg", ".svn"}
                        or (os.name == "nt" and (":" in part or part.rstrip(" .") != part
                                                 or current.is_reserved()))
                        or current.is_symlink() or current.is_junction()):
                    raise ProjectIOError("unsafe_path", "路径不能经过链接、设备或版本控制目录。")
            if not candidate.resolve().is_relative_to(self.root):
                raise ProjectIOError("outside_root", "路径超出了 MCP 工作目录。")
        else:
            candidate = candidate.absolute()
        if project and candidate.suffix.lower() != ".esp32mx":
            raise ProjectIOError("invalid_path", "工程文件须使用 .esp32mx 扩展名。")
        return candidate

    def regular(self, path: Path) -> None:
        try:
            st = path.stat()
        except FileNotFoundError:
            return
        if not stat.S_ISREG(st.st_mode) or self.root is not None and st.st_nlink > 1:
            raise ProjectIOError("unsafe_file", "只允许普通文件，不允许设备或工作目录外硬链接。")

    def revision(self, path: Path) -> str | None:
        self.path(path, project=True)
        self.regular(path)
        try:
            with path.open("rb") as f:
                if os.fstat(f.fileno()).st_size > 8 * 1024 * 1024:
                    raise ProjectIOError("large_project", "工程文件过大（上限 8 MiB）。")
                return hashlib.file_digest(f, "sha256").hexdigest()
        except FileNotFoundError:
            return None

    def read(self, path: str | Path) -> tuple[ProjectConfig, str]:
        path = self.path(path, project=True)
        revision = self.revision(path)
        if revision is None:
            raise ProjectIOError("not_found", "找不到工程文件。")
        try:
            project = load_project(path)
        except (ValidationError, ValueError, UnicodeError):
            raise ProjectIOError("invalid_project", "工程文件不是有效的 .esp32mx。") from None
        if self.revision(path) != revision:
            raise ProjectIOError("stale_project", "工程已被其他进程修改，请重新打开。")
        return project, revision

    def write(self, project: ProjectConfig, path: str | Path, expected_revision: str | None) -> str:
        """Never clobber a different/newly changed project; publish a complete validated file."""
        path = self.path(path, project=True)
        if self.revision(path) != expected_revision:
            raise ProjectIOError("stale_project", "目标已存在或工程已改变；请重新打开，未覆盖。")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".esp32mx-", suffix=".tmp")
        os.close(fd)
        tmp = Path(temp_name)
        try:
            save_project(project, tmp)
            if expected_revision is None:
                # Publish the complete file or fail if the destination already exists.
                # Never fall back to overwriting an unexpected file.
                try:
                    if os.name == "nt":
                        # Windows rename is no-clobber and works on FAT/exFAT as well as NTFS.
                        os.rename(tmp, path)
                    else:
                        os.link(tmp, path)
                except FileExistsError:
                    raise ProjectIOError("stale_project", "目标文件已存在，未覆盖。") from None
            else:
                if self.revision(path) != expected_revision:
                    raise ProjectIOError("stale_project", "保存前工程已改变，未覆盖。")
                os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        revision = self.revision(path)
        if revision is None:
            raise ProjectIOError("stale_project", "保存后工程已被其他进程移走，请重新打开。")
        return revision

    def generate(self, db: HardwareDB, project: ProjectConfig, output: str | Path) -> dict:
        folder = self.path(output)
        if folder.exists() and not folder.is_dir():
            raise ProjectIOError("invalid_path", "输出路径不是目录。")
        generator = IdfV61CodeGenerator(db, SignalRouter(db))
        if self.root is not None:
            # Preflight ALL paths the existing generator reads, including inputs which it
            # preserves rather than writes; its normal USER CODE merge still runs below.
            manifest_dir = self.path(folder / "main")
            inputs = [folder / "sdkconfig", folder / "partitions.csv",
                      manifest_dir / "idf_component.yml"]
            if manifest_dir.is_dir():
                inputs.extend(manifest_dir.glob("idf_component.yml.esp32mx-disabled.*"))
            for f in generator.preview(project).files:
                inputs.append(folder / f.rel_path)
            for f in inputs:
                self.regular(self.path(f))
        try:
            result = generator.generate_to_dir(project, folder)
        except (ValueError, UnicodeError):
            # Errors from the merger/renderer may contain user-supplied identifiers.
            raise ProjectIOError("generation_failed", "代码生成失败；请检查 DRC、现有文件和 USER CODE 区域。") from None
        # Generated C can contain Wi-Fi credentials. Don't return content or arbitrary warnings.
        return {"ok": True, "files": [item.rel_path for item in result.files],
                "warning_count": len(result.warnings)}
