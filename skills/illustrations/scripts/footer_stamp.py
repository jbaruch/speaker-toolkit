"""Stamp a poster deck's footer deterministically onto each slide image (#474).

An image model rendering the same literal footer on every slide still changes
its font, size, weight, spacing and baseline from slide to slide. With
`style_anchor.footer_style` set, generation leaves the footer out and this
module draws it: one real font, sized to span `target_width_pct` of the slide
(a short footer stops at `MAX_HEIGHT_PCT` of its height instead),
centred, its baseline `baseline_from_bottom_pct` above the bottom edge. The
ink is either a fixed `color` or picked for each source image with `auto`.
Glyphs are rasterized without antialiasing, so the same text and geometry on
frames of the same size cover identical pixels. Geometry whose glyphs leave the
frame is refused. Glyph size and baseline follow the frame, so a deck's stamped
images must share one size (`require_one_geometry`); a mixed set is refused
before anything is stamped.

`stamp_footer` returns a new flattened RGB image. `verify_footer` checks that
every glyph pixel carries exactly the footer colour and that the footer stands
out from the ground around it (`MIN_CONTRAST_RATIO`), so neither an image of
the footer colour nor a footer stamped onto a matching strip passes.
`stamp_footer_file` refuses a slide whose footer strip would hide the footer,
and writes PNG whatever the source format, so re-encoding never makes the
footer's pixels depend on the scene behind them. `style` is a mapping
with exactly the `FooterStyle` fields in
`skills/presentation-creator/scripts/outline_schema.py`, which owns their
defaults. `stamp_spec` and `stamped_slide` are the one answer to which deck
images get a footer: apply stamps those slides and the build-expansion manifest
stamps those slides' build frames.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
import re
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

STYLE_FIELDS = frozenset(
    {
        "font_path",
        "font_index",
        "target_width_pct",
        "baseline_from_bottom_pct",
        "color",
    }
)
PALETTE_FIELDS = frozenset({"light_color", "dark_color"})
MIN_FONT_SIZE = 4
# A short footer fitted to the target width alone would grow taller than any
# quiet strip; the fitted size also keeps the glyphs within this share of the
# frame height.
MAX_HEIGHT_PCT = 6.0
# Strip reservation is measured on a 16:9 frame; the margin keeps scene detail
# a little clear of the footer's tallest glyph.
REFERENCE_FRAME = (1600, 900)
STRIP_MARGIN_PCT = 2.0
STAMPED_SUFFIX = ".png"
# WCAG 2 large-text minimum contrast ratio.
MIN_CONTRAST_RATIO = 3.0
# Lookup table for `Image.point`: channel differences of zero.
_EXACT = [255 if level == 0 else 0 for level in range(256)]


class FooterStampError(ValueError):
    """The footer style or text cannot produce a stamp."""


def stamp_spec(anchor: Any) -> tuple[str, dict[str, Any]] | None:
    """The footer text and style a deck stamps, or None when the model renders it.

    ``anchor`` is an outline ``StyleAnchor`` (or None); its validator already
    limits ``footer_style`` to poster decks with an embedded footer.
    """
    if anchor is None or anchor.footer_style is None or not anchor.embedded_footer:
        return None
    return anchor.embedded_footer, anchor.footer_style.model_dump()


# A build frame's file name: ``slide-NN-build-MM.<ext>``, step ``MM``.
FRAME_RE = re.compile(r"slide-\d+-build-(\d+)\.[A-Za-z0-9]+$")


def deck_stamp_set(
    slides: Iterable[Any],
    illustrations_dir: Path,
    builds_dir: Path,
    ext: str | None = None,
) -> list[Path]:
    """Every existing image a footer-stamped poster deck stamps, across commands.

    Each stamped slide's image in ``illustrations_dir`` (``slide-NN.<ext>``, or
    every ``slide-NN.*`` when ``ext`` is None) and each build frame the outline
    declares in ``builds_dir``. The apply step and the build manifest both check
    this one set, so a mixed deck is refused before either writes a stamp.
    """
    images: list[Path] = []
    for slide in slides:
        if not stamped_slide(slide):
            continue
        pattern = f"slide-{slide.n:02d}.{ext}" if ext else f"slide-{slide.n:02d}.*"
        images.extend(p for p in illustrations_dir.glob(pattern) if p.is_file())
        declared = {build.step for build in slide.builds}
        for frame in builds_dir.glob(f"slide-{slide.n:02d}-build-*"):
            match = FRAME_RE.search(frame.name)
            if match and int(match.group(1)) in declared and frame.is_file():
                images.append(frame)
    return sorted(images)


def require_one_geometry(images: Iterable[Path]) -> tuple[int, int] | None:
    """The one pixel size every image to be stamped shares, or a refusal.

    Glyph size and baseline are fitted to the frame, so images of different
    sizes would carry different footer pixels.
    """
    sizes: dict[tuple[int, int], list[str]] = {}
    for path in images:
        try:
            with Image.open(path) as image:
                size = image.size
        except OSError as exc:
            raise FooterStampError(
                f"cannot read {path.name} to check its size "
                f"({type(exc).__name__}: {getattr(exc, 'strerror', None) or exc}); "
                "regenerate or replace it, then re-run"
            ) from exc
        sizes.setdefault(size, []).append(path.name)
    if len(sizes) > 1:
        common = max(sizes, key=lambda size: len(sizes[size]))
        outliers = sorted(
            name for size, names in sizes.items() if size != common for name in names
        )
        raise FooterStampError(
            "stamped images must share one size so the footer is identical on "
            f"every one; most are {common[0]}x{common[1]} but "
            f"{', '.join(outliers)} differ — regenerate or resize those to "
            f"{common[0]}x{common[1]}, then re-run"
        )
    return next(iter(sizes), None)


def unusable_image(path: Path) -> str | None:
    """Why ``path`` cannot be placed on a slide, or None when it decodes.

    Existence is not enough: a corrupt file or a directory with an image's name
    would pass a path check and fail only later, inside PowerPoint. A full
    decode is the check, so every pass that lists an image runs it first.
    """
    if not path.is_file():
        return f"{path.name} is not a file"
    try:
        with Image.open(path) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        return (
            f"{path.name} cannot be decoded as an image ({type(exc).__name__}: {exc})"
        )
    return None


def stamped_slide(slide: Any) -> bool:
    """Whether a poster deck's slide is an illustrated full-bleed background.

    Only an illustrated slide (one with an ``image_prompt``) that is FULL with
    no safe zone carries its footer in the image. A screenshot or other
    non-illustrated slide keeps its own treatment and is never stamped.
    """
    return (
        slide.format.value == "FULL"
        and not slide.safe_zone
        and bool(slide.image_prompt)
    )


def _require_style(style: Mapping[str, Any]) -> None:
    fields = set(style)
    if not STYLE_FIELDS <= fields <= STYLE_FIELDS | PALETTE_FIELDS:
        raise FooterStampError(
            f"footer style must carry exactly {sorted(STYLE_FIELDS)} plus any "
            f"palette fields {sorted(PALETTE_FIELDS)}; got {sorted(style)} — "
            "pass outline_schema.FooterStyle.model_dump()"
        )


def _rgb(color: str) -> tuple[int, int, int]:
    if len(color) != 7 or not color.startswith("#"):
        raise FooterStampError(f"footer color must be #RRGGBB, not {color!r}")
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _font(style: Mapping[str, Any], size: int) -> ImageFont.FreeTypeFont:
    path = style["font_path"]
    try:
        font = (
            ImageFont.truetype(
                str(Path(path).expanduser()), size, index=style["font_index"]
            )
            if path
            else ImageFont.load_default(size=size)
        )
    except OSError as exc:
        raise FooterStampError(
            f"cannot load footer font {path!r} ({exc}); point "
            "style_anchor.footer_style.font_path at a TrueType/OpenType file"
        ) from exc
    if not isinstance(font, ImageFont.FreeTypeFont):
        raise FooterStampError(
            "the bundled footer font needs Pillow's FreeType support; install a "
            "FreeType-enabled Pillow or set footer_style.font_path"
        )
    return font


def _fits(font: ImageFont.FreeTypeFont, text: str, width: float, height: float) -> bool:
    left, top, right, bottom = font.getbbox(text)
    return font.getlength(text) <= width and bottom - top <= height


def fitted_font(
    text: str, style: Mapping[str, Any], frame: tuple[int, int]
) -> ImageFont.FreeTypeFont:
    """The largest size within the target width and `MAX_HEIGHT_PCT` of height."""
    frame_width, frame_height = frame
    target = frame_width * float(style["target_width_pct"]) / 100.0
    max_height = frame_height * MAX_HEIGHT_PCT / 100.0
    low, high = MIN_FONT_SIZE, max(MIN_FONT_SIZE, frame_width)
    if _font(style, low).getlength(text) > target:
        raise FooterStampError(
            f"footer text is too long to fit {style['target_width_pct']}% of a "
            f"{frame_width}px frame at {MIN_FONT_SIZE}px; shorten it or widen "
            "target_width_pct"
        )
    while low < high:
        middle = (low + high + 1) // 2
        if _fits(_font(style, middle), text, target, max_height):
            low = middle
        else:
            high = middle - 1
    return _font(style, low)


def _glyph_mask(
    size: tuple[int, int], text: str, style: Mapping[str, Any]
) -> Image.Image:
    width, height = size
    font = fitted_font(text, style, size)
    baseline = height * (1.0 - float(style["baseline_from_bottom_pct"]) / 100.0)
    origin = (width / 2.0, baseline)
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    # Mono rasterization: a glyph pixel is fully inked or untouched, never a
    # partial-coverage blend with whatever scene lies underneath.
    draw.fontmode = "1"
    left, top, right, bottom = draw.textbbox(origin, text, font=font, anchor="ms")
    if left < 0 or top < 0 or right > width or bottom > height:
        raise FooterStampError(
            f"footer glyphs span ({left:.0f}, {top:.0f})-({right:.0f}, {bottom:.0f}), "
            f"outside the {width}x{height} frame; raise baseline_from_bottom_pct "
            "or lower target_width_pct"
        )
    draw.text(origin, text, font=font, fill=255, anchor="ms")
    return mask


def _linear_channel(channel: float) -> float:
    value = channel / 255.0
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _luminance(color: tuple[float, ...]) -> float:
    red, green, blue = (_linear_channel(channel) for channel in color[:3])
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


_LINEAR_CHANNELS = tuple(_linear_channel(level) for level in range(256))


def _mean_luminance(rgb: Image.Image, mask: Image.Image | None = None) -> float:
    # Luminance is a weighted sum of linear RGB, so average each channel
    # after linearizing its pixel levels.
    histogram = rgb.histogram(mask)
    count = sum(histogram[:256])
    return sum(
        weight
        * sum(
            frequency * linear
            for frequency, linear in zip(
                histogram[offset : offset + 256], _LINEAR_CHANNELS, strict=True
            )
        )
        / count
        for offset, weight in ((0, 0.2126), (256, 0.7152), (512, 0.0722))
    )


def _footer_box(mask: Image.Image) -> tuple[int, int, int, int]:
    box = mask.getbbox()
    if box is None:
        raise FooterStampError("footer text renders no glyphs; check embedded_footer")
    return box


def _contrast_ratio(color: str, ground_luminance: float) -> float:
    lighter, darker = sorted((_luminance(_rgb(color)), ground_luminance), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _palette(style: Mapping[str, Any]) -> tuple[str, str]:
    return style.get("light_color", "#F2EFE6"), style.get("dark_color", "#1A1A1A")


def _auto_ink(
    rgb: Image.Image, mask: Image.Image, style: Mapping[str, Any]
) -> tuple[str, float]:
    luminance = _mean_luminance(rgb.crop(_footer_box(mask)))
    # max keeps the first candidate on an exact tie.
    return max(
        ((color, _contrast_ratio(color, luminance)) for color in _palette(style)),
        key=lambda candidate: candidate[1],
    )


def _ground_contrast(
    rgb: Image.Image, mask: Image.Image, color: str, *, auto: bool = False
) -> float:
    box = _footer_box(mask)
    ground = ImageChops.invert(mask.crop(box))
    if ground.getbbox() is None:
        raise FooterStampError(
            "the footer's glyphs cover their whole bounding box; nothing is left "
            "to contrast with"
        )
    crop = rgb.crop(box)
    if auto:
        return _contrast_ratio(color, _mean_luminance(crop, ground))
    mean = ImageStat.Stat(crop, mask=ground).mean
    return _contrast_ratio(color, _luminance(tuple(mean)))


def footer_contrast(image: Image.Image, text: str, style: Mapping[str, Any]) -> float:
    """Contrast for the selected ink on the source image."""
    rgb = image.convert("RGB")
    mask = footer_mask(rgb.size, text, style)
    if style["color"] == "auto":
        return _auto_ink(rgb, mask, style)[1]
    return _ground_contrast(rgb, mask, style["color"])


def reserved_strip_pct(
    text: str, style: Mapping[str, Any], frame: tuple[int, int] = REFERENCE_FRAME
) -> float:
    """The bottom share of the frame the footer occupies, plus a margin.

    Generation reserves this strip so the stamped footer lands on quiet ground;
    it is measured from the same glyph rendering the stamp uses.
    """
    box = footer_mask(frame, text, style).getbbox()
    if box is None:
        raise FooterStampError("footer text renders no glyphs; check embedded_footer")
    return (frame[1] - box[1]) / frame[1] * 100.0 + STRIP_MARGIN_PCT


def stamp_footer(
    image: Image.Image, text: str, style: Mapping[str, Any]
) -> Image.Image:
    """Return a flattened RGB copy of ``image`` carrying the footer."""
    _require_style(style)
    if not text.strip():
        raise FooterStampError("footer text is empty; set style_anchor.embedded_footer")
    stamped = image.convert("RGB")
    mask = footer_mask(stamped.size, text, style)
    color = (
        _auto_ink(stamped, mask, style)[0]
        if style["color"] == "auto"
        else style["color"]
    )
    stamped.paste(_rgb(color), mask=mask)
    return stamped


def footer_mask(
    size: tuple[int, int], text: str, style: Mapping[str, Any]
) -> Image.Image:
    """The footer's glyph pixels on a frame of ``size``: 255 inked, 0 untouched."""
    _require_style(style)
    return _glyph_mask(size, text, style)


