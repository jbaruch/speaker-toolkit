"""Assess decks against a vault's talks, for the owner scripts that do it.

Shared by `sweep-pptx-talk-identity.py`, which assesses rows already in the catalog,
and `catalog-pptx-deck.py`, which assesses decks about to join it or whose receipt it
refreshes. Both have to read the database, the source root and the candidate set the
same way, or a deck could be proven by one and contradicted by the other.
"""

from __future__ import annotations

import os
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from typing import AbstractSet, Any, Callable, Collection, Iterable, Mapping, Sequence

from pptx_talk_identity import (
    SIGNAL_UNKNOWN,
    ROLE_COPY,
    ROLE_DELIVERY,
    TalkIdentityAssessment,
    normalized_talk_title,
    speaker_name_pattern,
    talk_year,
)
from source_identity_matching import event_alias
from artifact_locator import (
    ArtifactLocatorError,
    classify_artifact_locator,
    materialize_artifact_locator,
    materialize_native_root,
)
from pptx_evidence import (
    PptxEvidenceError,
    deck_locator_key,
    refers_to,
    validate_pptx_pointer_root,
)
from pattern_evidence import PatternEvidenceError, resolve_pptx_pointer
from pptx_catalog_selection import observed_source_fingerprint
from tracking_database import replaced_attestation_indices
from tracking_database_io import TrackingDatabaseIOError

DATABASE_BASENAME = "tracking-database.json"
DeckKey = tuple[int, int] | str | None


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


def source_sha256(fingerprint: object) -> str | None:
    if not isinstance(fingerprint, Mapping) or fingerprint.get("algorithm") != "sha256":
        return None
    digest = fingerprint.get("digest")
    if (
        isinstance(digest, str)
        and len(digest) == 64
        and all(char in "0123456789abcdef" for char in digest)
    ):
        return digest
    return None


def catalog_source_digests(
    catalog: Sequence[Any],
    source: object,
    attestations: Sequence[Mapping[str, Any]] = (),
) -> dict[str, set[DeckKey]]:
    """Index stored fingerprints of bound deliveries, including placeholders."""
    non_delivery = {
        deck_locator_key(decision["pptx_path"], source)
        for decision in attestations
        if decision["role"] != ROLE_DELIVERY
    }
    digests: dict[str, set[DeckKey]] = defaultdict(set)
    for row in catalog:
        if (
            not isinstance(row, Mapping)
            or row.get("talk_filename") is None
            or row.get("artifact_role", ROLE_DELIVERY) != ROLE_DELIVERY
        ):
            continue
        path = row.get("pptx_path")
        if not isinstance(path, str) or not path:
            continue
        key = deck_locator_key(path, source)
        if key in non_delivery:
            continue
        evidence = row.get("visual_evidence")
        proof = row.get("identity_assessment")
        if (
            isinstance(proof, Mapping)
            and proof.get("artifact_role", ROLE_DELIVERY) != ROLE_DELIVERY
        ):
            continue
        digest = None
        if isinstance(evidence, Mapping):
            digest = source_sha256(evidence.get("source_fingerprint"))
        if digest is None and isinstance(proof, Mapping):
            digest = source_sha256(proof.get("source_identity"))
        if digest is not None:
            digests[digest].add(key)
    return digests


def matches_catalog_original(
    originals: Mapping[str, set[DeckKey]],
    fingerprint: object,
    key: DeckKey,
    *,
    bound: bool,
) -> bool:
    """Match an unbound deck against a distinct original by stored digest."""
    digest = source_sha256(fingerprint)
    return (
        not bound and digest is not None and bool(originals.get(digest, set()) - {key})
    )


REASON_COPY_OWNER_CONFLICT = "pptx_copy_conflicts_with_owner_delivery"


def copy_owner_disagreement(
    record: Mapping[str, Any], decision: Mapping[str, Any] | None
) -> str | None:
    if record.get("artifact_role") != ROLE_COPY or decision is None:
        return None
    if decision["role"] == ROLE_DELIVERY:
        return REASON_COPY_OWNER_CONFLICT
    if decision["role"] != ROLE_COPY:
        return "pptx_copy_conflicts_with_owner_role"
    return None


