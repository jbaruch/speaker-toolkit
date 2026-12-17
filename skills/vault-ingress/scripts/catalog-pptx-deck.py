#!/usr/bin/env python3
"""Plan the catalog entry for a new deck, or a fresh receipt for a cataloged one.

`vault-ingress` persists each reviewed extraction with a `record_pptx` mutation, and a
matched record must carry an assessment made before the binding was decided. This is
the owner path for cataloging a deck, renewing its evidence, or planning a copy-role
transition. It takes an extraction result, assesses the deck against every
talk, and emits the `record_pptx` plan with the catalog record, the visual-evidence
receipt and the identity assessment, ready for `mutate-tracking-database.py`'s usual
dry-run and apply.

The assessment decides the binding. One disposition per deck:

* `bind`: the assessment proves one talk, and `binding_refusal` agrees.
* `catalog_unbound`: no talk matched, so the deck joins the catalog bound to nothing.
* `refresh`: a selected cataloged row gets a fresh receipt and keeps its binding.
  A bound row carries an assessment re-derived from the bytes the receipt describes.
* `review_required`: nothing is planned, and `reason_codes` says why. Either the
  assessment was contested or refused, or binding it would displace another deck:
  the talk already has one, or two selected decks both prove it. Replacing a binding
  is an owner decision, so select one deck with `--deck` or resolve the other first.
  A refresh is held when the fresh assessment cannot prove the stored binding
  or another deck claims the delivery. An attestation can move or clear the
  binding when the deck is refreshed.
* `already_cataloged`: an explicitly selected current row has no planned change.
* `not_in_extraction`: `--deck` named a deck the extraction result doesn't hold.
* `deck_unreadable`: the deck can't be read under the source root.
* `extraction_stale`: the deck's bytes changed after the extraction read them.

Usage:
    catalog-pptx-deck.py <vault-root-or-database> --extraction <result.json>
                         [--deck <pptx_path>]... [--artifact-dir <vault-relative>]
                         [--dry-run]

    --extraction    pptx-extraction.py output: a schema-v1 `--directory` envelope or
                    one deck's result, each result at the current extraction schema
                    and pipeline. Without --deck, every deck in it that isn't
                    cataloged yet or needs extraction is selected. It also selects
                    current rows in the following cases.
                    * The latest owner decision assigns a stored copy a non-copy role.
                    * The latest owner decision marks a stored non-copy as a copy.
                    * A stored copy no longer matches a cataloged original and
                      has no owner copy decision.
                    * A stored unbound non-copy now matches a cataloged original
                      and has no owner decision or an owner delivery decision.
    --deck          a root-relative `pptx_path` to select; repeatable. Only
                    selected decks are opened. Unselected extraction results
                    can still flag a possible identical-copy conflict.
    --artifact-dir  where the extraction artifacts go, relative to the vault root.
    --dry-run       write no artifact; the plan still names what would be written.

Side effect, stated plainly: each planned deck's extraction result is written to
`<artifact-dir>/<sha256>.json` under the vault, since a receipt has to name an
artifact that exists. The name is the content's digest, so a rerun writes nothing
new. Every directory below the vault root is opened without following links, so a
symlinked component refuses the write instead of escaping the vault. The database is
never written; the plan is for the owner writer to apply.

Stdout: one JSON object. `mutation_plan` is exactly the `{schema_version, mutations}`
envelope `mutate-tracking-database.py` accepts, and `decks[]` sits beside it.
Stderr: one actionable line when the inputs can't be used.
Exit 0 when the decks were assessed, a `review_required` included, since that's a
finding to act on. Exit 2 when the database, the extraction result, `--artifact-dir`
or an artifact write is unusable; stdout is then `{ok: false, code, error}`, and no
plan exists to apply.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import re
import secrets
import stat
from typing import Any, Collection, Mapping, Sequence

from artifact_locator import ArtifactLocatorError, classify_artifact_locator
from cloud_artifacts import ARTIFACT_DATALESS, ArtifactDatalessError
from pptx_catalog_assessment import (
    REASON_COPY_OWNER_CONFLICT,
    copy_owner_disagreement,
    DeckKey,
    active_attestations,
    attestation_conflicts,
    latest_attestations,
    relative_deck_path,
    refers_to,
    linked_source,
    readable_deck_pointer,
    deck_locator_key,
    plan_binding_sever,
    candidate_talks,
    catalog_source_digests,
    matches_catalog_original,
    source_sha256,
    delivery_deck_claims,
    configured_speaker_name,
    material_assessment,
    attested_claims_sever_mutation,
    resolve_input,
    resolve_pptx_source_dir,
    foreign_deck_claims,
    resolved_talk_filenames,
    stored_proof,
    unbound_pptx_record,
)
from pptx_catalog_selection import (
    classify_catalog,
    observed_source_fingerprint,
    summarize_dataless_pptx,
)
from pptx_deck_facts import read_deck_identity_facts
from pptx_discovery_contract import (
    PPTX_DIRECTORY_BATCH_KIND,
    PptxDiscoveryContractError,
    decode_pptx_directory_batch,
)
from pptx_evidence import (
    PPTX_EXTRACTION_PIPELINE_VERSION,
    PPTX_EXTRACTION_SCHEMA_VERSION,
)
from pptx_talk_identity import (
    REASON_OWNER,
    REASON_IDENTICAL_COPY_REVIEW,
    ROLE_COPY,
    ROLE_DELIVERY,
    REASON_LAPSED,
    VERDICT_MATCHED,
    VERDICT_UNMATCHED,
    PptxTalkIdentityError,
    assess_pptx_talk_identity,
    binding_refusal,
)
from tracking_database import (
    MUTATION_PLAN_SCHEMA_VERSION,
    PPTX_CATALOG_RECORD_SCHEMA_VERSION,
    PPTX_COPY_CATALOG_RECORD_SCHEMA_VERSION,
    TrackingDatabaseError,
    assess_tracking_database,
)
from tracking_database_io import (
    DATABASE_READ_DIAGNOSTICS,
    DATABASE_READ_FALLBACK,
    TrackingDatabaseIOError,
    decode_json_object,
    snapshot_tracking_database,
)

REPORT_SCHEMA_VERSION = 1
DEFAULT_ARTIFACT_DIR = "pptx-extractions"
# The owner writer's missing-value sentinel, restated here because the plan is JSON
# handed to that writer rather than a Python call into it.
MISSING_MARKER = {"$missing": True}

DISPOSITION_BIND = "bind"
DISPOSITION_UNBOUND = "catalog_unbound"
DISPOSITION_REFRESH = "refresh"
DISPOSITION_REVIEW = "review_required"
DISPOSITION_CATALOGED = "already_cataloged"
DISPOSITION_NOT_EXTRACTED = "not_in_extraction"
DISPOSITION_UNREADABLE = "deck_unreadable"
DISPOSITION_STALE = "extraction_stale"

REASON_CONTESTED_IN_BATCH = "talk_contested_in_this_batch"
REASON_TALK_ALREADY_BOUND = "talk_already_bound_to_another_deck"
REASON_STORED_BINDING_UNPROVEN = "stored_binding_not_proven"


class CatalogInputError(Exception):
    """The extraction result or an argument can't be used; the message says why."""


