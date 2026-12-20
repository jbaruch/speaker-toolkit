"""Tests for generate-illustrations.py — outline parsing and slide selection (no API calls).

parse_outline reads outline.yaml (the single source of truth) and projects it
onto the generator's view; these tests drive the canonical fixture.
"""

import copy
import hashlib
import io
import json
import os
import urllib.error
from email.message import Message
from pathlib import Path

import pytest
import yaml

from conftest import CURRENT_OUTLINE_SCHEMA_VERSION

FIXTURE = Path(__file__).parent / "fixtures" / "outline-example.yaml"
_FIXTURE_DATA = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))


def _write_outline(
    tmp_path,
    *,
    slides,
    model: str | None = "imagen-4",
    composition=None,
    embedded_footer=None,
    text_treatment=None,
    footer_style=None,
    footer_treatment=None,
    title_cap_height_pct=None,
    footer_cap_height_pct=None,
    style_references=None,
    name="outline.yaml",
):
    """Write a minimal valid outline.yaml (partial view) for parser tests.

    Reuses the canonical fixture's talk block, then sets the style anchor and
    the slides the test cares about. parse_outline reads it via
    load_outline_partial, so full-deck invariants are not required.
    """
    data = {
        "schema_version": CURRENT_OUTLINE_SCHEMA_VERSION,
        "talk": copy.deepcopy(_FIXTURE_DATA["talk"]),
        "slides": slides,
    }
    if model:
        anchor = {
            "model": model,
            "full": "A clean editorial illustration, 16:9.",
            "imgtxt": "A portrait illustration, 2:3.",
            "conventions": "Recurring motif.",
        }
        if composition is not None:
            anchor["composition"] = composition
        if embedded_footer is not None:
            anchor["embedded_footer"] = embedded_footer
        if text_treatment is not None:
            anchor["text_treatment"] = text_treatment
        if footer_style is not None:
            anchor["footer_style"] = footer_style
        if footer_treatment is not None:
            anchor["footer_treatment"] = footer_treatment
        if title_cap_height_pct is not None:
            anchor["title_cap_height_pct"] = title_cap_height_pct
        if footer_cap_height_pct is not None:
            anchor["footer_cap_height_pct"] = footer_cap_height_pct
        if style_references is not None:
            anchor["style_references"] = style_references
        data["style_anchor"] = anchor
    p = tmp_path / name
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return p


def test_parse_model(generate_illustrations):
    result = generate_illustrations.parse_outline(FIXTURE)
    assert result["model"] == "imagen-4"


def test_parse_anchors(generate_illustrations):
    result = generate_illustrations.parse_outline(FIXTURE)
    # Anchors are keyed by the format token the generator resolves against.
    assert "FULL" in result["anchors"]
    assert "IMG+TXT" in result["anchors"]
    assert "Photorealistic" in result["anchors"]["FULL"]


def test_parse_anchors_fold_in_conventions(generate_illustrations):
    # #83: the required `conventions` block holds deck-wide, generation-relevant
    # style rules. It must be folded into EVERY format's anchor so it reaches the
    # model on every slide — parsing it but never injecting it was the bug.
    result = generate_illustrations.parse_outline(FIXTURE)
    assert "brass compass" in result["anchors"]["FULL"]
    assert "brass compass" in result["anchors"]["IMG+TXT"]
    # Also surfaced raw for callers/tests.
    assert result["conventions"] and "brass compass" in result["conventions"]


def test_parse_anchors_no_conventions_is_clean(generate_illustrations, tmp_path):
    # An empty conventions string must not append a stray separator to the anchor.
    data = copy.deepcopy(_FIXTURE_DATA)
    data["style_anchor"]["conventions"] = ""
    p = tmp_path / "outline.yaml"
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    result = generate_illustrations.parse_outline(str(p))
    assert result["conventions"] is None
    assert not result["anchors"]["FULL"].endswith(" ")


def test_parse_slides_excludes_promptless(generate_illustrations):
    # Slide 7 is EXCEPTION (a real screenshot) with no image_prompt — it is not
    # an illustration target and must be excluded from the generator's view.
    result = generate_illustrations.parse_outline(FIXTURE)
    nums = [s["slide_num"] for s in result["slides"]]
    assert nums == [1, 2, 3, 5, 8, 10, 11]
    assert 7 not in nums


def test_parse_slide_text_overlay_none_is_dropped(generate_illustrations):
    # Slide 1's text_overlay is the sentinel "none" — it must not surface as
    # on-slide text (which would leak as a poster title).
    result = generate_illustrations.parse_outline(FIXTURE)
    slide1 = next(s for s in result["slides"] if s["slide_num"] == 1)
    assert "text" not in slide1


def test_parse_builds_maps_erase_and_is_full(generate_illustrations, tmp_path):
    # builds[].erase becomes the generator's edit prompt; the final (max) step
    # is is_full and carries no erase prompt (it is copied from the base image).
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    slide2 = next(s for s in data["slides"] if s["n"] == 2)
    for b in slide2["builds"][:-1]:
        b["erase"] = f"Erase the step {b['step']} content. Keep the three frames."
    p = tmp_path / "outline.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")

    result = generate_illustrations.parse_outline(str(p))
    s2 = next(s for s in result["slides"] if s["slide_num"] == 2)
    assert s2["builds"]["count"] == 4
    steps = s2["builds"]["steps"]
    assert steps[-1]["is_full"] is True
    assert all(not st["is_full"] for st in steps[:-1])
    assert steps[0]["description"].startswith("Erase the step 0")
    # The final full step needs no erase prompt.
    assert steps[-1]["description"] == ""


def _single_build_slide(steps):
    return {
        "model": "gemini-3-pro-image",
        "slides": [
            {
                "slide_num": 60,
                "title": "Trials",
                "format": "WIDE",
                "builds": {"count": len(steps), "steps": steps},
            }
        ],
    }


def _stub_build_deps(gi, monkeypatch, tmp_path, outline, edit_calls):
    base = tmp_path / "slide-60.png"
    base.write_bytes(b"img")
    monkeypatch.setattr(
        gi, "_load_context", lambda p, **kw: ({}, outline, str(tmp_path))
    )
    monkeypatch.setattr(gi, "find_base_image", lambda d, n: str(base))
    monkeypatch.setattr(gi, "effective_slide_format", lambda *a, **k: None)
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    # Render-before-bake gate passes by default here; the gate-fail test overrides it.
    monkeypatch.setattr(
        gi, "check_style_explore", lambda p: {"gate_passed": True, "error": ""}
    )
    monkeypatch.setattr(
        gi,
        "edit_image",
        lambda *a, **k: (edit_calls.append(a), (b"x", "image/png"))[1],
    )


