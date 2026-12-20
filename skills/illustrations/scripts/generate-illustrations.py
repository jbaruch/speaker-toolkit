#!/usr/bin/env python3
"""
Generate illustrations for a presentation outline.

Reads outline.yaml (the single source of truth) for the baked model, per-format
style anchors, and per-slide image prompts, selects a compatible subscription
CLI or vendor API, and saves images to an illustrations/ directory.

Usage:
    python3 generate-illustrations.py <outline.yaml> all
    python3 generate-illustrations.py <outline.yaml> remaining
    python3 generate-illustrations.py <outline.yaml> 2 5 9
    python3 generate-illustrations.py <outline.yaml> 2-10
    python3 generate-illustrations.py <outline.yaml> --compare 2
    python3 generate-illustrations.py <outline.yaml> --style-explore candidates.json
    python3 generate-illustrations.py <outline.yaml> --edit 5 "Erase the label"
    python3 generate-illustrations.py <outline.yaml> --build 5
    python3 generate-illustrations.py <outline.yaml> --build all
    python3 generate-illustrations.py <outline.yaml> --build 5 --steps 0,2,3
    python3 generate-illustrations.py <outline.yaml> --shift-frames 5 0 up
    python3 generate-illustrations.py <outline.yaml> --fix 5 "Make the road wider"
    python3 generate-illustrations.py <outline.yaml> --fix 5 "..." --from illustrations/slide-05-v2.jpg
    python3 generate-illustrations.py <outline.yaml> -v 2 5 9

Partial builds:
    --build SLIDE --steps K[,K...] renders selected steps highest first. An
    erase uses the next numbered frame on disk or from the same run. A named
    master frame uses the cached empty plate and the master image.
    An occupied selected index in any supported image extension refuses
    before rendering. Move the existing frame aside or use --shift-frames.

Frame shifts:
    --shift-frames SLIDE FIRST up|down takes a current outline and shifts
    existing frames for SLIDE from FIRST onward by one index. It changes
    filenames under illustrations/builds/, preserving bytes and extensions.
    The outline, notes, and manifests stay untouched. Exit 0 prints a JSON
    object mapping old filenames to new filenames on stdout. Exit 2 reports
    invalid arguments. Exit 1 reports input or filesystem failures on stderr.
    A per-slide .slide-NN-shift.lock serializes shifts and builds. Both hold
    it from before frame preflight through publication and any rollback. An
    existing lock causes exit 1. Delete it only if no shift or build is
    running for that slide.
    Frame preflight refuses missing matches, duplicates, and occupied or
    invalid destinations before renaming. Staging or publication errors trigger
    an attempt to restore original names. If rollback or cleanup fails,
    inspect the frame directory and any .shift files before retrying.

Likeness references:
    A slide's `reference_images` photos go to the model as image inputs on
    fresh generation and --compare (OpenAI /images/edits, Gemini inline parts;
    Imagen refuses). They are API-only: auto stays on API, --image-lane cli
    refuses. --style-explore renders without them and says so on stderr.
    --edit, --fix and --build edit the rendered image and never send them.

Lane options:
    --image-lane auto|api|cli|openrouter (default: auto)
    openrouter is opt-in and never chosen automatically: it routes fresh
    generation and --style-explore for the Gemini and GPT Image families through
    OpenRouter (google/<id>, openai/<id>), recording the lane and served slug in
    the render receipt. Edits, masks, builds, --fix, reference images, Imagen and
    generate-thumbnail.py refuse on it; use the direct API for those.
    --allow-cli-native permits unpinned OpenAI native output and observed geometry.
    A failing CLI never retries API. Pinned/exact requests remain on API.

Requires for API-selected renders only:
    - For Google models (gemini-*, nano-banana-*, imagen-*):
        Gemini API key in {vault}/secrets.json (preferred) or
        GEMINI_API_KEY env var (fallback).
    - For OpenAI models (gpt-image-*):
        OpenAI API key in {vault}/secrets.json under "openai".api_key
        or OPENAI_API_KEY env var (fallback).
    - For --image-lane openrouter only: OpenRouter API key in
        {vault}/secrets.json under "openrouter".api_key or OPENROUTER_API_KEY.
    - Python 3.10+ (matches the project's requires-python in pyproject.toml;
      uses union-type syntax via the shared outline_schema). Install the project's
      declared dependencies; masked edits use Pillow and the native lane uses
      Pillow plus the co-shipped process supervisor and psutil.
"""

import argparse
import base64
import glob
import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from build_frames import EXT_MIME_MAP, MIME_EXTENSIONS, build_frames
from footer_stamp import FooterStampError, reserved_strip_pct
from image_lane_contract import ImageLaneError, openrouter_slug
from image_provider import (
    ImageProviderOptions,
    ImageRender,
    add_gemini_image_size_argument,
    add_image_lane_arguments,
    render_cli,
    select_image_lane,
)
from model_registry import (
    COMPARE_MODELS,
    GEMINI_API_BASE,
    OPENAI_API_BASE,
    OPENROUTER_API_BASE,
    SLIDE_ASPECT_RATIO,
    gemini_image_size,
    is_supported_model,
    resolve_model_id,
)
from style_catalog import (
    CATALOG_CANDIDATE_VERSIONS,
    CatalogError,
    decode as decode_catalog_json,
    read_bytes as read_catalog_bytes,
    validate_candidates as validate_catalog_candidates,
)

# outline.yaml is the single source of truth; its pydantic schema + loader live
# with the presentation-creator scripts. Add that dir to the path so this skill
# parses the one schema rather than re-deriving an outline format. A sibling
# skill shares this skill directory's naming.
_SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(
    0,
    str(
        _SKILL.with_name(_SKILL.name.replace("illustrations", "presentation-creator"))
        / "scripts"
    ),
)
import outline_schema  # noqa: E402  (path appended above)

# --- Constants ---

# GEMINI_API_BASE / OPENAI_API_BASE are imported from model_registry (the single
# source of truth for vendor endpoints).
#
# The model roster, vendor aliases, and per-model attributes live in
# model_registry.py (the single source of truth). --compare uses COMPARE_MODELS
# from there; resolve_model_id() maps baked codenames (e.g. nano-banana-pro) to
# the canonical API id before dispatch.

# Per-format sizing for each vendor. The "FULL" entry is also the
# unknown-format fallback.
#   openai_size:  gpt-image-* accepts 2048x1152 (true 16:9) and
#                 1024x1536 (true 2:3 portrait).
#   imagen_aspect: Imagen :predict accepts 1:1, 9:16, 16:9, 3:4, 4:3.
#                  3:4 is closest to the IMG+TXT 2:3 anchor (Imagen
#                  has no native 2:3).
FORMAT_SIZING = {
    "FULL": {
        "openai_size": "2048x1152",
        "imagen_aspect": SLIDE_ASPECT_RATIO,
        "gemini_aspect": SLIDE_ASPECT_RATIO,
    },
    "IMG+TXT": {
        "openai_size": "1024x1536",
        "imagen_aspect": "3:4",
        "gemini_aspect": "2:3",
    },
}
OPENAI_DEFAULT_SIZE = FORMAT_SIZING["FULL"]["openai_size"]
IMAGEN_DEFAULT_ASPECT = FORMAT_SIZING["FULL"]["imagen_aspect"]


def sizing_for(slide_format):
    """Look up vendor-specific sizing for a slide format.

    Unknown / missing formats fall back to FULL (16:9 landscape) — that's
    the historical default and matches the typical deck slide.
    """
    return FORMAT_SIZING.get(slide_format, FORMAT_SIZING["FULL"])


RATE_LIMIT_DELAY = 5  # seconds between API requests

# Max seconds to spend reading secrets.json before giving up and falling back to
# env vars. A cloud-synced (e.g. iCloud) "dataless" placeholder can block the
# read syscall indefinitely while the OS tries to materialize it; without a
# bound, load_secrets() — and therefore every generate/build/edit run — hangs
# forever. Generous enough to let a present-but-slow file finish downloading.
SECRETS_READ_TIMEOUT = 10

# --- Title safe-zone policy (see skills/illustrations/references/title-overlay-rules.md) ---

VALID_SAFE_ZONES = {
    "upper_third",
    "middle_third",
    "lower_third",
    "left_half",
    "right_half",
}

DEFAULT_SAFE_ZONE_SURFACE = {
    "upper_third": "a clean uniform region at the top of the frame, drawn from the style's established backdrop",
    "middle_third": "a clean uninterrupted region at the center of the frame, framed by the subject on top and bottom",
    "lower_third": "a clean uniform region at the bottom of the frame, drawn from the style's established backdrop",
    "left_half": "a clean uniform region covering the left half of the frame, drawn from the style's established backdrop",
    "right_half": "a clean uniform region covering the right half of the frame, drawn from the style's established backdrop",
}

SAFE_ZONE_DIRECTIVE_TEMPLATE = (
    " TITLE SAFE ZONE -- CRITICAL COMPOSITION RULE: Reserve the "
    "{zone_words} of the 16:9 frame as clean uninterrupted negative "
    "space filled only with {surface}. No subjects, objects, text, "
    "props, or focal points may appear in this region. The scene's "
    "subjects must be composed entirely in the remaining portion of "
    "the frame. This negative space will carry an overlaid title."
)

# Poster-theatrical composition (see skills/illustrations/references/title-overlay-rules.md): the title
# and footer are rendered INTO the image as part of the scene, stylized in the
# deck's own visual vocabulary — not overlaid afterward. The opposite of a safe
# zone: text is integrated, no negative space is reserved.
POSTER_COMPOSITION = "poster-theatrical"

POSTER_EMBED_DIRECTIVE_TEMPLATE = (
    ' EMBEDDED TEXT -- CRITICAL COMPOSITION RULE: Render the title "{title}" '
    "as an integral, stylized part of the scene itself — {treatment} — not "
    "pasted on as a flat overlay or caption. "
    "{footer_clause}All text must be fully blended and integrated into the "
    "illustration as if it belongs there. Do NOT reserve blank negative space "
    "for a title; the text is part of the artwork."
)

# Fallback when the style anchor declares no text_treatment. The anchor's
# text_treatment (when set) makes every baked title render identically; without
# it the model picks a treatment per call, so titles drift between slides. The
# footer uses its own editorial lettering and ink directive.
DEFAULT_POSTER_TEXT_TREATMENT = (
    "painted, carved, printed, lit, woven, or sculpted into the composition in "
    "the artwork's own lettering and materials"
)

# One canonical deck-wide footer block (#474), appended verbatim to every slide
# after the scene and title so its wording never varies per slide. Its geometry
# matches the `FooterStyle` defaults in outline_schema.py. Used only when the
# model renders the footer; with `footer_style` set the footer is stamped after
# generation (footer_stamp.py) and the prompt reserves a quiet strip instead.
POSTER_FOOTER_BLOCK_TEMPLATE = (
    " FOOTER -- EXACT DECK-WIDE SPECIFICATION: {placement} "
    "single-line footer with the exact literal text {footer}. {styling} "
    "Preserve capitalization and spelling exactly. Do not render any other footer text."
)
DEFAULT_POSTER_FOOTER_PLACEMENT = "Along the extreme bottom edge, render one centered"
DEFAULT_POSTER_FOOTER_STYLING = (
    "Use the same sober sans-serif type treatment on every slide: medium weight, "
    "small but clearly legible, off-white ink, no outline, no drop shadow, no "
    "box, no icon, no logo, no decorative breaks, no perspective distortion, and "
    "no wrapping. Keep one consistent baseline 3.8% above the lower edge. The "
    "footer must occupy approximately 82% of the slide width and must look like "
    "stable editorial page furniture, not part of the scene."
)
POSTER_FOOTER_STRIP_TEMPLATE = (
    " FOOTER STRIP -- CRITICAL COMPOSITION RULE: Keep the bottom {strip:.0f}% of "
    "the frame free of any text, lettering, logos, signage and fine detail; "
    "continue the scene's ground there quietly in an even tone. A footer is "
    "added to that strip afterwards."
)
SCENE_TEXT_LIMIT = (
    " Stamps, seals, signage, and form fields are text, including when they "
    "appear on props or in the background. The only legible text allowed is "
    "the declared title, declared labels, footer, and corner marking that this "
    "slide explicitly asks you to draw."
)
POSTER_NO_INVENTED_TEXT = (
    SCENE_TEXT_LIMIT
    + " Leave writing surfaces blank or use only these declared strings."
)

_VERSION_RE = re.compile(r"-v(\d+)\.\w+$")  # match file basenames only

_cli_vault_path = None  # set by main() from --vault arg


# --- Model Family Dispatch ---


def model_family(model_name):
    """Classify a model into a vendor family for endpoint dispatch.

    Families:
        - "openai" — gpt-image-* (OpenAI /images/generations + /images/edits)
        - "imagen" — imagen-* (Google /v1beta/models/<m>:predict)
        - "gemini" — everything else, currently gemini-* and nano-banana-*
          (Google /v1beta/models/<m>:generateContent)
    """
    name = model_name.lower()
    if name.startswith("gpt-image"):
        return "openai"
    if name.startswith("imagen"):
        return "imagen"
    return "gemini"


def family_key_name(family):
    """Map a model family to the secrets.json key name it requires.

    Imagen and Gemini both authenticate with the Google AI Studio key.
    """
    if family == "openai":
        return "openai"
    return "gemini"


# --- Outline Parsing ---


def _collapse_anchor(text):
    """Collapse a (possibly multi-line) anchor block into one prompt-ready line."""
    return " ".join(text.split())


