"""Guards for commands that must work from an installed plugin mount."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_ROOT = REPO_ROOT / "skills"
EXPECTED_SKILLS = {
    "illustrations",
    "screencast-recorder",
    "screencast-editor",
    "presentation-creator",
    "presentation-builder",
    "presentation-publisher",
    "cfp-writer",
    "shownotes-publisher",
    "vault-clarification",
    "vault-ingress",
    "vault-profile",
    "shorts-producer",
}
ROOT_TOKEN = "{speaker_toolkit_root}"
ACR_READING = (
    "In an ACR install this skill's directory is named\n"
    "`acr__jbaruch__speaker-toolkit__<skill>`; there, read every\n"
    "`{speaker_toolkit_root}/skills/<name>/` path and every relative link into\n"
    "another skill's `<name>/` as sibling `acr__jbaruch__speaker-toolkit__<name>/`."
)
SHELL_LANGUAGES = {"bash", "sh", "shell", "zsh"}
FENCE_RE = re.compile(r"^\s*```(?P<language>[A-Za-z0-9_-]*)\s*$")
INLINE_CODE_RE = re.compile(r"`(?P<code>[^`\n]+)`")
UNROOTED_TOOLKIT_PATH_RE = re.compile(
    r"(?<!\{speaker_toolkit_root\}/)"
    r"(?<![A-Za-z0-9_.-])"
    r"(?P<path>(?:skills|rules)/[A-Za-z0-9_.@/{}/-]+)"
)
ROOTED_TOOLKIT_PATH_RE = re.compile(
    r"\{speaker_toolkit_root\}/"
    r"(?P<path>(?:skills|rules)/[A-Za-z0-9_.@/-]+)"
)
COMMAND_LAUNCHER_RE = re.compile(r'^\s*(?:python(?:3)?|bash|sh|"?\{python_path\}"?)\s+')
DIRECT_SCRIPT_COMMAND_RE = re.compile(
    r'^\s*"?(?:\{speaker_toolkit_root\}/)?(?:skills|rules)/\S+\.(?:py|sh)"?\s+\S'
)
COMMAND_CONTEXT_RE = re.compile(
    r"\b(?:run|running|execute|executing|invoke|invoking|via|with|use|using)\b"
    r"[^`]{0,60}$",
    re.IGNORECASE,
)
BARE_PYTHON_TOOLKIT_COMMAND_RE = re.compile(
    r"(?:^|[|;&]\s*)python(?:3)?\s+"
    r'"?\{speaker_toolkit_root\}/skills/'
)


def _shipped_skill_paths() -> tuple[Path, ...]:
    return tuple(sorted(SKILLS_ROOT.glob("*/SKILL.md")))


def _command_doc_paths() -> tuple[Path, ...]:
    references = SKILLS_ROOT.glob("*/references/**/*.md")
    return tuple(sorted({*_shipped_skill_paths(), *references}))


def _rule_paths() -> tuple[Path, ...]:
    return tuple(sorted((REPO_ROOT / "rules").glob("*.md")))


def _configured_interpreter_workflow_doc_paths() -> tuple[Path, ...]:
    paths: set[Path] = set()
    for skill_name in (
        "presentation-creator",
        "presentation-builder",
        "presentation-publisher",
        "cfp-writer",
        "vault-clarification",
        "vault-ingress",
        "vault-profile",
    ):
        skill_root = SKILLS_ROOT / skill_name
        paths.add(skill_root / "SKILL.md")
        paths.update((skill_root / "references").rglob("*.md"))
    return tuple(sorted(paths))


def _shell_command_lines(text: str) -> Iterator[tuple[int, str]]:
    language: str | None = None
    for line_number, line in enumerate(text.splitlines(), start=1):
        fence = FENCE_RE.match(line)
        if fence:
            if language is None:
                language = fence.group("language").lower()
            else:
                language = None
            continue
        if language in SHELL_LANGUAGES:
            yield line_number, line


def _inline_command_spans(text: str) -> Iterator[tuple[int, str]]:
    previous_line = ""
    for line_number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("|"):
            previous_line = line
            continue
        for match in INLINE_CODE_RE.finditer(line):
            if (
                match.start() > 0
                and line[match.start() - 1] == "["
                and line[match.end() :].startswith("](")
            ):
                continue
            code = match.group("code")
            context = f"{previous_line.strip()} {line[: match.start()]}"
            if (
                COMMAND_LAUNCHER_RE.match(code)
                or DIRECT_SCRIPT_COMMAND_RE.match(code)
                or COMMAND_CONTEXT_RE.search(context)
            ):
                yield line_number, code
        previous_line = line


def test_every_shipped_skill_defines_an_installed_plugin_root() -> None:
    skill_paths = _shipped_skill_paths()
    assert {path.parent.name for path in skill_paths} == EXPECTED_SKILLS

    for path in skill_paths:
        text = path.read_text(encoding="utf-8")
        assert "absolute path of this loaded `SKILL.md`" in text, path
        assert "two directories above the directory\ncontaining this file" in text, path
        assert "Never derive it from the consumer working directory" in text, path
        assert "Treat `{speaker_toolkit_root}` as absolute" in text, path
        assert ACR_READING in text, path


def _declared_lookup(skill_md: Path) -> Path:
    """`rules/toolkit-root-lookup.md`: two directories above the SKILL.md's."""
    return skill_md.resolve().parent.parent.parent