def test_run_build_missing_keep_exits_nonzero_without_editing(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    # Outcome: an erase step with no Keep clause skips the slide *before* any
    # edit API call and exits non-zero so `--build all` automation can detect it.
    gi = generate_illustrations
    outline = _single_build_slide(
        [
            {
                "step": 0,
                "description": "Panel 1 revealed -- sergeant",
                "is_full": False,
            },
            {"step": 1, "description": "[FULL] all panels", "is_full": True},
        ]
    )
    edit_calls = []
    _stub_build_deps(gi, monkeypatch, tmp_path, outline, edit_calls)

    with pytest.raises(SystemExit) as exc:
        gi.run_build("ignored.yaml", "60")

    assert exc.value.code == 1
    assert edit_calls == []  # skipped before spending any edit API call
    assert "preservation list" in capsys.readouterr().err
    # A skipped slide must leave no build artifact behind (validation runs
    # before the final-image copy), so downstream checks aren't misled.
    builds_dir = tmp_path / "builds"
    assert list(builds_dir.glob("slide-60-build-*")) == []


def test_run_build_negated_keep_is_not_a_preservation_clause(
    generate_illustrations, monkeypatch, tmp_path
):
    # "Do not keep ..." is a removal, not a preservation clause: the slide is
    # skipped (exit 1, no edit) exactly like a bare description, so the bare
    # `keep` token can't satisfy the rule.
    gi = generate_illustrations
    outline = _single_build_slide(
        [
            {
                "step": 0,
                "description": "Erase Panel 1. Do not keep the old stamp.",
                "is_full": False,
            },
            {"step": 1, "description": "[FULL] all panels", "is_full": True},
        ]
    )
    edit_calls = []
    _stub_build_deps(gi, monkeypatch, tmp_path, outline, edit_calls)

    with pytest.raises(SystemExit) as exc:
        gi.run_build("ignored.yaml", "60")

    assert exc.value.code == 1
    assert edit_calls == []


def test_run_build_with_keep_clause_runs_chain(
    generate_illustrations, monkeypatch, tmp_path
):
    # Outcome: a compliant erase step runs the edit chain. Uppercase KEEP also
    # proves the clause check is case-insensitive at the behavior level.
    gi = generate_illustrations
    outline = _single_build_slide(
        [
            {
                "step": 0,
                "description": "Erase Panel 1. KEEP the page chrome.",
                "is_full": False,
            },
            {"step": 1, "description": "[FULL] all panels", "is_full": True},
        ]
    )
    edit_calls = []
    _stub_build_deps(gi, monkeypatch, tmp_path, outline, edit_calls)

    gi.run_build("ignored.yaml", "60")  # no SystemExit

    assert [Path(call[0]) for call in edit_calls] == [tmp_path / "slide-60.png"]
    assert (tmp_path / "builds" / "slide-60-build-01.png").read_bytes() == b"img"


def test_run_build_forwards_erase_region_to_edit(
    generate_illustrations, monkeypatch, tmp_path
):
    # #90: a step's erase_region must reach edit_image as the erase_region
    # kwarg so the masked/composited path engages; a step without one forwards
    # None (historical whole-frame edit).
    gi = generate_illustrations
    outline = _single_build_slide(
        [
            {
                "step": 0,
                "description": "Erase Panel 0. Keep the chrome.",
                "is_full": False,
                "erase_region": None,
            },
            {
                "step": 1,
                "description": "Erase Panel 1. Keep the chrome.",
                "is_full": False,
                "erase_region": [0.1, 0.2, 0.5, 0.8],
            },
            {"step": 2, "description": "[FULL] all panels", "is_full": True},
        ]
    )
    base = tmp_path / "slide-60.png"
    base.write_bytes(b"img")
    calls = []
    monkeypatch.setattr(
        gi, "_load_context", lambda p, **kw: ({}, outline, str(tmp_path))
    )
    monkeypatch.setattr(gi, "find_base_image", lambda d, n: str(base))
    monkeypatch.setattr(gi, "effective_slide_format", lambda *a, **k: None)
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(
        gi, "check_style_explore", lambda p: {"gate_passed": True, "error": ""}
    )
    monkeypatch.setattr(
        gi,
        "edit_image",
        lambda *a, **k: (calls.append(k.get("erase_region")), (b"x", "image/png"))[1],
    )

    gi.run_build("ignored.yaml", "60")

    # Backwards chain edits step 1 then step 0; collect by region presence.
    assert [0.1, 0.2, 0.5, 0.8] in calls
    assert None in calls


def test_run_build_exits_nonzero_when_edit_fails(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    # Outcome: an edit failure mid-chain aborts the slide and still exits
    # non-zero (file-hygiene: non-zero on failure), not only on validation.
    gi = generate_illustrations
    base = tmp_path / "slide-60.png"
    base.write_bytes(b"img")
    outline = _single_build_slide(
        [
            {
                "step": 0,
                "description": "Erase Panel 1. Keep the page chrome.",
                "is_full": False,
            },
            {"step": 1, "description": "[FULL] all panels", "is_full": True},
        ]
    )
    monkeypatch.setattr(
        gi, "_load_context", lambda p, **kw: ({}, outline, str(tmp_path))
    )
    monkeypatch.setattr(gi, "find_base_image", lambda d, n: str(base))
    monkeypatch.setattr(gi, "effective_slide_format", lambda *a, **k: None)
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(
        gi, "check_style_explore", lambda p: {"gate_passed": True, "error": ""}
    )
    monkeypatch.setattr(gi, "edit_image", lambda *a, **k: (None, "api boom"))

    with pytest.raises(SystemExit) as exc:
        gi.run_build("ignored.yaml", "60")

    assert exc.value.code == 1
    out = capsys.readouterr()
    # Diagnostic on stderr carries slide + step context; the success-sounding
    # "Done" line never prints on a failed run.
    assert "build-00 edit failed" in out.err
    assert "Done. Review build images" not in out.out


def test_run_build_refuses_when_render_gate_fails(
    generate_illustrations, monkeypatch, tmp_path
):
    # run_build must enforce the same render-before-bake gate as run_generate:
    # an unrendered baked model can't produce build frames either. Refuse before
    # spending any edit API call.
    gi = generate_illustrations
    outline = _single_build_slide(
        [
            {
                "step": 0,
                "description": "Erase Panel 1. Keep the chrome.",
                "is_full": False,
            },
            {"step": 1, "description": "[FULL] all panels", "is_full": True},
        ]
    )
    edit_calls = []
    _stub_build_deps(gi, monkeypatch, tmp_path, outline, edit_calls)
    # gate fails (baked model never rendered / manifest missing)
    monkeypatch.setattr(
        gi,
        "check_style_explore",
        lambda p: {
            "gate_passed": False,
            "error": "model 'x' was never rendered in a grid",
        },
    )

    with pytest.raises(SystemExit) as exc:
        gi.run_build("ignored.yaml", "60")

    assert exc.value.code == 1
    assert edit_calls == []  # refused before any edit API call


def test_resolve_prompt_with_anchor(generate_illustrations):
    anchors = {"WIDE": "A warm watercolor illustration."}
    prompt = "[STYLE ANCHOR] A confused developer"
    resolved = generate_illustrations.resolve_prompt(prompt, "WIDE", anchors)
    assert "watercolor" in resolved
    assert "[STYLE ANCHOR]" not in resolved


def test_resolve_prompt_without_anchor_token(generate_illustrations):
    anchors = {"WIDE": "A warm watercolor illustration."}
    prompt = "A terminal showing output"
    resolved = generate_illustrations.resolve_prompt(prompt, "WIDE", anchors)
    assert resolved == prompt


def test_resolve_prompt_missing_anchor(generate_illustrations):
    prompt = "[STYLE ANCHOR] Something"
    resolved = generate_illustrations.resolve_prompt(prompt, "TALL", {})
    assert "[STYLE ANCHOR]" not in resolved


def test_slide_selection_all(generate_illustrations, tmp_path):
    slides = [{"slide_num": 2}, {"slide_num": 5}, {"slide_num": 9}]
    result = generate_illustrations.parse_slide_selection(
        ["all"], slides, str(tmp_path)
    )
    assert result == [2, 5, 9]


def test_slide_selection_explicit(generate_illustrations, tmp_path):
    slides = [{"slide_num": 2}, {"slide_num": 5}, {"slide_num": 9}]
    result = generate_illustrations.parse_slide_selection(
        ["2", "9"], slides, str(tmp_path)
    )
    assert result == [2, 9]


def test_slide_selection_range(generate_illustrations, tmp_path):
    slides = [{"slide_num": n} for n in range(1, 11)]
    result = generate_illustrations.parse_slide_selection(
        ["2-5"], slides, str(tmp_path)
    )
    assert result == [2, 3, 4, 5]


def test_slide_selection_remaining(generate_illustrations, tmp_path):
    slides = [{"slide_num": 2}, {"slide_num": 5}, {"slide_num": 9}]
    # Create a fake existing image for slide 5
    (tmp_path / "slide-05.png").write_bytes(b"fake")
    result = generate_illustrations.parse_slide_selection(
        ["remaining"], slides, str(tmp_path)
    )
    assert 5 not in result
    assert 2 in result
    assert 9 in result


def test_versioning_helpers(generate_illustrations, tmp_path):
    # No existing versions → next_version returns 2
    ver = generate_illustrations.next_version(str(tmp_path), 5)
    assert ver == 2

    # Create a versioned file
    (tmp_path / "slide-05-v2.png").write_bytes(b"fake")
    ver = generate_illustrations.next_version(str(tmp_path), 5)
    assert ver == 3


def test_mime_ext_roundtrip(generate_illustrations):
    assert generate_illustrations.mime_to_ext("image/png") == ".png"
    assert generate_illustrations.mime_to_ext("image/jpeg") == ".jpg"
    assert generate_illustrations.ext_to_mime(".png") == "image/png"
    assert generate_illustrations.ext_to_mime(".jpg") == "image/jpeg"


# --- Safe zone directive tests ---


def test_parse_safe_zone(generate_illustrations, tmp_path):
    outline = _write_outline(
        tmp_path,
        model="gemini-3-pro-image",
        slides=[
            {
                "n": 3,
                "chapter": "c",
                "title": "The Question",
                "format": "FULL",
                "image_prompt": "[STYLE ANCHOR] A confused developer",
                "safe_zone": {"zone": "upper_third", "surface": "painted sky"},
            },
        ],
    )
    result = generate_illustrations.parse_outline(str(outline))
    slide3 = next(s for s in result["slides"] if s["slide_num"] == 3)
    assert "safe_zone" in slide3
    assert slide3["safe_zone"]["zone"] == "upper_third"
    assert slide3["safe_zone"]["surface"] == "painted sky"


def test_parse_no_safe_zone(generate_illustrations, tmp_path):
    outline = _write_outline(
        tmp_path,
        model="gemini-3-pro-image",
        slides=[
            {
                "n": 7,
                "chapter": "c",
                "title": "No Zone",
                "format": "FULL",
                "image_prompt": "A terminal output",
            },
        ],
    )
    result = generate_illustrations.parse_outline(str(outline))
    slide7 = next(s for s in result["slides"] if s["slide_num"] == 7)
    assert "safe_zone" not in slide7


def test_apply_safe_zone_directive(generate_illustrations):
    prompt = "A confused developer"
    safe_zone = {"zone": "upper_third", "surface": "painted sky"}
    result = generate_illustrations.apply_safe_zone_directive(prompt, safe_zone)
    assert "TITLE SAFE ZONE" in result
    assert "upper third" in result
    assert "painted sky" in result


def test_apply_safe_zone_directive_none(generate_illustrations):
    prompt = "A confused developer"
    result = generate_illustrations.apply_safe_zone_directive(prompt, None)
    assert result == prompt


def test_apply_safe_zone_directive_idempotent(generate_illustrations):
    prompt = "A dev TITLE SAFE ZONE -- old directive here"
    safe_zone = {"zone": "lower_third", "surface": "gradient"}
    result = generate_illustrations.apply_safe_zone_directive(prompt, safe_zone)
    assert result.count("TITLE SAFE ZONE") == 1
    assert "lower third" in result


def test_apply_safe_zone_default_surface(generate_illustrations):
    safe_zone = {"zone": "left_half", "surface": None}
    result = generate_illustrations.apply_safe_zone_directive("A scene", safe_zone)
    assert "TITLE SAFE ZONE" in result
    assert "left half" in result


def test_apply_compose_only_directive(generate_illustrations):
    # #87: the style anchor renders on every slide, so the fresh-gen prompt must
    # carry a guard pinning the model to THIS slide's scene and barring
    # deck-wide page-furniture.
    result = generate_illustrations.apply_compose_only_directive("A lone brick")
    assert "COMPOSE ONLY THE SCENE" in result
    assert result.startswith("A lone brick")
    assert "instruction-page furniture" in result


def test_apply_compose_only_directive_idempotent(generate_illustrations):
    once = generate_illustrations.apply_compose_only_directive("A scene")
    twice = generate_illustrations.apply_compose_only_directive(once)
    assert once == twice
    assert twice.count("COMPOSE ONLY THE SCENE") == 1


def test_apply_compose_only_preserves_caller_text_with_phrase(generate_illustrations):
    # A speaker prompt (or an already-appended safe-zone/poster directive) that
    # happens to contain the words "COMPOSE ONLY THE SCENE" must NOT be truncated:
    # the guard appends, it never splits away caller content.
    gi = generate_illustrations
    prompt = "A lab. COMPOSE ONLY THE SCENE as the author noted. TITLE SAFE ZONE -- reserve the top."
    result = gi.apply_compose_only_directive(prompt)
    assert result.startswith(prompt)  # nothing dropped
    assert "TITLE SAFE ZONE" in result  # prior directive survives
    assert result.endswith(gi.COMPOSE_ONLY_DIRECTIVE)


def test_effective_slide_format_safe_zone_wins(generate_illustrations):
    # apply-illustrations-to-deck.py gives Safe zone precedence over the
    # Format token — slides with any Safe zone field are treated as
    # FULL/title-overlay regardless of `Format: IMG+TXT` (see
    # apply-illustrations-to-deck.py's `parse_img_txt_slides()`, which
    # only returns IMG+TXT slides that do NOT carry a Safe zone line).
    # The generator's effective_slide_format mirrors that precedence so
    # sizing matches the downstream apply step.
    sz = {"zone": "upper_third", "surface": "painted sky"}
    assert generate_illustrations.effective_slide_format("IMG+TXT", sz) == "FULL"
    assert generate_illustrations.effective_slide_format("FULL", sz) == "FULL"
    assert generate_illustrations.effective_slide_format("DIAGRAM", sz) == "FULL"
    # No safe zone → declared format flows through unchanged
    assert generate_illustrations.effective_slide_format("IMG+TXT", None) == "IMG+TXT"
    assert generate_illustrations.effective_slide_format("FULL", None) == "FULL"
    assert generate_illustrations.effective_slide_format(None, None) is None


# --- Model family dispatch ---


def test_model_family_openai(generate_illustrations):
    assert generate_illustrations.model_family("gpt-image-2.5-flare") == "openai"
    assert generate_illustrations.model_family("gpt-image-1") == "openai"


def test_model_family_imagen(generate_illustrations):
    assert (
        generate_illustrations.model_family("imagen-4.0-ultra-generate-001") == "imagen"
    )
    assert generate_illustrations.model_family("imagen-3.0-generate-002") == "imagen"


def test_model_family_gemini_default(generate_illustrations):
    assert generate_illustrations.model_family("gemini-3-pro-image") == "gemini"
    assert generate_illustrations.model_family("gemini-3.1-flash-image") == "gemini"
    assert generate_illustrations.model_family("nano-banana-pro-preview") == "gemini"
    assert generate_illustrations.model_family("some-unknown-model") == "gemini"


def test_family_key_name(generate_illustrations):
    # Gemini and Imagen both authenticate with the Google AI Studio key
    assert generate_illustrations.family_key_name("gemini") == "gemini"
    assert generate_illustrations.family_key_name("imagen") == "gemini"
    assert generate_illustrations.family_key_name("openai") == "openai"


def test_compare_models_curated_list(generate_illustrations):
    # COMPARE_MODELS is re-exported from model_registry.py — it must still
    # carry at least one current-flagship entry per major vendor. Google's
    # current line is Gemini image; Imagen 4 was shut down 2026-08-17.
    families = {
        generate_illustrations.model_family(m)
        for m in generate_illustrations.COMPARE_MODELS
    }
    assert "openai" in families, "COMPARE_MODELS missing OpenAI entry"
    assert "gemini" in families, "COMPARE_MODELS missing Gemini entry"


def test_resolve_model_id_reexported(generate_illustrations):
    # generate-illustrations.py dispatches through resolve_model_id so a baked
    # codename (nano-banana-pro) reaches the canonical API endpoint id.
    assert (
        generate_illustrations.resolve_model_id("nano-banana-pro")
        == "gemini-3-pro-image"
    )
    # The deprecated preview id is kept as an alias resolving to the GA canonical.
    assert (
        generate_illustrations.resolve_model_id("gemini-3-pro-image-preview")
        == "gemini-3-pro-image"
    )


# --- Secrets loading ---


def test_load_secrets_from_file(generate_illustrations, tmp_path, monkeypatch):
    secrets = {"gemini": {"api_key": "g-key"}, "openai": {"api_key": "o-key"}}
    (tmp_path / "secrets.json").write_text(json.dumps(secrets))
    # Block env-var fallback so we're testing file resolution
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    keys, path = generate_illustrations.load_secrets(str(tmp_path))
    assert keys["gemini"] == "g-key"
    assert keys["openai"] == "o-key"
    assert path == str(tmp_path / "secrets.json")


def test_load_secrets_env_fallback(generate_illustrations, tmp_path, monkeypatch):
    # No secrets.json file in this vault
    monkeypatch.setenv("GEMINI_API_KEY", "env-g")
    monkeypatch.setenv("OPENAI_API_KEY", "env-o")
    keys, _ = generate_illustrations.load_secrets(str(tmp_path))
    assert keys["gemini"] == "env-g"
    assert keys["openai"] == "env-o"


def test_load_secrets_malformed_json_warns(
    generate_illustrations, tmp_path, monkeypatch, capsys
):
    # Malformed secrets.json must not crash — load_secrets warns to stderr
    # and falls through to env-var resolution
    (tmp_path / "secrets.json").write_text("{not valid json")
    monkeypatch.setenv("GEMINI_API_KEY", "env-fallback")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    keys, _ = generate_illustrations.load_secrets(str(tmp_path))
    captured = capsys.readouterr()

    assert keys["gemini"] == "env-fallback"
    assert keys["openai"] is None
    # Warning must mention the file path so the user knows what to fix
    assert "secrets.json" in captured.err
    assert "not valid JSON" in captured.err


def test_load_secrets_partial_file(generate_illustrations, tmp_path, monkeypatch):
    # File has only gemini; openai should fall through to env
    (tmp_path / "secrets.json").write_text(json.dumps({"gemini": {"api_key": "g"}}))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "env-o")
    keys, _ = generate_illustrations.load_secrets(str(tmp_path))
    assert keys["gemini"] == "g"
    assert keys["openai"] == "env-o"


def test_read_file_with_timeout_returns_bytes(generate_illustrations, tmp_path):
    p = tmp_path / "f.bin"
    p.write_bytes(b"hello")
    assert generate_illustrations._read_file_with_timeout(str(p), 5) == b"hello"


def test_read_file_with_timeout_raises_on_stall(generate_illustrations, tmp_path):
    # A named pipe with no writer blocks the open/read forever — the closest
    # portable stand-in for a cloud "dataless" placeholder that never
    # materializes. The reader must give up and raise TimeoutError, not hang.
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo not available on this platform")
    fifo = tmp_path / "stalled.json"
    os.mkfifo(fifo)
    with pytest.raises(TimeoutError):
        generate_illustrations._read_file_with_timeout(str(fifo), 0.5)


def test_load_secrets_timeout_warns_and_falls_back(
    generate_illustrations, tmp_path, monkeypatch, capsys
):
    # A stalled secrets read must degrade to env vars with a loud warning —
    # never hang, never silently swallow.
    gi = generate_illustrations
    (tmp_path / "secrets.json").write_text(json.dumps({"gemini": {"api_key": "g"}}))

    def _boom(path, timeout):
        raise TimeoutError(f"reading {path} timed out after {timeout}s")

    monkeypatch.setattr(gi, "_read_file_with_timeout", _boom)
    monkeypatch.setenv("GEMINI_API_KEY", "env-g")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    keys, _ = gi.load_secrets(str(tmp_path))
    err = capsys.readouterr().err
    assert keys["gemini"] == "env-g"  # fell back to env
    assert keys["openai"] is None
    assert "timed out" in err and "secrets.json" in err


# --- Multipart body for OpenAI edits ---


def test_parse_outline_handles_img_plus_txt_format(generate_illustrations, tmp_path):
    # The IMG+TXT portrait format must survive the round-trip: it keys the
    # anchor map and drives 2:3 sizing in the cross-vendor dispatchers.
    outline = _write_outline(
        tmp_path,
        model="gpt-image-2.5-flare",
        slides=[
            {
                "n": 3,
                "chapter": "c",
                "title": "A wide slide",
                "format": "FULL",
                "image_prompt": "[STYLE ANCHOR] something wide",
            },
            {
                "n": 7,
                "chapter": "c",
                "title": "A portrait slide",
                "format": "IMG+TXT",
                "image_prompt": "[STYLE ANCHOR] something tall",
            },
        ],
    )
    result = generate_illustrations.parse_outline(str(outline))

    assert "FULL" in result["anchors"]
    assert "IMG+TXT" in result["anchors"]

    slide3 = next(s for s in result["slides"] if s["slide_num"] == 3)
    slide7 = next(s for s in result["slides"] if s["slide_num"] == 7)
    assert slide3["format"] == "FULL"
    assert slide7["format"] == "IMG+TXT"


def test_sizing_for_format(generate_illustrations):
    # FULL maps to 16:9 landscape on both vendors
    full = generate_illustrations.sizing_for("FULL")
    assert full["openai_size"] == "2048x1152"
    assert full["imagen_aspect"] == "16:9"

    # IMG+TXT maps to 2:3 portrait (Imagen has no native 2:3, 3:4 is
    # closest of the supported aspect ratios)
    portrait = generate_illustrations.sizing_for("IMG+TXT")
    assert portrait["openai_size"] == "1024x1536"
    assert portrait["imagen_aspect"] == "3:4"

    # Unknown / missing falls back to FULL — historical default
    assert generate_illustrations.sizing_for(None) == full
    assert generate_illustrations.sizing_for("DIAGRAM") == full
    assert generate_illustrations.sizing_for("") == full


def test_final_build_dest_preserves_extension(generate_illustrations, tmp_path):
    builds_dir = str(tmp_path / "builds")
    # Each base extension should propagate to the build dest path
    assert generate_illustrations.final_build_dest(
        builds_dir, 5, 3, "/tmp/slide-05.jpg"
    ).endswith("slide-05-build-03.jpg")
    assert generate_illustrations.final_build_dest(
        builds_dir, 5, 3, "/tmp/slide-05.png"
    ).endswith("slide-05-build-03.png")
    assert generate_illustrations.final_build_dest(
        builds_dir, 5, 3, "/tmp/slide-05.webp"
    ).endswith("slide-05-build-03.webp")
    # No extension on the source falls back to .jpg (matches the historic
    # hard-coded default rather than producing a path without a suffix)
    assert generate_illustrations.final_build_dest(
        builds_dir, 5, 3, "/tmp/slide-05"
    ).endswith("slide-05-build-03.jpg")


def test_parse_empty_builds_list_yields_no_builds_key(generate_illustrations, tmp_path):
    # A slide with an empty `builds: []` is not a build slide — parse_outline
    # must omit the "builds" key entirely (the schema forbids a count without
    # contiguous steps, so the old "declared N steps, zero entries" markdown
    # failure mode can no longer occur).
    outline = _write_outline(
        tmp_path,
        model="gemini-3-pro-image",
        slides=[
            {
                "n": 4,
                "chapter": "c",
                "title": "Empty builds",
                "format": "FULL",
                "image_prompt": "[STYLE ANCHOR] something",
                "builds": [],
            },
        ],
    )
    result = generate_illustrations.parse_outline(str(outline))
    slide4 = next(s for s in result["slides"] if s["slide_num"] == 4)
    assert "builds" not in slide4


def test_multipart_body_structure(generate_illustrations):
    body, boundary = generate_illustrations._multipart_body(
        fields={"model": "gpt-image-2.5-flare", "prompt": "edit this", "n": "1"},
        files=[("image", "input.png", "image/png", b"\x89PNG\r\n")],
    )
    assert boundary.startswith("----GenIllustBnd")
    text = body.decode("utf-8", errors="replace")
    # Every field present with form-data disposition
    assert 'name="model"' in text
    assert "gpt-image-2.5-flare" in text
    assert 'name="prompt"' in text
    assert "edit this" in text
    # File field carries filename + content-type
    assert 'name="image"' in text
    assert 'filename="input.png"' in text
    assert "Content-Type: image/png" in text
    # Body terminates with the closing boundary
    assert body.endswith(f"--{boundary}--\r\n".encode())


# --- Style exploration (Phase 2 strategy grid) ---


def _candidates(**overrides):
    base = {
        "schema_version": 1,
        "slides": {"FULL": 3, "IMG+TXT": 7},
        "models": ["gemini-3-pro-image", "gpt-image-2.5-flare"],
        "styles": [
            {
                "name": "Blueprint Schematic",
                "anchors": {
                    "FULL": "A blueprint anchor.",
                    "IMG+TXT": "A portrait blueprint anchor.",
                },
            },
            {
                "name": "Watercolor",
                "anchors": {
                    "FULL": "A watercolor anchor.",
                    "IMG+TXT": "A portrait watercolor anchor.",
                },
            },
        ],
    }
    base.update(overrides)
    return base


def _write_candidates(tmp_path, data):
    p = tmp_path / "candidates.json"
    p.write_text(json.dumps(data))
    return str(p)


def test_style_slug(generate_illustrations):
    assert (
        generate_illustrations.style_slug("Blueprint Schematic!")
        == "blueprint-schematic"
    )
    assert generate_illustrations.style_slug("  Mixed_Case 2 ") == "mixed-case-2"
    assert generate_illustrations.style_slug("///") == "style"


def test_format_slug(generate_illustrations):
    assert generate_illustrations._format_slug("IMG+TXT") == "img-txt"
    assert generate_illustrations._format_slug("FULL") == "full"


def test_explore_dest_path(generate_illustrations):
    dest = generate_illustrations.explore_dest(
        "/base", "Blueprint Schematic", "IMG+TXT", "gemini-3-pro-image", ".png"
    )
    assert dest == "/base/blueprint-schematic/img-txt/gemini-3-pro-image.png"


def test_explore_dest_sanitizes_model_slash(generate_illustrations):
    dest = generate_illustrations.explore_dest(
        "/base", "S", "FULL", "vendor/model", ".jpg"
    )
    assert dest.endswith("vendor_model.jpg")


def test_parse_candidates_valid(generate_illustrations, tmp_path):
    path = _write_candidates(tmp_path, _candidates())
    data = generate_illustrations.parse_candidates(path)
    assert data["schema_version"] == 1
    assert len(data["styles"]) == 2


def test_parse_candidates_bad_version(generate_illustrations, tmp_path):
    import pytest

    path = _write_candidates(tmp_path, _candidates(schema_version=4))
    with pytest.raises(ValueError) as exc:
        generate_illustrations.parse_candidates(path)
    assert "schema_version" in str(exc.value)


def test_parse_candidates_missing_models(generate_illustrations, tmp_path):
    import pytest

    path = _write_candidates(tmp_path, _candidates(models=[]))
    with pytest.raises(ValueError) as exc:
        generate_illustrations.parse_candidates(path)
    assert "models" in str(exc.value)


def test_parse_candidates_style_without_anchors(generate_illustrations, tmp_path):
    import pytest

    bad = _candidates(styles=[{"name": "No Anchors"}])
    path = _write_candidates(tmp_path, bad)
    with pytest.raises(ValueError) as exc:
        generate_illustrations.parse_candidates(path)
    assert "anchors" in str(exc.value)


def test_parse_candidates_non_string_model_rejected(generate_illustrations, tmp_path):
    import pytest

    path = _write_candidates(tmp_path, _candidates(models=["gpt-image-2.5-flare", 7]))
    with pytest.raises(ValueError) as exc:
        generate_illustrations.parse_candidates(path)
    assert "models[1]" in str(exc.value)


def test_parse_candidates_strips_model_whitespace(generate_illustrations, tmp_path):
    path = _write_candidates(tmp_path, _candidates(models=["  gpt-image-2.5-flare  "]))
    data = generate_illustrations.parse_candidates(path)
    assert data["models"] == ["gpt-image-2.5-flare"]


def test_parse_candidates_blank_anchor_rejected(generate_illustrations, tmp_path):
    import pytest

    bad = _candidates(styles=[{"name": "S", "anchors": {"FULL": "   "}}])
    path = _write_candidates(tmp_path, bad)
    with pytest.raises(ValueError) as exc:
        generate_illustrations.parse_candidates(path)
    assert "anchor for 'FULL'" in str(exc.value)


def test_parse_candidates_non_string_name_rejected(generate_illustrations, tmp_path):
    import pytest

    bad = _candidates(styles=[{"name": 42, "anchors": {"FULL": "x"}}])
    path = _write_candidates(tmp_path, bad)
    with pytest.raises(ValueError) as exc:
        generate_illustrations.parse_candidates(path)
    assert "non-empty string 'name'" in str(exc.value)


def test_parse_candidates_string_slide_number_rejected(
    generate_illustrations, tmp_path
):
    import pytest

    # A string slide number would key slides_by_num by the wrong type and
    # silently skip the format — reject it up front with an actionable message.
    path = _write_candidates(tmp_path, _candidates(slides={"FULL": "7"}))
    with pytest.raises(ValueError) as exc:
        generate_illustrations.parse_candidates(path)
    assert "integer slide number" in str(exc.value)


def test_parse_candidates_malformed_json(generate_illustrations, tmp_path):
    import pytest

    p = tmp_path / "candidates.json"
    p.write_text("{not json")
    with pytest.raises(ValueError) as exc:
        generate_illustrations.parse_candidates(str(p))
    assert "valid JSON" in str(exc.value)


def test_run_style_explore_missing_candidates_exits_cleanly(
    generate_illustrations, tmp_path, capsys
):
    import pytest

    # A missing candidates file must produce an actionable stderr error + a
    # non-zero exit, not a FileNotFoundError traceback.
    with pytest.raises(SystemExit) as exc:
        generate_illustrations.run_style_explore(
            str(tmp_path / "outline.yaml"), str(tmp_path / "nope.json")
        )
    assert exc.value.code == 1
    assert "candidates file not found" in capsys.readouterr().err


def test_run_style_explore_bad_candidates_exits_cleanly(
    generate_illustrations, tmp_path, capsys
):
    import pytest

    # A malformed candidates file surfaces the ValueError as a clean stderr
    # message + non-zero exit, not a traceback.
    p = tmp_path / "candidates.json"
    p.write_text(json.dumps({"schema_version": 4}))
    with pytest.raises(SystemExit) as exc:
        generate_illustrations.run_style_explore(str(tmp_path / "outline.yaml"), str(p))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "ERROR" in err and "schema_version" in err


def test_run_style_explore_empty_plan_exits_cleanly(
    generate_illustrations, tmp_path, monkeypatch, capsys
):
    import pytest

    # A schema-valid candidate set whose styles cover none of the selected
    # formats yields zero renders — exit non-zero before writing an empty
    # index.md, rather than succeeding with an empty contact sheet.
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    outline = _write_outline(
        tmp_path,
        model="gemini-3-pro-image",
        slides=[
            {
                "n": 3,
                "chapter": "c",
                "title": "Wide",
                "format": "FULL",
                "image_prompt": "[STYLE ANCHOR] wide",
            },
        ],
    )
    cand = _candidates(
        slides={"FULL": 3},
        models=["gemini-3-pro-image"],
        styles=[{"name": "PortraitOnly", "anchors": {"IMG+TXT": "portrait only"}}],
    )
    cpath = _write_candidates(tmp_path, cand)
    with pytest.raises(SystemExit) as exc:
        generate_illustrations.run_style_explore(str(outline), cpath)
    assert exc.value.code == 1
    assert "nothing to render" in capsys.readouterr().err


def test_run_style_explore_unsupported_model_exits(
    generate_illustrations, tmp_path, monkeypatch, capsys
):
    import pytest

    # A candidate model with no vendor adapter must fail fast with an actionable
    # stderr message, not get misrouted to the Gemini endpoint.
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    outline = _write_outline(
        tmp_path,
        model="gemini-3-pro-image",
        slides=[
            {
                "n": 3,
                "chapter": "c",
                "title": "Wide",
                "format": "FULL",
                "image_prompt": "[STYLE ANCHOR] wide",
            },
        ],
    )
    cand = _candidates(
        slides={"FULL": 3},
        models=["midjourney-v7"],
        styles=[{"name": "S", "anchors": {"FULL": "a full anchor"}}],
    )
    cpath = _write_candidates(tmp_path, cand)
    with pytest.raises(SystemExit) as exc:
        generate_illustrations.run_style_explore(str(outline), cpath)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "unsupported model" in err and "midjourney-v7" in err


def test_run_style_explore_safezone_format_mismatch_skipped(
    generate_illustrations, tmp_path, monkeypatch, capsys
):
    import pytest

    # A non-FULL format mapped to a slide whose Safe zone forces FULL is skipped
    # (its geometry would disagree); with no usable targets left, the run exits
    # non-zero and both diagnostics go to stderr.
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    outline = _write_outline(
        tmp_path,
        model="gemini-3-pro-image",
        slides=[
            {
                "n": 4,
                "chapter": "c",
                "title": "Portrait with zone",
                "format": "IMG+TXT",
                "image_prompt": "[STYLE ANCHOR] tall",
                "safe_zone": {"zone": "upper_third", "surface": "sky"},
            },
        ],
    )
    cand = _candidates(
        slides={"IMG+TXT": 4},
        models=["gemini-3-pro-image"],
        styles=[{"name": "S", "anchors": {"IMG+TXT": "portrait"}}],
    )
    cpath = _write_candidates(tmp_path, cand)
    with pytest.raises(SystemExit) as exc:
        generate_illustrations.run_style_explore(str(outline), cpath)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "Safe zone" in err and "usable image prompt" in err


def test_render_explore_index_groups_by_style(generate_illustrations):
    candidates = _candidates()
    results = [
        {
            "style": "Blueprint Schematic",
            "format": "FULL",
            "model": "gpt-image-2.5-flare",
            "status": "OK",
            "rel_path": "blueprint-schematic/full/gpt-image-2.5-flare.png",
        },
        {
            "style": "Watercolor",
            "format": "IMG+TXT",
            "model": "gemini-3-pro-image",
            "status": "FAIL",
            "error": "rate limited",
        },
    ]
    md = generate_illustrations.render_explore_index(candidates, results)
    assert "# Style Exploration" in md
    assert "## Blueprint Schematic" in md
    assert "## Watercolor" in md
    # OK render links to the relative image path
    assert "(blueprint-schematic/full/gpt-image-2.5-flare.png)" in md
    # FAIL render surfaces the error, not a broken link
    assert "FAILED: rate limited" in md
    # representative slide mapping is documented in the header
    assert "FULL = slide 3" in md


# ── Render-before-bake gate + rendered.json manifest ─────────────────


def _write_gate_outline(tmp_path, model=None):
    """Write an outline with a style anchor and one FULL slide; optional model."""
    return _write_outline(
        tmp_path,
        model=model,
        slides=[
            {
                "n": 1,
                "chapter": "c",
                "title": "Intro",
                "format": "FULL",
                "image_prompt": "[STYLE ANCHOR] a thing",
            },
        ],
    )


def _write_manifest(tmp_path, ok_models, cells=None, outline_dir=None):
    se = tmp_path / "style-explore"
    se.mkdir(exist_ok=True)
    # The gate verifies live evidence: an OK cell whose rendered file exists on
    # disk. When cells aren't supplied, build one per model AND create its file.
    if cells is None:
        cells = []
        for m in ok_models:
            rel = f"style/full/{m}.png"
            fp = se / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(b"img")
            cells.append(
                {
                    "style": "S",
                    "format": "FULL",
                    "model": m,
                    "model_resolved": m,
                    "status": "OK",
                    "rel_path": rel,
                }
            )
    manifest = {
        "schema_version": 1,
        "outline": "outline.yaml",
        "outline_dir": tmp_path.name if outline_dir is None else outline_dir,
        "rendered_at": "2026-06-08T00:00:00Z",
        "models_rendered_ok": ok_models,
        "cells": cells,
    }
    path = se / "rendered.json"
    path.write_text(json.dumps(manifest))
    return path


def test_rendered_manifest_excludes_failed(generate_illustrations, tmp_path):
    # Outcome: a model that failed every cell never enters models_rendered_ok,
    # so it can't pass the gate — you can't bake a model you never saw render.
    gi = generate_illustrations
    base = tmp_path / "style-explore"
    base.mkdir()
    outline = tmp_path / "outline.yaml"
    outline.write_text("x")
    results = [
        {
            "style": "A",
            "format": "FULL",
            "model": "nano-banana-pro",
            "status": "OK",
            "rel_path": "a/full/x.png",
            "provenance": gi.ImageRender(
                b"image", "image/png", gi.select_image_lane("nano-banana-pro")
            ).provenance(),
        },
        {
            "style": "A",
            "format": "FULL",
            "model": "gpt-image-2.5-flare",
            "status": "FAIL",
            "error": "boom",
        },
    ]
    path = gi.write_rendered_manifest(str(base), str(outline), results)
    m = json.loads(open(path).read())
    assert m["schema_version"] == 3
    # nano-banana-pro resolves to its canonical id; the failed model is absent
    assert m["models_rendered_ok"] == ["gemini-3-pro-image"]
    assert len(m["cells"]) == 2


def test_gate_passes_when_model_rendered_ok(generate_illustrations, tmp_path):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    _write_manifest(tmp_path, ["gemini-3-pro-image"])
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is True
    assert v["manifest_present"] is True


def test_gate_passes_on_codename_resolution(generate_illustrations, tmp_path):
    # Baking the codename must satisfy a grid that rendered the canonical id.
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="nano-banana-pro")
    _write_manifest(tmp_path, ["gemini-3-pro-image"])
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is True
    assert v["model_resolved"] == "gemini-3-pro-image"


