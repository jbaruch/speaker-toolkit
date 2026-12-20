"""Copy classification through catalog planning, owner writes, and sweep."""

import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from test_catalog_pptx_deck import (
    DECK,
    OTHER_TALK,
    SCRIPTS,
    TALK,
    _deck,
    _result,
    _write_database,
    _write_extraction,
    catalog_deck,
    mutate,
)
from test_pptx_attestation import apply, attest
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
        {
            "pptx_path": original,
            "talk_filename": TALK["filename"],
            "identity_assessment": {"source_identity": identity},
        },
        {
            "pptx_path": str(alias),
            "talk_filename": TALK["filename"],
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

        def unavailable(
            root, parts, open_descriptor=open_descriptor, *, refuse_dataless=False
        ):
            if tuple(parts) == Path(DECK).parts:
                return None
            return open_descriptor(root, parts, refuse_dataless=refuse_dataless)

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


@pytest.mark.parametrize("original_first", [True, False])
@pytest.mark.parametrize("owner_refresh", [False, True])
def test_batch_copies_match_the_refreshed_original(
    tmp_path, original_first, owner_refresh
):
    prepare_bound(tmp_path)
    make_copy(tmp_path)
    with zipfile.ZipFile(tmp_path / DECK, "a") as archive:
        archive.comment = b"refreshed original"
    if owner_refresh:
        apply(
            tmp_path,
            attest.plan(
                tmp_path,
                deck=DECK,
                talk=TALK["filename"],
                role=None,
                evidence="Reviewed the updated original",
            ),
        )
    fresh_copy = "Voxxed Days Ticino/2025/Refreshed copy.pptx"
    (tmp_path / fresh_copy).write_bytes((tmp_path / DECK).read_bytes())
    paths = [DECK, COPY, fresh_copy]
    if not original_first:
        paths.reverse()

    report = catalog_deck.execute(
        tmp_path,
        extraction=_write_extraction(tmp_path, *(_result(tmp_path, p) for p in paths)),
    )
    mutations = report["mutation_plan"]["mutations"]
    assert [mutation["record"]["pptx_path"] for mutation in mutations] == [
        DECK,
        fresh_copy,
    ]
    assert {row["pptx_path"]: row["artifact_role"] for row in report["decks"]} == {
        DECK: "delivery",
        COPY: "delivery",
        fresh_copy: "copy",
    }
    assert (
        next(row for row in report["decks"] if row["pptx_path"] == COPY)["disposition"]
        == "review_required"
    )
    apply(tmp_path, report["mutation_plan"])
    assert sweep.execute(tmp_path)["unresolved_binding_count"] == 0


@pytest.mark.parametrize("owner_role", ["delivery", "backup"])
def test_owner_decision_supersedes_cataloged_copy(
    tmp_path, preflight_vault, owner_role
):
    prepare_bound(tmp_path)
    make_copy(tmp_path)
    if owner_role == "backup":
        apply(
            tmp_path,
            attest.plan(
                tmp_path, deck=COPY, talk=None, role="copy", evidence="Reviewed copy"
            ),
        )
    apply(tmp_path, catalog_copy(tmp_path)["mutation_plan"])
    talk = OTHER_TALK["filename"] if owner_role == "delivery" else None
    pending = apply(
        tmp_path,
        attest.plan(
            tmp_path,
            deck=COPY,
            talk=talk,
            role=None if talk else owner_role,
            evidence="Reviewed the correct role",
        ),
    )

    report = catalog_copy(tmp_path)
    assert [row["artifact_role"] for row in report["decks"]] == [owner_role]
    assert len(report["mutation_plan"]["mutations"]) == 1

    def identity_findings(database):
        validator = preflight_vault.VaultPreflight(
            database, tmp_path, tmp_path / "tracking-database.json"
        )
        validator.config = database["config"]
        validator._check_pptx_talk_identity()
        return [finding["code"] for finding in validator.findings]

    finding = (
        "pptx_copy_conflicts_with_owner_delivery"
        if talk
        else "pptx_copy_conflicts_with_owner_role"
    )
    pending_sweep = sweep.execute(tmp_path)
    assert pending_sweep["unresolved_binding_count"] == 1
    assert pending_sweep["rows"][1]["artifact_role"] == owner_role
    assert finding in pending_sweep["rows"][1]["reason_codes"]
    assert identity_findings(pending) == [finding]

    if talk:
        rival = _deck(
            tmp_path,
            "KubeCon Europe/2025/Securing the Software Supply Chain.pptx",
            title=OTHER_TALK["title"],
        )
        rival_report = catalog_deck.execute(
            tmp_path, extraction=_write_extraction(tmp_path, _result(tmp_path, rival))
        )
        assert rival_report["decks"][0]["reason_codes"] == [
            catalog_deck.REASON_TALK_ALREADY_BOUND
        ]
        assert rival_report["mutation_plan"]["mutations"] == []

    db = apply(tmp_path, report["mutation_plan"])
    rewritten = db["pptx_catalog"][1]
    assert rewritten["schema_version"] == 3
    assert "artifact_role" not in rewritten
    assert rewritten["talk_filename"] == talk
    if talk:
        assert db["talks"][1]["pptx_path"] == COPY
    settled = sweep.execute(tmp_path)
    assert settled["unresolved_binding_count"] == 0
    assert settled["rows"][1]["artifact_role"] == owner_role
    assert identity_findings(db) == []


@pytest.mark.parametrize("paths", [(DECK, COPY), (COPY, DECK)])
def test_promoted_copy_is_the_batch_original(tmp_path, paths):
    _deck(tmp_path)
    make_copy(tmp_path)
    _write_database(tmp_path, tmp_path)
    apply(
        tmp_path,
        attest.plan(
            tmp_path, deck=COPY, talk=None, role="copy", evidence="Reviewed copy"
        ),
    )
    apply(tmp_path, catalog_copy(tmp_path)["mutation_plan"])
    automatic = catalog_deck.execute(
        tmp_path, extraction=_write_extraction(tmp_path, _result(tmp_path, DECK))
    )["mutation_plan"]["mutations"][0]
    assert automatic["record"]["talk_filename"] == TALK["filename"]
    apply(
        tmp_path,
        attest.plan(
            tmp_path,
            deck=COPY,
            talk=OTHER_TALK["filename"],
            role=None,
            evidence="Reviewed which deck was delivered",
        ),
    )
    promoted = catalog_copy(tmp_path)["mutation_plan"]["mutations"][0]

    report = catalog_deck.execute(
        tmp_path,
        extraction=_write_extraction(tmp_path, *(_result(tmp_path, p) for p in paths)),
    )
    plan = report["mutation_plan"]
    db_path = tmp_path / "tracking-database.json"
    before = db_path.read_bytes()
    # Independently valid bindings must also be refused when combined in either order.
    by_path = {DECK: automatic, COPY: promoted}
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="cannot bind a byte-identical copy"
    ):
        apply(tmp_path, {**plan, "mutations": [by_path[path] for path in paths]})
    assert db_path.read_bytes() == before

    records = [mutation["record"] for mutation in plan["mutations"]]
    assert [(row["pptx_path"], row["talk_filename"]) for row in records] == [
        (COPY, OTHER_TALK["filename"]),
        (DECK, None),
    ]
    db = apply(tmp_path, plan)
    delivery, copied = db["pptx_catalog"]
    assert delivery["talk_filename"] == OTHER_TALK["filename"]
    assert (copied["schema_version"], copied["artifact_role"]) == (4, "copy")
    assert "pptx_path" not in db["talks"][0]
    assert db["talks"][1]["pptx_path"] == COPY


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


