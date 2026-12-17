"""Tests for apply-illustrations-to-deck.py — zone parsing, scrim, title repositioning.

The parsers read outline.yaml (the single source of truth); tests build minimal
partial outlines via _write_outline.
"""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pptx import Presentation
from pptx.util import Inches

from conftest import CURRENT_OUTLINE_SCHEMA_VERSION, make_deck, slide_title


FIXTURE = Path(__file__).parent / "fixtures" / "outline-example.yaml"
_TALK = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))["talk"]


def _fill_numbering(slides):
    """Pad 1..max(n) with plain slides: a built deck has one per outline slide."""
    present = {slide["n"] for slide in slides}
    filler = [
        {"n": k, "chapter": "c", "title": f"Filler {k}", "format": "FULL"}
        for k in range(1, max(present, default=0) + 1)
        if k not in present
    ]
    return sorted([*slides, *filler], key=lambda slide: slide["n"])


def _write_outline(
    tmp_path, slides, *, composition=None, embedded_footer=None, name="outline.yaml"
):
    """Write a minimal partial outline.yaml for the apply parsers.

    `slides` is a list of dicts; each needs at least `n` + `format`. chapter and
    title are filled in so the partial schema validates.
    """
    norm = _fill_numbering([{"chapter": "c", "title": "S", **s} for s in slides])
    data = {
        "schema_version": CURRENT_OUTLINE_SCHEMA_VERSION,
        "talk": copy.deepcopy(_TALK),
        "slides": norm,
    }
    if composition is not None or embedded_footer is not None:
        anchor = {"model": "imagen-4", "full": "F", "imgtxt": "I", "conventions": "C"}
        if composition is not None:
            anchor["composition"] = composition
        if embedded_footer is not None:
            anchor["embedded_footer"] = embedded_footer
        data["style_anchor"] = anchor
    p = tmp_path / name
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return p


ZONES_SLIDES = [
    {
        "n": 2,
        "format": "FULL",
        "image_prompt": "P",
        "safe_zone": {"zone": "upper_third", "surface": "painted sky"},
    },
    {
        "n": 5,
        "format": "FULL",
        "image_prompt": "P",
        "safe_zone": {"zone": "lower_third", "surface": "flat gradient"},
    },
    {
        "n": 8,
        "format": "FULL",
        "image_prompt": "P",
        "safe_zone": {"zone": "left_half", "surface": "studio backdrop"},
    },
]

NO_ZONES_SLIDES = [{"n": 1, "format": "FULL", "image_prompt": "A title slide"}]


def test_parse_zones(apply_illustrations, tmp_path):
    outline = _write_outline(tmp_path, ZONES_SLIDES)
    zones = apply_illustrations.parse_zones(outline)
    assert zones == {2: "upper_third", 5: "lower_third", 8: "left_half"}


def test_parse_zones_empty(apply_illustrations, tmp_path):
    outline = _write_outline(tmp_path, NO_ZONES_SLIDES)
    zones = apply_illustrations.parse_zones(outline)
    assert zones == {}


def test_parse_zones_all_types(apply_illustrations, tmp_path):
    outline = _write_outline(
        tmp_path,
        [
            {
                "n": 1,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": {"zone": "upper_third"},
            },
            {
                "n": 2,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": {"zone": "middle_third"},
            },
            {
                "n": 3,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": {"zone": "lower_third"},
            },
            {
                "n": 4,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": {"zone": "left_half"},
            },
            {
                "n": 5,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": {"zone": "right_half"},
            },
        ],
    )
    zones = apply_illustrations.parse_zones(outline)
    assert len(zones) == 5
    assert zones[1] == "upper_third"
    assert zones[2] == "middle_third"
    assert zones[3] == "lower_third"
    assert zones[4] == "left_half"
    assert zones[5] == "right_half"


def test_zone_layout_keys(apply_illustrations):
    """All five zones have layout entries."""
    for zone in [
        "upper_third",
        "middle_third",
        "lower_third",
        "left_half",
        "right_half",
    ]:
        assert zone in apply_illustrations.ZONE_LAYOUT
        layout = apply_illustrations.ZONE_LAYOUT[zone]
        assert "top_in" in layout
        assert "left_in" in layout
        assert "width_in" in layout
        assert "height_in" in layout


def test_scrim_shape_name_constant(apply_illustrations):
    """Scrim uses a named constant for detection."""
    assert apply_illustrations.SCRIM_SHAPE_NAME == "_title_scrim"


def test_ensure_scrim_adds_shape(apply_illustrations, tmp_path):
    """ensure_scrim adds a scrim rectangle to a slide."""
    prs = Presentation()
    blank = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank)
    # Add a textbox so the slide has text
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))

    result = apply_illustrations.ensure_scrim(slide, "upper_third", "000000", 45000)
    assert result == 1

    # Verify a shape with the scrim name was added
    scrim_shapes = [s for s in slide.shapes if s.name == "_title_scrim"]
    assert len(scrim_shapes) == 1


