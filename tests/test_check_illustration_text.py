"""Illustration text review with fixed OCR responses in place of Apple Vision."""

import json
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest
import yaml
from PIL import Image

from conftest import CURRENT_OUTLINE_SCHEMA_VERSION, _import_script

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "illustrations" / "scripts"
review = _import_script(
    SCRIPTS / "check-illustration-text.py", "check_illustration_text"
)
OVERLAP_DECLARATIONS = [f"CONTROL PANEL {i}" for i in range(10)]
OVERLAP_OCR = list("CONTROLPAN") * 3


def test_matcher_reports_both_directions_and_keeps_repeated_text_visible():
    actual = review.diff_text(
        ["Reset the main switch", "A#12 @ 90%", "ABCDEF", "Missing item"],
        ["Reset the", "main", "swltch", "a #12@90%", "ABCDEG", "abcdeg", "DRAFT"],
    )
    assert actual == {
        "misses": ["Missing item"],
        "extras": ["abcdeg", "DRAFT"],
        "licensed": [],
    }


@pytest.mark.parametrize(
    "declared,ocr_lines,misses,extras",
    [
        (["RELEASE CHECKLIST"], ["RELEASE", "DRAFT", "CHECKLIST"], [], ["DRAFT"]),
        (["TOP", "TOP SECRET"], ["TOP", "SECRET", "TOP"], [], []),
        (["CONTROL PANEL", "ON"], ["CONTROL", "ON", "PANEL"], [], []),
        (["TOP SECRET", "TOP LEVEL"], ["TOP", "LEVEL", "TOP", "SECRET"], [], []),
        (
            ["RELEASE INSTRUCTIONS", "ON"],
            ["RELEASE", "ON", "INSTRUCTIONS DRAFT"],
            [],
            ["DRAFT"],
        ),
        (
            ["FINAL CRAFT REVIEW", "ON"],
            ["FINAL", "ON", "DRAFT", "REVIEW"],
            ["FINAL CRAFT REVIEW"],
            ["DRAFT"],
        ),
        (OVERLAP_DECLARATIONS, OVERLAP_OCR, OVERLAP_DECLARATIONS, OVERLAP_OCR),
        (["ANGLE @ 90%"], ["Angle@90%#12!"], [], ["#12!"]),
    ],
    ids=[
        "undeclared-stamp",
        "shared-prefix",
        "interleaved-label",
        "reordered-shared-prefix",
        "extra-on-matched-line",
        "fuzzy-cutoff",
        "many-overlapping-fragments",
        "extra-attached-to-matched-symbol",
    ],
)
def test_matcher_compares_words_independently_of_lines(
    declared, ocr_lines, misses, extras
):
    assert review.diff_text(declared, ocr_lines) == {
        "misses": misses,
        "extras": extras,
        "licensed": [],
    }


def test_matcher_applies_licence_to_lines_with_unmatched_words():
    actual = review.diff_text(
        ["ALPHA BRAVO CHARLIE DELTA", "ONE TWO THREE FOUR FIVE"],
        ["Alpha", "Bravo Fictional Charlie sign!", "Delta", "Extra seal"],
        licence=1,
    )
    assert actual == {
        "misses": ["ONE TWO THREE FOUR FIVE"],
        "extras": ["Extra seal"],
        "licensed": ["Fictional sign!"],
    }


def test_matcher_prefers_exact_matches_then_the_best_fuzzy_ratio():
    assert review.diff_text(
        ["ABCDEFGH", "ABCDEFGHIJ", "ON", "WORD"],
        ["ABCDEFXH", "ABCDEFG", "ABCDEFGHIJ", "NO WOR", "!!!"],
    ) == {
        "misses": ["ON", "WORD"],
        "extras": ["ABCDEFXH", "NO WOR"],
        "licensed": [],
    }


@pytest.mark.parametrize(
    "declared,ocr_lines",
    [
        (["STARTED", "STARTER"], ["STARTE", "ST4RTED"]),
        (["A#12 @ 90%"], ["a #12@90%"]),
    ],
    ids=["maximum-fuzzy-assignment", "symbol-spacing"],
)
def test_matcher_finds_all_declared_text(declared, ocr_lines):
    assert review.diff_text(declared, ocr_lines) == {
        "misses": [],
        "extras": [],
        "licensed": [],
    }


