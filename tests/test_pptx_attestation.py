"""Owner decisions through the real planner, writer, catalog and sweep."""

import hashlib
import json
from pathlib import PurePosixPath
import shlex
import subprocess
import sys
import zipfile
from typing import Any

import pytest

from test_catalog_pptx_deck import (
    DECK,
    TALK,
    OTHER_TALK,
    SCRIPTS,
    _deck,
    _result,
    _load,
    _write_database,
    _write_extraction,
    catalog_deck,
    mutate,
)
from test_sweep_pptx_talk_identity import catalog_row, sweep

attest = _load("attest_deck", "attest-pptx-deck.py")
repairs = _load("repair_attested_sources", "apply-source-repairs.py")
CONFLICT = "pptx_attestation_conflict"
DUPLICATE = {"type": "duplicate", "target_filename": OTHER_TALK["filename"]}


@pytest.fixture
def vault(tmp_path):
    _deck(tmp_path)
    _write_database(tmp_path, tmp_path)
    return tmp_path


def decision(vault, talk: str | None = OTHER_TALK["filename"], **options):
    return attest.plan(
        vault,
        deck=DECK,
        talk=talk,
        role=None if talk else "backup",
        evidence="Reviewed the event recording",
        **options,
    )


def apply(vault, plan):
    db = vault / "tracking-database.json"
    path = vault / "plan.json"
    path.write_text(json.dumps(plan))
    report = mutate.execute(db, path, apply=False, expected_sha256=None)
    mutate.execute(
        db,
        path,
        apply=True,
        expected_sha256=report["input_sha256"],
        expected_output_sha256=report["output_sha256"],
    )
    return json.loads(db.read_text())


def catalog(vault):
    return catalog_deck.execute(
        vault, extraction=_write_extraction(vault, _result(vault, DECK))
    )


def repair_duplicate(vault, *, link, filename=TALK["filename"]):
    plan = vault / "source-repair.json"
    plan.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "repairs": [
                    {
                        "filename": filename,
                        "reason": "Reviewed delivery relationship",
                        "expect": {
                            "source_relation": {"$missing": True}
                            if link
                            else DUPLICATE,
                            "youtube_id": {"$missing": True} if link else "abcdefghijk",
                        },
                        **(
                            {
                                "set": {
                                    "source_relation": DUPLICATE,
                                    "youtube_id": "abcdefghijk",
                                }
                            }
                            if link
                            else {"clear": ["source_relation", "youtube_id"]}
                        ),
                    }
                ],
            }
        )
    )
    repairs.execute(vault / "tracking-database.json", plan, apply=True)


def check_preflight(vault):
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "preflight-vault.py"), str(vault)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, json.loads(result.stdout)["findings"]


def prepare_two_deliveries(vault):
    _write_database(
        vault,
        vault,
        talks=[TALK, {**OTHER_TALK, "youtube_id": "abcdefghijk"}],
    )
    apply(vault, decision(vault, TALK["filename"]))
    return _deck(vault, "other.pptx", title=OTHER_TALK["title"])


def test_attest_overrides_conflict_but_keeps_signals(vault):
    plan = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                str(SCRIPTS / "attest-pptx-deck.py"),
                str(vault),
                "--deck",
                DECK,
                "--talk",
                OTHER_TALK["filename"],
                "--evidence",
                "Reviewed recording",
            ]
        )
    )
    assert plan["schema_version"] == 2
    apply(vault, plan)
    binding = catalog(vault)["mutation_plan"]
    db = apply(vault, binding)
    assert db["talks"][1]["pptx_path"] == DECK
    proof = db["pptx_catalog"][0]["identity_assessment"]
    assert proof["reason_codes"] == ["identity_owner_attested"]
    report = sweep.execute(vault)
    assert report["rows"][0]["assessment"]["candidates"][1]["conflicting"]
    assert report["rows"][0]["disposition"] == "binding_confirmed"
    original = _write_database(vault, vault)
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="attestation_mismatch"
    ):
        mutate.build_candidate(original, binding["mutations"])


@pytest.mark.parametrize("talk", [None, OTHER_TALK["filename"]])
def test_swapped_bytes_block_even_an_automatic_match(vault, preflight_vault, talk):
    apply(vault, decision(vault, talk))
    db = apply(vault, catalog(vault)["mutation_plan"])
    validator = preflight_vault.VaultPreflight(
        db, vault, vault / "tracking-database.json"
    )
    validator.config = db["config"]
    validator._check_pptx_talk_identity()
    assert not validator.findings
    with (vault / DECK).open("ab") as stream:
        stream.write(b"new bytes")
    validator._check_pptx_talk_identity()
    assert any(f["code"] == "pptx_attestation_lapsed" for f in validator.findings)
    assert catalog(vault)["decks"][0]["disposition"] == "review_required"
    assert sweep.execute(vault)["rows"][0]["verdict"] == "review_required"


@pytest.mark.parametrize(
    "case", ["uncataloged", "scoped-out", "cataloged", "unbound", "edeadlk"]
)
def test_online_only_attestation_source_blocks_preflight(
    vault, preflight_vault, monkeypatch, capsys, case
):
    import errno
    import os
    from pathlib import Path
    from types import SimpleNamespace

    from artifact_metadata import WINDOWS_OFFLINE_ATTRIBUTE

    if case == "unbound":
        apply(vault, decision(vault, None))
        apply(vault, catalog(vault)["mutation_plan"])
    db = apply(vault, decision(vault))
    scope = []
    if case in {"scoped-out", "cataloged"}:
        db = apply(vault, catalog(vault)["mutation_plan"])
        assert db["pptx_catalog"][0]["talk_filename"] == OTHER_TALK["filename"]
        if case == "scoped-out":
            scope = ["--filename", TALK["filename"]]
    elif case == "unbound":
        assert db["pptx_catalog"][0]["talk_filename"] is None
    else:
        assert db["pptx_catalog"] == []
    original_stat, original_open = os.stat, os.open
    name = Path(DECK).name

    def stat(path, *args, **kwargs):
        metadata = original_stat(path, *args, **kwargs)
        if case != "edeadlk" and path == name and kwargs.get("dir_fd") is not None:
            return SimpleNamespace(
                st_mode=metadata.st_mode,
                st_size=metadata.st_size,
                st_file_attributes=WINDOWS_OFFLINE_ATTRIBUTE,
            )
        return metadata

    def open_file(path, *args, **kwargs):
        if Path(path).name == name:
            assert case == "edeadlk", "placeholder attestation source was opened"
            raise OSError(errno.EDEADLK, "materialization refused")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os, "supports_dir_fd", os.supports_dir_fd | {open_file})
    monkeypatch.setattr(os, "open", open_file)

    assert preflight_vault.main([str(vault), *scope]) == 1
    report = json.loads(capsys.readouterr().out)
    active_index = len(db["pptx_attestations"]) - 1
    [finding] = [
        item
        for item in report["findings"]
        if item["field"] == f"pptx_attestations[{active_index}].source_identity"
    ]
    assert finding["severity"] == "blocking"
    assert finding["code"] == "artifact_dataless"
    inventory = report["cloud_artifacts"]
    assert finding["actual"] == inventory
    assert inventory["artifact_count"] == 1
    assert inventory["unknown_size_count"] == int(case == "edeadlk")
    assert inventory["total_bytes"] == (
        0 if case == "edeadlk" else (vault / DECK).stat().st_size
    )
    assert inventory["talk_count"] == 1
    assert inventory["artifacts"][0]["filenames"] == [OTHER_TALK["filename"]]
    assert inventory["artifacts"][0]["sources"] == ["pptx"]
    if case == "unbound":
        assert any(
            item["code"] == "artifact_dataless"
            and item["field"].startswith("pptx_catalog[")
            for item in report["findings"]
        )
    assert inventory["artifacts"][0]["artifact_path"] == str(vault / DECK)
    assert all(item["code"] != "pptx_attestation_lapsed" for item in report["findings"])


def test_none_quiet_then_superseded_on_unbound_row(vault):
    apply(vault, decision(vault, None))
    report = catalog(vault)
    assert report["decks"][0]["artifact_role"] == "backup"
    db = apply(vault, report["mutation_plan"])
    assert db["pptx_catalog"][0]["talk_filename"] is None
    assert not catalog(vault)["decks"]
    assert sweep.execute(vault)["rows"][0]["verdict"] == "unmatched"
    db = apply(vault, decision(vault))
    assert len(db["pptx_attestations"]) == 2
    db = apply(vault, sweep.execute(vault, emit_mutations=True)["move_plan"])
    assert db["talks"][1]["pptx_path"] == DECK


@pytest.mark.parametrize("refresh", [True, False])
@pytest.mark.parametrize("duplicate", [True, False])
def test_move_to_owner_target(vault, refresh, duplicate):
    source: dict[str, Any] = {**TALK, "pptx_path": DECK}
    if duplicate:
        source["source_relation"] = {
            "type": "duplicate",
            "target_filename": OTHER_TALK["filename"],
        }
    _write_database(
        vault,
        vault,
        talks=[source, OTHER_TALK],
        catalog=[catalog_row(DECK, TALK["filename"])],
    )
    apply(
        vault,
        decision(vault, TALK["filename"] if duplicate else OTHER_TALK["filename"]),
    )
    plan = (
        catalog(vault)["mutation_plan"]
        if refresh
        else sweep.execute(vault, emit_mutations=True)["move_plan"]
    )
    db = apply(vault, plan)
    assert "pptx_path" not in db["talks"][0]
    assert db["talks"][1]["pptx_path"] == DECK
    assert db["pptx_catalog"][0]["talk_filename"] == OTHER_TALK["filename"]


def test_replace_pins_displaced_row_and_pointer(vault):
    old = "old.pptx"
    db = _write_database(
        vault,
        vault,
        talks=[{**OTHER_TALK, "pptx_path": old}],
        catalog=[catalog_row(old, OTHER_TALK["filename"])],
    )
    with pytest.raises(ValueError, match="replace"):
        decision(vault)
    plan = decision(vault, replace=True)
    mutation = plan["mutations"][0]
    for key in ("replace", "expect", "expect_catalog", "expect_pointers"):
        for broken in (
            {k: v for k, v in mutation.items() if k != key},
            {**mutation, key: {}},
        ):
            with pytest.raises(mutate.TrackingDatabaseMutationError, match=key):
                mutate.build_candidate(db, [broken])
    db = apply(vault, plan)
    assert db["pptx_catalog"][0]["talk_filename"] is None
    assert "pptx_path" not in db["talks"][0]
    db = apply(vault, catalog(vault)["mutation_plan"])
    assert db["talks"][0]["pptx_path"] == DECK