def test_ensure_scrim_idempotent(apply_illustrations, tmp_path):
    """Running ensure_scrim twice doesn't add a second scrim."""
    prs = Presentation()
    blank = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank)
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))

    apply_illustrations.ensure_scrim(slide, "upper_third", "000000", 45000)
    result = apply_illustrations.ensure_scrim(slide, "upper_third", "000000", 45000)
    assert result == 0  # Already present, not added again

    scrim_shapes = [s for s in slide.shapes if s.name == "_title_scrim"]
    assert len(scrim_shapes) == 1


def test_reposition_title(apply_illustrations, tmp_path):
    """Title text shapes are repositioned to the zone."""
    prs = Presentation()
    blank = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank)
    tb = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    tb.text_frame.paragraphs[0].add_run().text = "Title"

    moved = apply_illustrations.reposition_title(slide, "upper_third")
    assert moved == 1


def test_reposition_title_placeholder(apply_illustrations, tmp_path):
    """Placeholder title shapes (from Title layouts) are also repositioned."""
    prs = Presentation()
    title_layout = prs.slide_layouts[0]  # Title Slide layout
    slide = prs.slides.add_slide(title_layout)
    if slide.shapes.title:
        slide.shapes.title.text = "Placeholder Title"

    moved = apply_illustrations.reposition_title(slide, "lower_third")
    # Title Slide has title + subtitle placeholders
    assert moved >= 1


def test_parse_zones_no_cross_slide_match(apply_illustrations, tmp_path):
    """A slide without a safe_zone stays absent; the neighbouring zone doesn't leak."""
    outline = _write_outline(
        tmp_path,
        [
            {"n": 4, "format": "FULL", "image_prompt": "A scene"},
            {
                "n": 5,
                "format": "FULL",
                "image_prompt": "Another scene",
                "safe_zone": {"zone": "lower_third", "surface": "gradient"},
            },
        ],
    )
    zones = apply_illustrations.parse_zones(outline)
    assert 4 not in zones
    assert zones.get(5) == "lower_third"


# ── IMG+TXT layout tests ─────────────────────────────────────────────


MIXED_FORMAT_SLIDES = [
    {
        "n": 1,
        "format": "FULL",
        "image_prompt": "Opening scene",
        "safe_zone": {"zone": "upper_third", "surface": "sky"},
    },
    {"n": 2, "format": "IMG+TXT", "image_prompt": "A diagram with explanation"},
    {
        "n": 3,
        "format": "EXCEPTION",
        "format_justification": "real screenshot",
        "visual": "screenshot of the dashboard",
    },
    {
        "n": 4,
        "format": "IMG+TXT",
        "image_prompt": "Mixed signals",
        "safe_zone": {"zone": "lower_third", "surface": "gradient"},
    },
]


def test_parse_img_txt_slides(apply_illustrations, tmp_path):
    outline = _write_outline(tmp_path, MIXED_FORMAT_SLIDES)
    img_txt = apply_illustrations.parse_img_txt_slides(outline)
    # Slide 2 is IMG+TXT only — included
    assert 2 in img_txt
    # Slide 1 is FULL — excluded
    assert 1 not in img_txt
    # Slide 3 is EXCEPTION — excluded
    assert 3 not in img_txt
    # Slide 4 has both format IMG+TXT and a safe_zone — safe zone wins, excluded
    assert 4 not in img_txt


def test_parse_img_txt_slides_empty(apply_illustrations, tmp_path):
    outline = _write_outline(tmp_path, NO_ZONES_SLIDES)
    img_txt = apply_illustrations.parse_img_txt_slides(outline)
    assert img_txt == set()


def test_parse_zones_and_img_txt_disjoint(apply_illustrations, tmp_path):
    """A slide with both a safe_zone and format IMG+TXT goes to zones, not img_txt."""
    outline = _write_outline(tmp_path, MIXED_FORMAT_SLIDES)
    zones = apply_illustrations.parse_zones(outline)
    img_txt = apply_illustrations.parse_img_txt_slides(outline)
    # Slide 4 has a safe_zone — it's a FULL slide via the zone path
    assert zones.get(4) == "lower_third"
    assert 4 not in img_txt


def test_apply_img_txt_layout_repositions_picture(apply_illustrations, tmp_path):
    """Picture in an IMG+TXT slide is moved to the left column at ~60% width."""
    prs = Presentation()
    blank = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank)
    # Add a picture at an arbitrary position
    img = tmp_path / "test.png"
    # Minimal 1x1 PNG
    img.write_bytes(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108020000"
            "00907753de0000000c4944415478da6300010000000500010d0a2db40000"
            "000049454e44ae426082"
        )
    )
    slide.shapes.add_picture(str(img), Inches(2), Inches(2), Inches(4), Inches(3))

    pic_moved, _ = apply_illustrations.apply_img_txt_layout(slide)
    assert pic_moved == 1

    pictures = [s for s in slide.shapes if s.shape_type == 13]  # PICTURE
    bg = pictures[0]
    assert bg.left == Inches(apply_illustrations.IMGTXT_IMG_LEFT_IN)
    assert bg.top == Inches(apply_illustrations.IMGTXT_IMG_TOP_IN)
    assert bg.width == Inches(apply_illustrations.IMGTXT_IMG_WIDTH_IN)
    assert bg.height == Inches(apply_illustrations.IMGTXT_IMG_HEIGHT_IN)