def parse_outline(path):
    """Project outline.yaml onto the view the generator needs.

    outline.yaml is the single source of truth (schema + loader in
    skills/presentation-creator/scripts/outline_schema.py). The generated
    `.md` artifacts are never read here. Returns:

        dict with keys:
            model: str | None — baked illustration model (style_anchor.model)
            anchors: dict[str, str] — format token ("FULL"/"IMG+TXT") → anchor,
                with the deck-wide `conventions` rules folded in (see below)
            conventions: str | None — the raw deck-wide convention rules
            slides: list[dict] — prompt-bearing slides only, each with
                slide_num, title, format, prompt, and optional safe_zone /
                text / title_free / builds / reference_images (`title_free`
                marks an explicit `text_overlay: "none"`; see
                poster_title_text; `reference_images` holds absolute paths)
            composition: str | None — "poster-theatrical" or None (standard)
            embedded_footer: str | None — poster-theatrical baked footer
            footer_treatment: str | None — styling for the model-rendered footer
            title_cap_height_pct / footer_cap_height_pct: optional poster text size
            style_references: list[str] — absolute deck reference image paths
            text_treatment: str | None — anchor's baked-text rendering style

    Build steps map to the generator's backwards-chaining view: each step's
    `description` is the `erase` prompt (additive `desc` stays human-facing in
    slides.md), and `is_full` marks the final step (a copy of the base image).
    A non-final step with no `erase` prompt becomes an empty description, which
    --build flags as missing its mandatory "Keep ..." clause.

    Uses the partial loader: the illustrations skill reads the outline in Phase 2
    (style strategy, before the deck is complete) as well as Phase 5, so it must
    not require the full-deck invariants (big-idea singleton, slide budget,
    callback pairing) that only hold once authoring finishes.
    """
    outline = outline_schema.load_outline_partial(path)
    anchor = outline.style_anchor
    talk_dir = os.path.dirname(os.path.abspath(path))

    # `conventions` holds the deck-wide, generation-relevant style rules
    # (palette constraints, sequential numbering, recurring motifs — see
    # strategy.md Step 9). It is a REQUIRED style_anchor field, but it only
    # earns its keep if it reaches the model on every slide, so fold it into
    # each per-format anchor: the `[STYLE ANCHOR]` token then expands to
    # "<format anchor> <conventions>". Parsing it but never injecting it was
    # issue #83's silent-drop failure (strict-grayscale / numbering rules that
    # "existed" in the outline yet never reached generation).
    conventions = _collapse_anchor(anchor.conventions) if anchor else ""

    def _anchor_with_conventions(text):
        text = _collapse_anchor(text)
        return f"{text} {conventions}".strip() if conventions else text

    result = {
        "model": anchor.model if anchor else None,
        "anchors": {
            "FULL": _anchor_with_conventions(anchor.full),
            "IMG+TXT": _anchor_with_conventions(anchor.imgtxt),
        }
        if anchor
        else {},
        "conventions": conventions or None,
        "slides": [],
        "composition": (
            anchor.composition.value if anchor and anchor.composition else None
        ),
        "embedded_footer": anchor.embedded_footer if anchor else None,
        "footer_treatment": anchor.footer_treatment if anchor else None,
        "title_cap_height_pct": anchor.title_cap_height_pct if anchor else None,
        "footer_cap_height_pct": anchor.footer_cap_height_pct if anchor else None,
        "style_references": [
            str(outline_schema.reference_image_path(entry, talk_dir))
            for entry in (anchor.style_references if anchor else [])
        ],
        "footer_style": (
            anchor.footer_style.model_dump() if anchor and anchor.footer_style else None
        ),
        "text_treatment": anchor.text_treatment if anchor else None,
    }

    for slide in outline.slides:
        if not slide.image_prompt:
            continue
        slide_data = {
            "slide_num": slide.n,
            "title": slide.title,
            "format": slide.format.value,
            "prompt": slide.image_prompt.strip(),
        }
        if slide.labels:
            slide_data["labels"] = [label.model_dump() for label in slide.labels]
        if slide.label_licence is not None:
            slide_data["label_licence"] = slide.label_licence
        if slide.safe_zone:
            slide_data["safe_zone"] = {
                "zone": slide.safe_zone.zone.value,
                "surface": slide.safe_zone.surface,
            }
        text = (slide.text_overlay or "").strip()
        if text.lower() == "none":
            # The explicit image-only sentinel, kept distinct from an absent
            # overlay: only an absent one falls back to the slide's title.
            slide_data["title_free"] = True
        elif text:
            slide_data["text"] = text
        if slide.reference_images:
            # The loader already proved each one exists and decodes.
            slide_data["reference_images"] = [
                str(outline_schema.reference_image_path(entry, talk_dir))
                for entry in slide.reference_images
            ]
        if slide.builds:
            max_step = max(b.step for b in slide.builds)
            steps = [
                {
                    "step": b.step,
                    "description": b.erase or "",
                    "is_full": slide.master is None and b.step == max_step,
                    **({"frame": b.frame} if b.frame is not None else {}),
                    # Normalized [x0, y0, x1, y1] erase box, or None. Drives the
                    # masked/composited edit path that keeps a static background
                    # pixel-stable across build frames (#90).
                    "erase_region": (list(b.erase_region) if b.erase_region else None),
                }
                for b in sorted(slide.builds, key=lambda b: b.step)
            ]
            slide_data["builds"] = {"count": len(steps), "steps": steps}
            if slide.master:
                slide_data["master"] = slide.master.model_dump()
        result["slides"].append(slide_data)

    return result


def resolve_prompt(prompt, slide_format, anchors):
    """Replace [STYLE ANCHOR] token with the actual anchor text for the format."""
    if "[STYLE ANCHOR]" not in prompt:
        return prompt

    # Try the slide's format first, then fall back to first available anchor
    anchor = anchors.get(slide_format)
    if not anchor and anchors:
        anchor = next(iter(anchors.values()))
    if not anchor:
        print(f"  WARNING: No style anchor found for format '{slide_format}'")
        return prompt.replace("[STYLE ANCHOR].", "").replace("[STYLE ANCHOR]", "")

    return prompt.replace("[STYLE ANCHOR]", anchor)


def apply_safe_zone_directive(prompt, safe_zone):
    """Append the SAFE ZONE directive to a prompt when safe_zone is set.

    See skills/illustrations/references/title-overlay-rules.md for the policy. Idempotent: if the
    prompt already contains a TITLE SAFE ZONE block, it is replaced.

    Safe zone presence is the signal — apply-illustrations-to-deck.py
    treats any slide with a `Safe zone:` line as FULL/title-overlay
    regardless of the `Format:` token (Safe zone takes precedence, see
    apply-illustrations-to-deck.py's `parse_img_txt_slides()` which
    excludes slides whose block also contains a Safe zone line). The
    generator mirrors that: when Safe zone is present, the slide is
    rendered as FULL and the directive is unconditionally applied.
    Callers also override per-format sizing to FULL whenever Safe zone
    is set — see `effective_slide_format()` and the `eff_format` use
    in each run_* call.
    """
    if not safe_zone:
        return prompt
    zone = safe_zone["zone"]
    if zone not in VALID_SAFE_ZONES:
        return prompt
    surface = safe_zone.get("surface") or DEFAULT_SAFE_ZONE_SURFACE[zone]
    if "TITLE SAFE ZONE" in prompt:
        prompt = prompt.split("TITLE SAFE ZONE", 1)[0].rstrip()
    directive = SAFE_ZONE_DIRECTIVE_TEMPLATE.format(
        zone_words=zone.replace("_", " "),
        surface=surface,
    )
    return prompt + directive


def poster_title_text(slide):
    """The title a poster-theatrical slide embeds, or None for a title-free plate.

    `text_overlay: "none"` (any case) embeds no title; the footer is still
    directed by apply_poster_embed_directive. An absent or empty text_overlay
    keeps the compatibility fallback to the slide's `title`.
    """
    if slide.get("title_free"):
        return None
    return slide.get("text") or slide["title"]


def apply_poster_embed_directive(
    prompt,
    title_text,
    footer_text,
    text_treatment=None,
    footer_style=None,
    *,
    footer_treatment=None,
    title_cap_height_pct=None,
    footer_cap_height_pct=None,
    scene_text_rule="",
):
    """Append the poster-theatrical EMBEDDED TEXT directive to a prompt.

    Used when the deck's composition is poster-theatrical: the title (and, when
    present, the footer) are rendered into the image as a stylized part of the
    scene rather than overlaid afterward. The inverse of a safe zone — no
    negative space is reserved. See skills/illustrations/references/title-overlay-rules.md.

    `text_treatment` is the style anchor's per-deck rendering directive (how
    baked titles look). Passing the same value on every slide keeps titles
    visually consistent. When None, a generic treatment is used.

    The footer follows the title: the canonical deck-wide block when the model
    renders it using `footer_treatment` if supplied, or, with `footer_style`,
    a reserved quiet strip and no footer text at all. Both close with the
    no-invented-text instruction. Idempotent: an existing EMBEDDED TEXT block,
    and everything appended after it, is replaced.
    """
    # The footer is directed whether or not the slide has a title to embed:
    # a stamped footer's quiet strip, or the canonical model-rendered block.
    text_rule = scene_text_rule or POSTER_NO_INVENTED_TEXT
    if not title_text and not footer_text:
        return prompt if prompt.endswith(text_rule) else prompt + text_rule
    # Each directive block this function appends, so a rerun replaces them all.
    for marker in ("EMBEDDED TEXT", "FOOTER STRIP", "FOOTER -- EXACT"):
        if marker in prompt:
            prompt = prompt.split(marker, 1)[0].rstrip()
    directive = ""
    if title_text:
        # The directive wraps the title/footer in double quotes; normalize any
        # embedded double quotes to single so a title like He said "Hi" doesn't
        # produce ambiguous nested quotes that degrade model compliance.
        title = title_text.replace('"', "'")
        treatment = (text_treatment or "").strip() or DEFAULT_POSTER_TEXT_TREATMENT
        directive = POSTER_EMBED_DIRECTIVE_TEMPLATE.format(
            title=title,
            treatment=treatment,
            footer_clause="",
        )
        if title_cap_height_pct is not None:
            directive += (
                f" Give the title a cap height of about {title_cap_height_pct:g}% "
                "of the frame height."
            )
    if footer_text and footer_style is not None:
        directive += POSTER_FOOTER_STRIP_TEMPLATE.format(
            strip=reserved_strip_pct(footer_text, footer_style)
        )
    elif footer_text:
        # Verbatim: a JSON string delimits the footer and escapes its quotes
        # without changing a character of it.
        directive += POSTER_FOOTER_BLOCK_TEMPLATE.format(
            footer=json.dumps(footer_text, ensure_ascii=False),
            placement="Render one"
            if footer_treatment
            else DEFAULT_POSTER_FOOTER_PLACEMENT,
            styling=(
                f"No wrapping. Footer treatment: {footer_treatment.rstrip('.')}."
                if footer_treatment
                else DEFAULT_POSTER_FOOTER_STYLING
            ),
        )
        if footer_cap_height_pct is not None:
            directive += (
                f" Give the footer a cap height of about {footer_cap_height_pct:g}% "
                "of the frame height."
            )
    return prompt + directive + text_rule


# Style anchors are injected into EVERY slide's prompt, so anything in them
# renders on every slide. The anchor must stay STYLE-ONLY (medium, palette,
# rendering, lettering, recurring-character conventions — see Style-Anchor
# Discipline in skills/illustrations/references/illustration-rules.md). This directive is the
# generation-time backstop: it tells the model to render only what THIS slide's
# scene describes, so deck-wide "page furniture" (parts inventories, step
# strips, numbered stations, exploded diagrams, stray callouts) — which reads
# like a style convention in document/instruction-page aesthetics but is
# actually per-slide content — can't cross-contaminate every slide. See #87.
COMPOSE_ONLY_DIRECTIVE = (
    " COMPOSE ONLY THE SCENE -- CRITICAL COMPOSITION RULE: Render only the "
    "subjects and objects this slide's scene names. Do NOT add instruction-page "
    "furniture (parts inventories, step strips, numbered stations, exploded "
    "assembly diagrams, callouts) or elements drawn from other slides unless "
    "this scene explicitly asks for them."
)
COMPOSE_ONLY_WITH_SCENE_TEXT = (
    " COMPOSE ONLY THE SCENE -- CRITICAL COMPOSITION RULE: Render only the "
    "subjects and objects this slide's scene names. Treat declared labels and "
    "any licensed text elements as part of the scene. Keep them associated "
    "with things already in the scene. Do not add objects, "
    "deck-wide decorative elements, or elements from other slides."
)


def apply_compose_only_directive(prompt, *, scene_text=False):
    """Append the style-only COMPOSE ONLY guard to a fresh-generation prompt.

    Keeps the always-injected style anchor from leaking per-slide content /
    page-furniture onto every slide. Applied to fresh generation (generate /
    style-explore / compare), not to erase-only edits — those carry their own
    "DO NOT add any new elements" suffix.

    Idempotent without ever discarding caller text: we test for our exact
    appended directive, not the bare phrase, so a speaker prompt that happens to
    contain the words "COMPOSE ONLY THE SCENE" keeps all of its content (and the
    safe-zone / poster directives appended before this) instead of being
    truncated at the phrase.
    """
    directive = COMPOSE_ONLY_WITH_SCENE_TEXT if scene_text else COMPOSE_ONLY_DIRECTIVE
    if directive in prompt:
        return prompt
    return prompt + directive


def _scene_text_rule(slide):
    licence = slide.get("label_licence")
    if licence:
        elements, pronoun = ("element", "it") if licence == 1 else ("elements", "them")
        return (
            SCENE_TEXT_LIMIT + f" The slide's licence also permits up to "
            f"{licence} small style-native text {elements} on things already in "
            f"this scene. Keep {pronoun} outside the title. Add no new objects. "
            "Leave writing surfaces blank or use only declared strings and these "
            "licensed text elements."
        )
    return POSTER_NO_INVENTED_TEXT


def _append_declared_labels(prompt, slide):
    labels = slide.get("labels", [])
    if not labels:
        return prompt
    prompt += (
        "\nThis slide explicitly requests these verbatim labels. Place each one "
        "on or point it at the named thing already in the scene. Keep each label "
        "outside the title."
    )
    for label in labels:
        prompt += f"\nOn or pointing to {label['object']}:\n{label['text']}"
    return prompt + "\n"


# A slide's `reference_images` are photos of a real person the scene depicts.
# Framed as graphic composition, never as face-preservation demands: assertive
# preservation wording on a real-person photo trips vendor safety filters
# (skills/illustrations/references/thumbnail-generation-rules.md §6). The photo guides likeness only; the
# scene and the style anchor decide what is drawn and how.
LIKENESS_REFERENCE_DIRECTIVE = (
    " LIKENESS REFERENCE -- COMPOSITION NOTE: The attached reference photo(s) "
    "show the person this scene depicts. Use them only as a guide to that "
    "person's facial likeness, so the illustrated person is recognizable by the "
    "face, hair, beard and glasses the photos show. The scene description above "
    "decides their pose, clothing, props and setting. Render the person and the "
    "whole scene in this slide's illustration style and medium described above. "
    "This is a new illustration, not a photo composite: do not paste in, trace "
    "or reproduce the photos, their background, lighting, framing or "
    "photographic texture."
)


def apply_likeness_directive(prompt):
    """Append the likeness-reference note for a slide that sends photos.

    Fresh generation only, before the COMPOSE ONLY guard. Idempotent: the exact
    directive is tested, so caller text is never truncated.
    """
    if LIKENESS_REFERENCE_DIRECTIVE in prompt:
        return prompt
    return prompt + LIKENESS_REFERENCE_DIRECTIVE


