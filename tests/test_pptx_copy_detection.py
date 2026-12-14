"""Copy classification through catalog planning, owner writes, and sweep."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_catalog_pptx_deck import (
    DECK,
    SCRIPTS,
    TALK,
    _deck,
    _result,
    _write_database,
    _write_extraction,
    catalog_deck,
    mutate,
)
from test_pptx_attestation import apply
from test_sweep_pptx_talk_identity import sweep

COPY = "Voxxed Days Ticino/2025/DevOps for Developers v2.pptx"


def make_copy(root: Path) -> None:
    (root / COPY).write_bytes((root / DECK).read_bytes())


def prepare_bound(root: Path):
    _deck(root)
    _write_database(root, root)
    return apply(
        root,
        catalog_deck.execute(
            root, extraction=_write_extraction(root, _result(root, DECK))
        )["mutation_plan"],
    )


def catalog_copy(root: Path):
    return catalog_deck.execute(
        root, extraction=_write_extraction(root, _result(root, COPY))
    )


def test_stored_digest_uses_canonical_deck_identity_and_excludes_copies(tmp_path):
    original = _deck(tmp_path)
    alias = tmp_path / "alias.pptx"
    os.link(tmp_path / original, alias)
    make_copy(tmp_path)
    identity = _result(tmp_path, original)["input_fingerprint"]
    rows = [
        {"pptx_path": original, "identity_assessment": {"source_identity": identity}},
        {
            "pptx_path": str(alias),
            "visual_evidence": {"source_fingerprint": identity},
        },
        {
            "pptx_path": COPY,
            "artifact_role": "copy",
            "visual_evidence": {"source_fingerprint": identity},
        },
    ]

    assert catalog_deck.catalog_source_digests(rows, tmp_path) == {
        identity["digest"]: {catalog_deck.deck_locator_key(str(alias), tmp_path)}
    }


def test_copy_of_unavailable_original_is_cataloged_without_a_binding(
    tmp_path, monkeypatch, preflight_vault
):
    prepare_bound(tmp_path)
    make_copy(tmp_path)
    # Simulate the provider refusing to open the original while its directory
    # entry and stored evidence remain visible.
    import pptx_catalog_selection
    import pptx_deck_facts

    for module in (pptx_catalog_selection, pptx_deck_facts):
        open_descriptor = module.open_contained_descriptor

        def unavailable(root, parts, open_descriptor=open_descriptor):
            if tuple(parts) == Path(DECK).parts:
                return None
            return open_descriptor(root, parts)

        monkeypatch.setattr(module, "open_contained_descriptor", unavailable)

    report = catalog_copy(tmp_path)
    assert report["decks"][0]["artifact_role"] == "copy"
    assert report["decks"][0]["assessment"]["schema_version"] == 7
    db = apply(tmp_path, report["mutation_plan"])
    original, copied = db["pptx_catalog"]
    assert original["talk_filename"] == TALK["filename"]
    assert (
        copied["schema_version"],
        copied["artifact_role"],
        copied["talk_filename"],
    ) == (
        4,
        "copy",
        None,
    )

    rows = sweep.execute(tmp_path)["rows"]
    assert rows[1]["artifact_role"] == "copy"
    assert rows[1]["disposition"] == "unbound_row"
    assert rows[0]["deck_facts_reason_code"] == "deck_facts_unreadable"

    scoped = preflight_vault.run_preflight(tmp_path, evidence_filenames=frozenset())
    assert scoped["ok"], scoped["findings"]
    validator = preflight_vault.VaultPreflight(
        db, tmp_path, tmp_path / "tracking-database.json"
    )
    validator.config = db["config"]
    validator._check_pptx_talk_identity()
    assert [finding["code"] for finding in validator.findings] == [
        "pptx_talk_binding_source_unobservable"
    ]


def test_readable_original_keeps_binding_without_copy_rival(tmp_path):
    prepare_bound(tmp_path)
    make_copy(tmp_path)
    copied = catalog_copy(tmp_path)
    assert copied["decks"][0]["disposition"] == "catalog_unbound"
    apply(tmp_path, copied["mutation_plan"])

    report = sweep.execute(tmp_path, emit_mutations=True)
    assert report["unresolved_binding_count"] == 0
    assert [row["artifact_role"] for row in report["rows"]] == ["delivery", "copy"]


def test_removed_original_row_leaves_copy_eligible_and_invalidates_old_plan(tmp_path):
    prepare_bound(tmp_path)
    make_copy(tmp_path)
    plan = catalog_copy(tmp_path)["mutation_plan"]
    _write_database(tmp_path, tmp_path)

    with pytest.raises(mutate.TrackingDatabaseMutationError, match="no longer matches"):
        apply(tmp_path, plan)
    report = catalog_copy(tmp_path)
    assert report["decks"][0]["disposition"] == "bind"
    db = apply(tmp_path, report["mutation_plan"])
    assert db["talks"][0]["pptx_path"] == COPY


def test_identical_uncataloged_pair_is_held_until_owner_attests_copy(tmp_path):
    _deck(tmp_path)
    make_copy(tmp_path)
    _write_database(tmp_path, tmp_path)
    extraction = _write_extraction(
        tmp_path, _result(tmp_path, DECK), _result(tmp_path, COPY)
    )

    report = catalog_deck.execute(tmp_path, extraction=extraction)
    assert report["mutation_plan"]["mutations"] == []
    assert {
        entry["pptx_path"]: entry["identical_pptx_paths"] for entry in report["decks"]
    } == {DECK: [COPY], COPY: [DECK]}
    assert all(
        entry["disposition"] == "review_required"
        and entry["reason_codes"] == ["pptx_identical_copy_review"]
        for entry in report["decks"]
    )
    assert not catalog_deck.execute(
        tmp_path, extraction=extraction, selected_decks=[DECK]
    )["mutation_plan"]["mutations"]

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "attest-pptx-deck.py"),
            str(tmp_path),
            "--deck",
            COPY,
            "--no-talk",
            "--role",
            "copy",
            "--evidence",
            "Verified the copied folder",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    plan = json.loads(result.stdout)
    assert plan["mutations"][0]["record"]["schema_version"] == 2
    apply(tmp_path, plan)

    report = catalog_deck.execute(tmp_path, extraction=extraction)
    assert [entry["disposition"] for entry in report["decks"]] == [
        "bind",
        "catalog_unbound",
    ]
    apply(tmp_path, report["mutation_plan"])
    original, copied = sweep.execute(tmp_path)["rows"]
    assert original["disposition"] == "binding_confirmed"
    assert copied["artifact_role"] == "copy"
    assert "identity_owner_attested" in copied["reason_codes"]


def test_new_origin_invalidates_previously_planned_binding(tmp_path):
    _deck(tmp_path)
    make_copy(tmp_path)
    _write_database(tmp_path, tmp_path)
    old_plan = catalog_copy(tmp_path)["mutation_plan"]
    original = catalog_deck.execute(
        tmp_path, extraction=_write_extraction(tmp_path, _result(tmp_path, DECK))
    )
    apply(tmp_path, original["mutation_plan"])

    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="byte-identical copy"
    ):
        apply(tmp_path, old_plan)


def test_previously_cataloged_copy_is_reassessed_when_original_row_is_removed(tmp_path):
    prepare_bound(tmp_path)
    make_copy(tmp_path)
    db = apply(tmp_path, catalog_copy(tmp_path)["mutation_plan"])
    db["pptx_catalog"].pop(0)
    db["talks"][0].pop("pptx_path")
    (tmp_path / "tracking-database.json").write_text(json.dumps(db))

    report = catalog_copy(tmp_path)
    assert report["decks"][0]["disposition"] == "bind"
    db = apply(tmp_path, report["mutation_plan"])
    assert db["pptx_catalog"][0]["schema_version"] == 3
    assert db["talks"][0]["pptx_path"] == COPY
