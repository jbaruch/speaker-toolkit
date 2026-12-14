#!/usr/bin/env python3
"""Apply typed, expectation-bound owner mutations to tracking-database.json.

The default mode is a dry run.  ``--apply`` requires ``--expected-sha256`` from
that dry run (or the literal ``missing`` for initialization).  Every operation
declares the exact record or field value it expects, so a reviewed plan cannot
silently target a different logical state even when its file hash is current.
"""

from __future__ import annotations

import argparse
import copy
from datetime import date
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping, NoReturn

from tracking_database import (
    MUTATION_PLAN_SCHEMA_VERSION,
    CLARIFICATION_COUNTED_RUNS_FIELD,
    CONFIG_RECORD_SCHEMA_VERSION,
    CONFIRMED_INTENT_OPTIONAL_FIELDS,
    CONFIRMED_INTENT_RECORD_SCHEMA_VERSION,
    CONFIRMED_INTENT_REQUIRED_FIELDS as OWNER_CONFIRMED_INTENT_REQUIRED_FIELDS,
    IMPROVEMENT_GOAL_RECORD_SCHEMA_VERSION,
    IMPROVEMENT_GOAL_REQUIRED_FIELDS as OWNER_IMPROVEMENT_GOAL_REQUIRED_FIELDS,
    PPTX_CATALOG_RECORD_SCHEMA_VERSION,
    PPTX_CATALOG_V3_REQUIRED_FIELDS,
    PPTX_COPY_CATALOG_RECORD_SCHEMA_VERSION,
    PPTX_COPY_CATALOG_REQUIRED_FIELDS,
    validate_pptx_visual_fields,
    validate_pptx_attestation,
    replaced_attestation_indices,
    RESOURCE_RECORD_SCHEMA_VERSION,
    RESOURCE_REQUIRED_FIELDS as OWNER_RESOURCE_REQUIRED_FIELDS,
    THUMBNAIL_RECORD_SCHEMA_VERSION,
    THUMBNAIL_REQUIRED_FIELDS as OWNER_THUMBNAIL_REQUIRED_FIELDS,
    LEGACY_TALK_RECORD_SCHEMA_VERSION,
    DATE_PROVENANCE_RECORD_SCHEMA_VERSION,
    LOCAL_AUDIO_RECORD_SCHEMA_VERSION,
    MARKDOWN_DECK_RECORD_SCHEMA_VERSION,
    SOURCE_TITLE_EQUIVALENCE_RECORD_SCHEMA_VERSION,
    TALK_RECORD_SCHEMA_VERSION,
    TRACKING_DATABASE_SCHEMA_VERSION,
    TrackingDatabaseError,
    require_current_tracking_database,
    validate_date_provenance,
    validate_local_audio_declaration,
    validate_markdown_deck,
    validate_source_title_equivalence,
)
from tracking_database_io import (
    TrackingDatabaseIOError,
    commit_tracking_database,
    decode_json_object,
    decode_json_object_bytes,
    initialize_tracking_database,
    json_values_equal,
    render_json_object,
    snapshot_tracking_database,
)
from pptx_discovery_contract import (
    DEFAULT_PPTX_DIRECTORY_EXCLUSIONS,
    PptxDiscoveryContractError,
    validate_pptx_directory_exclusions,
)
from pptx_catalog_selection import observed_source_fingerprint
from pptx_catalog_assessment import (
    pptx_identity_inputs_fingerprint,
    RETIREMENT_SOURCE_REQUIRED,
    relative_deck_path,
    refers_to,
    active_attestations,
    attestation_conflicts,
    deck_claim_conflicts,
    catalog_source_digests,
    matches_catalog_original,
    source_sha256,
    linked_source,
    readable_deck_pointer,
    latest_attestations,
    attested_claims_sever_mutation,
    can_retire_deck,
    deck_locator_key,
    resolve_pptx_source_dir,
    attestation_expectations,
    plan_binding_sever,
    resolve_talk_filename,
    resolved_talk_filenames,
    talks_by_filename,
    unbound_pptx_record,
)
from pptx_talk_identity import (
    ROLE_COPY,
    binding_refusal,
    clear_pptx_identity_assessments,
)
from source_identity_matching import parse_catalog_date, pinned_provider_title
from source_alias_contract import (
    PRIOR_SOURCE_FIELDS,
    PROMOTED_SOURCE_ALIAS_SCHEMA_VERSION,
    SOURCE_ALIAS_SCHEMA_VERSION,
    SourceAliasError,
    active_identity,
    validate_alias_record,
    record_identity_token,
    source_identity_token,
)


REPORT_SCHEMA_VERSION = 1
OWNER_RECORD_SCHEMA_VERSION = CONFIRMED_INTENT_RECORD_SCHEMA_VERSION
# pptx_catalog left this shared version behind at v3, where each record binds
# its visual evidence to an extractor generation AND its talk binding to a
# proven identity assessment. Validated per kind by _apply_record_pptx against
# PPTX_CATALOG_RECORD_SCHEMA_VERSION.
if (
    len(
        {
            OWNER_RECORD_SCHEMA_VERSION,
            RESOURCE_RECORD_SCHEMA_VERSION,
            THUMBNAIL_RECORD_SCHEMA_VERSION,
        }
    )
    != 1
):
    raise RuntimeError("typed owner collection versions require per-kind validation")
MISSING_MARKER = {"$missing": True}
COLLECTION_IDENTITIES = {
    "upsert_confirmed_intent": ("confirmed_intents", "pattern"),
    "upsert_improvement_goal": ("improvement_goals", "id"),
    "upsert_resource": ("resources", "talk_slug"),
    "upsert_thumbnail": ("thumbnails", "talk_slug"),
}
PUBLISHING_TALK_FIELDS = frozenset(
    {
        "shownotes_url",
        "shownotes_published",
        "thumbnail_generated",
        "video_added_to_shownotes",
        "video_url",
        "youtube_id",
    }
)
CLARIFICATION_TALK_FIELDS = frozenset({"blind_spot_observations", "humor_postmortem"})
# Catalog-identity fields a reviewed shownotes conflict may repair. Closed on
# purpose: `scan-shownotes.py --apply` refuses review-required entries, and the
# answer is one narrow owner path, never arbitrary talk-field mutation. Source
# lanes stay with apply-source-repairs.py.
METADATA_TALK_FIELDS = frozenset({"title", "conference", "date"})
# Whether repairing a field invalidates derived analysis. Rhetoric analysis
# derives from transcript and slide content, so correcting a talk's catalog
# title or conference cannot stale it — the writer proves that rather than
# assuming it. A field that DOES invalidate belongs in the second set, and the
# writer then requires the reprocessing transition in the same plan.
METADATA_ONLY_FIELDS = frozenset({"title", "conference", "date"})
ANALYSIS_INVALIDATING_METADATA_FIELDS: frozenset[str] = frozenset()
_UNCLASSIFIED_METADATA_FIELDS = METADATA_TALK_FIELDS - (
    METADATA_ONLY_FIELDS | ANALYSIS_INVALIDATING_METADATA_FIELDS
)
if _UNCLASSIFIED_METADATA_FIELDS:
    raise RuntimeError(
        "every reviewed-metadata field must be classified metadata-only or "
        f"analysis-invalidating: {sorted(_UNCLASSIFIED_METADATA_FIELDS)}"
    )
METADATA_REPROCESS_FIELDS = frozenset({"status", "reprocess_reason"})
METADATA_REPROCESS_STATUSES = frozenset({"needs-reprocessing"})
GOAL_VERIFICATION_FIELDS = frozenset(
    {
        "status",
        "current_value",
        "last_checked",
        "checked_by",
        "verification_state",
        "verification_reasons",
    }
)
LEGACY_GOAL_VERIFICATION_FIELDS = frozenset(
    {"status", "current_value", "last_checked", "checked_by"}
)
GOAL_REQUIRED_FIELDS = OWNER_IMPROVEMENT_GOAL_REQUIRED_FIELDS | {"schema_version"}
CONFIRMED_INTENT_REQUIRED_FIELDS = OWNER_CONFIRMED_INTENT_REQUIRED_FIELDS | {
    "schema_version"
}
RESOURCE_REQUIRED_FIELDS = OWNER_RESOURCE_REQUIRED_FIELDS | {"schema_version"}
PPTX_REQUIRED_FIELDS = PPTX_CATALOG_V3_REQUIRED_FIELDS | {"schema_version"}
THUMBNAIL_REQUIRED_FIELDS = OWNER_THUMBNAIL_REQUIRED_FIELDS | {"schema_version"}