def _slide_prompt_and_references(outline, slide):
    """Compose the fresh-slide request shared by generation and comparison."""
    poster = outline.get("composition") == POSTER_COMPOSITION
    fmt = (
        "FULL"
        if poster
        else effective_slide_format(slide["format"], slide.get("safe_zone"))
    )
    prompt = resolve_prompt(slide["prompt"], fmt, outline["anchors"])
    scene_text_rule = _scene_text_rule(slide)
    if poster:
        prompt = apply_poster_embed_directive(
            prompt,
            poster_title_text(slide),
            outline.get("embedded_footer"),
            outline.get("text_treatment"),
            outline.get("footer_style"),
            footer_treatment=outline.get("footer_treatment"),
            title_cap_height_pct=outline.get("title_cap_height_pct"),
            footer_cap_height_pct=outline.get("footer_cap_height_pct"),
            scene_text_rule=scene_text_rule,
        )
    else:
        prompt = (
            apply_safe_zone_directive(prompt, slide.get("safe_zone")) + scene_text_rule
        )
    prompt = _append_declared_labels(prompt, slide)

    likeness = slide.get("reference_images", [])
    style = outline.get("style_references", [])
    if likeness and style:
        prompt += (
            f" Attachment order: the first {len(likeness)} for likeness, "
            f"followed by {len(style)} deck style reference(s)."
        )
    if likeness:
        prompt = apply_likeness_directive(prompt)
    if style:
        subject = (
            "The attached reference image is another slide from this same deck."
            if len(style) == 1
            else "The attached reference images are other slides from this same deck."
        )
        source = "it" if len(style) == 1 else "them"
        prompt += (
            f" {subject} Match {'its' if len(style) == 1 else 'their'} drawing style "
            f"and paper, draw any recurring characters exactly as they appear in {source}"
        )
        footer_style = outline.get("footer_style")
        if poster and outline.get("embedded_footer") and footer_style is None:
            prompt += (
                f", and copy {'its' if len(style) == 1 else 'their'} footer exactly: "
                "same text, typeface, size, colour, alignment and position. "
                "Only the scene and title change."
            )
        else:
            prompt += f". Do not render any footer or other text from {source}."
            if poster and footer_style is not None:
                prompt += (
                    " Keep the reserved footer strip clear for the stamped footer."
                )
    prompt = apply_compose_only_directive(
        prompt, scene_text=bool(slide.get("labels") or slide.get("label_licence"))
    )
    return prompt, fmt, [*likeness, *style]


def effective_slide_format(slide_format, safe_zone):
    """Resolve the format that should drive vendor sizing.

    apply-illustrations-to-deck.py treats `Safe zone:` presence as the
    FULL/title-overlay signal regardless of the Format token, so the
    generator must size accordingly — a 2:3 portrait can't host a 16:9
    safe zone meaningfully. Returns "FULL" whenever safe_zone is set;
    otherwise returns the declared slide_format unchanged.
    """
    if safe_zone:
        return "FULL"
    return slide_format


# --- Slide Number Selection ---


def parse_slide_selection(args, available_slides, output_dir):
    """Parse CLI slide selection into a list of slide numbers.

    Args:
        args: list of CLI arguments after the outline path
        available_slides: list of slide dicts from parse_outline
        output_dir: path to illustrations/ directory

    Returns:
        list of slide numbers to generate
    """
    all_nums = [s["slide_num"] for s in available_slides]

    if not args or args[0] == "all":
        return all_nums

    if args[0] == "remaining":
        existing = set()
        for pattern in [os.path.join(output_dir, f"slide-{n:02d}.*") for n in all_nums]:
            existing.update(
                int(m.group(1))
                for f in glob.glob(pattern)
                if (m := re.search(r"slide-(\d+)", f))
            )
        return [n for n in all_nums if n not in existing]

    # Explicit numbers: "2 5 9" or "2-10"
    selected = set()
    for arg in args:
        if "-" in arg and not arg.startswith("-"):
            start, end = arg.split("-", 1)
            selected.update(range(int(start), int(end) + 1))
        else:
            selected.add(int(arg))

    return sorted(n for n in selected if n in all_nums)


# --- File Helpers ---


def _gemini_geometry(slide_format, model, options):
    override = options.gemini_image_size if options else None
    return sizing_for(slide_format)["gemini_aspect"], gemini_image_size(model, override)


def _geometry_receipt(image_path):
    path = Path(image_path)
    return path.with_name(f".{path.name}.gemini-geometry.json")


_GEOMETRY_RECEIPT_VERSION = 1


def _record_base_geometry(image_path, image_bytes, geometry):
    """Retain the generation request for a later, separate --build run."""
    receipt = _geometry_receipt(image_path)
    temp = receipt.with_name(f"{receipt.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(
            json.dumps(
                {
                    "schema_version": _GEOMETRY_RECEIPT_VERSION,
                    "sha256": hashlib.sha256(image_bytes).hexdigest(),
                    "geometry": geometry,
                }
            ),
            encoding="utf-8",
        )
        temp.replace(receipt)
    finally:
        temp.unlink(missing_ok=True)


def _read_base_geometry(image_path, image_bytes=None):
    """Use the receipt only while it describes the bytes used for the build."""
    path = _geometry_receipt(image_path)
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
        version = receipt.get("schema_version") if isinstance(receipt, dict) else None
        if type(version) is not int or version != _GEOMETRY_RECEIPT_VERSION:
            raise ValueError("unsupported schema_version (expected integer 1)")
        aspect, size = receipt["geometry"]
        if aspect not in {
            sizing["gemini_aspect"] for sizing in FORMAT_SIZING.values()
        } or size not in (None, "1K", "2K", "4K"):
            raise ValueError("invalid geometry")
        if image_bytes is None:
            image_bytes = Path(image_path).read_bytes()
        if receipt["sha256"] == hashlib.sha256(image_bytes).hexdigest():
            return aspect, size
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(
            f"  WARNING: Ignoring geometry receipt {path}: {exc}. "
            "Using outline format and build image-size settings.",
            file=sys.stderr,
        )
    return None


def find_base_image(output_dir, slide_num):
    """Find the unversioned base image for a slide, or None."""
    for ext in EXT_MIME_MAP:
        candidate = os.path.join(output_dir, f"slide-{slide_num:02d}{ext}")
        if os.path.isfile(candidate):
            return candidate
    return None


def select_edit_input(output_dir, slide_num, source=None):
    """Pick the image --edit / --fix starts from, or exit with an error.

    The default is the promoted base image, the same one --build uses.
    `source` (from --from) names an experiment to work on instead. Versioned
    files newer than the base are reported on stderr so the choice is visible.
    """
    if source is not None:
        if not os.path.isfile(source):
            print(f"ERROR: --from image not found: {source}", file=sys.stderr)
            sys.exit(1)
        return source
    base = find_base_image(output_dir, slide_num)
    if not base:
        print(
            f"ERROR: No base image slide-{slide_num:02d} found in {output_dir}/. "
            "Generate or promote the base image first, or pass --from PATH.",
            file=sys.stderr,
        )
        sys.exit(1)
    base_mtime = os.path.getmtime(base)
    newer = sorted(
        os.path.basename(f)
        for f in glob.glob(os.path.join(output_dir, f"slide-{slide_num:02d}-v*.*"))
        if _VERSION_RE.search(os.path.basename(f))
        and os.path.splitext(f)[1].lower() in EXT_MIME_MAP
        and os.path.isfile(f)
        and os.path.getmtime(f) > base_mtime
    )
    if newer:
        print(
            f"WARNING: {', '.join(newer)} newer than {os.path.basename(base)}; "
            "editing the base image. Pass --from PATH to edit an experiment.",
            file=sys.stderr,
        )
    return base


def final_build_dest(builds_dir, slide_num, final_step, source_path):
    """Compose the final-build destination path, preserving the source extension.

    The final build step is a verbatim copy of the slide's base image —
    keeping its extension matters because base images may be .jpg / .png /
    .webp depending on the generating vendor.
    """
    src_ext = os.path.splitext(source_path)[1].lower() or ".jpg"
    return os.path.join(
        builds_dir, f"slide-{slide_num:02d}-build-{final_step:02d}{src_ext}"
    )


def _has_keep_clause(description):
    """True if the description has a positive "Keep <target>" sentence.

    The bare token `keep` is not enough — "Do not keep Panel 3" is a removal,
    not a preservation. Split on sentence boundaries and require a sentence that
    *begins* with "Keep" followed by a target, matching the documented
    "Keep the [X]." format and rejecting negated/non-clause wording.
    """
    return any(
        re.match(r"\s*keep\s+\S", sentence, re.IGNORECASE)
        for sentence in re.split(r"[.!?]+", description)
    )


def steps_missing_keep_clause(edit_steps):
    """Build erase steps lacking a positive "Keep <target>" preservation clause.

    Component #3 of the Edit Prompt Safety rule. An erase step with no Keep
    clause lets the model silently retain the element meant to be erased, so
    the build chain emits visually identical stages. Returns the offending
    steps (empty list means every step is compliant).
    """
    return [s for s in edit_steps if not _has_keep_clause(s["description"])]


def next_version(output_dir, slide_num):
    """Find the next available version number for a slide."""
    existing = glob.glob(os.path.join(output_dir, f"slide-{slide_num:02d}-v*.*"))
    if not existing:
        return 2
    versions = [
        int(m.group(1))
        for f in existing
        if (m := _VERSION_RE.search(os.path.basename(f)))
    ]
    return max(versions, default=1) + 1


def mime_to_ext(mime_type):
    """Convert MIME type to file extension."""
    return MIME_EXTENSIONS.get(mime_type, (".png",))[0]


def ext_to_mime(ext):
    """Convert file extension to MIME type."""
    return EXT_MIME_MAP.get(ext.lower(), "image/jpeg")


# --- Shared Setup ---


def _read_file_with_timeout(path, timeout):
    """Read a file's bytes, abandoning the read if it overruns `timeout` seconds.

    A cloud-synced (e.g. iCloud) "dataless" placeholder can block the read
    syscall indefinitely while the OS tries to materialize it, so a plain
    open().read() would hang forever. The read runs on a daemon thread; if it
    doesn't finish in time we raise TimeoutError and let the caller fall back.
    The abandoned thread stays blocked but is a daemon, so it never holds up
    process exit. (A thread, not signal.alarm: signals only fire on the main
    thread and aren't portable.)

    Returns the file bytes, or raises TimeoutError / the underlying OSError.
    """
    result = {}

    def _worker():
        try:
            with open(path, "rb") as f:
                result["data"] = f.read()
        except OSError as e:  # propagate to the caller's thread below
            result["error"] = e

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"reading {path} timed out after {timeout}s")
    if "error" in result:
        raise result["error"]
    return result["data"]


def load_secrets(vault_path=None):
    """Load API keys from vault secrets.json with env-var fallbacks.

    Resolution order per vendor:
        1. {vault}/secrets.json → gemini.api_key / openai.api_key
        2. GEMINI_API_KEY / OPENAI_API_KEY env vars

    The opt-in OpenRouter gateway follows the same pattern:
    openrouter.api_key, then OPENROUTER_API_KEY.

    Returns:
        tuple (keys_dict, secrets_path) where keys_dict maps
        "gemini" / "openai" / "openrouter" → key string or None.
    """
    keys: dict[str, str | None] = {"gemini": None, "openai": None, "openrouter": None}

    if vault_path is None:
        vault_path = _cli_vault_path
    if vault_path is None:
        vault_path = os.path.expanduser("~/.claude/rhetoric-knowledge-vault")
    secrets_path = os.path.join(vault_path, "secrets.json")

    if os.path.isfile(secrets_path):
        try:
            raw = _read_file_with_timeout(secrets_path, SECRETS_READ_TIMEOUT)
            secrets = json.loads(raw.decode("utf-8"))
            keys["gemini"] = secrets.get("gemini", {}).get("api_key") or None
            keys["openai"] = secrets.get("openai", {}).get("api_key") or None
            keys["openrouter"] = secrets.get("openrouter", {}).get("api_key") or None
        except TimeoutError:
            print(
                f"WARNING: reading {secrets_path} timed out after "
                f"{SECRETS_READ_TIMEOUT}s; falling back to environment "
                "variables. A cloud-synced (e.g. iCloud) 'dataless' placeholder "
                "can block until it downloads — open the file once to "
                "materialize it, or set GEMINI_API_KEY / OPENAI_API_KEY.",
                file=sys.stderr,
            )
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            print(
                f"WARNING: {secrets_path} is not valid JSON ({e}); "
                "falling back to environment variables. Fix the file or "
                "delete it to silence this warning.",
                file=sys.stderr,
            )
        except OSError as e:
            print(
                f"WARNING: {secrets_path} could not be read ({e}); "
                "falling back to environment variables. Check file "
                "permissions.",
                file=sys.stderr,
            )

    if not keys["gemini"]:
        keys["gemini"] = os.environ.get("GEMINI_API_KEY") or None
    if not keys["openai"]:
        keys["openai"] = os.environ.get("OPENAI_API_KEY") or None
    if not keys["openrouter"]:
        keys["openrouter"] = os.environ.get("OPENROUTER_API_KEY") or None

    return keys, secrets_path


def _require_keys_for_families(keys, families, secrets_path):
    """Verify keys needed for the given model families are present.

    Exits with an actionable per-vendor message if any required key
    is missing.
    """
    needed = {family_key_name(f) for f in families}
    missing = sorted(k for k in needed if not keys.get(k))
    if not missing:
        return

    print("ERROR: Missing API key(s) for the model(s) you're using.")
    secrets_exists = os.path.isfile(secrets_path)
    for k in missing:
        if k == "gemini":
            print()
            print("  Gemini and Imagen models need a Google AI Studio key.")
            print("  Get one at: https://aistudio.google.com/app/apikey")
            if secrets_exists:
                print(f"  Add to {secrets_path}:")
                print('    "gemini": {"api_key": "YOUR_KEY"}')
            else:
                print(f"  Create {secrets_path}:")
                print(
                    f'    echo \'{{"gemini": {{"api_key": "YOUR_KEY"}}}}\' > {secrets_path}'
                )
                print(f"    chmod 600 {secrets_path}")
            print("  Or set the GEMINI_API_KEY environment variable.")
        elif k == "openai":
            print()
            print("  OpenAI gpt-image-* models need an OpenAI API key.")
            print("  Get one at: https://platform.openai.com/api-keys")
            if secrets_exists:
                print(f"  Add to {secrets_path}:")
                print('    "openai": {"api_key": "YOUR_KEY"}')
            else:
                print(f"  Create {secrets_path}:")
                print(
                    f'    echo \'{{"openai": {{"api_key": "YOUR_KEY"}}}}\' > {secrets_path}'
                )
                print(f"    chmod 600 {secrets_path}")
            print("  Or set the OPENAI_API_KEY environment variable.")
    sys.exit(1)