def delivery_deck_claims(
    catalog: Sequence[Any],
    talks: Mapping[str, Mapping[str, Any]],
    resolved: Mapping[str, str],
    attestations: Sequence[Mapping[str, Any]] = (),
    *,
    source: object,
    copy_keys: Collection[DeckKey] = (),
) -> dict[str, list[DeckKey]]:
    """Every deck claiming each resolved delivery.

    A claim is a catalog binding resolving to the delivery (it claims that
    row's own deck), a `pptx_path` on a record of the delivery's duplicate
    group, or an active owner selection when guarding automatic bindings.
    """
    excluded = set(copy_keys)
    excluded.update(
        deck_locator_key(record.get("pptx_path"), source)
        for record in (*catalog, *attestations)
        if isinstance(record, Mapping)
        and ROLE_COPY in (record.get("artifact_role"), record.get("role"))
    )
    excluded.difference_update(
        deck_locator_key(decision["pptx_path"], source)
        for decision in attestations
        if decision["role"] == ROLE_DELIVERY
    )
    claims: dict[str, list[DeckKey]] = defaultdict(list)
    for record in catalog:
        if isinstance(record, Mapping) and isinstance(
            name := record.get("talk_filename"), str
        ):
            key = deck_locator_key(record.get("pptx_path"), source)
            if key not in excluded:
                claims[resolved.get(name, name)].append(key)
    for filename, talk in talks.items():
        if pointer := talk.get("pptx_path"):
            key = deck_locator_key(pointer, source)
            if key not in excluded:
                claims[resolved[filename]].append(key)
    for decision in attestations:
        if (name := decision["talk_filename"]) is not None:
            key = deck_locator_key(decision["pptx_path"], source)
            if key not in excluded:
                claims[resolved.get(name, name)].append(key)
    return claims


def foreign_deck_claims(
    claims: Mapping[str, Sequence[Any]],
    delivery: str,
    pptx_path: Any,
    *,
    source: object,
) -> bool:
    """True when anything claiming the delivery names a deck other than this one."""
    key = deck_locator_key(pptx_path, source)
    return any(claim != key for claim in claims.get(delivery, ()))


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


def sibling_pointers(
    talks: Mapping[str, Mapping[str, Any]],
    resolved: Mapping[str, str],
    stored_talk: str,
    pptx_path: Any,
    cleared: set[str],
    *,
    source: object,
) -> list[dict[str, Any]]:
    """Exact expectations for every OTHER group record naming this deck.

    `cleared` carries records an earlier mutation in the same plan already
    emptied, so a later one expects them gone instead of failing the apply.
    """
    siblings: list[dict[str, Any]] = []
    for filename, talk in talks.items():
        pointer = talk.get("pptx_path")
        if (
            filename == stored_talk
            or resolved[filename] != resolved[stored_talk]
            or not refers_to(pointer, pptx_path, source)
            or filename in cleared
        ):
            continue
        siblings.append({"talk_filename": filename, "expect_pptx_path": pointer})
    return siblings