def test_gate_fails_when_model_not_rendered(generate_illustrations, tmp_path):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    _write_manifest(tmp_path, ["gpt-image-2.5-flare"])
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert "not rendered" in v["error"]


def test_gate_fails_when_no_manifest(generate_illustrations, tmp_path):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert v["manifest_present"] is False
    assert "never rendered" in v["error"]


def test_gate_fails_when_no_model_baked(generate_illustrations, tmp_path):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model=None)
    _write_manifest(tmp_path, ["gemini-3-pro-image"])
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert v["model_baked"] is None


def test_gate_fails_when_model_only_failed(generate_illustrations, tmp_path):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    cells = [
        {
            "style": "A",
            "format": "FULL",
            "model": "gemini-3-pro-image",
            "model_resolved": "gemini-3-pro-image",
            "status": "FAIL",
            "error": "boom",
        }
    ]
    _write_manifest(tmp_path, [], cells=cells)
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False


def _stub_generate(gi, monkeypatch, outline_dict, output_dir, gen_calls):
    monkeypatch.setattr(
        gi, "_load_context", lambda p, **kw: ({}, outline_dict, output_dir)
    )
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(
        gi,
        "generate_image",
        lambda *a, **k: (gen_calls.append(a), (b"x", "image/png"))[1],
    )