class TrackingDatabaseMutationError(ValueError):
    """A mutation plan, precondition, or database shape is invalid."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise TrackingDatabaseMutationError(f"invalid arguments: {message}")


def _strict_json_object(raw: bytes, path: Path, label: str) -> dict[str, Any]:
    try:
        return decode_json_object_bytes(
            raw,
            path,
            label=label,
        )
    except TrackingDatabaseIOError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc


def load_plan(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise TrackingDatabaseMutationError(
            f"cannot read mutation plan {path}: {exc}"
        ) from exc
    plan = _strict_json_object(raw, path, "mutation plan")
    if not json_values_equal(plan.get("schema_version"), MUTATION_PLAN_SCHEMA_VERSION):
        raise TrackingDatabaseMutationError(
            f"mutation plan schema_version must be {MUTATION_PLAN_SCHEMA_VERSION}. "
            "Regenerate the plan from current data. For PPTX identity plans, "
            "re-run the sweep with --emit-mutations."
        )
    if set(plan) != {"schema_version", "mutations"}:
        raise TrackingDatabaseMutationError(
            "mutation plan must contain only schema_version and mutations"
        )
    mutations = plan.get("mutations")
    if not isinstance(mutations, list) or not mutations:
        raise TrackingDatabaseMutationError(
            "mutation plan mutations must be a nonempty array"
        )
    if any(not isinstance(mutation, dict) for mutation in mutations):
        raise TrackingDatabaseMutationError("every mutation must be a JSON object")
    return plan


def _require_keys(
    value: dict[str, Any],
    *,
    required: set[str] | frozenset[str],
    optional: set[str] | frozenset[str] = frozenset(),
    label: str,
) -> None:
    missing = set(required) - set(value)
    unknown = set(value) - set(required) - set(optional)
    if missing:
        raise TrackingDatabaseMutationError(f"{label} is missing {sorted(missing)}")
    if unknown:
        raise TrackingDatabaseMutationError(
            f"{label} has unknown fields {sorted(unknown)}"
        )


def _nonempty(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TrackingDatabaseMutationError(f"{label} must be a nonempty string")
    if value != value.strip():
        raise TrackingDatabaseMutationError(
            f"{label} must not contain leading or trailing whitespace"
        )
    return value


def _string(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise TrackingDatabaseMutationError(f"{label} must be a string")
    return value


def _exact_integer(value: object, label: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise TrackingDatabaseMutationError(
            f"{label} must be an integer greater than or equal to {minimum}"
        )
    return value


def _iso_date(value: object, label: str) -> str:
    text = _nonempty(value, label)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise TrackingDatabaseMutationError(
            f"{label} must be an ISO-8601 calendar date"
        ) from exc
    if parsed.isoformat() != text:
        raise TrackingDatabaseMutationError(
            f"{label} must use canonical YYYY-MM-DD form"
        )
    return text


def _string_array(value: object, label: str, *, nonempty: bool = False) -> list[str]:
    if not isinstance(value, list) or (nonempty and not value):
        suffix = "a nonempty" if nonempty else "an"
        raise TrackingDatabaseMutationError(
            f"{label} must be {suffix} array of unique nonempty strings"
        )
    normalized = [
        _nonempty(item, f"{label}[{index}]") for index, item in enumerate(value)
    ]
    if len(normalized) != len(set(normalized)):
        raise TrackingDatabaseMutationError(
            f"{label} must contain unique nonempty strings"
        )
    return normalized


def _validate_record_schema(record: dict[str, Any], label: str) -> None:
    if not json_values_equal(record["schema_version"], OWNER_RECORD_SCHEMA_VERSION):
        raise TrackingDatabaseMutationError(
            f"{label}.schema_version must be exact integer "
            f"{OWNER_RECORD_SCHEMA_VERSION}"
        )


def _validate_publishing_values(values: object, label: str) -> None:
    if not isinstance(values, dict):
        raise TrackingDatabaseMutationError(f"{label} must be an object")
    for field, value in values.items():
        field_label = f"{label}.{field}"
        if field in {
            "shownotes_published",
            "thumbnail_generated",
            "video_added_to_shownotes",
        }:
            if type(value) is not bool:
                raise TrackingDatabaseMutationError(f"{field_label} must be boolean")
        elif field in {"shownotes_url", "video_url"}:
            _nonempty(value, field_label)
        elif field == "youtube_id":
            video_id = _nonempty(value, field_label)
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) is None:
                raise TrackingDatabaseMutationError(
                    f"{field_label} must be an 11-character YouTube ID"
                )


def _validate_clarification_values(values: object, label: str) -> None:
    if not isinstance(values, dict):
        raise TrackingDatabaseMutationError(f"{label} must be an object")
    for field, value in values.items():
        if field not in CLARIFICATION_TALK_FIELDS:
            continue
        if not isinstance(value, (dict, list)):
            raise TrackingDatabaseMutationError(
                f"{label}.{field} must be a JSON object or array"
            )


def _validate_goal_verification_values(values: object, label: str) -> None:
    if not isinstance(values, dict):
        raise TrackingDatabaseMutationError(f"{label} must be an object")
    for field, value in values.items():
        field_label = f"{label}.{field}"
        if field == "status":
            status = _nonempty(value, field_label)
            if status not in (
                "active",
                "improving",
                "achieved",
                "stalled",
                "regressed",
                "retired",
            ):
                raise TrackingDatabaseMutationError(f"{field_label} is unsupported")
        if field == "current_value":
            _string(value, field_label)
        elif field == "last_checked" and value is not None:
            _iso_date(value, field_label)
        elif field == "checked_by" and value is not None:
            _nonempty(value, field_label)
        elif field == "verification_state":
            state = _nonempty(value, field_label)
            if state not in (
                "pending",
                "current",
                "needs_rebaseline",
                "unverifiable",
            ):
                raise TrackingDatabaseMutationError(f"{field_label} is unsupported")
        elif field == "verification_reasons":
            _string_array(value, field_label)


def _expect_value(
    *,
    exists: bool,
    actual: object,
    expected: object,
    label: str,
) -> None:
    if json_values_equal(expected, MISSING_MARKER):
        if exists:
            raise TrackingDatabaseMutationError(
                f"{label} expected a missing value, found {actual!r}"
            )
        return
    if not exists or not json_values_equal(actual, expected):
        found = actual if exists else MISSING_MARKER
        raise TrackingDatabaseMutationError(
            f"{label} precondition failed: expected {expected!r}, found {found!r}"
        )


def _collection(
    database: dict[str, Any],
    key: str,
) -> list[dict[str, Any]]:
    value = database.setdefault(key, [])
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise TrackingDatabaseMutationError(
            f"database {key} must be an array of objects"
        )
    return value


def _find_unique_record(
    records: list[dict[str, Any]],
    identity_field: str,
    identity: str,
    *,
    label: str,
    matches_identity: Callable[[object, str], bool] | None = None,
) -> tuple[int | None, dict[str, Any] | None]:
    matches = [
        (index, record)
        for index, record in enumerate(records)
        if record.get(identity_field) == identity
    ]
    if not matches and matches_identity is not None:
        matches = [
            (index, record)
            for index, record in enumerate(records)
            if matches_identity(record.get(identity_field), identity)
        ]
    if len(matches) > 1:
        raise TrackingDatabaseMutationError(
            f"{label} repeats {identity_field} {identity!r}; repair duplicates first"
        )
    return matches[0] if matches else (None, None)


def _record_change(
    changes: list[dict[str, Any]],
    *,
    kind: str,
    identity: str,
    before: object,
    after: object,
) -> None:
    if json_values_equal(before, after):
        return
    changes.append(
        {
            "kind": kind,
            "identity": identity,
            "before": copy.deepcopy(before),
            "after": copy.deepcopy(after),
        }
    )


def _validate_collection_record(kind: str, record: dict[str, Any]) -> None:
    if kind == "upsert_confirmed_intent":
        label = "confirmed-intent record"
        _require_keys(
            record,
            required=CONFIRMED_INTENT_REQUIRED_FIELDS,
            optional=CONFIRMED_INTENT_OPTIONAL_FIELDS,
            label=label,
        )
        _validate_record_schema(record, label)
        _nonempty(record["pattern"], f"{label}.pattern")
        _nonempty(record["intent"], f"{label}.intent")
        _nonempty(record["rule"], f"{label}.rule")
        _string(record["note"], f"{label}.note")
        if "confirmed_date" in record:
            _iso_date(record["confirmed_date"], f"{label}.confirmed_date")
        provenance_fields = [
            field
            for field in ("talk", "source_talk", "source_talks")
            if field in record
        ]
        if len(provenance_fields) > 1:
            raise TrackingDatabaseMutationError(
                f"{label} may use only one of talk, source_talk, or source_talks"
            )
        for field in ("talk", "source_talk"):
            if field in record:
                _nonempty(record[field], f"{label}.{field}")
        for field in ("source_talks", "retrofit_targets"):
            if field in record:
                _string_array(record[field], f"{label}.{field}", nonempty=True)
    elif kind == "upsert_improvement_goal":
        label = "improvement-goal record"
        _require_keys(record, required=GOAL_REQUIRED_FIELDS, label=label)
        if not json_values_equal(
            record["schema_version"],
            IMPROVEMENT_GOAL_RECORD_SCHEMA_VERSION,
        ):
            raise TrackingDatabaseMutationError(
                f"{label}.schema_version must be exact integer "
                f"{IMPROVEMENT_GOAL_RECORD_SCHEMA_VERSION}"
            )
        for field in (
            "id",
            "issue",
            "metric",
            "baseline_value",
            "target",
            "set_by",
        ):
            _nonempty(record[field], f"{label}.{field}")
        _iso_date(record["set_date"], f"{label}.set_date")
        kind_value = _nonempty(record["kind"], f"{label}.kind")
        if kind_value not in ("antipattern", "underuse", "pacing", "other"):
            raise TrackingDatabaseMutationError(
                f"{label}.kind must be antipattern, underuse, pacing, or other"
            )
        antipattern_id = record["antipattern_id"]
        if kind_value == "antipattern":
            _nonempty(antipattern_id, f"{label}.antipattern_id")
        elif antipattern_id is not None:
            raise TrackingDatabaseMutationError(
                f"{label}.antipattern_id must be null unless kind is antipattern"
            )
        status = _nonempty(record["status"], f"{label}.status")
        if status not in (
            "active",
            "improving",
            "achieved",
            "stalled",
            "regressed",
            "retired",
        ):
            raise TrackingDatabaseMutationError(f"{label}.status is unsupported")
        _string(record["current_value"], f"{label}.current_value")
        for field in ("last_checked", "checked_by", "supersedes_goal_id"):
            value = record[field]
            if value is not None:
                if field == "last_checked":
                    _iso_date(value, f"{label}.{field}")
                else:
                    _nonempty(value, f"{label}.{field}")
        if (record["last_checked"] is None) != (record["checked_by"] is None):
            raise TrackingDatabaseMutationError(
                f"{label}.last_checked and checked_by must both be null or both set"
            )
        verification_state = _nonempty(
            record["verification_state"],
            f"{label}.verification_state",
        )
        if verification_state not in (
            "pending",
            "current",
            "needs_rebaseline",
            "unverifiable",
        ):
            raise TrackingDatabaseMutationError(
                f"{label}.verification_state is unsupported"
            )
        _string_array(
            record["verification_reasons"],
            f"{label}.verification_reasons",
        )
        provenance = record["baseline_provenance"]
        if not isinstance(provenance, dict):
            raise TrackingDatabaseMutationError(
                f"{label}.baseline_provenance must be an object"
            )
        _require_keys(
            provenance,
            required={"lane"},
            optional={"pattern_baseline"},
            label=f"{label}.baseline_provenance",
        )
        expected_lane = {
            "antipattern": "pattern_scoring",
            "underuse": "pattern_scoring",
            "pacing": "pacing",
            "other": "independent",
        }[kind_value]
        lane = _nonempty(
            provenance["lane"],
            f"{label}.baseline_provenance.lane",
        )
        if lane != expected_lane:
            raise TrackingDatabaseMutationError(
                f"{label}.baseline_provenance.lane must be {expected_lane!r}"
            )
        if kind_value in {"antipattern", "underuse"}:
            if not isinstance(provenance.get("pattern_baseline"), dict):
                raise TrackingDatabaseMutationError(
                    f"{label}.baseline_provenance.pattern_baseline must be an object"
                )
        elif "pattern_baseline" in provenance:
            raise TrackingDatabaseMutationError(
                f"{label}.baseline_provenance.pattern_baseline is valid only for "
                "pattern goals"
            )
    elif kind == "upsert_resource":
        label = "resource record"
        _require_keys(
            record,
            required=RESOURCE_REQUIRED_FIELDS,
            label=label,
        )
        _validate_record_schema(record, label)
        _nonempty(record["talk_slug"], f"{label}.talk_slug")
        item_count = _exact_integer(record["item_count"], f"{label}.item_count")
        breakdown = record["category_breakdown"]
        if not isinstance(breakdown, dict):
            raise TrackingDatabaseMutationError(
                f"{label}.category_breakdown must be an object"
            )
        category_total = 0
        for category, count in breakdown.items():
            _nonempty(category, f"{label}.category_breakdown key")
            category_total += _exact_integer(
                count,
                f"{label}.category_breakdown[{category!r}]",
            )
        if item_count != category_total:
            raise TrackingDatabaseMutationError(
                f"{label}.item_count must equal the category_breakdown total"
            )
    elif kind == "upsert_thumbnail":
        label = "thumbnail record"
        _require_keys(
            record,
            required=THUMBNAIL_REQUIRED_FIELDS,
            label=label,
        )
        _validate_record_schema(record, label)
        for field in (
            "talk_slug",
            "youtube_url",
            "speaker_photo_used",
            "thumbnail_path",
            "shownotes_thumbnail_path",
        ):
            _nonempty(record[field], f"{label}.{field}")
        _exact_integer(
            record["source_slide_num"], f"{label}.source_slide_num", minimum=1
        )
        dimensions = _nonempty(record["dimensions"], f"{label}.dimensions")
        match = re.fullmatch(r"([1-9][0-9]*)x([1-9][0-9]*)", dimensions)
        if match is None:
            raise TrackingDatabaseMutationError(
                f"{label}.dimensions must use positive WIDTHxHEIGHT form"
            )
        _exact_integer(record["file_size_kb"], f"{label}.file_size_kb")
        _iso_date(record["created_at"], f"{label}.created_at")
        if type(record["approved"]) is not bool:
            raise TrackingDatabaseMutationError(f"{label}.approved must be boolean")


def _refuse_intent_change_under_active_claims(
    database: dict[str, Any], *, index: int
) -> None:
    """Freeze confirmed_intents while any queue claim is active.

    A claim hands its workers the intents to score under, and an idempotent replay
    rereads the live collection. Refusing a change until every claim is persisted or
    recovered keeps a replay handing out the rulings the fresh claim did.
    """
    active = sorted(
        str(talk.get("filename"))
        for talk in database.get("talks", [])
        if isinstance(talk, dict)
        and isinstance(talk.get("_queue_claim"), dict)
        and talk["_queue_claim"].get("state") == "claimed"
    )
    if active:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] changes confirmed_intents while queue claims are "
            f"active for {active}; persist or recover that batch first, then record "
            "the ruling and claim a new generation"
        )


def _apply_collection_upsert(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    kind = str(mutation.get("kind"))
    _require_keys(
        mutation,
        required={"kind", "expect", "record"},
        label=f"mutations[{index}]",
    )
    record = mutation["record"]
    if not isinstance(record, dict):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].record must be an object"
        )
    _validate_collection_record(kind, record)
    collection_name, identity_field = COLLECTION_IDENTITIES[kind]
    identity = _nonempty(
        record.get(identity_field), f"mutations[{index}].record.{identity_field}"
    )
    records = _collection(database, collection_name)
    record_index, current = _find_unique_record(
        records,
        identity_field,
        identity,
        label=collection_name,
    )
    _expect_value(
        exists=current is not None,
        actual=current,
        expected=mutation["expect"],
        label=f"{collection_name}[{identity!r}]",
    )
    if kind == "upsert_confirmed_intent" and not json_values_equal(current, record):
        _refuse_intent_change_under_active_claims(database, index=index)
    replacement = copy.deepcopy(record)
    before: object = current if current is not None else MISSING_MARKER
    if record_index is None:
        records.append(replacement)
    else:
        records[record_index] = replacement
    _record_change(
        changes,
        kind=kind,
        identity=identity,
        before=before,
        after=replacement,
    )


def _require_qr_code_config_object(config: dict[str, Any], *, index: int) -> None:
    """Refuse a write that leaves `publishing_process` or its `qr_code` flattened.

    generate-qr.py reads provider decisions from this object, and anything copying
    config into the profile inherits its shape, so flattening either level to prose
    makes the next QR run re-ask decisions the speaker already recorded. An absent
    section is allowed. This guards the writer only: a database already holding a
    string stays readable, so `set_config` can repair the whole parent.
    """
    if "publishing_process" not in config:
        return
    publishing_process = config["publishing_process"]
    if not isinstance(publishing_process, dict):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] leaves config.publishing_process as "
            f"{type(publishing_process).__name__}; it must be an object."
        )
    if "qr_code" in publishing_process and not isinstance(
        publishing_process["qr_code"], dict
    ):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] leaves config.publishing_process.qr_code as "
            f"{type(publishing_process['qr_code']).__name__}; it must be an object "
            "with enabled, target, slide_position and shortener."
        )


def _apply_set_config(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    _require_keys(
        mutation,
        required={"kind", "path", "expect"},
        optional={"value", "delete", "expect_pointers"},
        label=f"mutations[{index}]",
    )
    has_value = "value" in mutation
    delete = mutation.get("delete", False)
    if not isinstance(delete, bool) or has_value == delete:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] must set exactly one of value or delete:true"
        )
    if has_value and json_values_equal(mutation["value"], MISSING_MARKER):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].value cannot equal the reserved missing marker; "
            "use delete:true to remove a config field"
        )
    path = mutation["path"]
    if (
        not isinstance(path, list)
        or not path
        or any(not isinstance(part, str) or not part for part in path)
        or path[0] == "schema_version"
    ):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].path must be nonempty config keys outside schema_version"
        )
    if "expect_pointers" in mutation and path != ["pptx_source_dir"]:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].expect_pointers is only valid for the pptx_source_dir path"
        )
    if path[0] == CLARIFICATION_COUNTED_RUNS_FIELD:
        # Counted runs are authority: only run-obligations.py count-session,
        # holding the ledger lock under the session's claim, records one.
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].path config.{CLARIFICATION_COUNTED_RUNS_FIELD} is "
            "written only by run-obligations.py count-session under the session's "
            "claim; count a ledger session there"
        )
    config = database.setdefault("config", {})
    if not isinstance(config, dict):
        raise TrackingDatabaseMutationError("database config must be an object")
    parent = config
    label = "config." + ".".join(path)
    for offset, part in enumerate(path[:-1]):
        if part not in parent:
            if delete:
                _expect_value(
                    exists=False,
                    actual=None,
                    expected=mutation["expect"],
                    label=label,
                )
                return
            child = {}
            parent[part] = child
        else:
            child = parent[part]
        if not isinstance(child, dict):
            prefix = ".".join(path[: offset + 1])
            raise TrackingDatabaseMutationError(f"config.{prefix} must be an object")
        parent = child
    leaf = path[-1]
    exists = leaf in parent
    actual = parent.get(leaf)
    recovering_reserved_marker = (
        delete
        and exists
        and json_values_equal(actual, MISSING_MARKER)
        and json_values_equal(mutation["expect"], MISSING_MARKER)
    )
    if not recovering_reserved_marker:
        _expect_value(
            exists=exists,
            actual=actual,
            expected=mutation["expect"],
            label=label,
        )
    before: object = actual if exists else MISSING_MARKER
    if delete:
        parent.pop(leaf, None)
        after: object = MISSING_MARKER
    else:
        after = copy.deepcopy(mutation["value"])
        parent[leaf] = after
    if path[0] == "publishing_process":
        _require_qr_code_config_object(config, index=index)
    if recovering_reserved_marker:
        changes.append(
            {
                "kind": "set_config",
                "identity": ".".join(path),
                "before": copy.deepcopy(before),
                "after": copy.deepcopy(after),
                "before_exists": True,
                "after_exists": False,
            }
        )
        return
    _record_change(
        changes,
        kind="set_config",
        identity=".".join(path),
        before=before,
        after=after,
    )


def _talk_by_filename(
    database: dict[str, Any],
    filename: object,
) -> dict[str, Any]:
    identity = _nonempty(filename, "talk filename")
    talks = _collection(database, "talks")
    _, talk = _find_unique_record(talks, "filename", identity, label="talks")
    if talk is None:
        raise TrackingDatabaseMutationError(f"talk {identity!r} does not exist")
    return talk


def _apply_record_patch(
    record: dict[str, Any],
    *,
    expect: object,
    set_values: object,
    allowed_fields: frozenset[str],
    label: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if (
        not isinstance(expect, dict)
        or not isinstance(set_values, dict)
        or not set_values
    ):
        raise TrackingDatabaseMutationError(
            f"{label} expect/set must be nonempty objects"
        )
    if set(set_values) - allowed_fields:
        raise TrackingDatabaseMutationError(
            f"{label} set has unsupported fields {sorted(set(set_values) - allowed_fields)}"
        )
    if set(expect) != set(set_values):
        raise TrackingDatabaseMutationError(
            f"{label} expect must cover exactly the fields being changed"
        )
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for field, value in set_values.items():
        exists = field in record
        actual = record.get(field)
        _expect_value(
            exists=exists,
            actual=actual,
            expected=expect[field],
            label=f"{label}.{field}",
        )
        before[field] = copy.deepcopy(actual) if exists else MISSING_MARKER
        record[field] = copy.deepcopy(value)
        after[field] = copy.deepcopy(value)
    return before, after


def _require_current_talk_record(
    talk: dict[str, Any],
    *,
    filename: str,
) -> None:
    version = talk.get("schema_version")
    if type(version) is not int or version != TALK_RECORD_SCHEMA_VERSION:
        raise TrackingDatabaseMutationError(
            f"talks[{filename!r}].schema_version must be exact current talk "
            f"schema {TALK_RECORD_SCHEMA_VERSION} before this mutation"
        )


def _require_readable_talk_record(
    talk: dict[str, Any],
    *,
    filename: str,
) -> None:
    """Accept any talk generation the database assessment can read.

    The current-generation gate exists for mutations that assume the current
    record shape. A catalog-identity repair assumes nothing about it: it reads
    and writes `title`, `conference`, or `date`, none of which any talk-record
    version has changed. Holding those repairs to the current generation locks
    the correction out of every legacy record — and a legacy record cannot be
    migrated forward, because the generations between carry analysis a migration
    is forbidden to fabricate. The record would have to be reanalyzed to earn a
    date correction it already deserves.
    """
    version = talk.get("schema_version", LEGACY_TALK_RECORD_SCHEMA_VERSION)
    if (
        type(version) is not int
        or not LEGACY_TALK_RECORD_SCHEMA_VERSION
        <= version
        <= TALK_RECORD_SCHEMA_VERSION
    ):
        raise TrackingDatabaseMutationError(
            f"talks[{filename!r}].schema_version must be a readable talk schema "
            f"between {LEGACY_TALK_RECORD_SCHEMA_VERSION} and "
            f"{TALK_RECORD_SCHEMA_VERSION} before this mutation"
        )


def _apply_update_talk(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    _require_keys(
        mutation,
        required={"kind", "filename", "expect", "set"},
        label=f"mutations[{index}]",
    )
    filename = _nonempty(mutation["filename"], f"mutations[{index}].filename")
    talk = _talk_by_filename(database, filename)
    _require_current_talk_record(talk, filename=filename)
    _validate_publishing_values(mutation["set"], f"mutations[{index}].set")
    before, after = _apply_record_patch(
        talk,
        expect=mutation["expect"],
        set_values=mutation["set"],
        allowed_fields=PUBLISHING_TALK_FIELDS,
        label=f"talks[{filename!r}]",
    )
    _record_change(
        changes,
        kind="update_talk_publishing",
        identity=filename,
        before=before,
        after=after,
    )


def _apply_record_title_equivalence(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    """Append one owner-reviewed provider-title equivalence.

    The comparator cannot cross languages and cannot follow a provider rename,
    and the alternative to recording the judgment is rewriting the catalog title
    to match whatever the provider published. This writer keeps that judgment as
    reviewable data: the exact pair of titles, why it was accepted, and when.

    The ledger is its own top-level collection rather than a talk field. A talk
    record's version tracks its analysis generation, which a legacy record can
    never advance without fabricating analysis — binding an owner judgment to
    that generation made the ledger unreachable for the very records needing it.

    Appending only — an equivalence is never edited in place, so the ledger stays
    an audit trail rather than a mutable override.
    """
    _require_keys(
        mutation,
        required={"kind", "filename", "equivalence"},
        label=f"mutations[{index}]",
    )
    filename = _nonempty(mutation["filename"], f"mutations[{index}].filename")
    talk = _talk_by_filename(database, filename)
    equivalence = mutation["equivalence"]
    if not isinstance(equivalence, dict):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].equivalence must be an object"
        )
    record = dict(equivalence)
    record.setdefault("talk_filename", filename)
    record.setdefault("schema_version", SOURCE_TITLE_EQUIVALENCE_RECORD_SCHEMA_VERSION)
    if record["talk_filename"] != filename:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].equivalence.talk_filename must be {filename!r}"
        )
    try:
        validate_source_title_equivalence(
            record,
            label=f"mutations[{index}].equivalence",
        )
    except TrackingDatabaseError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc

    # Bind the approval to what the talk actually holds right now. Without this
    # a plan can pre-authorize an identity the talk does not have — a title it
    # might be renamed to later, or another video's — and that record would sit
    # dormant until the catalog drifted onto it, suppressing the wrong-delivery
    # gate for a pair no owner ever compared.
    identity = talk.get("source_identity")
    if not isinstance(identity, dict):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] cannot approve a title for {filename!r}: the "
            f"talk has no source_identity to compare against"
        )
    for field, observed, label in (
        ("catalog_title", talk.get("title"), "catalog title"),
        ("provider_title", identity.get("title"), "recorded provider title"),
    ):
        if not isinstance(observed, str) or pinned_provider_title(
            observed
        ) != pinned_provider_title(record[field]):
            raise TrackingDatabaseMutationError(
                f"mutations[{index}].equivalence.{field} does not match the "
                f"talk's current {label} on {filename!r}"
            )
    if identity.get("video_id") != record["video_id"]:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].equivalence.video_id does not match the "
            f"recorded source identity on {filename!r}"
        )

    existing = database.get("source_title_equivalences", [])
    if not isinstance(existing, list):
        raise TrackingDatabaseMutationError(
            "source_title_equivalences must be an array"
        )
    # The duplicate predicate is the reader's identity, canonicalized the same
    # way: talk, video, catalog title, and provider title together. Matching on
    # fewer fields would reject a newly reviewed approval for a retitled catalog
    # entry — the reader stopped honoring the old record at that point, so
    # refusing the new one leaves the talk gated with no way to restore it.
    pinned = pinned_provider_title(record["provider_title"])
    pinned_catalog = pinned_provider_title(record["catalog_title"])
    for recorded in existing:
        if (
            isinstance(recorded, dict)
            and recorded.get("talk_filename") == filename
            and recorded.get("video_id") == record["video_id"]
            and isinstance(recorded.get("provider_title"), str)
            and isinstance(recorded.get("catalog_title"), str)
            and pinned_provider_title(recorded["provider_title"]) == pinned
            and pinned_provider_title(recorded["catalog_title"]) == pinned_catalog
        ):
            raise TrackingDatabaseMutationError(
                f"mutations[{index}] duplicates an equivalence already recorded "
                f"for video {record['video_id']!r} on {filename!r}"
            )
    database["source_title_equivalences"] = [*existing, record]
    _record_change(
        changes,
        kind="record_source_title_equivalence",
        identity=filename,
        before={"source_title_equivalences": len(existing)},
        after={"source_title_equivalences": len(existing) + 1},
    )


def _require_alias_delivery(
    talk: dict[str, Any], record: dict[str, Any], *, label: str
) -> None:
    if (
        talk.get("title") != record["catalog_title"]
        or talk.get("conference") != record["event"]["conference"]
    ):
        raise TrackingDatabaseMutationError(
            f"{label}: reviewed catalog identity disagrees with this talk"
        )
    catalog_date = talk.get("date")
    event_date = record["event"]["date"]
    if not isinstance(catalog_date, str) or catalog_date not in {
        event_date,
        event_date[:4],
    }:
        raise TrackingDatabaseMutationError(
            f"{label}: independent event date disagrees with this delivery"
        )


def _require_inactive_alias_owner(talk: dict[str, Any], *, label: str) -> None:
    claim = talk.get("_queue_claim")
    if talk.get("status") == "reprocessing-inflight" or (
        isinstance(claim, dict) and claim.get("state") == "claimed"
    ):
        raise TrackingDatabaseMutationError(
            f"{label}: cannot change an active claim's identity ledger"
        )


def _reviewed_alias_record(mutation: dict[str, Any], *, label: str) -> dict[str, Any]:
    record = mutation["record"]
    try:
        validate_alias_record(record, label=f"{label}.record")
    except SourceAliasError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc
    if record["schema_version"] != SOURCE_ALIAS_SCHEMA_VERSION:
        raise TrackingDatabaseMutationError(
            f"{label}: submit a reviewed v1 decision; only promotion constructs history"
        )
    return record


def _apply_record_source_alias(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    """Append a reviewed inactive identity without changing talk evidence."""
    label = f"mutations[{index}]"
    _require_keys(mutation, required={"kind", "record", "expect"}, label=label)
    record = _reviewed_alias_record(mutation, label=label)
    filename = record["talk_filename"]
    talk = _talk_by_filename(database, filename)
    _require_readable_talk_record(talk, filename=filename)
    _require_inactive_alias_owner(talk, label=label)
    expected = mutation["expect"]
    if not isinstance(expected, dict):
        raise TrackingDatabaseMutationError(f"{label}.expect must be an object")
    _require_keys(
        expected,
        required={"video_url", "youtube_id", "source_rejections", "source_aliases"},
        label=f"{label}.expect",
    )
    for field in ("video_url", "youtube_id", "source_rejections", "source_aliases"):
        container = database if field == "source_aliases" else talk
        _expect_value(
            exists=field in container,
            actual=container.get(field),
            expected=expected[field],
            label=f"{label}.expect.{field}",
        )
    if active_identity(talk) != record["canonical"]["video_id"]:
        raise TrackingDatabaseMutationError(
            f"{label}: canonical evidence is not the talk's current source"
        )
    _require_alias_delivery(talk, record, label=label)
    before = database.get("source_aliases", MISSING_MARKER)
    existing = database.get("source_aliases", [])
    if any(json_values_equal(item, record) for item in existing):
        return
    database["source_aliases"] = [*existing, copy.deepcopy(record)]
    _record_change(
        changes,
        kind="record_source_alias",
        identity=filename,
        before=before,
        after=database["source_aliases"],
    )


def _apply_promote_source_alias(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    """Replace one acquisition identity and retain its exact superseded state."""
    label = f"mutations[{index}]"
    _require_keys(mutation, required={"kind", "record", "expect"}, label=label)
    record = _reviewed_alias_record(mutation, label=label)
    filename = record["talk_filename"]
    talk = _talk_by_filename(database, filename)
    _require_readable_talk_record(talk, filename=filename)
    _require_inactive_alias_owner(talk, label=label)
    expected = mutation["expect"]
    if not isinstance(expected, dict):
        raise TrackingDatabaseMutationError(f"{label}.expect must be an object")
    _require_keys(
        expected, required={"talk", "source_aliases"}, label=f"{label}.expect"
    )
    _expect_value(
        exists=True,
        actual=talk,
        expected=expected["talk"],
        label=f"{label}.expect.talk",
    )
    _expect_value(
        exists="source_aliases" in database,
        actual=database.get("source_aliases"),
        expected=expected["source_aliases"],
        label=f"{label}.expect.source_aliases",
    )
    if (
        record["relationship"] != "superseded_by_official_upload"
        or record["canonical_choice_reason"] is None
        or active_identity(talk) != record_identity_token(record["alias"])
    ):
        raise TrackingDatabaseMutationError(
            f"{label}: promotion requires the current source as alias, an official-upload relationship, and a reviewed reason"
        )
    _require_alias_delivery(talk, record, label=label)
    promoted_id = record["canonical"]["video_id"]
    if record["canonical"]["provider"] != "youtube":
        raise TrackingDatabaseMutationError(
            f"{label}: promotion writes the talk's youtube_id and supports a "
            "YouTube canonical only; record the upload as an alias instead"
        )
    promoted_token = record_identity_token(record["canonical"])
    for other in database["talks"]:
        if other["filename"] != filename and promoted_token in (
            source_identity_token(other.get("video_url")),
            other.get("youtube_id"),
        ):
            raise TrackingDatabaseMutationError(
                f"{label}: promoted source is already active on another talk; resolve ownership first"
            )
    existing = database.get("source_aliases", [])
    retired = next(
        (
            item
            for item in existing
            if record_identity_token(item["alias"]) == promoted_token
        ),
        None,
    )
    if retired is not None and retired["talk_filename"] != filename:
        raise TrackingDatabaseMutationError(
            f"{label}: promoted alias belongs to another talk; resolve ownership first"
        )
    prior_talk = copy.deepcopy(talk)
    promoted_record = {
        **copy.deepcopy(record),
        "schema_version": PROMOTED_SOURCE_ALIAS_SCHEMA_VERSION,
        "prior_state": {
            "schema_version": 1,
            **{
                field: copy.deepcopy(talk.get(field, MISSING_MARKER))
                for field in sorted(PRIOR_SOURCE_FIELDS)
            },
        },
        "retired_alias": copy.deepcopy(retired),
    }
    # Move only the newly active identity's earlier judgment into inactive
    # history. Other edges keep their compared target and resolve through the
    # old canonical's new edge, preserving the original evidence.
    database["source_aliases"] = [item for item in existing if item is not retired] + [
        promoted_record
    ]
    talk["video_url"] = record["canonical"]["url"]
    talk["youtube_id"] = promoted_id
    talk.pop("source_identity", None)
    talk["status"] = "needs-reprocessing"
    talk["reprocess_reason"] = "source_added"
    _record_change(
        changes,
        kind="promote_source_alias",
        identity=filename,
        before={"talk": prior_talk, "source_aliases": existing},
        after={
            "talk": copy.deepcopy(talk),
            "source_aliases": database["source_aliases"],
        },
    )


def _apply_record_markdown_deck(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    """Register, or re-point, the markdown deck a talk's slides come from.

    Upsert rather than append. The equivalence ledger beside it is an audit
    trail of owner judgments, so it only ever grows; a deck registration is
    current state — the repo moved, the deck was renamed — and the assessment
    refuses a second record for one talk, so appending would write a database
    no reader could resolve.

    The talk is read for existence only. Nothing here touches the talk record,
    which is the point: `TALK_RECORD_SCHEMA_VERSION` is the analysis
    generation, and the talks that need a deck registered are the legacy ones
    that can never migrate forward to a shape gate (#333). The readable-record
    check accepts every generation the assessment can read.
    """
    _require_keys(
        mutation,
        required={"kind", "filename", "expect", "deck_source_path"},
        label=f"mutations[{index}]",
    )
    filename = _nonempty(mutation["filename"], f"mutations[{index}].filename")
    talk = _talk_by_filename(database, filename)
    _require_readable_talk_record(talk, filename=filename)
    expect = mutation["expect"]
    if not isinstance(expect, dict) or set(expect) != {"deck_source_path"}:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].expect must be an object naming exactly "
            "deck_source_path"
        )
    record = {
        "schema_version": MARKDOWN_DECK_RECORD_SCHEMA_VERSION,
        "talk_filename": filename,
        "deck_source_path": mutation["deck_source_path"],
    }
    try:
        validate_markdown_deck(record, label=f"mutations[{index}]")
    except TrackingDatabaseError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc

    existing = database.get("markdown_decks", [])
    if not isinstance(existing, list):
        raise TrackingDatabaseMutationError("markdown_decks must be an array")
    replaced: object = MISSING_MARKER
    registered = False
    remaining: list[Any] = []
    for recorded in existing:
        if isinstance(recorded, dict) and recorded.get("talk_filename") == filename:
            replaced = recorded.get("deck_source_path", MISSING_MARKER)
            registered = True
            continue
        remaining.append(recorded)
    # Same optimistic precondition every other talk-touching mutation carries:
    # the plan states what it believes is registered, and a registration that
    # moved under it fails instead of being silently overwritten. `$missing`
    # is how a plan says "no deck is registered yet".
    _expect_value(
        exists=registered,
        actual=replaced,
        expected=expect["deck_source_path"],
        label=f"mutations[{index}].expect.deck_source_path",
    )
    if registered and json_values_equal(replaced, record["deck_source_path"]):
        return
    database["markdown_decks"] = [*remaining, record]
    _record_change(
        changes,
        kind="record_markdown_deck",
        identity=filename,
        before={"deck_source_path": replaced},
        after={"deck_source_path": record["deck_source_path"]},
    )


def _apply_record_date_provenance(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    """Record how one talk's delivery date was established (#430).

    The account an owner reached by checking a source is exactly the kind of
    judgment this CLI exists to persist: nothing derives it, and before this
    collection it survived only in an issue thread. The talk is read for
    existence only — nothing here touches the talk record or its `date`.

    `established_at` is stated by the plan rather than read from the clock, so
    the same plan applied twice produces the same bytes. `not_later_than` is
    optional and omitted by leaving it out of the mutation.
    Every other shape rule, including which methods may claim a delivery day,
    belongs to `validate_date_provenance` and is not restated here.
    """
    label = f"mutations[{index}]"
    _require_keys(
        mutation,
        required={
            "kind",
            "filename",
            "expect",
            "method",
            "evidence",
            "established_at",
        },
        optional={"not_later_than"},
        label=label,
    )
    filename = _nonempty(mutation["filename"], f"{label}.filename")
    talk = _talk_by_filename(database, filename)
    _require_readable_talk_record(talk, filename=filename)
    expect = mutation["expect"]
    if not isinstance(expect, dict) or set(expect) != {"method"}:
        raise TrackingDatabaseMutationError(
            f"{label}.expect must be an object naming exactly method"
        )
    record = {
        "schema_version": DATE_PROVENANCE_RECORD_SCHEMA_VERSION,
        "talk_filename": filename,
        "method": mutation["method"],
        "evidence": mutation["evidence"],
        "established_at": mutation["established_at"],
    }
    if "not_later_than" in mutation:
        record["not_later_than"] = mutation["not_later_than"]
    try:
        validate_date_provenance(
            record, label=label, talks_by_filename={filename: talk}
        )
    except TrackingDatabaseError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc

    existing = database.get("date_provenance", [])
    if not isinstance(existing, list):
        raise TrackingDatabaseMutationError("date_provenance must be an array")
    replaced: object = MISSING_MARKER
    recorded_already = False
    remaining: list[Any] = []
    for recorded in existing:
        if isinstance(recorded, dict) and recorded.get("talk_filename") == filename:
            replaced = recorded.get("method", MISSING_MARKER)
            recorded_already = True
            continue
        remaining.append(recorded)
    # The same optimistic precondition every other talk-touching mutation
    # carries: the plan states the account it believes is recorded, so an
    # account that moved under it fails instead of being overwritten. `$missing`
    # is how a plan says "nothing is recorded yet".
    _expect_value(
        exists=recorded_already,
        actual=replaced,
        expected=expect["method"],
        label=f"{label}.expect.method",
    )
    database["date_provenance"] = sorted(
        [*remaining, record],
        key=lambda entry: entry.get("talk_filename", ""),
    )
    _record_change(
        changes,
        kind="record_date_provenance",
        identity=filename,
        before={"method": replaced},
        after={"method": record["method"]},
    )


def _validate_metadata_values(values: object, label: str) -> None:
    """Every repaired catalog value is a non-empty trimmed string.

    `date` carries the extra requirement that the shared catalog-date parser can
    read it. Writing an unparseable delivery date would swap a wrong date for an
    uncheckable one: preflight would stop comparing source evidence against it
    and report `source_identity_date_uncheckable` instead of gating.
    """
    if not isinstance(values, dict):
        raise TrackingDatabaseMutationError(f"{label} must be an object")
    for field, value in values.items():
        _nonempty(value, f"{label}.{field}")
        if field == "date" and parse_catalog_date(value) is None:
            raise TrackingDatabaseMutationError(
                f"{label}.date must be YYYY or an ISO-8601 calendar date"
            )


def _apply_reviewed_metadata(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    """Install one human-reviewed shownotes catalog-conflict decision.

    `scan-shownotes.py --apply` deliberately refuses review-required entries, so
    an approved title or conference correction had no owner writer and could
    only be made by editing the database directly. This is that writer, and it
    stays narrow: a closed field set, an exact old-value precondition per field,
    and no way to reach an unrelated talk field.
    """
    _require_keys(
        mutation,
        required={"kind", "filename", "expect", "set"},
        optional={"reprocess"},
        label=f"mutations[{index}]",
    )
    filename = _nonempty(mutation["filename"], f"mutations[{index}].filename")
    talk = _talk_by_filename(database, filename)
    _require_readable_talk_record(talk, filename=filename)
    _validate_metadata_values(mutation["set"], f"mutations[{index}].set")

    set_values = mutation["set"]
    invalidating = sorted(set(set_values) & ANALYSIS_INVALIDATING_METADATA_FIELDS)
    reprocess = mutation.get("reprocess")
    if invalidating and reprocess is None:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] changes {invalidating} which invalidates derived "
            f"analysis; the same plan must carry the reprocess transition"
        )
    if not invalidating and reprocess is not None:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] is metadata-only, so it must not carry a "
            f"reprocess transition"
        )
    if reprocess is not None:
        if not isinstance(reprocess, dict):
            raise TrackingDatabaseMutationError(
                f"mutations[{index}].reprocess must be an object"
            )
        _require_keys(
            reprocess,
            required=METADATA_REPROCESS_FIELDS,
            label=f"mutations[{index}].reprocess",
        )
        status = _nonempty(reprocess["status"], f"mutations[{index}].reprocess.status")
        if status not in METADATA_REPROCESS_STATUSES:
            raise TrackingDatabaseMutationError(
                f"mutations[{index}].reprocess.status must be one of "
                f"{sorted(METADATA_REPROCESS_STATUSES)}"
            )
        _nonempty(
            reprocess["reprocess_reason"],
            f"mutations[{index}].reprocess.reprocess_reason",
        )

    before, after = _apply_record_patch(
        talk,
        expect=mutation["expect"],
        set_values=set_values,
        allowed_fields=METADATA_TALK_FIELDS,
        label=f"talks[{filename!r}]",
    )
    if reprocess is not None:
        # Atomic with the field change: a plan that repaired the value and left
        # the talk `processed` would leave stale analysis looking current.
        for field in sorted(METADATA_REPROCESS_FIELDS):
            before[field] = talk.get(field, MISSING_MARKER)
            talk[field] = reprocess[field]
            after[field] = reprocess[field]
    _record_change(
        changes,
        kind="apply_reviewed_metadata",
        identity=filename,
        before=before,
        after=after,
    )


def _apply_update_talk_clarification(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    _require_keys(
        mutation,
        required={"kind", "filename", "expect", "set"},
        label=f"mutations[{index}]",
    )
    filename = _nonempty(mutation["filename"], f"mutations[{index}].filename")
    talk = _talk_by_filename(database, filename)
    _require_current_talk_record(talk, filename=filename)
    _validate_clarification_values(mutation["set"], f"mutations[{index}].set")
    before, after = _apply_record_patch(
        talk,
        expect=mutation["expect"],
        set_values=mutation["set"],
        allowed_fields=CLARIFICATION_TALK_FIELDS,
        label=f"talks[{filename!r}]",
    )
    _record_change(
        changes,
        kind="update_talk_clarification",
        identity=filename,
        before=before,
        after=after,
    )


def _apply_goal_verification(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    _require_keys(
        mutation,
        required={"kind", "id", "expect", "set"},
        label=f"mutations[{index}]",
    )
    identity = _nonempty(mutation["id"], f"mutations[{index}].id")
    goals = _collection(database, "improvement_goals")
    _, goal = _find_unique_record(goals, "id", identity, label="improvement_goals")
    if goal is None:
        raise TrackingDatabaseMutationError(
            f"improvement goal {identity!r} does not exist"
        )
    goal_version = goal.get("schema_version")
    goal_kind = goal.get("kind")
    if goal_version == 1:
        if goal_kind in {"antipattern", "underuse"}:
            raise TrackingDatabaseMutationError(
                f"improvement goal {identity!r} is a historical schema-v1 "
                f"{goal_kind} goal; skip and report it instead of partially "
                "upgrading it"
            )
        allowed_fields = LEGACY_GOAL_VERIFICATION_FIELDS
    elif goal_version == IMPROVEMENT_GOAL_RECORD_SCHEMA_VERSION:
        allowed_fields = GOAL_VERIFICATION_FIELDS
    else:
        raise TrackingDatabaseMutationError(
            f"improvement goal {identity!r} has unsupported schema_version "
            f"{goal_version!r}"
        )
    _validate_goal_verification_values(
        mutation["set"],
        f"mutations[{index}].set",
    )
    before, after = _apply_record_patch(
        goal,
        expect=mutation["expect"],
        set_values=mutation["set"],
        allowed_fields=allowed_fields,
        label=f"improvement_goals[{identity!r}]",
    )
    _record_change(
        changes,
        kind="patch_improvement_goal_verification",
        identity=identity,
        before=before,
        after=after,
    )


def _apply_retire_improvement_goal(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    _require_keys(
        mutation,
        required={"kind", "id", "expect"},
        label=f"mutations[{index}]",
    )
    identity = _nonempty(mutation["id"], f"mutations[{index}].id")
    expected = mutation["expect"]
    if not isinstance(expected, dict):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].expect must be the complete expected goal record"
        )
    goals = _collection(database, "improvement_goals")
    _, goal = _find_unique_record(goals, "id", identity, label="improvement_goals")
    if goal is None:
        raise TrackingDatabaseMutationError(
            f"improvement goal {identity!r} does not exist"
        )
    _expect_value(
        exists=True,
        actual=goal,
        expected=expected,
        label=f"improvement_goals[{identity!r}]",
    )
    if "status" not in goal:
        raise TrackingDatabaseMutationError(
            f"improvement_goals[{identity!r}] has no status field to retire"
        )
    before = copy.deepcopy(goal)
    goal["status"] = "retired"
    _record_change(
        changes,
        kind="retire_improvement_goal",
        identity=identity,
        before=before,
        after=goal,
    )


def _apply_sever_pptx_talk_binding(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
    source: object,
) -> None:
    """Break a talk binding nothing proved, on BOTH sides, in one step.

    A binding is a pair. The catalog row names a talk, and the talk names the
    deck back through its own `pptx_path`. `record_pptx` writes the talk side
    on a match and never clears it, so before this there was no way to undo
    one: `sweep-pptx-talk-identity.py` could prove a binding wrong and nothing
    could act on the proof.

    Both sides move together because severing one is worse than severing
    neither. Clearing only the catalog row leaves the talk still naming the
    deck, and every reader that resolves a talk's slides through
    `talks[].pptx_path` keeps drawing evidence from it — the exact failure
    #176 exists to stop, now with the audit trail saying it was handled.

    This does not decide anything. The assessment decides; `--emit-mutations`
    on the sweep writes the plan; the owner reviews it. This is the writer that
    applies a decision already made, which is why it takes exact-old-value
    preconditions on both sides rather than a filename and a promise.

    The catalog row survives, unbound: the deck still exists and the catalog
    still knows about it. Only the claim that it belongs to this talk goes.
    """
    _require_keys(
        mutation,
        required={"kind", "pptx_path", "expect", "expect_talk_pptx_path"},
        optional={"clear_sibling_pptx_paths"},
        label=f"mutations[{index}]",
    )
    pptx_path = _nonempty(mutation["pptx_path"], f"mutations[{index}].pptx_path")
    records = _collection(database, "pptx_catalog")
    record_index, current = _find_unique_record(
        records,
        "pptx_path",
        pptx_path,
        label="pptx_catalog",
    )
    if current is None or record_index is None:
        raise TrackingDatabaseMutationError(
            f"pptx_catalog[{pptx_path!r}] does not exist; a binding that is not "
            "stored cannot be severed"
        )
    _expect_value(
        exists=True,
        actual=current,
        expected=mutation["expect"],
        label=f"pptx_catalog[{pptx_path!r}]",
    )
    talk_filename = current.get("talk_filename")
    if talk_filename is None:
        raise TrackingDatabaseMutationError(
            f"pptx_catalog[{pptx_path!r}] binds no talk; severing it would "
            "report work that did not happen"
        )
    talk_filename = _nonempty(
        talk_filename, f"pptx_catalog[{pptx_path!r}].talk_filename"
    )

    talk = _talk_by_filename(database, talk_filename)
    _expect_value(
        exists="pptx_path" in talk,
        actual=talk.get("pptx_path"),
        expected=mutation["expect_talk_pptx_path"],
        label=f"talks[{talk_filename!r}].pptx_path",
    )

    before_record = copy.deepcopy(current)
    replacement = unbound_pptx_record(current)
    records[record_index] = replacement
    _record_change(
        changes,
        kind="sever_pptx_talk_binding",
        identity=pptx_path,
        before=before_record,
        after=replacement,
    )

    # The talk side is cleared ONLY when it names this deck. A talk can carry a
    # `pptx_path` pointing at a different, correctly-bound deck while some other
    # catalog row wrongly claims it — severing that wrong row must not destroy
    # the right binding. The precondition above still pins whatever was there;
    # this decides whether it belongs to the deck being severed.
    _clear_talk_pptx_path(talk, pptx_path, talk_filename, changes, source=source)
    # Duplicate-group records pointing at this deck are claims too; each one is
    # cleared against its own exact expectation.
    siblings = mutation.get("clear_sibling_pptx_paths", [])
    label = f"mutations[{index}].clear_sibling_pptx_paths"
    if not isinstance(siblings, list):
        raise TrackingDatabaseMutationError(f"{label} must be a list")
    if not siblings:
        return
    try:
        resolved = resolved_talk_filenames(talks_by_filename(database))
    except TrackingDatabaseIOError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc
    for position, item in enumerate(siblings):
        item_label = f"{label}[{position}]"
        if not isinstance(item, dict):
            raise TrackingDatabaseMutationError(f"{item_label} must be an object")
        _require_keys(
            item,
            required={"talk_filename", "expect_pptx_path"},
            label=item_label,
        )
        sibling_name = _nonempty(item["talk_filename"], f"{item_label}.talk_filename")
        sibling = _talk_by_filename(database, sibling_name)
        if (
            sibling_name == talk_filename
            or resolved[sibling_name] != resolved[talk_filename]
        ):
            raise TrackingDatabaseMutationError(
                f"{item_label} must name another talk in the duplicate group of {talk_filename!r}"
            )
        _expect_value(
            exists="pptx_path" in sibling,
            actual=sibling.get("pptx_path"),
            expected=item["expect_pptx_path"],
            label=f"talks[{sibling_name!r}].pptx_path",
        )
        _clear_talk_pptx_path(sibling, pptx_path, sibling_name, changes, source=source)


def _clear_talk_pptx_path(
    talk: dict[str, Any],
    pptx_path: str,
    talk_filename: str,
    changes: list[dict[str, Any]],
    *,
    source: object,
) -> None:
    pointer = talk.get("pptx_path")
    if not refers_to(pointer, pptx_path, source):
        return
    _remove_talk_pptx_path(talk, talk_filename, changes)


def _remove_talk_pptx_path(
    talk: dict[str, Any],
    talk_filename: str,
    changes: list[dict[str, Any]],
) -> None:
    pointer = talk.pop("pptx_path")
    _record_change(
        changes,
        kind="clear_talk_pptx_path",
        identity=talk_filename,
        before=pointer,
        after=MISSING_MARKER,
    )


def _apply_sever_attested_pptx_claims(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
    root: Path,
) -> None:
    label = f"mutations[{index}]"
    _require_keys(
        mutation,
        required={"kind", "pptx_path", "source_identity", "expect", "expect_pointers"},
        label=label,
    )
    path = _nonempty(mutation["pptx_path"], f"{label}.pptx_path")
    source = resolve_pptx_source_dir(database, vault_root=root)
    decisions = latest_attestations(database, source)
    decision = decisions.get(deck_locator_key(path, source))
    if decision is None:
        raise TrackingDatabaseMutationError("sever requires an active owner decision")
    records = _collection(database, "pptx_catalog")
    record_index, record = _find_unique_record(
        records,
        "pptx_path",
        path,
        label="pptx_catalog",
        matches_identity=partial(refers_to, source_root=source),
    )
    talks = talks_by_filename(database)
    resolved = resolved_talk_filenames(talks)
    conflict = next(
        (
            finding
            for finding in attestation_conflicts(
                database, resolved.get, source
            ).values()
            if decision["pptx_path"] in finding["pptx_paths"]
        ),
        None,
    )
    if conflict is not None:
        raise TrackingDatabaseMutationError(conflict["message"])
    expected = attested_claims_sever_mutation(
        decision,
        record,
        talks,
        resolved,
        source=source,
    )
    if expected is None:
        raise TrackingDatabaseMutationError("no PPTX claims remain to sever")
    for key in ("source_identity", "expect", "expect_pointers"):
        if not json_values_equal(mutation[key], expected[key]):
            raise TrackingDatabaseMutationError(f"{label}.{key} expectation failed")
    _verify_attestation_source(database, decision, root)
    if decision["talk_filename"] is None:
        _unbind_pptx_record(records, record_index, record, path, changes)
    _clear_expected_pointers(database, expected, changes)


def _unbind_pptx_record(
    records: list[dict[str, Any]],
    record_index: int | None,
    record: dict[str, Any] | None,
    path: str,
    changes: list[dict[str, Any]],
) -> None:
    if record_index is not None and record and record.get("talk_filename"):
        replacement = unbound_pptx_record(record)
        records[record_index] = replacement
        _record_change(
            changes,
            kind="sever_pptx_talk_binding",
            identity=path,
            before=record,
            after=replacement,
        )


def _clear_expected_pointers(
    database: dict[str, Any],
    expected: dict[str, Any],
    changes: list[dict[str, Any]],
) -> None:
    # The caller has checked the complete set of exact pointer expectations.
    for name in expected["expect_pointers"]:
        _remove_talk_pptx_path(_talk_by_filename(database, name), name, changes)


def _apply_clear_conflicting_pointers(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    root: Path,
) -> None:
    source = resolve_pptx_source_dir(database, vault_root=root)
    decisions = latest_attestations(database, source)
    corrections, _, _ = deck_claim_conflicts(database, decisions, source)
    for expected in corrections:
        if json_values_equal(expected, mutation):
            path = expected["pptx_path"]
            decision = decisions.get(deck_locator_key(path, source))
            if decision is not None:
                _verify_attestation_source(database, decision, root)
            _clear_expected_pointers(database, expected, changes)
            return
    raise TrackingDatabaseMutationError("conflicting PPTX pointers expectation failed")


def _record_source_fingerprint(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The deck generation this record's own extraction evidence names.

    `None` when the record carries no visual evidence yet, which is a real state
    for a freshly catalogued deck and not a defect: identity is verified BEFORE
    extraction, so a row bound at that point has no receipt to cross-check
    against. `None` SKIPS the comparison rather than failing it. What still
    holds is the requirement that the assessment carry a valid
    `source_identity` of its own, which is what refuses every v1 assessment.
    """
    evidence = record.get("visual_evidence")
    if not isinstance(evidence, Mapping):
        return None
    fingerprint = evidence.get("source_fingerprint")
    return fingerprint if isinstance(fingerprint, Mapping) else None


def _require_bound_identity_assessment(
    assessment: object,
    *,
    database: Mapping[str, Any],
    pptx_path: str,
    talk_filename: str | None,
    attestation: Mapping[str, Any] | None,
    observed_source_identity: Mapping[str, Any] | None,
    source: object,
    label: str,
) -> None:
    """Refuse a talk binding the assessment does not actually prove.

    This is the gate the whole of #176 exists for. Everything guarding deck
    evidence runs after persistence, so if an unproven binding gets written here
    nothing downstream can tell that a talk's slide counts, OCR, and pattern
    observations came from someone else's deck.

    Four things must hold together, and checking fewer is checking none: the
    assessment must be a `matched` verdict, it must be ABOUT this record's deck,
    it must name THIS record's talk, and it must be for a delivery artifact.

    A fifth now rides along: the assessment must name the deck GENERATION it
    read, and that generation must agree with the record's own extraction
    fingerprint. Owner decisions also receive a separate live byte check.
    What this catches is an internally
    inconsistent plan: the fingerprint is produced by the extractor and the
    identity by the sweep, so two independent producers disagreeing about which
    deck this row is means one of them is describing a different file. A record
    carrying no extraction evidence yet has nothing to cross-check, so the
    cross-check is SKIPPED, not failed — identity is verified before extraction,
    and demanding a receipt here would invert that order. What still holds in
    that case is that the assessment must carry a valid `source_identity` at
    all, which is what refuses every v1 assessment, none of which recorded one.

    Both endpoints are checked because an assessment binds a pair. Verifying the
    talk alone leaves the deck free: a real, correctly-decided assessment for
    deck A pasted onto deck B's record would pass every other check and bind B's
    contents to A's talk — the same defect in the other direction.
    """
    if talk_filename is None:
        if assessment is not None:
            raise TrackingDatabaseMutationError(
                f"{label} must be null on an unmatched record"
            )
        return
    refusal = binding_refusal(
        assessment,
        pptx_path=pptx_path,
        talk_filename=talk_filename,
        observed_source_identity=observed_source_identity,
        attestation=attestation,
        pptx_source_dir=source,
        resolve_evidence_talk=partial(
            resolve_talk_filename, talks_by_filename(database)
        ),
    )
    if refusal is not None:
        raise TrackingDatabaseMutationError(
            f"{label} does not authorize this binding ({refusal}); a talk "
            "binding must be proven before the deck's contents become that "
            "talk's evidence"
        )


def _apply_record_pptx(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    new_binding_paths: set[str],
    *,
    index: int,
    root: Path,
) -> None:
    _require_keys(
        mutation,
        required={"kind", "expect", "record"},
        optional={"expect_talk_pptx_path"},
        label=f"mutations[{index}]",
    )
    record = mutation["record"]
    if not isinstance(record, dict):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].record must be an object"
        )
    record_label = f"mutations[{index}].record"
    is_copy = json_values_equal(
        record.get("schema_version"), PPTX_COPY_CATALOG_RECORD_SCHEMA_VERSION
    )
    _require_keys(
        record,
        required=(PPTX_COPY_CATALOG_REQUIRED_FIELDS | {"schema_version"})
        if is_copy
        else PPTX_REQUIRED_FIELDS,
        label=record_label,
    )
    if not is_copy and not json_values_equal(
        record["schema_version"], PPTX_CATALOG_RECORD_SCHEMA_VERSION
    ):
        raise TrackingDatabaseMutationError(
            f"{record_label}.schema_version must be exact integer "
            f"{PPTX_CATALOG_RECORD_SCHEMA_VERSION} or {PPTX_COPY_CATALOG_RECORD_SCHEMA_VERSION}"
        )
    pptx_path = _nonempty(record["pptx_path"], f"{record_label}.pptx_path")
    if type(record["matched"]) is not bool:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].record.matched must be boolean"
        )
    _exact_integer(record["slide_count"], f"{record_label}.slide_count")
    # Readers tolerate malformed receipts so the writer can repair those rows.
    try:
        validate_pptx_visual_fields(record, record_label)
    except TrackingDatabaseError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc
    talk_filename = record.get("talk_filename")
    if talk_filename is not None:
        talk_filename = _nonempty(
            talk_filename, f"mutations[{index}].record.talk_filename"
        )
    if record["matched"] != (talk_filename is not None):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] matched must be true exactly when talk_filename is set"
        )
    source = resolve_pptx_source_dir(database, vault_root=root)
    decisions = latest_attestations(database, source)
    key = deck_locator_key(pptx_path, source)
    decision = decisions.get(key)
    records = _collection(database, "pptx_catalog")
    record_index, current = _find_unique_record(
        records,
        "pptx_path",
        pptx_path,
        label="pptx_catalog",
        matches_identity=partial(refers_to, source_root=source),
    )
    bound = current is not None and current.get("talk_filename") is not None
    if is_copy:
        if record["artifact_role"] != ROLE_COPY or talk_filename is not None:
            raise TrackingDatabaseMutationError(
                f"{record_label} must be an unbound copy"
            )
        fingerprint = _record_source_fingerprint(record)
        digest = source_sha256(fingerprint)
        if digest is None:
            raise TrackingDatabaseMutationError("copy source fingerprint is missing")
        if decision and decision["role"] == ROLE_COPY:
            if fingerprint != decision["source_identity"]:
                raise TrackingDatabaseMutationError(
                    "copy fingerprint differs from owner decision"
                )
        else:
            if observed_source_fingerprint(pptx_path, source) != fingerprint:
                raise TrackingDatabaseMutationError("copy source fingerprint changed")
            originals = catalog_source_digests(
                records, source, active_attestations(database)
            )
            if not matches_catalog_original(originals, fingerprint, key, bound=bound):
                raise TrackingDatabaseMutationError(
                    "copy no longer matches a cataloged source"
                )
    if decision:
        if (decision["role"] == ROLE_COPY) != is_copy:
            raise TrackingDatabaseMutationError(
                "record role conflicts with latest attestation"
            )
        _verify_attestation_source(database, decision, root)
        talks = talks_by_filename(database)
        resolve_talk = partial(resolve_talk_filename, talks)
        for conflict in attestation_conflicts(database, resolve_talk, source).values():
            if decision["pptx_path"] in conflict["pptx_paths"]:
                raise TrackingDatabaseMutationError(conflict["message"])
        name = decision["talk_filename"]
        target = resolve_talk(name) if name is not None else None
        if talk_filename != target or (name is not None and target is None):
            raise TrackingDatabaseMutationError(
                "record conflicts with latest attestation"
            )
        try:
            expectations, replaces = attestation_expectations(
                database, pptx_path, talk_filename, source=source
            )
        except (ValueError, TrackingDatabaseIOError) as exc:
            raise TrackingDatabaseMutationError(str(exc)) from exc
        if replaces:
            raise TrackingDatabaseMutationError(
                "Use attest-pptx-deck.py --replace to supersede competing owner decisions."
            )
        if "replace" in expectations:
            raise TrackingDatabaseMutationError("attested target already bound")
        prior = expectations["expect_catalog"].get("talk_filename")
        if prior and prior != talk_filename:
            raise TrackingDatabaseMutationError(
                "sever the existing binding before moving it"
            )
        if attested_claims_sever_mutation(
            decision,
            None,
            talks,
            resolved_talk_filenames(talks),
            source=source,
        ):
            raise TrackingDatabaseMutationError(
                "sever pointers outside the owner decision before recording the deck"
            )
    elif talk_filename is not None and decisions:
        talks = talks_by_filename(database)
        target = resolve_talk_filename(talks, talk_filename)
        if target is not None and any(
            selection["talk_filename"] is not None
            and resolve_talk_filename(talks, selection["talk_filename"]) == target
            for selection in active_attestations(database)
        ):
            raise TrackingDatabaseMutationError(
                "delivery has a pending owner selection for another deck"
            )
    _require_bound_identity_assessment(
        record.get("identity_assessment"),
        database=database,
        pptx_path=pptx_path,
        talk_filename=talk_filename,
        attestation=decision,
        observed_source_identity=_record_source_fingerprint(record),
        source=source,
        label=f"{record_label}.identity_assessment",
    )
    # A current delivery decision can supersede a row explicitly stored as a copy
    # after the attestation and binding checks above have passed.
    supersedes_copy = (
        decision is not None
        and current is not None
        and current.get("artifact_role") == ROLE_COPY
    )
    if talk_filename is not None and not bound and not supersedes_copy:
        # A binding move severs the same deck earlier in this atomic plan.
        # Keep that transition under the existing binding and owner checks.
        if not any(
            change["kind"] == "sever_pptx_talk_binding"
            and refers_to(change["identity"], pptx_path, source)
            for change in changes
        ):
            new_binding_paths.add(pptx_path)
    _expect_value(
        exists=current is not None,
        actual=current,
        expected=mutation["expect"],
        label=f"pptx_catalog[{pptx_path!r}]",
    )
    replacement = copy.deepcopy(record)
    before: object = current if current is not None else MISSING_MARKER
    if record_index is None:
        records.append(replacement)
    else:
        records[record_index] = replacement
    _record_change(
        changes,
        kind="record_pptx",
        identity=pptx_path,
        before=before,
        after=replacement,
    )
    if talk_filename is None:
        if "expect_talk_pptx_path" in mutation:
            raise TrackingDatabaseMutationError(
                f"mutations[{index}] unmatched record must omit expect_talk_pptx_path"
            )
        return
    if "expect_talk_pptx_path" not in mutation:
        raise TrackingDatabaseMutationError(
            f"mutations[{index}] matched record requires expect_talk_pptx_path"
        )
    talk = _talk_by_filename(database, talk_filename)
    exists = "pptx_path" in talk
    actual = talk.get("pptx_path")
    _expect_value(
        exists=exists,
        actual=actual,
        expected=mutation["expect_talk_pptx_path"],
        label=f"talks[{talk_filename!r}].pptx_path",
    )
    pointer = pptx_path
    if decision or linked_source(source):
        pointer = readable_deck_pointer(pptx_path, actual, source, root)
        if pointer is None:
            raise TrackingDatabaseMutationError(
                "no readable PPTX pointer for selected deck"
            )
    talk["pptx_path"] = pointer
    _record_change(
        changes,
        kind="match_pptx_talk",
        identity=talk_filename,
        before=actual if exists else MISSING_MARKER,
        after=pointer,
    )