def sever_mutation(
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


MISSING = {"$missing": True}
ATTESTATION_CONFLICT = "pptx_attestation_conflict"
RETIREMENT_SOURCE_REQUIRED = (
    "--retire requires a missing deck or a competing decision with unchanged bytes, "
    "and an available, readable PPTX source root"
)


def _active_attestation_indices(database: Mapping[str, Any]) -> dict[str, int]:
    """Apply ledger events in append order, using only their recorded endpoints."""
    ledger = database.get("pptx_attestations", [])
    active: dict[str, int] = {}
    for index, record in enumerate(ledger):
        path = record["pptx_path"]
        if record["kind"] == "retirement":
            active.pop(path, None)
            continue
        for replaces in replaced_attestation_indices(record["replaces"]):
            displaced = ledger[replaces]["pptx_path"]
            if active.get(displaced) == replaces:
                del active[displaced]
        active[path] = index
    return active


def active_attestations(database: Mapping[str, Any]) -> list[dict[str, Any]]:
    ledger = database.get("pptx_attestations", [])
    return [
        ledger[index]
        for index in sorted(_active_attestation_indices(database).values())
    ]


def latest_attestations(
    database: Mapping[str, Any], source: object
) -> dict[DeckKey, dict[str, Any]]:
    return {
        deck_locator_key(decision["pptx_path"], source): decision
        for decision in active_attestations(database)
    }


def linked_source(source: object) -> bool:
    try:
        return materialize_native_root(source).is_symlink()
    except (ArtifactLocatorError, OSError):
        return False


def readable_deck_pointer(
    path: str, existing: object, source: object, vault_root: Path
) -> str | None:
    """Prefer the talk's literal, then the catalog path, then the real source root."""
    candidates = []
    if isinstance(existing, str) and refers_to(existing, path, source):
        candidates.append(existing)
    candidates.append(path)
    try:
        root = materialize_native_root(source)
        # Resolve only the configured root. Descendants must still pass admission.
        relative = materialize_artifact_locator(path, source).relative_to(root)
        candidates.append(str(root.resolve(strict=True) / relative))
    except (OSError, RuntimeError, ValueError):
        pass
    for candidate in dict.fromkeys(candidates):
        try:
            artifact, trusted, _ = resolve_pptx_pointer(
                vault_root, candidate, source_roots={"pptx_source_dir": source}
            )
            validate_pptx_pointer_root(artifact, trusted)
        except (PatternEvidenceError, PptxEvidenceError):
            continue
        if refers_to(str(artifact), path, source):
            return candidate
    return None


def relative_deck_path(locator: object, source: object) -> str | None:
    """Format a locator for the root-relative extraction and decision contracts."""
    if not isinstance(locator, str) or not locator:
        return None
    try:
        if classify_artifact_locator(locator) == "relative":
            return locator
        path = materialize_artifact_locator(locator, source).resolve()
        root = materialize_native_root(source).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if path.is_relative_to(root):
        return path.relative_to(root).as_posix()
    root_key = deck_locator_key(root, None)
    for parent in path.parents:
        if deck_locator_key(parent, None) == root_key:
            return path.relative_to(parent).as_posix()
    return None


def attestation_deck_path(
    database: Mapping[str, Any], path: str, source: object
) -> str:
    """Use a stored spelling while keeping the ledger's relative-path contract."""
    decisions = active_attestations(database)
    for decision in decisions:
        if decision["pptx_path"] == path:
            return path
    matching = [d for d in decisions if refers_to(d["pptx_path"], path, source)]
    if matching:
        # Keep the ledger endpoint stable even if this alias later disappears.
        return matching[-1]["pptx_path"]
    for row in database.get("pptx_catalog", []):
        stored = row["pptx_path"]
        if (
            refers_to(stored, path, source)
            and (relative := relative_deck_path(stored, source)) is not None
        ):
            return relative
    return relative_deck_path(path, source) or path


def attestation_conflicts(
    database: Mapping[str, Any],
    resolve: Callable[[str], str | None],
    source: object,
) -> dict[str, dict[str, Any]]:
    """Describe conflicting owner selections in both directions."""
    by_delivery: dict[str, dict[DeckKey, str]] = defaultdict(dict)
    by_deck: dict[DeckKey, list[tuple[str | None, str]]] = defaultdict(list)
    for decision in active_attestations(database):
        path = decision["pptx_path"]
        key = deck_locator_key(path, source)
        name = decision["talk_filename"]
        target = resolve(name) if name is not None else None
        by_deck[key].append((target, path))
        if target is not None:
            by_delivery[target][key] = path

    conflicts = {
        target: {
            "severity": "blocking",
            "reason_code": ATTESTATION_CONFLICT,
            "talk_filename": target,
            "pptx_paths": sorted(decks.values()),
            "message": (
                f"Multiple active owner decisions select {target!r}: "
                f"{', '.join(repr(path) for path in sorted(decks.values()))}. "
                "Use attest-pptx-deck.py --replace with --deck for the reviewed "
                "deck and --talk for this delivery to supersede all other decisions. "
                "Use --retire with --deck to withdraw an individual competing decision."
            ),
        }
        for target, decks in by_delivery.items()
        if len(decks) > 1
    }
    for owners in by_deck.values():
        if len({target for target, _ in owners}) < 2:
            continue
        paths = sorted(path for _, path in owners)
        for target, _ in owners:
            if target is None:
                continue
            previous_paths = conflicts.get(target, {}).get("pptx_paths", [])
            conflicts[target] = {
                "severity": "blocking",
                "reason_code": ATTESTATION_CONFLICT,
                "talk_filename": target,
                "pptx_paths": sorted(set(paths) | set(previous_paths)),
                "message": (
                    f"Active owner decisions disagree for the same file: "
                    f"{', '.join(repr(path) for path in paths)}. "
                    "Use attest-pptx-deck.py --retire with the exact --deck spelling "
                    "of the competing decision after reviewing the alternatives."
                ),
            }
    return conflicts


def _source_root_is_readable(source: object) -> bool:
    try:
        with os.scandir(materialize_native_root(source)) as entries:
            next(entries, None)
    except (ArtifactLocatorError, OSError):
        return False
    return True


def recorded_deck_pointers(
    path: str,
    talks: Mapping[str, Mapping[str, Any]],
    *,
    source: object,
) -> dict[str, str]:
    """Find all current pointers to this deck."""
    return {
        name: pointer
        for name, talk in talks.items()
        if isinstance(pointer := talk.get("pptx_path"), str)
        and refers_to(pointer, path, source)
    }


def _locator_is_absent(path: str, source: object) -> bool:
    try:
        materialize_artifact_locator(path, source).lstat()
    except FileNotFoundError:
        return True
    except (ArtifactLocatorError, OSError):
        return False
    return False


def deck_is_missing(path: str, source: object, pointers: Iterable[str] = ()) -> bool:
    """Confirm absence across the recorded locators with a readable source root."""
    return (
        _locator_is_absent(path, source)
        and all(_locator_is_absent(pointer, source) for pointer in pointers)
        and _source_root_is_readable(source)
    )


def _deck_has_unverified_locator(
    path: str, source: object, pointers: Iterable[str]
) -> bool:
    """Identify live claims outside the file covered by the source fingerprint."""
    return any(
        not refers_to(pointer, path, source) and not _locator_is_absent(pointer, source)
        for pointer in pointers
    )


def can_retire_deck(
    decision: Mapping[str, Any],
    source: object,
    pointers: Collection[str],
    *,
    competing: bool,
) -> bool:
    path = decision["pptx_path"]
    return deck_is_missing(path, source, pointers) or (
        competing
        and _source_root_is_readable(source)
        and not _deck_has_unverified_locator(path, source, pointers)
        and observed_source_fingerprint(path, source) == decision["source_identity"]
    )


def deck_claim_conflicts(
    database: Mapping[str, Any],
    decisions: Mapping[DeckKey, Mapping[str, Any]],
    source: object,
) -> tuple[list[dict[str, Any]], set[int], list[dict[str, Any]]]:
    """Separate correctable claims from conflicts requiring owner selection."""
    talks = talks_by_filename(database)
    resolved: dict[str, str] = {}
    pointers: dict[DeckKey, dict[str, str]] = defaultdict(dict)
    groups: dict[str, dict[str, DeckKey]] = defaultdict(dict)
    for name, talk in talks.items():
        pointer = talk.get("pptx_path")
        if isinstance(pointer, str) and pointer:
            key = deck_locator_key(pointer, source)
            pointers[key][name] = pointer
            if (target := resolve_talk_filename(talks, name, resolved)) is not None:
                groups[target][name] = key

    records: dict[DeckKey, Mapping[str, Any]] = {}
    bindings: dict[DeckKey, dict[int, str]] = defaultdict(dict)
    bound_decks: dict[str, set[DeckKey]] = defaultdict(set)
    catalog = database.get("pptx_catalog")
    for index, row in enumerate(catalog if isinstance(catalog, list) else []):
        if not isinstance(row, dict) or not isinstance(row.get("pptx_path"), str):
            continue
        key = deck_locator_key(row["pptx_path"], source)
        records.setdefault(key, row)
        name = row.get("talk_filename")
        if (
            isinstance(name, str)
            and (target := resolve_talk_filename(talks, name, resolved)) is not None
        ):
            bindings[key][index] = target
            bound_decks[target].add(key)

    owners: dict[DeckKey, set[str | None]] = defaultdict(set)
    owner_decks: dict[str, set[DeckKey]] = defaultdict(set)
    for decision in active_attestations(database) if decisions else []:
        name = decision["talk_filename"]
        selected = resolve_talk_filename(talks, name, resolved) if name else None
        key = deck_locator_key(decision["pptx_path"], source)
        owners[key].add(selected)
        if selected is not None:
            owner_decks[selected].add(key)

    corrections: dict[DeckKey, dict[str, str]] = defaultdict(dict)
    invalid_bindings: set[int] = set()
    reviews: list[dict[str, Any]] = []
    held: set[DeckKey] = set()
    for key in dict.fromkeys([*decisions, *records, *pointers]):
        decision = decisions.get(key)
        selected = owners[key]
        if (
            key in pointers
            and records.get(key, {}).get("artifact_role") == ROLE_COPY
            and (decision is None or decision["role"] == ROLE_COPY)
        ):
            corrections[key].update(pointers[key])
            continue
        targets = set(bindings[key].values())
        targets.update(target for target in selected if target is not None)
        if len(targets) > 1:
            invalid_bindings.update(
                index for index, target in bindings[key].items() if selected != {target}
            )
        if not targets and decision is None:
            targets = {
                target
                for name in pointers[key]
                if (target := resolve_talk_filename(talks, name, resolved)) is not None
            }
            if len(targets) > 1:
                held.add(key)
                reviews.append(
                    {
                        "pptx_path": next(iter(pointers[key].values())),
                        "talk_filenames": list(pointers[key]),
                        "severity": "blocking",
                        "reason_code": "pptx_pointer_conflict",
                        "message": f"Unrelated talks {', '.join(pointers[key])} claim this deck. "
                        "Use attest-pptx-deck.py to attest it to the right talk or use --no-talk.",
                    }
                )
                continue
        for name, pointer in pointers[key].items():
            target = resolve_talk_filename(talks, name, resolved)
            if None in selected or (target is not None and targets != {target}):
                corrections[key][name] = pointer

    for delivery, group in groups.items():
        remaining = {
            name: key
            for name, key in group.items()
            if key not in held and name not in corrections.get(key, {})
        }
        if not remaining:
            continue
        selected = owner_decks.get(delivery)
        allowed = (
            selected if selected and len(selected) == 1 else bound_decks.get(delivery)
        )
        if not allowed:
            # For an unbound group, keep the delivery's pointer when present.
            allowed = {remaining.get(delivery, next(iter(remaining.values())))}
        else:
            represented = allowed.intersection(remaining.values())
            if len(represented) > 1:
                # Preserve one represented deck while the competing bindings
                # are reviewed. Prefer the delivery record's own pointer.
                preferred = remaining.get(delivery)
                allowed = {
                    preferred
                    if preferred in represented
                    else next(key for key in remaining.values() if key in represented)
                }
        for name, key in remaining.items():
            if key not in allowed:
                corrections[key][name] = pointers[key][name]

    mutations = []
    for key, conflicts in corrections.items():
        record = records.get(key, MISSING)
        decision = decisions.get(key, MISSING)
        path = decision.get("pptx_path") or record.get("pptx_path")
        mutations.append(
            {
                "kind": "clear_conflicting_pptx_pointers",
                "pptx_path": path or next(iter(conflicts.values())),
                "expect": record,
                "expect_attestation": decision,
                "expect_pointers": conflicts,
            }
        )
    return mutations, invalid_bindings, reviews


def attested_claims_sever_mutation(
    decision: Mapping[str, Any],
    record: Mapping[str, Any] | None,
    talks: Mapping[str, Mapping[str, Any]],
    resolved: Mapping[str, str],
    cleared: AbstractSet[str] = frozenset(),
    *,
    source: object,
) -> dict[str, Any] | None:
    """Pin pointers outside the selected delivery, or every claim for no-talk."""
    path = decision["pptx_path"]
    name = decision["talk_filename"]
    target = resolved[name] if name is not None else None
    pointers = {
        filename: pointer
        for filename, pointer in recorded_deck_pointers(
            path, talks, source=source
        ).items()
        if filename not in cleared and resolved[filename] != target
    }
    if not pointers and (
        target is not None or not record or not record.get("talk_filename")
    ):
        return None
    return {
        "kind": "sever_attested_pptx_claims",
        "pptx_path": record["pptx_path"] if record is not None else path,
        "source_identity": decision["source_identity"],
        "expect": MISSING if record is None else dict(record),
        "expect_pointers": pointers,
    }


def attestation_expectations(
    database: Mapping[str, Any],
    path: str,
    target: str | None,
    *,
    source: object,
    retire: bool = False,
) -> tuple[dict[str, Any], list[int]]:
    """Pin both the reviewed deck and every claim on its destination."""
    talks = talks_by_filename(database)
    resolved = resolved_talk_filenames(talks)
    if target is not None and resolved.get(target) != target:
        raise ValueError("attestation must name an existing delivery target")
    rows = database.get("pptx_catalog", [])
    key = deck_locator_key(path, source)
    matching = [row for row in rows if refers_to(row["pptx_path"], path, source)]
    current = next(
        (row for row in matching if row["pptx_path"] == path),
        matching[0] if matching else MISSING,
    )
    if retire:
        current = next((row for row in matching if row.get("talk_filename")), current)
    ledger = database.get("pptx_attestations", [])
    active = _active_attestation_indices(database)
    active_keys = {other: deck_locator_key(other, source) for other in active}
    active_index = active.get(path)
    if active_index is None:
        active_index = max(
            (
                active[other]
                for other, other_key in active_keys.items()
                if other_key == key
            ),
            default=None,
        )
    decision = ledger[active_index] if active_index is not None else MISSING
    decision_talk = decision.get("talk_filename")
    decision_target = (
        resolved.get(decision_talk) if isinstance(decision_talk, str) else None
    )
    expected: dict[str, Any] = {"expect": decision, "expect_catalog": current}
    # Catalog and sweep normally enact the decision for one row. Pin and sever
    # claims across aliased rows here, while all of them are in view.
    if len(matching) > 1:
        severed = [
            row
            for row in matching
            if (name := row.get("talk_filename")) and (retire or name != target)
        ]
        if severed:
            expected["sever_catalog_rows"] = severed
            if not retire:
                expected["sever_pointers"] = {
                    name: pointer
                    for name, pointer in recorded_deck_pointers(
                        path, talks, source=source
                    ).items()
                    if target is None or resolved[name] != target
                }
    if retire:
        if decision is MISSING:
            raise ValueError("no active owner decision to retire")
        target = decision_target
        recorded_path = decision["pptx_path"]
        assert isinstance(recorded_path, str)
        expected["expect_pointers"] = recorded_deck_pointers(
            recorded_path, talks, source=source
        )
        competitors = [
            ledger[index]
            for other, index in sorted(active.items(), key=lambda item: item[1])
            if index != active_index
            and (
                (
                    target is not None
                    and resolved.get(ledger[index]["talk_filename"]) == target
                )
                or (
                    active_keys[other] == key
                    and resolved.get(ledger[index]["talk_filename"]) != target
                )
            )
        ]
        if competitors:
            expected["expect_conflict"] = competitors
        return expected, []
    if target is None:
        return expected, []
    displaced_indices = sorted(
        index
        for other, index in active.items()
        if active_keys[other] != key
        and resolved.get(ledger[index]["talk_filename"]) == target
    )
    displaced = [ledger[index] for index in displaced_indices]
    if displaced:
        expected["replace_attestation"] = (
            displaced[0] if len(displaced) == 1 else displaced
        )
    expected["expect_pointers"] = {
        name: talk.get("pptx_path", MISSING)
        for name, talk in talks.items()
        if resolved[name] == target
    }
    foreign = set(
        delivery_deck_claims(rows, talks, resolved, source=source).get(target, ())
    ) - {key}
    if foreign:
        current_selects_target = decision_target == target
        if len(foreign) > 1 and len(displaced) + current_selects_target < 2:
            raise ValueError("repair competing delivery claims before replacement")
        bindings = [
            row
            for row in rows
            if deck_locator_key(row["pptx_path"], source) in foreign
            and resolved.get(row.get("talk_filename")) == target
        ]
        pointer_only = foreign - {
            deck_locator_key(row["pptx_path"], source) for row in bindings
        }
        pointer_rows = [
            talk
            for name, talk in talks.items()
            if resolved[name] == target
            and deck_locator_key(talk.get("pptx_path"), source) in pointer_only
        ]
        if len(bindings) == 1 and not pointer_rows:
            expected["replace"] = bindings[0]
        else:
            expected["replace"] = {"pointer_rows": pointer_rows}
            if bindings:
                expected["replace"]["catalog_rows"] = bindings
    return expected, displaced_indices


def plan_binding_sever(
    record: Mapping[str, Any],
    talks: Mapping[str, Mapping[str, Any]],
    resolved: Mapping[str, str],
    cleared: set[str],
    *,
    pptx_source_dir: object,
    target: str | None = None,
) -> dict[str, Any]:
    """Expect the pointer as it will stand after earlier severs in this plan."""
    source = record["talk_filename"]
    path = record["pptx_path"]
    expected = MISSING if source in cleared else talks[source].get("pptx_path", MISSING)
    siblings = [
        item
        for item in sibling_pointers(
            talks, resolved, source, path, cleared, source=pptx_source_dir
        )
        if item["talk_filename"] != target
    ]
    if refers_to(expected, path, pptx_source_dir):
        cleared.add(source)
    cleared.update(item["talk_filename"] for item in siblings)
    return sever_mutation(record, expected, siblings)


def unbound_pptx_record(record: Mapping[str, Any]) -> dict[str, Any]:
    severed = {**record, "talk_filename": None, "matched": False}
    if "identity_assessment" in severed:
        severed["identity_assessment"] = None
    return severed