class ImageKeys:
    """Per-run credentials, loaded only after a render selects the API lane."""

    def __init__(self, vault_path=None, options=None):
        self.vault_path = vault_path
        self.options = options or ImageProviderOptions()
        self._loaded = None

    def require(self, family, lane=None):
        if self._loaded is None:
            self._loaded = load_secrets(self.vault_path)
        keys, _ = self._loaded
        key_name = "openrouter" if lane == "openrouter" else family_key_name(family)
        if not keys.get(key_name):
            variable = {
                "openai": "OPENAI_API_KEY",
                "openrouter": "OPENROUTER_API_KEY",
            }.get(key_name, "GEMINI_API_KEY")
            raise ImageLaneError(
                "image_api_key_missing",
                f"configure {key_name}.api_key in the vault secrets.json or set {variable}",
            )
        return keys


def _load_context(
    outline_path,
    require_model=True,
    vault_path=None,
    compare_mode=False,
    lane_options=None,
):
    """Parse the outline and paths without reading provider credentials.

    Compare mode may select different lanes per cell. Each API render checks only
    its own vendor key; native-only runs never read secrets.json or API keys.
    """
    keys = ImageKeys(vault_path, lane_options)
    outline = parse_outline(outline_path)

    if require_model and not outline["model"]:
        print("ERROR: No model found in outline. Add a `style_anchor.model` field")
        print("to outline.yaml.")
        sys.exit(1)

    output_dir = os.path.join(
        os.path.dirname(os.path.abspath(outline_path)), "illustrations"
    )
    return keys, outline, output_dir


# --- Gemini API ---


def _call_gemini(
    parts, model, api_key, *, aspect_ratio=SLIDE_ASPECT_RATIO, image_size=None
):
    """Send parts to the Gemini generateContent API and extract the image.

    Args:
        parts: list of content parts (text, inlineData, etc.)
        model: Gemini model name
        api_key: API key
        aspect_ratio: requested output aspect ratio
        image_size: optional Gemini output size

    Returns:
        tuple (image_bytes, mime_type) on success, or (None, error_message) on failure.
    """
    url = f"{GEMINI_API_BASE}/{model}:generateContent?key={api_key}"

    image_config = {"aspectRatio": aspect_ratio}
    if image_size is not None:
        image_config["imageSize"] = image_size
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseModalities": ["TEXT", "IMAGE"],
            "imageConfig": image_config,
        },
    }

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        return None, f"HTTP {e.code}: {error_body[:500]}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        return None, str(e)

    # Extract image from response
    try:
        for candidate in body.get("candidates", []):
            for part in candidate.get("content", {}).get("parts", []):
                if "inlineData" in part:
                    inline = part["inlineData"]
                    image_bytes = base64.b64decode(inline["data"])
                    mime_type = inline.get("mimeType", "image/png")
                    return image_bytes, mime_type
    except (KeyError, IndexError):
        pass

    return None, f"No image in response: {json.dumps(body)[:500]}"