def _rooted_targets() -> set[str]:
    return {
        match.group("path")
        for path in _command_doc_paths()
        for match in ROOTED_TOOLKIT_PATH_RE.finditer(path.read_text(encoding="utf-8"))
    }


@pytest.mark.parametrize("layout", ["clone", "installed-mount"])
def test_the_declared_lookup_resolves_the_plugin_root(tmp_path, layout) -> None:
    """From a clone or an install, every skill finds this plugin and its targets."""
    if layout == "clone":
        root = REPO_ROOT
    else:
        root = tmp_path / "plugins" / "speaker-toolkit"
        for shipped in ("skills", "rules"):
            shutil.copytree(REPO_ROOT / shipped, root / shipped, symlinks=True)
        shutil.copy2(REPO_ROOT / "agent-plugin.yaml", root / "agent-plugin.yaml")
    targets = _rooted_targets()
    kinds = {
        "file" if (REPO_ROOT / target).is_file() else "directory" for target in targets
    }
    # Commands name both: scripts, and data directories passed as arguments.
    assert kinds == {"file", "directory"}, kinds

    for skill_md in sorted((root / "skills").glob("*/SKILL.md")):
        resolved = _declared_lookup(skill_md)
        assert resolved == root.resolve(), skill_md
        manifest = yaml.safe_load(
            (resolved / "agent-plugin.yaml").read_text(encoding="utf-8")
        )
        assert manifest["name"] == "jbaruch/speaker-toolkit"
        assert f"skills/{skill_md.parent.name}" in {
            entry["path"] for entry in manifest["artifacts"]["skills"]
        }
        missing = sorted(
            target for target in targets if not (resolved / target).exists()
        )
        assert not missing, (skill_md, missing)
        # A file or a directory, either way contained in the plugin root.
        escaped = sorted(
            target
            for target in targets
            if not (resolved / target).resolve().is_relative_to(resolved)
        )
        assert not escaped, (skill_md, escaped)


def test_operational_toolkit_paths_are_rooted() -> None:
    failures: list[str] = []
    for path in _command_doc_paths():
        text = path.read_text(encoding="utf-8")
        command_surfaces = [
            *_shell_command_lines(text),
            *_inline_command_spans(text),
        ]
        for line_number, command in command_surfaces:
            for match in UNROOTED_TOOLKIT_PATH_RE.finditer(command):
                failures.append(
                    f"{path.relative_to(REPO_ROOT)}:{line_number}: "
                    f"unrooted {match.group('path')!r} in {command!r}"
                )

    assert not failures, "\n" + "\n".join(failures)


def test_rooted_toolkit_paths_exist_in_the_package_source() -> None:
    missing: list[str] = []
    seen = 0
    for path in _command_doc_paths():
        text = path.read_text(encoding="utf-8")
        for match in ROOTED_TOOLKIT_PATH_RE.finditer(text):
            seen += 1
            target = REPO_ROOT / match.group("path")
            if not target.exists():
                missing.append(f"{path.relative_to(REPO_ROOT)}: {match.group('path')}")

    assert seen > 0
    assert not missing, "\n" + "\n".join(missing)


