"""Tests for backgrounds-manifest-to-spec.py — manifest JSON to ApplyBackgrounds spec."""

import json
import subprocess
import sys

import pytest


def test_spec_sorted_by_slide_number(backgrounds_manifest_to_spec):
    manifest = {"backgrounds": {"10": "/a/slide-10.jpg", "2": "/a/slide-02.jpg"}}
    spec = backgrounds_manifest_to_spec.manifest_to_spec(manifest)
    # Numeric (not lexical) sort: 2 before 10.
    assert spec == "layout_graphics=show;2=/a/slide-02.jpg;10=/a/slide-10.jpg"


def test_unversioned_manifest_preserves_layout_graphics(backgrounds_manifest_to_spec):
    manifest = {"backgrounds": {"3": "/img/slide-03.png"}}
    assert (
        backgrounds_manifest_to_spec.manifest_to_spec(manifest)
        == "layout_graphics=show;3=/img/slide-03.png"
    )


def test_empty_manifest_raises(backgrounds_manifest_to_spec):
    with pytest.raises(ValueError):
        backgrounds_manifest_to_spec.manifest_to_spec({"backgrounds": {}})
    with pytest.raises(ValueError):
        backgrounds_manifest_to_spec.manifest_to_spec({})


def test_reserved_delimiter_in_path_raises(backgrounds_manifest_to_spec):
    # A ';' or '=' in a path would corrupt the spec the VBA macro parses.
    with pytest.raises(ValueError):
        backgrounds_manifest_to_spec.manifest_to_spec(
            {"backgrounds": {"1": "/a/b;c.jpg"}}
        )
    with pytest.raises(ValueError):
        backgrounds_manifest_to_spec.manifest_to_spec(
            {"backgrounds": {"1": "/a/b=c.jpg"}}
        )


def test_layout_graphics_is_a_leading_token(backgrounds_manifest_to_spec):
    manifest = {
        "schema_version": 1,
        "layout_graphics": "show",
        "backgrounds": {"2": "/a/slide-02.jpg"},
    }
    assert (
        backgrounds_manifest_to_spec.manifest_to_spec(manifest)
        == "layout_graphics=show;2=/a/slide-02.jpg"
    )


@pytest.mark.parametrize("version_fields", [{}, {"schema_version": 1}])
def test_layout_graphics_hide_is_carried(backgrounds_manifest_to_spec, version_fields):
    manifest = {
        **version_fields,
        "layout_graphics": "hide",
        "backgrounds": {"1": "/a/slide-01.jpg"},
    }
    assert (
        backgrounds_manifest_to_spec.manifest_to_spec(manifest)
        == "layout_graphics=hide;1=/a/slide-01.jpg"
    )


@pytest.mark.parametrize("invalid", ["texture", None])
def test_layout_graphics_rejects_anything_else(backgrounds_manifest_to_spec, invalid):
    with pytest.raises(ValueError, match="layout_graphics"):
        backgrounds_manifest_to_spec.manifest_to_spec(
            {
                "schema_version": 1,
                "layout_graphics": invalid,
                "backgrounds": {"1": "/a/slide-01.jpg"},
            }
        )


def test_version_one_requires_explicit_layout_graphics(backgrounds_manifest_to_spec):
    with pytest.raises(ValueError, match="layout_graphics"):
        backgrounds_manifest_to_spec.manifest_to_spec(
            {"schema_version": 1, "backgrounds": {"1": "/a/slide-01.jpg"}}
        )


@pytest.mark.parametrize("version", [2, None, True, 1.0])
def test_unsupported_version_exits_with_regeneration_instructions(
    backgrounds_manifest_to_spec, tmp_path, version
):
    manifest = {
        "schema_version": version,
        "layout_graphics": "hide",
        "backgrounds": {"1": "/a/slide-01.jpg"},
    }
    path = tmp_path / "backgrounds.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, backgrounds_manifest_to_spec.__file__, path],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert not result.stdout
    assert "unsupported backgrounds manifest schema_version" in result.stderr
    assert "Regenerate it with apply-illustrations-to-deck.py --backgrounds-out" in (
        result.stderr
    )


def test_malformed_input_raises_valueerror_not_traceback(backgrounds_manifest_to_spec):
    m2s = backgrounds_manifest_to_spec.manifest_to_spec
    # Non-object manifest, non-object backgrounds, non-int key, non-string path
    # all surface as ValueError (actionable), never an unhandled TypeError/etc.
    for bad in (
        [1, 2, 3],  # manifest not a dict
        {"backgrounds": ["/a/slide-01.jpg"]},  # backgrounds not a dict
        {"backgrounds": {"one": "/a/slide-01.jpg"}},  # key not an integer
        {"backgrounds": {"1": 12345}},  # path not a string
    ):
        with pytest.raises(ValueError):
            m2s(bad)