def test_run_generate_refuses_when_gate_fails(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    # Outcome: with no rendered grid, run_generate exits non-zero BEFORE any
    # image is generated — the model can't have been picked from real samples.
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    outline_dict = gi.parse_outline(str(outline))
    gen_calls = []
    _stub_generate(gi, monkeypatch, outline_dict, str(tmp_path), gen_calls)

    with pytest.raises(SystemExit) as exc:
        gi.run_generate(str(outline), ["all"])

    assert exc.value.code == 1
    assert gen_calls == []
    assert "never rendered" in capsys.readouterr().err


def test_run_generate_proceeds_when_gate_passes(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    outline_dict = gi.parse_outline(str(outline))
    _write_manifest(tmp_path, ["gemini-3-pro-image"])
    gen_calls = []
    _stub_generate(gi, monkeypatch, outline_dict, str(tmp_path), gen_calls)

    gi.run_generate(str(outline), ["all"])  # no SystemExit

    assert len(gen_calls) == 1


# ── Poster-theatrical composition (embedded title + footer) ──────────


def _write_poster_outline(
    tmp_path,
    model="gemini-3-pro-image",
    footer: str | None = "jbaruch • Devoxx 2026",
    text: str | None = "One team, one bench",
    text_treatment="glowing hand-script neon on an in-scene surface",
    footer_style: dict | None = None,
    footer_treatment: str | None = None,
):
    """One poster slide; `text=None` omits its text_overlay key entirely."""
    slide = {
        "n": 3,
        "chapter": "c",
        "title": "The Coordination Tax",
        "format": "FULL",
        "image_prompt": "[STYLE ANCHOR] one team at a shared workbench",
    }
    if text is not None:
        slide["text_overlay"] = text
    return _write_outline(
        tmp_path,
        model=model,
        composition="poster-theatrical",
        embedded_footer=footer,
        text_treatment=text_treatment,
        footer_style=footer_style,
        footer_treatment=footer_treatment,
        slides=[slide],
    )


def test_parse_poster_composition_and_footer(generate_illustrations, tmp_path):
    gi = generate_illustrations
    outline = _write_poster_outline(tmp_path)
    r = gi.parse_outline(str(outline))
    assert r["composition"] == "poster-theatrical"
    assert r["embedded_footer"] == "jbaruch • Devoxx 2026"
    assert r["text_treatment"] == "glowing hand-script neon on an in-scene surface"
    assert r["slides"][0]["text"] == "One team, one bench"


@pytest.mark.parametrize(
    "composition,title_free",
    [("standard", False), ("poster-theatrical", False), ("poster-theatrical", True)],
)
def test_prompt_restricts_text_even_without_labels(
    generate_illustrations, composition, title_free
):
    outline = {"anchors": {"FULL": "Ink drawing."}, "composition": composition}
    slide = {
        "title": "Slide name",
        "text": "Case Matters!",
        "title_free": title_free,
        "format": "FULL",
        "prompt": "[STYLE ANCHOR]. A door and a book.",
    }
    prompt, _, _ = generate_illustrations._slide_prompt_and_references(outline, slide)
    assert "Stamps, seals, signage, and form fields are text" in prompt
    assert "the declared title, declared labels, footer, and corner marking" in prompt
    assert "Leave writing surfaces blank or use only these declared strings." in prompt
    assert ('Render the title "Case Matters!"' in prompt) == (
        composition == "poster-theatrical" and not title_free
    )


@pytest.mark.parametrize("composition", ["standard", "poster-theatrical"])
def test_generation_uses_verbatim_labels_only_on_the_declaring_slide(
    generate_illustrations, tmp_path, composition
):
    gi = generate_illustrations
    label = 'Entrée "B" · 9:00'
    slide = {
        "n": 1,
        "chapter": "c",
        "title": "Planning title",
        "text_overlay": "Case Matters!",
        "format": "FULL",
        "image_prompt": "[STYLE ANCHOR] A wooden door. Warm, wry.",
    }
    path = _write_outline(
        tmp_path,
        composition=composition,
        slides=[
            slide | {"labels": [{"object": "wooden door", "text": label}]},
            slide | {"n": 2},
        ],
    )
    outline = gi.parse_outline(path)
    prompt, _, _ = gi._slide_prompt_and_references(outline, outline["slides"][0])
    next_prompt, _, _ = gi._slide_prompt_and_references(outline, outline["slides"][1])

    assert f"On or pointing to wooden door:\n{label}\n" in prompt
    assert "explicitly requests these verbatim labels" in prompt
    assert "The only legible text allowed" in prompt
    assert "Treat declared labels" in prompt
    assert "Keep each label outside the title." in prompt
    assert label not in outline["anchors"]["FULL"]
    assert label not in next_prompt
    if composition == "poster-theatrical":
        assert 'Render the title "Case Matters!"' in prompt


@pytest.mark.parametrize(
    "composition,title_free",
    [("standard", False), ("poster-theatrical", False), ("poster-theatrical", True)],
)
def test_label_licence_bounds_additional_text(
    generate_illustrations, composition, title_free
):
    outline = {"anchors": {}, "composition": composition}
    slide = {
        "title": "Case Matters!",
        "title_free": title_free,
        "format": "FULL",
        "prompt": "A door and a book.",
        "label_licence": 2,
    }
    prompt, _, _ = generate_illustrations._slide_prompt_and_references(outline, slide)

    assert (
        "up to 2 small style-native text elements on things already in this scene"
        in prompt
    )
    assert "Keep them outside the title. Add no new objects." in prompt
    assert "Stamps, seals, signage, and form fields are text" in prompt
    assert "use only declared strings and these licensed text elements." in prompt
    assert "any licensed text elements as part of the scene" in prompt


def test_poster_embed_directive_includes_title_and_footer(generate_illustrations):
    gi = generate_illustrations
    d = gi.apply_poster_embed_directive(
        "a scene", "One team, one bench", "jbaruch • Devoxx 2026"
    )
    assert "EMBEDDED TEXT" in d
    assert "One team, one bench" in d
    assert "jbaruch • Devoxx 2026" in d


def test_poster_embed_directive_uses_anchor_text_treatment(generate_illustrations):
    # The anchor's text_treatment must appear verbatim in the directive so every
    # slide's baked title/footer renders identically.
    gi = generate_illustrations
    d = gi.apply_poster_embed_directive(
        "a scene",
        "One team, one bench",
        "footer",
        "glowing hand-script neon on an in-scene surface",
    )
    assert "glowing hand-script neon on an in-scene surface" in d


def test_poster_embed_directive_falls_back_to_default_treatment(generate_illustrations):
    # With no anchor text_treatment, the generic default is used (back-compat).
    gi = generate_illustrations
    d = gi.apply_poster_embed_directive("a scene", "Title", None)
    assert gi.DEFAULT_POSTER_TEXT_TREATMENT in d
    assert "TITLE SAFE ZONE" not in d


def test_poster_embed_directive_omits_footer_when_absent(generate_illustrations):
    gi = generate_illustrations
    d = gi.apply_poster_embed_directive("a scene", "Title only", None)
    assert "Title only" in d
    assert "FOOTER -- EXACT" not in d
    assert "FOOTER STRIP" not in d


def test_poster_embed_directive_idempotent(generate_illustrations):
    gi = generate_illustrations
    once = gi.apply_poster_embed_directive("a scene", "T", "F")
    twice = gi.apply_poster_embed_directive(once, "T", "F")
    assert twice.count("EMBEDDED TEXT") == 1


def test_run_generate_poster_embeds_text_and_skips_safe_zone(
    generate_illustrations, monkeypatch, tmp_path
):
    # Outcome: in poster mode the generation prompt carries the embedded-text
    # directive (title + footer) and never the safe-zone directive.
    gi = generate_illustrations
    outline = _write_poster_outline(
        tmp_path,
        footer_treatment="use a colour that contrasts with the background of this specific slide; no band",
    )
    data = yaml.safe_load(outline.read_text())
    data["style_anchor"].update(title_cap_height_pct=12, footer_cap_height_pct=2.5)
    outline.write_text(yaml.safe_dump(data))
    outline_dict = gi.parse_outline(str(outline))
    _write_manifest(tmp_path, ["gemini-3-pro-image"])  # satisfy the render gate

    prompts = []
    monkeypatch.setattr(
        gi, "_load_context", lambda p, **kw: ({}, outline_dict, str(tmp_path))
    )
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(
        gi,
        "generate_image",
        lambda prompt, *a, **k: (prompts.append(prompt), (b"x", "image/png"))[1],
    )

    gi.run_generate(str(outline), ["all"])

    assert len(prompts) == 1
    assert "EMBEDDED TEXT" in prompts[0]
    assert "One team, one bench" in prompts[0]
    assert "jbaruch • Devoxx 2026" in prompts[0]
    assert (
        "use a colour that contrasts with the background of this specific slide; no band"
        in prompts[0]
    )
    assert "Give the title a cap height of about 12% of the frame height" in prompts[0]
    assert (
        "Give the footer a cap height of about 2.5% of the frame height" in prompts[0]
    )
    for phrase in (
        "single-line footer",
        "No wrapping",
        "Preserve capitalization and spelling exactly",
        "Do not render any other footer text",
        gi.POSTER_NO_INVENTED_TEXT,
    ):
        assert phrase in prompts[0]
    for phrase in (
        "sober sans-serif",
        "small but clearly legible",
        "82%",
        "baseline",
        "page furniture",
    ):
        assert phrase not in prompts[0].split(gi.COMPOSE_ONLY_DIRECTIVE)[0]
    # The anchor's text_treatment rides through run_generate into the prompt.
    assert "glowing hand-script neon on an in-scene surface" in prompts[0]
    assert "TITLE SAFE ZONE" not in prompts[0]


def _poster_generation_prompt(gi, monkeypatch, tmp_path, outline):
    """The one prompt run_generate sends for a single-slide poster outline."""
    outline_dict = gi.parse_outline(str(outline))
    _write_manifest(tmp_path, ["gemini-3-pro-image"])  # satisfy the render gate
    prompts = []
    monkeypatch.setattr(
        gi, "_load_context", lambda p, **kw: ({}, outline_dict, str(tmp_path))
    )
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(
        gi,
        "generate_image",
        lambda prompt, *a, **k: (prompts.append(prompt), (b"x", "image/png"))[1],
    )
    gi.run_generate(str(outline), ["all"])
    assert len(prompts) == 1
    return prompts[0]


@pytest.mark.parametrize("sentinel", ["none", " NONE "])
@pytest.mark.parametrize("stamped", [False, True], ids=["model-footer", "stamped"])
def test_run_generate_poster_none_overlay_embeds_no_title_keeps_footer(
    generate_illustrations, monkeypatch, tmp_path, sentinel, stamped
):
    # A bio plate: `text_overlay: "none"` paints no title at all, never the
    # slide's internal `title`, while the footer is directed exactly as today.
    gi = generate_illustrations
    footer = "jbaruch • Devoxx 2026"
    outline = _write_poster_outline(
        tmp_path, footer=footer, text=sentinel, footer_style={} if stamped else None
    )
    prompt = _poster_generation_prompt(gi, monkeypatch, tmp_path, outline)

    assert "EMBEDDED TEXT" not in prompt
    assert "The Coordination Tax" not in prompt
    assert "glowing hand-script neon" not in prompt
    assert prompt.endswith(gi.POSTER_NO_INVENTED_TEXT + gi.COMPOSE_ONLY_DIRECTIVE)
    if stamped:
        assert "FOOTER STRIP" in prompt
        assert footer not in prompt
    else:
        block = gi.POSTER_FOOTER_BLOCK_TEMPLATE.format(
            footer=json.dumps(footer, ensure_ascii=False),
            placement=gi.DEFAULT_POSTER_FOOTER_PLACEMENT,
            styling=gi.DEFAULT_POSTER_FOOTER_STYLING,
        )
        assert block in prompt
        assert "FOOTER STRIP" not in prompt


def test_run_generate_poster_none_overlay_without_footer_embeds_nothing(
    generate_illustrations, monkeypatch, tmp_path
):
    # No footer to direct and no title to embed: the scene goes out without any
    # poster text directive, and the slide's `title` is still never painted.
    gi = generate_illustrations
    outline = _write_poster_outline(tmp_path, footer=None, text="none")
    prompt = _poster_generation_prompt(gi, monkeypatch, tmp_path, outline)

    assert "one team at a shared workbench" in prompt
    assert "EMBEDDED TEXT" not in prompt
    assert "FOOTER" not in prompt
    assert "The Coordination Tax" not in prompt
    assert prompt.endswith(gi.COMPOSE_ONLY_DIRECTIVE)


@pytest.mark.parametrize("text", [None, "", "   "], ids=["absent", "empty", "blank"])
def test_run_generate_poster_without_overlay_falls_back_to_title(
    generate_illustrations, monkeypatch, tmp_path, text
):
    # Compatibility: only the explicit "none" sentinel suppresses the title. An
    # absent or empty text_overlay still embeds the slide's `title`.
    gi = generate_illustrations
    outline = _write_poster_outline(tmp_path, text=text)
    prompt = _poster_generation_prompt(gi, monkeypatch, tmp_path, outline)

    assert "EMBEDDED TEXT" in prompt
    assert 'the title "The Coordination Tax"' in prompt
    assert "jbaruch • Devoxx 2026" in prompt


# ── Gate manifest validation + poster invariants (review hardening) ──


def _write_raw_manifest(tmp_path, payload):
    se = tmp_path / "style-explore"
    se.mkdir(exist_ok=True)
    (se / "rendered.json").write_text(json.dumps(payload))


def test_gate_fails_on_unsupported_schema_version(generate_illustrations, tmp_path):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    _write_raw_manifest(
        tmp_path,
        {
            "schema_version": 4,
            "outline": "outline.yaml",
            "models_rendered_ok": ["gemini-3-pro-image"],
            "cells": [],
        },
    )
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert "schema_version" in v["error"]


def test_gate_fails_on_outline_mismatch(generate_illustrations, tmp_path):
    # A manifest copied in from a different talk must not pass the gate.
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    _write_raw_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "outline": "some-other-talk.yaml",
            "models_rendered_ok": ["gemini-3-pro-image"],
            "cells": [],
        },
    )
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert "copied or stale" in v["error"]


def test_gate_fails_when_rendered_file_missing(generate_illustrations, tmp_path):
    # The core live-evidence check: a manifest can list a model in an OK cell,
    # but if the rendered image file isn't on disk the gate must NOT pass —
    # a hand-edited manifest can't fake a render the speaker never saw.
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    _write_raw_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "outline": "outline.yaml",
            "outline_dir": tmp_path.name,
            "models_rendered_ok": ["gemini-3-pro-image"],
            "cells": [
                {
                    "style": "S",
                    "format": "FULL",
                    "model": "gemini-3-pro-image",
                    "model_resolved": "gemini-3-pro-image",
                    "status": "OK",
                    "rel_path": "style/full/gemini-3-pro-image.png",  # never created
                }
            ],
        },
    )
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert v["rendered_models"] == []


def test_gate_fails_on_outline_dir_mismatch(generate_illustrations, tmp_path):
    # A grid copied from another talk (same outline filename, different dir).
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    _write_manifest(tmp_path, ["gemini-3-pro-image"], outline_dir="some-other-talk")
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert "copied from" in v["error"]


def test_gate_fails_on_malformed_cells(generate_illustrations, tmp_path):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    _write_raw_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "outline": "outline.yaml",
            "outline_dir": tmp_path.name,
            "models_rendered_ok": [],
            "cells": "not-a-list",
        },
    )
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert "cells" in v["error"]


def test_run_generate_poster_rejects_non_full_slide(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    # Poster mode must fail fast if a slide isn't FULL or carries a Safe zone.
    gi = generate_illustrations
    outline = _write_poster_outline(tmp_path, text="nope")
    # Override the single slide with a non-FULL one to trip the invariant.
    data = yaml.safe_load(outline.read_text(encoding="utf-8"))
    data["slides"][0]["format"] = "IMG+TXT"
    outline.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    from pydantic import ValidationError

    # The outline schema refuses it before the generator could run.
    with pytest.raises(ValidationError, match="poster-theatrical decks illustrate"):
        gi.parse_outline(str(outline))


def test_run_generate_poster_validates_whole_outline_not_just_subset(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    # Even generating a single valid slide must fail if another slide in the
    # outline violates the poster invariant — the invariant is deck-level.
    gi = generate_illustrations
    outline = _write_outline(
        tmp_path,
        model="gemini-3-pro-image",
        composition="poster-theatrical",
        embedded_footer="jbaruch • Devoxx 2026",
        slides=[
            {
                "n": 1,
                "chapter": "c",
                "title": "Good",
                "format": "FULL",
                "text_overlay": "ok",
                "image_prompt": "[STYLE ANCHOR] a thing",
            },
            {
                "n": 2,
                "chapter": "c",
                "title": "Bad",
                "format": "IMG+TXT",
                "text_overlay": "nope",
                "image_prompt": "[STYLE ANCHOR] another thing",
            },
        ],
    )
    from pydantic import ValidationError

    # Deck-level: the schema names slide 2 even when only slide 1 is wanted.
    with pytest.raises(ValidationError, match=r"slide\(s\) 2 carry"):
        gi.run_generate(str(outline), ["1"])


def test_gate_rejects_rel_path_traversal(generate_illustrations, tmp_path):
    # A rel_path escaping style-explore/ (../ or absolute) must not count as
    # render evidence, even if a file exists there.
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    (tmp_path / "evil.png").write_bytes(b"img")  # a real file OUTSIDE style-explore/
    _write_raw_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "outline": "outline.yaml",
            "outline_dir": tmp_path.name,
            "models_rendered_ok": ["gemini-3-pro-image"],
            "cells": [
                {
                    "style": "S",
                    "format": "FULL",
                    "model": "gemini-3-pro-image",
                    "model_resolved": "gemini-3-pro-image",
                    "status": "OK",
                    "rel_path": "../evil.png",
                }
            ],
        },
    )
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert v["rendered_models"] == []


def test_gate_fails_when_outline_dir_missing(generate_illustrations, tmp_path):
    # outline_dir is always written by our script; a manifest missing it is
    # hand-edited/stale and must fail closed (can't bypass cross-talk detection).
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    se = tmp_path / "style-explore"
    se.mkdir(exist_ok=True)
    rel = "style/full/gemini-3-pro-image.png"
    (se / rel).parent.mkdir(parents=True, exist_ok=True)
    (se / rel).write_bytes(b"img")
    _write_raw_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "outline": "outline.yaml",  # no outline_dir
            "models_rendered_ok": ["gemini-3-pro-image"],
            "cells": [
                {
                    "style": "S",
                    "format": "FULL",
                    "model": "gemini-3-pro-image",
                    "model_resolved": "gemini-3-pro-image",
                    "status": "OK",
                    "rel_path": rel,
                }
            ],
        },
    )
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert "outline_dir" in v["error"]


def test_poster_embed_directive_normalizes_title_quotes_keeps_footer_exact(
    generate_illustrations,
):
    # A title's double quotes become single so the directive's own quotes do
    # not nest; the footer must render verbatim, so it is escaped instead.
    gi = generate_illustrations
    d = gi.apply_poster_embed_directive("a scene", 'He said "Hello"', 'tag "x"')
    assert "He said 'Hello'" in d
    assert json.dumps('tag "x"') in d


def test_gate_fails_closed_on_non_dict_manifest(generate_illustrations, tmp_path):
    # A parseable-but-non-object rendered.json (e.g. a list) must fail closed,
    # not crash with AttributeError.
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    se = tmp_path / "style-explore"
    se.mkdir(exist_ok=True)
    (se / "rendered.json").write_text("[1, 2, 3]")
    v = gi.check_style_explore(str(outline))
    assert v["gate_passed"] is False
    assert "not a JSON object" in v["error"]


def test_gate_fails_closed_on_non_string_cell_model(generate_illustrations, tmp_path):
    # A non-string model value in a cell must be skipped, not crash resolve_model_id.
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    se = tmp_path / "style-explore"
    se.mkdir(exist_ok=True)
    rel = "style/full/x.png"
    (se / rel).parent.mkdir(parents=True, exist_ok=True)
    (se / rel).write_bytes(b"img")
    _write_raw_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "outline": "outline.yaml",
            "outline_dir": tmp_path.name,
            "models_rendered_ok": [],
            "cells": [
                {
                    "style": "S",
                    "format": "FULL",
                    "model": ["not", "a", "string"],
                    "model_resolved": None,
                    "status": "OK",
                    "rel_path": rel,
                }
            ],
        },
    )
    v = gi.check_style_explore(str(outline))  # must not raise
    assert v["gate_passed"] is False


# --- #90: masked / composited build edits ---


def test_parse_builds_surfaces_erase_region(generate_illustrations, tmp_path):
    # parse_outline must surface a step's erase_region as a plain list (or None)
    # so run_build can engage the masked/composited path.
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    slide2 = next(s for s in data["slides"] if s["n"] == 2)
    for b in slide2["builds"][:-1]:
        b["erase"] = f"Erase step {b['step']}. Keep the three frames."
    slide2["builds"][0]["erase_region"] = [0.1, 0.2, 0.5, 0.8]
    p = tmp_path / "outline.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")

    result = generate_illustrations.parse_outline(str(p))
    s2 = next(s for s in result["slides"] if s["slide_num"] == 2)
    steps = s2["builds"]["steps"]
    assert steps[0]["erase_region"] == [0.1, 0.2, 0.5, 0.8]
    # A step without a region surfaces None, not a missing key.
    assert steps[1]["erase_region"] is None


def test_region_to_pixels_clamps_and_is_nonempty(generate_illustrations):
    gi = generate_illustrations
    # Normal box maps to floor/ceil pixel coords.
    assert gi._region_to_pixels([0.0, 0.0, 0.5, 0.5], 100, 200) == (0, 0, 50, 100)
    # A degenerate (zero-width after flooring) box is widened to >= 1px, never empty.
    left, top, right, bottom = gi._region_to_pixels(
        [0.5, 0.5, 0.5001, 0.5001], 100, 100
    )
    assert right > left and bottom > top


def test_region_to_pixels_edge_box_at_one_is_nonempty(generate_illustrations):
    gi = generate_illustrations
    # A thin box flush against the right/bottom edge (x1 == y1 == 1.0) must NOT
    # collapse to width/height==left/top. round() on both edges would put left
    # and right both at 100 (empty); floor/ceil + the boundary guard keep it >=1px.
    left, top, right, bottom = gi._region_to_pixels([0.999, 0.999, 1.0, 1.0], 100, 100)
    assert right > left and bottom > top
    assert right <= 100 and bottom <= 100  # stays in bounds
    # A full-frame box maps to the whole image.
    assert gi._region_to_pixels([0.0, 0.0, 1.0, 1.0], 100, 80) == (0, 0, 100, 80)


def test_build_edit_mask_is_transparent_only_in_region(
    generate_illustrations, tmp_path
):
    # The OpenAI mask must be opaque (keep) everywhere except a transparent hole
    # over the erase box (the only region the model may redraw).
    from PIL import Image

    gi = generate_illustrations
    src = tmp_path / "frame.png"
    Image.new("RGB", (100, 100), (10, 20, 30)).save(src)

    mask_png = gi.build_edit_mask_png(str(src), [0.4, 0.4, 0.6, 0.6])
    mask = Image.open(io.BytesIO(mask_png)).convert("RGBA")
    assert mask.size == (100, 100)
    # `getpixel` is typed as a scalar-or-tuple union across image modes; an
    # RGBA mask always yields the 4-tuple this test indexes.
    inside = mask.getpixel((50, 50))
    outside = mask.getpixel((5, 5))
    assert isinstance(inside, tuple) and isinstance(outside, tuple)
    assert inside[3] == 0  # inside box -> transparent
    assert outside[3] == 255  # outside box -> opaque


def test_composite_region_keeps_background_pixel_identical(
    generate_illustrations, tmp_path
):
    # The guarantee behind #90: outside the box, output == prior frame exactly;
    # inside the box, output == the edited (new) content.
    from PIL import Image

    gi = generate_illustrations
    prior = tmp_path / "prior.png"
    Image.new("RGB", (100, 100), (10, 20, 30)).save(prior)
    new_buf = io.BytesIO()
    Image.new("RGB", (100, 100), (200, 100, 50)).save(new_buf, format="PNG")

    out_bytes, mime = gi.composite_region(
        str(prior), new_buf.getvalue(), [0.4, 0.4, 0.6, 0.6]
    )
    assert mime == "image/png"
    out = Image.open(io.BytesIO(out_bytes)).convert("RGB")
    assert out.getpixel((5, 5)) == (10, 20, 30)  # background preserved
    assert out.getpixel((50, 50)) == (200, 100, 50)  # box replaced with new content


