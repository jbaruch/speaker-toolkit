#!/usr/bin/env python3
"""Maintain the content stamp in RunDeckOps.bas and export it for import.

The PowerPoint deck layer imports `RunDeckOps.bas` into DeckOps.pptm. A saved
.pptm gives up no VBA source, so a content stamp travelling INSIDE the module
(`DECKOPS_STAMP`, returned by the module's DeckOpsVersion() macro) is the only
way deckops-doctor.py can tell a stale import from a current one.

Modes:
  stamp                  — recompute the content stamp inside RunDeckOps.bas.
                           Run after editing the .bas; the stamp is a digest of
                           the module text, so it cannot be hand-bumped wrong.
  export --to DIR        — copy RunDeckOps.bas into DIR and print its path. DIR is
                           a location the user can actually reach in PowerPoint's
                           VBA-editor Import panel: an installed plugin lives under
                           a hidden install directory such as `.claude/skills/`
                           that a macOS open panel does not show, so the import
                           path has to leave the plugin tree entirely.
  check                  — assert the stamp in RunDeckOps.bas is current. Exit 1
                           listing drift (the CI guard).

The mapping is deterministic file copy -> script, not LLM (rules/script-delegation.md).
The VBA side can't run in CI; this tool is unit-tested in
tests/test_deck_driver_mirrors.py.

Stdout: one JSON object per mode (`rules/script-delegation.md` Script
Requirements). Stderr: actionable diagnostics. Exit non-zero on failure and on
`check` drift.

Usage:
    sync-deck-drivers.py {stamp|export|check} [--dir DIR] [--to DIR]

DIR defaults to this script's own directory (the scripts dir holding the drivers).
"""

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

# The one driver carrying a content stamp, and the exact line shape holding it.
# A saved .pptm gives up no VBA source, so a stamp travelling INSIDE the module is
# the only thing a running PowerPoint can hand back to prove which build of the
# macro was imported. Content-addressed rather than hand-bumped: an editor who
# forgets to bump a counter ships a lie, and this one cannot be forgotten because
# `stamp` recomputes it and `check` fails on drift.
STAMP_DRIVER = "RunDeckOps.bas"
STAMP_PREFIX = 'Public Const DECKOPS_STAMP As String = "'
STAMP_SUFFIX = '"'
STAMP_PLACEHOLDER = "0" * 16
STAMP_LEN = 16


def _stamp_line_bounds(text: str) -> tuple[int, int]:
    """Return the (start, end) offsets of the stamp literal, or raise ValueError."""
    start = text.find(STAMP_PREFIX)
    if start < 0:
        raise ValueError(
            f"{STAMP_DRIVER} has no {STAMP_PREFIX.strip()}... line — restore it from "
            "git; deckops-doctor.py cannot detect a stale macro import without it"
        )
    if text.find(STAMP_PREFIX, start + 1) >= 0:
        raise ValueError(
            f"{STAMP_DRIVER} has more than one {STAMP_PREFIX.strip()}... line — "
            "delete the duplicates, leaving exactly one"
        )
    value_at = start + len(STAMP_PREFIX)
    end = text.find(STAMP_SUFFIX, value_at)
    if end < 0:
        raise ValueError(f"{STAMP_DRIVER} stamp literal is unterminated")
    return value_at, end


def read_stamp(text: str) -> str:
    """The stamp currently written into the module text."""
    a, b = _stamp_line_bounds(text)
    return text[a:b]


def compute_stamp(text: str) -> str:
    """The stamp the module text SHOULD carry: a digest of itself, stamp masked."""
    a, b = _stamp_line_bounds(text)
    masked = text[:a] + STAMP_PLACEHOLDER + text[b:]
    return hashlib.sha256(masked.encode("utf-8")).hexdigest()[:STAMP_LEN]


def restamp(base: Path) -> tuple[str, bool]:
    """Write the current content stamp into the stamped driver.

    Returns (stamp, changed). Idempotent: a second run is a no-op.
    """
    src = base / STAMP_DRIVER
    if not src.exists():
        raise FileNotFoundError(
            f"{src} not found — reinstall the plugin or restore it from git"
        )
    text = src.read_text(encoding="utf-8")
    want = compute_stamp(text)
    if read_stamp(text) == want:
        return want, False
    a, b = _stamp_line_bounds(text)
    src.write_text(text[:a] + want + text[b:], encoding="utf-8")
    return want, True


def export_stamped_driver(base: Path, dest_dir: Path) -> Path:
    """Copy RunDeckOps.bas into dest_dir. Returns the path.

    Idempotent: an identical copy already there is left alone.
    """
    src = base / STAMP_DRIVER
    if not src.exists():
        raise FileNotFoundError(f"{src} not found — reinstall the plugin")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / STAMP_DRIVER
    if not dest.exists() or dest.read_bytes() != src.read_bytes():
        shutil.copyfile(src, dest)
    return dest


def check(base: Path) -> list[str]:
    """Return a list of stamp problems (empty == current)."""
    problems: list[str] = []
    src = base / STAMP_DRIVER
    if not src.exists():
        return [f"{src} not found — reinstall the plugin"]
    text = src.read_text(encoding="utf-8")
    try:
        have, want = read_stamp(text), compute_stamp(text)
    except ValueError as e:
        problems.append(str(e))
    else:
        if have != want:
            problems.append(
                f"{STAMP_DRIVER} content stamp is stale ({have} != {want}) — "
                "run: sync-deck-drivers.py stamp"
            )
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Maintain the content stamp in RunDeckOps.bas and export it for import."
    )
    ap.add_argument("mode", choices=("stamp", "export", "check"))
    ap.add_argument(
        "--to",
        type=Path,
        help="export: the directory to copy RunDeckOps.bas into (required for export)",
    )
    ap.add_argument(
        "--dir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="the scripts dir holding the drivers (default: this script's dir)",
    )
    args = ap.parse_args(argv)
    base = args.dir

    if not base.is_dir():
        print(f"ERROR: --dir not found: {base}", file=sys.stderr)
        return 2

    if args.mode == "export":
        if args.to is None:
            print(
                "ERROR: export needs --to DIR — the directory to copy "
                f"{STAMP_DRIVER} into, e.g. <vault>/.deckops",
                file=sys.stderr,
            )
            return 2
        try:
            dest = export_stamped_driver(base, args.to.expanduser())
        except (FileNotFoundError, OSError) as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(json.dumps({"exported": str(dest)}))
        return 0

    if args.mode == "stamp":
        try:
            stamp, changed = restamp(base)
        except (FileNotFoundError, ValueError) as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(json.dumps({"stamp": stamp, "changed": changed}))
        return 0

    # check
    problems = check(base)
    print(json.dumps({"ok": not problems, "problems": problems}))
    if problems:
        print("deck-driver stamp drift:", file=sys.stderr)
        for p in problems:
            print("  - " + p, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
