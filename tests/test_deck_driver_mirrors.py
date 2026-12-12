"""Tests for sync-deck-drivers.py — the RunDeckOps.bas stamp and export tool.

Two layers here:
- behavior tests on a synthetic temp dir (deterministic, no real drivers)
- a repo guard asserting the committed RunDeckOps.bas carries a current stamp (so
  a forgotten `sync-deck-drivers.py stamp` after editing it fails CI)
"""

import os

import pytest

SCRIPTS_PC = os.path.join(
    os.path.dirname(__file__),
    os.pardir,
    "skills",
    "presentation-creator",
    "scripts",
)


# --- content stamp -----------------------------------------------------------
#
# The stamp rides INSIDE RunDeckOps.bas because a saved DeckOps.pptm gives up no
# VBA source: asking the running PowerPoint for DeckOpsVersion() is the only way
# to see which build was imported. Content-addressed rather than hand-bumped, so
# an editor cannot ship a lie by forgetting to bump a counter.


def _stamped(sync_deck_drivers, tmp_path, body: str, stamp: str = "0" * 16):
    p = tmp_path / sync_deck_drivers.STAMP_DRIVER
    p.write_text(
        f"{body}\n{sync_deck_drivers.STAMP_PREFIX}{stamp}"
        f"{sync_deck_drivers.STAMP_SUFFIX}\n",
        encoding="utf-8",
    )
    return p


def test_restamp_writes_a_digest_and_is_idempotent(sync_deck_drivers, tmp_path):
    _stamped(sync_deck_drivers, tmp_path, "Sub A()\nEnd Sub")
    first, changed = sync_deck_drivers.restamp(tmp_path)
    assert changed is True
    assert len(first) == sync_deck_drivers.STAMP_LEN
    second, changed_again = sync_deck_drivers.restamp(tmp_path)
    assert (second, changed_again) == (first, False)


def test_stamp_changes_when_the_macro_body_changes(sync_deck_drivers, tmp_path):
    _stamped(sync_deck_drivers, tmp_path, "Sub A()\nEnd Sub")
    before, _ = sync_deck_drivers.restamp(tmp_path)
    _stamped(
        sync_deck_drivers, tmp_path, "Sub A()\n' behaviour change\nEnd Sub", before
    )
    after, changed = sync_deck_drivers.restamp(tmp_path)
    assert changed is True
    assert after != before


def test_stamp_does_not_depend_on_the_stamp_already_there(sync_deck_drivers, tmp_path):
    """Otherwise the digest would chase its own tail and never converge."""
    _stamped(sync_deck_drivers, tmp_path, "Sub A()\nEnd Sub", "deadbeefdeadbeef")
    from_one, _ = sync_deck_drivers.restamp(tmp_path)
    _stamped(sync_deck_drivers, tmp_path, "Sub A()\nEnd Sub", "0123456789abcdef")
    from_other, _ = sync_deck_drivers.restamp(tmp_path)
    assert from_one == from_other


def test_check_flags_a_stale_stamp(sync_deck_drivers, tmp_path):
    _stamped(sync_deck_drivers, tmp_path, "Sub A()\nEnd Sub", "stalestalestale0")
    problems = sync_deck_drivers.check(tmp_path)
    assert any("content stamp is stale" in x for x in problems)
    assert any("sync-deck-drivers.py stamp" in x for x in problems)


def test_check_passes_after_restamp(sync_deck_drivers, tmp_path):
    _stamped(sync_deck_drivers, tmp_path, "Sub A()\nEnd Sub", "stalestalestale0")
    sync_deck_drivers.restamp(tmp_path)
    assert sync_deck_drivers.check(tmp_path) == []


def test_check_ignores_stray_txt_files_and_other_drivers(sync_deck_drivers, tmp_path):
    """Only the stamp is checked: no mirror, orphan or sibling-driver verdicts."""
    _stamped(sync_deck_drivers, tmp_path, "Sub A()\nEnd Sub")
    sync_deck_drivers.restamp(tmp_path)
    (tmp_path / "Ghost.bas.txt").write_text("no source")
    (tmp_path / "x.applescript").write_text("on run\nend run\n")
    assert sync_deck_drivers.check(tmp_path) == []


def test_check_reports_a_missing_bas(sync_deck_drivers, tmp_path):
    problems = sync_deck_drivers.check(tmp_path)
    assert any("reinstall the plugin" in p for p in problems)