class ArtifactWriteRefused(Exception):
    """An artifact can't be written inside the vault; the message says why."""


_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def _require_current_result(result: object, *, label: str) -> dict[str, Any]:
    """One extraction result at the current generation, or a refusal naming why.

    A receipt binds the extractor schema and pipeline version it was made with, so
    an older or a future result can't become a current catalog record.
    """
    if not isinstance(result, dict):
        raise CatalogInputError(f"{label} is not an object")
    schema_version = result.get("schema_version")
    if (
        type(schema_version) is not int
        or schema_version != PPTX_EXTRACTION_SCHEMA_VERSION
        or result.get("pipeline_version") != PPTX_EXTRACTION_PIPELINE_VERSION
    ):
        raise CatalogInputError(
            f"{label} is extraction schema {schema_version!r}, pipeline "
            f"{result.get('pipeline_version')!r}; this command reads schema "
            f"{PPTX_EXTRACTION_SCHEMA_VERSION}, pipeline "
            f"{PPTX_EXTRACTION_PIPELINE_VERSION}. Re-run pptx-extraction.py and pass "
            "its output"
        )
    fingerprint = result.get("input_fingerprint")
    if not (
        isinstance(fingerprint, dict)
        and set(fingerprint) == {"algorithm", "digest", "size_bytes"}
        and fingerprint["algorithm"] == "sha256"
        and isinstance(fingerprint["digest"], str)
        and _SHA256_HEX.fullmatch(fingerprint["digest"])
        and type(fingerprint["size_bytes"]) is int
        and fingerprint["size_bytes"] >= 0
    ):
        raise CatalogInputError(
            f"{label} has no valid input_fingerprint; re-run pptx-extraction.py"
        )
    pptx_path = result.get("pptx_path")
    slide_count = result.get("slide_count")
    if not isinstance(pptx_path, str) or not pptx_path:
        raise CatalogInputError(f"{label} has no pptx_path; re-run pptx-extraction.py")
    if type(slide_count) is not int or slide_count < 0:
        raise CatalogInputError(
            f"{label} has no valid slide_count; re-run pptx-extraction.py"
        )
    return result


def _load_extraction_results(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Return the extraction's per-deck results and any incomplete-scan reasons."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CatalogInputError(
            f"cannot read the extraction result {path}: {exc}; re-run pptx-extraction.py "
            "and pass its JSON output"
        ) from exc
    if not isinstance(payload, dict):
        raise CatalogInputError(f"the extraction result {path} is not a JSON object")
    if payload.get("kind") == PPTX_DIRECTORY_BATCH_KIND or set(payload) == {
        "results",
        "skipped",
    }:
        try:
            batch = decode_pptx_directory_batch(payload)
        except PptxDiscoveryContractError as exc:
            raise CatalogInputError(
                f"{path} is not a schema-v1 pptx-extraction.py --directory envelope "
                f"({exc}); re-run pptx-extraction.py --directory and pass its output"
            ) from exc
        raw_results = batch["results"]
        incomplete = batch["incomplete_reason_codes"]
        assert isinstance(raw_results, list) and isinstance(incomplete, list)
        results = [
            _require_current_result(result, label=f"{path} results[{index}]")
            for index, result in enumerate(raw_results)
        ]
        reasons = [str(code) for code in incomplete]
    elif "pptx_path" in payload:
        results, reasons = [_require_current_result(payload, label=str(path))], []
    else:
        raise CatalogInputError(
            f"{path} is neither a pptx-extraction.py --directory envelope nor one deck's "
            "result"
        )
    return results, reasons


