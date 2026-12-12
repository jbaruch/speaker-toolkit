"""Approximate ACR 7ddd025's Codex + Antigravity publication gate.

ACR's publication gate itself is the authoritative check.
"""

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BLOCK_LIMIT = 22_000
CODEX_SKILL_GROWTH = len(".codex/skills/acr__jbaruch__speaker-toolkit__") - len(
    "skills/"
)
# Begin and end markers for a standalone Codex block with LF and prefix=none.
MARKER_BYTES = 239 + 85


def test_rule_budget_and_required_reads():
    manifest = yaml.safe_load((ROOT / "agent-plugin.yaml").read_bytes())
    artifacts = manifest["artifacts"]
    skills = {skill["path"] for skill in artifacts["skills"]}
    skill_paths = "|".join(re.escape(skill) for skill in sorted(skills))
    # Approximate packageref's token starts and inline Markdown destinations.
    # Command arguments can start at whitespace even inside a code span.
    references = re.compile(
        r"(?:^|(?<=[ \t\r\n\v\f]))"
        r"(?:\[[^\[\]]*\]\(<?|[<({\[]*(?:(?:\*{1,3}|_{1,3})?\x60+)?['\"]?)"
        r"\\?(?:(?:[A-Za-z_]\w*|--?[A-Za-z0-9][A-Za-z0-9-]*)=['\"]?)?"
        rf"(?:{skill_paths})/",
        re.ASCII,
    )
    tracked = set(
        subprocess.check_output(
            ["git", "ls-files", "-z", "--", "skills"], cwd=ROOT, text=True
        ).split("\0")
    )
    total = MARKER_BYTES + len(f"## ACR package: github:{manifest['name']}\n".encode())
    for rule in artifacts["rules"]:
        source = (ROOT / rule["path"]).read_bytes()
        assert source.startswith(b"---\n"), rule["path"]
        _, delimiter, body = source.partition(b"\n---\n")
        assert delimiter and body.endswith(b"\n"), rule["path"]
        text = body.decode().replace("\r\n", "\n").replace("\r", "\n")
        total += len(f"\n### Rule: {rule['id']}\n\n".encode())
        activation = rule["activation"]
        if activation["mode"] == "paths":
            paths = ", ".join(activation["paths"])
            total += len(
                f"Apply only when a working path matches: {paths}\n\n".encode()
            )
        total += len(text.encode()) + CODEX_SKILL_GROWTH * len(references.findall(text))

        _, heading, required = text.partition("\n## Required Read\n")
        assert heading, f"{rule['path']} is missing its Required Read section"
        required = required.split("\n## ", 1)[0]
        targets = re.findall(r"read `([^`]+)` in full", required)
        assert len(targets) == 1, rule["path"]
        target = targets[0]
        assert target in {f"{skill}/references/{rule['id']}.md" for skill in skills}
        path = ROOT / target
        assert target in tracked and path.is_file() and not path.is_symlink(), target

    assert total <= BLOCK_LIMIT, (
        f"Realized ACR rule block uses {total:,} bytes (limit {BLOCK_LIMIT:,})"
    )