def test_the_mirror_mode_is_gone(sync_deck_drivers, tmp_path):
    for mode in ("mirror", "materialize"):
        with pytest.raises(SystemExit):
            sync_deck_drivers.main([mode, "--dir", str(tmp_path)])


def test_missing_stamp_line_is_a_named_error(sync_deck_drivers, tmp_path):
    (tmp_path / sync_deck_drivers.STAMP_DRIVER).write_text("Sub A()\nEnd Sub\n")
    with pytest.raises(ValueError, match="has no"):
        sync_deck_drivers.restamp(tmp_path)


def test_duplicate_stamp_lines_are_a_named_error(sync_deck_drivers, tmp_path):
    line = f"{sync_deck_drivers.STAMP_PREFIX}{'0' * 16}{sync_deck_drivers.STAMP_SUFFIX}"
    (tmp_path / sync_deck_drivers.STAMP_DRIVER).write_text(f"{line}\n{line}\n")
    with pytest.raises(ValueError, match="more than one"):
        sync_deck_drivers.restamp(tmp_path)


def test_committed_stamp_is_current_per_check(sync_deck_drivers):
    from pathlib import Path

    problems = sync_deck_drivers.check(Path(SCRIPTS_PC).resolve())
    assert problems == [], "RunDeckOps.bas stamp drift:\n" + "\n".join(problems)


def test_committed_bas_carries_a_current_stamp(sync_deck_drivers):
    """The shipped module must state its own identity truthfully."""
    from pathlib import Path

    src = Path(SCRIPTS_PC).resolve() / sync_deck_drivers.STAMP_DRIVER
    text = src.read_text(encoding="utf-8")
    assert sync_deck_drivers.read_stamp(text) == sync_deck_drivers.compute_stamp(text)


def test_committed_bas_exposes_the_stamp_to_applescript(sync_deck_drivers):
    """deckops-doctor.py reads it by calling this macro; without it, no staleness check."""
    from pathlib import Path

    text = (Path(SCRIPTS_PC).resolve() / sync_deck_drivers.STAMP_DRIVER).read_text(
        encoding="utf-8"
    )
    assert "Public Function DeckOpsVersion()" in text
    assert "DeckOpsVersion = DECKOPS_STAMP" in text


# --- export ------------------------------------------------------------------


def test_export_copies_the_bas_to_a_reachable_directory(sync_deck_drivers, tmp_path):
    src_dir, dest_dir = tmp_path / "plugin", tmp_path / "vault" / ".deckops"
    src_dir.mkdir()
    _stamped(sync_deck_drivers, src_dir, "Sub A()\nEnd Sub")
    dest = sync_deck_drivers.export_stamped_driver(src_dir, dest_dir)
    assert dest == dest_dir / sync_deck_drivers.STAMP_DRIVER
    assert dest.read_bytes() == (src_dir / sync_deck_drivers.STAMP_DRIVER).read_bytes()


def test_export_is_idempotent(sync_deck_drivers, tmp_path):
    src_dir, dest_dir = tmp_path / "plugin", tmp_path / "out"
    src_dir.mkdir()
    _stamped(sync_deck_drivers, src_dir, "Sub A()\nEnd Sub")
    first = sync_deck_drivers.export_stamped_driver(src_dir, dest_dir)
    mtime = first.stat().st_mtime_ns
    again = sync_deck_drivers.export_stamped_driver(src_dir, dest_dir)
    assert again == first
    assert again.stat().st_mtime_ns == mtime


def test_export_refreshes_a_stale_copy(sync_deck_drivers, tmp_path):
    src_dir, dest_dir = tmp_path / "plugin", tmp_path / "out"
    src_dir.mkdir()
    dest_dir.mkdir()
    (dest_dir / sync_deck_drivers.STAMP_DRIVER).write_text("old export")
    _stamped(sync_deck_drivers, src_dir, "Sub A()\nEnd Sub")
    dest = sync_deck_drivers.export_stamped_driver(src_dir, dest_dir)
    assert dest.read_bytes() == (src_dir / sync_deck_drivers.STAMP_DRIVER).read_bytes()


def test_export_without_a_source_names_the_fix(sync_deck_drivers, tmp_path):
    src_dir = tmp_path / "plugin"
    src_dir.mkdir()
    (src_dir / "RunDeckOps.bas.txt").write_text("a leftover mirror is never read")
    with pytest.raises(FileNotFoundError, match="reinstall the plugin"):
        sync_deck_drivers.export_stamped_driver(src_dir, tmp_path / "out")