def _safe_artifact_dir(value: str) -> PurePosixPath:
    """The artifact directory as a canonical vault-relative locator.

    Classified lexically by the shared locator owner, so a Windows drive or UNC path
    is refused on every host, not only on Windows.
    """
    try:
        kind = classify_artifact_locator(value)
    except ArtifactLocatorError as exc:
        raise CatalogInputError(
            f"--artifact-dir {value!r} must be a canonical path relative to the vault "
            f"root ({exc}), such as {DEFAULT_ARTIFACT_DIR}"
        ) from exc
    if kind != "relative":
        raise CatalogInputError(
            f"--artifact-dir {value!r} is a {kind.replace('_', ' ')} path; give a "
            f"path relative to the vault root, such as {DEFAULT_ARTIFACT_DIR}"
        )
    return PurePosixPath(value)


# Contained writes depend on these, so a platform without them refuses rather than
# falling back to path-based writes that a symlink could redirect.
_REQUIRED_OPEN_FLAGS = ("O_NOFOLLOW", "O_DIRECTORY")


def _open_contained_directory(vault_root: Path, parts: tuple[str, ...]) -> int:
    """A descriptor for the directory `parts` names under the vault root.

    The root is opened by name and may itself be a symlink: it's trusted
    configuration. Each component below it is opened relative to its parent with
    O_NOFOLLOW and created when missing, so a symlinked component refuses the walk.
    """
    if (
        os.open not in os.supports_dir_fd
        or os.mkdir not in os.supports_dir_fd
        or os.rename not in os.supports_dir_fd
        or os.unlink not in os.supports_dir_fd
        or any(not hasattr(os, name) for name in _REQUIRED_OPEN_FLAGS)
    ):
        raise ArtifactWriteRefused(
            "this platform can't open paths relative to a directory without following "
            "links, so the artifact can't be written safely"
        )
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | os.O_DIRECTORY
    current = os.open(os.fspath(vault_root), flags)
    try:
        for part in parts:
            try:
                nested = os.open(part, flags | os.O_NOFOLLOW, dir_fd=current)
            except FileNotFoundError:
                os.mkdir(part, 0o755, dir_fd=current)
                nested = os.open(part, flags | os.O_NOFOLLOW, dir_fd=current)
            except OSError as exc:
                raise ArtifactWriteRefused(
                    f"{part!r} under the artifact directory is a symbolic link or not "
                    f"a directory ({exc.strerror}); replace it with a real directory "
                    "and re-run"
                ) from exc
            os.close(current)
            current = nested
    except BaseException:
        os.close(current)
        raise
    return current


def _write_artifact(vault_root: Path, relative: str, content: bytes) -> bool:
    """Write one content-addressed artifact inside the vault; False when already there.

    Every component below the vault root is opened without following links, the
    content is staged under a unique exclusive name, and the rename stays anchored
    to the same directory descriptor.
    """
    locator = PurePosixPath(relative)
    directory = _open_contained_directory(vault_root, locator.parts[:-1])
    name = locator.name
    try:
        try:
            existing = os.open(
                name,
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | os.O_NOFOLLOW,
                dir_fd=directory,
            )
        except FileNotFoundError:
            existing = None
        except OSError as exc:
            raise ArtifactWriteRefused(
                f"the artifact {relative} is a symbolic link or unreadable "
                f"({exc.strerror}); remove it and re-run"
            ) from exc
        if existing is not None:
            with os.fdopen(existing, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ArtifactWriteRefused(
                        f"the artifact {relative} isn't a regular file; remove it and "
                        "re-run"
                    )
                if stream.read() == content:
                    return False
        staged = f".{name}.{secrets.token_hex(8)}"
        descriptor = os.open(
            staged,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0),
            0o644,
            dir_fd=directory,
        )
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            # POSIX rename replaces the destination atomically; platforms without
            # dir_fd support were refused when the directory was opened.
            os.rename(staged, name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            # Created exclusively above and not yet renamed, so the name is ours.
            os.unlink(staged, dir_fd=directory)
            raise
    finally:
        os.close(directory)
    return True


def _visual_evidence(
    result: Mapping[str, Any],
    artifact_dir: PurePosixPath,
) -> tuple[dict[str, Any], bytes]:
    """The receipt for one extraction result, and the artifact bytes it names."""
    content = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True).encode(
        "utf-8"
    )
    digest = hashlib.sha256(content).hexdigest()
    return (
        {
            "outcome": "succeeded",
            "extractor_schema_version": result.get("schema_version"),
            "pipeline_version": result.get("pipeline_version"),
            "source_fingerprint": result.get("input_fingerprint"),
            "artifact": {
                "path": (artifact_dir / f"{digest}.json").as_posix(),
                "sha256": digest,
            },
        },
        content,
    )