def _validate_database_shape(database: dict[str, Any]) -> None:
    config = database.get("config")
    talks = database.get("talks")
    if not isinstance(config, dict):
        raise TrackingDatabaseMutationError("database config must be an object")
    if not isinstance(talks, list) or any(not isinstance(talk, dict) for talk in talks):
        raise TrackingDatabaseMutationError(
            "database talks must be an array of objects"
        )
    seen: set[str] = set()
    for index, talk in enumerate(talks):
        filename = _nonempty(talk.get("filename"), f"talks[{index}].filename")
        if filename in seen:
            raise TrackingDatabaseMutationError(
                f"database repeats talk filename {filename!r}"
            )
        seen.add(filename)


def initial_database(mutation: dict[str, Any], *, index: int) -> dict[str, Any]:
    _require_keys(
        mutation,
        required={"kind", "config"},
        label=f"mutations[{index}]",
    )
    config = mutation["config"]
    if not isinstance(config, dict):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].config must be an object"
        )
    initial_config = copy.deepcopy(config)
    if "schema_version" in initial_config and not json_values_equal(
        initial_config["schema_version"],
        CONFIG_RECORD_SCHEMA_VERSION,
    ):
        raise TrackingDatabaseMutationError(
            f"mutations[{index}].config.schema_version must be exact integer "
            f"{CONFIG_RECORD_SCHEMA_VERSION}"
        )
    initial_config["schema_version"] = CONFIG_RECORD_SCHEMA_VERSION
    initial_config.setdefault(
        "pptx_directory_exclusions",
        list(DEFAULT_PPTX_DIRECTORY_EXCLUSIONS),
    )
    try:
        initial_config["pptx_directory_exclusions"] = (
            validate_pptx_directory_exclusions(
                initial_config["pptx_directory_exclusions"],
                label=(f"mutations[{index}].config.pptx_directory_exclusions"),
            )
        )
    except PptxDiscoveryContractError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc
    return {
        "schema_version": TRACKING_DATABASE_SCHEMA_VERSION,
        "config": initial_config,
        "talks": [],
        "pptx_catalog": [],
        "qr_codes": [],
        "resources": [],
        "thumbnails": [],
        "confirmed_intents": [],
        "improvement_goals": [],
    }


