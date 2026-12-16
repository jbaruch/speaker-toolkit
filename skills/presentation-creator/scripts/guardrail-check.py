#!/usr/bin/env python3
"""Run profile-aware guardrail checks on outline.yaml.

Reads `outline.yaml` (validated by `outline_schema.py`) and a speaker profile.
Computes profile-thresholded checks (slide budget, Act 1 ratio, branding,
profanity, closing completeness, cut-line availability, data-attribution
heuristics). Outputs a structured JSON report with PASS, WARN, or FAIL
statuses.

Structural pattern checks (opening PUNCH, big-idea singleton, sparkline
elements, callback ledger, master-story threading, etc.) are handled by
`check-rhetorical.py` — those need no profile. Run both scripts in Phase 4.

Usage:
    guardrail-check.py <outline.yaml> <speaker-profile.json|-> \
        [rhetoric-style-summary.md]

Output: one schema-v1 JSON report to stdout. Exits 0 even if a check has FAIL
status; malformed inputs exit non-zero with diagnostics on stderr.

Strategy usage:
    guardrail-check.py --embedded-footer <footer-text> <speaker-profile.json|->

Checks the literal footer without an outline. Emits a JSON status and detail
on stdout for PASS or WARN (exit 0). Missing elements exit 1, and invalid
inputs exit 2, both with diagnostics on stderr. No files are written.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import yaml  # noqa: E402
from pydantic import ValidationError  # noqa: E402

import outline_schema as _os  # noqa: E402
from pattern_history_status import (  # noqa: E402
    CreatorPatternHistoryStatus,
    disabled_history_warning,
    resolve_creator_pattern_history,
)


# ── Helpers ──────────────────────────────────────────────────────────


def _slide_count_expanded(outline: _os.Outline) -> int:
    """Slide entries expanded by build steps — what the deck actually shows."""
    return sum(max(len(s.builds), 1) for s in outline.slides)


def _all_script_lines(outline: _os.Outline) -> list[tuple[str, str]]:
    """Yield (location, line_text) for every dialogue line in slides + interludes."""
    out: list[tuple[str, str]] = []
    for s in outline.slides:
        for item in s.script:
            if item.line is not None:
                out.append((f"slide {s.n}", item.line))
    for il in outline.interludes:
        for item in il.script:
            if item.line is not None:
                out.append((f"interlude {il.id}", item.line))
    return out


def _duration_in_range(duration: float, range_str: str) -> bool:
    """Test whether `duration` falls within a profile `duration_range` string.

    Supports `"N min"` (exact), `"A-B min"` (inclusive range), and
    `"N+ min"` (open-ended upper bound).
    """
    if not range_str:
        return False
    s = range_str.strip().lower().replace("min", "").strip()
    # "N+" form
    if s.endswith("+"):
        try:
            lo = float(s[:-1].strip())
            return duration >= lo
        except ValueError:
            return False
    # "A-B" form
    if "-" in s:
        try:
            lo, hi = (float(x.strip()) for x in s.split("-", 1))
            return lo <= duration <= hi
        except ValueError:
            return False
    # "N" form
    try:
        return abs(float(s) - duration) < 0.5
    except ValueError:
        return False


def _slide_text_blob(slide: _os.Slide) -> str:
    """All on-slide text concatenated — visual + text_overlay (NOT script)."""
    parts: list[str] = []
    if slide.visual:
        parts.append(slide.visual)
    if slide.text_overlay:
        parts.append(slide.text_overlay)
    return " | ".join(parts)


# ── Checks ───────────────────────────────────────────────────────────


def check_slide_budget(outline: _os.Outline, profile: dict) -> tuple[str, str]:
    """Slide count vs profile threshold for the talk duration.

    Matches the budget entry whose `duration_minutes` (or `duration_min`)
    is closest to the talk's duration, per phase4-guardrails.md's
    "Match the talk's duration to the closest budget entry" rule.
    """
    expanded = _slide_count_expanded(outline)
    duration = outline.talk.duration_min
    budgets = profile.get("guardrail_sources", {}).get("slide_budgets", [])

    max_slides: int | None = None
    best_diff: float | None = None
    for b in budgets:
        dur_key = b.get("duration_minutes") or b.get("duration_min")
        if dur_key is None:
            continue
        diff = abs(dur_key - duration)
        if best_diff is None or diff < best_diff:
            best_diff = diff
            max_slides = b.get("max_slides")
    if max_slides is None:
        max_slides = int(duration * 1.5)  # fallback default

    if expanded > max_slides:
        return "FAIL", f"{expanded}/{max_slides} for {duration:g}-min slot"
    if max_slides - expanded <= max_slides * 0.05:
        return "WARN", f"{expanded}/{max_slides} for {duration:g}-min slot (near limit)"
    return "PASS", f"{expanded}/{max_slides} for {duration:g}-min slot"


def check_act1_ratio(outline: _os.Outline, profile: dict) -> tuple[str, str]:
    """Act 1 minute-ratio vs profile limit.

    Act 1 = the chapter(s) framing the problem before the thesis preview.
    Heuristic: chapters preceding the chapter that contains the big_idea
    slide are Act 1; if no big_idea is located among chapters, fall back
    to the first chapter only.
    """
    duration = outline.talk.duration_min
    if duration <= 0:
        return "PASS", "no duration"

    # Find chapter containing the big_idea slide
    big_idea_slide = next((s for s in outline.slides if s.big_idea), None)
    big_idea_chapter = big_idea_slide.chapter if big_idea_slide else None

    act1_chapters = []
    for c in outline.chapters:
        if c.id == big_idea_chapter:
            break
        act1_chapters.append(c)
    if not act1_chapters and outline.chapters:
        act1_chapters = [outline.chapters[0]]

    act1_min = sum(c.target_min for c in act1_chapters)
    ratio = (act1_min / duration) * 100

    limits = profile.get("guardrail_sources", {}).get("act1_ratio_limits", [])
    max_pct: float = 45
    # Pick the entry whose declared duration range covers the talk's
    # duration. Supports the schema's documented range forms (see
    # vault-profile/references/speaker-profile-schema.md):
    #   "30 min"        → exact
    #   "20-30 min"     → inclusive range
    #   "60+ min"       → open-ended upper
    matched = False
    for lim in limits:
        if _duration_in_range(duration, lim.get("duration_range") or ""):
            max_pct = lim.get("max_percentage") or lim.get("max_percent", 45)
            matched = True
            break
    if not matched and limits:
        first = limits[0]
        max_pct = first.get("max_percentage") or first.get("max_percent", 45)

    names = ", ".join(c.title for c in act1_chapters)
    detail = (
        f"{ratio:.1f}% (limit: {max_pct}%) — Act 1 = {names} "
        f"({act1_min:g}/{duration:g} min)"
    )
    if ratio > max_pct:
        return "FAIL", detail
    if max_pct - ratio <= 5:
        return "WARN", detail + " — near limit"
    return "PASS", detail


def check_closing(outline: _os.Outline) -> tuple[str, str]:
    """Last chapter should have summary + CTA + social signals."""
    if not outline.chapters:
        return "FAIL", "no chapters"
    closing = outline.chapters[-1]
    closing_slide_ns = [s.n for s in outline.slides if s.chapter == closing.id]
    closing_slides = [s for s in outline.slides if s.n in closing_slide_ns]

    blob = " ".join(
        _slide_text_blob(s)
        + " "
        + " ".join(item.line or "" for item in s.script if item.line)
        for s in closing_slides
    ).lower()

    has_summary = any(
        t in blob for t in ("summary", "takeaway", "recap", "cheat sheet")
    )
    has_cta = any(
        t in blob
        for t in (
            "call to action",
            "cta",
            "action item",
            "this week",
            "doer",
            "monday",
            "next step",
        )
    )
    # "thank" alone is insufficient — the documented minimum close requires
    # a real social/link signal (handle, shownotes URL, QR). Tokens chosen
    # so a bare "Thanks!" doesn't pass the social check.
    has_social = any(
        t in blob
        for t in (
            "shownotes",
            "social",
            "qr",
            "@",
        )
    ) or (
        "thank" in blob
        and any(t in blob for t in ("@", "http", ".com", ".dev", ".io", "/"))
    )

    parts = [
        ("summary", has_summary),
        ("CTA", has_cta),
        ("social", has_social),
    ]
    missing = [name for name, present in parts if not present]
    summary_str = " ".join(
        f"{name}={'y' if present else 'n'}" for name, present in parts
    )
    if missing:
        return "FAIL", f"{summary_str} — missing: {', '.join(missing)}"
    return "PASS", summary_str


def check_cut_lines(outline: _os.Outline, profile: dict) -> tuple[str, str]:
    """Talks shorter than the speaker's default need cuttable content to flex.

    Per phase4-guardrails.md §8: the check is conditional on the speaker
    profile's `rhetoric_defaults.modular_design` flag. Speakers who opt
    out of modular_design don't get penalized for inflexible decks.
    """
    modular = profile.get("rhetoric_defaults", {}).get("modular_design") is True
    cuttable_chapters = [c for c in outline.chapters if c.cuttable]
    cuttable_slides = [s for s in outline.slides if s.cuttable]
    cuttable_min = sum(c.target_min for c in cuttable_chapters)

    if not cuttable_chapters and not cuttable_slides:
        if not modular:
            return "PASS", "modular_design disabled in profile — cut lines not required"
        return "FAIL", (
            "no `cuttable: true` markers on any chapter or slide — talk "
            "cannot compress for shorter slots (profile has modular_design enabled)"
        )
    return "PASS", (
        f"{cuttable_min:g} min of cuttable chapters "
        f"({[c.id for c in cuttable_chapters]}); "
        f"{len(cuttable_slides)} cuttable slides"
    )


def check_data_attribution(outline: _os.Outline) -> tuple[str, str]:
    """Require a source for numeric claims in titles, overlays, or declared labels.

    Claims include percentages, currency, comma-grouped counts, large
    integers, and explicit magnitudes: unsourced, they FAIL. A bare
    four-digit number shaped like a year (1000-2099) or a 24-hour time
    (0000-2359) is context when it ends its field, allowing closing
    punctuation and, for a time, "hours"/"hrs". Followed by anything else
    it may be a count ("1500 test cases") or prose ("1944
    field manual"); a regex cannot tell which, so those slides WARN for the
    author to decide instead of failing. "1500+" is a claim. The visual is
    art direction and can name a source alongside the text overlay. Labels
    only make claims. A report needs an attribution cue such as `source`,
    `via`, or `(2024)`.
    """
    claim_re = re.compile(
        r"""
        \d{1,3}\s*%                # percentage
        | \$\s*\d                  # currency
        | \b\d{1,3}(?:,\d{3})+\b   # comma-grouped integer
        | \b
          (?!(?:(?:[01]\d|2[0-3])[0-5]\d|1\d{3}|20\d{2})\b)
          \d{4,}\b                # large integer outside HHMM and year ranges
        | \b\d{4,}\+               # 1500+
        | \b\d+(?:\.\d+)?\s*(?:k|m|b)\b   # 2.5K, 11M, 1.2B
        | \b\d+(?:\.\d+)?\s+(?:million|billion|thousand|trillion)\b
        """,
        re.IGNORECASE | re.VERBOSE,
    )
    # A four-digit number that does not end its field: maybe a count. Only
    # closing punctuation may follow it ("(1944)", "MONDAY, 0900"), and a
    # time may end with "hours"/"hrs" ("at 0900 hours").
    maybe_count_re = re.compile(
        r"""
        (?<!\d)(?<!\d[.,])             # not inside 3.1415 or 12,3456
        (?!(?:[01]\d|2[0-3])[0-5]\d\s+(?:hours|hrs)[),.;:!?\]'"\u2019\u201d\s]*$)
        \d{4}(?!\d)
        (?![),.;:!?\]'"\u2019\u201d\s]*$)
        """,
        re.IGNORECASE | re.VERBOSE,
    )
    source_re = re.compile(
        r"\bsource\b|\bcitation\b|\bref\b|\bvia\b|\(20\d{2}\)|\bsurvey\b|"
        r"\bstudy\b|\baccording to\b|https?://",
        re.IGNORECASE,
    )
    missing: list[int] = []
    unsure: list[int] = []
    for s in outline.slides:
        fields = [s.title, s.text_overlay or "", *(label.text for label in s.labels)]
        if source_re.search(_slide_text_blob(s)):
            continue
        # Each field on its own, so one field's number never runs into the next.
        if any(claim_re.search(f) for f in fields):
            missing.append(s.n)
        elif any(maybe_count_re.search(f) for f in fields):
            unsure.append(s.n)
    if missing:
        return "FAIL", (
            f"{len(missing)} slide(s) with numeric claims and no source mention: "
            f"slides {missing}"
        )
    if unsure:
        return "WARN", (
            f"{len(unsure)} slide(s) with a year- or time-shaped number that may "
            f"be an unsourced count: slides {unsure}"
        )
    return "PASS", "all numeric-claim slides reference a source"


def check_profanity(outline: _os.Outline, profile: dict) -> tuple[str, str]:
    """Scan dialogue + on-slide text for profanity vs profile register."""
    register = (
        outline.talk.profanity_register
        or profile.get("rhetoric_defaults", {}).get("profanity_calibration")
        or "moderate"
    )
    words = ["damn", "hell", "shit", "fuck", "fucking", "ass", "crap", "bullshit"]

    on_slide_hits: list[str] = []
    spoken_hits: list[str] = []

    for s in outline.slides:
        # Declared labels are rendered on-slide text too.
        blob = " | ".join(
            [_slide_text_blob(s), *(label.text for label in s.labels)]
        ).lower()
        for w in words:
            if re.search(rf"\b{re.escape(w)}\b", blob):
                on_slide_hits.append(f'"{w}" on slide {s.n}')

    for location, line in _all_script_lines(outline):
        lower = line.lower()
        for w in words:
            if re.search(rf"\b{re.escape(w)}\b", lower):
                spoken_hits.append(f'"{w}" in {location}')

    if "none" in register.lower() and (on_slide_hits or spoken_hits):
        return "FAIL", (
            f"register '{register}' — on-slide: {len(on_slide_hits)}; "
            f"spoken: {len(spoken_hits)}"
        )
    if on_slide_hits and "never on slide" in register.lower():
        return "FAIL", (
            f"register '{register}' — on-slide hits forbidden: {on_slide_hits[:5]}"
        )
    if on_slide_hits:
        return "WARN", (
            f"register '{register}' — {len(on_slide_hits)} on-slide instances "
            f"(limits deck reuse): {on_slide_hits[:5]}"
        )
    return (
        "PASS",
        f"register '{register}' applied; {len(spoken_hits)} spoken, 0 on-slide",
    )


# A hashtag, but not a CSS hex colour with a digit (#0f0, #1a2b, #1a2b3c,
# #1a2b3c4d); all-letter tags such as #DDD or #ADD stay hashtags.
_HASHTAG = re.compile(
    r"(?<!\w)#(?!(?=[0-9a-f]*\d)(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b)\w+"
)
_FOOTER_DESCRIPTORS = {
    "@handle": re.compile(r"(?<!\w)@\w+"),
    "#conference": _HASHTAG,
    "#topic": _HASHTAG,
    "website": re.compile(r"[\w-]+(?:\.[\w-]+)+"),
}


def check_branding(outline: _os.Outline, profile: dict) -> tuple[str, str]:
    """Footer must include every required element from the speaker profile.

    Poster-theatrical decks use only the shared `embedded_footer`, whether
    baked into the artwork or stamped via `footer_style`. Other decks search
    slide text overlays, where their footer is rendered; the visual is art
    direction (colours such as #DDD are not hashtags).
    `@handle` and `website` require the profile's own `speaker.handle` and
    `speaker.website` when set. Otherwise match descriptors by token kind,
    one distinct token per descriptor, and other elements as
    case-insensitive substrings after stripping `{placeholder}` text.
    """
    anchor = outline.style_anchor
    if anchor and anchor.composition == _os.Composition.poster_theatrical:
        footer_text = anchor.embedded_footer or ""
    else:
        footer_text = " ".join(s.text_overlay or "" for s in outline.slides)
    return check_footer_elements(footer_text, profile, "outline")


def check_footer_elements(
    footer_text: str, profile: dict, location: str
) -> tuple[str, str]:
    """Check the supplied text using the profile's footer convention."""
    footer = profile.get("design_rules", {}).get("footer") or {}
    elements = footer.get("elements") or []
    if not elements:
        return "WARN", "speaker profile has no design_rules.footer.elements — skipping"

    blob = footer_text.lower()
    missing: list[str] = []
    # Descriptors of one kind (#conference, #topic) each need their own token.
    used: dict[str, set[str]] = {}
    speaker = profile.get("speaker") or {}
    handle = (speaker.get("handle") or "").strip().lower().lstrip("@")
    site = re.sub(
        r"^(?:https?://)?(?:www\.)?|/+$",
        "",
        (speaker.get("website") or "").strip().lower(),
    )
    # Whole tokens only: @jbaruch2 is not @jbaruch, examplex.io is not x.io.
    known_values = {
        "@handle": re.compile(rf"(?<!\w)@{re.escape(handle)}(?!\w)")
        if handle
        else None,
        "website": (
            re.compile(
                rf"(?<![\w.-])(?:https?://)?(?:www\.)?{re.escape(site)}(?![\w-]|\.\w)"
            )
            if site
            else None
        ),
    }
    for elem in elements:
        elem_l = (elem or "").lower().strip()
        if not elem_l:
            continue
        # Strip template placeholders like {conference}/{topic} before matching
        elem_l = re.sub(r"\{[^}]+\}", "", elem_l).strip()
        if not elem_l:
            continue
        known = known_values.get(elem_l)
        pattern = _FOOTER_DESCRIPTORS.get(elem_l)
        if known:
            # The profile names the speaker's own handle or site: require it.
            found = known.search(blob) is not None
        elif pattern:
            taken = used.setdefault(pattern.pattern, set())
            token = next((t for t in pattern.findall(blob) if t not in taken), None)
            found = token is not None
            if token is not None:
                taken.add(token)
        else:
            found = elem_l in blob
        if not found:
            missing.append(elem)
    if missing:
        return "FAIL", f"required footer elements not detected in {location}: {missing}"
    return "PASS", f"all required footer elements present ({len(elements)})"


def check_pattern_history(
    status: CreatorPatternHistoryStatus,
) -> tuple[str, str]:
    """Report the independent authorization state for catalog history."""
    if status.history_enabled:
        domains = ", ".join(status.available_classification_domains)
        return (
            "PASS",
            "policy-bound domains enabled for the exact current catalog/scoring "
            f"generation ({status.scored_talk_count} talks; "
            f"source={status.history_source}; domains={domains})",
        )
    return "WARN", disabled_history_warning(status)


def recurring_pattern_history_items(
    pattern_profile: Mapping[str, object] | None,
    status: CreatorPatternHistoryStatus,
) -> list[dict[str, object]]:
    """Return high/moderate recurrence rows from the authorized derived lane."""
    if not status.domain_available("antipattern_recurrence"):
        return []

    assert isinstance(pattern_profile, Mapping)  # shared assessment postcondition
    classifications = pattern_profile.get("antipattern_classifications")
    assert isinstance(classifications, list)  # shared assessment postcondition

    trends: dict[str, str] = {}
    if status.domain_available("trends"):
        trend_analysis = pattern_profile.get("trend_analysis")
        if isinstance(trend_analysis, Mapping):
            movements = trend_analysis.get("antipattern_movements")
            if isinstance(movements, list):
                for movement in movements:
                    if not isinstance(movement, Mapping):
                        continue
                    pattern_id = movement.get("pattern_id")
                    direction = movement.get("movement")
                    if isinstance(pattern_id, str) and direction in {
                        "increasing",
                        "decreasing",
                        "stable",
                        "indeterminate",
                    }:
                        trends[pattern_id] = str(direction)

    items: list[dict[str, object]] = []
    for item in classifications:
        if not isinstance(item, Mapping) or item.get("classification") not in {
            "high_frequency",
            "moderate_frequency",
        }:
            continue
        pattern_id = item.get("pattern_id")
        if not isinstance(pattern_id, str) or not pattern_id:
            continue
        evidence = item.get("evidence")
        if not isinstance(evidence, Mapping):
            continue
        record: dict[str, object] = {
            "pattern_id": pattern_id,
            "recurrence_classification": item["classification"],
            "evidence": dict(evidence),
        }
        if pattern_id in trends:
            record["trend"] = trends[pattern_id]
        items.append(record)
    return items


def suppressed_pattern_history_fields(
    status: CreatorPatternHistoryStatus,
) -> list[str]:
    """List each unavailable derived field family without collapsing domains."""
    suppressed = ["legacy_pattern_guardrails", "legacy_pattern_badges"]
    if not status.domain_available("mastery_and_novelty"):
        suppressed.extend(
            ["mastery_levels", "never_used_patterns", "strengths", "new_to_you"]
        )
    if not status.domain_available("underuse"):
        suppressed.append("underused_patterns")
    if not status.domain_available("signature_combinations"):
        suppressed.append("signature_combinations")
    if not status.domain_available("antipattern_recurrence"):
        suppressed.append("recurring_antipatterns")
    if not status.domain_available("trends"):
        suppressed.extend(["score_trend", "pattern_breadth.trend", "score_drivers"])
    if not status.domain_available("modes"):
        suppressed.append("by_mode")
    return suppressed


# ── Main ─────────────────────────────────────────────────────────────


def footer_profile_error(profile: dict[str, object]) -> str | None:
    """Distinguish absent requirements from invalid strategy inputs."""
    rules = profile.get("design_rules", {})
    if not isinstance(rules, dict):
        return "design_rules must be an object"
    footer = rules.get("footer", {})
    if not isinstance(footer, dict):
        return "design_rules.footer must be an object"
    elements = footer.get("elements", [])
    if not isinstance(elements, list) or any(
        not isinstance(item, str) or not item.strip() for item in elements
    ):
        return "design_rules.footer.elements must be an array of nonblank strings"

    speaker = profile.get("speaker", {})
    if not isinstance(speaker, dict):
        return "speaker must be an object"
    for field in ("handle", "website"):
        if not isinstance(speaker.get(field, ""), str):
            return f"speaker.{field} must be a string"
    return None


def main(argv: list[str]) -> int:
    if len(argv) not in {3, 4}:
        print(
            f"Usage: {argv[0]} <outline.yaml> <speaker-profile.json|-> "
            "[rhetoric-style-summary.md]\n"
            f"       {argv[0]} --embedded-footer <footer-text> <speaker-profile.json|->",
            file=sys.stderr,
        )
        return 2

    footer_only = argv[1] == "--embedded-footer"
    if footer_only and len(argv) != 4:
        print(
            "--embedded-footer requires footer text and a speaker profile",
            file=sys.stderr,
        )
        return 2
    profile_path = argv[3] if footer_only else argv[2]

    profile_load_error: str | None = None
    if profile_path == "-":
        profile: dict[str, object] = {}
    else:
        try:
            with open(profile_path) as f:
                raw_profile = json.load(f)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raw_profile = {}
            profile_load_error = f"failed to load {profile_path}: {exc}"
        if isinstance(raw_profile, dict):
            profile = raw_profile
        else:
            profile = {}
            profile_load_error = (
                f"failed to load {profile_path}: profile must be an object"
            )

    if footer_only:
        if profile_load_error is not None:
            print(
                f"{profile_load_error}. Supply a readable JSON profile object "
                "at the correct path and rerun the check.",
                file=sys.stderr,
            )
            return 2
        if error := footer_profile_error(profile):
            print(
                f"Invalid profile {profile_path}: {error}. Fix the field and rerun the check.",
                file=sys.stderr,
            )
            return 2
        status, detail = check_footer_elements(argv[2], profile, "embedded footer")
        if status == "FAIL":
            print(
                f"{detail}. Add the missing elements and rerun the check.",
                file=sys.stderr,
            )
            return 1
        print(json.dumps({"status": status, "detail": detail}))
        return 0

    outline_path = argv[1]
    try:
        outline = _os.load_outline(outline_path)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        print(f"failed to load {outline_path}: {exc}", file=sys.stderr)
        return 1

    profile_only_resolution = resolve_creator_pattern_history(profile)
    summary_path: Path | None = None
    if not profile_only_resolution.status.history_enabled and len(argv) == 4:
        summary_path = Path(argv[3])
    elif profile_load_error is not None:
        print(profile_load_error, file=sys.stderr)
        return 1

    try:
        history_resolution = resolve_creator_pattern_history(profile, summary_path)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"failed to load {summary_path}: {exc}", file=sys.stderr)
        return 1
    history_status = history_resolution.status
    checks = [
        ("Pattern history", check_pattern_history(history_status)),
        ("Slide budget", check_slide_budget(outline, profile)),
        ("Act 1 ratio", check_act1_ratio(outline, profile)),
        ("Branding", check_branding(outline, profile)),
        ("Profanity", check_profanity(outline, profile)),
        ("Data attribution", check_data_attribution(outline)),
        ("Closing", check_closing(outline)),
        ("Cut lines", check_cut_lines(outline, profile)),
    ]

    suppressed_fields = suppressed_pattern_history_fields(history_status)
    report = {
        "schema_version": 1,
        "talk_title": outline.talk.title,
        "checks": [
            {"name": name, "status": label, "detail": detail}
            for name, (label, detail) in checks
        ],
        "pattern_history": {
            **history_status.as_dict(),
            "suppressed_fields": suppressed_fields,
        },
        "recurring_antipatterns": recurring_pattern_history_items(
            history_resolution.pattern_profile,
            history_status,
        ),
        "contextual_taxonomy_scan": {
            "enabled": True,
            "scope": "current_outline",
            "history_independent": True,
        },
        "required_companion_check": (
            "skills/presentation-creator/scripts/check-rhetorical.py"
        ),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