def test_reject_replayed_or_stale_decision(vault):
    plan = decision(vault)
    db = apply(vault, plan)
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="expect"):
        mutate.build_candidate(db, plan["mutations"])
    plan = decision(vault, None)
    (vault / DECK).write_bytes(b"changed")
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="source_identity"):
        mutate.build_candidate(db, plan["mutations"])


@pytest.mark.parametrize("refresh", [True, False])
def test_none_clears_a_previous_binding(vault, refresh):
    _write_database(
        vault,
        vault,
        talks=[{**TALK, "pptx_path": DECK}],
        catalog=[catalog_row(DECK, TALK["filename"])],
    )
    apply(vault, decision(vault, None))
    report = catalog(vault) if refresh else sweep.execute(vault, emit_mutations=True)
    db = apply(vault, report["mutation_plan"])
    assert "pptx_path" not in db["talks"][0]
    assert db["pptx_catalog"][0]["talk_filename"] is None
    assert sweep.execute(vault)["rows"][0]["disposition"] == "unbound_row"


def test_replace_pins_pointer_only_on_duplicate(vault):
    alias = {
        **TALK,
        "pptx_path": "old.pptx",
        "source_relation": {
            "type": "duplicate",
            "target_filename": OTHER_TALK["filename"],
        },
    }
    db = _write_database(vault, vault, talks=[alias, OTHER_TALK])
    with pytest.raises(ValueError, match="replace"):
        decision(vault)
    plan = decision(vault, replace=True)
    db["talks"][0]["title"] = "corrected"
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="replace"):
        mutate.build_candidate(db, plan["mutations"])
    result = apply(vault, plan)
    assert "pptx_path" not in result["talks"][0]


@pytest.mark.parametrize(
    "invalid",
    [
        {"schema_version": True},
        {"schema_version": 2},
        {"kind": "retirement"},
        {"kind": "unknown"},
        {"replaces": True},
        {"replaces": -1},
        {"replaces": 0},
        {"evidence": " "},
        {"decided_at": "2025-01-01"},
        {"role": "backup"},
        {"talk_filename": None},
        {"talk_filename": "unknown.md"},
        {"unknown": False},
        {
            "source_identity": {
                "algorithm": "sha256",
                "digest": "a" * 64,
                "size_bytes": True,
            }
        },
    ],
)
def test_closed_decision_shape(vault, invalid):
    plan = decision(vault)
    plan["mutations"][0]["record"].update(invalid)
    with pytest.raises(mutate.TrackingDatabaseMutationError):
        apply(vault, plan)


def test_owner_breaks_a_batch_tie_and_preserves_exact_locator(vault):
    second = DECK.replace("for ", "for  ")
    _deck(vault, second)
    plan = attest.plan(
        vault,
        deck=second,
        talk=TALK["filename"],
        role=None,
        evidence="Confirmed delivery",
    )
    apply(vault, plan)
    report = catalog_deck.execute(
        vault,
        extraction=_write_extraction(
            vault, _result(vault, DECK), _result(vault, second)
        ),
    )
    db = apply(vault, report["mutation_plan"])
    assert db["talks"][0]["pptx_path"] == second
    assert len(db["pptx_catalog"]) == 1
    signal = db["pptx_catalog"][0]["identity_assessment"]["candidates"][0]
    assert "owner_attestation" in signal["agreeing"]


def test_replacement_retires_old_owner_selection(vault, preflight_vault):
    apply(vault, decision(vault))
    apply(vault, catalog(vault)["mutation_plan"])
    new = _deck(vault, "new.pptx")
    plan = attest.plan(
        vault,
        deck=new,
        talk=OTHER_TALK["filename"],
        role=None,
        evidence="Final edit",
        replace=True,
    )
    expected = plan["mutations"][0]["replace_attestation"]
    assert expected["pptx_path"] == DECK
    db = apply(vault, plan)
    assert len(db["pptx_attestations"]) == 2
    (vault / DECK).unlink()
    validator = preflight_vault.VaultPreflight(
        db, vault, vault / "tracking-database.json"
    )
    validator.config = db["config"]
    validator._check_pptx_talk_identity()
    assert not validator.findings
    assert not sweep.execute(vault, emit_mutations=True)["move_plan"]["mutations"]
    report = catalog_deck.execute(
        vault, extraction=_write_extraction(vault, _result(vault, new))
    )
    assert apply(vault, report["mutation_plan"])["talks"][1]["pptx_path"] == new


def test_apply_rechecks_live_bytes_after_dry_run(vault):
    db = vault / "tracking-database.json"
    original = db.read_bytes()
    path = vault / "decision.json"
    path.write_text(json.dumps(decision(vault)))
    report = mutate.execute(db, path, apply=False, expected_sha256=None)
    deck = vault / DECK
    content = deck.read_bytes()
    deck.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="source_identity"):
        mutate.execute(db, path, apply=True, expected_sha256=report["input_sha256"])
    assert db.read_bytes() == original


def native_counts(vault, db):
    from pattern_evidence import build_evidence_context

    counts = []
    for talk in db["talks"]:
        slides = build_evidence_context(vault, talk, source_roots=db["config"])[
            "slide_counts"
        ]
        assert isinstance(slides, dict)
        counts.append(slides.get("native_deck"))
    return counts


def reprove_invalidated_binding(vault):
    status, findings = check_preflight(vault)
    assert status == 1
    [blocked] = [item for item in findings if item["severity"] == "blocking"]
    assert blocked["code"] == "pptx_talk_binding_unproven"
    assert blocked["actual"]["refusal"] == "identity_invalidated_by_vocabulary_change"
    return apply(vault, sweep.execute(vault, emit_mutations=True)["proof_plan"])


def correct_pointer(vault, filename, pointer, *, reprove=False):
    status, findings = check_preflight(vault)
    assert status == 1
    (finding,) = [item for item in findings if item["code"] == "pptx_pointer_conflict"]
    assert finding["severity"] == "blocking"
    assert finding["filename"] == filename
    assert finding["actual"] == DECK
    assert "sweep-pptx-talk-identity.py --emit-mutations" in finding["message"]
    assert sweep.execute(vault)["unresolved_binding_count"] > 0
    report = sweep.execute(vault, emit_mutations=True)
    assert report["pointer_conflicts"] == [
        {"talk_filename": filename, "pptx_path": DECK}
    ]
    plan = report["mutation_plan"]
    assert plan["mutations"][0]["expect_pointers"] == {filename: pointer}
    stale = json.loads((vault / "tracking-database.json").read_text())
    next(t for t in stale["talks"] if t["filename"] == filename)["pptx_path"] = DECK
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="expectation failed"
    ):
        mutate.build_candidate(stale, plan["mutations"], vault_root=vault)
    db = apply(vault, plan)
    if reprove:
        db = reprove_invalidated_binding(vault)
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0
    return db


@pytest.mark.parametrize("target", [None, OTHER_TALK["filename"]])
def test_source_switch_requires_separate_plan_and_pointer_review(vault, target):
    from test_pattern_evidence import _write_pptx

    old_root = vault / "old-source"
    new_root = vault / "other-source"
    replacement = new_root / DECK
    replacement.parent.mkdir(parents=True)
    _write_pptx(old_root / DECK, slide_count=42)
    replacement.write_bytes((old_root / DECK).read_bytes())
    _write_database(
        vault, old_root, talks=[{**TALK, "pptx_path": str(replacement)}, OTHER_TALK]
    )
    switch = {
        "kind": "set_config",
        "path": ["pptx_source_dir"],
        "expect": str(old_root),
        "value": str(new_root),
    }
    owner = decision(vault, target)
    db = vault / "tracking-database.json"
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="separate plan"):
        apply(vault, {**owner, "mutations": [*owner["mutations"], switch]})
    apply(vault, owner)
    plan = catalog_deck.execute(
        vault, extraction=_write_extraction(vault, _result(old_root, DECK))
    )["mutation_plan"]
    original = db.read_bytes()
    for mixed in ([*plan["mutations"], switch], [switch, *plan["mutations"]]):
        with pytest.raises(mutate.TrackingDatabaseMutationError, match="separate plan"):
            apply(vault, {**plan, "mutations": mixed})
        with pytest.raises(mutate.TrackingDatabaseMutationError, match="separate plan"):
            mutate.execute(
                db,
                vault / "plan.json",
                apply=True,
                expected_sha256=hashlib.sha256(original).hexdigest(),
                expected_output_sha256="0" * 64,
            )
    assert db.read_bytes() == original
    apply(vault, plan)
    assert check_preflight(vault)[0] == 0
    apply(vault, {**plan, "mutations": [switch]})
    result = correct_pointer(vault, TALK["filename"], str(replacement))
    assert native_counts(vault, result) == [None, 42 if target else None]


@pytest.mark.parametrize("authority", ["catalog", "no-talk", "pending", "legacy-alias"])
def test_pointer_conflict_across_binding_authorities(vault, authority):
    from test_pattern_evidence import _write_pptx

    _write_pptx(vault / DECK, slide_count=42)
    pointer = str(vault / DECK)
    _write_database(
        vault,
        vault,
        talks=[
            {**OTHER_TALK, "filename": TALK["filename"]}
            if authority == "legacy-alias"
            else TALK,
            {**OTHER_TALK, "pptx_path": pointer},
        ],
        catalog=[catalog_row(pointer, TALK["filename"])]
        if authority == "legacy-alias"
        else [],
    )
    if authority == "catalog":
        apply(vault, catalog(vault)["mutation_plan"])
    else:
        apply(
            vault, decision(vault, None if authority == "no-talk" else TALK["filename"])
        )
    db = correct_pointer(vault, OTHER_TALK["filename"], pointer)
    assert native_counts(vault, db) == [42 if authority == "catalog" else None, None]


