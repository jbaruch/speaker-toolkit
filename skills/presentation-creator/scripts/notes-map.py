#!/usr/bin/env python3
"""notes-map.py — render the presenter-notes map from outline.yaml.

Prints JSON to stdout: ``{"<0-based deck slide #>": "notes", ...}``, one key per
outline slide, keyed on the deck as built from the outline (before build
expansion). That is the ``--notes`` input of ``build-expansion-manifest.py`` and,
for a deck without builds, the notes JSON ``inject-notes.sh`` takes.

Each slide's note has one line per ``script`` item the presenter can use:

- ``line`` and ``parenthetical`` items pass through as written; a speaker-
  attributed item becomes ``Speaker: text``.
- A bare ``BUILD NN`` cue becomes the exact marker ``[BUILD NN]`` (zero-padded),
  where the build expansion splits the note across frames.
- The ``SLIDE N UP`` head of a cue is dropped: N is the outline number, which
  is wrong on the expanded deck, and the slide being up is what the presenter
  already sees. A direction after it (``SLIDE 4 UP — pause for the vote``)
  stays as ``[pause for the vote]``; a trailing ``BUILD NN`` does not.
- Production-only cues (``PUBLISHING:``) are dropped.
- Every other cue stays as ``[CUE]``, a direction the presenter acts on.

The outline loads as ``build-expansion-manifest.py`` loads it (the partial view,
every slide-level check applied), so both key the same deck positions.
Interlude scripts have no deck slide and are not rendered. ``extract-script.py``
(the rehearsal script.md) keeps every cue.

Exit codes: 0 success, 1 unreadable, invalid or non-current outline, 2 usage.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import yaml  # noqa: E402

import outline_schema as _os  # noqa: E402

_BUILD_CUE = re.compile(r"BUILD (\d+)")
# "SLIDE N UP", optionally followed by a separator and a further direction.
_SLIDE_UP_CUE = re.compile(r"SLIDE \d+ UP\b\s*(?:[—–:;,-]\s*)?(.*)", re.DOTALL)
_PRODUCTION_PREFIXES = ("PUBLISHING:",)


def note_line(item: _os.ScriptItem) -> str | None:
    """The presenter-notes line for one script item, or None to drop it."""
    if item.cue is not None:
        cue = item.cue.strip()
        build = _BUILD_CUE.fullmatch(cue)
        if build is not None:
            return f"[BUILD {int(build.group(1)):02d}]"
        slide_up = _SLIDE_UP_CUE.match(cue)
        if slide_up is not None:
            # Keep a direction that follows the slide change; a trailing
            # BUILD NN only restates the first frame and is not a split point.
            cue = slide_up.group(1).strip()
            if not cue or _BUILD_CUE.fullmatch(cue):
                return None
        if cue.upper().startswith(_PRODUCTION_PREFIXES):
            return None
        return f"[{cue}]"
    text = item.line if item.line is not None else (item.parenthetical or "")
    return f"{item.speaker}: {text}" if item.speaker else text


def render(outline: _os.PartialOutline) -> dict[str, str]:
    """The whole deck's notes map, keyed on 0-based pre-expansion positions."""
    numbers = [slide.n for slide in outline.slides]
    duplicates = sorted({n for n in numbers if numbers.count(n) > 1})
    if duplicates:
        raise ValueError(f"duplicate slide numbers {duplicates}; renumber slides[]")
    positions = _os.deck_positions(outline.slides)
    notes = {}
    for slide in sorted(outline.slides, key=lambda s: s.n):
        lines = [line for item in slide.script if (line := note_line(item))]
        notes[str(positions[slide.n] - 1)] = "\n".join(lines)
    return notes


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(
            "usage: notes-map.py <outline.yaml>\n"
            "       prints the presenter-notes JSON to stdout",
            file=sys.stderr,
        )
        return 2
    try:
        _os.require_current_outline(argv[1])
        outline = _os.load_outline_partial(argv[1])
        notes = render(outline)
    except (OSError, yaml.YAMLError, ValueError, _os.OutlineVersionError) as exc:
        print(f"ERROR: failed to load {argv[1]}: {exc}", file=sys.stderr)
        return 1
    json.dump(notes, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
