#!/usr/bin/env python3
"""Assess every stored PPTX-to-talk binding in the catalog (#176).

`_apply_record_pptx` refuses a NEW binding nothing proved, and preflight blocks
a row whose binding is unproven. Neither assesses the rows already there: they
were bound before any assessment existed, so they are all unproven and all
blocking, and nothing in the toolkit could say which of them are actually
right. This is that sweep.

Every catalog row is assessed against the vault's talk records, from facts both
sides already carry — the deck's path, document properties, and title slide
against the catalog's title, conference, and delivery date. The result is one
disposition per row:

* `binding_confirmed` — the assessment selects the talk the row already names.
* `binding_contradicted` — the assessment selects a DIFFERENT talk. The row is
  feeding one talk's slide counts, OCR, and pattern observations to another.
* `binding_review_required` — candidates are ambiguous or contradictory. Nothing
  is proven either way, which is not the same as the binding being wrong.
* `binding_unproven` — no signal agreed with any talk.
* `unbound_row` — the row names no talk. Reported with its assessment so a
  catalog-only deck is visible, never as a proposal to bind it.

The sweep is read-only. It reports evidence for owner review and can emit
plans to sever, confirm, or move a binding through the database writer.

Signals observed: the path's venue and delivery year, the deck's document
properties, its title slide, and filename similarity. The published-PDF signal
`pptx_talk_identity` accepts is NOT observed — no deterministic deck-to-PDF
binding exists to read, and guessing one would manufacture the evidence the
identity module exists to require.

Determinism: the report depends only on the database's bytes and the decks'
bytes. No clock is consulted, so the same inputs give the same report.

Usage: sweep-pptx-talk-identity.py <vault-root-or-database-path>
       sweep-pptx-talk-identity.py <vault-root> --dispositions binding_contradicted
Stdout: one JSON object; `rows[]` carries the disposition, verdict, reason
        codes, the deck facts that were readable, and the candidate table.
Stderr: one actionable, path-neutral line when the database cannot be read.
Exit 0 when the catalog was assessed, 2 when the database is unusable.
Exit 0 with contradicted rows is the normal "work to do" result — this is a
reporting tool, not a gate. Preflight is the gate.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from pptx_catalog_assessment import (
    candidate_talks,
    delivery_deck_claims,
    configured_speaker_name,
    foreign_deck_claims,
    material_assessment,
    resolved_talk_filenames,
    resolve_input,
    resolve_pptx_source_dir,
    stored_proof,
    talks_by_filename,
)
from pptx_deck_facts import (
    DECK_FACTS_SCHEMA_VERSION,
    read_deck_identity_facts,
)
from pptx_talk_identity import (
    PPTX_TALK_IDENTITY_SCHEMA_VERSION,
    VERDICT_MATCHED,
    VERDICT_REVIEW_REQUIRED,
    PptxTalkIdentityError,
    assess_pptx_talk_identity,
    binding_refusal,
)
from tracking_database import (
    MUTATION_PLAN_SCHEMA_VERSION,
    PPTX_CATALOG_RECORD_SCHEMA_VERSION,
    TrackingDatabaseError,
    assess_tracking_database,
    validate_pptx_visual_fields,
)
from tracking_database_io import (
    DATABASE_READ_DIAGNOSTICS,
    DATABASE_READ_FALLBACK,
    TrackingDatabaseIOError,
    decode_json_object,
    snapshot_tracking_database,
)

REPORT_SCHEMA_VERSION = 1
# The owner writer's missing-value sentinel, restated here because the plan
# is JSON handed to that writer rather than a Python call into it.
MISSING_MARKER = {"$missing": True}

DISPOSITION_CONFIRMED = "binding_confirmed"
DISPOSITION_CONTRADICTED = "binding_contradicted"
DISPOSITION_REVIEW_REQUIRED = "binding_review_required"
DISPOSITION_UNPROVEN = "binding_unproven"
DISPOSITION_UNBOUND = "unbound_row"
DISPOSITION_UNASSESSABLE = "binding_unassessable"

DISPOSITIONS = (
    DISPOSITION_CONFIRMED,
    DISPOSITION_CONTRADICTED,
    DISPOSITION_REVIEW_REQUIRED,
    DISPOSITION_UNPROVEN,
    DISPOSITION_UNBOUND,
    DISPOSITION_UNASSESSABLE,
)

# Every disposition but these two leaves a talk bound to a deck nothing proved
# it belongs to. Counted separately so the report's headline is the number of
# bindings that must be resolved before a reparse re-derives evidence through
# them, not the number of rows.
RESOLVED_DISPOSITIONS = frozenset({DISPOSITION_CONFIRMED, DISPOSITION_UNBOUND})


def _disposition(
    verdict: str,
    selected: str | None,
    stored_talk: str | None,
) -> str:
    if stored_talk is None:
        return DISPOSITION_UNBOUND
    if verdict == VERDICT_MATCHED:
        return (
            DISPOSITION_CONFIRMED
            if selected == stored_talk
            else DISPOSITION_CONTRADICTED
        )
    if verdict == VERDICT_REVIEW_REQUIRED:
        return DISPOSITION_REVIEW_REQUIRED
    return DISPOSITION_UNPROVEN


def sweep_catalog(
    database: Mapping[str, Any],
    *,
    pptx_source_dir: object,
) -> list[dict[str, Any]]:
    """Assess every catalog row's stored binding, in stored order.

    Read fresh deck facts even when the stored assessment is invalidated or
    uses an earlier schema.
    A row that cannot be assessed is reported as `binding_unassessable` rather
    than dropped: a missing row would read as a binding with nothing wrong.
    """
    catalog = database.get("pptx_catalog")
    if not isinstance(catalog, list):
        return []
    candidates = candidate_talks(database)
    resolved = resolved_talk_filenames({talk["filename"]: talk for talk in candidates})
    speaker_name = configured_speaker_name(database)
    rows: list[dict[str, Any]] = []
    for index, record in enumerate(catalog):
        if not isinstance(record, Mapping):
            rows.append(
                {
                    "index": index,
                    "pptx_path": None,
                    "stored_talk_filename": None,
                    "disposition": DISPOSITION_UNASSESSABLE,
                    "reason_codes": ["catalog_row_not_an_object"],
                }
            )
            continue
        stored_talk = record.get("talk_filename")
        stored_talk = stored_talk if isinstance(stored_talk, str) else None
        reading = read_deck_identity_facts(record.get("pptx_path"), pptx_source_dir)
        # The reading digests its own descriptor, so the generation and the
        # facts are the same bytes by construction. Fingerprinting the path
        # separately here would reintroduce the window it closes: two opens of
        # one path are not two views of one file, and an A->B->A replacement
        # defeats any before/after comparison built on them.
        observed_identity = reading.source_identity
        try:
            assessment = assess_pptx_talk_identity(
                reading.facts,
                candidates,
                source_identity=observed_identity,
                speaker_name=speaker_name,
                resolved_filenames=resolved,
            )
        except PptxTalkIdentityError as exc:
            # The prose names the rejected value, which came out of the
            # database (`no-secrets` -> Logging). Report the closed code.
            rows.append(
                {
                    "index": index,
                    "pptx_path": reading.pptx_path or None,
                    "stored_talk_filename": stored_talk,
                    "disposition": DISPOSITION_UNASSESSABLE,
                    "reason_codes": ["identity_assessment_refused"],
                    "deck_facts_reason_code": reading.reason_code,
                    "error": type(exc).__name__,
                }
            )
            continue
        rows.append(
            {
                "index": index,
                "pptx_path": reading.pptx_path,
                "stored_talk_filename": stored_talk,
                "disposition": _disposition(
                    assessment.verdict,
                    assessment.selected_talk_filename,
                    stored_talk,
                ),
                "verdict": assessment.verdict,
                "artifact_role": assessment.artifact_role,
                "selected_talk_filename": assessment.selected_talk_filename,
                "reason_codes": list(assessment.reason_codes),
                "deck_facts_reason_code": reading.reason_code,
                "deck_slide_count": reading.slide_count,
                "stored_slide_count": record.get("slide_count"),
                "observed_facts": sorted(
                    key for key in reading.facts if key != "pptx_path"
                ),
                # The candidate table, not a summary. It is what makes the
                # verdict checkable by someone who was not here when it ran.
                "assessment": material_assessment(assessment),
            }
        )
    return rows


# Every disposition that leaves a talk bound to a deck nothing proved.
# `binding_unassessable` belongs here too: "the assessment could not run" is the
# strongest form of "not proven", and leaving those bound while the plan reads
# as complete is the failure the plan exists to prevent.
SEVERABLE_DISPOSITIONS = frozenset(
    {
        DISPOSITION_CONTRADICTED,
        DISPOSITION_REVIEW_REQUIRED,
        DISPOSITION_UNPROVEN,
        DISPOSITION_UNASSESSABLE,
    }
)


def _catalog_record(
    catalog: Sequence[Any],
    row: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Resolve a report row back to the exact catalog record it describes.

    By INDEX, never by path. A row's `pptx_path` is the deck-facts reading's
    normalized text — whitespace collapsed, length-capped — so a stored path
    carrying internal double spaces would not match the catalog key, and the
    binding would drop out of the plan without a word.
    """
    index = row.get("index")
    if not isinstance(index, int) or isinstance(index, bool):
        return None
    if index < 0 or index >= len(catalog):
        return None
    record = catalog[index]
    return record if isinstance(record, Mapping) else None