def test_cleared_duplicate_restores_pointer_conflict(vault):
    from test_pattern_evidence import _write_pptx

    _write_pptx(vault / DECK, slide_count=42)
    pointer = str(vault / DECK)
    _write_database(
        vault,
        vault,
        talks=[
            {**OTHER_TALK, "filename": TALK["filename"], "pptx_path": pointer},
            {**TALK, "filename": OTHER_TALK["filename"], "youtube_id": "abcdefghijk"},
        ],
    )
    repair_duplicate(vault, link=True)
    apply(vault, decision(vault))
    db = apply(vault, catalog(vault)["mutation_plan"])
    assert (
        db["pptx_catalog"][0]["identity_assessment"]["evidence_talk_filename"]
        == OTHER_TALK["filename"]
    )
    assert check_preflight(vault)[0] == 0
    assert native_counts(vault, db) == [42, 42]
    repair_duplicate(vault, link=False)
    result = correct_pointer(vault, TALK["filename"], pointer, reprove=True)
    assert native_counts(vault, result) == [None, 42]


def retirement(vault, deck):
    return attest.plan(
        vault,
        deck=deck,
        talk=None,
        role=None,
        evidence="Withdraw selection",
        retire=True,
    )


@pytest.mark.parametrize("pointer", [False, True])
def test_conflict_retirement_pins_generation_and_pointer(vault, pointer):
    from test_pattern_evidence import _write_pptx

    _write_pptx(vault / DECK, slide_count=42)
    original = (vault / DECK).read_bytes()
    claim = {"pptx_path": str(vault / DECK)} if pointer else {}
    _write_database(
        vault,
        vault,
        talks=[{**TALK, **claim}, {**OTHER_TALK, "youtube_id": "abcdefghijk"}],
    )
    apply(vault, decision(vault, TALK["filename"]))
    other = _deck(vault, "other.pptx")
    apply(
        vault,
        attest.plan(
            vault,
            deck=other,
            talk=OTHER_TALK["filename"],
            role=None,
            evidence="Reviewed",
        ),
    )
    repair_duplicate(vault, link=True)
    plan = retirement(vault, DECK)
    path = vault / "retire.json"
    path.write_text(json.dumps(plan))
    db = vault / "tracking-database.json"
    before = db.read_bytes()
    dry = mutate.execute(db, path, apply=False, expected_sha256=None)
    _write_pptx(vault / DECK, slide_count=57)
    with pytest.raises(ValueError, match="unchanged bytes"):
        retirement(vault, DECK)
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="unchanged bytes"):
        mutate.execute(
            db,
            path,
            apply=True,
            expected_sha256=dry["input_sha256"],
            expected_output_sha256=dry["output_sha256"],
        )
    assert db.read_bytes() == before
    assert native_counts(vault, json.loads(before)) == [57 if pointer else None, None]
    assert {CONFLICT, "pptx_attestation_lapsed"} <= {
        item["code"] for item in check_preflight(vault)[1]
    }
    (vault / DECK).write_bytes(original)
    stale = json.loads(before)
    stale["talks"][0]["pptx_path"] = DECK
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="expect_pointers"):
        mutate.build_candidate(stale, plan["mutations"], vault_root=vault)
    result = apply(vault, plan)
    assert check_preflight(vault)[0] == 0
    assert native_counts(vault, result) == [None, None]


@pytest.mark.parametrize("missing", [False, True])
def test_retirement_severs_bound_deck_atomically(vault, missing):
    from test_pattern_evidence import _write_pptx

    _write_pptx(vault / DECK, slide_count=42)
    _write_database(
        vault, vault, talks=[TALK, {**OTHER_TALK, "youtube_id": "abcdefghijk"}]
    )
    apply(vault, decision(vault, TALK["filename"]))
    paths = [DECK]
    if not missing:
        other = "KubeCon Europe/2025/Securing the Software Supply Chain.pptx"
        _write_pptx(vault / other, slide_count=42)
        with zipfile.ZipFile(vault / other, "a") as archive:
            archive.comment = b"Separate delivery with the same slide count"
        apply(
            vault,
            attest.plan(
                vault,
                deck=other,
                talk=OTHER_TALK["filename"],
                role=None,
                evidence="Reviewed",
            ),
        )
        paths.append(other)
    extraction = _write_extraction(vault, *(_result(vault, path) for path in paths))
    db = apply(
        vault, catalog_deck.execute(vault, extraction=extraction)["mutation_plan"]
    )
    assert native_counts(vault, db) == [42, None if missing else 42]
    if missing:
        (vault / DECK).unlink()
    else:
        repair_duplicate(vault, link=True)
    plan = retirement(vault, paths[-1])
    stale = json.loads((vault / "tracking-database.json").read_text())
    next(row for row in stale["pptx_catalog"] if row["pptx_path"] == paths[-1])[
        "slide_count"
    ] = 43
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="expect_catalog"):
        mutate.build_candidate(stale, plan["mutations"], vault_root=vault)
    result = apply(vault, plan)
    retired = next(r for r in result["pptx_catalog"] if r["pptx_path"] == paths[-1])
    assert retired["talk_filename"] is None
    assert retired["identity_assessment"] is None
    assert "pptx_path" not in result["talks"][len(paths) - 1]
    if not missing:
        apply(vault, sweep.execute(vault, emit_mutations=True)["move_plan"])
    assert check_preflight(vault)[0] == 0
    assert native_counts(
        vault, json.loads((vault / "tracking-database.json").read_text())
    ) == [None, None if missing else 42]


@pytest.mark.parametrize(
    "scenario",
    [
        "symlinked-root",
        "absolute-pointer",
        "no-talk-aliases",
        "no-talk-aliases-changed-old",
    ],
)
def test_source_switch_clears_old_absolute_pointers(vault, scenario):
    from test_pattern_evidence import _write_pptx

    old = vault / DECK
    unowned = vault / "unowned.pptx"
    _write_pptx(old, slide_count=42)
    first = dict(TALK)
    source = vault
    if scenario == "symlinked-root":
        source = vault / "linked-source"
        source.symlink_to(vault, target_is_directory=True)
    else:
        first["pptx_path"] = str(old)
    # Even an uncataloged, missing deck's absolute locator belongs to the old root.
    _write_database(
        vault, source, talks=[first, {**OTHER_TALK, "pptx_path": str(unowned)}]
    )
    apply(vault, decision(vault, TALK["filename"]))
    db = apply(vault, catalog(vault)["mutation_plan"])
    pointer = db["talks"][0]["pptx_path"]
    assert pointer in {str(old.resolve()), str(old)}
    assert native_counts(vault, db) == [42, None]
    if scenario.startswith("no-talk"):
        alias = DECK.swapcase()
        if not (source / alias).exists():
            pytest.skip("requires a case-insensitive source volume")
        db["pptx_catalog"].append(catalog_row(alias, TALK["filename"]))
        (vault / "tracking-database.json").write_text(json.dumps(db))

    new = vault / "new-source"
    new.mkdir()
    if scenario.startswith("no-talk"):
        _write_pptx(new / DECK, slide_count=31)
    switch = {
        "kind": "set_config",
        "path": ["pptx_source_dir"],
        "expect": str(source),
        "value": str(new),
    }
    plan = {"schema_version": 2, "mutations": [switch]}
    path = vault / "tracking-database.json"
    before = path.read_bytes()
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="expect_pointers"):
        apply(vault, plan)
    assert path.read_bytes() == before
    switch["expect_pointers"] = {
        TALK["filename"]: str(unowned),
        OTHER_TALK["filename"]: str(unowned),
    }
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="expect_pointers"):
        apply(vault, plan)
    assert path.read_bytes() == before
    switch["expect_pointers"][TALK["filename"]] = pointer
    db = apply(vault, plan)
    assert db["config"] == {**json.loads(before)["config"], "pptx_source_dir": str(new)}
    assert all("pptx_path" not in talk for talk in db["talks"])
    assert native_counts(vault, db) == [None, None]
    if scenario == "no-talk-aliases-changed-old":
        _write_pptx(old, slide_count=57)
    status, findings = check_preflight(vault)
    assert status == 1
    (lapse,) = [f for f in findings if f["code"] == "pptx_attestation_lapsed"]

    if scenario.startswith("no-talk"):
        assert "changed or is unreadable" in lapse["message"]
        with pytest.raises(ValueError, match="requires a missing deck"):
            retirement(vault, DECK)
        apply(vault, decision(vault, None))
        plan = catalog_deck.execute(
            vault,
            extraction=_write_extraction(vault, _result(new, DECK, slide_count=31)),
        )["mutation_plan"]
    else:
        assert "Deck is missing" in lapse["message"]
        plan = retirement(vault, DECK)
        assert plan["mutations"][0]["expect_pointers"] == {}
    db = apply(vault, plan)
    assert old.is_file()
    assert all(row["talk_filename"] is None for row in db["pptx_catalog"])
    assert all("pptx_path" not in talk for talk in db["talks"])
    assert native_counts(vault, db) == [None, None]
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


@pytest.mark.parametrize("sever_first", [False, True])
def test_held_duplicate_pointer_preserves_owner_deck(vault, sever_first):
    from test_pattern_evidence import _write_pptx

    other = "owner-selected.pptx"
    third = {**TALK, "filename": "2025-08-09-third-talk.md", "title": "Third talk"}
    _write_pptx(vault / DECK, slide_count=42)
    _write_pptx(vault / other, slide_count=57)
    _write_database(
        vault,
        vault,
        talks=[
            {**TALK, "pptx_path": other},
            {**OTHER_TALK, "youtube_id": "abcdefghijk", "pptx_path": DECK},
            {**third, "pptx_path": DECK},
        ],
    )
    apply(
        vault,
        attest.plan(
            vault,
            deck=other,
            talk=TALK["filename"],
            role=None,
            evidence="Owner selected",
        ),
    )
    repair_duplicate(vault, link=True)
    assert check_preflight(vault)[0] == 1
    if sever_first:
        plan = sweep.execute(vault, emit_mutations=True)["mutation_plan"]
        assert plan["mutations"] == []
        db = json.loads((vault / "tracking-database.json").read_text())
        assert native_counts(vault, db) == [57, 42, 42]
    apply(vault, decision(vault, third["filename"]))
    db = apply(vault, sweep.execute(vault, emit_mutations=True)["mutation_plan"])
    assert native_counts(vault, db) == [57, None, 42]
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