def _dataless_entry(pptx_path: str, details: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "pptx_path": pptx_path,
        "disposition": DISPOSITION_UNREADABLE,
        "reason_codes": [ARTIFACT_DATALESS],
        "error": details["error"],
        "cloud_artifacts": details["cloud_artifacts"],
    }


def _assess_deck(
    pptx_path: str,
    result: Mapping[str, Any],
    *,
    source_root: object,
    candidates: list[dict[str, Any]],
    resolved_filenames: Mapping[str, str],
    attestation: Mapping[str, Any] | None,
    speaker_name: object,
    identical_copy: bool,
    identical_peers: Sequence[str],
) -> dict[str, Any]:
    """Assess one deck. The caller still applies the cross-deck rules."""
    try:
        reading = read_deck_identity_facts(pptx_path, source_root, refuse_dataless=True)
    except ArtifactDatalessError as exc:
        return _dataless_entry(
            pptx_path,
            {"error": str(exc), "cloud_artifacts": summarize_dataless_pptx(exc)},
        )
    entry: dict[str, Any] = {
        "pptx_path": pptx_path,
        "deck_facts_reason_code": reading.reason_code,
    }
    observed = reading.source_identity
    if observed is None:
        return {
            **entry,
            "disposition": DISPOSITION_UNREADABLE,
            "reason_codes": [reading.reason_code],
        }
    if result.get("input_fingerprint") != observed:
        return {
            **entry,
            "disposition": DISPOSITION_STALE,
            "reason_codes": ["extraction_source_fingerprint_differs"],
        }
    try:
        assessment = assess_pptx_talk_identity(
            reading.facts,
            candidates,
            attestation=attestation,
            pptx_source_dir=source_root,
            source_identity=observed,
            speaker_name=speaker_name,
            resolved_filenames=resolved_filenames,
            identical_copy=identical_copy,
            identical_copy_review=bool(identical_peers),
        )
    except PptxTalkIdentityError as exc:
        return {
            **entry,
            "disposition": DISPOSITION_REVIEW,
            "reason_codes": ["identity_assessment_refused"],
            "error": type(exc).__name__,
        }
    selected = assessment.selected_talk_filename
    material = material_assessment(assessment)
    entry.update(
        {
            "verdict": assessment.verdict,
            "artifact_role": assessment.artifact_role,
            "selected_talk_filename": selected,
            "reason_codes": list(assessment.reason_codes),
            "assessment": material,
        }
    )
    if REASON_IDENTICAL_COPY_REVIEW in assessment.reason_codes:
        entry["identical_pptx_paths"] = list(identical_peers)
    if (
        assessment.artifact_role == ROLE_COPY
        and attestation
        and attestation["role"] == ROLE_DELIVERY
    ):
        return {
            **entry,
            "disposition": DISPOSITION_REVIEW,
            "reason_codes": [REASON_COPY_OWNER_CONFLICT],
        }
    if assessment.verdict == VERDICT_MATCHED and isinstance(selected, str):
        refusal = binding_refusal(
            stored_proof(material),
            pptx_path=pptx_path,
            talk_filename=selected,
            attestation=attestation,
            pptx_source_dir=source_root,
            observed_source_identity=observed,
            resolve_evidence_talk=resolved_filenames.get,
        )
        if refusal is not None:
            return {
                **entry,
                "disposition": DISPOSITION_REVIEW,
                "reason_codes": [refusal],
            }
        return {**entry, "disposition": DISPOSITION_BIND}
    if assessment.verdict == VERDICT_UNMATCHED:
        return {**entry, "disposition": DISPOSITION_UNBOUND}
    return {**entry, "disposition": DISPOSITION_REVIEW}


def _refresh_disposition(
    entry: dict[str, Any],
    stored: Mapping[str, Any],
    *,
    resolved: Mapping[str, str],
    claims: Mapping[str, list[Any]],
    source_root: object,
) -> dict[str, Any]:
    """Turn a cataloged deck's fresh assessment into `refresh` or a hold.

    An automatic refresh replaces the receipt and keeps the binding. An unbound row needs only a
    readable deck the extraction still describes. A bound row also needs the fresh
    assessment to prove the talk it already names, even if its stored assessment
    was invalidated or uses an earlier schema. The writer refuses a binding
    whose assessment read different bytes than the receipt names, and that talk must
    not be claimed by another deck: the writer points the talk at this deck, which
    would silently move a binding nobody decided to move.
    """
    if entry["disposition"] in {DISPOSITION_UNREADABLE, DISPOSITION_STALE}:
        return entry
    if any(
        reason in entry["reason_codes"]
        for reason in (
            REASON_OWNER,
            REASON_LAPSED,
            REASON_COPY_OWNER_CONFLICT,
        )
    ):
        return entry
    stored_talk = stored.get("talk_filename")
    if stored_talk is None:
        if (
            stored.get("artifact_role") == ROLE_COPY
            and entry.get("artifact_role") != ROLE_COPY
        ):
            return entry
        return {**entry, "disposition": DISPOSITION_REFRESH}
    if entry["disposition"] == DISPOSITION_REVIEW:
        return entry
    if (
        entry["disposition"] != DISPOSITION_BIND
        or entry["selected_talk_filename"] != stored_talk
    ):
        return {
            **entry,
            "disposition": DISPOSITION_REVIEW,
            "reason_codes": [REASON_STORED_BINDING_UNPROVEN],
        }
    if foreign_deck_claims(
        claims, resolved[stored_talk], stored.get("pptx_path"), source=source_root
    ):
        return {
            **entry,
            "disposition": DISPOSITION_REVIEW,
            "reason_codes": [REASON_TALK_ALREADY_BOUND],
        }
    return {**entry, "disposition": DISPOSITION_REFRESH}