def test_composite_region_resizes_mismatched_new_image(
    generate_illustrations, tmp_path
):
    # When the vendor returns a different geometry, the new image is resized to
    # the prior frame before compositing, so the box still lands correctly.
    from PIL import Image

    gi = generate_illustrations
    prior = tmp_path / "prior.png"
    Image.new("RGB", (100, 100), (0, 0, 0)).save(prior)
    new_buf = io.BytesIO()
    Image.new("RGB", (40, 40), (255, 255, 255)).save(
        new_buf, format="PNG"
    )  # different size

    out_bytes, _ = gi.composite_region(
        str(prior), new_buf.getvalue(), [0.0, 0.0, 1.0, 1.0]
    )
    out = Image.open(io.BytesIO(out_bytes)).convert("RGB")
    assert out.size == (100, 100)
    assert out.getpixel((50, 50)) == (255, 255, 255)


# ── #474: one canonical footer, or a reserved strip for the stamp ──────

FOOTER_STYLE = {
    "font_path": None,
    "font_index": 0,
    "target_width_pct": 82.0,
    "baseline_from_bottom_pct": 3.8,
    "color": "#F2EFE6",
}


def test_default_poster_footer_prompt_matches_the_original_bytes(
    generate_illustrations,
):
    original = (
        'A scene. EMBEDDED TEXT -- CRITICAL COMPOSITION RULE: Render the title "A title" '
        "as an integral, stylized part of the scene itself — painted, carved, printed, "
        "lit, woven, or sculpted into the composition in the artwork's own lettering "
        "and materials — not pasted on as a flat overlay or caption. All text must be "
        "fully blended and integrated into the illustration as if it belongs there. "
        "Do NOT reserve blank negative space for a title; the text is part of the artwork."
        " FOOTER -- EXACT DECK-WIDE SPECIFICATION: Along the extreme bottom edge, "
        'render one centered single-line footer with the exact literal text "@speaker • Q&A". '
        "Use the same sober sans-serif type treatment on every slide: medium weight, "
        "small but clearly legible, off-white ink, no outline, no drop shadow, no box, "
        "no icon, no logo, no decorative breaks, no perspective distortion, and no wrapping. "
        "Keep one consistent baseline 3.8% above the lower edge. The footer must occupy "
        "approximately 82% of the slide width and must look like stable editorial page "
        "furniture, not part of the scene. Preserve capitalization and spelling exactly. "
        "Do not render any other footer text."
        + generate_illustrations.POSTER_NO_INVENTED_TEXT
    )
    prompt = generate_illustrations.apply_poster_embed_directive(
        "A scene.", "A title", "@speaker • Q&A"
    )
    assert prompt.encode("utf-8") == original.encode("utf-8")


def test_every_slide_carries_the_same_canonical_footer_block(generate_illustrations):
    gi = generate_illustrations
    footer = "@jbaruch    #RoboCoders    speaking.jbaru.ch"
    first = gi.apply_poster_embed_directive("a factory", "Title one", footer)
    second = gi.apply_poster_embed_directive("a vault", "Title two", footer)
    block = gi.POSTER_FOOTER_BLOCK_TEMPLATE.format(
        footer=json.dumps(footer, ensure_ascii=False),
        placement=gi.DEFAULT_POSTER_FOOTER_PLACEMENT,
        styling=gi.DEFAULT_POSTER_FOOTER_STYLING,
    )
    assert block in first and block in second
    assert first.index("Title one") < first.index(block)
    assert first.endswith(gi.POSTER_NO_INVENTED_TEXT)


def test_a_stamped_footer_reserves_a_strip_and_renders_no_footer_text(
    generate_illustrations,
):
    gi = generate_illustrations
    footer = "@jbaruch    #RoboCoders    speaking.jbaru.ch"
    prompt = gi.apply_poster_embed_directive(
        "a factory", "Title", footer, None, FOOTER_STYLE
    )
    assert footer not in prompt
    assert "FOOTER STRIP" in prompt
    assert "EXACT DECK-WIDE SPECIFICATION" not in prompt
    assert prompt.endswith(gi.POSTER_NO_INVENTED_TEXT)


def test_parse_outline_carries_the_footer_style(generate_illustrations, tmp_path):
    import yaml

    outline = _write_poster_outline(tmp_path)
    data = yaml.safe_load(outline.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_OUTLINE_SCHEMA_VERSION
    data["style_anchor"]["footer_style"] = {"target_width_pct": 70}
    outline.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    parsed = generate_illustrations.parse_outline(str(outline))
    assert parsed["footer_style"] == {**FOOTER_STYLE, "target_width_pct": 70.0}


def test_an_unstampable_footer_exits_with_its_fix_not_a_traceback(
    generate_illustrations, tmp_path, monkeypatch, capsys
):
    """reserved_strip_pct refuses an unusable footer_style during prompting."""
    outline = _write_outline(tmp_path, slides=[])

    def refuse(*_args, **_kwargs):
        raise generate_illustrations.FooterStampError(
            "footer text is too long to fit 82% of a 1600px frame"
        )

    monkeypatch.setattr(generate_illustrations, "run_generate", refuse)
    monkeypatch.setattr("sys.argv", ["generate-illustrations.py", str(outline), "1"])

    with pytest.raises(SystemExit) as exc:
        generate_illustrations.main()

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "the poster footer cannot be stamped" in err
    assert "too long to fit" in err
    assert "Traceback" not in err


def test_a_title_less_stamped_slide_still_reserves_its_footer_strip(
    generate_illustrations,
):
    """The strip depends on the stamped footer, never on the title text."""
    gi = generate_illustrations
    once = gi.apply_poster_embed_directive(
        "A quiet scene.", "", "@jbaruch", footer_style=FOOTER_STYLE
    )
    assert "FOOTER STRIP" in once
    assert "EMBEDDED TEXT" not in once
    assert (
        gi.apply_poster_embed_directive(once, "", "@jbaruch", footer_style=FOOTER_STYLE)
        == once
    )
    # A model-rendered footer is directed on a title-less slide too.
    rendered = gi.apply_poster_embed_directive("A quiet scene.", "", "@jbaruch")
    assert '"@jbaruch"' in rendered and "FOOTER -- EXACT" in rendered
    assert gi.POSTER_NO_INVENTED_TEXT in rendered
    assert gi.apply_poster_embed_directive(rendered, "", "@jbaruch") == rendered
    # A title-free, footer-free plate still gets the text restriction.
    assert gi.apply_poster_embed_directive("A quiet scene.", "", None) == (
        "A quiet scene." + gi.POSTER_NO_INVENTED_TEXT
    )


def test_a_model_rendered_footer_is_directed_verbatim(generate_illustrations):
    """Quotes stay quotes: the footer is delimited and escaped, never rewritten."""
    footer = 'jbaruch • "Shift Left" Devoxx'
    prompt = generate_illustrations.apply_poster_embed_directive(
        "A scene.", "Title", footer
    )
    assert json.dumps(footer, ensure_ascii=False) in prompt
    assert "'Shift Left'" not in prompt


# ── Likeness reference images (slides[].reference_images) ────────────
#
# Driven at the HTTP boundary: urlopen is faked and the captured request is
# what the vendor would receive.


def _photo_bytes(fmt="JPEG", color=(180, 120, 90)):
    from PIL import Image

    stream = io.BytesIO()
    Image.new("RGB", (12, 9), color).save(stream, format=fmt)
    return stream.getvalue()


_PHOTOS = {
    "photos/speaker.jpg": _photo_bytes("JPEG", (180, 120, 90)),
    "photos/speaker-side.png": _photo_bytes("PNG", (60, 90, 140)),
}


def _write_reference_outline(
    tmp_path, model, references=("photos/speaker.jpg",), *, poster=None
):
    """One bio-plate slide with likeness photos written beside the outline.

    `poster` is None for a standard deck, or "model-footer", "stamped", or
    "no-footer" for a poster-theatrical deck.
    """
    for rel in references:
        photo = tmp_path / rel
        photo.parent.mkdir(parents=True, exist_ok=True)
        photo.write_bytes(_PHOTOS[rel])
    slide = {
        "n": 1,
        "chapter": "c",
        "title": "Bio",
        "format": "FULL",
        "image_prompt": "[STYLE ANCHOR] a field-guide engraving of the speaker in his hat",
        "reference_images": list(references),
    }
    poster_args = {}
    if poster:
        slide["text_overlay"] = "Meet Your Guide"
        poster_args = {
            "composition": "poster-theatrical",
            "embedded_footer": (
                None if poster == "no-footer" else "@jbaruch • speaking.jbaru.ch"
            ),
            "footer_style": {} if poster == "stamped" else None,
        }
    return _write_outline(tmp_path, model=model, slides=[slide], **poster_args)


class _FakeResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


_RENDERED = _photo_bytes("PNG", (10, 10, 10))
_B64_RENDERED = __import__("base64").b64encode(_RENDERED).decode("ascii")


def _render_with_fake_http(gi, monkeypatch, tmp_path, outline, model, response):
    """Run fresh generation of slide 1 and return the one captured request."""
    _write_manifest(tmp_path, [model])
    monkeypatch.setattr(
        gi,
        "load_secrets",
        lambda *a: ({"openai": "fixture-key", "gemini": "fixture-key"}, "/x.json"),
    )
    requests = []

    def fake_urlopen(req, timeout=None):
        requests.append(req)
        return _FakeResponse(response)

    monkeypatch.setattr(gi.urllib.request, "urlopen", fake_urlopen)
    gi.run_generate(str(outline), ["1"], lane_options=gi.ImageProviderOptions())
    assert len(requests) == 1
    assert (tmp_path / "illustrations" / "slide-01.png").read_bytes() == _RENDERED
    return requests[0]


def _multipart_parts(req):
    """(name, filename, content_type, content) for each multipart form part."""
    content_type = req.get_header("Content-type")
    boundary = content_type.split("boundary=", 1)[1].encode("ascii")
    parts = []
    for chunk in req.data.split(b"--" + boundary)[1:-1]:
        head, _, content = chunk.strip(b"\r\n").partition(b"\r\n\r\n")
        headers = head.decode("utf-8")
        name = headers.split('name="', 1)[1].split('"', 1)[0]
        filename = (
            headers.split('filename="', 1)[1].split('"', 1)[0]
            if 'filename="' in headers
            else None
        )
        ctype = (
            headers.split("Content-Type: ", 1)[1].strip()
            if "Content-Type: " in headers
            else None
        )
        parts.append((name, filename, ctype, content))
    return parts


_OPENAI_RESPONSE = {"data": [{"b64_json": _B64_RENDERED}]}
_GEMINI_RESPONSE = {
    "candidates": [
        {
            "content": {
                "parts": [
                    {"inlineData": {"mimeType": "image/png", "data": _B64_RENDERED}}
                ]
            }
        }
    ]
}


def test_parse_outline_resolves_reference_images_to_absolute_paths(
    generate_illustrations, tmp_path
):
    outline = _write_reference_outline(
        tmp_path, "gemini-3-pro-image", ("photos/speaker.jpg",)
    )
    slide = generate_illustrations.parse_outline(str(outline))["slides"][0]
    assert slide["reference_images"] == [str(tmp_path / "photos" / "speaker.jpg")]


def test_a_slide_without_reference_images_carries_none(generate_illustrations):
    slides = generate_illustrations.parse_outline(FIXTURE)["slides"]
    assert all("reference_images" not in s for s in slides)


@pytest.mark.parametrize(
    "references,field",
    [
        (("photos/speaker.jpg",), "image"),
        (("photos/speaker.jpg", "photos/speaker-side.png"), "image[]"),
    ],
    ids=["one-photo", "two-photos"],
)
def test_openai_generation_sends_the_reference_photos_to_images_edits(
    generate_illustrations, monkeypatch, tmp_path, references, field
):
    gi = generate_illustrations
    model = "gpt-image-2.6-flare"
    outline = _write_reference_outline(tmp_path, model, references)

    req = _render_with_fake_http(
        gi, monkeypatch, tmp_path, outline, model, _OPENAI_RESPONSE
    )

    assert req.full_url == f"{gi.OPENAI_API_BASE}/images/edits"
    parts = _multipart_parts(req)
    images = [(n, f, c, body) for n, f, c, body in parts if f is not None]
    expected_types = {".jpg": "image/jpeg", ".png": "image/png"}
    assert images == [
        (
            field,
            os.path.basename(rel),
            expected_types[os.path.splitext(rel)[1]],
            _PHOTOS[rel],
        )
        for rel in references
    ]
    fields = {n: body.decode("utf-8") for n, f, _, body in parts if f is None}
    assert fields["model"] == model
    assert fields["size"] == "2048x1152"
    assert "mask" not in fields
    prompt = fields["prompt"]
    assert "field-guide engraving of the speaker" in prompt
    assert gi.LIKENESS_REFERENCE_DIRECTIVE in prompt
    assert prompt.endswith(gi.COMPOSE_ONLY_DIRECTIVE)


@pytest.mark.parametrize(
    "model,image_size,expected_size",
    [
        ("gemini-3-pro-image", None, "2K"),
        ("gemini-nano-banana-3", None, "2K"),
        ("gemini-nano-banana-3", "1K", "1K"),
        ("gemini-nano-banana-3", "4K", "4K"),
        ("gemini-3.1-flash-image", None, None),
        ("gemini-3.1-flash-image", "2K", "2K"),
    ],
)
def test_gemini_generation_sends_image_config_and_inline_references(
    generate_illustrations, monkeypatch, tmp_path, model, image_size, expected_size
):
    gi = generate_illustrations
    references = ("photos/speaker.jpg", "photos/speaker-side.png")
    outline = _write_reference_outline(tmp_path, model, references)

    _write_manifest(tmp_path, [model])
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    requests = []

    def fake_urlopen(req, timeout=None):
        requests.append(req)
        return _FakeResponse(_GEMINI_RESPONSE)

    monkeypatch.setattr(gi.urllib.request, "urlopen", fake_urlopen)
    argv = ["generate-illustrations.py", "--vault", str(tmp_path)]
    if image_size:
        argv += ["--image-size", image_size]
    monkeypatch.setattr(gi.sys, "argv", argv + [str(outline), "1"])
    gi.main()

    assert (tmp_path / "illustrations" / "slide-01.png").read_bytes() == _RENDERED
    (req,) = requests
    assert f"/{model}:generateContent" in req.full_url
    payload = json.loads(req.data)
    expected_config = {"aspectRatio": "16:9"}
    if expected_size:
        expected_config["imageSize"] = expected_size
    assert payload["generationConfig"]["imageConfig"] == expected_config
    parts = payload["contents"][0]["parts"]
    b64 = __import__("base64").b64encode
    assert parts[:-1] == [
        {
            "inlineData": {
                "mimeType": mime,
                "data": b64(_PHOTOS[rel]).decode("ascii"),
            }
        }
        for rel, mime in zip(references, ["image/jpeg", "image/png"])
    ]
    assert gi.LIKENESS_REFERENCE_DIRECTIVE in parts[-1]["text"]


@pytest.mark.parametrize(
    "slide_format,aspect_ratio,reject_size",
    [("FULL", "16:9", False), ("IMG+TXT", "2:3", True)],
)
def test_gemini_build_requests_edit_geometry_and_surfaces_size_rejection(
    generate_illustrations,
    monkeypatch,
    tmp_path,
    capsys,
    slide_format,
    aspect_ratio,
    reject_size,
):
    gi = generate_illustrations
    model = "gemini-3-pro-image"
    outline = _write_outline(
        tmp_path,
        model=model,
        slides=[
            {
                "n": 1,
                "chapter": "c",
                "title": "Panel",
                "format": slide_format,
                "image_prompt": "A panel",
                "builds": [
                    {
                        "step": 0,
                        "desc": "Frame",
                        "erase": "Erase the label. Keep the frame.",
                    },
                    {"step": 1, "desc": "Frame with label"},
                ],
            }
        ],
    )
    _write_manifest(tmp_path, [model])
    output = tmp_path / "illustrations"
    output.mkdir()
    (output / "slide-01.png").write_bytes(_RENDERED)
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    monkeypatch.setattr(gi.time, "sleep", lambda *_: None)
    requests = []

    def fake_urlopen(req, timeout=None):
        requests.append(json.loads(req.data))
        if reject_size:
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                Message(),
                io.BytesIO(b'{"error":"Unsupported image size 4K"}'),
            )
        return _FakeResponse(_GEMINI_RESPONSE)

    monkeypatch.setattr(gi.urllib.request, "urlopen", fake_urlopen)
    argv = [
        "generate-illustrations.py",
        str(outline),
        "--vault",
        str(tmp_path),
        "--build",
        "1",
    ]
    expected_config = {"aspectRatio": aspect_ratio, "imageSize": "2K"}
    if reject_size:
        argv += ["--image-size", "4K"]
        expected_config["imageSize"] = "4K"
    monkeypatch.setattr(gi.sys, "argv", argv)

    if reject_size:
        with pytest.raises(SystemExit) as exc:
            gi.main()
        assert exc.value.code == 1
        assert (
            'HTTP 400: {"error":"Unsupported image size 4K"}' in capsys.readouterr().err
        )
        assert not list(output.rglob("slide-01-build-00.png"))
    else:
        gi.main()
        (frame,) = output.rglob("slide-01-build-00.png")
        assert frame.read_bytes() == _RENDERED

    (payload,) = requests
    assert payload["generationConfig"]["imageConfig"] == expected_config
    parts = payload["contents"][0]["parts"]
    assert parts[0]["inlineData"]["data"] == _B64_RENDERED
    assert "Erase the label" in parts[1]["text"]


def test_likeness_directive_frames_composition_not_face_preservation(
    generate_illustrations,
):
    """skills/illustrations/references/thumbnail-generation-rules.md §6: no assertive preservation language."""
    directive = generate_illustrations.LIKENESS_REFERENCE_DIRECTIVE.lower()
    assert "only as a guide to that person's facial likeness" in directive
    assert "illustration style and medium" in directive
    assert "do not paste in" in directive
    for assertive in ("exact", "preserve", "maintain", "bone structure", "skin"):
        assert assertive not in directive