def test_rule_prose_and_skill_cross_references_use_repo_relative_paths() -> None:
    failures: list[str] = []
    for path in _rule_paths():
        text = path.read_text(encoding="utf-8")
        for match in ROOTED_TOOLKIT_PATH_RE.finditer(text):
            failures.append(
                f"{path.relative_to(REPO_ROOT)}: rooted rule path "
                f"{match.group('path')!r}"
            )

    for path in _shipped_skill_paths():
        text = path.read_text(encoding="utf-8")
        for match in ROOTED_TOOLKIT_PATH_RE.finditer(text):
            if match.group("path").endswith(".md"):
                failures.append(
                    f"{path.relative_to(REPO_ROOT)}: rooted cross-reference "
                    f"{match.group('path')!r}"
                )

    assert not failures, "\n" + "\n".join(failures)


def test_every_shipped_rule_declares_an_explicit_scope() -> None:
    failures: list[str] = []
    for path in _rule_paths():
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n") or "\n---\n" not in text[4:]:
            failures.append(f"{path.relative_to(REPO_ROOT)}: missing YAML frontmatter")
            continue
        frontmatter = text.split("\n---\n", 1)[0][4:]
        always_apply = re.search(r"(?m)^alwaysApply: (true|false)$", frontmatter)
        if always_apply is None:
            failures.append(
                f"{path.relative_to(REPO_ROOT)}: missing boolean alwaysApply"
            )
            continue
        has_apply_to = re.search(r"(?m)^applyTo: .+$", frontmatter) is not None
        if always_apply.group(1) == "true" and has_apply_to:
            failures.append(
                f"{path.relative_to(REPO_ROOT)}: always-on rule must omit applyTo"
            )
        if always_apply.group(1) == "false" and not has_apply_to:
            failures.append(
                f"{path.relative_to(REPO_ROOT)}: conditional rule must declare applyTo"
            )

    assert not failures, "\n" + "\n".join(failures)


def test_interpreter_bound_workflows_use_the_configured_interpreter() -> None:
    failures: list[str] = []
    for path in _configured_interpreter_workflow_doc_paths():
        text = path.read_text(encoding="utf-8")
        command_surfaces = [
            *_shell_command_lines(text),
            *_inline_command_spans(text),
        ]
        for line_number, command in command_surfaces:
            if BARE_PYTHON_TOOLKIT_COMMAND_RE.search(command):
                failures.append(
                    f"{path.relative_to(REPO_ROOT)}:{line_number}: {command!r}"
                )

    assert not failures, (
        "vault-owned commands must use the tracking database's `{python_path}`; "
        "bare Python can select a different environment:\n" + "\n".join(failures)
    )


def test_profile_interpreter_authority_survives_the_ingress_handoff() -> None:
    profile = (SKILLS_ROOT / "vault-profile" / "SKILL.md").read_text(encoding="utf-8")
    ingress = (SKILLS_ROOT / "vault-ingress" / "SKILL.md").read_text(encoding="utf-8")
    bootstrap = (
        SKILLS_ROOT / "vault-ingress" / "references" / "bootstrap-and-preflight.md"
    ).read_text(encoding="utf-8")

    assert "read `config.python_path` from that tracking\ndatabase" in profile
    assert "interpreter\nauthority for every operational command" in profile
    assert "re-read the database and require the stored value to match" in profile
    assert "Never fall back to whichever `python3` happens to be on `PATH`" in profile
    assert (
        '"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py"'
        in profile
    )
    assert "exact\ndatabase-configured `{python_path}` as handoff context" in ingress
    assert "rejects a missing or mismatched interpreter" in ingress
    assert (
        '"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/'
        'scan-shownotes.py"' in bootstrap
    )