def _hold_displacing_bindings(
    decks: list[dict[str, Any]],
    *,
    claims: Mapping[str, list[Any]],
    source_root: object,
) -> None:
    """Turn a `bind` that would displace another deck into `review_required`.

    Each deck is assessed alone, so this is only visible across decks. Two decks can't
    both be one talk's delivery deck, and a talk that already has a deck loses it to
    whatever this plan binds, which nobody decided here.
    """
    batch = Counter(
        deck["selected_talk_filename"]
        for deck in decks
        if deck["disposition"] == DISPOSITION_BIND
    )
    owner_bindings = Counter(
        deck["selected_talk_filename"]
        for deck in decks
        if deck["disposition"] == DISPOSITION_BIND
        and REASON_OWNER in deck["reason_codes"]
    )
    for deck in decks:
        if deck["disposition"] != DISPOSITION_BIND:
            continue
        talk_filename = deck["selected_talk_filename"]
        owner = REASON_OWNER in deck["reason_codes"]
        if batch[talk_filename] > 1 and not (
            owner and owner_bindings[talk_filename] == 1
        ):
            deck.update(
                disposition=DISPOSITION_REVIEW,
                reason_codes=[REASON_CONTESTED_IN_BATCH],
            )
        elif claims.get(talk_filename) and (
            not owner
            or foreign_deck_claims(
                claims, talk_filename, deck["pptx_path"], source=source_root
            )
        ):
            deck.update(
                disposition=DISPOSITION_REVIEW,
                reason_codes=[REASON_TALK_ALREADY_BOUND],
            )


