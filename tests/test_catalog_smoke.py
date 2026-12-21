"""Integration checks from the hardware catalogue through an exported project."""
import pytest

from esp32cubemx.codegen.generator import IdfV61CodeGenerator
from esp32cubemx.core.contracts import TargetType
from esp32cubemx.core.drc import DRCEngine
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import create_default_project, load_project, save_project
from esp32cubemx.core.router import SignalRouter


@pytest.mark.parametrize(
    "target",
    ("esp32", "esp32c3", "esp32c5", "esp32c6", "esp32c61", "esp32p4", "esp32s3", "esp32s31"),
)
def test_bare_target_can_round_trip_and_generate(target, tmp_path):
    db = HardwareDB()
    router = SignalRouter(db)
    project = create_default_project(db, TargetType.CHIP, target, project_name=f"{target}_demo")
    config = tmp_path / "project.esp32mx"
    save_project(project, config)
    reloaded = load_project(config)
    assert reloaded.hardware.chip_id == target
    assert reloaded == project
    assert not [item for item in DRCEngine(db, router).run_checks(reloaded) if item.severity.value == "error"]
    generated = tmp_path / "generated"
    IdfV61CodeGenerator(db, router).generate_to_dir(reloaded, generated)
    assert f'CONFIG_IDF_TARGET="{target}"' in (generated / "sdkconfig.defaults").read_text()
    assert (generated / "main" / "esp32mx_periph.c").is_file()