@pytest.mark.parametrize("planner", ["catalog", "sweep"])
@pytest.mark.parametrize("cataloged", [False, True])
@pytest.mark.parametrize("absolute", [False, True])
def test_none_clears_pointer_only_claim_with_exact_expectations(
    vault, planner, cataloged, absolute
):
    from pattern_evidence import build_evidence_context
    from test_pattern_evidence import _write_pptx

    _write_pptx(vault / DECK, slide_count=42)
    pointer = str(vault / DECK) if absolute else DECK
    _write_database(
        vault,
        vault,
        talks=[
            {**TALK, "pptx_path": pointer},
            {**OTHER_TALK, "pptx_path": "other.pptx"},
        ],
        catalog=[catalog_row(DECK, None)] if cataloged else [],
    )
    db = apply(vault, decision(vault, None))
    report = (
        catalog(vault)
        if planner == "catalog"
        else sweep.execute(vault, emit_mutations=True)
    )
    plan = report["mutation_plan"]
    sever = plan["mutations"][0]
    assert sever["expect_pointers"] == {TALK["filename"]: pointer}
    assert sever["source_identity"] == db["pptx_attestations"][0]["source_identity"]
    db["talks"][1]["pptx_path"] = DECK
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="expect_pointers"):
        mutate.build_candidate(db, plan["mutations"], vault_root=vault)

    result = apply(vault, plan)
    assert "pptx_path" not in result["talks"][0]
    assert (
        build_evidence_context(
            vault, result["talks"][0], source_roots=result["config"]
        )["slide_counts"]
        == {}
    )
    assert result["talks"][1]["pptx_path"] == "other.pptx"
    assert all(row["talk_filename"] is None for row in result["pptx_catalog"])
    assert not sweep.execute(vault, emit_mutations=True)["mutation_plan"]["mutations"]


@pytest.mark.parametrize("planner", ["catalog", "sweep"])
def test_apply_refuses_lapsed_no_talk_sever(vault, planner):
    _write_database(
        vault,
        vault,
        talks=[{**TALK, "pptx_path": DECK}],
        catalog=[catalog_row(DECK, TALK["filename"])],
    )
    db = apply(vault, decision(vault, None))
    report = (
        catalog(vault)
        if planner == "catalog"
        else sweep.execute(vault, emit_mutations=True)
    )
    plan = report["mutation_plan"]
    assert (
        plan["mutations"][0]["source_identity"]
        == db["pptx_attestations"][0]["source_identity"]
    )
    db_path = vault / "tracking-database.json"
    original = db_path.read_bytes()
    path = vault / "plan.json"
    path.write_text(json.dumps(plan))
    dry_run = mutate.execute(db_path, path, apply=False, expected_sha256=None)
    _deck(vault, title="A new deck")
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="source_identity"):
        mutate.execute(
            db_path,
            path,
            apply=True,
            expected_sha256=dry_run["input_sha256"],
            expected_output_sha256=dry_run["output_sha256"],
        )
    assert db_path.read_bytes() == original


def test_corrective_sever_without_an_attestation_remains_independent(vault):
    _write_database(
        vault,
        vault,
        talks=[TALK, {**OTHER_TALK, "pptx_path": DECK}],
        catalog=[catalog_row(DECK, OTHER_TALK["filename"])],
    )
    plan = sweep.execute(vault, emit_mutations=True)["mutation_plan"]
    assert plan["mutations"][0]["kind"] == "sever_pptx_talk_binding"
    _deck(vault, title="A new deck")
    result = apply(vault, plan)
    assert result["pptx_catalog"][0]["talk_filename"] is None
    assert "pptx_path" not in result["talks"][1]


def test_current_unbound_deck_reserves_delivery_after_owner_selection(vault):
    automatic_plan = catalog(vault)["mutation_plan"]
    selected = _deck(vault, "Misc/Selected.pptx", title="Selected by the owner")
    unbound_report = catalog_deck.execute(
        vault, extraction=_write_extraction(vault, _result(vault, selected))
    )
    apply(vault, unbound_report["mutation_plan"])
    db = apply(
        vault,
        attest.plan(
            vault,
            deck=selected,
            talk=TALK["filename"],
            role=None,
            evidence="Confirmed delivery",
        ),
    )

    report = catalog_deck.execute(
        vault,
        extraction=_write_extraction(
            vault, _result(vault, DECK), _result(vault, selected)
        ),
    )
    assert [deck["pptx_path"] for deck in report["decks"]] == [DECK]
    assert report["decks"][0]["disposition"] == "review_required"
    assert not report["mutation_plan"]["mutations"]
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="pending owner selection"
    ):
        mutate.build_candidate(db, automatic_plan["mutations"])

    db = apply(vault, sweep.execute(vault, emit_mutations=True)["move_plan"])
    assert db["talks"][0]["pptx_path"] == selected


@pytest.mark.parametrize("ledger", [[{}], None])
def test_preflight_reports_invalid_ledger_and_continues(vault, ledger):
    db_path = vault / "tracking-database.json"
    db = json.loads(db_path.read_text())
    db["pptx_attestations"] = ledger
    db_path.write_text(json.dumps(db))
    run = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "preflight-vault.py"),
            str(vault),
            "--filename",
            "absent.md",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 1
    report = json.loads(run.stdout)
    findings = {finding["code"]: finding for finding in report["findings"]}
    schema = findings["tracking_database_schema_invalid"]
    assert schema["severity"] == "blocking"
    assert "pptx_attestations" in schema["message"]
    assert "preflight_talk_not_found" in findings
    assert "preflight_unexpected_failure" not in findings


@pytest.mark.parametrize("planner", ["catalog", "sweep"])
@pytest.mark.parametrize("absolute", [False, True])
def test_owner_match_clears_only_unrelated_pointer_claims(vault, planner, absolute):
    from pattern_evidence import build_evidence_context
    from test_pattern_evidence import _write_pptx

    _write_pptx(vault / DECK, slide_count=42)
    pointer = str(vault / DECK) if absolute else DECK
    duplicate = {
        **OTHER_TALK,
        "filename": "delivery-duplicate.md",
        "source_relation": {
            "type": "duplicate",
            "target_filename": OTHER_TALK["filename"],
        },
        "pptx_path": pointer,
    }
    unrelated = {**TALK, "filename": "unrelated-delivery.md", "pptx_path": DECK}
    _write_database(
        vault,
        vault,
        talks=[{**TALK, "pptx_path": pointer}, OTHER_TALK, duplicate, unrelated],
        catalog=[catalog_row(DECK, None)] if planner == "sweep" else [],
    )
    db = apply(vault, decision(vault))
    plan = (
        catalog(vault)["mutation_plan"]
        if planner == "catalog"
        else sweep.execute(vault, emit_mutations=True)["move_plan"]
    )
    sever, bind = plan["mutations"]
    assert sever["kind"] == "sever_attested_pptx_claims"
    assert sever["expect_pointers"] == {
        TALK["filename"]: pointer,
        unrelated["filename"]: DECK,
    }
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="sever pointers"):
        mutate.build_candidate(db, [bind], vault_root=vault)
    db["talks"][0]["pptx_path"] = "changed.pptx"
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="expect_pointers"):
        mutate.build_candidate(db, plan["mutations"], vault_root=vault)

    result = apply(vault, plan)
    assert [talk.get("pptx_path") for talk in result["talks"]] == [
        None,
        DECK,
        pointer,
        None,
    ]
    assert result["pptx_catalog"][0]["talk_filename"] == OTHER_TALK["filename"]
    contexts = [
        build_evidence_context(vault, talk, source_roots=result["config"])
        for talk in result["talks"][:2]
    ]
    assert contexts[0]["slide_counts"] == {}
    assert contexts[1]["slide_counts"] == {"native_deck": 42}
    report = sweep.execute(vault, emit_mutations=True)
    assert report["rows"][0]["disposition"] == "binding_confirmed"
    assert not report["mutation_plan"]["mutations"]

    # A previously applied binding can still have a legacy pointer-only claim.
    result["talks"][0]["pptx_path"] = pointer
    (vault / "tracking-database.json").write_text(json.dumps(result))
    report = sweep.execute(vault, emit_mutations=True)
    assert report["rows"][0]["disposition"] == "binding_confirmed"
    corrected = apply(vault, report["mutation_plan"])
    assert corrected["pptx_catalog"] == result["pptx_catalog"]
    assert "pptx_path" not in corrected["talks"][0]


