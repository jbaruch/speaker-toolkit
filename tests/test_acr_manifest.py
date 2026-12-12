"""agent-plugin.yaml declares exactly the skills and rules on disk.

ACR publishes only what the manifest declares, so a skill or rule added on
disk without a declaration never reaches a consumer, and a declaration whose
file was removed fails publication.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _artifacts() -> dict:
    manifest = yaml.safe_load((ROOT / "agent-plugin.yaml").read_text(encoding="utf-8"))
    return manifest["artifacts"]


def test_every_skill_on_disk_is_declared():
    declared = sorted(entry["path"] for entry in _artifacts()["skills"])
    on_disk = sorted(
        skill.parent.relative_to(ROOT).as_posix()
        for skill in (ROOT / "skills").glob("*/SKILL.md")
    )
    assert declared == on_disk


def test_every_rule_on_disk_is_declared():
    declared = sorted(entry["path"] for entry in _artifacts()["rules"])
    on_disk = sorted(
        rule.relative_to(ROOT).as_posix() for rule in (ROOT / "rules").glob("*.md")
    )
    assert declared == on_disk