def test_apply_likeness_directive_is_idempotent(generate_illustrations):
    gi = generate_illustrations
    once = gi.apply_likeness_directive("a scene")
    assert gi.apply_likeness_directive(once) == once


@pytest.mark.parametrize("poster", ["model-footer", "stamped"])
def test_poster_generation_keeps_its_text_directives_with_references(
    generate_illustrations, monkeypatch, tmp_path, poster
):
    gi = generate_illustrations
    model = "gemini-3-pro-image"
    outline = _write_reference_outline(tmp_path, model, poster=poster)

    req = _render_with_fake_http(
        gi, monkeypatch, tmp_path, outline, model, _GEMINI_RESPONSE
    )

    parts = json.loads(req.data)["contents"][0]["parts"]
    assert "inlineData" in parts[0]
    prompt = parts[-1]["text"]
    assert (
        'EMBEDDED TEXT -- CRITICAL COMPOSITION RULE: Render the title "Meet Your Guide"'
        in prompt
    )
    if poster == "stamped":
        assert "FOOTER STRIP" in prompt
        assert "@jbaruch" not in prompt
    else:
        assert (
            gi.POSTER_FOOTER_BLOCK_TEMPLATE.format(
                footer=json.dumps("@jbaruch • speaking.jbaru.ch", ensure_ascii=False),
                placement=gi.DEFAULT_POSTER_FOOTER_PLACEMENT,
                styling=gi.DEFAULT_POSTER_FOOTER_STYLING,
            )
            in prompt
        )
    assert gi.POSTER_NO_INVENTED_TEXT in prompt
    assert "TITLE SAFE ZONE" not in prompt
    assert prompt.endswith(
        gi.POSTER_NO_INVENTED_TEXT
        + gi.LIKENESS_REFERENCE_DIRECTIVE
        + gi.COMPOSE_ONLY_DIRECTIVE
    )


def test_imagen_refuses_reference_images_without_calling_any_api(
    generate_illustrations, monkeypatch
):
    gi = generate_illustrations
    monkeypatch.setattr(
        gi.urllib.request, "urlopen", lambda *a, **k: pytest.fail("called an API")
    )
    render = gi.generate_image(
        "a scene",
        "imagen-4.0-generate-001",
        gi.ImageKeys(),
        "FULL",
        reference_images=["/photos/speaker.jpg"],
    )
    assert render.data is None and render.lane is None
    assert "Reference images are not supported for Imagen" in render.detail
    assert "remove the slide's reference_images" in render.detail


