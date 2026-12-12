"""Guard ACR's Codex + Antigravity publication realization gate."""

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
# At ACR 7ddd025 the shared AGENTS.md adds 2,138 wrapper bytes and 38
# per rebased skill path. Leave room under 20,000 (hard limit 24,000).
BODY_LIMIT = 17_000


def test_rule_budget_and_required_reads():
    artifacts = yaml.safe_load((ROOT / "agent-plugin.yaml").read_bytes())["artifacts"]
    skills = {skill["path"] for skill in artifacts["skills"]}
    tracked = set(
        subprocess.check_output(
            ["git", "ls-files", "-z", "--", "skills"], cwd=ROOT, text=True
        ).split("\0")
    )
    total = 0
    for rule in artifacts["rules"]:
        source = (ROOT / rule["path"]).read_bytes()
        assert source.startswith(b"---\n"), rule["path"]
        _, delimiter, body = source.partition(b"\n---\n")
        assert delimiter and body.endswith(b"\n"), rule["path"]
        total += len(body)

        required = (
            body.decode("utf-8").split("## Required Read\n", 1)[1].split("\n## ", 1)[0]
        )
        targets = re.findall(r"read `([^`]+)` in full", required)
        assert len(targets) == 1, rule["path"]
        target = targets[0]
        assert target in {f"{skill}/references/{rule['id']}.md" for skill in skills}
        path = ROOT / target
        assert target in tracked and path.is_file() and not path.is_symlink(), target

    assert total <= BODY_LIMIT, (
        f"ACR rule bodies use {total} bytes (limit {BODY_LIMIT})"
    )