def _outline(tmp_path, composition, *, footer_style=False):
    fixture = Path(__file__).parent / "fixtures" / "outline-example.yaml"
    data = yaml.safe_load(fixture.read_text())
    anchor = {
        "model": "imagen-4",
        "full": "Ink",
        "imgtxt": "Ink",
        "conventions": "Black ink on paper",
        "composition": composition,
        "embedded_footer": "Speaker @ 2026",
    }
    if footer_style:
        anchor["footer_style"] = {}
    slide = {
        "n": 0,
        "chapter": "main",
        "title": "Planning title",
        "format": "FULL",
        "image_prompt": "A storefront.",
        "labels": [{"object": "storefront", "text": "Corner #1"}],
    }
    outline = tmp_path / "outline.yaml"
    outline.write_text(
        yaml.safe_dump(
            {
                "schema_version": CURRENT_OUTLINE_SCHEMA_VERSION,
                "talk": data["talk"],
                "slides": [
                    slide | {"text_overlay": "Visible Title"},
                    slide | {"n": 1, "text_overlay": " NoNe "},
                    slide | {"n": 2},
                    {
                        "n": 3,
                        "chapter": "main",
                        "title": "Unillustrated slide",
                        "format": "FULL",
                    },
                ],
                "style_anchor": anchor,
            }
        )
    )
    return outline


def _mock_macos(monkeypatch):
    monkeypatch.setattr(
        review, "sys", SimpleNamespace(platform="darwin", stderr=review.sys.stderr)
    )
    monkeypatch.setattr(review.shutil, "which", lambda _: "/usr/bin/swift")


@pytest.mark.parametrize(
    ("declared", "ocr_lines", "expected"),
    [
        (["Привет"], [], {"misses": ["Привет"], "extras": [], "licensed": []}),
        (
            ["TITLE"],
            ["TITLE", "秘密"],
            {"misses": [], "extras": ["秘密"], "licensed": []},
        ),
        (["Café"], ["CAFE"], {"misses": [], "extras": [], "licensed": []}),
        (
            ["B"],
            ["Cafe\u0301-B"],
            {"misses": [], "extras": ["Cafe\u0301"], "licensed": []},
        ),
        (["$"], [], {"misses": ["$"], "extras": [], "licensed": []}),
        (["TITLE"], ["TITLE", "$"], {"misses": [], "extras": ["$"], "licensed": []}),
        (["!!!"], [], {"misses": ["!!!"], "extras": [], "licensed": []}),
        (["___"], [], {"misses": ["___"], "extras": [], "licensed": []}),
        (["\u00b4"], [], {"misses": ["\u00b4"], "extras": [], "licensed": []}),
        (
            ["___", "\u00b4"],
            ["___ \u00b4"],
            {"misses": [], "extras": [], "licensed": []},
        ),
        (["\u0301"], [], {"misses": ["\u0301"], "extras": [], "licensed": []}),
        (["\u0301"], ["\u0301"], {"misses": [], "extras": [], "licensed": []}),
        (["$5"], ["$5"], {"misses": [], "extras": [], "licensed": []}),
        (["TITLE"], ["TITLE."], {"misses": [], "extras": [], "licensed": []}),
    ],
    ids=[
        "missing-cyrillic",
        "extra-japanese",
        "accent-folded",
        "combining-mark",
        "missing-symbol",
        "extra-symbol",
        "missing-punctuation-only",
        "missing-underscores",
        "missing-spacing-accent",
        "underscores-and-accent-found",
        "missing-lone-mark",
        "lone-mark-found",
        "symbol-with-digit",
        "punctuation-noise",
    ],
)
def test_matcher_handles_non_ascii_text(declared, ocr_lines, expected):
    assert review.diff_text(declared, ocr_lines) == expected