def test_apply_img_txt_layout_repositions_title(apply_illustrations):
    """Title placeholder is repositioned to the right column."""
    prs = Presentation()
    title_layout = prs.slide_layouts[0]
    slide = prs.slides.add_slide(title_layout)
    if slide.shapes.title:
        slide.shapes.title.text = "Right Column Title"

    _, text_moved = apply_illustrations.apply_img_txt_layout(slide)
    assert text_moved >= 1
    assert slide_title(slide).left == Inches(apply_illustrations.IMGTXT_TEXT_LEFT_IN)
    assert slide_title(slide).top == Inches(apply_illustrations.IMGTXT_TITLE_TOP_IN)


def test_swap_or_insert_picture_inserts_when_missing(apply_illustrations, tmp_path):
    """When a slide has no picture shape, swap_or_insert_picture adds one."""
    prs = Presentation()
    blank = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank)
    # No picture on the slide

    img = tmp_path / "test.png"
    img.write_bytes(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108020000"
            "00907753de0000000c4944415478da6300010000000500010d0a2db40000"
            "000049454e44ae426082"
        )
    )

    pic = apply_illustrations.swap_or_insert_picture(slide, img)
    assert pic is not None
    pictures = [s for s in slide.shapes if s.shape_type == 13]
    assert len(pictures) == 1
    # Inserted full-bleed at slide dimensions
    assert pictures[0].left == Inches(0)
    assert pictures[0].top == Inches(0)


def test_swap_or_insert_picture_swaps_when_present(apply_illustrations, tmp_path):
    """When a slide already has a picture shape, swap_or_insert_picture swaps it."""
    prs = Presentation()
    blank = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank)
    img1 = tmp_path / "before.png"
    img2 = tmp_path / "after.png"
    png_bytes = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108020000"
        "00907753de0000000c4944415478da6300010000000500010d0a2db40000"
        "000049454e44ae426082"
    )
    img1.write_bytes(png_bytes)
    img2.write_bytes(png_bytes)
    slide.shapes.add_picture(str(img1), Inches(2), Inches(2), Inches(4), Inches(3))
    pictures_before = [s for s in slide.shapes if s.shape_type == 13]
    assert len(pictures_before) == 1

    pic = apply_illustrations.swap_or_insert_picture(slide, img2)
    pictures_after = [s for s in slide.shapes if s.shape_type == 13]
    # Still exactly one picture — swapped, not added
    assert len(pictures_after) == 1
    # python-pptx returns fresh wrapper objects each iteration, so identity-check
    # via the underlying XML element rather than the Python object.
    assert pic._element is pictures_after[0]._element
    # Position untouched by swap (the FULL/IMG+TXT layout repositioning happens after)
    assert pic.left == Inches(2)
    assert pic.top == Inches(2)


_MIN_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108020000"
    "00907753de0000000c4944415478da6300010000000500010d0a2db40000"
    "000049454e44ae426082"
)