def test_missing_no_talk_decision_can_be_retired(vault):
    old = apply(vault, decision(vault, None))["pptx_attestations"][0]
    new_path = "renamed-backup.pptx"
    (vault / DECK).rename(vault / new_path)
    apply(
        vault,
        attest.plan(vault, deck=new_path, talk=None, role="backup", evidence="Renamed"),
    )
    preflight = [sys.executable, str(SCRIPTS / "preflight-vault.py"), str(vault)]
    blocked = subprocess.run(preflight, capture_output=True, text=True, check=False)
    assert blocked.returncode == 1
    (lapse,) = [
        finding
        for finding in json.loads(blocked.stdout)["findings"]
        if finding["code"] == "pptx_attestation_lapsed"
    ]
    assert lapse["actual"] == DECK
    assert "--retire --deck" in lapse["message"]
    with pytest.raises(ValueError, match="cannot read the deck"):
        decision(vault, None)

    plan = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                str(SCRIPTS / "attest-pptx-deck.py"),
                str(vault),
                "--retire",
                "--deck",
                DECK,
                "--evidence",
                "Renamed backup",
            ]
        )
    )
    (mutation,) = plan["mutations"]
    assert mutation["expect"] == old
    assert mutation["record"]["schema_version"] == 1
    assert mutation["record"]["kind"] == "retirement"
    assert "source_identity" not in mutation["record"]

    # A deck returning after planning, even with different bytes, still lapses.
    (vault / DECK).write_bytes(b"changed")
    with pytest.raises(ValueError, match="requires a missing deck"):
        attest.plan(
            vault, deck=DECK, talk=None, role=None, evidence="Renamed", retire=True
        )
    db = json.loads((vault / "tracking-database.json").read_text())
    invalid = {**mutation, "record": {**mutation["record"], "replaces": None}}
    with pytest.raises(mutate.TrackingDatabaseMutationError, match="unknown fields"):
        mutate.build_candidate(db, [invalid], vault_root=vault)
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="requires a missing deck"
    ):
        mutate.build_candidate(db, plan["mutations"], vault_root=vault)
    changed = subprocess.run(preflight, capture_output=True, text=True, check=False)
    assert changed.returncode == 1
    assert "Deck changed or is unreadable" in changed.stdout
    assert "--retire" not in changed.stdout

    (vault / DECK).unlink()
    db = apply(vault, plan)
    assert db["pptx_attestations"][0] == old
    assert db["pptx_attestations"][-1] == mutation["record"]
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="no active owner decision"
    ):
        mutate.build_candidate(db, plan["mutations"], vault_root=vault)
    result = subprocess.run(preflight, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout
    assert "pptx_attestation_lapsed" not in result.stdout


@pytest.mark.parametrize("replace_pending", [False, True])
def test_later_duplicate_link_resolves_pending_owner_decision(vault, replace_pending):
    db = apply(vault, decision(vault, TALK["filename"]))
    old = db["pptx_attestations"][0]
    for talk in db["talks"]:
        talk["youtube_id"] = "abcdefghijk"
    db["talks"][0]["source_relation"] = {
        "type": "duplicate",
        "target_filename": OTHER_TALK["filename"],
    }
    (vault / "tracking-database.json").write_text(json.dumps(db))
    path = DECK

    if replace_pending:
        path = _deck(vault, "new.pptx")
        options = {
            "deck": path,
            "talk": OTHER_TALK["filename"],
            "role": None,
            "evidence": "Choose the final edit",
        }
        with pytest.raises(ValueError, match="--replace is required"):
            attest.plan(vault, **options)
        plan = attest.plan(vault, **options, replace=True)
        assert plan["mutations"][0]["replace_attestation"] == old
        apply(vault, plan)
        (vault / DECK).unlink()
        preflight = subprocess.run(
            [sys.executable, str(SCRIPTS / "preflight-vault.py"), str(vault)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert preflight.returncode == 0, preflight.stdout
        assert "pptx_attestation_lapsed" not in preflight.stdout

    report = catalog_deck.execute(
        vault, extraction=_write_extraction(vault, _result(vault, path))
    )
    db = apply(vault, report["mutation_plan"])
    assert db["pptx_catalog"][0]["talk_filename"] == OTHER_TALK["filename"]
    assert db["talks"][1]["pptx_path"] == path
    assert db["pptx_attestations"][0] == old
    assert sweep.execute(vault)["rows"][0]["disposition"] == "binding_confirmed"


def test_retired_duplicate_decision_cannot_hide_lapsed_deck(vault):
    other = prepare_two_deliveries(vault)
    apply(
        vault,
        attest.plan(
            vault,
            deck=other,
            talk=OTHER_TALK["filename"],
            role=None,
            evidence="Reviewed",
        ),
    )
    (vault / other).unlink()
    apply(
        vault,
        attest.plan(
            vault, deck=other, talk=None, role=None, evidence="Removed", retire=True
        ),
    )
    with (vault / DECK).open("ab") as stream:
        stream.write(b"changed deck")
    status, findings = check_preflight(vault)
    assert status == 1
    assert any(item["code"] == "pptx_attestation_lapsed" for item in findings)
    repair_duplicate(vault, link=True)
    status, findings = check_preflight(vault)
    assert status == 1
    assert [
        item["actual"] for item in findings if item["code"] == "pptx_attestation_lapsed"
    ] == [DECK]
    report = catalog(vault)
    assert report["decks"][0]["disposition"] == "review_required"
    assert not report["mutation_plan"]["mutations"]

    db = json.loads((vault / "tracking-database.json").read_text())
    _, automatic, _ = catalog_deck.plan_decks(
        {**db, "pptx_attestations": []},
        [_result(vault, DECK)],
        source_root=vault,
        selected_decks=[DECK],
        artifact_dir=PurePosixPath(catalog_deck.DEFAULT_ARTIFACT_DIR),
        needs_refresh=set(),
    )
    (binding,) = automatic
    assert binding["record"]["talk_filename"] == OTHER_TALK["filename"]
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="differs from live deck"
    ):
        mutate.build_candidate(db, automatic, vault_root=vault)


def test_explicit_replacement_survives_cleared_duplicate_link(vault):
    other = prepare_two_deliveries(vault)
    repair_duplicate(vault, link=True)
    plan = attest.plan(
        vault,
        deck=other,
        talk=OTHER_TALK["filename"],
        role=None,
        evidence="Final edit",
        replace=True,
    )
    mutation = plan["mutations"][0]
    invalid = {**mutation, "record": {**mutation["record"], "replaces": None}}
    db = json.loads((vault / "tracking-database.json").read_text())
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="replaces expectation failed"
    ):
        mutate.build_candidate(db, [invalid], vault_root=vault)
    apply(vault, plan)
    (vault / DECK).unlink()
    assert check_preflight(vault)[0] == 0

    repair_duplicate(vault, link=False)
    assert check_preflight(vault)[0] == 0
    report = catalog_deck.execute(
        vault, extraction=_write_extraction(vault, _result(vault, other))
    )
    assert apply(vault, report["mutation_plan"])["talks"][1]["pptx_path"] == other


@pytest.mark.parametrize("cataloged", [False, True])
def test_duplicate_link_holds_conflicting_active_decisions(vault, cataloged):
    other = prepare_two_deliveries(vault)
    options = {
        "deck": other,
        "talk": OTHER_TALK["filename"],
        "role": None,
        "evidence": "Reviewed",
    }
    apply(vault, attest.plan(vault, **options))
    extraction = _write_extraction(vault, _result(vault, DECK), _result(vault, other))
    if cataloged:
        apply(
            vault, catalog_deck.execute(vault, extraction=extraction)["mutation_plan"]
        )
    repair_duplicate(vault, link=True)

    status, findings = check_preflight(vault)
    assert status == 1
    (conflict,) = [item for item in findings if item["code"] == CONFLICT]
    assert conflict["severity"] == "blocking"
    assert conflict["actual"] == sorted([DECK, other])
    for detail in (DECK, other, "--replace", "--retire"):
        assert detail in conflict["message"]

    report = catalog_deck.execute(
        vault, extraction=extraction, selected_decks=[DECK, other]
    )
    assert [item["disposition"] for item in report["decks"]] == ["review_required"] * 2
    assert not report["mutation_plan"]["mutations"]
    (finding,) = report["attestation_findings"]
    assert finding["pptx_paths"] == conflict["actual"]
    report = sweep.execute(vault, emit_mutations=True)
    assert report["attestation_findings"] == [finding]
    if cataloged:
        assert [item["disposition"] for item in report["rows"]] == [
            "binding_review_required"
        ] * 2
    if cataloged:
        (correction,) = report["mutation_plan"]["mutations"]
        assert correction["expect_pointers"] == {TALK["filename"]: DECK}
    else:
        assert not report["mutation_plan"]["mutations"]
    for key in ("move_plan", "proof_plan"):
        assert not report[key]["mutations"]

    with (vault / DECK).open("ab") as stream:
        stream.write(b"changed deck")
    assert {CONFLICT, "pptx_attestation_lapsed"} <= {
        item["code"] for item in check_preflight(vault)[1]
    }
    apply(vault, attest.plan(vault, replace=True, **options))
    assert not catalog_deck.execute(vault, extraction=extraction).get(
        "attestation_findings"
    )
    assert not any(item["code"] == CONFLICT for item in check_preflight(vault)[1])


def prepare_three_way_conflict(vault, *, cataloged=False):
    third = {**TALK, "filename": "third-delivery.md"}
    _write_database(
        vault,
        vault,
        talks=[TALK, {**OTHER_TALK, "youtube_id": "abcdefghijk"}, third],
    )
    apply(vault, decision(vault, TALK["filename"]))
    other = _deck(vault, "other.pptx", title=OTHER_TALK["title"])
    database_path = vault / "tracking-database.json"
    last = _deck(vault, "third.pptx")
    paths = [DECK, other, last]
    for path, talk in [(other, OTHER_TALK), (last, third)]:
        apply(
            vault,
            attest.plan(
                vault, deck=path, talk=talk["filename"], role=None, evidence="Reviewed"
            ),
        )
    if cataloged:
        extraction = _write_extraction(vault, *(_result(vault, path) for path in paths))
        report = catalog_deck.execute(vault, extraction=extraction)
        apply(vault, report["mutation_plan"])
        # Exercise a catalog binding with an evidence-equivalent absolute pointer.
        db = json.loads(database_path.read_text())
        db["talks"][2]["pptx_path"] = str(vault / last)
        database_path.write_text(json.dumps(db))
    repair_duplicate(vault, link=True)
    repair_duplicate(vault, link=True, filename=third["filename"])
    return paths


@pytest.mark.parametrize("cataloged", [False, True])
def test_three_way_conflict_replacement_from_preflight(vault, cataloged):
    paths = prepare_three_way_conflict(vault, cataloged=cataloged)
    status, findings = check_preflight(vault)
    assert status == 1
    (conflict,) = [item for item in findings if item["code"] == CONFLICT]
    assert conflict["actual"] == sorted(paths)
    command = shlex.split(conflict["message"].split("Use ", 1)[1].split(" with ", 1)[0])
    assert command == ["attest-pptx-deck.py", "--replace"]
    run = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / command[0]),
            *command[1:],
            str(vault),
            "--deck",
            paths[1],
            "--talk",
            OTHER_TALK["filename"],
            "--evidence",
            "Keep the reviewed delivery",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    plan = json.loads(run.stdout)
    (mutation,) = plan["mutations"]
    assert mutation["record"]["replaces"] == [0, 2]
    db = json.loads((vault / "tracking-database.json").read_text())
    assert mutation["replace_attestation"] == [
        db["pptx_attestations"][i] for i in [0, 2]
    ]
    for indices in ([0], [0, 1, 2], [0, 2, 9], [0, 0], [0, True]):
        invalid = {**mutation, "record": {**mutation["record"], "replaces": indices}}
        with pytest.raises(
            mutate.TrackingDatabaseMutationError, match=r"record\.replaces"
        ):
            mutate.build_candidate(db, [invalid], vault_root=vault)
    db["talks"][2].pop("source_relation")
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="expectation failed"
    ):
        mutate.build_candidate(db, [mutation], vault_root=vault)

    db = apply(vault, plan)
    if cataloged:
        assert [talk.get("pptx_path") for talk in db["talks"]] == [None, paths[1], None]
        assert sum(row["matched"] for row in db["pptx_catalog"]) == 1
    for path in (paths[0], paths[2]):
        (vault / path).unlink()
    if cataloged:
        reprove_invalidated_binding(vault)
    assert check_preflight(vault)[0] == 0