def verify_footer(
    image: Image.Image, text: str, style: Mapping[str, Any]
) -> tuple[bool, float]:
    """Whether ``image`` carries this footer, visibly, and the matching share.

    Every glyph pixel must carry the same permitted ink, which must contrast
    with the exposed ground. For auto, the exposed pixels approximate the
    source footer box because the original pixels beneath the ink are unavailable.
    """
    rgb = image.convert("RGB")
    inked = footer_mask(rgb.size, text, style)
    inked_count = inked.histogram()[255]
    if inked_count == 0:
        return False, 0.0
    auto = style["color"] == "auto"
    colors = _palette(style) if auto else (style["color"],)
    best_share = 0.0
    for color in colors:
        share = _matching_share(rgb, inked, inked_count, color)
        if share == 1:
            return _ground_contrast(
                rgb, inked, color, auto=auto
            ) >= MIN_CONTRAST_RATIO, share
        best_share = max(best_share, share)
    return False, best_share


def _matching_share(
    rgb: Image.Image, inked: Image.Image, inked_count: int, color: str
) -> float:
    red, green, blue = ImageChops.difference(
        rgb, Image.new("RGB", rgb.size, _rgb(color))
    ).split()
    worst = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    exact = worst.point(_EXACT)
    matched = ImageChops.multiply(exact, inked).histogram()[255]
    return matched / inked_count