def test_apply_full_records_background_not_picture(apply_illustrations, tmp_path):
    """FULL slides are recorded for the VBA background pass, not given a picture shape."""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))

    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    (illust_dir / "slide-02.png").write_bytes(_MIN_PNG)

    outline = _write_outline(
        tmp_path,
        [
            {
                "n": 2,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": {"zone": "upper_third", "surface": "sky"},
            },
        ],
    )
    out_deck = tmp_path / "out.pptx"

    zones = apply_illustrations.parse_zones(outline)
    _, backgrounds = apply_illustrations.apply(
        deck,
        illust_dir,
        zones,
        set(),
        out_deck,
        "png",
        "000000",
        45000,
    )

    # FULL slide 2 is recorded for the background pass with an absolute path…
    assert backgrounds == {2: str((illust_dir / "slide-02.png").resolve())}
    # …and NOT inserted as a picture shape (background fill is applied later via VBA)
    slide2 = Presentation(str(out_deck)).slides[1]
    pictures = [s for s in slide2.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
    assert pictures == []


def test_apply_imgtxt_keeps_picture_shape(apply_illustrations, tmp_path):
    """IMG+TXT slides still get a real picture shape (not a background fill)."""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))

    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    (illust_dir / "slide-02.png").write_bytes(_MIN_PNG)

    outline = _write_outline(
        tmp_path, [{"n": 2, "format": "IMG+TXT", "image_prompt": "P"}]
    )
    out_deck = tmp_path / "out.pptx"

    img_txt = apply_illustrations.parse_img_txt_slides(outline)
    _, backgrounds = apply_illustrations.apply(
        deck,
        illust_dir,
        {},
        img_txt,
        out_deck,
        "png",
        "000000",
        45000,
    )

    # IMG+TXT is not a background; it stays a picture shape
    assert backgrounds == {}
    slide2 = Presentation(str(out_deck)).slides[1]
    pictures = [s for s in slide2.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
    assert len(pictures) == 1


def test_imgtxt_geometry_constants_consistent(apply_illustrations):
    """IMG+TXT image + text columns + margins fit the 13.333" slide."""
    img_right = (
        apply_illustrations.IMGTXT_IMG_LEFT_IN + apply_illustrations.IMGTXT_IMG_WIDTH_IN
    )
    text_right = (
        apply_illustrations.IMGTXT_TEXT_LEFT_IN
        + apply_illustrations.IMGTXT_TEXT_WIDTH_IN
    )
    assert img_right < apply_illustrations.IMGTXT_TEXT_LEFT_IN, (
        "Image must finish before the text column starts"
    )
    assert text_right <= apply_illustrations.SLIDE_W_IN, (
        "Text column must fit within the slide width"
    )


# ── Poster-theatrical composition ────────────────────────────────────

POSTER_SLIDES = [
    {
        "n": 3,
        "format": "FULL",
        "text_overlay": "One team, one bench",
        "image_prompt": "[STYLE ANCHOR] one team at a workbench",
    },
    {
        "n": 7,
        "format": "FULL",
        "text_overlay": "Many teams, many wires",
        "image_prompt": "[STYLE ANCHOR] many teams, snarl of wires",
    },
]


def test_parse_composition_poster(apply_illustrations, tmp_path):
    outline = _write_outline(
        tmp_path,
        POSTER_SLIDES,
        composition="poster-theatrical",
        embedded_footer="jbaruch • Devoxx 2026",
    )
    assert apply_illustrations.parse_composition(outline) == "poster-theatrical"


def test_parse_composition_absent(apply_illustrations, tmp_path):
    outline = _write_outline(tmp_path, [{"n": 1, "format": "FULL"}])
    assert apply_illustrations.parse_composition(outline) is None


def test_parse_full_slides_poster(apply_illustrations, tmp_path):
    # Poster FULL slides (no safe_zone) are collected for background-only apply.
    outline = _write_outline(
        tmp_path,
        POSTER_SLIDES,
        composition="poster-theatrical",
        embedded_footer="jbaruch • Devoxx 2026",
    )
    assert apply_illustrations.parse_full_slides(outline) == {3, 7}


def test_parse_full_slides_excludes_safe_zone(apply_illustrations, tmp_path):
    # A FULL slide with a safe_zone belongs to the zones path, not poster.
    outline = _write_outline(
        tmp_path,
        [
            {
                "n": 1,
                "format": "FULL",
                "image_prompt": "x",
                "safe_zone": {"zone": "upper_third"},
            },
            {"n": 2, "format": "FULL", "image_prompt": "y"},
        ],
    )
    assert apply_illustrations.parse_full_slides(outline) == {2}


def test_apply_main_rejects_poster_with_safe_zone(
    apply_illustrations, tmp_path, monkeypatch
):
    # Poster mode + a safe_zone slide is contradictory — main() must fail fast.
    import pytest

    outline = _write_outline(
        tmp_path,
        [
            {
                "n": 1,
                "format": "FULL",
                "image_prompt": "x",
                "safe_zone": {"zone": "upper_third"},
            }
        ],
        composition="poster-theatrical",
    )
    deck = tmp_path / "deck.pptx"
    illust = tmp_path / "illustrations"
    monkeypatch.setattr(
        "sys.argv",
        ["apply-illustrations-to-deck.py", str(deck), str(illust), str(outline)],
    )
    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()
    assert "poster-theatrical" in str(exc.value)


# ── #474: a poster footer is stamped at apply time ─────────────────────


def _poster_outline_with_footer_style(tmp_path, footer, footer_style):
    outline = _write_outline(
        tmp_path,
        [{"n": 2, "format": "FULL", "text_overlay": "T", "image_prompt": "P"}],
        composition="poster-theatrical",
        embedded_footer=footer,
    )
    data = yaml.safe_load(outline.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_OUTLINE_SCHEMA_VERSION
    data["style_anchor"]["footer_style"] = footer_style
    outline.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return outline


def test_a_poster_footer_is_stamped_into_a_copy_the_deck_uses(
    apply_illustrations, tmp_path
):
    from PIL import Image

    import footer_stamp

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    raw = illust_dir / "slide-02.jpg"
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(raw, quality=95)
    raw_bytes = raw.read_bytes()
    footer = "@jbaruch    speaking.jbaru.ch"
    outline = _poster_outline_with_footer_style(tmp_path, footer, {})

    stamp_spec = apply_illustrations.parse_footer_stamp(outline)
    _, backgrounds = apply_illustrations.apply(
        deck,
        illust_dir,
        {},
        set(),
        tmp_path / "out.pptx",
        "jpg",
        "000000",
        45000,
        {2},
        stamp_spec,
    )

    stamped = illust_dir / "footer-stamped" / "slide-02.png"
    assert backgrounds == {2: str(stamped.resolve())}
    assert raw.read_bytes() == raw_bytes
    with Image.open(stamped) as image:
        assert footer_stamp.verify_footer(image, footer, stamp_spec[1])[0] is True


def test_without_a_footer_style_the_model_baked_image_is_used_as_is(
    apply_illustrations, tmp_path
):
    outline = _write_outline(
        tmp_path,
        [{"n": 2, "format": "FULL", "text_overlay": "T", "image_prompt": "P"}],
        composition="poster-theatrical",
        embedded_footer="@jbaruch",
    )
    assert apply_illustrations.parse_footer_stamp(outline) is None


def test_a_footer_style_needs_a_poster_footer(apply_illustrations, tmp_path):
    import outline_schema
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="footer_style stamps embedded_footer"):
        _poster_outline_with_footer_style(tmp_path, "", {})
        outline_schema.load_outline_partial(tmp_path / "outline.yaml")


def test_an_unillustrated_poster_slide_is_never_stamped(apply_illustrations, tmp_path):
    """A screenshot slide keeps its own treatment, even with a matching asset."""
    outline = _write_outline(
        tmp_path,
        [
            {"n": 2, "format": "FULL", "text_overlay": "T", "image_prompt": "P"},
            {"n": 3, "format": "FULL", "text_overlay": "Screenshot"},
        ],
        composition="poster-theatrical",
        embedded_footer="@jbaruch",
    )
    assert apply_illustrations.parse_full_slides(outline) == {2}


def test_main_reports_one_json_object_on_stdout(
    apply_illustrations, tmp_path, monkeypatch, capsys
):
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    Image.new("RGB", (1536, 864), "#EEEEEE").save(illust_dir / "slide-02.jpg")
    outline = _poster_outline_with_footer_style(
        tmp_path,
        "@jbaruch    speaking.jbaru.ch",
        {"color": "auto", "dark_color": "#111111"},
    )
    monkeypatch.setattr(
        "sys.argv",
        ["apply-illustrations-to-deck.py", str(deck), str(illust_dir), str(outline)],
    )

    apply_illustrations.main()

    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert summary["ok"] is True
    assert summary["updated"] == 1 and summary["eligible"] == 1
    assert summary["results"][0]["footer_stamped"] is True
    assert summary["results"][0]["footer_ink"] == "#111111"
    assert summary["backgrounds_manifest"] is not None
    assert "footer stamped in #111111" in captured.err


def test_poster_slides_of_mixed_size_are_refused_before_any_stamp(
    apply_illustrations, tmp_path, monkeypatch
):
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(4).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-02.jpg")
    Image.new("RGB", (1024, 1024), (30, 40, 50)).save(illust_dir / "slide-03.jpg")
    outline = _write_outline(
        tmp_path,
        [
            {"n": 2, "format": "FULL", "text_overlay": "T", "image_prompt": "P"},
            {"n": 3, "format": "FULL", "text_overlay": "U", "image_prompt": "Q"},
        ],
        composition="poster-theatrical",
        embedded_footer="@jbaruch",
    )
    data = yaml.safe_load(outline.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_OUTLINE_SCHEMA_VERSION
    data["style_anchor"]["footer_style"] = {}
    outline.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["apply-illustrations-to-deck.py", str(deck), str(illust_dir), str(outline)],
    )

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert "must share one size" in str(exc.value)
    assert not (illust_dir / "footer-stamped").exists()


def test_an_unreadable_poster_image_exits_with_its_fix(
    apply_illustrations, tmp_path, monkeypatch
):
    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    (illust_dir / "slide-02.jpg").write_bytes(b"not an image")
    outline = _poster_outline_with_footer_style(tmp_path, "@jbaruch", {})
    monkeypatch.setattr(
        "sys.argv",
        ["apply-illustrations-to-deck.py", str(deck), str(illust_dir), str(outline)],
    )

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert "cannot read slide-02.jpg" in str(exc.value)
    assert "regenerate or replace it" in str(exc.value)


def test_poster_manifest_hides_layout_graphics(
    apply_illustrations, tmp_path, monkeypatch
):
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-02.jpg")
    outline = _poster_outline_with_footer_style(tmp_path, "@jbaruch", {})
    manifest_path = tmp_path / "backgrounds.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "apply-illustrations-to-deck.py",
            str(deck),
            str(illust_dir),
            str(outline),
            "--backgrounds-out",
            str(manifest_path),
        ],
    )

    apply_illustrations.main()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["layout_graphics"] == "hide"