def _call_imagen(prompt, model, api_key, aspect_ratio=IMAGEN_DEFAULT_ASPECT):
    """Send a prompt to Google's Imagen :predict endpoint.

    Imagen uses a different endpoint shape from Gemini's generateContent.
    Aspect ratio is set via the parameters block, not inferred from prompt.

    Returns:
        tuple (image_bytes, mime_type) on success, or (None, error_message) on failure.
    """
    url = f"{GEMINI_API_BASE}/{model}:predict?key={api_key}"
    payload = {
        "instances": [{"prompt": prompt}],
        "parameters": {"sampleCount": 1, "aspectRatio": aspect_ratio},
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        return None, f"HTTP {e.code}: {error_body[:500]}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        return None, str(e)

    preds = body.get("predictions", [])
    if preds and preds[0].get("bytesBase64Encoded"):
        image_bytes = base64.b64decode(preds[0]["bytesBase64Encoded"])
        mime = preds[0].get("mimeType", "image/png")
        return image_bytes, mime
    return None, f"No image in Imagen response: {json.dumps(body)[:500]}"


# --- Masked / composited edits (build static-background stability, #90) ---


def _require_pil():
    """Import Pillow lazily, exiting with an actionable message if it's absent.

    Pillow is a declared project dependency (pyproject.toml) used across the
    illustration scripts, but only the masked-edit build path needs it — the
    import stays lazy so plain generation runs on a bare stdlib environment.
    """
    try:
        from PIL import Image
    except ImportError:
        print(
            "ERROR: a build step's `erase_region` needs Pillow, which isn't "
            "importable. Install the project deps (Pillow is in pyproject.toml): "
            "pip install Pillow",
            file=sys.stderr,
        )
        sys.exit(1)
    return Image


def _region_to_pixels(region, width, height):
    """Convert a normalized [x0,y0,x1,y1] box to an integer pixel box.

    Uses floor for the top-left edge and ceil for the bottom-right so any box
    with positive normalized area maps to a crop of at least 1px per side —
    including a box flush against the right/bottom edge (e.g. x1 == 1.0), where
    rounding both edges would collapse them onto `width`/`height` and yield a
    zero-width hole (Pillow then errors / the composite crops nothing). Clamps
    to the image bounds, and as a final guard shifts a still-degenerate edge
    back by 1px so the crop is never empty.
    """
    x0, y0, x1, y1 = region
    left = max(0, min(width, math.floor(x0 * width)))
    top = max(0, min(height, math.floor(y0 * height)))
    right = max(0, min(width, math.ceil(x1 * width)))
    bottom = max(0, min(height, math.ceil(y1 * height)))
    if right <= left:
        left = max(0, min(left, width - 1))
        right = left + 1
    if bottom <= top:
        top = max(0, min(top, height - 1))
        bottom = top + 1
    return left, top, right, bottom


def build_edit_mask_png(input_path, region):
    """Build an OpenAI edit mask: transparent over `region`, opaque elsewhere.

    OpenAI /images/edits regenerates only the fully-transparent (alpha=0) area
    of the mask and leaves the rest untouched. The mask matches the input
    image's pixel dimensions. Returns PNG bytes.
    """
    Image = _require_pil()
    with Image.open(input_path) as im:
        width, height = im.size
    left, top, right, bottom = _region_to_pixels(region, width, height)
    # Fully opaque = "keep"; punch a transparent hole over the erase box, the
    # only region the model may redraw.
    mask = Image.new("RGBA", (width, height), (0, 0, 0, 255))
    hole = Image.new("RGBA", (right - left, bottom - top), (0, 0, 0, 0))
    mask.paste(hole, (left, top))
    buf = io.BytesIO()
    mask.save(buf, format="PNG")
    return buf.getvalue()


def composite_region(prior_path, new_bytes, region):
    """Paste the edited `region` from new_bytes onto the prior frame's pixels.

    Everything OUTSIDE the box is taken verbatim from the prior frame, so a
    static background stays pixel-identical across build frames; only the box is
    replaced with the (resized-to-match) edited content. This is the guarantee
    behind #90 — a maskless regeneration can drift the whole frame, but the
    composite snaps the kept region back to the source pixels. Returns
    (png_bytes, "image/png").
    """
    Image = _require_pil()
    with Image.open(prior_path) as prior_im:
        prior = prior_im.convert("RGB")
    width, height = prior.size
    with Image.open(io.BytesIO(new_bytes)) as new_im:
        new = new_im.convert("RGB")
        # The vendor may return a different geometry than the prior frame;
        # align before cropping so the box lands on the same content.
        if new.size != prior.size:
            new = new.resize(prior.size)
    left, top, right, bottom = _region_to_pixels(region, width, height)
    out = prior.copy()
    out.paste(new.crop((left, top, right, bottom)), (left, top))
    buf = io.BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue(), "image/png"


# --- OpenAI API ---


def _multipart_body(fields, files):
    """Build a multipart/form-data body. Returns (bytes, boundary)."""
    boundary = "----GenIllustBnd" + uuid.uuid4().hex
    body = bytearray()
    for k, v in fields.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode()
        body += str(v).encode("utf-8")
        body += b"\r\n"
    for name, filename, mime, content in files:
        body += f"--{boundary}\r\n".encode()
        body += (
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
        ).encode()
        body += f"Content-Type: {mime}\r\n\r\n".encode()
        body += content
        body += b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return bytes(body), boundary


def _extract_openai_image(body):
    """Pull image bytes + mime from an OpenAI Images API response body."""
    data_arr = body.get("data", [])
    if not data_arr:
        return None, f"No data in OpenAI response: {json.dumps(body)[:500]}"
    first = data_arr[0]
    if first.get("b64_json"):
        return base64.b64decode(first["b64_json"]), "image/png"
    if first.get("url"):
        try:
            with urllib.request.urlopen(first["url"], timeout=120) as r:
                return r.read(), "image/png"
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            return None, f"Failed to fetch image URL: {e}"
    return (
        None,
        f"OpenAI response has neither b64_json nor url: {json.dumps(first)[:500]}",
    )


def _call_openai_generate(prompt, model, api_key, size=OPENAI_DEFAULT_SIZE):
    """Call OpenAI /images/generations to produce a fresh image."""
    url = f"{OPENAI_API_BASE}/images/generations"
    payload = {
        "model": model,
        "prompt": prompt,
        "size": size,
        "quality": "high",
        "n": 1,
        # gpt-image-* models return base64 by default and reject the
        # legacy `response_format` parameter (that's a DALL-E knob).
        # The url-branch in _extract_openai_image stays as a defensive
        # fallback in case future model versions change the default.
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        return None, f"HTTP {e.code}: {error_body[:500]}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        return None, str(e)

    return _extract_openai_image(body)


def _call_openrouter_generate(prompt, model, api_key, aspect_ratio, resolution=None):
    """Call OpenRouter POST /images for a fresh image (opt-in gateway lane).

    `model` is the namespaced slug (e.g. google/gemini-nano-banana-2.1).
    `resolution` carries the Gemini output size the direct API would request.
    """
    payload = {"model": model, "prompt": prompt, "aspect_ratio": aspect_ratio, "n": 1}
    if resolution is not None:
        payload["resolution"] = resolution
    req = urllib.request.Request(
        f"{OPENROUTER_API_BASE}/images",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        return None, f"HTTP {e.code}: {error_body[:500]}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        return None, str(e)
    data_arr = body.get("data") or []
    first = data_arr[0] if data_arr else None
    if not isinstance(first, dict) or not first.get("b64_json"):
        return None, f"No image in OpenRouter response: {json.dumps(body)[:500]}"
    try:
        image = base64.b64decode(first["b64_json"])
    except ValueError as e:
        return None, f"Invalid base64 in OpenRouter response: {e}"
    return image, first.get("media_type") or "image/png"


def _call_openai_edit(
    input_paths,
    prompt,
    model,
    api_key,
    size=OPENAI_DEFAULT_SIZE,
    mask_png=None,
    *,
    style_reference_bytes=None,
):
    """Call OpenAI /images/edits with one or more input images.

    One image goes in the `image` field, the edit shape the builds use; two or
    more repeat the `image[]` array field. When `mask_png` is given (a PNG
    matching the image dimensions), only its fully-transparent region is
    regenerated and the rest is preserved — the build static-background fix (#90).
    """
    field = "image" if len(input_paths) == 1 else "image[]"
    files = []
    for input_path in input_paths:
        image_bytes = _reference_bytes(input_path, style_reference_bytes)
        ext = os.path.splitext(input_path)[1].lower()
        files.append(
            (field, os.path.basename(input_path), ext_to_mime(ext), image_bytes)
        )
    if mask_png is not None:
        files.append(("mask", "mask.png", "image/png", mask_png))
    body, boundary = _multipart_body(
        # gpt-image-* returns base64 by default; do not send
        # `response_format` (legacy DALL-E knob; gpt-image-* 400s on it).
        fields={
            "model": model,
            "prompt": prompt,
            "size": size,
            "quality": "high",
            "n": "1",
        },
        files=files,
    )
    url = f"{OPENAI_API_BASE}/images/edits"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    }
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=500) as resp:
            resp_body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        error_body = e.read().decode("utf-8", errors="replace")
        return None, f"HTTP {e.code}: {error_body[:500]}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
        return None, str(e)

    return _extract_openai_image(resp_body)


# --- Vendor-Agnostic Dispatchers ---


def _reference_bytes(path, style_reference_bytes):
    if style_reference_bytes is not None and path in style_reference_bytes:
        return style_reference_bytes[path]
    return Path(path).read_bytes()


def _inline_image_part(path, style_reference_bytes=None):
    """One Gemini generateContent part carrying a local image as inline data."""
    data = base64.b64encode(_reference_bytes(path, style_reference_bytes)).decode(
        "utf-8"
    )
    mime = ext_to_mime(os.path.splitext(path)[1].lower())
    return {"inlineData": {"mimeType": mime, "data": data}}


def generate_image(
    prompt,
    model,
    keys,
    slide_format=None,
    reference_images=(),
    *,
    style_reference_bytes=None,
):
    """Generate a fresh image via the appropriate vendor endpoint.

    Args:
        prompt: text prompt
        model: model name (dispatch is by name prefix — see model_family)
        keys: dict from load_secrets() — {"gemini": ..., "openai": ...}
        slide_format: outline format name (e.g. "FULL", "IMG+TXT") used to
            pick the per-vendor size / aspect-ratio param. Falls back to
            FULL (16:9 landscape) when None or unknown.
        reference_images: absolute paths of likeness and deck reference images used as
            image inputs: OpenAI through /images/edits, Gemini as inline parts
            ahead of the prompt. Imagen has no image input and is refused. The
            render stays on the API lane (cli_likeness_reference_unverified).
        style_reference_bytes: optional mapping of deck reference paths to bytes
            captured before the run's first render.

    Returns:
        tuple (image_bytes, mime_type) on success, or (None, error_message) on failure.
    """
    model = resolve_model_id(model)
    family = model_family(model)
    references = list(reference_images)
    if references and family == "imagen":
        return ImageRender(
            None,
            f"Reference images are not supported for Imagen models ({model}). "
            "Imagen has no image-input endpoint — bake a Gemini or OpenAI model, "
            "or remove the slide's reference_images and deck style_references.",
            None,
        )
    sizing = sizing_for(slide_format)
    width, height = sizing["openai_size"].split("x")
    size = (int(width), int(height))
    options = getattr(keys, "options", None)
    try:
        lane = select_image_lane(
            model,
            options,
            operation="edit" if references else "generate",
            requested_size=size if family == "openai" else None,
            reference_count=len(references),
            likeness=bool(references),
        )
    except ImageLaneError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return ImageRender(None, str(error), None)
    if lane.lane == "cli":
        return render_cli(lane, prompt)
    if isinstance(keys, ImageKeys):
        try:
            keys = keys.require(family, lane.lane)
        except ImageLaneError as error:
            print(f"ERROR: {error}", file=sys.stderr)
            return ImageRender(None, str(error), lane)
    if lane.lane == "openrouter":
        aspect_ratio, image_size = _gemini_geometry(slide_format, model, options)
        data, detail = _call_openrouter_generate(
            prompt,
            lane.served_model,
            keys["openrouter"],
            aspect_ratio,
            resolution=image_size if family == "gemini" else None,
        )
    elif family == "openai" and references:
        data, detail = _call_openai_edit(
            references,
            prompt,
            model,
            keys["openai"],
            size=sizing["openai_size"],
            style_reference_bytes=style_reference_bytes,
        )
    elif family == "openai":
        data, detail = _call_openai_generate(
            prompt, model, keys["openai"], size=sizing["openai_size"]
        )
    elif family == "imagen":
        data, detail = _call_imagen(
            prompt, model, keys["gemini"], aspect_ratio=sizing["imagen_aspect"]
        )
    else:
        parts = [_inline_image_part(path, style_reference_bytes) for path in references]
        aspect_ratio, image_size = _gemini_geometry(slide_format, model, options)
        data, detail = _call_gemini(
            parts + [{"text": prompt}],
            model,
            keys["gemini"],
            aspect_ratio=aspect_ratio,
            image_size=image_size,
        )
    return ImageRender(data, detail, lane)


def _select_edit_lane(model, options, slide_format, erase_region, *, report=True):
    width, height = sizing_for(slide_format)["openai_size"].split("x")
    return select_image_lane(
        model,
        options,
        operation="edit",
        requested_size=(int(width), int(height))
        if model_family(model) == "openai"
        else None,
        reference_count=1,
        masked=erase_region is not None,
        report=report,
    )


def edit_image(
    input_path,
    edit_prompt,
    model,
    keys,
    slide_format=None,
    erase_region=None,
    *,
    gemini_geometry=None,
) -> ImageRender:
    """Edit an existing image via the appropriate vendor endpoint.

    Auto-appends vendor-agnostic safety suffixes to the prompt to prevent
    unwanted additions and patch artifacts.

    Args:
        slide_format: see generate_image — controls the requested edit geometry.
        erase_region: optional normalized [x0,y0,x1,y1] box. When set, the edit
            is confined to that box — OpenAI gets a real edit mask, and for
            BOTH vendors the result is composited back over the prior frame so
            the static background outside the box stays pixel-identical (#90).
            When None, the historical whole-frame regeneration is used.

    Returns:
        ImageRender with bytes/MIME type or a failure message, plus lane provenance.
        Two-value unpacking remains compatible with the historical tuple result.
    """
    suffixes = []
    lower_prompt = edit_prompt.lower()
    if "do not add any new elements" not in lower_prompt:
        suffixes.append("DO NOT add any new elements.")
    if "let background continue naturally" not in lower_prompt:
        suffixes.append("Let background continue naturally -- no parchment patch.")
    if suffixes:
        edit_prompt = edit_prompt.rstrip(". ") + ". " + " ".join(suffixes)

    model = resolve_model_id(model)
    family = model_family(model)
    sizing = sizing_for(slide_format)

    if family == "imagen":
        return ImageRender(
            None,
            f"Image editing is not supported for Imagen models ({model}). "
            "Imagen has no public edit endpoint — use a Gemini or OpenAI "
            "model for --edit / --build / --fix workflows.",
            None,
        )

    options = getattr(keys, "options", None)
    try:
        lane = _select_edit_lane(model, options, slide_format, erase_region)
    except ImageLaneError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return ImageRender(None, str(error), None)
    if lane.lane == "cli":
        return render_cli(lane, edit_prompt, input_path)
    if isinstance(keys, ImageKeys):
        try:
            keys = keys.require(family)
        except ImageLaneError as error:
            print(f"ERROR: {error}", file=sys.stderr)
            return ImageRender(None, str(error), lane)

    if family == "openai":
        # A mask lets the model edit in-place with surrounding context; the
        # composite below then guarantees the kept region byte-for-byte.
        mask_png = (
            build_edit_mask_png(input_path, erase_region) if erase_region else None
        )
        image_bytes, result = _call_openai_edit(
            [input_path],
            edit_prompt,
            model,
            keys["openai"],
            size=sizing["openai_size"],
            mask_png=mask_png,
        )
    else:
        # Gemini path: send image as base64 inline data on generateContent.
        # Gemini has no mask param, so it always regenerates the whole frame;
        # the composite below is what keeps its static background stable.
        parts = [_inline_image_part(input_path), {"text": edit_prompt}]
        aspect_ratio, image_size = gemini_geometry or _gemini_geometry(
            slide_format, model, options
        )
        image_bytes, result = _call_gemini(
            parts,
            model,
            keys["gemini"],
            aspect_ratio=aspect_ratio,
            image_size=image_size,
        )

    # Confine the change to the erase box: paste the edited region back over the
    # prior frame so everything outside it is the source pixels exactly (#90).
    if erase_region and image_bytes is not None:
        image_bytes, result = composite_region(input_path, image_bytes, erase_region)
    return ImageRender(image_bytes, result, lane)


# --- Style-explore manifest + render-before-bake gate ---

RENDERED_MANIFEST = "rendered.json"


def style_explore_dir(outline_path):
    """The style-explore/ directory alongside the outline."""
    return os.path.join(os.path.dirname(os.path.abspath(outline_path)), "style-explore")


def write_rendered_manifest(base_dir, outline_path, results):
    """Persist a machine-readable record of what the grid actually rendered.

    index.md is for humans; this manifest is the source of truth the
    render-before-bake gate reads. Only OK cells make a model gate-eligible —
    a model that failed every cell produced no image the speaker could pick.
    Idempotent: a re-run overwrites it with the latest grid.
    """
    cells = []
    ok_models = []
    for r in results:
        resolved = resolve_model_id(r["model"])
        provenance = r.get("provenance")
        lane = provenance.get("lane") if isinstance(provenance, dict) else None
        served = lane.get("served_model") if isinstance(lane, dict) else None
        cell = {
            "style": r["style"],
            "format": r["format"],
            "model": r["model"],
            "model_resolved": resolved,
            "status": r["status"],
            "provenance": provenance,
        }
        if r["status"] == "OK":
            cell["rel_path"] = r.get("rel_path")
            if isinstance(served, str):
                ok_models.append(served)
        else:
            cell["error"] = r.get("error")
        cells.append(cell)

    manifest = {
        "schema_version": 3,
        "outline": os.path.basename(outline_path),
        # Talk-directory name — a per-talk discriminator. Outline filenames are
        # identical across talks (outline.yaml), so the basename alone can't
        # tell a copied grid from this talk's; the dir name (typically the talk
        # slug) can.
        "outline_dir": os.path.basename(os.path.dirname(os.path.abspath(outline_path))),
        "rendered_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "models_rendered_ok": sorted(set(ok_models)),
        "cells": cells,
    }
    manifest_path = os.path.join(base_dir, RENDERED_MANIFEST)
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    return manifest_path


def _lane_proves_model(lane, model, *, allow_openrouter):
    """True iff the recorded lane shows this exact model was rendered.

    Direct API renders serve the canonical id. The opt-in OpenRouter gateway
    serves that model under its catalog slug (`openrouter_slug`), recorded only
    from rendered.json v3; any other lane or served model proves nothing.
    """
    if not isinstance(lane, dict) or lane.get("requested_model") != model:
        return False
    if lane.get("lane") == "api":
        return lane.get("served_model") == model and lane.get("geometry") == "requested"
    if lane.get("lane") == "openrouter":
        slug = openrouter_slug(lane.get("family"), model)
        return (
            allow_openrouter
            and slug is not None
            and lane.get("served_model") == slug
            and lane.get("geometry") == "aspect_ratio"
        )
    return False


def check_style_explore(outline_path):
    """Render-before-bake gate: was the outline's baked model actually rendered?

    Reads the baked `style_anchor.model` from outline.yaml and style-explore/
    rendered.json. gate_passed is True iff the manifest exists and the baked
    model (resolved to its canonical id) is among the OK-rendered models.
    Returns a verdict dict; never raises on a missing/unbaked model.
    """
    baked = parse_outline(outline_path).get("model")
    resolved = resolve_model_id(baked) if baked else None
    se_dir = style_explore_dir(outline_path)
    manifest_path = os.path.join(se_dir, RENDERED_MANIFEST)
    outline_name = os.path.basename(outline_path)
    outline_dir = os.path.basename(os.path.dirname(os.path.abspath(outline_path)))

    verdict = {
        "gate_passed": False,
        "model_baked": baked,
        "model_resolved": resolved,
        "rendered_models": [],
        "manifest_present": False,
        "error": None,
    }

    if not baked:
        verdict["error"] = (
            "No `style_anchor.model` is baked into outline.yaml. Run the style "
            "exploration first and pick a model from the rendered grid: "
            f"generate-illustrations.py {outline_name} "
            "--style-explore style-explore/candidates.json"
        )
        return verdict

    if not os.path.isfile(manifest_path):
        verdict["error"] = (
            f"No style-explore/{RENDERED_MANIFEST} next to {outline_name} — the "
            "exploration grid was never rendered, so the baked model "
            f"'{baked}' was never seen. Render it first: "
            f"generate-illustrations.py {outline_name} "
            "--style-explore style-explore/candidates.json"
        )
        return verdict

    # The file exists — "present" means present, even if unreadable below, so
    # callers can tell "missing" from "present but invalid" via `error`.
    verdict["manifest_present"] = True

    try:
        with open(manifest_path, "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError) as e:
        verdict["error"] = f"Could not read {manifest_path}: {e}"
        return verdict

    if not isinstance(manifest, dict):
        verdict["error"] = (
            f"{manifest_path} is not a JSON object — re-run --style-explore to "
            "regenerate it."
        )
        return verdict

    # Fail closed on a manifest we can't trust: an unsupported schema, or one
    # copied in from a different talk (basename AND talk-dir must match — see
    # rules/stateful-artifacts.md, "stale state is the default").
    schema_version = manifest.get("schema_version")
    if type(schema_version) is not int or schema_version not in (1, 2, 3):
        verdict["error"] = (
            f"{manifest_path} has unsupported schema_version "
            f"{schema_version!r} (expected 1, 2 or 3) — re-run "
            "--style-explore to regenerate it."
        )
        return verdict
    if manifest.get("outline") != outline_name:
        verdict["error"] = (
            f"{manifest_path} was rendered for outline "
            f"{manifest.get('outline')!r}, not {outline_name!r} — it looks "
            "copied or stale. Re-run --style-explore for this outline."
        )
        return verdict
    manifest_dir = manifest.get("outline_dir")
    if not isinstance(manifest_dir, str) or manifest_dir != outline_dir:
        verdict["error"] = (
            f"{manifest_path} has outline_dir {manifest_dir!r}, expected "
            f"{outline_dir!r} — missing or mismatched talk discriminator (the "
            "grid looks copied from another talk or stale). Re-run "
            "--style-explore for this talk."
        )
        return verdict
    cells = manifest.get("cells")
    if not isinstance(cells, list):
        verdict["error"] = (
            f"{manifest_path} has a malformed 'cells' (expected a list) — "
            "re-run --style-explore to regenerate it."
        )
        return verdict

    # Don't trust models_rendered_ok: a model is eligible only when a cell that
    # rendered OK still has its image file on disk. A stale or hand-edited
    # manifest that lists a model with no backing file does not pass the gate
    # (rules/stateful-artifacts.md — verify against the live source).
    abs_se = os.path.realpath(se_dir)
    verified = set()
    for cell in cells:
        if not isinstance(cell, dict) or cell.get("status") != "OK":
            continue
        rel = cell.get("rel_path")
        if not isinstance(rel, str) or not rel:
            continue
        # rel_path must resolve to a file INSIDE this talk's style-explore/.
        # Reject absolute paths and ../ traversal so a hand-edited manifest
        # can't point at an arbitrary existing image to fake render evidence.
        if os.path.isabs(rel):
            continue
        target = os.path.realpath(os.path.join(abs_se, rel))
        if os.path.commonpath([abs_se, target]) != abs_se:
            continue
        if not os.path.isfile(target):
            continue
        cell_model_raw = cell.get("model_resolved") or cell.get("model")
        if not isinstance(cell_model_raw, str):
            continue
        cell_model = resolve_model_id(cell_model_raw)
        if schema_version >= 2:
            provenance = cell.get("provenance")
            lane = provenance.get("lane") if isinstance(provenance, dict) else None
            # Native CLI output cannot prove that a dated API model was seen.
            # Missing provenance is unusable, never inferred from a filename.
            if not _lane_proves_model(
                lane, cell_model, allow_openrouter=schema_version == 3
            ):
                continue
        if cell_model:
            verified.add(cell_model)
    rendered = sorted(verified)
    verdict["rendered_models"] = rendered

    if resolved in rendered:
        verdict["gate_passed"] = True
    else:
        verdict["error"] = (
            f"Baked model '{baked}' (resolved: {resolved}) was not rendered in "
            "the exploration grid. Models that rendered OK: "
            f"{', '.join(rendered) or 'none'}. Pick one of those, or re-run "
            f"--style-explore with '{baked}' in candidates.json so the speaker "
            "can see it before it's baked."
        )
    return verdict


def run_check_style_explore(outline_path):
    """CLI wrapper for the render-before-bake gate; emits verdict JSON."""
    verdict = check_style_explore(outline_path)
    print(json.dumps(verdict, indent=2))
    if not verdict["gate_passed"]:
        print(verdict["error"], file=sys.stderr)
        sys.exit(1)
    sys.exit(0)


def enforce_render_gate(outline_path):
    """Render-before-bake gate, shared by every model-producing deck path.

    Refuse to produce images from a model that was never rendered in an
    exploration grid the speaker could see. Both run_generate and run_build call
    this so no path can bake an unrendered model — closing the hole where an agent
    reasons a model into the anchor and skips the Step 8 grid. Exits non-zero with
    the verdict's actionable message on failure.
    """
    verdict = check_style_explore(outline_path)
    if not verdict["gate_passed"]:
        print(f"ERROR: {verdict['error']}", file=sys.stderr)
        sys.exit(1)


# --- Main Commands ---


def _snapshot_style_references(outline):
    """Capture deck references before rendering can overwrite any of them."""
    try:
        return {
            path: Path(path).read_bytes()
            for path in dict.fromkeys(outline.get("style_references", []))
        }
    except OSError as exc:
        print(f"ERROR: Cannot read a deck style reference: {exc}", file=sys.stderr)
        sys.exit(1)


def run_generate(outline_path, slide_args, versioned=False, *, lane_options=None):
    """Generate illustrations for selected slides."""
    keys, outline, output_dir = _load_context(outline_path, lane_options=lane_options)
    model = outline["model"]
    os.makedirs(output_dir, exist_ok=True)

    if not outline["slides"]:
        print("No slides with image prompts found in the outline.")
        sys.exit(0)

    to_generate = parse_slide_selection(slide_args, outline["slides"], output_dir)

    if not to_generate:
        print("Nothing to generate — all requested slides already have images.")
        sys.exit(0)

    enforce_render_gate(outline_path)

    slides_by_num = {s["slide_num"]: s for s in outline["slides"]}

    print(f"Model: {model}")
    print(f"Style anchors: {', '.join(outline['anchors'].keys()) or 'none'}")
    print(
        f"Generating {len(to_generate)} illustration(s): slides {', '.join(map(str, to_generate))}"
    )
    if versioned:
        print("Versioned mode: saving as slide-NN-vM.ext (never overwrites)")
    print(f"Output: {output_dir}/")
    print()

    success = 0
    failed = 0
    poster = outline.get("composition") == POSTER_COMPOSITION

    if poster:
        # Poster-theatrical invariants: every illustrated slide must be FULL
        # with no Safe zone (text is baked in, nothing overlaid). Validate the
        # whole outline, not just this run's subset — a partial run must not be
        # able to bypass the deck-level invariant. (outline["slides"] holds only
        # prompt-bearing slides; EXCEPTION slides carry no prompt and render as
        # real assets, so they are correctly out of scope here.)
        bad = [
            s["slide_num"]
            for s in outline["slides"]
            if s["format"] != "FULL" or s.get("safe_zone")
        ]
        if bad:
            print(
                "ERROR: poster-theatrical composition requires every illustrated "
                f"slide to be format FULL with no safe_zone. Offending slide(s): "
                f"{', '.join(map(str, bad))}. Fix the outline or drop "
                "`style_anchor.composition: poster-theatrical`.",
                file=sys.stderr,
            )
            sys.exit(1)

    style_reference_bytes = _snapshot_style_references(outline)
    for i, num in enumerate(to_generate):
        slide = slides_by_num[num]
        prompt, eff_format, references = _slide_prompt_and_references(outline, slide)

        print(f"[{i + 1}/{len(to_generate)}] Slide {num}: {slide['title']}")
        if references:
            names = ", ".join(os.path.basename(p) for p in references)
            print(f"  Reference images: {names}")

        image_bytes, result = generate_image(
            prompt,
            model,
            keys,
            eff_format,
            reference_images=references,
            style_reference_bytes=style_reference_bytes,
        )

        if image_bytes is None:
            print(f"  FAILED: {result}")
            failed += 1
        else:
            ext = mime_to_ext(result)
            if versioned:
                ver = next_version(output_dir, num)
                filename = f"slide-{num:02d}-v{ver}{ext}"
            else:
                filename = f"slide-{num:02d}{ext}"
            filepath = os.path.join(output_dir, filename)
            with open(filepath, "wb") as f:
                f.write(image_bytes)
            if not versioned and model_family(resolve_model_id(model)) == "gemini":
                geometry = _gemini_geometry(
                    eff_format, model, getattr(keys, "options", None)
                )
                _record_base_geometry(filepath, image_bytes, geometry)
            size_kb = len(image_bytes) / 1024
            print(f"  OK: {filename} ({size_kb:.0f} KB)")
            success += 1

        # Rate limiting between requests
        if i < len(to_generate) - 1:
            time.sleep(RATE_LIMIT_DELAY)

    print()
    print(
        f"Done: {success} generated, {failed} failed, out of {len(to_generate)} requested."
    )
    if failed:
        sys.exit(1)


def run_compare(outline_path, slide_num, *, lane_options=None):
    """Generate the same prompt across multiple models for comparison."""
    keys, outline, _ = _load_context(
        outline_path, require_model=False, compare_mode=True, lane_options=lane_options
    )

    slides_by_num = {s["slide_num"]: s for s in outline["slides"]}
    if slide_num not in slides_by_num:
        print(f"ERROR: Slide {slide_num} has no image prompt in the outline.")
        available = sorted(slides_by_num.keys())
        print(f"Available slides with prompts: {', '.join(map(str, available))}")
        sys.exit(1)

    slide = slides_by_num[slide_num]
    prompt, eff_format, references = _slide_prompt_and_references(outline, slide)

    output_dir = os.path.join(
        os.path.dirname(os.path.abspath(outline_path)),
        "illustrations",
        "model-comparison",
    )
    os.makedirs(output_dir, exist_ok=True)

    # Use outline model + the comparison list, deduplicated
    models = []
    if outline["model"] and outline["model"] not in COMPARE_MODELS:
        models.append(outline["model"])
    models.extend(COMPARE_MODELS)

    print(f"Comparing {len(models)} models using slide {slide_num}: {slide['title']}")
    print(f"Prompt: {prompt[:120]}...")
    print(f"Output: {output_dir}/")
    print()

    results = []
    style_reference_bytes = _snapshot_style_references(outline)
    for i, model in enumerate(models):
        print(f"[{i + 1}/{len(models)}] {model}...", end=" ", flush=True)

        render = generate_image(
            prompt,
            model,
            keys,
            eff_format,
            reference_images=references,
            style_reference_bytes=style_reference_bytes,
        )
        image_bytes, result = render
        selected = render.lane if isinstance(render, ImageRender) else None
        label = f"{selected.served_model} [{selected.lane}]" if selected else model

        if image_bytes is None:
            print(f"FAILED: {result[:500]}")
            results.append((label, "FAIL", "-", "-"))
        else:
            ext = mime_to_ext(result)
            safe_model = model.replace("/", "_")
            if selected and selected.lane == "cli":
                safe_model += "-cli-native-unpinned"
            elif selected and selected.lane == "openrouter":
                safe_model += "-openrouter"
            filename = f"slide-{slide_num:02d}-{safe_model}{ext}"
            filepath = os.path.join(output_dir, filename)
            with open(filepath, "wb") as f:
                f.write(image_bytes)
            size_kb = len(image_bytes) / 1024
            print(f"OK ({size_kb:.0f} KB)")
            results.append((label, "OK", f"{size_kb:.0f} KB", filepath))

        if i < len(models) - 1:
            time.sleep(RATE_LIMIT_DELAY)

    # Summary table
    print()
    print("MODEL COMPARISON RESULTS")
    print("=" * 70)
    print(f"{'Model':<45} {'Status':<8} {'Size':<10}")
    print("-" * 70)
    for model, status, size, path in results:
        print(f"{model:<45} {status:<8} {size:<10}")
    print("=" * 70)
    print()
    print(f"Review images in: {output_dir}/")
    print("Set your chosen model in outline.yaml: `style_anchor.model: model-name`")
    print(
        "Native CLI comparisons are unpinned previews, not dated-model bake evidence."
    )
    if any(status == "FAIL" for _, status, _, _ in results):
        sys.exit(1)


# --- Style Exploration (Phase 2 strategy: style x model x format grid) ---


def style_slug(name):
    """Filesystem-safe kebab-case slug for a style name."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "style"


def _format_slug(fmt):
    """Filesystem-safe token for a slide format (e.g. IMG+TXT -> img-txt)."""
    return re.sub(r"[^a-z0-9]+", "-", fmt.strip().lower()).strip("-") or "format"


def parse_candidates(path):
    """Parse + validate a style-explore candidates.json file.

    The legacy and catalog-backed schemas are documented in
    skills/illustrations/references/style-explore-candidates-schema.md.

    Returns the parsed dict. Raises ValueError with an actionable message on a
    malformed file.
    """
    try:
        data = decode_catalog_json(read_catalog_bytes(Path(path)))
    except CatalogError as exc:
        if exc.code == "catalog_file_missing":
            raise FileNotFoundError(path) from exc
        raise

    if not isinstance(data, dict):
        raise ValueError(f"{path}: candidates must be a JSON object.")
    if (
        type(data.get("schema_version")) is int
        and data["schema_version"] in CATALOG_CANDIDATE_VERSIONS
    ):
        return validate_catalog_candidates(data)
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError(
            f"{path}: unsupported schema_version {data.get('schema_version')!r}; "
            "expected legacy version 1 or catalog-backed version 2 or 3."
            " Update speaker-toolkit for a newer schema."
        )
    slides = data.get("slides")
    if not isinstance(slides, dict) or not slides:
        raise ValueError(
            f"{path}: 'slides' must map at least one format to a slide number "
            '(e.g. {"FULL": 7, "IMG+TXT": 12}).'
        )
    for fmt, n in slides.items():
        # bool is an int subclass — reject it too. A string ("7") would key
        # slides_by_num by the wrong type and silently skip the format.
        if not isinstance(n, int) or isinstance(n, bool):
            raise ValueError(
                f"{path}: slides['{fmt}'] must be an integer slide number, got {n!r}."
            )
    models = data.get("models")
    if not isinstance(models, list) or not models:
        raise ValueError(f"{path}: 'models' must be a non-empty list of model ids.")
    for i, m in enumerate(models):
        if not isinstance(m, str) or not m.strip():
            raise ValueError(
                f"{path}: models[{i}] must be a non-empty string model id."
            )
    data["models"] = [m.strip() for m in models]
    styles = data.get("styles")
    if not isinstance(styles, list) or not styles:
        raise ValueError(f"{path}: 'styles' must be a non-empty list of style entries.")
    for i, style in enumerate(styles):
        if (
            not isinstance(style, dict)
            or not isinstance(style.get("name"), str)
            or not style["name"].strip()
        ):
            raise ValueError(f"{path}: styles[{i}] needs a non-empty string 'name'.")
        anchors = style.get("anchors")
        if not isinstance(anchors, dict) or not anchors:
            raise ValueError(
                f"{path}: styles[{i}] ('{style.get('name', '?')}') needs an "
                "'anchors' map of format -> anchor text."
            )
        for fmt, text in anchors.items():
            if not isinstance(text, str) or not text.strip():
                raise ValueError(
                    f"{path}: styles[{i}] ('{style['name']}') anchor for '{fmt}' "
                    "must be a non-empty string."
                )
    return data


def explore_dest(base_dir, style_name, fmt, model, ext):
    """Destination path for one style-explore render."""
    safe_model = model.replace("/", "_")
    return os.path.join(
        base_dir, style_slug(style_name), _format_slug(fmt), f"{safe_model}{ext}"
    )


def render_explore_index(candidates, results, *, model_drawn_footer=False):
    """Render the style-explore/index.md contact sheet.

    results: list of dicts with keys style, format, model, status ("OK"/"FAIL"),
    plus rel_path (OK) or error (FAIL). Paths are relative to the style-explore
    directory so the links resolve in place.
    """
    slides = candidates.get("slides", {})
    slide_desc = ", ".join(f"{fmt} = slide {n}" for fmt, n in slides.items())
    lines = [
        "# Style Exploration",
        "",
        f"Representative slides: {slide_desc}",
        f"Models: {', '.join(candidates.get('models', []))}",
        "",
    ]
    if model_drawn_footer:
        lines.extend(
            [
                "Footer preview is model-drawn. If chosen, stamping happens during deck application.",
                "",
            ]
        )
    by_style = {}
    for r in results:
        by_style.setdefault(r["style"], []).append(r)
    for style in candidates.get("styles", []):
        name = style["name"]
        lines.append(f"## {name}")
        lines.append("")
        for r in by_style.get(name, []):
            label = f"**{r['format']}** · `{r['model']}`"
            provenance = r.get("provenance")
            lane = provenance.get("lane") if isinstance(provenance, dict) else None
            if isinstance(lane, dict):
                label += f" → `{lane['served_model']}` ({lane['lane']})"
            if r["status"] == "OK":
                lines.append(f"- {label} — [{r['rel_path']}]({r['rel_path']})")
            else:
                lines.append(f"- {label} — FAILED: {r['error']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def run_style_explore(outline_path, candidates_path, *, lane_options=None):
    """Render a style x model x format exploration grid for Phase 2 strategy.

    Reads candidate styles + a model shortlist from candidates.json, pulls each
    format's representative scene prompt from the outline, substitutes each
    candidate style's anchor, and renders across the shortlisted models into a
    structured style-explore/ directory with an index.md contact sheet.
    """
    try:
        candidates = parse_candidates(candidates_path)
    except FileNotFoundError:
        print(f"ERROR: candidates file not found: {candidates_path}", file=sys.stderr)
        print(
            "Write style-explore/candidates.json first — see "
            "skills/illustrations/references/style-explore-candidates-schema.md.",
            file=sys.stderr,
        )
        sys.exit(1)
    except (OSError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    keys = ImageKeys(options=lane_options)
    outline = parse_outline(outline_path)
    slides_by_num = {s["slide_num"]: s for s in outline["slides"]}

    # Fail fast on a candidate id we have no adapter for — model_family() would
    # otherwise misroute it to the Gemini endpoint and fail mid-network.
    unsupported = [m for m in candidates["models"] if not is_supported_model(m)]
    if unsupported:
        print(
            f"ERROR: unsupported model id(s): {', '.join(unsupported)}.",
            file=sys.stderr,
        )
        print(
            "Supported families: gemini-* / nano-banana-*, imagen-*, gpt-image-*. "
            "A new vendor needs a _call_<vendor> adapter in this script.",
            file=sys.stderr,
        )
        sys.exit(1)

    base_dir = os.path.join(
        os.path.dirname(os.path.abspath(outline_path)), "style-explore"
    )
    os.makedirs(base_dir, exist_ok=True)
    catalog_backed = candidates["schema_version"] in CATALOG_CANDIDATE_VERSIONS
    poster = (
        catalog_backed and candidates["styles"][0]["composition"] == "poster-theatrical"
    )
    footer_text = outline.get("embedded_footer")
    if footer_text is None:
        footer_text = candidates.get("footer")

    # Resolve each format's representative scene prompt from the outline.
    targets = []
    for fmt, slide_num in candidates["slides"].items():
        slide = slides_by_num.get(slide_num)
        if not slide:
            print(
                f"WARNING: slide {slide_num} (for {fmt}) has no image prompt in "
                "the outline; skipping that format.",
                file=sys.stderr,
            )
            continue
        safe_zone = slide.get("safe_zone")
        if slide.get("reference_images"):
            print(
                f"WARNING: slide {slide_num} (for {fmt}) declares reference_images; "
                "style exploration renders its scene without them. Likeness "
                "references apply to deck generation only.",
                file=sys.stderr,
            )
        if poster and slide.get("title_free"):
            print(
                f"ERROR: poster catalog exploration slide {slide_num} has "
                'text_overlay: "none" (a title-free plate), so it cannot show the '
                "candidate's text treatment. Point the candidates file at a FULL "
                "slide with a real text_overlay and retry.",
                file=sys.stderr,
            )
            sys.exit(1)
        if poster and (safe_zone or not slide.get("text")):
            print(
                f"ERROR: poster catalog exploration slide {slide_num} requires a FULL representative "
                "slide with text_overlay and no safe zone. Update the outline and retry.",
                file=sys.stderr,
            )
            sys.exit(1)
        # A safe zone forces FULL sizing/anchor downstream; if that disagrees
        # with the format being explored, the cell would render at the wrong
        # geometry. Skip it so every rendered cell keys consistently on `fmt`.
        if effective_slide_format(fmt, safe_zone) != fmt:
            print(
                f"WARNING: slide {slide_num} for format {fmt} carries a Safe zone "
                f"that forces FULL; choose a representative {fmt} slide without a "
                "safe zone. Skipping that format.",
                file=sys.stderr,
            )
            continue
        targets.append((fmt, slide))

    if not targets:
        print(
            "ERROR: none of the candidate slides have a usable image prompt for "
            "their format in the outline.",
            file=sys.stderr,
        )
        print(f"Slides referenced: {candidates['slides']}", file=sys.stderr)
        sys.exit(1)

    # Build the full render plan up front so the progress count is exact.
    plan = []
    for style in candidates["styles"]:
        for fmt, slide in targets:
            safe_zone = slide.get("safe_zone")
            eff_format = effective_slide_format(fmt, safe_zone)
            # When a safe zone forces FULL, prefer the style's eff_format anchor
            # so anchor text, substitution, and sizing all agree; fall back to
            # the declared format's anchor.
            anchor = style["anchors"].get(eff_format) or style["anchors"].get(fmt)
            if not anchor:
                continue
            if catalog_backed:
                anchor = f"{anchor} {style['conventions']}".strip()
            prompt = resolve_prompt(slide["prompt"], eff_format, {eff_format: anchor})
            scene_text_rule = _scene_text_rule(slide)
            if poster:
                prompt = apply_poster_embed_directive(
                    prompt,
                    slide.get("text"),
                    footer_text,
                    style["text_treatment"],
                    footer_treatment=style.get("footer_treatment"),
                    title_cap_height_pct=style.get("title_cap_height_pct"),
                    footer_cap_height_pct=style.get("footer_cap_height_pct"),
                    scene_text_rule=scene_text_rule,
                )
            else:
                prompt += scene_text_rule
            prompt = apply_safe_zone_directive(prompt, safe_zone)
            prompt = apply_compose_only_directive(
                _append_declared_labels(prompt, slide),
                scene_text=bool(slide.get("labels") or slide.get("label_licence")),
            )
            for model in candidates["models"]:
                plan.append((style["name"], fmt, model, prompt, eff_format))

    total = len(plan)
    if total == 0:
        print(
            "ERROR: nothing to render — no candidate style defines an anchor for "
            "any of the selected formats.",
            file=sys.stderr,
        )
        print(
            "Add per-format anchors to the styles in the candidates file (see "
            "skills/illustrations/references/style-explore-candidates-schema.md), "
            "or point 'slides' at formats your styles cover.",
            file=sys.stderr,
        )
        sys.exit(1)
    print(
        f"Style exploration -> {total} renders "
        f"({len(candidates['styles'])} styles x {len(targets)} formats x "
        f"{len(candidates['models'])} models)"
    )
    print(f"Output: {base_dir}/")
    print()

    results = []
    for i, (style_name, fmt, model, prompt, eff_format) in enumerate(plan, 1):
        print(f"[{i}/{total}] {style_name} · {fmt} · {model}...", end=" ", flush=True)
        render = generate_image(prompt, model, keys, eff_format)
        image_bytes, result = render
        provenance = render.provenance() if isinstance(render, ImageRender) else None
        if image_bytes is None:
            print(f"FAILED: {result[:500]}")
            results.append(
                {
                    "style": style_name,
                    "format": fmt,
                    "model": model,
                    "status": "FAIL",
                    "error": result[:200],
                    "provenance": provenance,
                }
            )
        else:
            ext = mime_to_ext(result)
            output_model = model
            if (
                isinstance(render, ImageRender)
                and render.lane
                and render.lane.lane == "cli"
            ):
                output_model += "-cli-native-unpinned"
            elif (
                isinstance(render, ImageRender)
                and render.lane
                and render.lane.lane == "openrouter"
            ):
                output_model += "-openrouter"
            dest = explore_dest(base_dir, style_name, fmt, output_model, ext)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as fh:
                fh.write(image_bytes)
            print(f"OK ({len(image_bytes) / 1024:.0f} KB)")
            results.append(
                {
                    "style": style_name,
                    "format": fmt,
                    "model": model,
                    "status": "OK",
                    "rel_path": os.path.relpath(dest, base_dir),
                    "provenance": provenance,
                }
            )
        if i < total:
            time.sleep(RATE_LIMIT_DELAY)

    index_path = os.path.join(base_dir, "index.md")
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(
            render_explore_index(
                candidates, results, model_drawn_footer=bool(poster and footer_text)
            )
        )

    manifest_path = write_rendered_manifest(base_dir, outline_path, results)

    print()
    print(f"Wrote {index_path}")
    print(f"Wrote {manifest_path}")
    print(
        "Review the grid, pick a style + model, then bake them into outline.yaml's style_anchor."
    )
    print(
        "Native CLI cells are unpinned previews and do not pass the dated-model bake gate."
    )
    if any(r["status"] == "FAIL" for r in results):
        sys.exit(1)


def run_edit(outline_path, slide_num, edit_prompt, *, source=None, lane_options=None):
    """Edit an existing slide illustration via the model's edit endpoint."""
    keys, outline, output_dir = _load_context(outline_path, lane_options=lane_options)
    model = outline["model"]

    input_path = select_edit_input(output_dir, slide_num, source)

    slide = next((s for s in outline["slides"] if s["slide_num"] == slide_num), None)
    eff_format = (
        effective_slide_format(slide["format"], slide.get("safe_zone"))
        if slide
        else None
    )

    print(f"Model: {model}")
    print(f"Input: {input_path}")
    print(f"Edit prompt: {edit_prompt}")

    # Save as versioned output (never overwrite)
    ver = next_version(output_dir, slide_num)

    os.makedirs(output_dir, exist_ok=True)  # --from may name a file elsewhere
    image_bytes, result = edit_image(input_path, edit_prompt, model, keys, eff_format)

    if image_bytes is None:
        print(f"FAILED: {result}")
        sys.exit(1)

    ext = mime_to_ext(result)
    filename = f"slide-{slide_num:02d}-v{ver}{ext}"
    filepath = os.path.join(output_dir, filename)
    with open(filepath, "wb") as f:
        f.write(image_bytes)
    size_kb = len(image_bytes) / 1024
    print(f"OK: {filename} ({size_kb:.0f} KB)")
    print(
        f"Review and compare with the original. If good, replace slide-{slide_num:02d}."
    )


@contextmanager
def _slide_build_lock(directory, slide):
    lock = Path(directory) / f".slide-{slide:02d}-shift.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        sys.exit(
            f"Slide lock {lock} exists. Delete it only if no shift or build is running for this slide."
        )
    except FileNotFoundError:
        sys.exit(f"No frames to shift for slide {slide} in {directory}.")
    try:
        os.close(fd)
        yield
    finally:
        lock.unlink()


def shift_frames(directory, slide, first, direction):
    with _slide_build_lock(directory, slide):
        _shift_locked_frames(directory, slide, first, direction)


def _shift_locked_frames(directory, slide, first, direction):
    frames = build_frames(directory, slide)
    moves = {}
    for index, source in sorted(frames.items()):
        if index < first:
            continue
        target = index + direction
        dest = source.with_name(f"slide-{slide:02d}-build-{target:02d}{source.suffix}")
        temp = source.with_suffix(source.suffix + ".shift")
        if target < 0 or (target in frames and target < first):
            sys.exit(f"Clear space at step {target} before shifting slide {slide}.")
        if os.path.lexists(temp) or (
            os.path.lexists(dest) and dest not in frames.values()
        ):
            sys.exit(f"Resolve the occupied destination for {source} before shifting.")
        moves[source] = (temp, dest)
    if not moves:
        sys.exit(
            f"No frames to shift for slide {slide} from step {first}. Check the indices."
        )

    staged = []
    published = []
    try:
        for source, (temp, _) in moves.items():
            source.rename(temp)
            staged.append(source)
        for source, (temp, dest) in moves.items():
            temp.rename(dest)
            published.append(source)
    except OSError:
        for source in published:
            temp, dest = moves[source]
            dest.rename(temp)
        for source in staged:
            moves[source][0].rename(source)
        raise
    print(json.dumps({source.name: dest.name for source, (_, dest) in moves.items()}))


def _check_frame_destination(frames, step, destination):
    existing = frames.get(step)
    if existing and existing.name != Path(destination).name:
        sys.exit(
            f"Move {existing} aside (e.g. to {existing}.bak) before rendering {destination}."
        )


_PLATE_SCHEMA_VERSION = 1


def _master_plate(master_path, master, variants, directory, num, render, edit):
    """Prepare a staged plate on full builds or read the published cache on repairs."""
    plate = Path(directory) / f".slide-{num:02d}-empty.png"
    sidecar = plate.with_suffix(".json")
    metadata = {
        "schema_version": _PLATE_SCHEMA_VERSION,
        "master_sha256": hashlib.sha256(master).hexdigest(),
        "stations_digest": hashlib.sha256(
            json.dumps(variants, sort_keys=True).encode()
        ).hexdigest(),
        "plate": plate.name,
    }
    if not render:
        try:
            cached = json.loads(sidecar.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            cached = None
        if (
            isinstance(cached, dict)
            and type(cached.get("schema_version")) is int
            and cached == metadata
            and plate.is_file()
        ):
            return plate
        sys.exit(f"Slide {num}: render the full build to prepare its empty plate.")

    with _require_pil().open(io.BytesIO(master)) as im:
        boxes = []
        for variant in variants:
            box = _region_to_pixels(variant["erase_region"], *im.size)
            if any(outline_schema.regions_overlap(box, other) for other in boxes):
                sys.exit(
                    f"Slide {num}: leave more space between station regions (pixel overlap)."
                )
            boxes.append(box)

    with tempfile.TemporaryDirectory() as scratch:
        prior = Path(scratch) / Path(master_path).name
        prior.write_bytes(master)
        for i, variant in enumerate(variants):
            data, result = edit(prior, variant["erase"], variant["erase_region"])
            if data is None:
                print(
                    f"Slide {num} station {variant['id']} erase failed: {result}",
                    file=sys.stderr,
                )
                return None
            prior = Path(scratch) / f"{i}.png"
            prior.write_bytes(data)
            time.sleep(RATE_LIMIT_DELAY)
        shutil.copyfile(prior, plate)
        sidecar.write_text(json.dumps(metadata), encoding="utf-8")
    return plate


def _publish_build(staging, directory, num, selected_steps, plate):
    """Validate the complete slide, including provider-chosen frame extensions."""
    existing = build_frames(directory, num)
    staged = build_frames(staging, num)
    for step, source in staged.items():
        destination = directory / source.name
        _check_frame_destination(existing, step, destination)
        if selected_steps is not None and step in existing:
            sys.exit(f"Move {destination} to {destination}.bak before rendering.")

    for source in staging.iterdir():
        destination = directory / source.name
        if os.path.lexists(destination) and not destination.is_file():
            sys.exit(f"Move {destination} to {destination}.bak before rendering.")

    for source in staged.values():
        dest = directory / source.name
        if selected_steps is None:
            source.replace(dest)
        else:
            os.link(source, dest)  # Preserve exclusive creation for selected frames.

    if plate is None or selected_steps is not None:
        return
    sidecar = plate.with_suffix(".json")
    # An interruption between plate and metadata must leave a cache miss.
    (directory / sidecar.name).unlink(missing_ok=True)
    plate.replace(directory / plate.name)
    sidecar.replace(directory / sidecar.name)
    for old_plate in directory.glob(f"{plate.stem}-*.png"):
        if re.fullmatch(r"[0-9a-f]{64}", old_plate.stem.removeprefix(f"{plate.stem}-")):
            old_plate.unlink()


def run_build(outline_path, slide_arg, *, selected_steps=None, lane_options=None):
    """Generate progressive-reveal build images using backwards-chaining."""
    keys, outline, output_dir = _load_context(outline_path, lane_options=lane_options)
    model = outline["model"]
    builds_dir = os.path.join(output_dir, "builds")
    os.makedirs(builds_dir, exist_ok=True)

    slides_by_num = {s["slide_num"]: s for s in outline["slides"]}

    # Determine which slides to build
    if slide_arg == "all":
        to_build = [s for s in outline["slides"] if "builds" in s]
    else:
        num = int(slide_arg)
        if num not in slides_by_num:
            print(f"ERROR: Slide {num} not found in outline.")
            sys.exit(1)
        slide = slides_by_num[num]
        if "builds" not in slide:
            print(f"ERROR: Slide {num} has no build specification in the outline.")
            print("Add a `builds:` block (step 0 through N, each with desc + erase).")
            sys.exit(1)
        to_build = [slide]

    if not to_build:
        print("No slides with build specifications found in the outline.")
        sys.exit(0)

    # Same render-before-bake gate as run_generate — build frames are produced
    # from the baked model too, so this path must not bypass it.
    enforce_render_gate(outline_path)

    total_steps = (
        len(selected_steps)
        if selected_steps is not None
        else sum(s["builds"]["count"] for s in to_build)
    )
    build_failed = False
    print(f"Model: {model}")
    print(f"Building {len(to_build)} slide(s), {total_steps} total build steps")
    print(f"Output: {builds_dir}/")
    print()

    for slide in to_build:
        num = slide["slide_num"]
        with (
            _slide_build_lock(builds_dir, num),
            tempfile.TemporaryDirectory(
                dir=builds_dir, prefix=f".slide-{num:02d}-"
            ) as scratch,
        ):
            staging = Path(scratch)
            builds = slide["builds"]
            steps = builds["steps"]

            # The full slide image is the starting point
            full_image = find_base_image(output_dir, num)
            if not full_image and selected_steps is None:
                print(f"Slide {num}: SKIP — no base image found (generate it first)")
                continue

            print(f"Slide {num}: {slide['title']} — {len(steps)} build steps")

            # Defensive: the schema guarantees a non-empty, contiguous-from-0
            # `builds` list, so this can't fire from a valid outline.yaml — but guard
            # against an empty sequence rather than crashing on max() of nothing.
            if not steps:
                print("  SKIP — builds block has no steps")
                continue

            # Chain backwards: start from full, remove elements one at a time
            # Process steps in reverse order (excluding the final full step)
            edit_steps = [s for s in reversed(steps) if not s["is_full"]]

            slide_format = effective_slide_format(
                slide["format"], slide.get("safe_zone")
            )
            variants = slide.get("master", {}).get("variants", [])
            inputs = {}
            frames = build_frames(builds_dir, num)
            if selected_steps is not None:
                invalid = selected_steps.difference(s["step"] for s in edit_steps)
                if invalid:
                    sys.exit(
                        f"Slide {num}: choose only non-final outline steps or named master frames; invalid: {sorted(invalid)}"
                    )
                occupied = [
                    str(frames[k]) for k in sorted(selected_steps & frames.keys())
                ]
                if occupied:
                    sys.exit(
                        f"Slide {num}: selected frames already exist: {', '.join(occupied)}. "
                        "Move the frames aside or use --shift-frames before rendering. To keep a backup, append .bak to its name."
                    )
                edit_steps = [s for s in edit_steps if s["step"] in selected_steps]
                for step in edit_steps:
                    if "frame" in step:
                        continue
                    try:
                        _select_edit_lane(
                            resolve_model_id(model),
                            lane_options,
                            slide_format,
                            step.get("erase_region"),
                            report=False,
                        )
                    except ImageLaneError as error:
                        print(
                            f"Slide {num} step {step['step']}: {error}", file=sys.stderr
                        )
                        sys.exit(1)
                for k in selected_steps:
                    if "frame" in steps[k] or k + 1 in selected_steps:
                        continue
                    if k + 1 not in frames:
                        sys.exit(
                            f"Slide {num}: restore frame {k + 1} before rendering step {k}."
                        )
                    inputs[k] = str(frames[k + 1])

            # Edit Prompt Safety component #3 (skills/illustrations/references/illustration-rules.md): every
            # erase step must carry an explicit "Keep ..." preservation list. Without
            # it the model silently keeps the element that was meant to be erased, so
            # the chain emits visually identical intermediate stages. Validate before
            # writing any artifact — a skipped slide must not leave a stray final
            # build copy (or a "copied" log line) that misleads downstream checks.
            missing_keep = [
                (f"build-{s['step']:02d}", s["description"])
                for s in steps_missing_keep_clause(
                    [s for s in edit_steps if "frame" not in s]
                )
            ]
            if selected_steps is None:
                missing_keep.extend(
                    (f"station {v['id']}", v["erase"])
                    for v in variants
                    if not _has_keep_clause(v["erase"])
                )
            if missing_keep:
                build_failed = True
                print(
                    f"  ERROR: {len(missing_keep)} erase prompt(s) lack an explicit "
                    '"Keep ..." preservation list:',
                    file=sys.stderr,
                )
                for label, description in missing_keep:
                    print(f"    {label}: {description[:70]}", file=sys.stderr)
                print(
                    "  Phrase each step as an erase instruction naming every element "
                    "that must persist",
                    file=sys.stderr,
                )
                print(
                    '  ("Erase X. Keep the Y. Keep the Z.") — see '
                    "skills/illustrations/references/illustration-rules.md component #3. Skipping slide.",
                    file=sys.stderr,
                )
                continue

            final_step = steps[-1]["step"]
            final_dest = None
            if selected_steps is None and full_image and steps[-1]["is_full"]:
                final_dest = final_build_dest(builds_dir, num, final_step, full_image)
                _check_frame_destination(frames, final_step, final_dest)
            for step in edit_steps:
                if "frame" in step or step.get("erase_region"):
                    index = step["step"]
                    dest = Path(builds_dir) / f"slide-{num:02d}-build-{index:02d}.png"
                    _check_frame_destination(frames, index, dest)

            master_bytes = None
            if any("frame" in s for s in edit_steps):
                if not full_image:
                    sys.exit(
                        f"Slide {num}: restore the master image before rendering variants."
                    )
                master_bytes = Path(full_image).read_bytes()

            geometry_kwargs = {}
            if (
                full_image
                and (
                    selected_steps is None or any("frame" not in s for s in edit_steps)
                )
                and edit_steps
                and model_family(resolve_model_id(model)) == "gemini"
            ):
                geometry = _read_base_geometry(full_image, master_bytes)
                if geometry is not None:
                    override = getattr(lane_options, "gemini_image_size", None)
                    if override is not None and override != geometry[1]:
                        print(
                            f"  ERROR: --image-size {override} differs from slide {num}'s "
                            f"base request ({geometry[1] or 'provider default'}). "
                            "Omit the build override or regenerate the base at the requested size.",
                            file=sys.stderr,
                        )
                        build_failed = True
                        continue
                    geometry_kwargs["gemini_geometry"] = geometry

            # Copy full image as the final build step. The dest path preserves
            # the source extension — base images may be .jpg / .png / .webp
            # depending on the generating vendor.
            if final_dest and full_image:
                shutil.copy2(full_image, staging / Path(final_dest).name)
                print(f"  build-{final_step:02d}: copied from slide-{num:02d} (full)")

            plate = None
            regions = {v["id"]: v["erase_region"] for v in variants}
            if full_image and master_bytes is not None:
                plate = _master_plate(
                    full_image,
                    master_bytes,
                    variants,
                    staging if selected_steps is None else builds_dir,
                    num,
                    selected_steps is None,
                    lambda path, desc, region: edit_image(
                        str(path),
                        desc,
                        model,
                        keys,
                        slide_format,
                        erase_region=region,
                        **geometry_kwargs,
                    ),
                )
                if plate is None:
                    build_failed = True
                    continue
            prev_image = full_image

            for step in edit_steps:
                step_num = step["step"]
                prev_image = inputs.get(step_num, prev_image)
                desc = step["description"]
                region = step.get("erase_region")

                label = "  build-{:02d}{}: {}...".format(
                    step_num,
                    " [masked]" if region else "",
                    step.get("frame", desc[:60]),
                )
                print(label, end=" ", flush=True)

                # An erase_region confines the edit to that box and composites the
                # rest from prev_image, so the static background stays pixel-stable
                # down the chain (#90). Without a region, the whole frame is
                # regenerated (historical behavior; may drift).
                if "frame" in step:
                    assert plate is not None and master_bytes is not None
                    frame = step["frame"]
                    if frame == "empty":
                        image_bytes, result = plate.read_bytes(), "image/png"
                    else:
                        image_bytes, result = composite_region(
                            plate, master_bytes, regions[frame]
                        )
                else:
                    image_bytes, result = edit_image(
                        prev_image,
                        desc,
                        model,
                        keys,
                        slide_format,
                        erase_region=region,
                        **geometry_kwargs,
                    )

                if image_bytes is None:
                    build_failed = True
                    print("FAILED")  # complete the stdout progress line opened above
                    print(
                        f"  slide {num} build-{step_num:02d} edit failed: {result[:500]}",
                        file=sys.stderr,
                    )
                    print(
                        f"  Aborting remaining build steps for slide {num} (chain broken)",
                        file=sys.stderr,
                    )
                    break

                ext = mime_to_ext(result)
                filename = f"slide-{num:02d}-build-{step_num:02d}{ext}"
                filepath = staging / filename
                filepath.write_bytes(image_bytes)
                size_kb = len(image_bytes) / 1024
                print(f"OK ({size_kb:.0f} KB)")

                # Use this step's output as input for the next (earlier) step
                prev_image = str(filepath)

                if "frame" not in step:
                    time.sleep(RATE_LIMIT_DELAY)
            else:
                _publish_build(staging, Path(builds_dir), num, selected_steps, plate)

        print()

    # Surface any incomplete chain in the exit code so `--build all` automation
    # can detect that some slides produced no build sequence — whether skipped
    # for a missing Keep clause or aborted on an edit failure (file-hygiene
    # policy: non-zero exit on failure). Exit before the success line so a failed
    # run never prints a success-sounding "Done".
    if build_failed:
        print(
            "ERROR: one or more slides did not produce a complete build chain.",
            file=sys.stderr,
        )
        sys.exit(1)

    print("Done. Review build images in:", builds_dir)


def run_fix(outline_path, slide_num, fix_prompt, *, source=None, lane_options=None):
    """Apply a targeted fix to an existing slide image, saving as a new version."""
    keys, outline, output_dir = _load_context(outline_path, lane_options=lane_options)
    model = outline["model"]

    input_path = select_edit_input(output_dir, slide_num, source)

    slide = next((s for s in outline["slides"] if s["slide_num"] == slide_num), None)
    eff_format = (
        effective_slide_format(slide["format"], slide.get("safe_zone"))
        if slide
        else None
    )

    ver = next_version(output_dir, slide_num)
    print(f"Model: {model}")
    print(f"Input: {os.path.basename(input_path)}")
    print(f"Fix: {fix_prompt}")
    print(f"Output: slide-{slide_num:02d}-v{ver}")

    os.makedirs(output_dir, exist_ok=True)  # --from may name a file elsewhere
    image_bytes, result = edit_image(input_path, fix_prompt, model, keys, eff_format)

    if image_bytes is None:
        print(f"FAILED: {result}")
        sys.exit(1)

    ext = mime_to_ext(result)
    filename = f"slide-{slide_num:02d}-v{ver}{ext}"
    filepath = os.path.join(output_dir, filename)
    with open(filepath, "wb") as f:
        f.write(image_bytes)
    size_kb = len(image_bytes) / 1024
    print(f"OK: {filename} ({size_kb:.0f} KB)")


# --- CLI ---


def main():
    parser = argparse.ArgumentParser(
        description="Generate illustrations for a presentation outline.",
        epilog="Examples:\n"
        "  %(prog)s outline.yaml all\n"
        "  %(prog)s outline.yaml remaining\n"
        "  %(prog)s outline.yaml 2 5 9\n"
        "  %(prog)s outline.yaml 2-10\n"
        "  %(prog)s outline.yaml --compare 2\n"
        "  %(prog)s outline.yaml --style-explore style-explore/candidates.json\n"
        '  %(prog)s outline.yaml --edit 5 "Erase the label"\n'
        "  %(prog)s outline.yaml --build 5\n"
        "  %(prog)s outline.yaml --build all\n"
        '  %(prog)s outline.yaml --fix 5 "Make the road wider"\n'
        "  %(prog)s outline.yaml -v 2 5 9\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "outline", help="Path to outline.yaml (the single source of truth)"
    )
    parser.add_argument(
        "--vault",
        default=None,
        help="Path to the rhetoric knowledge vault (default: ~/.claude/rhetoric-knowledge-vault)",
    )
    parser.add_argument(
        "--compare",
        type=int,
        metavar="SLIDE",
        help="Compare models using the given slide number as test prompt",
    )
    parser.add_argument(
        "--style-explore",
        metavar="CANDIDATES_JSON",
        help="Render a style x model x format grid from a candidates.json "
        "(Phase 2 strategy); writes style-explore/ + index.md + rendered.json",
    )
    parser.add_argument(
        "--check-style-explore",
        action="store_true",
        help="Render-before-bake gate: verify the outline's baked model was "
        "rendered in style-explore/; emits verdict JSON, exits non-zero on fail",
    )
    parser.add_argument(
        "--edit",
        nargs=2,
        metavar=("SLIDE", "PROMPT"),
        help='Edit an existing slide image (e.g., --edit 5 "Erase the label")',
    )
    parser.add_argument(
        "--build",
        metavar="SLIDE_OR_ALL",
        help="Generate progressive-reveal builds (e.g., --build 5 or --build all)",
    )
    parser.add_argument(
        "--fix",
        nargs=2,
        metavar=("SLIDE", "PROMPT"),
        help='Targeted fix pass on a slide (e.g., --fix 5 "Make the road wider")',
    )
    parser.add_argument(
        "--from",
        dest="source",
        metavar="PATH",
        help="Image --edit / --fix starts from (default: the promoted "
        "slide-NN base image), e.g. --from illustrations/slide-05-v2.jpg",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="store_true",
        help="Save as slide-NN-vM.ext instead of overwriting (for generate mode)",
    )
    parser.add_argument(
        "slides",
        nargs="*",
        help="Slide selection: 'all', 'remaining', or slide numbers (e.g., 2 5 9, 2-10)",
    )

    parser.add_argument(
        "--steps",
        metavar="K[,K...]",
        help="Render selected erase steps or composite named master frames",
    )
    parser.add_argument(
        "--shift-frames",
        nargs=3,
        metavar=("SLIDE", "FIRST", "up|down"),
        help="Renumber existing frames starting at FIRST",
    )
    add_image_lane_arguments(parser)
    add_gemini_image_size_argument(parser)
    args = parser.parse_args()
    actions = [
        flag
        for flag in ("edit", "build", "fix", "compare", "style_explore")
        if getattr(args, flag) is not None
    ]
    if args.check_style_explore:
        actions.append("check_style_explore")
    if args.steps is not None:
        if (
            actions != ["build"]
            or not args.build.isdecimal()
            or not re.fullmatch(r"[0-9]+(,[0-9]+)*", args.steps)
        ):
            parser.error(
                "--steps requires --build SLIDE and comma-separated step numbers"
            )
    if args.shift_frames:
        slide, first, direction = args.shift_frames
        if (
            actions
            or args.slides
            or not slide.isdecimal()
            or not first.isdecimal()
            or direction not in ("up", "down")
        ):
            parser.error(
                "use --shift-frames SLIDE FIRST up|down as a standalone action"
            )
    if args.source is not None and actions not in (["edit"], ["fix"]):
        parser.error("--from needs exactly one of --edit or --fix")
    lane_options = ImageProviderOptions(
        args.image_lane, args.allow_cli_native, gemini_image_size=args.image_size
    )

    if not os.path.isfile(args.outline):
        print(f"ERROR: Outline file not found: {args.outline}", file=sys.stderr)
        sys.exit(1)
    try:
        outline_schema.require_current_outline(args.outline)
    except outline_schema.OutlineVersionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    # Store vault path for _load_context
    global _cli_vault_path
    _cli_vault_path = args.vault

    try:
        _dispatch(args, lane_options)
    except FooterStampError as exc:
        print(
            f"ERROR: the poster footer cannot be stamped: {exc}. Fix "
            "style_anchor.footer_style or embedded_footer, then re-run.",
            file=sys.stderr,
        )
        sys.exit(1)


def _dispatch(args, lane_options):
    """Run the one action the command line named."""
    if args.edit:
        run_edit(
            args.outline,
            int(args.edit[0]),
            args.edit[1],
            source=args.source,
            lane_options=lane_options,
        )
    elif args.shift_frames:
        slide, first, direction = args.shift_frames
        shift_frames(
            Path(args.outline).absolute().parent / "illustrations" / "builds",
            int(slide),
            int(first),
            1 if direction == "up" else -1,
        )
    elif args.build:
        selected = set(map(int, args.steps.split(","))) if args.steps else None
        run_build(
            args.outline, args.build, selected_steps=selected, lane_options=lane_options
        )
    elif args.fix:
        run_fix(
            args.outline,
            int(args.fix[0]),
            args.fix[1],
            source=args.source,
            lane_options=lane_options,
        )
    elif args.compare:
        run_compare(args.outline, args.compare, lane_options=lane_options)
    elif args.style_explore:
        run_style_explore(args.outline, args.style_explore, lane_options=lane_options)
    elif args.check_style_explore:
        run_check_style_explore(args.outline)
    else:
        run_generate(
            args.outline, args.slides, versioned=args.version, lane_options=lane_options
        )


if __name__ == "__main__":
    main()