def test_copy_without_original_joins_batch_peer_review(tmp_path):
    rival = "KubeCon Europe/2025/DevOps for Developers.pptx"
    talks = [TALK, {**OTHER_TALK, "title": TALK["title"]}]
    prepare_bound(tmp_path)
    (tmp_path / rival).parent.mkdir(parents=True)
    (tmp_path / rival).write_bytes((tmp_path / DECK).read_bytes())
    copied = catalog_deck.execute(
        tmp_path, extraction=_write_extraction(tmp_path, _result(tmp_path, rival))
    )
    db = apply(tmp_path, copied["mutation_plan"])
    _write_database(tmp_path, tmp_path, talks=talks, catalog=db["pptx_catalog"][1:])

    results = [_result(tmp_path, path) for path in (DECK, rival)]
    for result, talk in zip(results, talks):
        individual = catalog_deck.execute(
            tmp_path, extraction=_write_extraction(tmp_path, result)
        )
        assert individual["decks"][0]["selected_talk_filename"] == talk["filename"]
        assert individual["decks"][0]["disposition"] == "bind"

    batch = catalog_deck.execute(
        tmp_path, extraction=_write_extraction(tmp_path, *results)
    )
    assert batch["mutation_plan"]["mutations"] == []
    assert {
        row["pptx_path"]: row["identical_pptx_paths"] for row in batch["decks"]
    } == {
        DECK: [rival],
        rival: [DECK],
    }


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
    # Use a different target so the stale plan's pointer expectation still holds.
    apply(
        tmp_path,
        attest.plan(
            tmp_path,
            deck=COPY,
            talk=OTHER_TALK["filename"],
            role=None,
            evidence="Reviewed the delivery",
        ),
    )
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