def test_poster_refuses_to_show_layout_graphics(
    apply_illustrations, tmp_path, monkeypatch
):
    outline = _write_outline(
        tmp_path,
        [{"n": 1, "format": "FULL", "text_overlay": "T", "image_prompt": "P"}],
        composition="poster-theatrical",
        embedded_footer="@jbaruch",
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "apply-illustrations-to-deck.py",
            str(tmp_path / "deck.pptx"),
            str(tmp_path / "illustrations"),
            str(outline),
            "--layout-graphics",
            "show",
        ],
    )

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert "always hide layout graphics" in str(exc.value)


@pytest.mark.parametrize(
    "slide",
    [
        {"format": "IMG+TXT", "image_prompt": "P"},
        {"format": "FULL"},
        {
            "format": "FULL",
            "safe_zone": {"zone": "upper_third", "surface": "sky"},
        },
        {
            "format": "FULL",
            "image_prompt": "P",
            "safe_zone": {"zone": "upper_third", "surface": "sky"},
            "builds": [
                {"step": 0, "desc": "a", "erase": "e"},
                {"step": 1, "desc": "b"},
            ],
        },
    ],
    ids=[
        "img-txt-only",
        "nothing-to-apply",
        "safe-zone-no-prompt",
        "build-parent-only",
    ],
)
def test_show_requires_a_backgrounds_manifest(apply_illustrations, tmp_path, slide):
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(2).save(str(deck))
    images = tmp_path / "illustrations"
    images.mkdir()
    Image.new("RGB", (160, 90)).save(images / "slide-02.jpg")
    outline = _write_outline(tmp_path, [{"n": 2, **slide}])

    result = subprocess.run(
        [
            sys.executable,
            apply_illustrations.__file__,
            deck,
            images,
            outline,
            "--layout-graphics",
            "show",
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "backgrounds manifest" in result.stderr
    assert "drop --layout-graphics show" in result.stderr
    assert not result.stdout
    assert not (tmp_path / "deck-with-titles.pptx").exists()
    assert not (tmp_path / "deck-with-titles.backgrounds.json").exists()


@pytest.mark.parametrize(
    ("options", "expected"), [([], "hide"), (["--layout-graphics", "show"], "show")]
)
def test_standard_manifest_layout_graphics(
    apply_illustrations,
    stage_images_into_container,
    backgrounds_manifest_to_spec,
    tmp_path,
    monkeypatch,
    options,
    expected,
):
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(2).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-02.jpg")
    outline = _write_outline(
        tmp_path,
        [
            {
                "n": 2,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": {"zone": "upper_third", "surface": "sky"},
            }
        ],
    )
    manifest_path = tmp_path / "backgrounds.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "apply-illustrations-to-deck.py",
            str(deck),
            str(illust_dir),
            str(outline),
            *options,
            "--backgrounds-out",
            str(manifest_path),
        ],
    )

    apply_illustrations.main()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["layout_graphics"] == expected
    staged = stage_images_into_container.stage_manifest(manifest, tmp_path / "stage")
    assert backgrounds_manifest_to_spec.manifest_to_spec(staged) == (
        f"layout_graphics={expected};2={staged['backgrounds']['2']}"
    )


