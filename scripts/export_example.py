"""Export a checked .esp32mx example to a new/empty directory; never flash hardware."""

import argparse
from pathlib import Path

from esp32cubemx.codegen.generator import IdfV61CodeGenerator
from esp32cubemx.core.contracts import DiagnosticSeverity
from esp32cubemx.core.drc import DRCEngine
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import load_project, sync_hardware_variant
from esp32cubemx.core.router import SignalRouter


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="saved .esp32mx project")
    parser.add_argument("output", type=Path, help="new or empty output directory")
    args = parser.parse_args()
    if args.output.exists() and (not args.output.is_dir() or any(args.output.iterdir())):
        parser.error("output directory must be new or empty")

    db = HardwareDB()
    router = SignalRouter(db)
    project = load_project(args.project)
    sync_hardware_variant(project, db)
    findings = DRCEngine(db, router).run_checks(project)
    for item in findings:
        print(f"{item.severity.value} {item.code}: {item.message}")
    if any(item.severity == DiagnosticSeverity.ERROR for item in findings):
        return 1
    result = IdfV61CodeGenerator(db, router).generate_to_dir(project, args.output)
    for warning in result.warnings:
        print(f"warning: {warning}")
    print(f"{project.hardware.chip_id}: wrote {len(result.files)} files to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