def test_profile_requires_source_video_lane_before_freshness_work() -> None:
    profile = (SKILLS_ROOT / "vault-profile" / "SKILL.md").read_text(encoding="utf-8")

    runtime_gate = "--lanes core,source-video --require-lanes core,source-video"
    assert runtime_gate in profile
    assert profile.index(runtime_gate) < profile.index("## Step 1 — Load Vault Sources")
    for field in (
        "structured_data.video_extraction.source_video_path",
        "video_local_path",
        "video_path",
    ):
        assert field in profile
    assert "do not pre-open, hash, hydrate, or invoke\n`ffprobe`" in profile
    assert (
        "independently verified transcript, PDF, and PPTX evidence remains valid"
        in profile
    )


def test_profile_requires_the_media_lane_before_declared_audio_reads() -> None:
    profile = (SKILLS_ROOT / "vault-profile" / "SKILL.md").read_text(encoding="utf-8")

    media_gate = "--lanes core,source-media --require-lanes core,source-media"
    assert media_gate in profile
    assert "`local_audio`" in profile
    assert profile.index(media_gate) < profile.index("## Step 1 — Load Vault Sources")


def test_profile_construction_rules_are_linked_and_shipped() -> None:
    skill_path = SKILLS_ROOT / "vault-profile" / "SKILL.md"
    reference = (
        SKILLS_ROOT / "vault-profile" / "references" / "profile-construction-rules.md"
    )
    skill = skill_path.read_text(encoding="utf-8")
    rules = reference.read_text(encoding="utf-8")

    assert len(skill.splitlines()) <= 254
    assert (
        "[profile-construction-rules.md]"
        "(references/profile-construction-rules.md)" in skill
    )
    assert "Copy the loader's complete `classification_policy` stamp unchanged" in rules
    assert "policy-comparison identity" not in rules
    assert "canonical SHA-256" not in rules
    assert "pattern-generation\nreset" in rules

    shipped = (
        reference,
        SKILLS_ROOT
        / "vault-profile"
        / "references"
        / "pattern-classification-policy-v1.json",
        SKILLS_ROOT / "vault-profile" / "scripts" / "classify-pattern-profile.py",
        SKILLS_ROOT / "vault-profile" / "scripts" / "pattern_classification_runtime.py",
    )
    for path in shipped:
        assert path.is_file(), path
        relative = path.relative_to(REPO_ROOT)
        ignore_check = subprocess.run(
            ["git", "check-ignore", "--no-index", "--quiet", "--", str(relative)],
            cwd=REPO_ROOT,
            check=False,
        )
        assert ignore_check.returncode == 1, (
            f"{relative} is excluded from the published plugin"
        )


def test_profile_schema_delegates_policy_arithmetic_to_classifier() -> None:
    schema = (
        SKILLS_ROOT / "vault-profile" / "references" / "speaker-profile-schema.md"
    ).read_text(encoding="utf-8")

    assert "#### Classifier-Owned Policy Semantics" in schema
    assert "references/pattern-classification-policy-v1.json" in schema
    assert "scripts/classify-pattern-profile.py" in schema
    assert "Bundled Default Thresholds" not in schema
    assert "`E/A`" not in schema
    assert "`D/A`" not in schema
    assert "5+5" not in schema
    assert "canonical sorted" not in schema
    assert (
        '"semantic_sha256": "<classifier-produced 64-character lowercase hex digest>"'
        in schema
    )
    assert (
        '"semantic_sha256": '
        '"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"'
        not in schema
    )
    for classifier_owned_field in (
        '"minimum_applicable"',
        '"minimum_evaluable"',
        '"minimum_lower"',
        '"minimum_detections"',
        '"maximum_upper_exclusive"',
        '"member_counts"',
        '"maximum_results"',
        '"minimum_comparable_talks"',
        '"window_size"',
        '"score_delta"',
        '"breadth_delta"',
        '"pattern_movement_delta"',
    ):
        assert classifier_owned_field not in schema


def test_profile_construction_rules_delegate_availability_to_classifier() -> None:
    rules = (
        SKILLS_ROOT / "vault-profile" / "references" / "profile-construction-rules.md"
    ).read_text(encoding="utf-8")

    assert "skills/vault-profile/scripts/classify-pattern-profile.py" in rules
    assert "`classification_availability` output unchanged" in rules
    for duplicated_predicate in (
        "their exact opportunity bounds",
        "shared non-null opportunity identity",
        "selected ten talks",
    ):
        assert duplicated_predicate not in rules