def test_an_unwritable_backgrounds_manifest_exits_with_its_fix(
    apply_illustrations, tmp_path, monkeypatch
):
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-02.jpg")
    outline = _poster_outline_with_footer_style(tmp_path, "@jbaruch", {})
    missing_dir = tmp_path / "no-such-dir" / "backgrounds.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "apply-illustrations-to-deck.py",
            str(deck),
            str(illust_dir),
            str(outline),
            "--backgrounds-out",
            str(missing_dir),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert "cannot write the backgrounds manifest" in str(exc.value)


def _cli(monkeypatch, *arguments):
    monkeypatch.setattr("sys.argv", ["apply-illustrations-to-deck.py", *arguments])


@pytest.mark.parametrize(
    "slides,problem",
    [
        (
            [
                {"n": 2, "format": "FULL", "text_overlay": "T", "image_prompt": "P"},
                {"n": 3, "format": "FULL", "text_overlay": "U", "image_prompt": "Q"},
            ],
            "slide 3 has no slide-03.jpg",
        ),
        (
            [
                {"n": 2, "format": "FULL", "text_overlay": "T", "image_prompt": "P"},
                {"n": 5, "format": "FULL", "text_overlay": "U", "image_prompt": "Q"},
            ],
            "slide 5 is past the deck's 3 slides",
        ),
    ],
    ids=["missing-image", "past-the-deck"],
)
def test_a_partial_application_is_refused_before_any_deck_is_written(
    apply_illustrations, tmp_path, monkeypatch, slides, problem
):
    """An unillustrated eligible slide is a failure, never ok with a lower count."""
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-02.jpg")
    if slides[1]["n"] == 5:
        Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-05.jpg")
    outline = _write_outline(
        tmp_path,
        slides,
        composition="poster-theatrical",
        embedded_footer="@jbaruch",
    )
    _cli(monkeypatch, str(deck), str(illust_dir), str(outline))

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert problem in str(exc.value)
    assert "no deck was written" in str(exc.value)
    assert not (tmp_path / "deck-with-titles.pptx").exists()


def test_a_missing_source_deck_names_the_deck(
    apply_illustrations, tmp_path, monkeypatch
):
    from PIL import Image

    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-02.jpg")
    outline = _poster_outline_with_footer_style(tmp_path, "@jbaruch", {})
    missing = tmp_path / "absent.pptx"
    _cli(monkeypatch, str(missing), str(illust_dir), str(outline))

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert f"cannot read the source deck {missing}" in str(exc.value)
    assert "pass an existing .pptx" in str(exc.value)


def test_an_unwritable_output_deck_names_the_output(
    apply_illustrations, tmp_path, monkeypatch
):
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-02.jpg")
    outline = _poster_outline_with_footer_style(tmp_path, "@jbaruch", {})
    out = tmp_path / "no-such-dir" / "out.pptx"
    _cli(monkeypatch, str(deck), str(illust_dir), str(outline), "--out", str(out))

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert f"cannot write the output deck {out}" in str(exc.value)
    assert "pass --out elsewhere" in str(exc.value)


def test_an_unreadable_img_txt_image_names_the_image(
    apply_illustrations, tmp_path, monkeypatch
):
    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    (illust_dir / "slide-02.jpg").write_bytes(b"not an image")
    outline = _write_outline(
        tmp_path, [{"n": 2, "format": "IMG+TXT", "image_prompt": "P"}]
    )
    _cli(monkeypatch, str(deck), str(illust_dir), str(outline))

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert "slide 2: slide-02.jpg cannot be decoded as an image" in str(exc.value)
    assert not (tmp_path / "deck-with-titles.pptx").exists()