@pytest.mark.parametrize("index", [0, 1, 2])
def test_retire_any_present_competing_decision(vault, index):
    paths = prepare_three_way_conflict(vault)
    options = dict(
        talk=None, role=None, evidence="Withdraw the competing decision", retire=True
    )
    plan = attest.plan(vault, deck=paths[index], **options)
    remaining = sorted(path for path in paths if path != paths[index])
    apply(vault, plan)
    status, findings = check_preflight(vault)
    assert status == 1
    assert [item["actual"] for item in findings if item["code"] == CONFLICT] == [
        remaining
    ]
    apply(vault, attest.plan(vault, deck=remaining[0], **options))
    assert check_preflight(vault)[0] == 0
    with pytest.raises(ValueError, match="requires a missing deck"):
        attest.plan(vault, deck=remaining[1], **options)


def test_retirement_refused_when_source_root_disappears(vault):
    source = vault / "source"
    source.mkdir()
    _deck(source)
    _write_database(vault, source)
    apply(vault, decision(vault, None))
    (source / DECK).unlink()
    options = {
        "deck": DECK,
        "talk": None,
        "role": None,
        "evidence": "Removed",
        "retire": True,
    }
    plan = attest.plan(vault, **options)
    db = vault / "tracking-database.json"
    before = db.read_bytes()
    plan_path = vault / "retire.json"
    plan_path.write_text(json.dumps(plan))
    dry_run = mutate.execute(db, plan_path, apply=False, expected_sha256=None)
    source.rename(vault / "unmounted")

    with pytest.raises(ValueError, match="readable PPTX source root"):
        attest.plan(vault, **options)
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="readable PPTX source root"
    ):
        mutate.execute(
            db,
            plan_path,
            apply=True,
            expected_sha256=dry_run["input_sha256"],
            expected_output_sha256=dry_run["output_sha256"],
        )
    assert db.read_bytes() == before


@pytest.mark.parametrize("planner", ["catalog", "sweep"])
def test_owner_moves_from_same_source_form_one_applicable_batch(vault, planner):
    second = _deck(vault, "second.pptx")
    third_talk = {**OTHER_TALK, "filename": "third-delivery.md", "title": "Other talk"}
    _write_database(
        vault,
        vault,
        talks=[{**TALK, "pptx_path": DECK}, OTHER_TALK, third_talk],
        catalog=[catalog_row(path, TALK["filename"]) for path in (DECK, second)],
    )
    apply(vault, decision(vault))
    apply(
        vault,
        attest.plan(
            vault,
            deck=second,
            talk=third_talk["filename"],
            role=None,
            evidence="Reviewed",
        ),
    )
    plan = (
        catalog_deck.execute(
            vault,
            extraction=_write_extraction(
                vault, _result(vault, DECK), _result(vault, second)
            ),
        )["mutation_plan"]
        if planner == "catalog"
        else sweep.execute(vault, emit_mutations=True)["move_plan"]
    )
    assert [
        mutation["expect_talk_pptx_path"]
        for mutation in plan["mutations"]
        if mutation["kind"] == "sever_pptx_talk_binding"
    ] == [DECK, {"$missing": True}]
    db = apply(vault, plan)
    assert [talk.get("pptx_path") for talk in db["talks"]] == [None, DECK, second]
    assert {row["pptx_path"]: row["talk_filename"] for row in db["pptx_catalog"]} == {
        DECK: OTHER_TALK["filename"],
        second: third_talk["filename"],
    }


@pytest.fixture
def evidence_vault(vault):
    from test_pattern_evidence import _write_pptx

    _write_pptx(vault / DECK, slide_count=42)
    return vault


@pytest.fixture
def case_alias(evidence_vault):
    alias = DECK.replace("DevOps", "DEVOPS")
    if not (evidence_vault / alias).exists():
        pytest.skip("temporary directory uses a case-sensitive filesystem")
    assert (evidence_vault / alias).samefile(evidence_vault / DECK)
    return alias


@pytest.mark.parametrize("target", [None, OTHER_TALK["filename"]])
def test_case_alias_cannot_bypass_owner_decision(evidence_vault, case_alias, target):
    vault = evidence_vault
    apply(
        vault,
        attest.plan(
            vault,
            deck=case_alias,
            talk=target,
            role=None if target else "backup",
            evidence="Reviewed the actual delivery",
        ),
    )
    source_alias = vault.with_name(vault.name.upper())
    extraction = _write_extraction(
        vault, _result(vault, DECK, pptx_path=str(source_alias / DECK))
    )
    report = catalog_deck.execute(
        vault, extraction=extraction, selected_decks=[case_alias]
    )
    db = apply(vault, report["mutation_plan"])
    row = db["pptx_catalog"][0]
    assert row["pptx_path"] == DECK
    assert row["talk_filename"] == target
    assert native_counts(vault, db) == [None, 42 if target else None]
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


def test_attest_cli_uses_existing_catalog_spelling(evidence_vault, case_alias):
    vault = evidence_vault
    apply(vault, catalog(vault)["mutation_plan"])
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "attest-pptx-deck.py"),
            str(vault),
            "--deck",
            str(vault / case_alias),
            "--no-talk",
            "--role",
            "backup",
            "--evidence",
            "Reviewed the backup",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    plan = json.loads(result.stdout)
    (mutation,) = plan["mutations"]
    assert mutation["record"]["pptx_path"] == DECK
    assert mutation["expect_catalog"]["pptx_path"] == DECK
    apply(vault, plan)
    report = catalog_deck.execute(
        vault,
        extraction=_write_extraction(vault, _result(vault, case_alias)),
        selected_decks=[DECK, case_alias],
    )
    assert len(report["decks"]) == 1
    assert report["decks"][0]["disposition"] == "already_cataloged"
    assert report["mutation_plan"]["mutations"] == []
    db = apply(vault, sweep.execute(vault, emit_mutations=True)["mutation_plan"])
    assert [row["pptx_path"] for row in db["pptx_catalog"]] == [DECK]
    assert native_counts(vault, db) == [None, None]
    assert check_preflight(vault)[0] == 0


@pytest.mark.parametrize("target", [None, OTHER_TALK["filename"]])
@pytest.mark.parametrize("planner", ["catalog", "sweep"])
def test_case_variant_absolute_pointer_is_cleared(
    evidence_vault, case_alias, target, planner
):
    vault = evidence_vault
    pointer = str(vault / case_alias)
    _write_database(
        vault,
        vault,
        talks=[{**TALK, "pptx_path": pointer}, OTHER_TALK],
        catalog=[catalog_row(DECK, None)] if planner == "sweep" else [],
    )
    apply(vault, decision(vault, target))
    if planner == "catalog":
        plan = catalog(vault)["mutation_plan"]
    else:
        plans = sweep.execute(vault, emit_mutations=True)
        plan = plans["move_plan" if target else "mutation_plan"]
    assert plan["mutations"][0]["expect_pointers"] == {TALK["filename"]: pointer}
    db = apply(vault, plan)
    assert native_counts(vault, db) == [None, 42 if target else None]
    assert check_preflight(vault)[0] == 0


@pytest.mark.parametrize("target", [None, OTHER_TALK["filename"]])
def test_symlink_source_root_and_real_absolute_pointer_share_identity(
    evidence_vault, target
):
    vault = evidence_vault
    source = vault / "real-source"
    source.mkdir()
    (source / DECK).parent.mkdir(parents=True)
    (source / DECK).write_bytes((evidence_vault / DECK).read_bytes())
    link = vault / "linked-source"
    link.symlink_to(source, target_is_directory=True)
    pointer = str(source / DECK)
    _write_database(vault, link, talks=[{**TALK, "pptx_path": pointer}, OTHER_TALK])
    apply(vault, decision(vault, target))
    assert check_preflight(vault)[0] == 1
    extraction = _write_extraction(vault, _result(link, DECK, pptx_path=pointer))
    plan = catalog_deck.execute(vault, extraction=extraction)["mutation_plan"]
    assert plan["mutations"][0]["expect_pointers"] == {TALK["filename"]: pointer}
    db = apply(vault, plan)
    assert "pptx_path" not in db["talks"][0]
    assert db["pptx_catalog"][0]["talk_filename"] == target
    assert db["talks"][1].get("pptx_path") == (pointer if target else None)
    assert native_counts(vault, db) == [None, 42 if target else None]
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


@pytest.mark.parametrize("unbound_row", [False, True])
@pytest.mark.parametrize("source_config", ["explicit", "null", "absent"])
def test_pointer_only_claims_block_after_duplicate_is_cleared(
    evidence_vault, unbound_row, source_config
):
    vault = evidence_vault
    pointer = str(vault / DECK)
    db = _write_database(
        vault,
        vault,
        talks=[
            {**TALK, "pptx_path": pointer},
            {**OTHER_TALK, "youtube_id": "abcdefghijk"},
        ],
        catalog=[catalog_row(DECK, None)] if unbound_row else [],
    )
    if source_config == "null":
        db["config"]["pptx_source_dir"] = None
    elif source_config == "absent":
        db["config"].pop("pptx_source_dir")
    database = vault / "tracking-database.json"
    database.write_text(json.dumps(db))
    # Both the pre-#606 single pointer and duplicate aliases are legitimate.
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0
    repair_duplicate(vault, link=True)
    db = json.loads(database.read_text())
    db["talks"][1]["pptx_path"] = DECK
    database.write_text(json.dumps(db))
    assert native_counts(vault, db) == [42, 42]
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0
    repair_duplicate(vault, link=False)

    status, findings = check_preflight(vault)
    assert status == 1
    assert {
        item["filename"] for item in findings if item["code"] == "pptx_pointer_conflict"
    } == {TALK["filename"], OTHER_TALK["filename"]}
    report = sweep.execute(vault, emit_mutations=True)
    assert report["unresolved_binding_count"] == 2
    assert not report["mutation_plan"]["mutations"]
    for conflict in report["pointer_conflicts"]:
        assert conflict["severity"] == "blocking"
        assert TALK["filename"] in conflict["message"]
        assert OTHER_TALK["filename"] in conflict["message"]
        assert "--no-talk" in conflict["message"]
    assert native_counts(vault, json.loads(database.read_text())) == [42, 42]
    apply(vault, decision(vault))
    db = apply(vault, sweep.execute(vault, emit_mutations=True)["mutation_plan"])
    assert native_counts(vault, db) == [None, 42]
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