def plan_decks(
    database: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    *,
    source_root: object,
    selected_decks: Sequence[str],
    artifact_dir: PurePosixPath,
    needs_refresh: Collection[object],
    vault_root: Path | None = None,
    attestation_findings: list[dict[str, Any]] | None = None,
    dataless_rows: Mapping[DeckKey, Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, bytes]]:
    """Return the deck report, mutations and artifact contents.

    `needs_refresh` is the `pptx_path` of every cataloged row the classifier reports
    `needs_extraction`. Current rows can also be selected for copy-role transitions.
    """
    catalog = database.get("pptx_catalog")
    catalog = catalog if isinstance(catalog, list) else []
    decisions = latest_attestations(database, source_root)
    cataloged = {
        deck_locator_key(record.get("pptx_path"), source_root): record
        for record in catalog
        if isinstance(record, Mapping)
    }
    relative_rows: dict[DeckKey, Mapping[str, Any]] = {}
    legacy_bindings: dict[DeckKey, list[Mapping[str, Any]]] = defaultdict(list)
    # Prefer a root-relative row the facts reader can use. Among those rows,
    # reuse the selected binding or, for unbound aliases, the reviewed locator.
    for record in catalog:
        if not isinstance(record, Mapping):
            continue
        path = record.get("pptx_path")
        key = deck_locator_key(path, source_root)
        decision = decisions.get(key)
        if decision is None:
            continue
        talk = record.get("talk_filename")
        if not isinstance(path, str) or relative_deck_path(path, source_root) != path:
            if talk:
                legacy_bindings[key].append(record)
            continue
        current = relative_rows.setdefault(key, record)
        if talk and talk == decision["talk_filename"]:
            relative_rows[key] = record
        elif path == decision["pptx_path"] and not current.get("talk_filename"):
            relative_rows[key] = record
    cataloged.update(relative_rows)
    by_path = {}
    for result in results:
        locator = result.get("pptx_path")
        relative = relative_deck_path(locator, source_root)
        if relative is not None:
            by_path[deck_locator_key(relative, source_root)] = (relative, result)
    refresh_keys = {deck_locator_key(path, source_root) for path in needs_refresh}
    dataless_rows = dict(dataless_rows or {})
    active = active_attestations(database)
    bound_keys = {
        deck_locator_key(row.get("pptx_path"), source_root)
        for row in catalog
        if isinstance(row, Mapping) and row.get("talk_filename") is not None
    }
    wanted = (
        {deck_locator_key(path, source_root): path for path in selected_decks}
        if selected_decks
        else {key: path for key, (path, _) in by_path.items()}
    )

    batch_digests: dict[str, list[DeckKey]] = defaultdict(list)
    for key, (_, result) in by_path.items():
        digest = source_sha256(result.get("input_fingerprint"))
        stored = cataloged.get(key)
        # An inferred copy can become eligible to bind if its original is gone.
        if digest is not None and (
            stored is None
            or (stored.get("artifact_role") == ROLE_COPY and key not in decisions)
        ):
            batch_digests[digest].append(key)
    identical_paths: dict[DeckKey, list[str]] = {}
    for keys in batch_digests.values():
        if len(keys) < 2:
            continue
        # Verify selected peers. Matching extraction results for unverified
        # peers are enough to request review, and cannot confirm a copy.
        live = {}
        unverified = {}
        for key in keys:
            path, result = by_path[key]
            if key not in wanted or key in dataless_rows:
                unverified[key] = path
                continue
            try:
                observed = observed_source_fingerprint(
                    path, source_root, refuse_dataless=True
                )
            except ArtifactDatalessError as exc:
                dataless_rows[key] = {
                    "error": str(exc),
                    "cloud_artifacts": summarize_dataless_pptx(exc),
                }
                unverified[key] = path
                continue
            if observed is None or observed != result.get("input_fingerprint"):
                continue
            decision = decisions.get(key)
            if (
                decision
                and decision["talk_filename"] is None
                and decision["source_identity"] == observed
            ):
                continue
            live[key] = path
        for key in live:
            identical_paths[key] = sorted(
                path for other, path in (live | unverified).items() if other != key
            )

    candidates = candidate_talks(database)
    talks = {talk["filename"]: talk for talk in candidates}
    resolved = resolved_talk_filenames(talks)
    conflicts = attestation_conflicts(database, resolved.get, source_root)
    if attestation_findings is not None:
        attestation_findings.extend(conflicts.values())
    conflict_by_path = {
        deck_locator_key(path, source_root): finding
        for finding in conflicts.values()
        for path in finding["pptx_paths"]
    }

    def assess(key: DeckKey, identical_copy: bool = False) -> dict[str, Any]:
        requested = wanted[key]
        stored = cataloged.get(key)
        pptx_path = (
            stored["pptx_path"] if stored else by_path.get(key, (requested, None))[0]
        )
        relative = relative_deck_path(pptx_path, source_root)
        if (
            stored is not None
            and key in refresh_keys
            and relative is not None
            and refers_to(pptx_path, relative, source_root)
        ):
            pptx_path = relative
        if (conflict := conflict_by_path.get(key)) is not None:
            return {
                "pptx_path": pptx_path,
                "disposition": DISPOSITION_REVIEW,
                "reason_codes": [conflict["reason_code"]],
            }
        elif (dataless := dataless_rows.get(key)) is not None:
            return _dataless_entry(pptx_path, dataless)
        elif stored is not None and key not in refresh_keys:
            return {
                "pptx_path": pptx_path,
                "disposition": DISPOSITION_CATALOGED,
                "reason_codes": [],
            }
        elif key not in by_path:
            return {
                "pptx_path": pptx_path,
                "disposition": DISPOSITION_NOT_EXTRACTED,
                "reason_codes": ["deck_outside_source_root"]
                if relative is None
                else [],
            }
        else:
            return _assess_deck(
                pptx_path,
                by_path[key][1],
                source_root=source_root,
                candidates=candidates,
                resolved_filenames=resolved,
                attestation=decisions.get(key),
                speaker_name=configured_speaker_name(database),
                identical_copy=identical_copy,
                identical_peers=identical_paths.get(key, ()),
            )

    def check_pointer(deck: dict[str, Any], talk_filename: str) -> None:
        if (
            REASON_OWNER in deck["reason_codes"] or linked_source(source_root)
        ) and readable_deck_pointer(
            deck["pptx_path"],
            talks[talk_filename].get("pptx_path"),
            source_root,
            vault_root or Path.cwd(),
        ) is None:
            deck.update(
                disposition=DISPOSITION_REVIEW, reason_codes=["unreadable_pptx_pointer"]
            )

    disagreements = {
        key
        for key, row in cataloged.items()
        if copy_owner_disagreement(row, decisions.get(key))
    }
    promoted = {key for key in disagreements if decisions[key]["role"] == ROLE_DELIVERY}
    # Project eligible refreshes and owner promotions before inferring copies.
    # Held, missing, or unselected rows keep their stored role and fingerprint.
    original_claims = delivery_deck_claims(
        catalog, talks, resolved, active, source=source_root
    )
    original_entries = {}
    projected_originals = {}
    refresh_originals = refresh_keys & bound_keys
    refresh_keys.update(disagreements)
    for key in wanted.keys() & (refresh_originals | promoted):
        stored = cataloged[key]
        deck = assess(key)
        if "deck_facts_reason_code" not in deck:
            continue
        deck = _refresh_disposition(
            deck,
            stored,
            resolved=resolved,
            claims=original_claims,
            source_root=source_root,
        )
        _hold_displacing_bindings(
            [deck], claims=original_claims, source_root=source_root
        )
        if deck["disposition"] in {DISPOSITION_REFRESH, DISPOSITION_BIND} and (
            name := deck["selected_talk_filename"]
        ):
            check_pointer(deck, name)
            if deck["disposition"] != DISPOSITION_REVIEW:
                projected_originals[id(stored)] = {
                    "pptx_path": deck["pptx_path"],
                    "talk_filename": name,
                    "visual_evidence": {
                        "source_fingerprint": by_path[key][1]["input_fingerprint"]
                    },
                }
        original_entries[key] = deck
    projected_paths = {row["pptx_path"] for row in projected_originals.values()}
    originals = catalog_source_digests(
        [projected_originals.get(id(row), row) for row in catalog], source_root, active
    )
    identical_copies = {
        key
        for key, (_, result) in by_path.items()
        if matches_catalog_original(
            originals, result.get("input_fingerprint"), key, bound=key in bound_keys
        )
    }
    for key in by_path.keys() & cataloged.keys():
        decision = decisions.get(key)
        is_copy = cataloged[key].get("artifact_role") == ROLE_COPY
        if decision and decision["role"] == ROLE_COPY:
            if not is_copy:
                refresh_keys.add(key)
        elif is_copy and key not in identical_copies:
            refresh_keys.add(key)
        elif (
            not is_copy
            and key in identical_copies
            and (decision is None or decision["role"] == ROLE_DELIVERY)
        ):
            refresh_keys.add(key)
    decks = [
        original_entries[key]
        if key in original_entries
        else assess(
            key, identical_copy=key in identical_copies and key not in disagreements
        )
        for key in wanted
        if selected_decks
        or key not in cataloged
        or key in refresh_keys
        or key in dataless_rows
    ]
    claims = delivery_deck_claims(
        catalog,
        talks,
        resolved,
        active,
        source=source_root,
        copy_keys={
            deck_locator_key(deck["pptx_path"], source_root)
            for deck in decks
            if deck.get("artifact_role") == ROLE_COPY
        },
    )
    for index, deck in enumerate(decks):
        key = deck_locator_key(deck["pptx_path"], source_root)
        stored = cataloged.get(key)
        if (
            stored is not None
            and key not in original_entries
            and "deck_facts_reason_code" in deck
        ):
            decks[index] = _refresh_disposition(
                deck, stored, resolved=resolved, claims=claims, source_root=source_root
            )
    _hold_displacing_bindings(decks, claims=claims, source_root=source_root)

    mutations: list[dict[str, Any]] = []
    copy_records: list[dict[str, Any]] = []
    artifacts: dict[str, bytes] = {}
    cleared: set[str] = set()
    # Release owner-reviewed pointers before changing deliveries. Apply projected
    # originals before their copies and before bindings that matched old bytes.
    pointer_keys = {
        deck_locator_key(talk["pptx_path"], source_root)
        for talk in talks.values()
        if talk.get("pptx_path")
    }
    for deck in sorted(
        decks,
        key=lambda deck: (
            not (
                deck.get("artifact_role") == ROLE_COPY
                and REASON_OWNER in deck["reason_codes"]
                and deck_locator_key(deck["pptx_path"], source_root) in pointer_keys
            ),
            deck["pptx_path"] not in projected_paths,
        ),
    ):
        disposition = deck["disposition"]
        if disposition not in {
            DISPOSITION_BIND,
            DISPOSITION_UNBOUND,
            DISPOSITION_REFRESH,
        }:
            continue
        pptx_path = deck["pptx_path"]
        key = deck_locator_key(pptx_path, source_root)
        result = by_path[key][1]
        stored = cataloged.get(key)
        if disposition == DISPOSITION_REFRESH:
            assert stored is not None  # only a cataloged deck is refreshed
            talk_filename = stored.get("talk_filename")
        elif disposition == DISPOSITION_BIND:
            talk_filename = deck["selected_talk_filename"]
        else:
            talk_filename = None
        owner = REASON_OWNER in deck["reason_codes"]
        if talk_filename is not None and pptx_path not in projected_paths:
            check_pointer(deck, talk_filename)
            if deck["disposition"] == DISPOSITION_REVIEW:
                continue
        evidence, content = _visual_evidence(result, artifact_dir)
        artifacts[evidence["artifact"]["path"]] = content
        if owner and talk_filename is not None and key in relative_rows:
            for alias in legacy_bindings.get(key, ()):
                mutations.append(
                    plan_binding_sever(
                        alias,
                        talks,
                        resolved,
                        cleared,
                        pptx_source_dir=source_root,
                        target=talk_filename,
                    )
                )
        if (
            stored
            and stored.get("talk_filename")
            and stored["talk_filename"] != talk_filename
            and (talk_filename is not None or not owner)
        ):
            mutations.append(
                plan_binding_sever(
                    stored,
                    talks,
                    resolved,
                    cleared,
                    pptx_source_dir=source_root,
                    target=talk_filename,
                )
            )
            stored = unbound_pptx_record(stored)
        if owner:
            sever = attested_claims_sever_mutation(
                decisions[key],
                stored,
                talks,
                resolved,
                cleared,
                source=source_root,
            )
            if sever is not None:
                mutations.append(sever)
                cleared.update(sever["expect_pointers"])
                if (
                    stored is not None
                    and stored.get("talk_filename")
                    and talk_filename is None
                ):
                    stored = unbound_pptx_record(stored)
        bound = talk_filename is not None
        mutation: dict[str, Any] = {
            "kind": "record_pptx",
            # A refresh replaces exactly the row it was planned from, so the writer
            # refuses it if that row changed in between; a new deck expects no row.
            "expect": MISSING_MARKER if stored is None else dict(stored),
            "record": {
                "schema_version": (
                    PPTX_COPY_CATALOG_RECORD_SCHEMA_VERSION
                    if deck["artifact_role"] == ROLE_COPY
                    else PPTX_CATALOG_RECORD_SCHEMA_VERSION
                ),
                **(
                    {"artifact_role": ROLE_COPY}
                    if deck["artifact_role"] == ROLE_COPY
                    else {}
                ),
                "pptx_path": deck["pptx_path"],
                "talk_filename": talk_filename,
                "matched": bound,
                "slide_count": result.get("slide_count"),
                "visual_extracted": True,
                "visual_evidence": evidence,
                "identity_assessment": (
                    stored_proof(deck["assessment"]) if bound else None
                ),
            },
        }
        if bound:
            # The writer tells null from absent, so expect whichever this talk holds.
            mutation["expect_talk_pptx_path"] = (
                MISSING_MARKER
                if talk_filename in cleared
                else talks[talk_filename].get("pptx_path", MISSING_MARKER)
            )
        if deck["artifact_role"] == ROLE_COPY:
            # The writer validates copies against the refreshed catalog.
            copy_records.append(mutation)
        else:
            mutations.append(mutation)
    return decks, mutations + copy_records, artifacts


