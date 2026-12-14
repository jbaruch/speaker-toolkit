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
  catalog-only deck is visible. Only an owner attestation proposes a binding.

The sweep is read-only. It reports evidence for owner review and can emit
plans to sever, confirm, or move a binding through the database writer.

Signals observed: the latest owner decision, the path's venue and delivery year, the deck's document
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
from collections import defaultdict
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from pptx_catalog_assessment import (
    copy_owner_disagreement,
    ATTESTATION_CONFLICT,
    DeckKey,
    MISSING,
    active_attestations,
    attestation_conflicts,
    deck_claim_conflicts,
    linked_source,
    readable_deck_pointer,
    deck_locator_key,
    latest_attestations,
    relative_deck_path,
    refers_to,
    plan_binding_sever,
    unbound_pptx_record,
    candidate_talks,
    catalog_source_digests,
    matches_catalog_original,
    delivery_deck_claims,
    configured_speaker_name,
    foreign_deck_claims,
    material_assessment,
    attested_claims_sever_mutation,
    resolved_talk_filenames,
    resolve_input,
    resolve_pptx_source_dir,
    stored_proof,
    talks_by_filename,
)
from pptx_catalog_selection import observed_source_fingerprint
from pptx_deck_facts import (
    DECK_FACTS_SCHEMA_VERSION,
    read_deck_identity_facts,
)
from pptx_talk_identity import (
    REASON_OWNER,
    REASON_LAPSED,
    PPTX_TALK_IDENTITY_SCHEMA_VERSION,
    PPTX_COPY_IDENTITY_SCHEMA_VERSION,
    ROLE_COPY,
    VERDICT_MATCHED,
    VERDICT_REVIEW_REQUIRED,
    VERDICT_UNMATCHED,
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
    attestation_findings: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Assess every catalog row's stored binding, in stored order.

    Read fresh deck facts even when the stored assessment is invalidated or
    uses an earlier schema.
    A row that cannot be assessed is reported as `binding_unassessable` rather
    than dropped: a missing row would read as a binding with nothing wrong.
    """
    catalog = database.get("pptx_catalog")
    decisions = latest_attestations(database, pptx_source_dir)
    candidates = candidate_talks(database)
    resolved = resolved_talk_filenames({talk["filename"]: talk for talk in candidates})
    conflicts = attestation_conflicts(database, resolved.get, pptx_source_dir)
    if attestation_findings is not None:
        attestation_findings.extend(conflicts.values())
    conflict_paths = {
        deck_locator_key(path, pptx_source_dir)
        for finding in conflicts.values()
        for path in finding["pptx_paths"]
    }
    if not isinstance(catalog, list):
        return []
    originals = catalog_source_digests(
        catalog, pptx_source_dir, active_attestations(database)
    )
    bound_keys = {
        deck_locator_key(row.get("pptx_path"), pptx_source_dir)
        for row in catalog
        if isinstance(row, Mapping) and row.get("talk_filename") is not None
    }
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
        key = deck_locator_key(record.get("pptx_path"), pptx_source_dir)
        if key in conflict_paths:
            rows.append(
                {
                    "index": index,
                    "pptx_path": record["pptx_path"],
                    "stored_talk_filename": stored_talk,
                    "disposition": DISPOSITION_REVIEW_REQUIRED,
                    "verdict": VERDICT_REVIEW_REQUIRED,
                    "reason_codes": [ATTESTATION_CONFLICT],
                }
            )
            continue
        reading = read_deck_identity_facts(record.get("pptx_path"), pptx_source_dir)
        # The reading digests its own descriptor, so the generation and the
        # facts are the same bytes by construction. Fingerprinting the path
        # separately here would reintroduce the window it closes: two opens of
        # one path are not two views of one file, and an A->B->A replacement
        # defeats any before/after comparison built on them.
        observed_identity = reading.source_identity
        decision = decisions.get(key)
        disagreement = copy_owner_disagreement(record, decision)
        try:
            assessment = assess_pptx_talk_identity(
                reading.facts,
                candidates,
                attestation=decision,
                pptx_source_dir=pptx_source_dir,
                source_identity=observed_identity,
                speaker_name=speaker_name,
                resolved_filenames=resolved,
                identical_copy=disagreement is None
                and matches_catalog_original(
                    originals, observed_identity, key, bound=key in bound_keys
                ),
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
        disposition = _disposition(
            assessment.verdict, assessment.selected_talk_filename, stored_talk
        )
        if REASON_LAPSED in assessment.reason_codes:
            disposition = DISPOSITION_REVIEW_REQUIRED
            # A legacy absolute catalog key cannot supply a contained reading.
            # The reviewed relative locator can still prove that the owner
            # decision is current and the unsupported catalog row can be severed.
            if (
                observed_identity is None
                and decision is not None
                and decision["pptx_path"] != record["pptx_path"]
                and observed_source_fingerprint(decision["pptx_path"], pptx_source_dir)
                == decision["source_identity"]
            ):
                disposition = _disposition(VERDICT_UNMATCHED, None, stored_talk)
        if disagreement is not None:
            disposition = DISPOSITION_REVIEW_REQUIRED
        rows.append(
            {
                "index": index,
                "pptx_path": reading.pptx_path,
                "stored_talk_filename": stored_talk,
                "disposition": disposition,
                "verdict": assessment.verdict,
                "artifact_role": assessment.artifact_role,
                "selected_talk_filename": assessment.selected_talk_filename,
                "reason_codes": [
                    *assessment.reason_codes,
                    *([disagreement] if disagreement is not None else []),
                ],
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

    By INDEX, never by path. A historical reading may have collapsed
    whitespace, so its path might not match the catalog key, and the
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


def sever_mutations(
    database: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    pptx_source_dir: object = None,
    held_decks: frozenset[DeckKey] = frozenset(),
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
    decisions = latest_attestations(database, pptx_source_dir)
    conflicts = attestation_conflicts(database, resolved.get, pptx_source_dir)
    records = {}
    for record in catalog:
        if isinstance(record, Mapping):
            key = deck_locator_key(record.get("pptx_path"), pptx_source_dir)
            if key not in records or not records[key].get("talk_filename"):
                records[key] = record
    pointer_corrections, conflicting_bindings, _ = deck_claim_conflicts(
        database, decisions, pptx_source_dir
    )
    # Prefer the existing generation-checked owner sever, which also unbinds
    # no-talk rows. Other conflicts need only a pointer correction.
    corrections = {
        deck_locator_key(item["pptx_path"], pptx_source_dir): item
        for item in pointer_corrections
        if deck_locator_key(item["pptx_path"], pptx_source_dir) not in held_decks
    }
    conflict_paths = {
        p for conflict in conflicts.values() for p in conflict["pptx_paths"]
    }
    for key, decision in decisions.items():
        path = decision["pptx_path"]
        if key in held_decks or path in conflict_paths:
            continue
        mutation = attested_claims_sever_mutation(
            decision,
            records.get(key),
            talks,
            resolved,
            source=pptx_source_dir,
        )
        if (
            mutation is None
            or observed_source_fingerprint(path, pptx_source_dir)
            != decision["source_identity"]
        ):
            continue
        correction = corrections.get(key)
        if correction and correction["expect_pointers"] != mutation["expect_pointers"]:
            continue
        corrections.pop(key, None)
        mutations.append(mutation)
    # Check pointer corrections against the original bindings before an
    # owner no-talk sever removes a binding used by the duplicate-group check.
    corrections_ready = [
        item
        for item in corrections.values()
        if item["expect_attestation"] == MISSING
        or observed_source_fingerprint(
            item["expect_attestation"]["pptx_path"], pptx_source_dir
        )
        == item["expect_attestation"]["source_identity"]
    ]
    mutations[:0] = corrections_ready
    for mutation in mutations:
        cleared_talks.update(mutation["expect_pointers"])

    for row in rows:
        if (
            row.get("disposition") not in SEVERABLE_DISPOSITIONS
            and row["index"] not in conflicting_bindings
        ):
            continue
        if ATTESTATION_CONFLICT in row.get("reason_codes", []) or (
            REASON_OWNER in row.get("reason_codes", [])
            and row.get("selected_talk_filename") is None
        ):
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
        mutations.append(
            plan_binding_sever(
                record, talks, resolved, cleared_talks, pptx_source_dir=pptx_source_dir
            )
        )

    return mutations, unseverable


def _record_proof_mutation(
    record: Mapping[str, Any],
    talk: Mapping[str, Any],
    proof: Mapping[str, Any],
    resolved: Mapping[str, str],
    *,
    before_move: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    previous_talk = (before_move if before_move is not None else record).get(
        "talk_filename"
    )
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
    pptx_source_dir: object = None,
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
    decisions = latest_attestations(database, pptx_source_dir)
    claims = delivery_deck_claims(
        catalog,
        talks,
        resolved,
        active_attestations(database),
        source=pptx_source_dir,
        copy_keys={
            deck_locator_key(row["pptx_path"], pptx_source_dir)
            for row in rows
            if row.get("artifact_role") == ROLE_COPY
        },
    )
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
        if foreign_deck_claims(
            claims, resolved[talk_filename], record["pptx_path"], source=pptx_source_dir
        ):
            if findings is not None:
                findings.append(
                    {
                        "index": row["index"],
                        "plan": "proof_plan",
                        "reason_code": "competing_delivery_claims",
                    }
                )
            continue
        if REASON_OWNER in row.get("reason_codes", []):
            sever = attested_claims_sever_mutation(
                decisions[deck_locator_key(record["pptx_path"], pptx_source_dir)],
                record,
                talks,
                resolved,
                source=pptx_source_dir,
            )
            if sever is not None:
                mutations.append(sever)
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
    pptx_source_dir: object = None,
) -> tuple[list[dict[str, Any]], set[int]]:
    """Move proven duplicate bindings or enact a reviewed owner selection."""
    talks = talks_by_filename(database)
    resolved = resolved_talk_filenames(talks)
    catalog = list(database.get("pptx_catalog") or [])
    decisions = latest_attestations(database, pptx_source_dir)
    claims = delivery_deck_claims(
        catalog,
        talks,
        resolved,
        active_attestations(database),
        source=pptx_source_dir,
        copy_keys={
            deck_locator_key(row["pptx_path"], pptx_source_dir)
            for row in rows
            if row.get("artifact_role") == ROLE_COPY
        },
    )
    mutations: list[dict[str, Any]] = []
    moved: set[int] = set()
    cleared: set[str] = set()
    bound: dict[str, list[str]] = defaultdict(list)
    # An absolute row cannot provide facts. A proven relative alias can take
    # over its binding in the same move plan.
    legacy_bindings: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for index, record in enumerate(catalog):
        if not (talk := record.get("talk_filename")):
            continue
        path = record["pptx_path"]
        if relative_deck_path(path, pptx_source_dir) == path:
            bound[talk].append(path)
        else:
            legacy_bindings[talk].append((index, path))
    for row in rows:
        owner = REASON_OWNER in row.get("reason_codes", [])
        if row.get("disposition") != DISPOSITION_CONTRADICTED and not (
            owner and row.get("disposition") == DISPOSITION_UNBOUND
        ):
            continue
        source = row.get("stored_talk_filename")
        target = row.get("selected_talk_filename")
        if not isinstance(target, str) or (
            not owner
            and (not isinstance(source, str) or resolved.get(source) != target)
        ):
            continue
        record = _catalog_record(catalog, row)
        assessment = row.get("assessment")
        if record is None or not isinstance(assessment, Mapping):
            continue
        if (
            source is not None and _writer_refusal(record, source, talks)
        ) or _writer_refusal(record, target, talks):
            continue
        pptx_path = record["pptx_path"]
        if owner and any(
            refers_to(path, pptx_path, pptx_source_dir) for path in bound[target]
        ):
            continue
        if foreign_deck_claims(claims, target, pptx_path, source=pptx_source_dir):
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
                attestation=decisions.get(deck_locator_key(pptx_path, pptx_source_dir)),
                pptx_source_dir=pptx_source_dir,
                observed_source_identity=None,
                resolve_evidence_talk=resolved.get,
            )
        ):
            continue
        if owner:
            for index, path in legacy_bindings[target]:
                if not refers_to(path, pptx_path, pptx_source_dir):
                    continue
                mutations.append(
                    plan_binding_sever(
                        catalog[index],
                        talks,
                        resolved,
                        cleared,
                        pptx_source_dir=pptx_source_dir,
                        target=target,
                    )
                )
                moved.add(index)
        before_move = record
        if source is not None:
            mutations.append(
                plan_binding_sever(
                    record,
                    talks,
                    resolved,
                    cleared,
                    pptx_source_dir=pptx_source_dir,
                    target=target,
                )
            )
            record = unbound_pptx_record(record)
        if owner:
            sever = attested_claims_sever_mutation(
                decisions[deck_locator_key(pptx_path, pptx_source_dir)],
                record,
                talks,
                resolved,
                cleared,
                source=pptx_source_dir,
            )
            if sever is not None:
                mutations.append(sever)
                cleared.update(sever["expect_pointers"])
        target_talk = talks[target]
        if target in cleared:
            target_talk = {
                key: value for key, value in target_talk.items() if key != "pptx_path"
            }
        mutations.append(
            _record_proof_mutation(
                record, target_talk, proof, resolved, before_move=before_move
            )
        )
        moved.add(row["index"])
        bound[target].append(pptx_path)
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
    source = resolve_pptx_source_dir(database, vault_root=vault_root)
    attestation_findings: list[dict[str, Any]] = []
    rows = sweep_catalog(
        database, pptx_source_dir=source, attestation_findings=attestation_findings
    )
    pointer_corrections, conflicting_bindings, reviews = deck_claim_conflicts(
        database, latest_attestations(database, source), source
    )
    pointer_conflicts = [
        {"talk_filename": name, "pptx_path": item["pptx_path"]}
        for item in pointer_corrections
        for name in item["expect_pointers"]
    ]
    pointer_conflicts.extend(
        {**review, "talk_filename": name}
        for review in reviews
        for name in review["talk_filenames"]
    )
    catalog_keys = {deck_locator_key(row["pptx_path"], source) for row in rows}
    uncataloged_conflicts = {
        deck_locator_key(path, source)
        for finding in attestation_findings
        for path in finding["pptx_paths"]
    } - catalog_keys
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
        "identity_schema_version": (
            PPTX_COPY_IDENTITY_SCHEMA_VERSION
            if any(row.get("artifact_role") == ROLE_COPY for row in rows)
            else PPTX_TALK_IDENTITY_SCHEMA_VERSION
        ),
        "deck_facts_schema_version": DECK_FACTS_SCHEMA_VERSION,
        "ok": True,
        "database_path": str(snapshot.path),
        "sha256": snapshot.sha256,
        "catalog_row_count": len(rows),
        "disposition_counts": counts,
        # The headline: bindings a reparse would carry forward unproven.
        **({"pointer_conflicts": pointer_conflicts} if pointer_conflicts else {}),
        **(
            {"conflicting_binding_indices": sorted(conflicting_bindings)}
            if conflicting_bindings
            else {}
        ),
        "unresolved_binding_count": len(pointer_conflicts)
        + len(uncataloged_conflicts)
        + sum(
            row["index"] in conflicting_bindings
            or row["disposition"] not in RESOLVED_DISPOSITIONS
            for row in rows
        ),
        "rows": selected,
        **(
            {"attestation_findings": attestation_findings}
            if attestation_findings
            else {}
        ),
    }
    if emit_mutations:
        # Built from every row, never from the filtered view: a plan that
        # inherited `--dispositions` would silently sever only what the operator
        # happened to be reading.
        findings: list[dict[str, Any]] = []
        # Hold the whole transition, including any sever that would precede it.
        talks = talks_by_filename(database)
        actionable = []
        held_decks: set[DeckKey] = set()
        for row in rows:
            target = row.get("selected_talk_filename")
            if (
                (REASON_OWNER in row.get("reason_codes", []) or linked_source(source))
                and target in talks
                and readable_deck_pointer(
                    row["pptx_path"], talks[target].get("pptx_path"), source, vault_root
                )
                is None
            ):
                held_decks.add(deck_locator_key(row["pptx_path"], source))
                findings.append(
                    {
                        "index": row["index"],
                        "plan": "proof_plan"
                        if row["disposition"] == DISPOSITION_CONFIRMED
                        else "move_plan",
                        "reason_code": "unreadable_pptx_pointer",
                    }
                )
                continue
            actionable.append(row)
        moves, moved = move_mutations(
            database, actionable, findings=findings, pptx_source_dir=source
        )
        severs, unseverable = sever_mutations(
            database,
            [row for row in actionable if row["index"] not in moved],
            pptx_source_dir=source,
            held_decks=frozenset(held_decks),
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
            "mutations": proof_mutations(
                database, actionable, findings=findings, pptx_source_dir=source
            ),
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
