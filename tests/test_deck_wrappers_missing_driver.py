"""Every deck-ops wrapper refuses, with an actionable message, when its driver is gone.

The wrappers used to source ensure-drivers.sh, which recreated a missing driver
from a `.txt` mirror. That restore is gone: a driver that is not next to the
wrapper means a broken install, and the wrapper must say so and stop before it
reaches PowerPoint.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = (
    Path(__file__).resolve().parents[1] / "skills" / "presentation-creator" / "scripts"
)

# wrapper -> argv builder over a dir of existing input files
WRAPPERS = {
    "apply-backgrounds": lambda d: [d / "base.pptx", d / "out.pptx", d / "in.json"],
    "build-deck": lambda d: [d / "base.pptx", d / "out.pptx", d / "in.json"],
    "expand-builds": lambda d: [d / "base.pptx", d / "out.pptx", d / "in.json"],
    "inject-notes": lambda d: [d / "base.pptx", d / "out.pptx", d / "in.json"],
    "insert-qr": lambda d: [d / "base.pptx", d / "out.pptx", d / "in.png", "1"],
    "make-bg-slide": lambda d: [d / "base.pptx", "1", d / "in.png", "T", d / "o.pptx"],
    "make-placeholder-slide": lambda d: [d / "base.pptx", d / "out.pptx", "T", "S"],
    "run-deck-ops": lambda d: [d / "base.pptx", d / "out.pptx", "a=b", "1", "x"],
}


def _install_without_drivers(tmp_path: Path) -> Path:
    """The scripts dir as an install ships it, minus every .applescript driver."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for f in SCRIPTS.glob("*"):
        if f.is_file() and f.suffix != ".applescript":
            shutil.copyfile(f, scripts / f.name)
    return scripts


@pytest.mark.parametrize("name", sorted(WRAPPERS))
def test_a_missing_driver_is_refused_with_a_reinstall_message(tmp_path, name):
    scripts = _install_without_drivers(tmp_path)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    for f in ("base.pptx", "in.json", "in.png"):
        (inputs / f).write_bytes(b"x")
    # A leftover mirror must not bring the driver back.
    (scripts / f"{name}.applescript.txt").write_text("on run\nend run\n")

    result = subprocess.run(
        ["bash", str(scripts / f"{name}.sh"), *map(str, WRAPPERS[name](inputs))],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home")},
        timeout=60,
    )

    assert result.returncode == 1, result.stderr
    assert "driver not found" in result.stderr
    assert f"{name}.applescript" in result.stderr
    assert "reinstall the plugin" in result.stderr
    assert not (scripts / f"{name}.applescript").exists()