def execute(
    value: str | Path,
    *,
    extraction: Path,
    selected_decks: Sequence[str] = (),
    artifact_dir: str = DEFAULT_ARTIFACT_DIR,
    dry_run: bool = False,
) -> dict[str, Any]:
    relative_artifact_dir = _safe_artifact_dir(artifact_dir)
    results, incomplete = _load_extraction_results(extraction)
    vault_root, database_path = resolve_input(value)
    snapshot = snapshot_tracking_database(database_path)
    database = decode_json_object(snapshot)
    try:
        assessment = assess_tracking_database(database)
    except TrackingDatabaseError as exc:
        raise TrackingDatabaseIOError(
            "tracking database owner assessment failed",
            reason_code="owner_assessment_failed",
        ) from exc
    if not assessment.usable:
        raise TrackingDatabaseIOError(
            "tracking database has no usable legacy/current owner state",
            reason_code="owner_state_unusable",
        )
    source_root = resolve_pptx_source_dir(database, vault_root=vault_root)
    # The classifier's own verdict, observed against the same source root the decks
    # are read from, so this never re-derives which rows are stale.
    selected_keys = {deck_locator_key(path, source_root) for path in selected_decks}
    classifications = classify_catalog(
        database,
        vault_root=vault_root,
        pptx_source_dir=source_root,
        select_deck=(
            (lambda path: deck_locator_key(path, source_root) in selected_keys)
            if selected_decks
            else None
        ),
    )
    needs_refresh = {
        row["pptx_path"] for row in classifications if row["needs_extraction"]
    }
    dataless_rows = {
        deck_locator_key(row["pptx_path"], source_root): row
        for row in classifications
        if row.get("reason_code") == ARTIFACT_DATALESS
    }
    findings: list[dict[str, Any]] = []
    decks, mutations, artifacts = plan_decks(
        database,
        results,
        source_root=source_root,
        selected_decks=selected_decks,
        artifact_dir=relative_artifact_dir,
        needs_refresh=needs_refresh,
        vault_root=vault_root,
        attestation_findings=findings,
        dataless_rows=dataless_rows,
    )
    written = (
        []
        if dry_run
        else [
            path
            for path, content in artifacts.items()
            if _write_artifact(vault_root, path, content)
        ]
    )
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "ok": True,
        "database_path": str(snapshot.path),
        "sha256": snapshot.sha256,
        "dry_run": dry_run,
        "incomplete_reason_codes": incomplete,
        "artifacts_planned": sorted(artifacts),
        "artifacts_written": sorted(written),
        "decks": decks,
        **({"attestation_findings": findings} if findings else {}),
        "mutation_plan": {
            "schema_version": MUTATION_PLAN_SCHEMA_VERSION,
            "mutations": mutations,
        },
    }