def test_compare_sends_slide_and_deck_references_to_every_model(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    outline = _write_reference_outline(tmp_path, "gemini-3-pro-image")
    hero = tmp_path / "hero.png"
    hero.write_bytes(_RENDERED)
    data = yaml.safe_load(outline.read_text())
    data["style_anchor"]["style_references"] = [hero.name]
    outline.write_text(yaml.safe_dump(data))
    calls = []
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(
        gi,
        "generate_image",
        lambda prompt, model, *a, **k: (
            calls.append((model, prompt, k.get("reference_images"))),
            (b"x", "image/png"),
        )[1],
    )
    gi.run_compare(str(outline), 1)
    expected = [str(tmp_path / "photos" / "speaker.jpg"), str(hero)]
    assert calls and all(refs == expected for _, _, refs in calls)
    assert all(gi.LIKENESS_REFERENCE_DIRECTIVE in prompt for _, prompt, _ in calls)
    assert all("another slide from this same deck" in prompt for _, prompt, _ in calls)


def test_style_explore_renders_without_references_and_says_so(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    gi = generate_illustrations
    outline = _write_reference_outline(tmp_path, "gemini-3-pro-image")
    cand = _candidates(
        slides={"FULL": 1},
        models=["gemini-3-pro-image"],
        styles=[{"name": "Engraving", "anchors": {"FULL": "copperplate engraving"}}],
    )
    calls = []
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(
        gi,
        "generate_image",
        lambda prompt, *a, **k: (
            calls.append((prompt, k.get("reference_images"))),
            (b"x", "image/png"),
        )[1],
    )
    gi.run_style_explore(str(outline), _write_candidates(tmp_path, cand))
    assert len(calls) == 1
    prompt, references = calls[0]
    assert references is None
    assert gi.LIKENESS_REFERENCE_DIRECTIVE not in prompt
    assert "declares reference_images" in capsys.readouterr().err


# ── Opt-in OpenRouter lane ────────────────────────────────────────────

_OPENROUTER_RESPONSE = {
    "data": [{"b64_json": _B64_RENDERED, "media_type": "image/png"}],
    "usage": {"cost": 0.04},
}
_OPENROUTER_OPTIONS = ("openrouter", False)


def _openrouter_keys(gi, monkeypatch, **keys):
    monkeypatch.setattr(
        gi,
        "load_secrets",
        lambda *a: ({"openrouter": "or-key", **keys}, "/x.json"),
    )
    return gi.ImageKeys(options=gi.ImageProviderOptions(*_OPENROUTER_OPTIONS))


@pytest.mark.parametrize(
    "model,slug",
    [
        ("gemini-3-pro-image", "google/gemini-3-pro-image"),
        ("nano-banana-pro", "google/gemini-3-pro-image"),
        ("gpt-image-2.5-flare", "openai/gpt-image-2.5-flare"),
    ],
)
def test_openrouter_routes_registry_models_to_vendor_namespace(
    generate_illustrations, monkeypatch, model, slug
):
    gi = generate_illustrations
    requests = []

    def fake_urlopen(req, timeout=None):
        requests.append(req)
        return _FakeResponse(_OPENROUTER_RESPONSE)

    monkeypatch.setattr(gi.urllib.request, "urlopen", fake_urlopen)
    render = gi.generate_image(
        "a scene", model, _openrouter_keys(gi, monkeypatch), "FULL"
    )
    assert render.data == _RENDERED
    assert render.lane.lane == "openrouter"
    assert render.lane.served_model == slug
    (req,) = requests
    assert req.full_url == "https://openrouter.ai/api/v1/images"
    assert req.get_header("Authorization") == "Bearer or-key"
    body = json.loads(req.data)
    assert body["model"] == slug
    assert body["aspect_ratio"] == "16:9"
    assert body.get("resolution") == ("2K" if slug.startswith("google/") else None)
    assert body["prompt"] == "a scene"


def test_openrouter_uses_portrait_ratio_for_img_txt(
    generate_illustrations, monkeypatch
):
    gi = generate_illustrations
    seen = []
    monkeypatch.setattr(
        gi.urllib.request,
        "urlopen",
        lambda req, timeout=None: (
            seen.append(json.loads(req.data)) or _FakeResponse(_OPENROUTER_RESPONSE)
        ),
    )
    gi.generate_image(
        "s", "gemini-3-pro-image", _openrouter_keys(gi, monkeypatch), "IMG+TXT"
    )
    assert seen[0]["aspect_ratio"] == "2:3"


def test_openrouter_is_never_the_default(generate_illustrations, monkeypatch):
    # A lone OpenRouter key must not redirect an unflagged run off the direct API.
    gi = generate_illustrations
    monkeypatch.setattr(
        gi, "load_secrets", lambda *a: ({"openrouter": "or-key"}, "/x.json")
    )
    monkeypatch.setattr(
        gi.urllib.request, "urlopen", lambda *a, **k: pytest.fail("called an API")
    )
    render = gi.generate_image(
        "s",
        "gemini-3-pro-image",
        gi.ImageKeys(options=gi.ImageProviderOptions("api")),
        "FULL",
    )
    assert render.data is None
    assert "image_api_key_missing" in render.detail
    assert render.lane.lane == "api"


def test_load_secrets_openrouter_file_then_env(
    generate_illustrations, tmp_path, monkeypatch
):
    gi = generate_illustrations
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    (tmp_path / "secrets.json").write_text(
        json.dumps({"openrouter": {"api_key": "from-file"}})
    )
    assert gi.load_secrets(str(tmp_path))[0]["openrouter"] == "from-file"
    (tmp_path / "secrets.json").write_text("{}")
    monkeypatch.setenv("OPENROUTER_API_KEY", "from-env")
    assert gi.load_secrets(str(tmp_path))[0]["openrouter"] == "from-env"


def test_openrouter_lane_needs_only_its_own_key(generate_illustrations, monkeypatch):
    # Google/OpenAI keys absent, OpenRouter present: renders.
    gi = generate_illustrations
    keys = _openrouter_keys(gi, monkeypatch)
    assert keys.require("gemini", "openrouter")["openrouter"] == "or-key"
    monkeypatch.setattr(gi, "load_secrets", lambda *a: ({"gemini": "g"}, "/x.json"))
    with pytest.raises(gi.ImageLaneError, match="OPENROUTER_API_KEY"):
        gi.ImageKeys().require("gemini", "openrouter")


def test_openrouter_http_error_is_a_failed_render(generate_illustrations, monkeypatch):
    gi = generate_illustrations

    def boom(req, timeout=None):
        raise gi.urllib.error.HTTPError(
            req.full_url, 402, "Payment Required", {}, io.BytesIO(b"no credits")
        )

    monkeypatch.setattr(gi.urllib.request, "urlopen", boom)
    render = gi.generate_image(
        "s", "gemini-3-pro-image", _openrouter_keys(gi, monkeypatch), "FULL"
    )
    assert render.data is None
    assert render.detail == "HTTP 402: no credits"
    assert render.lane.lane == "openrouter"


def test_openrouter_response_without_image_is_a_failed_render(
    generate_illustrations, monkeypatch
):
    gi = generate_illustrations
    monkeypatch.setattr(
        gi.urllib.request, "urlopen", lambda *a, **k: _FakeResponse({"data": []})
    )
    render = gi.generate_image(
        "s", "gemini-3-pro-image", _openrouter_keys(gi, monkeypatch), "FULL"
    )
    assert render.data is None
    assert "No image in OpenRouter response" in render.detail


def test_openrouter_refuses_unsupported_operations_without_any_call(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    monkeypatch.setattr(
        gi.urllib.request, "urlopen", lambda *a, **k: pytest.fail("called an API")
    )
    keys = _openrouter_keys(gi, monkeypatch)
    source = tmp_path / "in.png"
    source.write_bytes(_RENDERED)
    for render in (
        gi.edit_image(str(source), "erase it", "gemini-3-pro-image", keys, "FULL"),
        gi.edit_image(
            str(source),
            "erase it",
            "gpt-image-2.5-flare",
            keys,
            "FULL",
            erase_region=[0, 0, 0.5, 0.5],
        ),
        gi.generate_image(
            "s", "gemini-3-pro-image", keys, "FULL", reference_images=[str(source)]
        ),
        gi.generate_image("s", "imagen-4.0-generate-001", keys, "FULL"),
    ):
        assert render.data is None
        assert "openrouter_" in render.detail or "Imagen" in render.detail


def test_openrouter_receipt_records_gateway_and_exact_model(
    generate_illustrations, monkeypatch
):
    gi = generate_illustrations
    monkeypatch.setattr(
        gi.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResponse(_OPENROUTER_RESPONSE),
    )
    render = gi.generate_image(
        "s", "nano-banana-pro", _openrouter_keys(gi, monkeypatch), "FULL"
    )
    lane = render.provenance()["lane"]
    assert lane["lane"] == "openrouter"
    assert lane["requested_model"] == "gemini-3-pro-image"
    assert lane["served_model"] == "google/gemini-3-pro-image"
    assert lane["geometry"] == "aspect_ratio"


def _gate_for(gi, tmp_path, provenance_lane, model="gemini-3-pro-image"):
    """Bake `model`, record one OK explore cell carrying `provenance_lane`."""
    outline = _write_gate_outline(tmp_path, model=model)
    rel = f"s/full/{model}.png"
    (tmp_path / "style-explore" / "s" / "full").mkdir(parents=True)
    (tmp_path / "style-explore" / rel).write_bytes(b"img")
    result = {
        "style": "S",
        "format": "FULL",
        "model": model,
        "status": "OK",
        "rel_path": rel,
        "provenance": {"lane": provenance_lane},
    }
    gi.write_rendered_manifest(str(tmp_path / "style-explore"), str(outline), [result])
    return gi.check_style_explore(str(outline))


def test_bake_gate_accepts_a_real_openrouter_render(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    monkeypatch.setattr(
        gi.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResponse(_OPENROUTER_RESPONSE),
    )
    render = gi.generate_image(
        "s", "gemini-3-pro-image", _openrouter_keys(gi, monkeypatch), "FULL"
    )
    verdict = _gate_for(gi, tmp_path, render.provenance()["lane"])
    assert verdict["gate_passed"] is True


def test_bake_gate_accepts_an_openrouter_gpt_image_render_for_the_dated_model(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    monkeypatch.setattr(
        gi.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResponse(_OPENROUTER_RESPONSE),
    )
    render = gi.generate_image(
        "s", "gpt-image-2.5-flare", _openrouter_keys(gi, monkeypatch), "FULL"
    )
    lane = render.provenance()["lane"]
    assert lane["served_model"] == "openai/gpt-image-2.5-flare"
    verdict = _gate_for(gi, tmp_path, lane, model="gpt-image-2.5-flare-2026-09-08")
    assert verdict["gate_passed"] is True


def test_bake_gate_ignores_openrouter_cells_in_a_v2_manifest(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    monkeypatch.setattr(
        gi.urllib.request,
        "urlopen",
        lambda *a, **k: _FakeResponse(_OPENROUTER_RESPONSE),
    )
    render = gi.generate_image(
        "s", "gemini-3-pro-image", _openrouter_keys(gi, monkeypatch), "FULL"
    )
    _gate_for(gi, tmp_path, render.provenance()["lane"])
    manifest = tmp_path / "style-explore" / "rendered.json"
    data = json.loads(manifest.read_text())
    manifest.write_text(json.dumps({**data, "schema_version": 2}))
    outline = tmp_path / "outline.yaml"
    assert gi.check_style_explore(str(outline))["gate_passed"] is False


@pytest.mark.parametrize(
    "tamper",
    [
        {"served_model": "google/gemini-3-flash-image"},
        {"served_model": "gemini-3-pro-image"},
        {"served_model": "openai/gemini-3-pro-image"},
        {"geometry": "requested"},
        {"lane": "cli"},
    ],
)
def test_bake_gate_rejects_openrouter_receipts_that_do_not_prove_the_model(
    generate_illustrations, tmp_path, tamper
):
    lane = {
        "family": "gemini",
        "lane": "openrouter",
        "operation": "generate",
        "requested_model": "gemini-3-pro-image",
        "served_model": "google/gemini-3-pro-image",
        "geometry": "aspect_ratio",
        "reason_code": "openrouter_forced",
    }
    verdict = _gate_for(generate_illustrations, tmp_path, {**lane, **tamper})
    assert verdict["gate_passed"] is False


def test_style_explore_carries_the_sample_slides_labels_and_licence(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    path = _write_outline(
        tmp_path,
        slides=[
            {
                "n": 1,
                "chapter": "c",
                "title": "First slide",
                "format": "FULL",
                "image_prompt": "[STYLE ANCHOR] A coat rack.",
                "labels": [{"object": "coat rack", "text": "Reserved for winter"}],
                "label_licence": 1,
            }
        ],
    )
    candidates = _candidates(
        slides={"FULL": 1},
        models=["gemini-3-pro-image"],
        styles=[{"name": "Engraving", "anchors": {"FULL": "copperplate engraving"}}],
    )
    prompts = []
    monkeypatch.setattr(gi.time, "sleep", lambda *a, **k: None)
    monkeypatch.setattr(
        gi,
        "generate_image",
        lambda prompt, *a, **k: (prompts.append(prompt), (b"x", "image/png"))[1],
    )
    gi.run_style_explore(str(path), _write_candidates(tmp_path, candidates))

    assert len(prompts) == 1
    assert "On or pointing to coat rack:\nReserved for winter\n" in prompts[0]
    assert "up to 1 small style-native text element on things" in prompts[0]
    assert "Keep it outside the title." in prompts[0]


@pytest.mark.parametrize(
    "model,style_count,with_likeness,poster",
    [
        ("gemini-nano-banana-3", 1, False, "model-footer"),
        ("gemini-nano-banana-3", 2, True, "model-footer"),
        ("gpt-image-2.6-flare", 1, True, "model-footer"),
        ("gemini-nano-banana-3", 1, False, None),
        ("gemini-nano-banana-3", 1, False, "no-footer"),
        ("gemini-nano-banana-3", 1, False, "stamped"),
    ],
)
def test_deck_style_references_follow_likeness_in_provider_payload(
    generate_illustrations,
    monkeypatch,
    tmp_path,
    model,
    style_count,
    with_likeness,
    poster,
):
    gi = generate_illustrations
    likeness = ("photos/speaker.jpg",) if with_likeness else ()
    outline = _write_reference_outline(tmp_path, model, likeness, poster=poster)
    heroes = []
    for i in range(style_count):
        path = tmp_path / f"hero-{i}.png"
        path.write_bytes(_photo_bytes("PNG", (i, 20, 0)))
        heroes.append(path)
    data = yaml.safe_load(outline.read_text())
    data["style_anchor"]["style_references"] = [
        path.name if i == 0 else str(path) for i, path in enumerate(heroes)
    ]
    outline.write_text(yaml.safe_dump(data))
    assert gi.parse_outline(outline)["style_references"] == [str(p) for p in heroes]

    is_openai = model.startswith("gpt-")
    req = _render_with_fake_http(
        gi,
        monkeypatch,
        tmp_path,
        outline,
        model,
        _OPENAI_RESPONSE if is_openai else _GEMINI_RESPONSE,
    )
    expected = [*(tmp_path / rel for rel in likeness), *heroes]
    if is_openai:
        assert req.full_url.endswith("/images/edits")
        parts = _multipart_parts(req)
        assert [(f, content) for _, f, _, content in parts if f] == [
            (path.name, path.read_bytes()) for path in expected
        ]
        prompt = next(content.decode() for n, _, _, content in parts if n == "prompt")
    else:
        parts = json.loads(req.data)["contents"][0]["parts"]
        assert [part["inlineData"]["data"] for part in parts[:-1]] == [
            __import__("base64").b64encode(path.read_bytes()).decode()
            for path in expected
        ]
        prompt = parts[-1]["text"]

    assert (gi.LIKENESS_REFERENCE_DIRECTIVE in prompt) is with_likeness
    if with_likeness:
        assert f"the first 1 for likeness, followed by {style_count}" in prompt
    if poster != "model-footer":
        assert "Match its drawing style and paper" in prompt
        assert "draw any recurring characters exactly as they appear in it" in prompt
        assert "Do not render any footer or other text from it." in prompt
        assert "copy its footer exactly" not in prompt
        if poster == "stamped":
            assert "Keep the reserved footer strip clear" in prompt
    elif style_count == 1:
        assert (
            "The attached reference image is another slide from this same deck. Match "
            "its drawing style and paper, draw any recurring characters exactly as "
            "they appear in it, and copy its footer exactly: same text, typeface, "
            "size, colour, alignment and position. Only the scene and title change."
        ) in prompt
    else:
        assert (
            "The attached reference images are other slides from this same deck."
            in prompt
        )
        assert "they appear in them, and copy their footer exactly" in prompt


@pytest.mark.parametrize("model", ["gemini-nano-banana-3", "gpt-image-2.6-flare"])
def test_regenerating_hero_keeps_original_style_reference_bytes(
    generate_illustrations, monkeypatch, tmp_path, model
):
    gi = generate_illustrations
    hero = tmp_path / "illustrations" / "slide-01.png"
    hero.parent.mkdir()
    original = _PHOTOS["photos/speaker-side.png"]
    hero.write_bytes(original)
    outline = _write_outline(
        tmp_path,
        model=model,
        style_references=[str(hero.relative_to(tmp_path))],
        slides=[
            {
                "n": n,
                "chapter": "c",
                "title": title,
                "format": "FULL",
                "image_prompt": f"Illustrate {title}.",
            }
            for n, title in enumerate(("Hero", "Follow-up"), start=1)
        ],
    )
    _write_manifest(tmp_path, [model])
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(gi.time, "sleep", lambda _: None)
    attached = []

    def fake_urlopen(req, timeout=None):
        if attached:
            assert hero.read_bytes() == _RENDERED
        if model.startswith("gpt-"):
            attached.extend(
                content for _, name, _, content in _multipart_parts(req) if name
            )
            return _FakeResponse(_OPENAI_RESPONSE)
        parts = json.loads(req.data)["contents"][0]["parts"]
        attached.append(__import__("base64").b64decode(parts[0]["inlineData"]["data"]))
        return _FakeResponse(_GEMINI_RESPONSE)

    monkeypatch.setattr(gi.urllib.request, "urlopen", fake_urlopen)
    gi.run_generate(str(outline), ["all"])

    assert attached == [original, original]
    assert (hero.parent / "slide-02.png").read_bytes() == _RENDERED


def test_gemini_build_reuses_base_request_without_attaching_style_references(
    generate_illustrations,
    monkeypatch,
    tmp_path,
    capsys,
):
    gi = generate_illustrations
    model = "gemini-nano-banana-3"
    hero = tmp_path / "hero.png"
    hero.write_bytes(_PHOTOS["photos/speaker-side.png"])
    outline = _write_outline(
        tmp_path,
        model=model,
        style_references=[hero.name],
        slides=[
            {
                "n": 1,
                "chapter": "c",
                "title": "Panel",
                "format": "IMG+TXT",
                "image_prompt": "A panel with a label",
                "builds": [
                    {
                        "step": 0,
                        "desc": "Panel",
                        "erase": "Erase the label. Keep the panel.",
                    },
                    {"step": 1, "desc": "Panel with label"},
                ],
            },
        ],
    )
    _write_manifest(tmp_path, [model])
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    requests = []

    def fake_urlopen(req, timeout=None):
        requests.append(json.loads(req.data))
        return _FakeResponse(_GEMINI_RESPONSE)

    monkeypatch.setattr(gi.urllib.request, "urlopen", fake_urlopen)
    gi.run_generate(
        outline, ["1"], lane_options=gi.ImageProviderOptions(gemini_image_size="4K")
    )
    receipt = tmp_path / "illustrations" / ".slide-01.png.gemini-geometry.json"
    assert json.loads(receipt.read_text()) == {
        "schema_version": 1,
        "sha256": hashlib.sha256(_RENDERED).hexdigest(),
        "geometry": ["2:3", "4K"],
    }

    # Refreshing the outline's layout cannot change the base frame's geometry.
    data = yaml.safe_load(outline.read_text())
    data["slides"][0]["format"] = "FULL"
    outline.write_text(yaml.safe_dump(data))
    with pytest.raises(SystemExit) as exc:
        gi.run_build(
            outline, "1", lane_options=gi.ImageProviderOptions(gemini_image_size="1K")
        )
    assert exc.value.code == 1
    assert "differs from slide 1's base request (4K)" in capsys.readouterr().err

    gi.run_build(outline, "1")
    assert [r["generationConfig"]["imageConfig"] for r in requests] == [
        {"aspectRatio": "2:3", "imageSize": "4K"},
        {"aspectRatio": "2:3", "imageSize": "4K"},
    ]
    parts = requests[-1]["contents"][0]["parts"]
    assert len(parts) == 2
    assert parts[0]["inlineData"]["data"] == _B64_RENDERED
    assert "Erase the label" in parts[1]["text"]
    assert "style reference" not in parts[1]["text"]


@pytest.mark.parametrize(
    ("version_fields", "warning"),
    [
        ({"schema_version": 2}, "unsupported schema_version"),
        ({"schema_version": True}, "unsupported schema_version"),
        ({}, "unsupported schema_version"),
        (None, "Expecting property name"),
    ],
    ids=["unknown-version", "boolean-version", "unversioned", "invalid-json"],
)
def test_unusable_gemini_geometry_receipt(
    generate_illustrations, tmp_path, capsys, version_fields, warning
):
    image = tmp_path / "slide-01.png"
    image.write_bytes(_RENDERED)
    receipt = tmp_path / ".slide-01.png.gemini-geometry.json"
    record = {
        "sha256": hashlib.sha256(_RENDERED).hexdigest(),
        "geometry": ["2:3", "4K"],
    }
    receipt.write_text(
        "{" if version_fields is None else json.dumps(record | version_fields)
    )

    assert generate_illustrations._read_base_geometry(image) is None
    diagnostic = capsys.readouterr().err
    assert str(receipt) in diagnostic
    assert warning in diagnostic


def _stub_edit(gi, monkeypatch, output_dir, inputs):
    outline = {"model": "gemini-3-pro-image", "slides": []}
    monkeypatch.setattr(
        gi, "_load_context", lambda p, **kw: ({}, outline, str(output_dir))
    )
    monkeypatch.setattr(
        gi,
        "edit_image",
        lambda path, *a, **k: (inputs.append(path), (b"edited", "image/png"))[1],
    )


def _base_and_newer_experiment(tmp_path):
    base = tmp_path / "slide-05.jpg"
    base.write_bytes(b"approved")
    experiment = tmp_path / "slide-05-v2.jpg"
    experiment.write_bytes(b"rejected")
    os.utime(base, (1_000, 1_000))
    os.utime(experiment, (2_000, 2_000))
    return base, experiment


@pytest.mark.parametrize("mode", ["run_fix", "run_edit"])
def test_fix_and_edit_start_from_base_not_newer_experiment(
    generate_illustrations, monkeypatch, tmp_path, capsys, mode
):
    # #636: a rejected, newer -v2 must not replace the promoted base as input.
    gi = generate_illustrations
    base, _ = _base_and_newer_experiment(tmp_path)
    inputs = []
    _stub_edit(gi, monkeypatch, tmp_path, inputs)

    getattr(gi, mode)("ignored.yaml", 5, "change the hat")

    assert inputs == [str(base)]
    assert (tmp_path / "slide-05-v3.png").read_bytes() == b"edited"
    err = capsys.readouterr().err
    assert "slide-05-v2.jpg" in err and "--from" in err


@pytest.mark.parametrize("mode", ["run_fix", "run_edit"])
def test_fix_and_edit_from_uses_named_experiment(
    generate_illustrations, monkeypatch, tmp_path, capsys, mode
):
    gi = generate_illustrations
    _, experiment = _base_and_newer_experiment(tmp_path)
    inputs = []
    _stub_edit(gi, monkeypatch, tmp_path, inputs)

    getattr(gi, mode)("ignored.yaml", 5, "change the hat", source=str(experiment))

    assert inputs == [str(experiment)]
    assert "WARNING" not in capsys.readouterr().err


def test_fix_base_newer_than_experiments_prints_no_warning(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    # A promoted base (copied over after the experiments) raises no warning.
    gi = generate_illustrations
    base, experiment = _base_and_newer_experiment(tmp_path)
    os.utime(base, (3_000, 3_000))
    inputs = []
    _stub_edit(gi, monkeypatch, tmp_path, inputs)

    gi.run_fix("ignored.yaml", 5, "change the hat")

    assert inputs == [str(base)]
    assert "WARNING" not in capsys.readouterr().err


@pytest.mark.parametrize("source", [None, "missing.jpg"])
def test_fix_without_usable_input_exits_before_editing(
    generate_illustrations, monkeypatch, tmp_path, source
):
    # Only an experiment on disk: no base and no valid --from is an error,
    # never a silent pick of the experiment.
    gi = generate_illustrations
    (tmp_path / "slide-05-v2.jpg").write_bytes(b"rejected")
    inputs = []
    _stub_edit(gi, monkeypatch, tmp_path, inputs)

    with pytest.raises(SystemExit) as exc:
        gi.run_fix(
            "ignored.yaml",
            5,
            "change the hat",
            source=source and str(tmp_path / source),
        )

    assert exc.value.code == 1
    assert inputs == []


@pytest.mark.parametrize(
    "arguments,mode",
    [(["--fix", "5", "hat"], "run_fix"), (["--edit", "5", "hat"], "run_edit")],
)
def test_main_forwards_from_to_fix_and_edit(
    generate_illustrations, monkeypatch, tmp_path, arguments, mode
):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    seen = []
    monkeypatch.setattr(gi, mode, lambda *a, **kw: seen.append(kw["source"]))
    monkeypatch.setattr(gi, "_cli_vault_path", None)
    monkeypatch.setattr(
        gi.sys, "argv", ["generate", str(outline), *arguments, "--from", "x.jpg"]
    )

    gi.main()

    assert seen == ["x.jpg"]


def test_main_rejects_from_without_edit_or_fix(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    monkeypatch.setattr(
        gi.sys, "argv", ["generate", str(outline), "all", "--from", "x.jpg"]
    )

    with pytest.raises(SystemExit) as exc:
        gi.main()

    assert exc.value.code == 2


@pytest.mark.parametrize("mode", ["run_fix", "run_edit"])
def test_from_outside_missing_output_dir_saves_result(
    generate_illustrations, monkeypatch, tmp_path, mode
):
    # --from works before illustrations/ exists; the paid edit is not lost.
    gi = generate_illustrations
    source = tmp_path / "elsewhere.jpg"
    source.write_bytes(b"experiment")
    output_dir = tmp_path / "illustrations"
    inputs = []
    _stub_edit(gi, monkeypatch, output_dir, inputs)

    getattr(gi, mode)("ignored.yaml", 5, "change the hat", source=str(source))

    assert inputs == [str(source)]
    assert (output_dir / "slide-05-v2.png").read_bytes() == b"edited"


def test_fix_empty_from_is_an_error_not_the_base(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    _base_and_newer_experiment(tmp_path)
    inputs = []
    _stub_edit(gi, monkeypatch, tmp_path, inputs)

    with pytest.raises(SystemExit) as exc:
        gi.run_fix("ignored.yaml", 5, "change the hat", source="")

    assert exc.value.code == 1
    assert inputs == []


def test_warning_ignores_non_images_and_dangling_links(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    gi = generate_illustrations
    base = tmp_path / "slide-05.jpg"
    base.write_bytes(b"approved")
    os.utime(base, (1_000, 1_000))
    (tmp_path / "slide-05-v2.json").write_text("{}")
    (tmp_path / "slide-05-v3.jpg").symlink_to(tmp_path / "gone.jpg")
    inputs = []
    _stub_edit(gi, monkeypatch, tmp_path, inputs)

    gi.run_fix("ignored.yaml", 5, "change the hat")

    assert inputs == [str(base)]
    assert "WARNING" not in capsys.readouterr().err


def test_main_rejects_empty_from_without_edit_or_fix(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    monkeypatch.setattr(gi.sys, "argv", ["generate", str(outline), "all", "--from", ""])

    with pytest.raises(SystemExit) as exc:
        gi.main()

    assert exc.value.code == 2


def test_from_experiment_in_versioned_parent_dir_is_never_overwritten(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    # A "-v1" parent directory and a "-vintage" file are not slide versions.
    gi = generate_illustrations
    output_dir = tmp_path / "talk-v1" / "illustrations"
    output_dir.mkdir(parents=True)
    base = output_dir / "slide-05.jpg"
    base.write_bytes(b"approved")
    os.utime(base, (1_000, 1_000))
    experiment = output_dir / "slide-05-v2.png"
    experiment.write_bytes(b"experiment")
    os.utime(experiment, (500, 500))
    vintage = output_dir / "slide-05-vintage.jpg"
    vintage.write_bytes(b"not a version")
    os.utime(vintage, (2_000, 2_000))
    inputs = []
    _stub_edit(gi, monkeypatch, output_dir, inputs)

    gi.run_fix("ignored.yaml", 5, "change the hat", source=str(experiment))
    gi.run_fix("ignored.yaml", 5, "change the hat")

    assert inputs == [str(experiment), str(base)]
    assert experiment.read_bytes() == b"experiment"
    assert (output_dir / "slide-05-v3.png").read_bytes() == b"edited"
    assert (output_dir / "slide-05-v4.png").read_bytes() == b"edited"
    warning = capsys.readouterr().err
    assert "slide-05-v3.png newer" in warning
    assert "vintage" not in warning


@pytest.mark.parametrize(
    "arguments",
    [
        ["--fix", "5", "hat", "--build", "5"],
        ["--edit", "5", "hat", "--fix", "5", "hat"],
        ["--fix", "5", "hat", "--compare", "5"],
        ["--fix", "5", "hat", "--compare", "0"],
        ["--edit", "5", "hat", "--check-style-explore"],
    ],
)
def test_main_rejects_from_with_conflicting_actions(
    generate_illustrations, monkeypatch, tmp_path, arguments
):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    called = []
    for mode in ("run_fix", "run_edit", "run_build", "run_compare"):
        monkeypatch.setattr(gi, mode, lambda *a, **kw: called.append(a))
    monkeypatch.setattr(
        gi.sys, "argv", ["generate", str(outline), *arguments, "--from", "x.jpg"]
    )

    with pytest.raises(SystemExit) as exc:
        gi.main()

    assert exc.value.code == 2
    assert called == []


@pytest.mark.parametrize("selection", ["0,1,3", "1,8", "1,4", "0,3"])
def test_selected_build_steps(generate_illustrations, monkeypatch, tmp_path, selection):
    gi = generate_illustrations
    steps = [
        {"step": k, "is_full": k == 4, "description": f"Erase {k}. Keep title."}
        for k in range(5)
    ]
    calls = []
    _stub_build_deps(gi, monkeypatch, tmp_path, _single_build_slide(steps), calls)
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    builds = tmp_path / "builds"
    builds.mkdir()
    full = builds / "slide-60-build-04.gif"
    middle = builds / "slide-60-build-02.webp"
    full.write_bytes(b"approved full")
    middle.write_bytes(b"approved middle")
    monkeypatch.setattr(
        gi.sys, "argv", ["gen", str(outline), "--build", "60", "--steps", selection]
    )
    if selection != "0,1,3":
        message = "restore frame 1" if selection == "0,3" else "choose only non-final"
        with pytest.raises(SystemExit, match=message):
            gi.main()
        assert not calls
        assert set(builds.iterdir()) == {full, middle}
    else:
        gi.main()
        staged_middle = Path(calls[2][0])
        assert staged_middle.name == "slide-60-build-01.png"
        assert not staged_middle.exists()
        assert [(Path(call[0]), call[1]) for call in calls] == [
            (full, "Erase 3. Keep title."),
            (middle, "Erase 1. Keep title."),
            (staged_middle, "Erase 0. Keep title."),
        ]
        assert (builds / "slide-60-build-00.png").read_bytes() == b"x"
    assert full.read_bytes() == b"approved full"
    assert middle.read_bytes() == b"approved middle"


@pytest.mark.parametrize("extension", [".png", ".webp"])
def test_selected_build_refuses_occupied_index_before_rendering(
    generate_illustrations, monkeypatch, tmp_path, extension
):
    gi = generate_illustrations
    steps = [
        {"step": k, "is_full": k == 2, "description": f"Erase {k}. Keep title."}
        for k in range(3)
    ]
    calls = []
    _stub_build_deps(gi, monkeypatch, tmp_path, _single_build_slide(steps), calls)
    builds = tmp_path / "builds"
    builds.mkdir()
    occupied = builds / f"slide-60-build-00{extension}"
    full = builds / "slide-60-build-02.png"
    occupied.write_bytes(b"approved")
    full.write_bytes(b"full")

    with pytest.raises(
        SystemExit, match=r"Move the frames aside or use --shift-frames"
    ):
        gi.run_build("outline.yaml", "60", selected_steps={0, 1})

    assert calls == []
    assert set(builds.iterdir()) == {occupied, full}
    assert occupied.read_bytes() == b"approved"


def test_selected_build_preflights_mask_before_unmasked_render(
    generate_illustrations, tmp_path, monkeypatch, capsys
):
    import image_cli

    gi = generate_illustrations
    steps = [
        {"step": k, "is_full": k == 2, "description": f"Erase {k}. Keep title."}
        for k in range(3)
    ]
    steps[0]["erase_region"] = [0, 0, 1, 1]
    outline = _single_build_slide(steps)
    outline["model"] = "gpt-image-2.5-flare"
    monkeypatch.setattr(
        gi,
        "_load_context",
        lambda p, *, lane_options: (
            gi.ImageKeys(options=lane_options),
            outline,
            str(tmp_path),
        ),
    )
    monkeypatch.setattr(gi, "enforce_render_gate", lambda p: None)
    monkeypatch.setattr(gi.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        image_cli,
        "probe_codex",
        lambda: image_cli.CliProbe(
            "ready", "/fixture/codex", "0.153.2", auth_mode="chatgpt"
        ),
    )
    calls = []

    def render(lane, prompt, source):
        calls.append(source)
        return gi.ImageRender(b"edited", "image/png", lane)

    monkeypatch.setattr(gi, "render_cli", render)
    builds = tmp_path / "builds"
    builds.mkdir()
    full = builds / "slide-60-build-02.png"
    full.write_bytes(b"full")

    with pytest.raises(SystemExit) as exc:
        gi.run_build(
            "outline.yaml",
            "60",
            selected_steps={0, 1},
            lane_options=gi.ImageProviderOptions("cli", True),
        )

    assert exc.value.code == 1
    assert "cli_mask_not_supported" in capsys.readouterr().err
    assert calls == []
    assert set(builds.iterdir()) == {full}


def test_existing_shift_lock_refuses_before_preflight(generate_illustrations, tmp_path):
    lock = tmp_path / ".slide-60-shift.lock"
    lock.touch()
    with pytest.raises(
        SystemExit,
        match=r"\.slide-60-shift\.lock.*only if no shift or build is running",
    ):
        generate_illustrations.shift_frames(tmp_path, 60, 0, 1)
    assert set(tmp_path.iterdir()) == {lock}


@pytest.fixture
def build_lock_setup(generate_illustrations, monkeypatch, tmp_path):
    steps = [
        {"step": k, "is_full": k == 2, "description": f"Erase {k}. Keep title."}
        for k in range(3)
    ]
    calls = []
    _stub_build_deps(
        generate_illustrations, monkeypatch, tmp_path, _single_build_slide(steps), calls
    )
    builds = tmp_path / "builds"
    builds.mkdir()
    (builds / "slide-60-build-00.png").write_bytes(b"opening")
    (builds / "slide-60-build-02.png").write_bytes(b"full")
    return builds, calls


@pytest.mark.parametrize("selected_steps", [None, {1}])
def test_build_refuses_existing_slide_lock(
    generate_illustrations, build_lock_setup, monkeypatch, selected_steps
):
    gi = generate_illustrations
    builds, calls = build_lock_setup
    lock = builds / ".slide-60-shift.lock"
    lock.touch()
    files = set(builds.iterdir())

    def unexpected_preflight(*args):
        pytest.fail("Frame preflight must wait until the build acquires the lock")

    monkeypatch.setattr(gi, "build_frames", unexpected_preflight)
    with pytest.raises(
        SystemExit,
        match=r"\.slide-60-shift\.lock.*only if no shift or build is running",
    ):
        gi.run_build("outline.yaml", "60", selected_steps=selected_steps)

    assert not calls
    assert set(builds.iterdir()) == files


@pytest.mark.parametrize("selected_steps", [None, {1}])
@pytest.mark.parametrize("render_succeeds", [True, False])
def test_build_blocks_shift_and_releases_slide_lock(
    generate_illustrations,
    build_lock_setup,
    monkeypatch,
    selected_steps,
    render_succeeds,
):
    gi = generate_illustrations
    builds, _ = build_lock_setup
    lock = builds / ".slide-60-shift.lock"
    rendered = builds / "slide-60-build-01.png"

    def render(*args, **kwargs):
        with pytest.raises(
            SystemExit,
            match=r"\.slide-60-shift\.lock.*only if no shift or build is running",
        ):
            gi.shift_frames(builds, 60, 0, 1)
        return (b"rendered", "image/png") if render_succeeds else (None, "edit failed")

    monkeypatch.setattr(gi, "edit_image", render)
    if render_succeeds:
        gi.run_build("outline.yaml", "60", selected_steps=selected_steps)
        assert rendered.read_bytes() == b"rendered"
    else:
        with pytest.raises(SystemExit) as error:
            gi.run_build("outline.yaml", "60", selected_steps=selected_steps)
        assert error.value.code == 1
        assert not rendered.exists()

    assert not lock.exists()


def test_shift_approved_frames(
    generate_illustrations, build_expansion_manifest, tmp_path, monkeypatch, capsys
):
    gi = generate_illustrations
    outline = _write_gate_outline(tmp_path, model="gemini-3-pro-image")
    builds = tmp_path / "illustrations" / "builds"
    builds.mkdir(parents=True)
    a, b = [builds / f"slide-60-build-{k:02}.png" for k in range(2)]
    second = b.with_suffix(".gif")
    c = builds / "slide-60-build-02.gif"

    def shift(first, direction):
        monkeypatch.setattr(
            gi.sys,
            "argv",
            ["gen", str(outline), "--shift-frames", "60", str(first), direction],
        )
        gi.main()

    with pytest.raises(SystemExit, match="No frames"):
        shift(0, "up")
    manifest = tmp_path / "style-explore" / "rendered.json"
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_text('{"outline_dir": "approved-talk"}', encoding="utf-8")
    a.write_bytes(b"first")
    second.write_bytes(b"second")
    with pytest.raises(SystemExit, match="Clear space"):
        shift(1, "down")

    # At the first publication both originals must already be staged. Fail
    # midway through publication to verify the approved files are recoverable.
    def unsupported_link(*args):
        pytest.fail("Frame shifts must work without hard links")

    monkeypatch.setattr(os, "link", unsupported_link)
    rename = Path.rename
    publications = []

    def interrupted_rename(source, target):
        if target in (b, c):
            if not publications:
                assert not a.exists() and not second.exists()
            publications.append(target)
            if len(publications) == 2:
                raise OSError("interrupted publication")
        return rename(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupted_rename)
        with pytest.raises(OSError, match="interrupted publication"):
            shift(0, "up")
    assert (a.read_bytes(), second.read_bytes()) == (b"first", b"second")
    assert set(builds.iterdir()) == {a, second}
    assert capsys.readouterr().out == ""
    shift(0, "up")
    assert json.loads(capsys.readouterr().out) == {a.name: b.name, second.name: c.name}
    assert not a.exists()
    assert (b.read_bytes(), c.read_bytes()) == (b"first", b"second")
    assert build_expansion_manifest.frames_for(builds, 60) == {1: b, 2: c}
    assert manifest.read_text(encoding="utf-8") == '{"outline_dir": "approved-talk"}'
    shift(1, "down")
    assert (a.read_bytes(), second.read_bytes()) == (b"first", b"second")
    assert set(builds.iterdir()) == {a, second}


def test_walk_frames_and_selective_repair(
    generate_illustrations, monkeypatch, tmp_path
):
    from PIL import Image

    gi = generate_illustrations
    variants = [
        {
            "id": "left",
            "erase_region": [0.03, 0.1, 0.29, 0.9],
            "erase": "Erase left. Keep room.",
        },
        {
            "id": "right",
            "erase_region": [0.64, 0.1, 0.96, 0.9],
            "erase": "Erase right. Keep room.",
        },
    ]
    slide = copy.deepcopy(_FIXTURE_DATA["slides"][1])
    slide.update(
        master={"variants": variants},
        builds=[
            {"step": 0, "desc": "Start", "erase": "Erase console. Keep room."},
            {"step": 1, "desc": "Room", "frame": "empty"},
            {"step": 2, "desc": "Before walk", "erase": "Erase console. Keep left."},
            {"step": 3, "desc": "Walk", "frame": "left"},
            {"step": 4, "desc": "Finish", "frame": "right"},
        ],
    )
    path = _write_outline(tmp_path, slides=[slide], model="gemini-3-pro-image")
    num = slide["n"]
    out = tmp_path / "illustrations"
    out.mkdir()
    base = out / f"slide-{num:02d}.png"
    Image.new("RGB", (19, 13), "red").save(base)
    blank = io.BytesIO()
    Image.new("RGB", (19, 13), "blue").save(blank, format="PNG")
    calls = []

    def edit(prior, desc, *args, erase_region, **kwargs):
        calls.append((Path(prior).read_bytes(), desc))
        if erase_region:
            return gi.composite_region(prior, blank.getvalue(), erase_region)
        return Path(prior).read_bytes(), "image/png"

    monkeypatch.setattr(gi, "edit_image", edit)
    monkeypatch.setattr(gi, "enforce_render_gate", lambda path: None)
    monkeypatch.setattr(gi.time, "sleep", lambda seconds: None)
    gi.run_build(path, str(num))
    frames = gi.build_frames(out / "builds", num)
    assert set(frames) == set(range(5))
    assert [desc for _, desc in calls] == [v["erase"] for v in variants] + [
        "Erase console. Keep left.",
        "Erase console. Keep room.",
    ]
    assert calls[0][0] == base.read_bytes()
    left_erased, _ = gi.composite_region(
        base, blank.getvalue(), variants[0]["erase_region"]
    )
    right_erased, _ = gi.composite_region(
        base, blank.getvalue(), variants[1]["erase_region"]
    )
    assert calls[1][0] == left_erased
    assert frames[4].read_bytes() == left_erased
    assert calls[2][0] == frames[3].read_bytes() == right_erased
    assert calls[3][0] == frames[1].read_bytes()
    assert (
        frames[1].read_bytes()
        == gi.composite_region(
            frames[4], blank.getvalue(), variants[1]["erase_region"]
        )[0]
    )

    frames[4].unlink()
    gi.run_build(path, str(num), selected_steps={4})
    assert frames[4].read_bytes() == left_erased
    with pytest.raises(SystemExit, match="already exist"):
        gi.run_build(path, str(num), selected_steps={4})
    assert len(calls) == 4

    old_final = frames[4].with_suffix(".jpg")
    frames[4].rename(old_final)
    with pytest.raises(SystemExit, match=f"Move .*{old_final.name} aside"):
        gi.run_build(path, str(num))
    assert old_final.read_bytes() == left_erased
    assert not frames[4].exists()
    assert len(calls) == 4


def test_walk_build_uses_one_master_snapshot_and_replaces_cache(
    generate_illustrations, monkeypatch, tmp_path, capsys
):
    from PIL import Image

    gi = generate_illustrations
    variant = {
        "id": "left",
        "erase_region": [0, 0, 0.5, 1],
        "erase": "Erase left. Keep room.",
    }
    slide = copy.deepcopy(_FIXTURE_DATA["slides"][1])
    slide.update(
        master={"variants": [variant]},
        builds=[{"step": 0, "desc": "Visit left", "frame": "left"}],
    )
    path = _write_outline(tmp_path, slides=[slide], model="gemini-3-pro-image")
    num = slide["n"]
    out = tmp_path / "illustrations"
    builds = out / "builds"
    builds.mkdir(parents=True)
    base = out / f"slide-{num:02d}.png"
    Image.new("RGB", (8, 6), "red").save(base)
    blank = io.BytesIO()
    Image.new("RGB", (8, 6), "white").save(blank, format="PNG")
    old_plate = builds / f".slide-{num:02d}-empty-{'a' * 64}.png"
    old_plate.write_bytes(b"legacy plate")
    plate = builds / f".slide-{num:02d}-empty.png"
    sidecar = plate.with_suffix(".json")
    frame = builds / f"slide-{num:02d}-build-00.png"
    calls = []

    def edit(prior, desc, *args, erase_region, **kwargs):
        if not calls:
            Image.new("RGB", (8, 6), "blue").save(base)
        calls.append(desc)
        return gi.composite_region(prior, blank.getvalue(), erase_region)

    monkeypatch.setattr(gi, "edit_image", edit)
    monkeypatch.setattr(gi, "enforce_render_gate", lambda path: None)
    monkeypatch.setattr(gi.time, "sleep", lambda seconds: None)
    gi.run_build(path, str(num))
    with Image.open(frame) as image:
        assert image.getpixel((0, 0)) == (255, 0, 0)
        assert image.getpixel((7, 0)) == (255, 0, 0)
    assert set(builds.iterdir()) == {plate, sidecar, frame}

    frame.unlink()
    with pytest.raises(SystemExit, match="render the full build"):
        gi.run_build(path, str(num), selected_steps={0})
    gi.run_build(path, str(num))
    with Image.open(frame) as image:
        assert image.getpixel((7, 0)) == (0, 0, 255)
    assert set(builds.iterdir()) == {plate, sidecar, frame}
    metadata = json.loads(sidecar.read_text())
    assert metadata["schema_version"] == 1
    assert metadata["plate"] == plate.name
    metadata["schema_version"] = 2
    sidecar.write_text(json.dumps(metadata))
    frame.unlink()
    with pytest.raises(SystemExit, match="render the full build"):
        gi.run_build(path, str(num), selected_steps={0})
    assert len(calls) == 2

    variant["erase"] = "Erase the left station."
    path = _write_outline(tmp_path, slides=[slide], model="gemini-3-pro-image")
    with pytest.raises(SystemExit, match="1"):
        gi.run_build(path, str(num))
    assert "station left: Erase the left station." in capsys.readouterr().err
    assert len(calls) == 2


@pytest.mark.parametrize(
    "change,match",
    [
        ({"id": "left"}, "unique"),
        ({"id": "empty"}, "reserved"),
        ({"erase_region": [0.1, 0, 0.8, 1]}, "overlap"),
        ({"erase_region": [0.5, 0, 1.1, 1]}, "normalized"),
    ],
)
def test_master_rejects_invalid_stations(generate_illustrations, change, match):
    station = {
        "id": "left",
        "erase": "Erase left. Keep room.",
        "erase_region": [0, 0, 0.3, 1],
    }
    other = {**station, "id": "right", "erase_region": [0.6, 0, 1, 1], **change}
    with pytest.raises(ValueError, match=match):
        generate_illustrations.outline_schema.BuildMaster.model_validate(
            {"variants": [station, other]}
        )


def test_legacy_build_bytes_survive_restamp(
    generate_illustrations, monkeypatch, tmp_path
):
    gi = generate_illustrations
    data = copy.deepcopy(_FIXTURE_DATA)
    path = tmp_path / "outline.yaml"
    data["schema_version"] = 6
    for step in data["slides"][1]["builds"][:-1]:
        step["erase"] = f"Erase terminal {step['step']}. Keep the room."
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    output = tmp_path / "illustrations"
    output.mkdir()
    (output / "slide-02.jpg").write_bytes(b"legacy base")

    monkeypatch.setattr(gi, "enforce_render_gate", lambda path: None)
    monkeypatch.setattr(gi.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        gi,
        "edit_image",
        lambda path, desc, *args, **kwargs: (
            Path(path).read_bytes() + desc.encode(),
            "image/png",
        ),
    )

    def render():
        gi.run_build(path, "2")
        frames = gi.build_frames(output / "builds", 2)
        result = {frame.name: frame.read_bytes() for frame in frames.values()}
        for frame in frames.values():
            frame.unlink()
        return result

    before = render()
    assert before["slide-02-build-03.jpg"] == b"legacy base"
    assert len(before) == 4
    assert gi.outline_schema.migrate_outline(path)["to"] == 7
    assert render() == before


@pytest.mark.parametrize("walk", [False, True], ids=["ordinary", "walk-around"])
def test_late_extension_conflict_preserves_whole_slide(
    generate_illustrations, monkeypatch, tmp_path, walk
):
    from PIL import Image

    gi = generate_illustrations
    slide = copy.deepcopy(_FIXTURE_DATA["slides"][1])
    slide["builds"] = [
        {"step": 0, "desc": "Start", "erase": "Erase console. Keep walls."},
        {"step": 1, "desc": "Middle", "erase": "Erase sign. Keep walls."},
        {"step": 2, "desc": "End"},
    ]
    if walk:
        slide["master"] = {
            "variants": [
                {
                    "id": "left",
                    "erase_region": [0, 0, 0.5, 1],
                    "erase": "Erase left. Keep walls.",
                }
            ]
        }
        slide["builds"][2]["frame"] = "left"
    path = _write_outline(tmp_path, slides=[slide], model="gemini-3-pro-image")
    builds = tmp_path / "illustrations" / "builds"
    builds.mkdir(parents=True)
    base = builds.parent / "slide-02.png"
    Image.new("RGB", (8, 6), "red").save(base)
    originals = {f"slide-02-build-{i:02d}.png": bytes([i]) for i in range(3)}
    if walk:
        originals.update(
            {
                ".slide-02-empty.png": b"old plate",
                ".slide-02-empty.json": b"old metadata",
            }
        )
    for name, content in originals.items():
        (builds / name).write_bytes(content)
    monkeypatch.setattr(gi, "enforce_render_gate", lambda path: None)
    monkeypatch.setattr(gi.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        gi,
        "edit_image",
        lambda prior, desc, *args, **kw: (
            base.read_bytes(),
            "image/jpeg" if desc.startswith("Erase console") else "image/png",
        ),
    )
    with pytest.raises(SystemExit, match="slide-02-build-00.jpg"):
        gi.run_build(path, "2")
    assert {p.name: p.read_bytes() for p in builds.iterdir()} == originals


def test_illustration_rules_describe_build_authoring_contract():
    rules = (
        Path(__file__).resolve().parents[1]
        / "skills/illustrations/references/illustration-rules.md"
    ).read_text()
    assert "each build step's description" not in rules.lower()
    assert "slide-NN-build-MM.<ext>" in rules
    assert "walk-around" in rules.lower()
    assert "named" in rules.lower() and "`frame`" in rules