def test_source_switch_preserves_relative_pointer_to_bound_deck(evidence_vault):
    vault = evidence_vault
    from test_pattern_evidence import _write_pptx

    old = vault / DECK
    new_root = vault / "new-source"
    new = new_root / DECK
    new.parent.mkdir(parents=True)
    new.write_bytes(old.read_bytes())
    _write_database(
        vault,
        vault,
        talks=[
            {**TALK, "pptx_path": str(old)},
            {**OTHER_TALK, "youtube_id": "abcdefghijk"},
        ],
    )
    repair_duplicate(vault, link=True)
    apply(vault, decision(vault))
    db = apply(vault, catalog(vault)["mutation_plan"])
    assert native_counts(vault, db) == [42, 42]
    assert check_preflight(vault)[0] == 0
    db = apply(
        vault,
        {
            "schema_version": mutate.MUTATION_PLAN_SCHEMA_VERSION,
            "mutations": [
                {
                    "kind": "set_config",
                    "path": ["pptx_source_dir"],
                    "expect": str(vault),
                    "value": str(new_root),
                    "expect_pointers": {TALK["filename"]: str(old)},
                }
            ],
        },
    )
    _write_pptx(old, slide_count=57)
    assert "pptx_path" not in db["talks"][0]
    assert db["talks"][1]["pptx_path"] == DECK
    assert native_counts(vault, db) == [None, 42]
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


def test_retire_missing_deck_unbinds_legacy_absolute_catalog_row(vault):
    deck = vault / DECK
    literal = str(deck)
    row = catalog_row(literal, TALK["filename"])
    _write_database(
        vault, vault, talks=[{**TALK, "pptx_path": literal}, OTHER_TALK], catalog=[row]
    )
    apply(vault, decision(vault, TALK["filename"]))
    deck.unlink()
    plan = retirement(vault, DECK)
    (mutation,) = plan["mutations"]
    assert mutation["expect_catalog"] == row
    assert mutation["expect_pointers"] == {TALK["filename"]: literal}
    db = apply(vault, plan)
    assert db["pptx_catalog"] == [{**row, "talk_filename": None, "matched": False}]
    assert "pptx_path" not in db["talks"][0]
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


def test_unbound_duplicate_group_keeps_one_deck_identity(evidence_vault):
    from test_pattern_evidence import _write_pptx

    vault = evidence_vault
    other = "duplicate-copy.pptx"
    _write_pptx(vault / other, slide_count=57)
    _write_database(
        vault,
        vault,
        talks=[
            {**TALK, "pptx_path": other},
            {**OTHER_TALK, "youtube_id": "abcdefghijk", "pptx_path": DECK},
        ],
    )
    repair_duplicate(vault, link=True)
    assert check_preflight(vault)[0] == 1
    report = sweep.execute(vault, emit_mutations=True)
    assert report["unresolved_binding_count"] == 1
    plan = report["mutation_plan"]
    assert plan["mutations"][0]["expect_pointers"] == {TALK["filename"]: other}
    assert native_counts(vault, apply(vault, plan)) == [None, 42]
    assert check_preflight(vault)[0] == 0


def test_catalog_alias_bindings_conflict_even_without_pointers(vault):
    _write_database(
        vault,
        vault,
        catalog=[
            catalog_row(DECK, TALK["filename"]),
            catalog_row(str(vault / DECK), OTHER_TALK["filename"]),
        ],
    )
    status, findings = check_preflight(vault)
    assert status == 1
    assert [item["code"] for item in findings].count(
        "pptx_delivery_claim_conflict"
    ) == 2
    report = sweep.execute(vault, emit_mutations=True)
    assert report["unresolved_binding_count"] == 2
    assert report["conflicting_binding_indices"] == [0, 1]
    db = apply(vault, report["mutation_plan"])
    assert all(row["talk_filename"] is None for row in db["pptx_catalog"])
    assert check_preflight(vault)[0] == 0


@pytest.mark.parametrize(
    "operation", ["no-talk", "sweep-move", "catalog-move", "retire"]
)
def test_attestation_severs_aliased_bindings(vault, operation):
    alias = str(vault / DECK)
    rows = [catalog_row(path, TALK["filename"]) for path in (DECK, alias)]
    talks = [{**TALK, "pptx_path": alias}, OTHER_TALK]
    pointers = {TALK["filename"]: alias}
    if operation == "no-talk":
        rows[1] = catalog_row(alias, OTHER_TALK["filename"])
        talks[1] = {**OTHER_TALK, "pptx_path": DECK}
        pointers[OTHER_TALK["filename"]] = DECK
    _write_database(
        vault,
        vault,
        talks=talks,
        catalog=rows,
    )
    assert check_preflight(vault)[0] == 1
    if operation == "retire":
        apply(vault, decision(vault, TALK["filename"]))
        (vault / DECK).unlink()
        plan = retirement(vault, DECK)
    else:
        plan = decision(
            vault, None if operation == "no-talk" else OTHER_TALK["filename"]
        )

    (mutation,) = plan["mutations"]
    assert mutation["sever_catalog_rows"] == rows
    pointer_key = "expect_pointers" if operation == "retire" else "sever_pointers"
    assert mutation[pointer_key] == pointers
    stale = json.loads((vault / "tracking-database.json").read_text())
    stale["pptx_catalog"][1]["slide_count"] += 1
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="sever_catalog_rows"
    ):
        mutate.build_candidate(stale, plan["mutations"], vault_root=vault)

    db = apply(vault, plan)
    assert all(row["talk_filename"] is None for row in db["pptx_catalog"])
    assert all("pptx_path" not in talk for talk in db["talks"])
    assert check_preflight(vault)[0] == 0
    if operation.endswith("-move"):
        move = (
            sweep.execute(vault, emit_mutations=True)["move_plan"]
            if operation == "sweep-move"
            else catalog(vault)["mutation_plan"]
        )
        db = apply(vault, move)
        assert [row["talk_filename"] for row in db["pptx_catalog"]].count(
            OTHER_TALK["filename"]
        ) == 1
        assert not sweep.execute(vault, emit_mutations=True)["move_plan"]["mutations"]
        refresh = catalog(vault)["mutation_plan"]
        if refresh["mutations"]:
            db = apply(vault, refresh)
        assert [row["talk_filename"] for row in db["pptx_catalog"]].count(
            OTHER_TALK["filename"]
        ) == 1
        assert check_preflight(vault)[0] == 0


@pytest.mark.parametrize("operation", ["aliased", "catalog", "sweep", "retire"])
def test_no_talk_preserves_different_deck_with_same_path_suffix(vault, operation):
    source = vault / "presentations"
    _deck(source)
    other = _deck(source, f"outside/{DECK}", title="Different deck")
    pointer = str(source / other)
    _write_database(vault, source, talks=[{**TALK, "pptx_path": pointer}, OTHER_TALK])
    apply(
        vault,
        attest.plan(
            vault, deck=other, talk=TALK["filename"], role=None, evidence="Reviewed"
        ),
    )
    db = apply(
        vault,
        catalog_deck.execute(
            vault, extraction=_write_extraction(vault, _result(source, other))
        )["mutation_plan"],
    )
    (other_row,) = db["pptx_catalog"]
    (other_decision,) = db["pptx_attestations"]
    assert db["talks"][0]["pptx_path"] == pointer
    assert check_preflight(vault)[0] == 0

    paths = [DECK]
    if operation in {"aliased", "retire"}:
        paths.append(str(source / DECK))
    if operation == "retire":
        # Keep a case variant alongside the relative and absolute aliases.
        if (source / DECK.swapcase()).exists():
            paths.append(DECK.swapcase())
        db = apply(vault, decision(vault, None))
    db["pptx_catalog"].extend(catalog_row(path, TALK["filename"]) for path in paths)
    if operation == "aliased":
        db["talks"][1]["pptx_path"] = DECK
    (vault / "tracking-database.json").write_text(json.dumps(db))

    if operation == "retire":
        (source / DECK).unlink()
        plan = retirement(vault, DECK)
        assert plan["mutations"][0]["expect_pointers"] == {}
    else:
        plan = decision(vault, None)
    if operation == "aliased":
        assert plan["mutations"][0]["sever_pointers"] == {OTHER_TALK["filename"]: DECK}
    db = apply(vault, plan)
    if operation == "catalog":
        plan = catalog_deck.execute(
            vault, extraction=_write_extraction(vault, _result(source, DECK))
        )["mutation_plan"]
    elif operation == "sweep":
        plan = sweep.execute(vault, emit_mutations=True)["mutation_plan"]
    if operation in {"catalog", "sweep"}:
        sever = plan["mutations"][0]
        assert sever["kind"] == "sever_attested_pptx_claims"
        assert sever["expect_pointers"] == {}
        db = apply(vault, plan)
    assert db["talks"][0]["pptx_path"] == pointer
    assert "pptx_path" not in db["talks"][1]
    assert db["pptx_attestations"][0] == other_decision
    assert db["pptx_catalog"][0] == other_row
    assert all(row["talk_filename"] is None for row in db["pptx_catalog"][1:])
    assert check_preflight(vault)[0] == 0