def _error(code: str, message: str) -> int:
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
    print(f"catalog-pptx-deck failed: {message}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Plan the catalog entry for a new deck, or a fresh receipt for a "
            "cataloged one."
        )
    )
    parser.add_argument("vault", type=Path)
    parser.add_argument("--extraction", type=Path, required=True)
    parser.add_argument("--deck", action="append", default=[])
    parser.add_argument("--artifact-dir", default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = execute(
            args.vault,
            extraction=args.extraction,
            selected_decks=args.deck,
            artifact_dir=args.artifact_dir,
            dry_run=args.dry_run,
        )
    except CatalogInputError as exc:
        return _error("extraction_input_invalid", str(exc))
    except ArtifactWriteRefused as exc:
        return _error("artifact_write_refused", str(exc))
    except TrackingDatabaseIOError as exc:
        # Never echo the exception: decoder messages carry the host database path and
        # the rejected value. Route the typed reason through the closed vocabulary.
        code, message = DATABASE_READ_DIAGNOSTICS.get(
            exc.reason_code, DATABASE_READ_FALLBACK
        )
        return _error(code, message)
    except OSError as exc:
        return _error(
            "artifact_write_failed",
            f"cannot write the extraction artifact: {exc}; fix the vault folder's "
            "permissions or free up the disk, then re-run",
        )
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
