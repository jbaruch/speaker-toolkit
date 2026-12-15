#!/usr/bin/env python3
"""Render the declared slide labels from outline.yaml as Markdown on stdout."""

from __future__ import annotations

import sys
from collections import defaultdict

import yaml
from pydantic import ValidationError

import outline_schema


def render(outline: outline_schema.Outline) -> str:
    lines = [
        "> Generated from `outline.yaml`. Do not edit.",
        "",
        f"# {outline.talk.title} — Labels",
        "",
    ]
    by_chapter: dict[str, list[outline_schema.Slide]] = defaultdict(list)
    for slide in outline.slides:
        if slide.labels:
            by_chapter[slide.chapter].append(slide)

    if not by_chapter:
        lines.append("No declared slide labels.")

    for chapter in outline.chapters:
        if chapter.id not in by_chapter:
            continue
        lines.extend([f"## {chapter.title}", ""])
        for slide in by_chapter[chapter.id]:
            overlay = (slide.text_overlay or "").strip()
            heading = f"### Slide {slide.n}"
            if overlay.lower() != "none":
                heading += " — " + " / ".join((overlay or slide.title).splitlines())
            lines.extend([heading, ""])
            for label in slide.labels:
                row = f"{label.text} <- {label.object}"
                lines.append("- " + row.replace("\n", "\n  "))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(
            "usage: extract-labels.py <outline.yaml>\n"
            "       prints labels.md to stdout",
            file=sys.stderr,
        )
        return 2
    try:
        outline = outline_schema.load_outline(argv[1])
    except (OSError, UnicodeError, yaml.YAMLError, ValidationError) as exc:
        print(
            f"failed to load {argv[1]}: {exc}\n"
            "Fix the outline path or the reported outline error, then rerun.",
            file=sys.stderr,
        )
        return 1
    sys.stdout.write(render(outline))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