def _apply_declare_local_audio(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
) -> None:
    """Declare a local audio file as one talk's recording (#485).

    The declaration binds a transcript Whisper'd from that audio: the receipt's
    `media_sha256` is checked against a probe of the declared file. It never
    becomes `delivery_video` evidence. Declaring audio on an analyzed talk
    requeues it as `source_added`, the rule every source registration follows:
    the stored analysis ran without that source. A `skipped_no_sources` talk
    becomes `pending`, the claimable state of a talk that now has a source to
    process. An active claim refuses.
    `declared_at` comes from the plan, so the same plan is byte-reproducible.
    """
    label = f"mutations[{index}]"
    _require_keys(
        mutation,
        required={"kind", "filename", "expect", "audio_local_path", "declared_at"},
        optional=set(),
        label=label,
    )
    filename = _nonempty(mutation["filename"], f"{label}.filename")
    talk = _talk_by_filename(database, filename)
    _require_readable_talk_record(talk, filename=filename)
    claim = talk.get("_queue_claim")
    if talk.get("status") == "reprocessing-inflight" or (
        isinstance(claim, dict) and claim.get("state") == "claimed"
    ):
        raise TrackingDatabaseMutationError(
            f"{label}: cannot declare audio on a talk with an active queue claim; "
            "let the claim finish or recover it first"
        )
    expect = mutation["expect"]
    if not isinstance(expect, dict) or set(expect) != {"audio_local_path"}:
        raise TrackingDatabaseMutationError(
            f"{label}.expect must be an object naming exactly audio_local_path"
        )
    record = {
        "schema_version": LOCAL_AUDIO_RECORD_SCHEMA_VERSION,
        "talk_filename": filename,
        "audio_local_path": mutation["audio_local_path"],
        "declared_at": mutation["declared_at"],
    }
    try:
        validate_local_audio_declaration(
            record, label=label, talks_by_filename={filename: talk}
        )
    except TrackingDatabaseError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc
    existing = database.get("local_audio", [])
    if not isinstance(existing, list):
        raise TrackingDatabaseMutationError("local_audio must be an array")
    replaced: object = MISSING_MARKER
    recorded_already = False
    remaining: list[Any] = []
    for recorded in existing:
        if isinstance(recorded, dict) and recorded.get("talk_filename") == filename:
            replaced = recorded.get("audio_local_path", MISSING_MARKER)
            recorded_already = True
            continue
        remaining.append(recorded)
    _expect_value(
        exists=recorded_already,
        actual=replaced,
        expected=expect["audio_local_path"],
        label=f"{label}.expect.audio_local_path",
    )
    if recorded_already and replaced == record["audio_local_path"]:
        return
    database["local_audio"] = sorted(
        [*remaining, record],
        key=lambda entry: entry.get("talk_filename", ""),
    )
    prior_status = talk.get("status")
    claim = talk.get("_queue_claim")
    # A completed claim pins the talk to its result_status unless the talk is
    # deliberately requeued, so a sourceless talk the queue already closed
    # requeues the same way an analyzed one does.
    completed = isinstance(claim, dict) and claim.get("state") == "completed"
    if prior_status in {"processed", "processed_partial"} or (
        prior_status == "skipped_no_sources" and completed
    ):
        talk["status"] = "needs-reprocessing"
        talk["reprocess_reason"] = "source_added"
    elif prior_status == "skipped_no_sources":
        talk["status"] = "pending"
    _record_change(
        changes,
        kind="declare_local_audio",
        identity=filename,
        before={"audio_local_path": replaced, "status": prior_status},
        after={
            "audio_local_path": record["audio_local_path"],
            "status": talk.get("status"),
        },
    )