def _writer_refusal(
    record: Mapping[str, Any],
    stored_talk: object,
    talks: Mapping[Any, Any],
) -> str | None:
    """Say why the owner writer would refuse this row, or None if it would not.

    Checked while BUILDING the plan, not left to the apply. A plan is a file a
    human reviews and then runs; one that looks actionable and dies partway
    through on a precondition the builder could have seen is worse than one that
    says up front which rows it cannot address.

    Mirrors the writer's own guards — `_nonempty` on the path, `_talk_by_filename`
    on the talk — so a row that survives here is a row the writer accepts.
    """
    pptx_path = record.get("pptx_path")
    if (
        not isinstance(pptx_path, str)
        or not pptx_path.strip()
        or pptx_path != pptx_path.strip()
    ):
        return "catalog row has no usable pptx_path"
    if (
        not isinstance(stored_talk, str)
        or not stored_talk.strip()
        or stored_talk != stored_talk.strip()
    ):
        return "no stored binding this plan can address"
    if stored_talk not in talks:
        return f"binds a talk no record carries ({stored_talk})"
    return None


def _sibling_pointers(
    talks: Mapping[str, Mapping[str, Any]],
    resolved: Mapping[str, str],
    stored_talk: str,
    pptx_path: Any,
    cleared: set[str],
) -> list[dict[str, Any]]:
    """Exact expectations for every OTHER group record naming this deck.

    `cleared` carries records an earlier mutation in the same plan already
    emptied, so a later one expects them gone instead of failing the apply.
    """
    siblings: list[dict[str, Any]] = []
    for filename, talk in talks.items():
        if (
            filename == stored_talk
            or resolved[filename] != resolved[stored_talk]
            or talk.get("pptx_path") != pptx_path
            or filename in cleared
        ):
            continue
        siblings.append({"talk_filename": filename, "expect_pptx_path": pptx_path})
    return siblings