@pytest.mark.parametrize(
    "composition,footer_style",
    [("poster-theatrical", True), ("poster-theatrical", False), ("standard", False)],
)
def test_cli_projects_declared_strings_and_scans_each_plate(
    tmp_path, monkeypatch, capsys, composition, footer_style
):
    outline = _outline(tmp_path, composition, footer_style=footer_style)
    folder = tmp_path / "illustrations"
    folder.mkdir()
    images = [folder / f"slide-{i:02d}.png" for i in range(3)]
    for image in images:
        Image.new("RGB", (800, 450), "black").save(image)
    _mock_macos(monkeypatch)
    before = [image.read_bytes() for image in images]

    def run(argv, **kwargs):
        assert argv[0] == "/usr/bin/swift"
        script = Path(argv[1])
        assert script.name == "illustration-ocr.swift"
        assert script.read_bytes() == (SCRIPTS / script.name).read_bytes()
        scanned = list(map(Path, argv[2:]))
        assert len(scanned) == 3
        if footer_style:
            for path in scanned:
                with Image.open(path) as image:
                    assert image.getbbox() is not None
        else:
            assert scanned == images
        return CompletedProcess(
            argv,
            0,
            json.dumps(
                [
                    {"lines": ["Visible Title", "Corner #1", "Speaker @ 2026"]},
                    {"lines": ["Corner #1", "Speaker @ 2026", "DRAFT"]},
                    {"lines": ["Corner #1"]},
                ]
            ),
            "",
        )

    monkeypatch.setattr(review.subprocess, "run", run)
    assert review.main([str(outline)]) == 1
    result = capsys.readouterr()
    reports = json.loads(result.out)
    assert [row["slide"] for row in reports] == [0, 1, 2]
    assert [row["image"] for row in reports] == list(map(str, images))
    assert [row["misses"] for row in reports] == [
        [],
        [],
        ["Planning title", "Speaker @ 2026"]
        if composition == "poster-theatrical"
        else [],
    ]
    assert [row["extras"] for row in reports] == (
        [[], ["DRAFT"], []]
        if composition == "poster-theatrical"
        else [["Visible Title", "Speaker @ 2026"], ["Speaker @ 2026", "DRAFT"], []]
    )
    assert result.err == ""
    assert [image.read_bytes() for image in images] == before


@pytest.mark.parametrize(
    "returncode,stdout,stderr,expected_exit,diagnostic",
    [
        (0, '[{"lines": ["Corner #1"]}]', "", 0, ""),
        (0, '[{"error": "Unreadable image"}]', "", 2, "Unreadable image"),
        (1, "", "Swift toolchain missing", 2, "Swift toolchain missing"),
        (0, "[]", "", 2, "invalid OCR batch"),
        (0, '[{"lines": [42]}]', "", 2, "invalid OCR row"),
        (0, "invalid", "", 2, "invalid JSON"),
    ],
)
def test_cli_handles_vision_results_for_a_versioned_image(
    tmp_path, monkeypatch, capsys, returncode, stdout, stderr, expected_exit, diagnostic
):
    outline = _outline(tmp_path, "standard")
    candidate = tmp_path / "slide-01-v2.png"
    _mock_macos(monkeypatch)

    def run(argv, **kwargs):
        assert argv[2:] == [str(candidate)]
        return CompletedProcess(argv, returncode, stdout, stderr)

    monkeypatch.setattr(review.subprocess, "run", run)
    assert review.main([str(outline), str(candidate)]) == expected_exit
    result = capsys.readouterr()
    if diagnostic:
        assert diagnostic in result.err
    if expected_exit == 0 or diagnostic == "Unreadable image":
        assert json.loads(result.out) == [
            {
                "slide": 1,
                "image": str(candidate),
                "misses": [],
                "extras": [],
                "licensed": [],
                **({"error": diagnostic} if expected_exit else {}),
            }
        ]
    else:
        assert result.out == ""


@pytest.mark.parametrize(
    "platform,swift,diagnostic",
    [
        ("linux", "/usr/bin/swift", "Run on macOS"),
        ("darwin", None, "xcode-select --install"),
        ("darwin", "/usr/bin/swift", "Generate the missing image"),
    ],
)
def test_preflight_refusals(tmp_path, monkeypatch, capsys, platform, swift, diagnostic):
    outline = _outline(tmp_path, "standard")
    _mock_macos(monkeypatch)
    monkeypatch.setattr(review.sys, "platform", platform)
    monkeypatch.setattr(review.shutil, "which", lambda _: swift)
    assert review.main([str(outline)]) == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert diagnostic in result.err