@pytest.mark.parametrize("planner", ["catalog", "sweep"])
def test_owner_binding_moves_from_absolute_alias_to_relative_row(vault, planner):
    absolute = str(vault / DECK)
    target = OTHER_TALK["filename"]
    _write_database(
        vault,
        vault,
        talks=[{**TALK, "pptx_path": DECK}, {**OTHER_TALK, "pptx_path": absolute}],
        catalog=[catalog_row(absolute, target), catalog_row(DECK, TALK["filename"])],
    )
    apply(vault, decision(vault))
    status, findings = check_preflight(vault)
    assert status == 1
    assert any(
        finding["code"] == "pptx_talk_binding_unassessed" for finding in findings
    )

    if planner == "catalog":
        report = catalog(vault)
        (deck,) = report["decks"]
        assert deck["pptx_path"] == DECK
        assert deck["disposition"] == "bind"
        plan = report["mutation_plan"]
    else:
        plan = sweep.execute(vault, emit_mutations=True)["move_plan"]
    db = apply(vault, plan)
    assert [(row["pptx_path"], row["talk_filename"]) for row in db["pptx_catalog"]] == [
        (absolute, None),
        (DECK, target),
    ]
    assert "pptx_path" not in db["talks"][0]
    assert db["talks"][1]["pptx_path"] == DECK
    assert check_preflight(vault)[0] == 0
    sweep_report = sweep.execute(vault, emit_mutations=True)
    assert sweep_report["unresolved_binding_count"] == 0
    assert not sweep_report["move_plan"]["mutations"]
    assert not sweep_report["mutation_plan"]["mutations"]


def test_catalog_rebinds_owner_from_absolute_only_row(vault):
    absolute = str(vault / DECK)
    target = OTHER_TALK["filename"]
    _write_database(
        vault,
        vault,
        talks=[TALK, {**OTHER_TALK, "pptx_path": absolute}],
        catalog=[catalog_row(absolute, target)],
    )
    apply(vault, decision(vault))
    assert check_preflight(vault)[0] == 1

    report = catalog(vault)
    (deck,) = report["decks"]
    assert (deck["pptx_path"], deck["disposition"]) == (DECK, "bind")
    db = apply(vault, report["mutation_plan"])
    assert [(row["pptx_path"], row["talk_filename"]) for row in db["pptx_catalog"]] == [
        (DECK, target)
    ]
    assert db["talks"][1]["pptx_path"] == absolute
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


def test_sweep_clears_duplicate_before_unbinding_its_deck(evidence_vault):
    vault = evidence_vault
    other = _deck(vault, "old-deck.pptx")
    _write_database(
        vault,
        vault,
        talks=[
            {**TALK, "pptx_path": other},
            {**OTHER_TALK, "youtube_id": "abcdefghijk", "pptx_path": DECK},
        ],
        catalog=[catalog_row(DECK, OTHER_TALK["filename"])],
    )
    repair_duplicate(vault, link=True)
    apply(vault, decision(vault, None))
    report = sweep.execute(vault, emit_mutations=True)
    plan = report["mutation_plan"]
    assert [m["kind"] for m in plan["mutations"]] == [
        "clear_conflicting_pptx_pointers",
        "sever_attested_pptx_claims",
    ]
    db = apply(vault, plan)
    assert all("pptx_path" not in talk for talk in db["talks"])
    assert db["pptx_catalog"][0]["talk_filename"] is None
    assert check_preflight(vault)[0] == 0


def test_owner_decisions_conflict_when_distinct_decks_become_aliases(vault):
    other = "second-copy.pptx"
    original = vault / DECK
    copy = vault / other
    copy.write_bytes(original.read_bytes())
    apply(vault, decision(vault, TALK["filename"]))
    apply(
        vault,
        attest.plan(
            vault,
            deck=other,
            talk=OTHER_TALK["filename"],
            role=None,
            evidence="Reviewed the separately stored deck",
        ),
    )
    assert check_preflight(vault)[0] == 0
    copy.unlink()
    copy.hardlink_to(original)

    status, findings = check_preflight(vault)
    assert status == 1
    conflicts = [item for item in findings if item["code"] == CONFLICT]
    assert {item["filename"] for item in conflicts} == {
        TALK["filename"],
        OTHER_TALK["filename"],
    }
    assert all(item["actual"] == sorted([DECK, other]) for item in conflicts)
    assert sweep.execute(vault)["unresolved_binding_count"] == 1
    report = catalog(vault)
    assert report["decks"][0]["disposition"] == "review_required"
    assert report["mutation_plan"]["mutations"] == []

    plan = retirement(vault, other)
    (mutation,) = plan["mutations"]
    assert mutation["expect"]["pptx_path"] == other
    assert mutation["expect_conflict"][0]["pptx_path"] == DECK
    apply(vault, plan)
    assert check_preflight(vault)[0] == 0
    assert sweep.execute(vault)["unresolved_binding_count"] == 0


def test_vocabulary_edit_clears_owner_proof_and_sweep_preserves_receipt(vault):
    apply(vault, decision(vault))
    original = apply(vault, catalog(vault)["mutation_plan"])
    [record] = original["pptx_catalog"]
    assert record["visual_extracted"] is True
    edited = apply(
        vault,
        {
            "schema_version": 2,
            "mutations": [
                {
                    "kind": "apply_reviewed_metadata",
                    "filename": OTHER_TALK["filename"],
                    "expect": {"title": OTHER_TALK["title"]},
                    "set": {"title": "A revised delivery title"},
                }
            ],
        },
    )
    assert edited["pptx_attestations"] == original["pptx_attestations"]
    [cleared] = edited["pptx_catalog"]
    assert cleared["identity_assessment"]["reason_codes"] == [
        "identity_invalidated_by_vocabulary_change"
    ]
    assert cleared["talk_filename"] == OTHER_TALK["filename"]
    restored = reprove_invalidated_binding(vault)
    [refreshed] = restored["pptx_catalog"]
    assert refreshed["identity_assessment"]["schema_version"] == 6
    assert refreshed["identity_assessment"]["reason_codes"] == [
        "identity_owner_attested"
    ]
    assert refreshed["visual_extracted"] is True
    assert refreshed["visual_evidence"] == record["visual_evidence"]


@pytest.mark.parametrize("attested", [True, False])
def test_duplicate_move_preserves_current_receipt(vault, attested):
    from pptx_catalog_selection import classify_catalog

    _write_database(
        vault, vault, talks=[TALK, {**OTHER_TALK, "youtube_id": "abcdefghijk"}]
    )
    if attested:
        apply(vault, decision(vault, TALK["filename"]))
    original = apply(vault, catalog(vault)["mutation_plan"])["pptx_catalog"][0]
    assert original["talk_filename"] == TALK["filename"]
    repair_duplicate(vault, link=True)
    report = sweep.execute(vault, emit_mutations=True)
    db = apply(vault, report["move_plan"])
    moved = db["pptx_catalog"][0]
    assert moved["talk_filename"] == OTHER_TALK["filename"]
    assert moved["visual_extracted"] is True
    assert moved["visual_evidence"] == original["visual_evidence"]
    [status] = classify_catalog(db, vault_root=vault, pptx_source_dir=vault)
    assert status["needs_extraction"] is False


@pytest.mark.parametrize("planner", ["catalog", "sweep"])
@pytest.mark.parametrize("target", [TALK["filename"], OTHER_TALK["filename"]])
def test_selected_pointer_under_symlink_root(evidence_vault, planner, target):
    vault = evidence_vault
    link = vault / "linked"
    link.symlink_to(vault, target_is_directory=True)
    literal = str(vault / DECK)
    _write_database(
        vault,
        link,
        talks=[{**TALK, "pptx_path": literal}, OTHER_TALK],
        catalog=[catalog_row(DECK, TALK["filename"])] if planner == "sweep" else [],
    )
    apply(vault, decision(vault, target))
    same = target == TALK["filename"]
    plan = (
        catalog(vault)["mutation_plan"]
        if planner == "catalog"
        else sweep.execute(vault, emit_mutations=True)[
            "proof_plan" if same else "move_plan"
        ]
    )
    db = apply(vault, plan)
    assert db["talks"][0 if same else 1]["pptx_path"] == literal
    assert native_counts(vault, db) == ([42, None] if same else [None, 42])
    assert check_preflight(vault)[0] == 0


def test_retire_missing_case_variant(evidence_vault, case_alias):
    vault = evidence_vault
    apply(
        vault,
        attest.plan(
            vault,
            deck=case_alias,
            talk=TALK["filename"],
            role=None,
            evidence="Reviewed",
        ),
    )
    db = apply(vault, catalog(vault)["mutation_plan"])
    assert db["pptx_catalog"][0]["pptx_path"] == DECK
    assert db["pptx_attestations"][-1]["pptx_path"] == case_alias
    (vault / DECK).unlink()
    retired = apply(vault, retirement(vault, case_alias))
    assert retired["pptx_catalog"][0]["talk_filename"] is None
    assert "pptx_path" not in retired["talks"][0]
    assert check_preflight(vault)[0] == 0


def test_unreadable_pointer_holds_entire_move(vault, monkeypatch):
    import pptx_catalog_assessment as assessment

    _write_database(
        vault,
        vault,
        talks=[{**TALK, "pptx_path": DECK}, OTHER_TALK],
        catalog=[catalog_row(DECK, TALK["filename"])],
    )
    apply(vault, decision(vault))
    plan = sweep.execute(vault, emit_mutations=True)["move_plan"]

    def refuse_root(path, trusted_root):
        raise assessment.PptxEvidenceError(
            "unavailable", reason_code="pptx_artifact_unavailable"
        )

    monkeypatch.setattr(assessment, "validate_pptx_pointer_root", refuse_root)
    report = sweep.execute(vault, emit_mutations=True)
    assert report["mutation_findings"][0]["reason_code"] == "unreadable_pptx_pointer"
    assert not report["move_plan"]["mutations"]
    assert not report["mutation_plan"]["mutations"]
    result = catalog(vault)
    assert result["decks"][0]["reason_codes"] == ["unreadable_pptx_pointer"]
    assert not result["mutation_plan"]["mutations"]
    with pytest.raises(
        mutate.TrackingDatabaseMutationError, match="no readable PPTX pointer"
    ):
        apply(vault, plan)