def prepare_legacy_pair(root: Path, *, bound=False):
    db = prepare_bound(root)
    make_copy(root)
    original = db["pptx_catalog"][0]
    if not bound:
        original = mutate.unbound_pptx_record(original)
    db["pptx_catalog"].append({**original, "pptx_path": COPY})
    (root / "tracking-database.json").write_text(json.dumps(db))
    return db


def test_unbound_v3_backup_does_not_unseat_bound_original(tmp_path):
    prepare_legacy_pair(tmp_path)
    apply(
        tmp_path,
        attest.plan(
            tmp_path,
            deck=COPY,
            talk=None,
            role="backup",
            evidence="Verified the archived backup",
        ),
    )

    report = sweep.execute(tmp_path, emit_mutations=True)
    assert report["rows"][0]["disposition"] == "binding_confirmed"
    assert report["mutation_plan"]["mutations"] == []


def test_bound_legacy_duplicates_stay_in_rival_review(tmp_path):
    db = prepare_legacy_pair(tmp_path, bound=True)

    report = sweep.execute(tmp_path, emit_mutations=True)
    assert [row["artifact_role"] for row in report["rows"]] == ["delivery", "delivery"]
    assert report["mutation_plan"]["mutations"] == []
    assert report["move_plan"]["mutations"] == []

    extraction = _write_extraction(
        tmp_path, _result(tmp_path, DECK), _result(tmp_path, COPY)
    )
    rows, mutations, _ = catalog_deck.plan_decks(
        db,
        json.loads(extraction.read_text())["results"],
        source_root=tmp_path,
        selected_decks=[],
        artifact_dir=Path("artifacts"),
        needs_refresh=[DECK, COPY],
    )
    assert [row["reason_codes"] for row in rows] == [
        [catalog_deck.REASON_TALK_ALREADY_BOUND],
        [catalog_deck.REASON_TALK_ALREADY_BOUND],
    ]
    assert mutations == []

    # The apply-time copy check also allows a valid record for an already
    # bound deck. Existing rival checks in the planners still control changes.
    original = db["pptx_catalog"][0]
    assert (
        apply(
            tmp_path,
            {
                "schema_version": report["proof_plan"]["schema_version"],
                "mutations": [
                    {
                        "kind": "record_pptx",
                        "expect": original,
                        "record": original,
                        "expect_talk_pptx_path": DECK,
                    }
                ],
            },
        )
        == db
    )