def _apply_pptx_attestation(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    index: int,
    root: Path,
) -> None:
    label = f"mutations[{index}]"
    record = mutation.get("record")
    source = resolve_pptx_source_dir(database, vault_root=root)
    try:
        validate_pptx_attestation(record, label=f"{label}.record")
        assert isinstance(record, dict)
        path = record["pptx_path"]
        expected, replaces = attestation_expectations(
            database,
            path,
            record.get("talk_filename"),
            source=source,
            retire=record["kind"] == "retirement",
        )
    except (ValueError, TrackingDatabaseIOError) as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc
    if expected["expect"].get("pptx_path", path) != path:
        raise TrackingDatabaseMutationError(
            "use the existing owner decision's deck locator"
        )
    _require_keys(mutation, required={"kind", "record", *expected}, label=label)
    for key, value in expected.items():
        if not json_values_equal(value, mutation[key]):
            raise TrackingDatabaseMutationError(f"{label}.{key} expectation failed")
    if replaced_attestation_indices(record.get("replaces")) != replaces:
        raise TrackingDatabaseMutationError(
            f"{label}.record.replaces expectation failed"
        )
    if any(
        json_values_equal(record, previous)
        for previous in database.get("pptx_attestations", [])
    ):
        raise TrackingDatabaseMutationError("decision already recorded")
    if record["kind"] == "retirement":
        if not can_retire_deck(
            expected["expect"],
            source,
            expected["expect_pointers"].values(),
            competing="expect_conflict" in expected,
        ):
            raise TrackingDatabaseMutationError(RETIREMENT_SOURCE_REQUIRED)
    else:
        _verify_attestation_source(database, record, root)
    severed = expected.get("sever_catalog_rows", [])
    if record["kind"] == "retirement" and not severed:
        severed = [expected["expect_catalog"]]
    if severed:
        records = _collection(database, "pptx_catalog")
        for row in severed:
            stored_path = row.get("pptx_path", path)
            record_index, current = _find_unique_record(
                records, "pptx_path", stored_path, label="pptx_catalog"
            )
            _unbind_pptx_record(records, record_index, current, stored_path, changes)
    if record["kind"] == "retirement":
        _clear_expected_pointers(database, expected, changes)
    for name in expected.get("sever_pointers", {}):
        _remove_talk_pptx_path(_talk_by_filename(database, name), name, changes)
    if "replace" in expected:
        displaced = expected["replace"]
        bindings = (
            displaced.get("catalog_rows", [])
            if "pointer_rows" in displaced
            else [displaced]
        )
        for binding in bindings:
            talks = talks_by_filename(database)
            sever = plan_binding_sever(
                binding,
                talks,
                resolved_talk_filenames(talks),
                set(),
                pptx_source_dir=source,
            )
            _apply_sever_pptx_talk_binding(
                database, sever, changes, index=index, source=source
            )
        for row in displaced.get("pointer_rows", []):
            name = row["filename"]
            _clear_talk_pptx_path(
                _talk_by_filename(database, name),
                row["pptx_path"],
                name,
                changes,
                source=source,
            )
    database.setdefault("pptx_attestations", []).append(copy.deepcopy(record))
    _record_change(
        changes,
        kind="record_pptx_attestation",
        identity=path,
        before=expected["expect"],
        after=record,
    )