def test_deck_slide_numbers_follow_build_expansion(apply_illustrations):
    """ExpandBuilds replaces each parent with its frames before backgrounds run."""
    counts = {3: 4, 6: 2}
    number = apply_illustrations.deck_slide_number
    assert [number(n, counts) for n in (1, 2, 3, 4, 5, 6, 7)] == [
        1,
        2,
        None,
        7,
        8,
        None,
        11,
    ]
    assert number(5, {}) == 5


def test_backgrounds_are_keyed_past_an_earlier_build(apply_illustrations, tmp_path):
    """A slide after a build parent is set on its post-expansion number."""
    deck = tmp_path / "deck.pptx"
    make_deck(5).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    for n in (2, 3, 4):
        (illust_dir / f"slide-{n:02d}.png").write_bytes(_MIN_PNG)
    zone = {"zone": "upper_third", "surface": "sky"}
    outline = _write_outline(
        tmp_path,
        [
            {"n": 2, "format": "FULL", "image_prompt": "P", "safe_zone": zone},
            {
                "n": 3,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": zone,
                "builds": [
                    {"step": 0, "desc": "a", "erase": "e"},
                    {"step": 1, "desc": "b", "erase": "e"},
                    {"step": 2, "desc": "c"},
                ],
            },
            {"n": 4, "format": "FULL", "image_prompt": "P", "safe_zone": zone},
        ],
    )

    results, backgrounds = apply_illustrations.apply(
        deck,
        illust_dir,
        apply_illustrations.parse_zones(outline),
        set(),
        tmp_path / "out.pptx",
        "png",
        "000000",
        45000,
        build_counts=apply_illustrations.parse_build_counts(outline),
    )

    # Slide 3's three frames occupy deck slides 3-5, so slide 4 is deck slide 6;
    # the parent itself has no background to set.
    assert sorted(backgrounds) == [2, 6]
    assert backgrounds[6] == str((illust_dir / "slide-04.png").resolve())
    assert {r["slide"]: r["deck_slide"] for r in results} == {2: 2, 3: None, 4: 6}


def test_a_build_frame_of_another_size_is_refused_before_apply_stamps(
    apply_illustrations, tmp_path, monkeypatch
):
    """The deck-wide set includes declared frames, not just slide images."""
    from PIL import Image

    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    builds = illust_dir / "builds"
    builds.mkdir(parents=True)
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(illust_dir / "slide-02.jpg")
    Image.new("RGB", (1536, 864), (30, 40, 50)).save(builds / "slide-02-build-00.jpg")
    Image.new("RGB", (1024, 1024), (30, 40, 50)).save(builds / "slide-02-build-01.jpg")
    outline = _write_outline(
        tmp_path,
        [
            {
                "n": 2,
                "format": "FULL",
                "text_overlay": "T",
                "image_prompt": "P",
                "builds": [
                    {"step": 0, "desc": "a", "erase": "e"},
                    {"step": 1, "desc": "b"},
                ],
            },
        ],
        composition="poster-theatrical",
        embedded_footer="@jbaruch",
    )
    data = yaml.safe_load(outline.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_OUTLINE_SCHEMA_VERSION
    data["style_anchor"]["footer_style"] = {}
    outline.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _cli(monkeypatch, str(deck), str(illust_dir), str(outline))

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    assert "must share one size" in str(exc.value)
    assert "slide-02-build-01.jpg" in str(exc.value)
    assert not (illust_dir / "footer-stamped").exists()
    assert not (tmp_path / "deck-with-titles.pptx").exists()


def test_a_multiline_stamped_footer_is_refused_by_the_schema(
    apply_illustrations, tmp_path
):
    import outline_schema
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="as one line"):
        _poster_outline_with_footer_style(tmp_path, "@jbaruch\nspeaking.jbaru.ch", {})
        outline_schema.load_outline_partial(tmp_path / "outline.yaml")


def test_a_prompt_free_img_txt_slide_is_left_to_the_slide_walk(
    apply_illustrations, tmp_path, monkeypatch, capsys
):
    """A screenshot IMG+TXT slide has no generated image and never blocks apply."""
    deck = tmp_path / "deck.pptx"
    make_deck(5).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    (illust_dir / "slide-02.png").write_bytes(_MIN_PNG)
    (illust_dir / "slide-04.png").write_bytes(_MIN_PNG)
    outline = _write_outline(
        tmp_path,
        [
            {
                "n": 2,
                "format": "IMG+TXT",
                "image_prompt": "P",
                "builds": [
                    {"step": 0, "desc": "a", "erase": "e"},
                    {"step": 1, "desc": "b", "erase": "e"},
                    {"step": 2, "desc": "c"},
                ],
            },
            {"n": 3, "format": "IMG+TXT"},
            {"n": 4, "format": "IMG+TXT", "image_prompt": "Q"},
        ],
    )
    _cli(
        monkeypatch,
        str(deck),
        str(illust_dir),
        str(outline),
        "--image-ext",
        "png",
    )

    apply_illustrations.main()

    summary = json.loads(capsys.readouterr().out)
    assert summary["eligible"] == 2
    # Every result carries its post-expansion number: slide 4 follows 3 frames.
    assert {r["slide"]: r["deck_slide"] for r in summary["results"]} == {
        2: None,
        4: 6,
    }