def stamp_footer_file(
    source: Path, directory: Path, text: str, style: Mapping[str, Any]
) -> Path:
    """Stamp ``source`` into ``directory/<stem>.png`` and verify the written file."""
    return stamp_footer_file_with_ink(source, directory, text, style)[0]


def stamp_footer_file_with_ink(
    source: Path, directory: Path, text: str, style: Mapping[str, Any]
) -> tuple[Path, str]:
    """Stamp and verify a PNG, returning its path and the ink that was written."""
    destination = directory / f"{source.stem}{STAMPED_SUFFIX}"
    with Image.open(source) as image:
        stamped = image.convert("RGB")
    mask = footer_mask(stamped.size, text, style)
    color = style["color"]
    ink_description = color
    auto = color == "auto"
    if auto:
        color, contrast = _auto_ink(stamped, mask, style)
        light, dark = _palette(style)
        ink_description = f"{color} (selected from {light} and {dark})"
    else:
        contrast = _ground_contrast(stamped, mask, color)
    if contrast < MIN_CONTRAST_RATIO:
        raise FooterStampError(
            f"the footer colour {ink_description} reaches only {contrast:.1f}:1 "
            f"against {source.name}'s footer strip (minimum "
            f"{MIN_CONTRAST_RATIO:.0f}:1), so the stamp would be invisible; "
            "pick a contrasting footer_style.color or regenerate the slide "
            "with a quieter strip"
        )
    stamped.paste(_rgb(color), mask=mask)
    directory.mkdir(parents=True, exist_ok=True)
    stamped.save(destination, format="PNG")
    with Image.open(destination) as written:
        if auto:
            # The source-box contrast was checked before stamping.
            share = _matching_share(
                written.convert("RGB"), mask, mask.histogram()[255], color
            )
            ok = share == 1
        else:
            ok, share = verify_footer(written, text, style)
    if not ok:
        raise FooterStampError(
            f"stamped footer on {destination.name} matched only {share:.0%} of "
            "its glyph pixels after writing; re-run apply, and check the disk "
            "if it recurs"
        )
    return destination, color