def _sever_mutation(
    record: Mapping[str, Any],
    expected_path: Any,
    siblings: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    mutation: dict[str, Any] = {
        "kind": "sever_pptx_talk_binding",
        "pptx_path": record["pptx_path"],
        "expect": dict(record),
        "expect_talk_pptx_path": expected_path,
    }
    if siblings:
        mutation["clear_sibling_pptx_paths"] = [dict(item) for item in siblings]
    return mutation


def sever_mutations(
    database: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build the owner plan that breaks every binding this sweep could not prove.

    One mutation per unproven binding, each carrying the exact prior catalog row
    and the talk's exact prior `pptx_path`. The preconditions are the point: the
    plan is built from an assessment made at one moment and applied at another,
    so anything that moved in between must make the apply fail rather than
    silently sever a binding nobody assessed.

    Confirmed bindings are absent by construction. Proving a binding is
    `record_pptx`'s job — it writes the assessment alongside the receipt — and a
    sever plan that also carried proofs would be two decisions in one file.

    Returns `(mutations, unseverable)`. A row whose binding cannot be turned
    into a mutation — a malformed catalog entry, a path no stored row carries —
    is reported rather than skipped: a plan that quietly drops what it cannot
    handle reads as complete while leaving a binding in place.
    """
    talks = talks_by_filename(database)
    resolved = resolved_talk_filenames(talks)
    catalog = list(database.get("pptx_catalog") or [])
    mutations: list[dict[str, Any]] = []
    # Several unproven rows can name ONE talk — the live catalog has exactly
    # that, two UberConf 2024 decks bound to the same delivery. The talk's
    # `pptx_path` is cleared by whichever sever reaches it first, so every later
    # sever for that talk must expect it already gone. Snapshotting the stored
    # value for all of them makes the second mutation fail a precondition the
    # first one made false, and the whole plan aborts.
    cleared_talks: set[str] = set()
    unseverable: list[dict[str, Any]] = []
    for row in rows:
        if row.get("disposition") not in SEVERABLE_DISPOSITIONS:
            continue
        record = _catalog_record(catalog, row)
        stored_talk = row.get("stored_talk_filename")
        refusal = (
            "no catalog row at this index"
            if record is None
            else _writer_refusal(record, stored_talk, talks)
        )
        if record is None or refusal is not None:
            unseverable.append(
                {
                    "index": row.get("index"),
                    "pptx_path": (
                        record.get("pptx_path") if isinstance(record, Mapping) else None
                    ),
                    "stored_talk_filename": stored_talk,
                    "disposition": row.get("disposition"),
                    "reason": refusal,
                }
            )
            continue
        pptx_path = record["pptx_path"]
        assert isinstance(stored_talk, str)  # guaranteed by _writer_refusal
        talk = talks.get(stored_talk)
        if stored_talk in cleared_talks:
            expect_talk_pptx_path: Any = MISSING_MARKER
        elif isinstance(talk, Mapping) and "pptx_path" in talk:
            expect_talk_pptx_path = talk["pptx_path"]
        else:
            # A talk that never carried the field expects the missing marker,
            # which is a different precondition from expecting null.
            expect_talk_pptx_path = MISSING_MARKER
        # Only the sever whose deck the talk actually names will clear the talk
        # side, so only that one makes the field missing for the severs after
        # it. A talk pointing at some other deck keeps pointing there.
        siblings = _sibling_pointers(
            talks, resolved, stored_talk, pptx_path, cleared_talks
        )
        if expect_talk_pptx_path == pptx_path:
            cleared_talks.add(stored_talk)
        cleared_talks.update(item["talk_filename"] for item in siblings)
        mutations.append(_sever_mutation(record, expect_talk_pptx_path, siblings))
    return mutations, unseverable


def _record_proof_mutation(
    record: Mapping[str, Any],
    talk: Mapping[str, Any],
    proof: Mapping[str, Any],
    resolved: Mapping[str, str],
) -> dict[str, Any]:
    previous_talk = record.get("talk_filename")
    evidence = record.get("visual_evidence")
    keep_receipt = (
        isinstance(previous_talk, str)
        and resolved.get(previous_talk) == talk["filename"]
        and isinstance(evidence, Mapping)
        and evidence.get("source_fingerprint") == proof["source_identity"]
    )
    if keep_receipt:
        try:
            validate_pptx_visual_fields(record, "record")
        except TrackingDatabaseError:
            keep_receipt = False
    return {
        "kind": "record_pptx",
        "expect": dict(record),
        "expect_talk_pptx_path": talk.get("pptx_path", MISSING_MARKER),
        "record": {
            "schema_version": PPTX_CATALOG_RECORD_SCHEMA_VERSION,
            "pptx_path": record["pptx_path"],
            "talk_filename": talk["filename"],
            "matched": True,
            "slide_count": record.get("slide_count"),
            "visual_extracted": record["visual_extracted"] if keep_receipt else False,
            "visual_evidence": evidence if keep_receipt else None,
            "identity_assessment": dict(proof),
        },
    }


def proof_mutations(
    database: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    findings: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build the owner plan that stores the proof behind every confirmed binding.

    A confirmed binding is not yet a proven one. Preflight blocks a row that
    names a talk without an assessment, so the 30 rows this sweep confirms stay
    blocking until the assessment they earned is actually written down.

    Separate from the sever plan on purpose: keeping a binding and breaking one
    are different owner decisions, and a single file carrying both invites
    applying half of what was reviewed.

    The proof preserves the visual receipt and its mirror flag when they pass
    writer validation and the resolved delivery and source fingerprint match.
    Other rows get null visual evidence.
    """
    talks = talks_by_filename(database)
    resolved = resolved_talk_filenames(talks)
    catalog = list(database.get("pptx_catalog") or [])
    confirmed = [row for row in rows if row.get("disposition") == DISPOSITION_CONFIRMED]
    # Stored bindings and every group record's pointer claim a delivery until
    # they are removed.
    claims = delivery_deck_claims(catalog, talks, resolved)
    mutations: list[dict[str, Any]] = []
    for row in confirmed:
        record = _catalog_record(catalog, row)
        assessment = row.get("assessment")
        talk_filename = row.get("stored_talk_filename")
        if (
            record is None
            or not isinstance(assessment, Mapping)
            or not isinstance(talk_filename, str)
        ):
            continue
        # The same writer preconditions the sever plan checks. A proof the owner
        # writer would refuse is not a proof, and `record_pptx` reads both.
        if _writer_refusal(record, talk_filename, talks) is not None:
            continue
        if foreign_deck_claims(claims, resolved[talk_filename], record["pptx_path"]):
            if findings is not None:
                findings.append(
                    {
                        "index": row["index"],
                        "plan": "proof_plan",
                        "reason_code": "competing_delivery_claims",
                    }
                )
            continue
        mutations.append(
            _record_proof_mutation(
                record, talks[talk_filename], stored_proof(assessment), resolved
            )
        )
    return mutations


def move_mutations(
    database: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    findings: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], set[int]]:
    """Move a duplicate's binding only when fresh proof names its available target."""
    talks = talks_by_filename(database)
    resolved = resolved_talk_filenames(talks)
    catalog = list(database.get("pptx_catalog") or [])
    claims = delivery_deck_claims(catalog, talks, resolved)
    mutations: list[dict[str, Any]] = []
    moved: set[int] = set()
    for row in rows:
        if row.get("disposition") != DISPOSITION_CONTRADICTED:
            continue
        source = row.get("stored_talk_filename")
        target = row.get("selected_talk_filename")
        if (
            not isinstance(source, str)
            or not isinstance(target, str)
            or resolved.get(source) != target
        ):
            continue
        record = _catalog_record(catalog, row)
        assessment = row.get("assessment")
        if record is None or not isinstance(assessment, Mapping):
            continue
        if _writer_refusal(record, source, talks) or _writer_refusal(
            record, target, talks
        ):
            continue
        pptx_path = record["pptx_path"]
        if foreign_deck_claims(claims, target, pptx_path):
            if findings is not None:
                findings.append(
                    {
                        "index": row["index"],
                        "plan": "move_plan",
                        "reason_code": "delivery_points_to_another_deck",
                    }
                )
            continue
        slide_count = record.get("slide_count")
        proof = stored_proof(assessment)
        if (
            type(slide_count) is not int
            or slide_count < 0
            or binding_refusal(
                proof,
                pptx_path=pptx_path,
                talk_filename=target,
                observed_source_identity=None,
                resolve_evidence_talk=resolved.get,
            )
        ):
            continue
        # record_pptx must expect the exact catalog row produced by the sever.
        # The sever also clears the source pointer when it names this deck.
        severed = {**record, "talk_filename": None, "matched": False}
        if "identity_assessment" in severed:
            severed["identity_assessment"] = None
        # The target is rewritten by the proof below, so only the other group
        # records naming this deck are stale after the move.
        siblings = [
            item
            for item in _sibling_pointers(talks, resolved, source, pptx_path, set())
            if item["talk_filename"] != target
        ]
        mutations.extend(
            [
                _sever_mutation(
                    record,
                    talks[source].get("pptx_path", MISSING_MARKER),
                    siblings,
                ),
                _record_proof_mutation(record, talks[target], proof, resolved)
                | {"expect": severed},
            ]
        )
        moved.add(row["index"])
    return mutations, moved


def execute(
    value: str | Path,
    *,
    dispositions: Sequence[str] = (),
    emit_mutations: bool = False,
) -> dict[str, Any]:
    vault_root, database_path = resolve_input(value)
    snapshot = snapshot_tracking_database(database_path)
    database = decode_json_object(snapshot)
    try:
        assessment = assess_tracking_database(database)
    except TrackingDatabaseError as exc:
        # Reason codes are a closed vocabulary; the exception prose is not.
        raise TrackingDatabaseIOError(
            "tracking database owner assessment failed",
            reason_code="owner_assessment_failed",
        ) from exc
    if not assessment.usable:
        raise TrackingDatabaseIOError(
            "tracking database has no usable legacy/current owner state",
            reason_code="owner_state_unusable",
        )
    rows = sweep_catalog(
        database,
        pptx_source_dir=resolve_pptx_source_dir(database, vault_root=vault_root),
    )
    counts = {name: 0 for name in DISPOSITIONS}
    for row in rows:
        counts[str(row["disposition"])] += 1
    reported = frozenset(dispositions)
    selected = (
        rows
        if not reported
        else [row for row in rows if row["disposition"] in reported]
    )
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "identity_schema_version": PPTX_TALK_IDENTITY_SCHEMA_VERSION,
        "deck_facts_schema_version": DECK_FACTS_SCHEMA_VERSION,
        "ok": True,
        "database_path": str(snapshot.path),
        "sha256": snapshot.sha256,
        "catalog_row_count": len(rows),
        "disposition_counts": counts,
        # The headline: bindings a reparse would carry forward unproven.
        "unresolved_binding_count": sum(
            count for name, count in counts.items() if name not in RESOLVED_DISPOSITIONS
        ),
        "rows": selected,
    }
    if emit_mutations:
        # Built from every row, never from the filtered view: a plan that
        # inherited `--dispositions` would silently sever only what the operator
        # happened to be reading.
        findings: list[dict[str, Any]] = []
        moves, moved = move_mutations(database, rows, findings=findings)
        severs, unseverable = sever_mutations(
            database, [row for row in rows if row["index"] not in moved]
        )
        # The plan envelopes stay exactly what `mutate-tracking-database.py`'s
        # `load_plan` accepts — `{schema_version, mutations}`, closed — so a
        # plan can be lifted out of this report and applied as-is. Anything
        # else the operator needs to know sits BESIDE them, not inside.
        report["mutation_plan"] = {
            "schema_version": MUTATION_PLAN_SCHEMA_VERSION,
            "mutations": severs,
        }
        # Never empty-by-omission: a row no plan can address is named here so a
        # complete-looking plan cannot hide a binding it left in place.
        report["unseverable"] = unseverable
        report["proof_plan"] = {
            "schema_version": MUTATION_PLAN_SCHEMA_VERSION,
            "mutations": proof_mutations(database, rows, findings=findings),
        }
        report["move_plan"] = {
            "schema_version": MUTATION_PLAN_SCHEMA_VERSION,
            "mutations": moves,
        }
        report["mutation_findings"] = findings
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("vault", type=Path)
    parser.add_argument(
        "--emit-mutations",
        action="store_true",
        help=(
            "add sever, proof, and duplicate binding move plans for the whole catalog"
        ),
    )
    parser.add_argument(
        "--dispositions",
        nargs="+",
        choices=DISPOSITIONS,
        default=(),
        help="report only rows with these dispositions; counts stay whole-catalog",
    )
    args = parser.parse_args(argv)
    try:
        report = execute(
            args.vault,
            dispositions=args.dispositions,
            emit_mutations=args.emit_mutations,
        )
    except TrackingDatabaseIOError as exc:
        # Never echo the exception: decoder messages carry the host database
        # path and the rejected key or value verbatim. Route the typed reason
        # code through the shared closed vocabulary instead.
        code, message = DATABASE_READ_DIAGNOSTICS.get(
            exc.reason_code, DATABASE_READ_FALLBACK
        )
        print(
            json.dumps(
                {
                    "schema_version": REPORT_SCHEMA_VERSION,
                    "ok": False,
                    "code": code,
                    "error": message,
                }
            )
        )
        print(f"pptx talk-identity sweep failed: {message}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