def test_a_zero_based_outline_keys_backgrounds_by_deck_position(
    apply_illustrations, tmp_path
):
    """Outline slide 0 is deck slide 1, and later keys follow from there."""
    import outline_schema

    deck = tmp_path / "deck.pptx"
    make_deck(4).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    for n in (0, 1, 2):
        (illust_dir / f"slide-{n:02d}.png").write_bytes(_MIN_PNG)
    zone = {"zone": "upper_third", "surface": "sky"}
    outline = _write_outline(
        tmp_path,
        [
            {"n": 0, "format": "FULL", "image_prompt": "P", "safe_zone": zone},
            {
                "n": 1,
                "format": "FULL",
                "image_prompt": "P",
                "safe_zone": zone,
                "builds": [
                    {"step": 0, "desc": "a", "erase": "e"},
                    {"step": 1, "desc": "b"},
                ],
            },
            {"n": 2, "format": "FULL", "image_prompt": "P", "safe_zone": zone},
        ],
    )
    positions = outline_schema.deck_positions(
        outline_schema.load_outline_partial(outline).slides
    )

    results, backgrounds = apply_illustrations.apply(
        deck,
        illust_dir,
        apply_illustrations.parse_zones(outline),
        set(),
        tmp_path / "out.pptx",
        "png",
        "000000",
        45000,
        build_counts=apply_illustrations.parse_build_counts(outline),
        positions=positions,
    )

    assert positions == {0: 1, 1: 2, 2: 3}
    # Slide 1's two frames take deck slides 2-3, so slide 2 is deck slide 4.
    assert sorted(backgrounds) == [1, 4]
    assert {r["slide"]: r["deck_slide"] for r in results} == {0: 1, 1: None, 2: 4}


def test_a_missing_outline_is_named_by_apply(
    apply_illustrations, tmp_path, monkeypatch
):
    deck = tmp_path / "deck.pptx"
    make_deck(2).save(str(deck))
    _cli(monkeypatch, str(deck), str(tmp_path), str(tmp_path / "absent.yaml"))
    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()
    assert "outline not found" in str(exc.value)


def test_a_prompt_free_safe_zone_slide_is_left_to_the_slide_walk(
    apply_illustrations, tmp_path, monkeypatch, capsys
):
    """A screenshot FULL slide with a safe zone has no generated image and
    never blocks apply, like a prompt-free IMG+TXT slide."""
    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    (illust_dir / "slide-01.png").write_bytes(_MIN_PNG)
    zone = {"zone": "upper_third", "surface": "sky"}
    outline = _write_outline(
        tmp_path,
        [
            {"n": 1, "format": "FULL", "image_prompt": "P", "safe_zone": zone},
            {"n": 2, "format": "FULL", "safe_zone": zone},
        ],
    )
    assert apply_illustrations.parse_zones(outline) == {1: "upper_third"}
    _cli(
        monkeypatch,
        str(deck),
        str(illust_dir),
        str(outline),
        "--image-ext",
        "png",
    )

    apply_illustrations.main()

    summary = json.loads(capsys.readouterr().out)
    assert summary["eligible"] == 1
    assert [r["slide"] for r in summary["results"]] == [1]


@pytest.mark.parametrize(
    "slide,composition",
    [
        ({"format": "FULL", "safe_zone": {"zone": "upper_third"}}, None),
        ({"format": "FULL"}, "poster-theatrical"),
    ],
    ids=["standard-full", "unstamped-poster"],
)
@pytest.mark.parametrize("bad", ["corrupt", "directory"])
def test_a_background_that_does_not_decode_writes_nothing(
    apply_illustrations, tmp_path, monkeypatch, slide, composition, bad
):
    """A background only PowerPoint would open is decoded here first: a corrupt
    file or a directory never reaches the manifest as ``ok: true``."""
    deck = tmp_path / "deck.pptx"
    make_deck(3).save(str(deck))
    illust_dir = tmp_path / "illustrations"
    illust_dir.mkdir()
    (illust_dir / "slide-01.png").write_bytes(_MIN_PNG)
    target = illust_dir / "slide-02.png"
    if bad == "corrupt":
        # A valid PNG header over truncated pixel data: only a full decode fails.
        target.write_bytes(_MIN_PNG[:45])
    else:
        target.mkdir()
    outline = _write_outline(
        tmp_path,
        [
            {"n": 1, "image_prompt": "P", **slide},
            {"n": 2, "image_prompt": "Q", **slide},
        ],
        composition=composition,
        embedded_footer="@jbaruch" if composition else None,
    )
    out = tmp_path / "deck-with-titles.pptx"
    _cli(monkeypatch, str(deck), str(illust_dir), str(outline), "--image-ext", "png")

    with pytest.raises(SystemExit) as exc:
        apply_illustrations.main()

    reason = "cannot be decoded as an image" if bad == "corrupt" else "is not a file"
    assert f"slide 2: slide-02.png {reason}" in str(exc.value)
    assert "no deck was written" in str(exc.value)
    assert not out.exists()
    assert not (tmp_path / "deck-with-titles.backgrounds.json").exists()
