"""Assess decks against a vault's talks, for the owner scripts that do it.

Shared by `sweep-pptx-talk-identity.py`, which assesses rows already in the catalog,
and `catalog-pptx-deck.py`, which assesses decks about to join it or whose receipt it
refreshes. Both have to read the database, the source root and the candidate set the
same way, or a deck could be proven by one and contradicted by the other.
"""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from pptx_talk_identity import (
    SIGNAL_UNKNOWN,
    TalkIdentityAssessment,
    normalized_talk_title,
    speaker_name_pattern,
    talk_year,
)
from source_identity_matching import event_alias
from tracking_database_io import TrackingDatabaseIOError

DATABASE_BASENAME = "tracking-database.json"


def resolve_input(value: str | Path) -> tuple[Path, Path]:
    """Bind a vault root to its canonical database, as preflight does."""
    path = Path(value).expanduser().absolute()
    if path.name.lower() == DATABASE_BASENAME:
        return path.parent, path
    return path, path / DATABASE_BASENAME


def resolve_pptx_source_dir(
    database: Mapping[str, Any],
    *,
    vault_root: Path,
) -> object:
    """Resolve where catalog decks live, falling back to the vault root.

    `config.pptx_source_dir` is optional, and `schemas-db.md` documents that a
    null or absent value falls back to the vault root. Passing the absent value
    straight through would report every deck in such a vault unreadable —
    a configuration default read as universal damage, and one that would put
    every binding into `binding_unproven` on evidence nobody looked for.
    """
    config = database.get("config")
    configured = config.get("pptx_source_dir") if isinstance(config, Mapping) else None
    if isinstance(configured, str) and configured.strip():
        return configured
    return vault_root


def talks_by_filename(database: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    talks = database.get("talks")
    if not isinstance(talks, list):
        return {}
    by_filename: dict[str, dict[str, Any]] = {}
    for talk in talks:
        if not isinstance(talk, Mapping):
            continue
        filename = talk.get("filename")
        if isinstance(filename, str) and filename and filename not in by_filename:
            by_filename[filename] = dict(talk)
    return by_filename


def resolved_talk_filenames(talks: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """Resolve every talk to its delivery record, following explicit duplicate links."""
    resolved: dict[str, str] = {}
    for filename in talks:
        if resolve_talk_filename(talks, filename, resolved) is None:
            raise TrackingDatabaseIOError(
                "PPTX identity requires an existing, acyclic duplicate target",
                reason_code="pptx_duplicate_target_invalid",
            )
    return resolved


def duplicate_relation(talk: Mapping[str, Any]) -> Mapping[str, Any] | None:
    relation = talk.get("source_relation")
    if isinstance(relation, Mapping) and relation.get("type") == "duplicate":
        return relation
    return None


def resolve_talk_filename(
    talks: Mapping[str, Mapping[str, Any]],
    filename: str,
    resolved: dict[str, str] | None = None,
) -> str | None:
    """Follow one duplicate chain and return None for missing records or cycles."""
    if resolved is None:
        resolved = {}
    current = filename
    visited: set[str] = set()
    while current not in resolved:
        if current not in talks or current in visited:
            return None
        visited.add(current)
        relation = duplicate_relation(talks[current])
        if relation is None:
            resolved[current] = current
            break
        target = relation.get("target_filename")
        if not isinstance(target, str):
            return None
        current = target
    delivery = resolved[current]
    resolved.update(dict.fromkeys(visited, delivery))
    return delivery


def candidate_talks(database: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Use the whole vault, including duplicate records and their venue metadata."""
    return list(talks_by_filename(database).values())


def delivery_deck_claims(
    catalog: Sequence[Any],
    talks: Mapping[str, Mapping[str, Any]],
    resolved: Mapping[str, str],
) -> dict[str, list[Any]]:
    """Every deck claiming each resolved delivery.

    A claim is a catalog binding resolving to the delivery (it claims that
    row's own deck) or a `pptx_path` on any record of the delivery's duplicate
    group. Both owners ask this one question, so they cannot disagree.
    """
    claims: dict[str, list[Any]] = defaultdict(list)
    for record in catalog:
        if isinstance(record, Mapping) and isinstance(
            name := record.get("talk_filename"), str
        ):
            claims[resolved.get(name, name)].append(record.get("pptx_path"))
    for filename, talk in talks.items():
        if pointer := talk.get("pptx_path"):
            claims[resolved[filename]].append(pointer)
    return claims


def foreign_deck_claims(
    claims: Mapping[str, Sequence[Any]], delivery: str, pptx_path: Any
) -> bool:
    """True when anything claiming the delivery names a deck other than this one."""
    return any(claim != pptx_path for claim in claims.get(delivery, ()))


def configured_speaker_name(database: Mapping[str, Any]) -> object:
    """The name as it appears on slides, or None when the vault records none."""
    config = database.get("config")
    return config.get("speaker_name") if isinstance(config, Mapping) else None


def pptx_identity_inputs_fingerprint(database: Mapping[str, Any]) -> str:
    """Fingerprint the vault inputs to candidate resolution and identity signals."""
    candidates = talks_by_filename(database)
    resolved: dict[str, str] = {}
    speaker = speaker_name_pattern(configured_speaker_name(database))
    talks = []
    # Keep candidate order because tied duplicate evidence uses the first record.
    for filename, talk in candidates.items():
        # A broken chain has no delivery. Leave its validation to the owner.
        delivery = resolve_talk_filename(candidates, filename, resolved)
        talks.append(
            (
                filename,
                normalized_talk_title(talk.get("title"), speaker),
                event_alias(talk.get("conference")),
                talk_year(talk),
                delivery,
            )
        )
    inputs = (speaker.pattern if speaker is not None else None, talks)
    encoded = json.dumps(inputs, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def material_assessment(assessment: TalkIdentityAssessment) -> dict[str, Any]:
    """Serialize the assessment with only its material candidates.

    All records are assessed and each resolved delivery contributes one row.
    A delivery sharing no signal with the deck contributes only `unknown` verdicts.

    A candidate is material when any signal reads something. That keeps
    everything a reader needs to re-derive the verdict: the selected candidate
    is material because it agrees, and so is every rival that could have
    contested it, since contesting requires agreement.
    """
    serialized = assessment.as_json()
    candidates = serialized.get("candidates")
    if not isinstance(candidates, list):
        return serialized
    material = [
        candidate
        for candidate in candidates
        if isinstance(candidate, Mapping)
        and any(
            verdict != SIGNAL_UNKNOWN
            for verdict in (candidate.get("signals") or {}).values()
        )
    ]
    serialized["candidates"] = material
    serialized["candidates_assessed"] = len(candidates)
    evidence_sources = {
        candidate.talk_filename: candidate.evidence_talk_filename
        for candidate in assessment.candidates
        if candidate.evidence_talk_filename is not None
    }
    if evidence_sources:
        serialized["evidence_talk_filenames"] = evidence_sources
    return serialized


def stored_proof(assessment: Mapping[str, Any]) -> dict[str, Any]:
    """The assessment as `record_pptx` stores it.

    The owner gate validates a closed key set. Report-only reading aids stay
    with the report.
    """
    proof = dict(assessment)
    proof.pop("candidates_assessed", None)
    proof.pop("evidence_talk_filenames", None)
    return proof
