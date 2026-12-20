"""A stamped poster footer is pixel-identical across slides (#474)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageChops

from conftest import SCRIPTS_ILL, _import_script

FOOTER = "@jbaruch    @gamussa    #wearedevs    #RoboCoders    speaking.jbaru.ch"
STYLE = {
    "font_path": None,
    "font_index": 0,
    "target_width_pct": 82.0,
    "baseline_from_bottom_pct": 3.8,
    "color": "#F2EFE6",
}


@pytest.fixture
def stamp():
    return _import_script(str(Path(SCRIPTS_ILL) / "footer_stamp.py"), "footer_stamp")


def _scene(color, size=(1536, 864)):
    return Image.new("RGB", size, color)


def _glyphs(stamp, image):
    inked = stamp.footer_mask(image.size, FOOTER, STYLE).point(
        lambda value: 255 if value == 255 else 0
    )
    return ImageChops.multiply(image.convert("L"), inked)


def test_the_footer_is_pixel_identical_over_any_scene(stamp):
    """A regenerated slide is a new scene; its footer must not change."""
    first = stamp.stamp_footer(_scene((20, 30, 40)), FOOTER, STYLE)
    regenerated = stamp.stamp_footer(_scene((150, 60, 10)), FOOTER, STYLE)
    assert (
        ImageChops.difference(
            _glyphs(stamp, first), _glyphs(stamp, regenerated)
        ).getbbox()
        is None
    )


def test_the_footer_spans_the_target_width_at_the_target_baseline(stamp):
    width, height = 1536, 864
    box = stamp.footer_mask((width, height), FOOTER, STYLE).getbbox()
    assert box is not None
    left, top, right, bottom = box
    assert abs((right - left) / width * 100 - STYLE["target_width_pct"]) < 2
    assert abs((left + right) / 2 - width / 2) <= 2
    baseline = height * (1 - STYLE["baseline_from_bottom_pct"] / 100)
    assert top < baseline <= bottom


def test_verification_accepts_the_stamp_and_refuses_anything_else(stamp, tmp_path):
    stamped = stamp.stamp_footer(_scene((20, 30, 40)), FOOTER, STYLE)
    assert stamp.verify_footer(stamped, FOOTER, STYLE)[0] is True
    assert stamp.verify_footer(_scene((20, 30, 40)), FOOTER, STYLE)[0] is False
    assert stamp.verify_footer(stamped, FOOTER + " extra", STYLE)[0] is False
    written = stamp.stamp_footer_file(
        _save(_scene((20, 30, 40)), tmp_path / "slide-03.jpg"),
        tmp_path / "footer-stamped",
        FOOTER,
        STYLE,
    )
    assert written == tmp_path / "footer-stamped" / "slide-03.png"
    with Image.open(written) as reread:
        assert reread.format == "PNG"
        assert stamp.verify_footer(reread, FOOTER, STYLE) == (True, 1.0)


def _save(image, path):
    image.save(path, quality=95)
    return path


def _busy_scene(seed_color, size=(1536, 864)):
    """A dark but detailed strip under the footer, the case JPEG re-encoding smears."""
    image = _scene(seed_color, size)
    pixels = image.load()
    assert pixels is not None
    for x in range(size[0]):
        for y in range(size[1] - 120, size[1]):
            pixels[x, y] = ((x * 7) % 128, (y * 11) % 128, ((x + y) * 5) % 128)
    return image


def test_written_footers_are_pixel_identical_across_scenes(stamp, tmp_path):
    """Write, reopen, compare: the footer never depends on the scene behind it."""
    out = tmp_path / "footer-stamped"
    first = stamp.stamp_footer_file(
        _save(_busy_scene((20, 30, 40)), tmp_path / "slide-03.jpg"), out, FOOTER, STYLE
    )
    second = stamp.stamp_footer_file(
        _save(_busy_scene((200, 90, 10)), tmp_path / "slide-04.jpg"),
        out,
        FOOTER,
        STYLE,
    )
    inked = stamp.footer_mask((1536, 864), FOOTER, STYLE)
    # Every glyph pixel is compared: the mask has no partial coverage to skip.
    levels = inked.histogram()
    assert sum(levels[1:255]) == 0 and levels[255] > 0
    black = Image.new("RGB", (1536, 864), (0, 0, 0))
    with Image.open(first) as a, Image.open(second) as b:
        glyphs_a = Image.composite(a.convert("RGB"), black, inked)
        glyphs_b = Image.composite(b.convert("RGB"), black, inked)
    assert ImageChops.difference(glyphs_a, glyphs_b).getbbox() is None
    assert glyphs_a.getbbox() is not None


@pytest.mark.parametrize(
    "text,style,detail",
    [
        ("   ", STYLE, "footer text is empty"),
        (FOOTER, {**STYLE, "extra": 1}, "must carry exactly"),
        (FOOTER, {**STYLE, "color": "white"}, "#RRGGBB"),
        (
            FOOTER,
            {**STYLE, "font_path": "/nowhere/font.ttf"},
            "cannot load footer font",
        ),
        ("x" * 4000, STYLE, "too long to fit"),
    ],
    ids=["empty", "closed-style", "color", "font", "too-long"],
)
def test_an_unusable_footer_is_refused_with_a_fix(stamp, text, style, detail):
    with pytest.raises(stamp.FooterStampError, match=detail):
        stamp.stamp_footer(_scene((0, 0, 0)), text, style)


def test_the_reserved_strip_covers_the_footer(stamp):
    strip = stamp.reserved_strip_pct(FOOTER, STYLE)
    box = stamp.footer_mask(stamp.REFERENCE_FRAME, FOOTER, STYLE).getbbox()
    height = stamp.REFERENCE_FRAME[1]
    assert strip > (height - box[1]) / height * 100
    assert strip < 25


def test_an_image_of_the_footer_colour_is_not_a_footer(stamp):
    """Every expected glyph pixel matches, but nothing is legible."""
    blank = _scene((0xF2, 0xEF, 0xE6))
    assert stamp.verify_footer(blank, FOOTER, STYLE)[0] is False


def test_a_strip_that_would_hide_the_footer_is_refused(stamp, tmp_path):
    light = _save(_scene((235, 232, 225)), tmp_path / "slide-05.jpg")
    with pytest.raises(stamp.FooterStampError, match="would be invisible"):
        stamp.stamp_footer_file(light, tmp_path / "footer-stamped", FOOTER, STYLE)
    assert not (tmp_path / "footer-stamped" / "slide-05.png").exists()


@pytest.mark.parametrize(
    "box_color,scene_color,expected_ink",
    [
        ((235, 232, 225), (20, 30, 40), "#1A1A1A"),
        ((20, 30, 40), (235, 232, 225), "#F2EFE6"),
    ],
)
def test_auto_ink_samples_the_footer_box_and_keeps_the_glyph_geometry(
    stamp, tmp_path, box_color, scene_color, expected_ink
):
    image = _scene(scene_color)
    mask = stamp.footer_mask(image.size, FOOTER, STYLE)
    image.paste(box_color, mask.getbbox())
    raw = _save(image, tmp_path / "slide.png")
    auto = {**STYLE, "color": "auto"}

    written, ink = stamp.stamp_footer_file_with_ink(
        raw, tmp_path / "auto", FOOTER, auto
    )

    assert ink == expected_ink
    expected = image.copy()
    expected.paste(tuple(bytes.fromhex(expected_ink[1:])), mask=mask)
    with Image.open(written) as actual:
        assert actual.tobytes() == expected.tobytes()
        assert stamp.verify_footer(actual, FOOTER, auto) == (True, 1.0)
    assert stamp.stamp_footer(image, FOOTER, auto).tobytes() == expected.tobytes()


def test_auto_ink_averages_pixel_luminance_on_a_bimodal_background(stamp, tmp_path):
    image = _scene((0, 0, 0))
    auto = {**STYLE, "color": "auto"}
    box = stamp.footer_mask(image.size, FOOTER, auto).getbbox()
    assert box is not None
    left, top, right, bottom = box
    white_width = round((right - left) * 0.35)
    image.paste("white", (left, top, left + white_width, bottom))
    raw = _save(image, tmp_path / "slide.png")

    written, ink = stamp.stamp_footer_file_with_ink(
        raw, tmp_path / "auto", FOOTER, auto
    )

    assert ink == "#1A1A1A"
    assert stamp.footer_contrast(image, FOOTER, auto) == pytest.approx(6.63, abs=0.01)
    with Image.open(written) as actual:
        assert stamp.verify_footer(actual, FOOTER, auto) == (True, 1.0)


def test_auto_ink_prefers_the_light_entry_on_an_exact_tie(stamp, tmp_path):
    raw = _save(_scene((20, 30, 40)), tmp_path / "slide.png")
    auto = {**STYLE, "color": "auto", "light_color": "#FFFFFF", "dark_color": "#ffffff"}
    _, ink = stamp.stamp_footer_file_with_ink(raw, tmp_path / "auto", FOOTER, auto)
    assert ink == "#FFFFFF"


def test_auto_ink_samples_background_pixels_that_the_glyphs_will_cover(stamp, tmp_path):
    image = _scene((110, 110, 110))
    mask = stamp.footer_mask(image.size, FOOTER, STYLE)
    # The exposed gray favors light ink, while the whole box favors dark.
    image.paste("white", mask=mask)
    raw = _save(image, tmp_path / "slide.png")

    _, ink = stamp.stamp_footer_file_with_ink(
        raw, tmp_path / "auto", FOOTER, {**STYLE, "color": "auto"}
    )

    assert ink == "#1A1A1A"


def test_fixed_ink_ignores_palette_overrides_byte_for_byte(stamp, tmp_path):
    raw = _save(_scene((20, 30, 40)), tmp_path / "slide.png")
    fixed = {**STYLE, "color": "#abcDEF"}
    legacy = stamp.stamp_footer_file(raw, tmp_path / "legacy", FOOTER, fixed)
    with_palette = stamp.stamp_footer_file(
        raw,
        tmp_path / "palette",
        FOOTER,
        {**fixed, "light_color": "#FFFFFF", "dark_color": "#000000"},
    )
    assert with_palette.read_bytes() == legacy.read_bytes()


def test_auto_ink_failure_names_both_inks_and_writes_nothing(stamp, tmp_path):
    raw = _save(_scene((128, 128, 128)), tmp_path / "slide.png")
    auto = {**STYLE, "color": "auto", "light_color": "#999999", "dark_color": "#666666"}
    destination = tmp_path / "auto"

    with pytest.raises(stamp.FooterStampError, match="would be invisible") as exc:
        stamp.stamp_footer_file(raw, destination, FOOTER, auto)

    detail = str(exc.value)
    assert all(
        value in detail for value in ("#999999", "#666666", "slide.png", "regenerate")
    )
    assert not destination.exists()


def test_geometry_that_pushes_glyphs_off_the_frame_is_refused(stamp):
    """Descenders below a baseline at the very bottom edge would be clipped."""
    with pytest.raises(stamp.FooterStampError, match="outside the"):
        stamp.stamp_footer(
            _scene((0, 0, 0)),
            "gjpqy descenders",
            {**STYLE, "baseline_from_bottom_pct": 0.01},
        )


def test_a_short_footer_stops_at_the_height_cap(stamp):
    """Fitted to the width alone, "@jbaruch" would tower over the strip."""
    size = (1536, 864)
    box = stamp.footer_mask(size, "@jbaruch", STYLE).getbbox()
    assert box is not None
    assert box[3] - box[1] <= size[1] * stamp.MAX_HEIGHT_PCT / 100
    stamped = stamp.stamp_footer(_scene((20, 30, 40)), "@jbaruch", STYLE)
    assert stamp.verify_footer(stamped, "@jbaruch", STYLE) == (True, 1.0)


def test_an_unreadable_image_is_named_by_the_geometry_check(stamp, tmp_path):
    """Not an OSError the caller must translate: the refusal names the file."""
    from PIL import Image

    good = tmp_path / "slide-02.jpg"
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(good)
    broken = tmp_path / "slide-03.jpg"
    broken.write_bytes(b"not an image")

    with pytest.raises(stamp.FooterStampError) as exc:
        stamp.require_one_geometry([good, broken])

    assert "cannot read slide-03.jpg" in str(exc.value)
    assert "regenerate or replace it" in str(exc.value)
