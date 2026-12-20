"""Tests for notes-map.py — the presenter-notes map rendered from outline.yaml."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from conftest import CURRENT_OUTLINE_SCHEMA_VERSION

FIXTURE = Path(__file__).parent / "fixtures" / "outline-example.yaml"


def _outline(tmp_path, mutate):
    """The example outline (fully valid) after ``mutate(data)``, written to disk."""
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_OUTLINE_SCHEMA_VERSION
    mutate(data)
    path = tmp_path / "outline.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _run(notes_map, capsys, path):
    code = notes_map.main(["notes-map.py", str(path)])
    out = capsys.readouterr()
    return code, out


def test_fixture_drops_slide_up_cues_and_keeps_build_markers(notes_map, outline_schema):
    notes = notes_map.render(outline_schema.load_outline(FIXTURE))

    assert list(notes) == [str(i) for i in range(len(notes))]
    assert notes["0"].startswith(
        "[no title, no bio, no branding]\n(let the image breathe"
    )
    assert notes["1"].startswith("Three receipts like the one you just saw.")
    assert [line for line in notes["1"].splitlines() if line.startswith("[")] == [
        "[BUILD 01]",
        "[BUILD 02]",
        "[BUILD 03]",
    ]
    assert not any("SLIDE" in note for note in notes.values())
    assert notes["7"].startswith("[final image]\n")


@pytest.mark.parametrize(
    "cue,expected",
    [
        ("SLIDE 17 UP", None),
        ("SLIDE 2 UP — BUILD 00", None),
        ("SLIDE 1 UP — pause for audience vote", "[pause for audience vote]"),
        ("SLIDE 1 UP: pause", "[pause]"),
        ("SLIDE 1 UP - PUBLISHING: QR box", None),
        ("SLIDE 11 UP — final image", "[final image]"),
        ("PUBLISHING: the shownotes QR goes in the reserved box", None),
        ("publishing: lowercase is still production", None),
        ("BUILD 1", "[BUILD 01]"),
        (" BUILD 03 ", "[BUILD 03]"),
        ("PRE-SHOW: mic check", "[PRE-SHOW: mic check]"),
        ("Q&A RESERVE: the lawyer question", "[Q&A RESERVE: the lawyer question]"),
        ("TERMINAL UP", "[TERMINAL UP]"),
        ("SLIDESHOW UP", "[SLIDESHOW UP]"),
    ],
)
def test_cue_rendering(notes_map, outline_schema, cue, expected):
    item = outline_schema.ScriptItem(cue=cue)
    assert notes_map.note_line(item) == expected


def test_lines_and_parentheticals_pass_through_with_speakers(notes_map, outline_schema):
    item = outline_schema.ScriptItem
    assert notes_map.note_line(item(line="Five pillars.")) == "Five pillars."
    assert notes_map.note_line(item(parenthetical="(beat)")) == "(beat)"
    assert notes_map.note_line(item(speaker="Patrick", line="Hi.")) == "Patrick: Hi."
    assert (
        notes_map.note_line(item(speaker="Patrick", parenthetical="(to Baruch)"))
        == "Patrick: (to Baruch)"
    )


def test_issue_slide_renders_only_build_marker_and_spoken_text(
    notes_map, capsys, tmp_path
):
    # #638: SLIDE N UP + BUILD 01 + PUBLISHING: leaves only [BUILD 01] + words.
    def mutate(data):
        data["slides"][1]["builds"] = data["slides"][1]["builds"][:2]
        data["slides"][1]["script"] = [
            {"cue": "SLIDE 2 UP"},
            {"line": "Before the reveal."},
            {"cue": "BUILD 01"},
            {"line": "After the reveal."},
            {"cue": "PUBLISHING: the shownotes QR goes in the reserved box"},
        ]

    code, out = _run(notes_map, capsys, _outline(tmp_path, mutate))

    assert code == 0
    assert (
        json.loads(out.out)["1"] == "Before the reveal.\n[BUILD 01]\nAfter the reveal."
    )


def test_keys_are_deck_positions_not_outline_numbers(notes_map, outline_schema):
    def slide(n, script):
        return outline_schema.Slide.model_validate(
            {
                "n": n,
                "chapter": "c",
                "title": f"S{n}",
                "format": "FULL",
                "script": script,
            }
        )

    outline = SimpleNamespace(
        slides=[
            slide(9, [{"line": "nine"}]),
            slide(0, [{"line": "zero"}]),
            slide(4, []),
        ]
    )

    assert notes_map.render(outline) == {"0": "zero", "1": "", "2": "nine"}


def test_old_schema_outline_is_refused(notes_map, capsys, tmp_path):
    def mutate(data):
        data["schema_version"] = CURRENT_OUTLINE_SCHEMA_VERSION - 1

    path = _outline(tmp_path, mutate)

    code, out = _run(notes_map, capsys, path)

    assert code == 1
    assert out.out == ""
    assert "schema" in out.err


def test_usage_error_exits_2(notes_map, capsys):
    assert notes_map.main(["notes-map.py"]) == 2
    assert "usage" in capsys.readouterr().err


def test_build_expansion_manifest_accepts_rendered_map(
    notes_map, outline_schema, build_expansion_manifest, tmp_path
):
    # The rendered map feeds build-expansion-manifest unchanged: slide 2's note
    # splits at its [BUILD NN] markers, one segment per frame.
    from PIL import Image

    notes = notes_map.render(outline_schema.load_outline(FIXTURE))
    talk = tmp_path / "talk"
    talk.mkdir()
    outline = talk / "outline.yaml"
    outline.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    builds = talk / "illustrations" / "builds"
    builds.mkdir(parents=True)
    for step in range(4):
        Image.new("RGB", (16, 9)).save(builds / f"slide-02-build-{step:02d}.jpg")

    manifest = build_expansion_manifest.build_manifest(outline, builds, notes)
    expanded = build_expansion_manifest.expanded_notes(manifest, notes)

    frames = manifest["builds"][0]["frame_notes"]
    assert len(frames) == 4
    assert frames[0].startswith("Three receipts")
    assert frames[1].startswith("First — the agent removed input validation")
    assert frames[3].startswith("Third — the agent rewrote a VAT")
    assert not any("[BUILD" in frame for frame in frames)
    assert expanded["0"] == notes["0"]
    assert expanded[str(len(notes) + 2)] == notes[str(len(notes) - 1)]


@pytest.mark.parametrize(
    "mutate,message",
    [
        (lambda d: d["slides"].reverse(), "not in ascending order"),
        (lambda d: d["slides"][0].update(big_idea=True), "big_idea"),
    ],
    ids=["unordered-slides", "second-big-idea"],
)
def test_outline_failing_full_validation_is_refused(
    notes_map, capsys, tmp_path, mutate, message
):
    # Non-owner readers take only a fully valid outline: these invariants are
    # ones the partial view skips.
    code, out = _run(notes_map, capsys, _outline(tmp_path, mutate))

    assert code == 1
    assert out.out == ""
    assert message in out.err
    assert "presentation-creator" in out.err