@pytest.mark.parametrize("paths", [(DECK, COPY), (COPY, DECK)])
def test_pending_copy_decision_allows_new_original_to_bind(tmp_path, paths):
    prepare_bound(tmp_path)
    make_copy(tmp_path)
    apply(
        tmp_path,
        attest.plan(
            tmp_path,
            deck=DECK,
            talk=None,
            role="copy",
            evidence="Reviewed which deck was delivered",
        ),
    )

    report = catalog_deck.execute(
        tmp_path,
        extraction=_write_extraction(tmp_path, *(_result(tmp_path, p) for p in paths)),
    )
    assert {row["pptx_path"]: row["disposition"] for row in report["decks"]} == {
        DECK: "catalog_unbound",
        COPY: "bind",
    }
    db = apply(tmp_path, report["mutation_plan"])
    copied, original = db["pptx_catalog"]
    assert (
        copied["schema_version"],
        copied["artifact_role"],
        copied["talk_filename"],
    ) == (4, "copy", None)
    assert original["talk_filename"] == TALK["filename"]
    assert db["talks"][0]["pptx_path"] == COPY


def test_default_catalog_upgrades_current_unbound_v3_match(tmp_path):
    prepare_legacy_pair(tmp_path)

    report = catalog_copy(tmp_path)
    assert report["decks"][0]["artifact_role"] == "copy"
    db = apply(tmp_path, report["mutation_plan"])
    assert db["pptx_catalog"][0]["talk_filename"] == TALK["filename"]
    assert db["pptx_catalog"][1]["schema_version"] == 4
    assert db["pptx_catalog"][1]["artifact_role"] == "copy"


def test_writer_can_restore_binding_after_both_legacy_rows_were_unbound(tmp_path):
    db = prepare_legacy_pair(tmp_path, bound=True)
    original = db["pptx_catalog"][0]
    db["pptx_catalog"] = [mutate.unbound_pptx_record(row) for row in db["pptx_catalog"]]
    db["talks"][0].pop("pptx_path")
    (tmp_path / "tracking-database.json").write_text(json.dumps(db))

    restored = apply(
        tmp_path,
        {
            "schema_version": mutate.MUTATION_PLAN_SCHEMA_VERSION,
            "mutations": [
                {
                    "kind": "record_pptx",
                    "expect": db["pptx_catalog"][0],
                    "record": original,
                    "expect_talk_pptx_path": {"$missing": True},
                }
            ],
        },
    )
    assert restored["talks"][0]["pptx_path"] == DECK
    assert restored["pptx_catalog"][1]["talk_filename"] is None


def test_writer_accepts_original_while_copy_attestation_is_pending(tmp_path):
    prepare_bound(tmp_path)
    make_copy(tmp_path)
    apply(
        tmp_path,
        attest.plan(
            tmp_path,
            deck=DECK,
            talk=None,
            role="copy",
            evidence="Verified the original was delivered from another path",
        ),
    )

    report = catalog_copy(tmp_path)
    db = apply(tmp_path, report["mutation_plan"])
    assert db["pptx_catalog"][0]["schema_version"] == 3
    assert db["pptx_catalog"][1]["talk_filename"] == TALK["filename"]
    assert db["talks"][0]["pptx_path"] == COPY


def test_owner_move_of_bound_legacy_duplicate_can_be_applied(tmp_path):
    prepare_legacy_pair(tmp_path, bound=True)
    apply(
        tmp_path,
        attest.plan(
            tmp_path,
            deck=DECK,
            talk=OTHER_TALK["filename"],
            role=None,
            evidence="Reviewed which delivery this deck belongs to",
        ),
    )

    report = sweep.execute(tmp_path, emit_mutations=True)
    assert [mutation["kind"] for mutation in report["move_plan"]["mutations"]] == [
        "sever_pptx_talk_binding",
        "record_pptx",
    ]
    db = apply(tmp_path, report["move_plan"])
    assert [row["talk_filename"] for row in db["pptx_catalog"]] == [
        OTHER_TALK["filename"],
        TALK["filename"],
    ]