def _verify_attestation_source(
    database: dict[str, Any],
    record: dict[str, Any],
    root: Path,
) -> None:
    source = resolve_pptx_source_dir(database, vault_root=root)
    path = record["pptx_path"]
    if observed_source_fingerprint(path, source) != record["source_identity"]:
        raise TrackingDatabaseMutationError(
            "attestation source_identity differs from live deck"
        )


def _clear_previous_source_pointers(
    database: dict[str, Any],
    mutation: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    previous_source: object,
    source: object,
    index: int,
) -> None:
    pointers: dict[str, str] = {}
    if not refers_to(str(previous_source), source, None):
        for name, talk in talks_by_filename(database).items():
            pointer = talk.get("pptx_path")
            relative = relative_deck_path(pointer, previous_source)
            if (
                isinstance(pointer, str)
                and relative is not None
                and relative != pointer
                and refers_to(pointer, relative, previous_source)
            ):
                pointers[name] = pointer
    _expect_value(
        exists=True,
        actual=pointers,
        expected=mutation.get("expect_pointers", {}),
        label=f"mutations[{index}].expect_pointers for pptx_source_dir",
    )
    for name in pointers:
        _remove_talk_pptx_path(_talk_by_filename(database, name), name, changes)


def build_candidate(
    database: dict[str, Any],
    mutations: list[dict[str, Any]],
    *,
    vault_root: Path | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        require_current_tracking_database(database)
    except TrackingDatabaseError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc
    candidate = copy.deepcopy(database)
    _validate_database_shape(candidate)
    identity_inputs_before = pptx_identity_inputs_fingerprint(database)
    if len(mutations) != 1 and any(
        mutation.get("kind") == "promote_source_alias" for mutation in mutations
    ):
        raise TrackingDatabaseMutationError(
            "promote_source_alias must be the plan's sole mutation; review its complete transition"
        )
    changes: list[dict[str, Any]] = []
    new_binding_paths: set[str] = set()
    root = vault_root or Path.cwd()
    if any(
        m.get("kind") == "set_config" and m.get("path") == ["pptx_source_dir"]
        for m in mutations
    ):
        sources = [
            resolve_pptx_source_dir(database, vault_root=root),
            *(
                resolve_pptx_source_dir(
                    {"config": {"pptx_source_dir": m.get("value")}}, vault_root=root
                )
                for m in mutations
                if m.get("kind") == "set_config"
                and m.get("path") == ["pptx_source_dir"]
            ),
        ]
        decisions = [
            (source, latest_attestations(database, source)) for source in sources
        ]
        for mutation in mutations:
            kind = mutation.get("kind")
            record = mutation.get("record")
            if kind in (
                "record_pptx_attestation",
                "sever_attested_pptx_claims",
                "clear_conflicting_pptx_pointers",
            ) or (
                kind == "record_pptx"
                and isinstance(record, dict)
                and isinstance(record.get("pptx_path"), str)
                and any(
                    deck_locator_key(record["pptx_path"], source) in active
                    for source, active in decisions
                )
            ):
                raise TrackingDatabaseMutationError(
                    "set pptx_source_dir in a separate plan from owner decisions and pointer cleanup"
                )
    for index, mutation in enumerate(mutations):
        kind = mutation.get("kind")
        if kind == "initialize_database":
            raise TrackingDatabaseMutationError(
                "initialize_database is valid only when the database is missing and "
                "must be the plan's sole mutation"
            )
        if kind == "set_config":
            if mutation.get("path") == ["pptx_source_dir"]:
                previous_source = resolve_pptx_source_dir(candidate, vault_root=root)
                _apply_set_config(candidate, mutation, changes, index=index)
                _clear_previous_source_pointers(
                    candidate,
                    mutation,
                    changes,
                    previous_source=previous_source,
                    source=resolve_pptx_source_dir(candidate, vault_root=root),
                    index=index,
                )
            else:
                _apply_set_config(candidate, mutation, changes, index=index)
        elif kind in COLLECTION_IDENTITIES:
            _apply_collection_upsert(candidate, mutation, changes, index=index)
        elif kind == "record_pptx_attestation":
            _apply_pptx_attestation(
                candidate, mutation, changes, index=index, root=root
            )
        elif kind == "record_pptx":
            _apply_record_pptx(
                candidate, mutation, changes, new_binding_paths, index=index, root=root
            )
        elif kind == "sever_attested_pptx_claims":
            _apply_sever_attested_pptx_claims(
                candidate, mutation, changes, index=index, root=root
            )
        elif kind == "clear_conflicting_pptx_pointers":
            _apply_clear_conflicting_pointers(candidate, mutation, changes, root)
        elif kind == "sever_pptx_talk_binding":
            _apply_sever_pptx_talk_binding(
                candidate,
                mutation,
                changes,
                index=index,
                source=resolve_pptx_source_dir(candidate, vault_root=root),
            )
        elif kind == "apply_reviewed_metadata":
            _apply_reviewed_metadata(candidate, mutation, changes, index=index)
        elif kind == "record_source_title_equivalence":
            _apply_record_title_equivalence(candidate, mutation, changes, index=index)
        elif kind == "record_source_alias":
            _apply_record_source_alias(candidate, mutation, changes, index=index)
        elif kind == "promote_source_alias":
            _apply_promote_source_alias(candidate, mutation, changes, index=index)
        elif kind == "record_markdown_deck":
            _apply_record_markdown_deck(candidate, mutation, changes, index=index)
        elif kind == "record_date_provenance":
            _apply_record_date_provenance(candidate, mutation, changes, index=index)
        elif kind == "declare_local_audio":
            _apply_declare_local_audio(candidate, mutation, changes, index=index)
        elif kind == "update_talk_publishing":
            _apply_update_talk(candidate, mutation, changes, index=index)
        elif kind == "update_talk_clarification":
            _apply_update_talk_clarification(
                candidate,
                mutation,
                changes,
                index=index,
            )
        elif kind == "patch_improvement_goal_verification":
            _apply_goal_verification(candidate, mutation, changes, index=index)
        elif kind == "retire_improvement_goal":
            _apply_retire_improvement_goal(candidate, mutation, changes, index=index)
        else:
            raise TrackingDatabaseMutationError(
                f"mutations[{index}].kind {kind!r} is unsupported"
            )
    if new_binding_paths:
        # Check the final originals so a later refresh or owner promotion
        # contributes the same bytes regardless of mutation order.
        source = resolve_pptx_source_dir(candidate, vault_root=root)
        originals = catalog_source_digests(
            candidate["pptx_catalog"], source, active_attestations(candidate)
        )
        new_keys = {deck_locator_key(path, source) for path in new_binding_paths}
        if any(len(keys) > 1 and keys & new_keys for keys in originals.values()):
            raise TrackingDatabaseMutationError("cannot bind a byte-identical copy")
    _validate_database_shape(candidate)
    if pptx_identity_inputs_fingerprint(candidate) != identity_inputs_before:
        for row, previous in clear_pptx_identity_assessments(candidate):
            _record_change(
                changes,
                kind="clear_pptx_identity_assessment",
                identity=row["pptx_path"],
                before={"identity_assessment": previous},
                after={"identity_assessment": row["identity_assessment"]},
            )
    try:
        require_current_tracking_database(candidate)
    except TrackingDatabaseError as exc:
        raise TrackingDatabaseMutationError(
            f"mutation candidate violates the tracking-database schema: {exc}"
        ) from exc
    return candidate, changes


def _validate_digest(value: str, *, flag: str = "--expected-sha256") -> None:
    if value == "missing":
        return
    if len(value) != 64 or any(
        character not in "0123456789abcdef" for character in value
    ):
        raise TrackingDatabaseMutationError(
            f"{flag} must be `missing` or 64 lowercase hexadecimal characters"
        )


def execute(
    database_path: Path,
    plan_path: Path,
    *,
    apply: bool,
    expected_sha256: str | None,
    expected_output_sha256: str | None = None,
) -> dict[str, Any]:
    plan = load_plan(plan_path)
    mutations = plan["mutations"]
    if expected_sha256 is not None:
        _validate_digest(expected_sha256)
    if apply and expected_sha256 is None:
        raise TrackingDatabaseMutationError(
            "--apply requires --expected-sha256 from the reviewed dry-run report"
        )
    alias_plan = any(
        mutation.get("kind") in {"record_source_alias", "promote_source_alias"}
        for mutation in mutations
    )
    if expected_output_sha256 is not None:
        _validate_digest(expected_output_sha256, flag="--expected-output-sha256")
        if expected_output_sha256 == "missing":
            raise TrackingDatabaseMutationError(
                "--expected-output-sha256 must be a candidate digest, not missing"
            )
    if apply and alias_plan and expected_output_sha256 is None:
        raise TrackingDatabaseMutationError(
            "alias --apply requires --expected-output-sha256 from the reviewed dry run"
        )

    initialize = (
        len(mutations) == 1 and mutations[0].get("kind") == "initialize_database"
    )
    if (
        any(mutation.get("kind") == "initialize_database" for mutation in mutations)
        and not initialize
    ):
        raise TrackingDatabaseMutationError(
            "initialize_database must be the mutation plan's sole mutation"
        )
    database_path = Path(os.path.abspath(database_path.expanduser()))
    if initialize:
        if database_path.exists() or database_path.is_symlink():
            raise TrackingDatabaseMutationError(
                f"tracking database already exists at {database_path}; use typed mutations"
            )
        if expected_sha256 not in {None, "missing"}:
            raise TrackingDatabaseMutationError(
                "initialization precondition is `missing`, not a file SHA-256"
            )
        candidate = initial_database(mutations[0], index=0)
        _validate_database_shape(candidate)
        try:
            require_current_tracking_database(candidate)
        except TrackingDatabaseError as exc:
            raise TrackingDatabaseMutationError(
                f"initial database violates the tracking-database schema: {exc}"
            ) from exc
        rendered = render_json_object(candidate)
        output_sha256 = hashlib.sha256(rendered).hexdigest()
        if (
            expected_output_sha256 is not None
            and expected_output_sha256 != output_sha256
        ):
            raise TrackingDatabaseMutationError(
                "reviewed candidate output sha256 precondition failed; repeat the dry run and review"
            )
        if apply:
            try:
                result = initialize_tracking_database(database_path, candidate)
            except TrackingDatabaseIOError as exc:
                raise TrackingDatabaseMutationError(str(exc)) from exc
            durability_state = result.durability_state
            warnings = list(result.warnings)
            database_written = result.installed
        else:
            durability_state = "dry_run"
            warnings = []
            database_written = False
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "ok": True,
            "mode": "apply" if apply else "dry-run",
            "database": str(database_path),
            "input_sha256": None,
            "input_state": "missing",
            "output_sha256": output_sha256,
            "changed": True,
            "database_written": database_written,
            "durability_state": durability_state,
            "warnings": warnings,
            "changes": [
                {
                    "kind": "initialize_database",
                    "identity": str(database_path),
                    "before": MISSING_MARKER,
                    "after": candidate,
                }
            ],
        }

    try:
        snapshot = snapshot_tracking_database(database_path)
        database = decode_json_object(snapshot)
    except TrackingDatabaseIOError as exc:
        raise TrackingDatabaseMutationError(str(exc)) from exc
    if expected_sha256 == "missing":
        raise TrackingDatabaseMutationError(
            "tracking database exists; use its dry-run input_sha256 precondition"
        )
    if expected_sha256 is not None and expected_sha256 != snapshot.sha256:
        raise TrackingDatabaseMutationError(
            f"input sha256 precondition failed: expected {expected_sha256}, "
            f"found {snapshot.sha256}"
        )
    candidate, changes = build_candidate(
        database, mutations, vault_root=database_path.parent
    )
    rendered = render_json_object(candidate) if changes else snapshot.raw
    output_sha256 = hashlib.sha256(rendered).hexdigest()
    if expected_output_sha256 is not None and expected_output_sha256 != output_sha256:
        raise TrackingDatabaseMutationError(
            "reviewed candidate output sha256 precondition failed; repeat the dry run and review"
        )
    if apply:
        try:
            result = commit_tracking_database(snapshot, rendered)
        except TrackingDatabaseIOError as exc:
            raise TrackingDatabaseMutationError(str(exc)) from exc
        database_written = result.installed
        durability_state = result.durability_state
        warnings = list(result.warnings)
        output_sha256 = result.output_sha256
    else:
        database_written = False
        durability_state = "dry_run"
        warnings = []
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "ok": True,
        "mode": "apply" if apply else "dry-run",
        "database": str(database_path),
        "input_sha256": snapshot.sha256,
        "input_state": "present",
        "output_sha256": output_sha256,
        "changed": bool(changes),
        "database_written": database_written,
        "durability_state": durability_state,
        "warnings": warnings,
        "changes": changes,
    }


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("database", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-sha256")
    parser.add_argument("--expected-output-sha256")
    try:
        args = parser.parse_args(argv)
        report = execute(
            args.database,
            args.plan,
            apply=args.apply,
            expected_sha256=args.expected_sha256,
            expected_output_sha256=args.expected_output_sha256,
        )
    except TrackingDatabaseMutationError as exc:
        print(
            json.dumps(
                {
                    "schema_version": REPORT_SCHEMA_VERSION,
                    "ok": False,
                    "error": str(exc),
                }
            )
        )
        print(f"tracking-database mutation failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
