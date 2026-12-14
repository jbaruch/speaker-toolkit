"""Tracking-database schema ownership and migration tests."""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import os
import sys
from pathlib import Path

import pytest


_SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "vault-ingress" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
# Imported at module scope for the version CONSTANTS only — parametrize
# decorators are evaluated at collection time, where the fixture does not
# exist. The fixture remains the way tests reach the module's behaviour.
_tracking_database = importlib.import_module("tracking_database")


DEFAULT_DIRECTORY_EXCLUSIONS = [
    ".venv",
    "venv",
    "node_modules",
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".tessl",
]


CURRENT_ROOT = _tracking_database.TRACKING_DATABASE_SCHEMA_VERSION


def _legacy_goal(*, goal_id: str = "legacy") -> dict:
    return {
        "id": goal_id,
        "issue": "Keep the final section unhurried",
        "kind": "pacing",
        "antipattern_id": None,
        "metric": "minutes remaining at final section",
        "baseline_value": "2 minutes",
        "target": "at least 5 minutes",
        "set_date": "2026-06-11",
        "set_by": "vault-clarification",
        "status": "active",
        "current_value": "",
        "last_checked": None,
        "checked_by": None,
    }


def _current_goal(*, goal_id: str = "current") -> dict:
    return {
        **_legacy_goal(goal_id=goal_id),
        "schema_version": 2,
        "kind": "other",
        "metric": "audience questions answered",
        "baseline_value": "3",
        "target": "5",
        "verification_state": "pending",
        "verification_reasons": [],
        "supersedes_goal_id": None,
        "baseline_provenance": {"lane": "independent"},
    }


def _legacy_talk(*, filename: str = "one.md") -> dict:
    return {
        "filename": filename,
        "status": "processed",
        "pattern_observations": {
            "source_inspection": {"transcript": "legacy-unverified"},
            "patterns_detected": [
                {
                    "pattern_id": "hook",
                    "evidence_citations": [{"source": "transcript"}],
                }
            ],
        },
        "source_rejections": [
            {
                "source_type": "video",
                "url": "https://example.test/wrong",
                "reason": "wrong delivery",
                "evidence": "title and event do not match",
                "verified_at": "2026-07-31T14:00:00-05:00",
            }
        ],
    }


def _baseline_for_claim(version: int, *, filename: str = "one.md") -> dict:
    baseline = {
        "schema_version": 2 if version >= 5 else 1,
        "as_of": "2026-07-31T12:00:00+00:00",
        "scope": "global",
        "active_batch_excluded": True,
        "excluded_filenames": [filename],
        "eligible_statuses": ["processed", "processed_partial"],
        "pattern_scoring_generation_status": "current",
        "pattern_scoring_generation_reasons": [],
        "pattern_catalog_fingerprint": "a" * 64,
        "pattern_scoring_schema_version": 5 if version >= 5 else 4,
        "scored_talk_count": 0,
        "pattern_score_sum": 0,
        "average_pattern_score": None,
    }
    if version >= 5:
        baseline.update(
            {
                "eligible_talk_count": 0,
                "opportunity_coverage_identity": None,
                "raw_score_comparison_status": "unavailable",
                "raw_score_comparison_reason": "empty_current_cohort",
            }
        )
    return baseline


def _claim_for_version(
    version: int,
    *,
    generation: int,
    state: str,
    batch_id: str,
    filename: str = "one.md",
) -> dict:
    claim = {
        "schema_version": version,
        "run_id": "schema-test",
        "batch_id": batch_id,
        "claimed_at": "2026-07-31T12:00:00+00:00",
        "previous_status": "needs-reprocessing",
        "reprocess_generation": generation,
        "state": state,
    }
    if version >= 3:
        claim.update(
            {
                "required_return_schema_version": version,
                "adherence_baseline": _baseline_for_claim(
                    version,
                    filename=filename,
                ),
            }
        )
    if state != "claimed":
        claim.update(
            {
                "released_at": "2026-07-31T13:00:00+00:00",
                "release_reason": "schema_test_closed",
            }
        )
    return claim


def _future_claim_version() -> int:
    """One above the current claim schema, so the sentinel stays in the future.

    A literal here silently stops testing anything the moment the claim schema
    reaches it — the test keeps passing while asserting that a CURRENT claim is
    unreadable, which is the opposite of its name.
    """
    import queue_claim_contract

    return queue_claim_contract.CURRENT_QUEUE_CLAIM_SCHEMA_VERSION + 1


def _legacy_database() -> dict:
    return {
        "config": {"python_path": "/opt/python"},
        "talks": [_legacy_talk()],
        "pptx_catalog": [
            {
                "pptx_path": "decks/one.pptx",
                "talk_filename": "one.md",
                "matched": True,
                "slide_count": 42,
                "visual_extracted": False,
            }
        ],
        "qr_codes": [
            {
                "talk_slug": "one",
                "target_url": "https://example.test/one",
                "shortener": "none",
                "short_path": None,
                "short_url": "https://example.test/one",
                "shortener_link_id": None,
                "qr_png_rel_path": "illustrations/one-qr.png",
                "created_at": "2026-07-01",
                "updated_at": "2026-07-01",
            }
        ],
        "resources": [
            {
                "talk_slug": "one",
                "item_count": 3,
                "category_breakdown": {"url": 3},
            }
        ],
        "thumbnails": [
            {
                "talk_slug": "one",
                "youtube_url": "https://youtube.test/watch?v=abcdefghijk",
                "source_slide_num": 7,
                "speaker_photo_used": "photos/speaker.png",
                "thumbnail_path": "illustrations/thumbnail.png",
                "shownotes_thumbnail_path": "assets/one-thumbnail.png",
                "dimensions": "1280x720",
                "file_size_kb": 512,
                "created_at": "2026-07-02",
                "approved": True,
            }
        ],
        "confirmed_intents": [
            {
                "pattern": "hook",
                "intent": "deliberate",
                "rule": "Open with the result",
                "note": "",
                "confirmed_date": "2026-07-03",
                "source_talks": ["one.md"],
            }
        ],
        "improvement_goals": [_legacy_goal(), _current_goal()],
    }


def _expected_migration(database: dict) -> dict:
    expected = copy.deepcopy(database)
    expected["schema_version"] = CURRENT_ROOT
    expected["config"]["schema_version"] = 3
    expected["config"]["pptx_directory_exclusions"] = DEFAULT_DIRECTORY_EXCLUSIONS
    for talk in expected["talks"]:
        talk.setdefault("schema_version", 1)
        for rejection in talk.get("source_rejections", []):
            rejection.setdefault("schema_version", 1)
    for collection in (
        "pptx_catalog",
        "qr_codes",
        "resources",
        "thumbnails",
        "confirmed_intents",
    ):
        for record in expected.setdefault(collection, []):
            record.setdefault("schema_version", 1)
    for goal in expected.setdefault("improvement_goals", []):
        goal.setdefault("schema_version", 1)
    for collection in (
        "talks",
        "pptx_catalog",
        "qr_codes",
        "resources",
        "thumbnails",
        "confirmed_intents",
        "improvement_goals",
    ):
        expected.setdefault(collection, [])
    return expected


def test_legacy_reader_accepts_without_mutating(tracking_database):
    database = _legacy_database()
    original = copy.deepcopy(database)

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.as_dict() == {
        "usable": True,
        "state": "legacy",
        "schema_version": 0,
        "accepted_schema_versions": sorted(
            _tracking_database.READABLE_TRACKING_DATABASE_SCHEMA_VERSIONS
        ),
        "reason_codes": [],
    }
    assert database == original


def test_future_root_is_no_usable_prior_state(tracking_database):
    assessment = tracking_database.assess_tracking_database(
        _legacy_database()
        | {"schema_version": tracking_database.TRACKING_DATABASE_SCHEMA_VERSION + 1}
    )

    assert assessment.usable is False
    assert assessment.state == "unsupported"
    assert assessment.reason_codes == ("tracking_database_schema_version_unsupported",)


def test_explicit_root_zero_is_not_implicit_legacy_state(tracking_database):
    database = _legacy_database() | {"schema_version": 0}
    original = copy.deepcopy(database)

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.usable is False
    assert assessment.reason_codes == ("tracking_database_schema_version_unsupported",)
    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.migrate_tracking_database(database)
    assert database == original


@pytest.mark.parametrize(
    ("collection", "record"),
    [
        (
            "talks",
            {
                "schema_version": _tracking_database.TALK_RECORD_SCHEMA_VERSION + 1,
                "talk_id": "future-talk",
                "pattern_observations": ["future-shape"],
            },
        ),
        (
            "pptx_catalog",
            {
                "schema_version": _tracking_database.PPTX_COPY_CATALOG_RECORD_SCHEMA_VERSION
                + 1,
                "path": "future/deck.pptx",
            },
        ),
    ],
)
def test_future_owner_shape_is_classified_before_legacy_identity_validation(
    tracking_database,
    collection,
    record,
):
    database = _legacy_database()
    database[collection] = [record]

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.usable is False
    assert assessment.reason_codes == (f"{collection}_schema_version_unsupported",)


@pytest.mark.parametrize(
    ("record_class", "reason_code"),
    [
        ("config", "config_schema_version_unsupported"),
        ("talks", "talks_schema_version_unsupported"),
        ("pptx_catalog", "pptx_catalog_schema_version_unsupported"),
        ("qr_codes", "qr_codes_schema_version_unsupported"),
        ("resources", "resources_schema_version_unsupported"),
        ("thumbnails", "thumbnails_schema_version_unsupported"),
        ("confirmed_intents", "confirmed_intents_schema_version_unsupported"),
        ("improvement_goals", "improvement_goals_schema_version_unsupported"),
        ("source_rejections", "source_rejections_schema_version_unsupported"),
    ],
)
@pytest.mark.parametrize("unsupported_version", [0, 99])
def test_explicit_sentinel_or_future_record_is_not_migrated(
    tracking_database,
    record_class,
    reason_code,
    unsupported_version,
):
    database = _legacy_database()
    if record_class == "config":
        database["config"]["schema_version"] = unsupported_version
    elif record_class == "source_rejections":
        database["talks"][0]["source_rejections"][0]["schema_version"] = (
            unsupported_version
        )
    else:
        database[record_class][0]["schema_version"] = unsupported_version

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.usable is False
    assert assessment.reason_codes == (reason_code,)
    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.migrate_tracking_database(database)


def test_future_pattern_evidence_is_no_usable_prior_state_without_mutation(
    tracking_database,
):
    database = _legacy_database()
    database["talks"][0]["pattern_observations"]["evidence_schema_version"] = 99
    before = copy.deepcopy(database)

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.usable is False
    assert assessment.reason_codes == ("pattern_evidence_schema_version_unsupported",)
    assert database == before


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda value: value.update(config=[]), "'config' must be an object"),
        (lambda value: value.update(talks={}), "'talks' must be an array"),
        (
            lambda value: value["talks"].append(_legacy_talk()),
            "duplicate talk filename",
        ),
        (
            lambda value: value["pptx_catalog"][0].update(matched=False),
            "matched must equal",
        ),
        (
            lambda value: value["resources"][0].update(item_count=2),
            "category_breakdown total",
        ),
        (
            lambda value: value["thumbnails"][0].update(speaker_photo_used=True),
            "speaker_photo_used must be a non-empty",
        ),
        (
            lambda value: value["confirmed_intents"][0].update(source_talk="one.md"),
            "may use only one",
        ),
        (
            lambda value: value["improvement_goals"][0].pop("target"),
            "missing fields",
        ),
        (
            lambda value: value["talks"][0]["source_rejections"][0].update(
                verified_at="2026-07-31"
            ),
            "timezone-aware",
        ),
    ],
)
def test_malformed_legacy_shape_fails_before_migration(
    tracking_database,
    change,
    message,
):
    database = _legacy_database()
    change(database)

    with pytest.raises(tracking_database.TrackingDatabaseError, match=message):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize(
    ("collection", "identity"),
    [
        ("talks", "filename"),
        ("pptx_catalog", "pptx_path"),
        ("qr_codes", "talk_slug"),
        ("resources", "talk_slug"),
        ("thumbnails", "talk_slug"),
        ("confirmed_intents", "pattern"),
        ("improvement_goals", "id"),
    ],
)
def test_duplicate_owner_identity_is_rejected(
    tracking_database,
    collection,
    identity,
):
    database = _legacy_database()
    database[collection].append(copy.deepcopy(database[collection][0]))

    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match=f"duplicate .*{identity}",
    ):
        tracking_database.assess_tracking_database(database)


def test_owner_migration_only_adds_owned_version_keys(tracking_database):
    database = _legacy_database()
    original = copy.deepcopy(database)

    result = tracking_database.migrate_tracking_database(database)

    assert result.changed is True
    assert result.from_schema_version == 0
    assert (
        result.to_schema_version == tracking_database.TRACKING_DATABASE_SCHEMA_VERSION
    )
    assert database == original
    assert result.database == _expected_migration(original)
    assert result.database["talks"][0]["schema_version"] == 1
    assert (
        result.database["talks"][0]["pattern_observations"]
        == original["talks"][0]["pattern_observations"]
    )
    assert result.record_counts == {
        "config": 1,
        "talks": 1,
        "pptx_catalog": 1,
        "qr_codes": 1,
        "resources": 1,
        "thumbnails": 1,
        "confirmed_intents": 1,
        "source_title_equivalences": 0,
        "improvement_goals": 1,
        "source_rejections": 1,
        "date_provenance": 0,
    }
    assert (
        tracking_database.assess_tracking_database(result.database).state == "current"
    )


def test_talk_count_excludes_nested_source_rejection_stamp(tracking_database):
    database = _legacy_database()
    database["talks"][0]["schema_version"] = 1

    result = tracking_database.migrate_tracking_database(database)

    assert result.record_counts["talks"] == 0
    assert result.record_counts["source_rejections"] == 1


@pytest.mark.parametrize("evidence_version", [1, 2])
def test_owner_migration_preserves_supported_pattern_evidence_exactly(
    tracking_database,
    evidence_version,
):
    database = _legacy_database()
    observations = database["talks"][0]["pattern_observations"]
    observations["evidence_schema_version"] = evidence_version
    observations["antipatterns_detected"] = [
        {
            "pattern_id": "wall-of-text",
            "evidence_citations": [{"source": "slides", "slide_numbers": [3]}],
        }
    ]
    before = copy.deepcopy(observations)

    migrated = tracking_database.migrate_tracking_database(database).database

    assert migrated["talks"][0]["pattern_observations"] == before


@pytest.mark.parametrize(
    "legacy_observations",
    [
        None,
        [],
        [
            {"pattern": "hook", "evidence": "opening line"},
            {"pattern": "callback", "evidence": "closing line"},
        ],
    ],
)
def test_implicit_v1_migration_preserves_legacy_observation_shapes(
    tracking_database,
    legacy_observations,
):
    database = _legacy_database()
    database["talks"][0]["pattern_observations"] = copy.deepcopy(legacy_observations)

    migrated = tracking_database.migrate_tracking_database(database).database

    assert migrated["talks"][0]["pattern_observations"] == legacy_observations
    assert migrated["talks"][0]["schema_version"] == 1


def test_future_source_identity_receipt_does_not_poison_root_migration(
    tracking_database,
):
    database = _legacy_database()
    database["talks"][0]["source_identity"] = {
        "schema_version": 99,
        "provider": "future-provider",
        "future_receipt": {"preserve": True},
    }
    before = copy.deepcopy(database["talks"][0]["source_identity"])

    migrated = tracking_database.migrate_tracking_database(database).database

    assert migrated["talks"][0]["source_identity"] == before


@pytest.mark.parametrize("current_root", [False, True])
@pytest.mark.parametrize("claim_version", [1, 2, 3, 4, 5, 6])
def test_legacy_and_current_roots_accept_supported_claim_version_boundaries(
    tracking_database,
    current_root,
    claim_version,
):
    database = _legacy_database()
    if current_root:
        database = tracking_database.migrate_tracking_database(database).database
    database["talks"][0]["status"] = "reprocessing-inflight"
    database["talks"][0]["reprocess_generation"] = 2
    database["talks"][0]["_queue_claim"] = _claim_for_version(
        claim_version,
        generation=2,
        state="claimed",
        batch_id="current",
    )
    database["talks"][0]["_queue_claim_history"] = [
        _claim_for_version(
            claim_version,
            generation=1,
            state="stale_recovered",
            batch_id="history",
        )
    ]

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.usable is True
    assert assessment.state == ("current" if current_root else "legacy")


@pytest.mark.parametrize("current_root", [False, True])
@pytest.mark.parametrize("claim_location", ["current", "history"])
@pytest.mark.parametrize(
    "malformed_claim",
    [
        {},
        {"schema_version": 0},
        {"schema_version": 3, "required_return_schema_version": 3},
        {
            "schema_version": 3,
            "required_return_schema_version": 3,
            "adherence_baseline": {},
        },
        {
            "schema_version": 4,
            "required_return_schema_version": 4,
            "adherence_baseline": {"schema_version": 2},
        },
        {
            "schema_version": 5,
            "required_return_schema_version": 5,
            "adherence_baseline": {"schema_version": 1},
        },
    ],
)
def test_legacy_and_current_roots_reject_malformed_claim_versions(
    tracking_database,
    current_root,
    claim_location,
    malformed_claim,
):
    database = _legacy_database()
    if current_root:
        database = tracking_database.migrate_tracking_database(database).database
    if claim_location == "current":
        database["talks"][0]["_queue_claim"] = copy.deepcopy(malformed_claim)
    else:
        database["talks"][0]["_queue_claim_history"] = [copy.deepcopy(malformed_claim)]

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize("current_root", [False, True])
@pytest.mark.parametrize("claim_location", ["current", "history"])
def test_future_claim_is_no_usable_state_before_old_nested_validation(
    tracking_database,
    current_root,
    claim_location,
):
    database = _legacy_database()
    if current_root:
        database = tracking_database.migrate_tracking_database(database).database
    database["talks"][0]["schema_version"] = (
        _tracking_database.TALK_RECORD_SCHEMA_VERSION
    )
    database["talks"][0]["pattern_observations"] = ["future-owned-shape"]
    future_claim = {
        "schema_version": _future_claim_version(),
        "future_identity": "not-an-old-run-id",
        "state": {"future": True},
    }
    if claim_location == "current":
        database["talks"][0]["_queue_claim"] = future_claim
        database["talks"][0]["_queue_claim_history"] = {"future_history_shape": True}
    else:
        database["talks"][0]["_queue_claim_history"] = [future_claim]

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.usable is False
    assert assessment.reason_codes == ("queue_claim_schema_version_unsupported",)


def test_future_claim_baseline_is_classified_before_known_baseline_shape(
    tracking_database,
):
    database = _legacy_database()
    database["talks"][0]["_queue_claim"] = {
        "schema_version": 5,
        "adherence_baseline": {
            "schema_version": 99,
            "future_snapshot": {"shape": "opaque"},
        },
    }

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.usable is False
    assert assessment.reason_codes == ("adherence_baseline_schema_version_unsupported",)


@pytest.mark.parametrize("current_root", [False, True])
def test_legacy_and_current_roots_reject_malformed_claim_history(
    tracking_database,
    current_root,
):
    database = _legacy_database()
    if current_root:
        database = tracking_database.migrate_tracking_database(database).database
    database["talks"][0]["_queue_claim_history"] = {}

    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match="_queue_claim_history must be an array",
    ):
        tracking_database.assess_tracking_database(database)


def test_migration_rejects_queue_invalid_open_history_record(
    tracking_database,
):
    database = _legacy_database()
    database["talks"][0]["_queue_claim_history"] = [
        _claim_for_version(
            1,
            generation=1,
            state="claimed",
            batch_id="invalid-history",
        )
    ]
    original = copy.deepcopy(database)

    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match="historical claims must be closed",
    ):
        tracking_database.migrate_tracking_database(database)

    assert database == original


def test_owner_migration_adds_absent_owned_collections(tracking_database):
    database = {"config": {}, "talks": []}

    result = tracking_database.migrate_tracking_database(database)

    for collection in (
        "pptx_catalog",
        "qr_codes",
        "resources",
        "thumbnails",
        "confirmed_intents",
        "improvement_goals",
    ):
        assert result.database[collection] == []
    assert (
        result.database["schema_version"]
        == tracking_database.TRACKING_DATABASE_SCHEMA_VERSION
    )


def test_owner_migration_preserves_mixed_historical_talk_versions(
    tracking_database,
):
    database = _legacy_database()
    database["talks"] = []
    for version in (1, 4, 5):
        talk = _legacy_talk(filename=f"v{version}.md")
        talk["schema_version"] = version
        database["talks"].append(talk)
    database["talks"].append(_legacy_talk(filename="implicit-v1.md"))

    migrated = tracking_database.migrate_tracking_database(database).database

    # v5 restamps to the weighted record shape (#299); the versions below it
    # stay preserved, which is what "mixed historical" has always meant.
    assert [talk["schema_version"] for talk in migrated["talks"]] == [
        1,
        4,
        _tracking_database.TALK_RECORD_SCHEMA_VERSION,
        1,
    ]


@pytest.mark.parametrize(
    "active_talk",
    [
        {
            **_legacy_talk(),
            "status": "reprocessing-inflight",
            "reprocess_generation": 1,
            "_queue_claim": _claim_for_version(
                1,
                generation=1,
                state="claimed",
                batch_id="active",
            ),
        },
        {
            **_legacy_talk(),
            "status": "needs-reprocessing",
            "reprocess_generation": 1,
            "_queue_claim": _claim_for_version(
                1,
                generation=1,
                state="claimed",
                batch_id="drifted",
            ),
        },
    ],
)
def test_owner_migration_rejects_active_writers(tracking_database, active_talk):
    database = _legacy_database()
    database["talks"] = [active_talk]

    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match="active queue writers",
    ):
        tracking_database.migrate_tracking_database(database)


def test_current_migration_is_idempotent_with_stable_counts(tracking_database):
    current = tracking_database.migrate_tracking_database(_legacy_database()).database

    second = tracking_database.migrate_tracking_database(current)

    assert second.changed is False
    assert second.database == current
    assert second.database is not current
    assert second.record_counts == {
        "config": 0,
        "talks": 0,
        "pptx_catalog": 0,
        "qr_codes": 0,
        "resources": 0,
        "thumbnails": 0,
        "confirmed_intents": 0,
        "improvement_goals": 0,
        "source_title_equivalences": 0,
        "source_rejections": 0,
        "date_provenance": 0,
    }


def test_current_root_config_v1_migrates_only_config(tracking_database):
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    current["config"] = {
        "schema_version": 1,
        "python_path": "/opt/python",
    }
    untouched = {
        key: copy.deepcopy(value) for key, value in current.items() if key != "config"
    }

    assessment = tracking_database.assess_tracking_database(current)
    migration = tracking_database.migrate_tracking_database(current)

    assert assessment.usable is True
    assert assessment.state == "legacy"
    assert migration.changed is True
    assert migration.from_schema_version == CURRENT_ROOT
    assert migration.to_schema_version == CURRENT_ROOT
    assert migration.record_counts["config"] == 1
    assert migration.database["config"] == {
        "schema_version": 3,
        "python_path": "/opt/python",
        "pptx_directory_exclusions": DEFAULT_DIRECTORY_EXCLUSIONS,
    }
    assert {
        key: value for key, value in migration.database.items() if key != "config"
    } == untouched

    second = tracking_database.migrate_tracking_database(migration.database)
    assert second.changed is False
    assert second.from_schema_version == CURRENT_ROOT
    assert second.to_schema_version == CURRENT_ROOT
    assert second.database == migration.database
    assert all(count == 0 for count in second.record_counts.values())


def test_config_v1_migration_preserves_valid_custom_exclusions(tracking_database):
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    current["config"] = {
        "schema_version": 1,
        "pptx_directory_exclusions": ["generated", "VendorCache"],
    }

    migration = tracking_database.migrate_tracking_database(current)

    assert migration.database["config"] == {
        "schema_version": 3,
        "pptx_directory_exclusions": ["generated", "VendorCache"],
    }


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (
            {"schema_version": 2},
            "config schema v2 requires pptx_directory_exclusions",
        ),
        (
            {
                "schema_version": 3,
                "pptx_directory_exclusions": ["venv", "VENV"],
            },
            "case-insensitive duplicate",
        ),
    ],
)
def test_current_config_v2_rejects_missing_or_malformed_exclusions(
    tracking_database,
    config,
    expected,
):
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    current["config"] = config

    with pytest.raises(tracking_database.TrackingDatabaseError, match=expected):
        tracking_database.assess_tracking_database(current)


def test_future_config_generation_fails_closed_without_poisoning_root_version(
    tracking_database,
):
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    current["config"]["schema_version"] = 4

    assessment = tracking_database.assess_tracking_database(current)

    assert assessment.usable is False
    assert assessment.schema_version == CURRENT_ROOT
    assert assessment.reason_codes == ("config_schema_version_unsupported",)
    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match="config_schema_version_unsupported",
    ):
        tracking_database.migrate_tracking_database(current)


@pytest.mark.parametrize(
    "collection",
    [
        "talks",
        "pptx_catalog",
        "qr_codes",
        "resources",
        "thumbnails",
        "confirmed_intents",
        "improvement_goals",
    ],
)
def test_current_root_requires_every_owned_collection(
    tracking_database,
    collection,
):
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    current.pop(collection)

    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match=f"requires a '{collection}' array",
    ):
        tracking_database.assess_tracking_database(current)


def test_current_root_requires_explicit_child_versions(tracking_database):
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    current["talks"][0].pop("schema_version")
    current["talks"][0]["source_rejections"][0].pop("schema_version")
    current["qr_codes"][0].pop("schema_version")

    assessment = tracking_database.assess_tracking_database(current)

    assert assessment.usable is False
    assert assessment.reason_codes == (
        "qr_codes_schema_version_missing",
        "talks_schema_version_missing",
    )
    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match="migration will refuse",
    ):
        tracking_database.require_current_tracking_database(current)


def test_require_current_routes_legacy_state_to_owner_migration(tracking_database):
    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match="migrate-tracking-database.py",
    ):
        tracking_database.require_current_tracking_database(_legacy_database())


def _write_database(path, database: dict) -> bytes:
    raw = (json.dumps(database, indent=2) + "\n").encode()
    path.write_bytes(raw)
    os.chmod(path, 0o600)
    return raw


def test_migration_dry_run_is_side_effect_free(
    migrate_tracking_database,
    tmp_path,
):
    path = tmp_path / "tracking-database.json"
    raw = _write_database(path, _legacy_database())

    report = migrate_tracking_database.execute(
        path,
        apply=False,
        expected_sha256=None,
    )

    assert path.read_bytes() == raw
    assert report["mode"] == "dry-run"
    assert report["changed"] is True
    assert report["database_written"] is False
    assert report["input_sha256"] == hashlib.sha256(raw).hexdigest()
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize("apply", [False, True])
def test_explicit_root_zero_cli_refuses_before_write_or_backup(
    migrate_tracking_database,
    tmp_path,
    apply,
):
    path = tmp_path / "tracking-database.json"
    raw = _write_database(path, _legacy_database() | {"schema_version": 0})

    with pytest.raises(
        migrate_tracking_database.TrackingDatabaseMigrationError,
        match="tracking_database_schema_version_unsupported",
    ):
        migrate_tracking_database.execute(
            path,
            apply=apply,
            expected_sha256=(hashlib.sha256(raw).hexdigest() if apply else None),
        )

    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()


def test_apply_writes_exact_backup_through_shared_transaction(
    migrate_tracking_database,
    tracking_database,
    tmp_path,
):
    path = tmp_path / "tracking-database.json"
    raw = _write_database(path, _legacy_database())
    digest = hashlib.sha256(raw).hexdigest()

    report = migrate_tracking_database.execute(
        path,
        apply=True,
        expected_sha256=digest,
    )

    backup = tmp_path / ".backups" / f"{path.name}.owner-migration-{digest}.bak"
    assert backup.read_bytes() == raw
    assert report["backup"] == str(backup)
    assert report["database_written"] is True
    assert report["durability_state"] == "durable"
    assert report["warnings"] == []
    current = json.loads(path.read_text())
    assert tracking_database.assess_tracking_database(current).state == "current"
    assert (path.stat().st_mode & 0o777) == 0o600


def test_config_only_migration_uses_generation_neutral_backup_name(
    migrate_tracking_database,
    tracking_database,
    tmp_path,
):
    path = tmp_path / "tracking-database.json"
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    current["config"] = {"schema_version": 1, "python_path": "/opt/python"}
    raw = _write_database(path, current)
    digest = hashlib.sha256(raw).hexdigest()

    report = migrate_tracking_database.execute(
        path,
        apply=True,
        expected_sha256=digest,
    )

    backup = tmp_path / ".backups" / f"{path.name}.owner-migration-{digest}.bak"
    assert backup.read_bytes() == raw
    assert report["backup"] == str(backup)
    assert report["from_schema_version"] == CURRENT_ROOT
    assert report["to_schema_version"] == CURRENT_ROOT
    assert report["record_counts"]["config"] == 1


def test_config_only_migration_tolerates_cloud_stage_churn_and_is_idempotent(
    migrate_tracking_database,
    tracking_database,
    tracking_database_io,
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "tracking-database.json"
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    current["config"] = {"schema_version": 1, "python_path": "/opt/python"}
    raw = _write_database(path, current)
    digest = hashlib.sha256(raw).hexdigest()
    dry_run = migrate_tracking_database.execute(
        path,
        apply=False,
        expected_sha256=None,
    )
    original_stage = tracking_database_io._stage_candidate
    stage_calls = 0

    def stage_then_change_timestamps(target, candidate, mode):
        nonlocal stage_calls
        stage_calls += 1
        stage = original_stage(target, candidate, mode)
        metadata = os.fstat(stage.descriptor)
        os.utime(
            stage.path,
            ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1_000_000),
            follow_symlinks=False,
        )
        return stage

    monkeypatch.setattr(
        tracking_database_io,
        "_stage_candidate",
        stage_then_change_timestamps,
    )

    applied = migrate_tracking_database.execute(
        path,
        apply=True,
        expected_sha256=digest,
    )
    installed = path.read_bytes()
    installed_inode = path.stat().st_ino
    backup = tmp_path / ".backups" / f"{path.name}.owner-migration-{digest}.bak"

    assert applied["database_written"] is True
    assert applied["durability_state"] == "durable"
    assert applied["warnings"] == []
    assert applied["output_sha256"] == dry_run["output_sha256"]
    assert hashlib.sha256(installed).hexdigest() == dry_run["output_sha256"]
    assert backup.read_bytes() == raw
    assert applied["backup"] == str(backup)
    assert json.loads(installed)["config"] == {
        "schema_version": 3,
        "python_path": "/opt/python",
        "pptx_directory_exclusions": DEFAULT_DIRECTORY_EXCLUSIONS,
    }

    replay = migrate_tracking_database.execute(
        path,
        apply=True,
        expected_sha256=applied["output_sha256"],
    )

    assert replay["changed"] is False
    assert replay["database_written"] is False
    assert replay["backup"] is None
    assert replay["output_sha256"] == applied["output_sha256"]
    assert path.read_bytes() == installed
    assert path.stat().st_ino == installed_inode
    assert stage_calls == 1
    assert not list(tmp_path.glob(".*.tracking-db.tmp"))


def test_apply_current_database_is_exact_noop_without_backup(
    migrate_tracking_database,
    tracking_database,
    tmp_path,
):
    path = tmp_path / "tracking-database.json"
    database = _legacy_database()
    # The shared legacy talk carries a corrupt observation block, which the
    # #167 gate correctly requeues — a real change, and not what this test is
    # about. Drop the completed-analysis claim so the gate has nothing to act
    # on and the no-op contract is the only thing under test.
    database["talks"][0]["status"] = "pending"
    current = tracking_database.migrate_tracking_database(database).database
    raw = _write_database(path, current)
    inode = path.stat().st_ino

    report = migrate_tracking_database.execute(
        path,
        apply=True,
        expected_sha256=hashlib.sha256(raw).hexdigest(),
    )

    assert report["changed"] is False
    assert report["database_written"] is False
    assert report["backup"] is None
    assert path.read_bytes() == raw
    assert path.stat().st_ino == inode


def test_apply_requires_matching_dry_run_hash(
    migrate_tracking_database,
    tmp_path,
):
    path = tmp_path / "tracking-database.json"
    _write_database(path, _legacy_database())

    with pytest.raises(
        migrate_tracking_database.TrackingDatabaseMigrationError,
        match="--expected-sha256",
    ):
        migrate_tracking_database.execute(path, apply=True, expected_sha256=None)
    with pytest.raises(
        migrate_tracking_database.TrackingDatabaseMigrationError,
        match="sha256 precondition failed",
    ):
        migrate_tracking_database.execute(
            path,
            apply=True,
            expected_sha256="0" * 64,
        )


def test_shared_cas_rejects_change_before_commit(
    migrate_tracking_database,
    monkeypatch,
    tmp_path,
):
    path = tmp_path / "tracking-database.json"
    raw = _write_database(path, _legacy_database())
    digest = hashlib.sha256(raw).hexdigest()
    concurrent = b'{"concurrent":true}\n'
    original_commit = migrate_tracking_database.commit_tracking_database

    def racing_commit(expected, candidate, *, backup=None):
        path.write_bytes(concurrent)
        return original_commit(expected, candidate, backup=backup)

    monkeypatch.setattr(
        migrate_tracking_database,
        "commit_tracking_database",
        racing_commit,
    )

    with pytest.raises(migrate_tracking_database.TrackingDatabaseMigrationError):
        migrate_tracking_database.execute(
            path,
            apply=True,
            expected_sha256=digest,
        )

    assert path.read_bytes() == concurrent
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize("apply", [False, True])
def test_malformed_or_active_state_blocks_before_backup(
    migrate_tracking_database,
    tmp_path,
    apply,
):
    path = tmp_path / "tracking-database.json"
    database = _legacy_database()
    database["talks"][0].update(
        {
            "status": "reprocessing-inflight",
            "reprocess_generation": 1,
            "_queue_claim": _claim_for_version(
                1,
                generation=1,
                state="claimed",
                batch_id="blocking",
            ),
        }
    )
    raw = _write_database(path, database)

    with pytest.raises(
        migrate_tracking_database.TrackingDatabaseMigrationError,
        match="active queue writers",
    ):
        migrate_tracking_database.execute(
            path,
            apply=apply,
            expected_sha256=(hashlib.sha256(raw).hexdigest() if apply else None),
        )

    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()


def test_legacy_queue_recovery_unblocks_migration_without_schema_stamping(
    migrate_tracking_database,
    queue_state,
    tmp_path,
    capsys,
):
    path = tmp_path / "tracking-database.json"
    database = _legacy_database()
    database["talks"] = [
        {
            **_legacy_talk(),
            "status": "reprocessing-inflight",
            "reprocess_generation": 1,
            "_queue_claim": {
                "schema_version": 1,
                "run_id": "legacy-run",
                "batch_id": "1",
                "claimed_at": "2026-07-31T12:00:00+00:00",
                "previous_status": "needs-reprocessing",
                "reprocess_generation": 1,
                "state": "claimed",
            },
        }
    ]
    raw = _write_database(path, database)

    with pytest.raises(
        migrate_tracking_database.TrackingDatabaseMigrationError,
        match="active queue writers",
    ):
        migrate_tracking_database.execute(
            path,
            apply=False,
            expected_sha256=None,
        )
    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()

    assert queue_state.main([str(path), "inspect", "--run-id", "legacy-run"]) == 0
    capsys.readouterr()
    assert path.read_bytes() == raw

    assert (
        queue_state.main(
            [
                str(path),
                "recover",
                "--now",
                "2026-08-01T12:00:00+00:00",
                "--stale-after-seconds",
                "1",
                "--run-id",
                "legacy-run",
            ]
        )
        == 0
    )
    capsys.readouterr()
    recovered = json.loads(path.read_text())
    assert "schema_version" not in recovered
    assert "schema_version" not in recovered["talks"][0]
    assert recovered["talks"][0]["status"] == "needs-reprocessing"
    claim = recovered["talks"][0]["_queue_claim"]
    assert claim["schema_version"] == 2
    assert claim["state"] == "stale_recovered"
    assert claim["release_reason"] == "lease_expired"

    report = migrate_tracking_database.execute(
        path,
        apply=False,
        expected_sha256=None,
    )
    assert report["changed"] is True
    assert report["from_schema_version"] == 0
    assert report["to_schema_version"] == CURRENT_ROOT


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (
            b'{"config":{"python_path":"a","python_path":"b"},"talks":[]}\n',
            "duplicate object key 'python_path'",
        ),
        (b'{"config":{"value":NaN},"talks":[]}\n', "JSON number NaN"),
    ],
)
def test_strict_json_failure_has_no_write_or_backup(
    migrate_tracking_database,
    tmp_path,
    raw,
    message,
):
    path = tmp_path / "tracking-database.json"
    path.write_bytes(raw)

    with pytest.raises(
        migrate_tracking_database.TrackingDatabaseMigrationError,
        match=message,
    ):
        migrate_tracking_database.execute(
            path,
            apply=True,
            expected_sha256=hashlib.sha256(raw).hexdigest(),
        )

    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize("apply", [False, True])
def test_non_roundtrippable_number_blocks_migration_before_backup(
    migrate_tracking_database,
    tmp_path,
    apply,
):
    path = tmp_path / "tracking-database.json"
    database = _legacy_database()
    database["config"]["precision_marker"] = "NUMBER_TOKEN"
    raw = (
        (json.dumps(database, indent=2) + "\n")
        .encode()
        .replace(
            b'"NUMBER_TOKEN"',
            b"0.12345678901234567890123456789",
        )
    )
    path.write_bytes(raw)

    with pytest.raises(
        migrate_tracking_database.TrackingDatabaseMigrationError,
        match="cannot round-trip losslessly",
    ):
        migrate_tracking_database.execute(
            path,
            apply=apply,
            expected_sha256=(hashlib.sha256(raw).hexdigest() if apply else None),
        )

    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize(
    "number_token",
    [
        pytest.param("1e" + "9" * 30, id="extreme-exponent"),
        pytest.param("7" * 5000, id="huge-integer"),
    ],
)
def test_cli_reports_extreme_number_as_json_without_write_or_backup(
    migrate_tracking_database,
    tmp_path,
    capsys,
    number_token,
):
    path = tmp_path / "tracking-database.json"
    database = _legacy_database()
    database["config"]["precision_marker"] = "NUMBER_TOKEN"
    raw = (
        (json.dumps(database, indent=2) + "\n")
        .encode()
        .replace(
            b'"NUMBER_TOKEN"',
            number_token.encode(),
        )
    )
    path.write_bytes(raw)

    result = migrate_tracking_database.main(
        [
            str(path),
            "--apply",
            "--expected-sha256",
            hashlib.sha256(raw).hexdigest(),
        ]
    )
    captured = capsys.readouterr()
    report = json.loads(captured.out)

    assert result == 2
    assert report["ok"] is False
    assert "cannot round-trip losslessly" in report["error"]
    assert len(report["error"]) < 1000
    assert "Traceback" not in captured.err
    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        pytest.param(
            b'{"config":{"value":'
            + b"[" * 500
            + b"0"
            + b"]" * 500
            + b'},"talks":[]}\n',
            "maximum supported JSON nesting depth 200",
            id="decoded-depth-limit",
        ),
        pytest.param(
            b'{"config":{"value":'
            + b"[" * 10_000
            + b"0"
            + b"]" * 10_000
            + b'},"talks":[]}\n',
            "maximum supported JSON nesting depth 200",
            id="decoder-recursion-limit",
        ),
        pytest.param(
            b'{"config":{"value":"\\ud800"},"talks":[]}\n',
            "unpaired UTF-16 surrogate",
            id="unpaired-surrogate",
        ),
    ],
)
def test_cli_reports_unsafe_json_tree_without_write_or_backup(
    migrate_tracking_database,
    tmp_path,
    capsys,
    raw,
    message,
):
    path = tmp_path / "tracking-database.json"
    path.write_bytes(raw)

    result = migrate_tracking_database.main(
        [
            str(path),
            "--apply",
            "--expected-sha256",
            hashlib.sha256(raw).hexdigest(),
        ]
    )
    captured = capsys.readouterr()
    report = json.loads(captured.out)

    assert result == 2
    assert report["ok"] is False
    assert message in report["error"]
    assert len(report["error"]) < 1000
    assert "Traceback" not in captured.err
    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()


def test_cli_errors_follow_json_contract(
    migrate_tracking_database,
    tmp_path,
    capsys,
):
    path = tmp_path / "tracking-database.json"
    raw = b'{"config":{},"talks":[],"talks":[{"filename":"hidden.md"}]}\n'
    path.write_bytes(raw)

    result = migrate_tracking_database.main(
        [
            str(path),
            "--apply",
            "--expected-sha256",
            hashlib.sha256(raw).hexdigest(),
        ]
    )
    captured = capsys.readouterr()

    assert result == 2
    assert json.loads(captured.out)["ok"] is False
    assert "duplicate object key 'talks'" in captured.err
    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()

    result = migrate_tracking_database.main([])
    captured = capsys.readouterr()
    assert result == 2
    assert json.loads(captured.out)["ok"] is False
    assert "invalid arguments" in captured.err


# --- #171: qr_codes schema v2 — artifact receipts ---


def _qr_v2_record(**overrides):
    record = {
        "schema_version": 2,
        "talk_slug": "my-talk",
        "target_url": "https://example.test/notes",
        "shortener": "bitly",
        "short_path": "my-talk",
        "short_url": "https://jbaru.ch/my-talk",
        "shortener_link_id": "bit.ly/abc123",
        "qr_png_rel_path": "my-talk-qr.png",
        "artifacts": [
            {
                "path": "my-talk-qr.png",
                "path_root": "deck_dir",
                "sha256": "a" * 64,
                "bg_hex": None,
            }
        ],
        "created_at": "2026-08-09",
        "updated_at": "2026-08-09",
    }
    record.update(overrides)
    return record


def _qr_v1_record():
    return {
        "schema_version": 1,
        "talk_slug": "legacy-talk",
        "target_url": "https://example.test/notes",
        "shortener": "none",
        "short_path": None,
        "short_url": "https://example.test/notes",
        "shortener_link_id": None,
        "qr_png_rel_path": "legacy-talk-qr.png",
        "created_at": "2026-01-01",
        "updated_at": "2026-01-01",
    }


def _validate_qr(tracking_database, record):
    """Validate one qr_codes record inside an otherwise-current database."""
    migrated = tracking_database.migrate_tracking_database(_legacy_database())
    database = copy.deepcopy(migrated.database)
    database["qr_codes"] = [record]
    tracking_database.require_current_tracking_database(database)


def test_qr_v1_records_still_validate(tracking_database):
    """Dual-accept: existing v1 records keep reading during the rollout."""
    _validate_qr(tracking_database, _qr_v1_record())


def _missing_qr_version_database(tracking_database):
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["qr_codes"][0].pop("schema_version")
    return database


def _qr_repair_with_active_claim(tracking_database, version):
    database = _missing_qr_version_database(tracking_database)
    talk = database["talks"][0]
    talk["status"] = "reprocessing-inflight"
    talk["reprocess_generation"] = 2
    talk["_queue_claim"] = _claim_for_version(
        version, generation=2, state="claimed", batch_id="active"
    )
    talk["_queue_claim_history"] = [
        _claim_for_version(
            version, generation=1, state="stale_recovered", batch_id="previous"
        )
    ]
    return database


@pytest.mark.parametrize("version", range(1, 8))
def test_qr_repair_preserves_supported_active_claims_and_history(
    tracking_database, version
):
    database = _qr_repair_with_active_claim(tracking_database, version)
    before = copy.deepcopy(database)

    repaired = tracking_database.repair_missing_qr_schema_versions(database)

    expected = copy.deepcopy(before)
    expected["qr_codes"][0]["schema_version"] = 1
    assert repaired.database == expected
    assert database == before
    tracking_database.require_current_tracking_database(repaired.database)


def test_qr_repair_is_opt_in_and_preserves_every_other_record(tracking_database):
    database = _missing_qr_version_database(tracking_database)
    database["qr_codes"].append(_qr_v2_record())
    before = copy.deepcopy(database)
    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.migrate_tracking_database(database)
    assert tracking_database.assess_tracking_database(database).usable is False

    repaired = tracking_database.repair_missing_qr_schema_versions(database)

    expected = copy.deepcopy(before)
    expected["qr_codes"][0]["schema_version"] = 1
    assert database == before
    assert repaired.database == expected
    assert repaired.changed is True
    assert repaired.record_counts["qr_codes"] == 1
    assert sum(repaired.record_counts.values()) == 1
    assert (
        tracking_database.assess_tracking_database(repaired.database).state == "current"
    )
    repeated = tracking_database.repair_missing_qr_schema_versions(repaired.database)
    assert repeated.database == repaired.database
    assert repeated.changed is False
    assert sum(repeated.record_counts.values()) == 0


@pytest.mark.parametrize(
    "change",
    [
        "future_root",
        "legacy_root",
        "legacy_config",
        "future_qr",
        "null_qr",
        "bool_qr",
        "unstamped_v2",
        "unknown_field",
        "missing_field",
        "invalid_date",
        "duplicate_identity",
        "missing_talk_version",
        "future_active_claim",
        "invalid_active_claim",
    ],
)
def test_qr_repair_refuses_ambiguous_or_unrelated_state(tracking_database, change):
    database = _missing_qr_version_database(tracking_database)
    if change == "future_root":
        database["schema_version"] = CURRENT_ROOT + 1
    elif change == "legacy_root":
        database.pop("schema_version")
    elif change == "legacy_config":
        database["config"]["schema_version"] = 1
    elif change in {"future_qr", "null_qr", "bool_qr"}:
        extra = _qr_v1_record()
        extra["schema_version"] = {"future_qr": 99, "null_qr": None, "bool_qr": True}[
            change
        ]
        database["qr_codes"].append(extra)
    elif change == "unstamped_v2":
        database["qr_codes"][0] = _qr_v2_record()
        database["qr_codes"][0].pop("schema_version")
    elif change == "unknown_field":
        database["qr_codes"][0]["unknown"] = "never discard me"
    elif change == "missing_field":
        database["qr_codes"][0].pop("target_url")
    elif change == "invalid_date":
        database["qr_codes"][0]["created_at"] = "not-a-date"
    elif change == "duplicate_identity":
        database["qr_codes"].append(copy.deepcopy(database["qr_codes"][0]))
    elif change == "missing_talk_version":
        database["talks"][0].pop("schema_version")
    elif change in {"future_active_claim", "invalid_active_claim"}:
        database = _qr_repair_with_active_claim(tracking_database, 7)
        claim = database["talks"][0]["_queue_claim"]
        if change == "future_active_claim":
            claim["schema_version"] = _future_claim_version()
        else:
            claim["released_at"] = "2026-07-31T13:00:00+00:00"
    before = copy.deepcopy(database)

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.repair_missing_qr_schema_versions(database)
    assert database == before


@pytest.mark.parametrize("active_version", [None, 1, 7])
def test_qr_repair_dry_run_apply_and_backup_preserve_talk_evidence(
    tracking_database, migrate_tracking_database, tmp_path, monkeypatch, active_version
):
    path = tmp_path / "tracking-database.json"
    original = (
        _missing_qr_version_database(tracking_database)
        if active_version is None
        else _qr_repair_with_active_claim(tracking_database, active_version)
    )
    raw = _write_database(path, original)
    monkeypatch.setattr(
        migrate_tracking_database,
        "gate_persisted_observations",
        lambda *_: pytest.fail("QR repair must not migrate or requeue observations"),
    )
    options = {"repair_missing_qr_versions": True}
    dry = migrate_tracking_database.execute(
        path, apply=False, expected_sha256=None, **options
    )
    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()
    assert dry["repair"] == {
        "kind": "missing_qr_schema_versions",
        "python_path": "/opt/python",
    }
    assert dry["persisted_observations"] == {"repaired": 0, "requeued": 0}

    for digest in (None, "0" * 64):
        with pytest.raises(migrate_tracking_database.TrackingDatabaseMigrationError):
            migrate_tracking_database.execute(
                path, apply=True, expected_sha256=digest, **options
            )
        assert path.read_bytes() == raw
        assert not (tmp_path / ".backups").exists()
    applied = migrate_tracking_database.execute(
        path, apply=True, expected_sha256=dry["input_sha256"], **options
    )
    assert Path(applied["backup"]).read_bytes() == raw
    assert applied["database_written"] is True
    assert applied["output_sha256"] == dry["output_sha256"]
    expected = copy.deepcopy(original)
    expected["qr_codes"][0]["schema_version"] = 1
    assert json.loads(path.read_bytes()) == expected
    installed = path.read_bytes()
    replay = migrate_tracking_database.execute(
        path, apply=True, expected_sha256=applied["output_sha256"], **options
    )
    assert replay["changed"] is False
    assert replay["backup"] is None
    assert path.read_bytes() == installed


@pytest.mark.parametrize("invalid", [False, True])
@pytest.mark.parametrize("flag", ["--repair-missing-qr-versions", "--repair-missing"])
def test_qr_repair_cli_reports_json_without_rejected_values(
    tracking_database, migrate_tracking_database, tmp_path, capsys, invalid, flag
):
    path = tmp_path / "private-catalog.json"
    database = _missing_qr_version_database(tracking_database)
    if invalid:
        database["qr_codes"][0]["created_at"] = "secret-rejected-value"
    raw = _write_database(path, database)
    code = migrate_tracking_database.main([str(path), flag])
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert code == (2 if invalid else 0)
    assert report["ok"] is not invalid
    assert "secret-rejected-value" not in captured.out + captured.err
    if invalid:
        assert str(path) not in captured.out + captured.err
        assert "retry" in report["error"]
        assert report["code"] == "qr_repair_record_invalid"
        assert report["details"] == {
            "record_index": 0,
            "missing_fields": [],
            "unexpected_field_count": 0,
            "has_artifacts": False,
        }
    assert path.read_bytes() == raw


def test_qr_repair_active_writer_preview_does_not_mutate_claims(
    tracking_database, migrate_tracking_database, tmp_path, capsys
):
    path = tmp_path / "private.json"
    database = _qr_repair_with_active_claim(tracking_database, 7)
    raw = _write_database(path, database)
    assert (
        migrate_tracking_database.main([str(path), "--repair-missing-qr-versions"]) == 0
    )
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["ok"] is True
    assert report["database_written"] is False
    assert report["record_counts"]["qr_codes"] == 1
    assert "one.md" not in captured.out + captured.err
    assert path.read_bytes() == raw
    assert not (tmp_path / ".backups").exists()


@pytest.mark.parametrize("writer", ["queue", "results"])
def test_qr_repair_rejects_stale_writers_and_allows_owner_reload(
    tracking_database,
    tracking_database_io,
    migrate_tracking_database,
    queue_state,
    persist_results,
    tmp_path,
    writer,
):
    path = tmp_path / "tracking-database.json"
    original = _qr_repair_with_active_claim(tracking_database, 7)
    raw = _write_database(path, original)
    stale = tracking_database_io.snapshot_tracking_database(path)
    options = {"repair_missing_qr_versions": True}
    dry = migrate_tracking_database.execute(
        path, apply=False, expected_sha256=None, **options
    )
    applied = migrate_tracking_database.execute(
        path, apply=True, expected_sha256=dry["input_sha256"], **options
    )
    repaired_raw = path.read_bytes()
    if writer == "queue":
        write = queue_state.write_database_atomically
        load = queue_state.load_database_snapshot
        error = queue_state.QueueStateError
    else:
        write = persist_results.atomic_write_json
        load = persist_results.load_tracking_database
        error = ValueError

    with pytest.raises(error, match="generation changed"):
        write(path, original, expected_snapshot=stale)
    assert path.read_bytes() == repaired_raw
    assert Path(applied["backup"]).read_bytes() == raw

    current, fresh = load(path)
    assert current["talks"] == original["talks"]
    assert current["qr_codes"][0]["schema_version"] == 1
    # A subsequent owner transaction can proceed without recovering a claim.
    current["config"]["speaker_name"] = "Synthetic speaker"
    result = write(path, current, expected_snapshot=fresh)
    assert result.installed is True
    reloaded, _ = load(path)
    assert reloaded["talks"] == original["talks"]
    assert reloaded["qr_codes"] == current["qr_codes"]
    assert reloaded["config"]["speaker_name"] == "Synthetic speaker"


def test_qr_repair_preserves_a_concurrent_final_window_writer(
    tracking_database,
    tracking_database_io,
    migrate_tracking_database,
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "tracking-database.json"
    original = _qr_repair_with_active_claim(tracking_database, 7)
    _write_database(path, original)
    options = {"repair_missing_qr_versions": True}
    dry = migrate_tracking_database.execute(
        path, apply=False, expected_sha256=None, **options
    )
    competing = copy.deepcopy(original)
    competing["config"]["speaker_name"] = "Concurrent writer"
    original_stage = tracking_database_io._stage_candidate
    concurrent_raw = b""

    def stage_and_replace(target, candidate, mode):
        nonlocal concurrent_raw
        stage = original_stage(target, candidate, mode)
        replacement = tmp_path / "competing.json"
        concurrent_raw = _write_database(replacement, competing)
        os.replace(replacement, path)
        return stage

    monkeypatch.setattr(tracking_database_io, "_stage_candidate", stage_and_replace)
    with pytest.raises(
        migrate_tracking_database.TrackingDatabaseMigrationError,
        match="generation changed",
    ):
        migrate_tracking_database.execute(
            path, apply=True, expected_sha256=dry["input_sha256"], **options
        )
    assert path.read_bytes() == concurrent_raw
    assert json.loads(concurrent_raw)["talks"] == original["talks"]
    assert not (tmp_path / ".backups").exists()


def test_qr_v2_record_validates(tracking_database):
    _validate_qr(tracking_database, _qr_v2_record())


def test_qr_v2_requires_artifacts(tracking_database):
    record = _qr_v2_record()
    del record["artifacts"]
    with pytest.raises(tracking_database.TrackingDatabaseError, match="artifacts"):
        _validate_qr(tracking_database, record)


def test_qr_v1_must_not_carry_artifacts(tracking_database):
    record = _qr_v1_record() | {"artifacts": []}
    with pytest.raises(tracking_database.TrackingDatabaseError, match="unknown fields"):
        _validate_qr(tracking_database, record)


def test_qr_v2_rejects_an_empty_artifact_list(tracking_database):
    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="non-empty array"
    ):
        _validate_qr(tracking_database, _qr_v2_record(artifacts=[]))


def test_qr_v2_rejects_an_unknown_path_root(tracking_database):
    record = _qr_v2_record()
    record["artifacts"][0]["path_root"] = "somewhere"
    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="path_root must be one of"
    ):
        _validate_qr(tracking_database, record)


def test_qr_v2_rejects_a_malformed_digest(tracking_database):
    record = _qr_v2_record()
    record["artifacts"][0]["sha256"] = "NOTHEX"
    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="64 lowercase hex"
    ):
        _validate_qr(tracking_database, record)


def test_qr_v2_rejects_duplicate_artifact_paths(tracking_database):
    record = _qr_v2_record()
    record["artifacts"].append(dict(record["artifacts"][0]))
    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="recorded more than once"
    ):
        _validate_qr(tracking_database, record)


def test_qr_v2_requires_qr_png_rel_path_to_mirror_first_artifact(tracking_database):
    """The v1 reader's view must agree with the artifact it points at."""
    record = _qr_v2_record(qr_png_rel_path="something-else.png")
    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match="must mirror artifacts\\[0\\].path",
    ):
        _validate_qr(tracking_database, record)


def test_a_root_v1_database_with_only_stale_talks_reports_changed(tracking_database):
    """The migration returns mutated records, so it must say it changed them.

    A `changed` flag that names the collections it knows about goes stale the
    moment a migration touches one it does not — and a caller that trusts it
    skips persisting a migration that already rewrote the records it was handed.
    """
    database = _legacy_database()
    database = tracking_database.migrate_tracking_database(database).database
    database["talks"][0]["schema_version"] = (
        _tracking_database.FLAT_SCORE_TALK_RECORD_SCHEMA_VERSION
    )

    migration = tracking_database.migrate_tracking_database(database)

    assert migration.record_counts["talks"] == 1
    assert migration.changed is True
    assert migration.database["talks"][0]["schema_version"] == (
        _tracking_database.TALK_RECORD_SCHEMA_VERSION
    )


def test_a_database_with_nothing_stale_still_reports_no_change(tracking_database):
    """The other half of the flag: a genuine no-op must stay a no-op, or every
    Step 1 run writes the database for nothing."""
    database = _legacy_database()
    database = tracking_database.migrate_tracking_database(database).database

    migration = tracking_database.migrate_tracking_database(database)

    assert migration.changed is False
    assert not any(migration.record_counts.values())


def test_restampable_talk_generations_advance_to_current(tracking_database) -> None:
    """The additive v7 and v8 generations preserve existing analysis.

    Records at v5-v7 already hold the analysis the current record implies, so
    they carry forward untouched. Earlier generations still stay put.
    """
    database = _legacy_database()
    database["talks"] = []
    for version in (1, 4, 5, 6, 7):
        talk = _legacy_talk(filename=f"v{version}.md")
        talk["schema_version"] = version
        database["talks"].append(talk)

    migrated = tracking_database.migrate_tracking_database(database).database

    current = _tracking_database.TALK_RECORD_SCHEMA_VERSION
    assert [talk["schema_version"] for talk in migrated["talks"]] == [
        1,
        4,
        current,
        current,
        current,
    ]


def test_migration_rejects_provider_auto_on_a_pre_v8_record(
    tracking_database,
) -> None:
    database = _legacy_database()
    talk = _legacy_talk(filename="invalid-v7.md")
    talk["schema_version"] = 7
    talk["transcript_source"] = "provider_auto"
    database["talks"] = [talk]

    with pytest.raises(
        tracking_database.TrackingDatabaseError,
        match="provider_auto transcript provenance requires talk schema v8",
    ):
        tracking_database.migrate_tracking_database(database)


def test_a_restamped_record_keeps_its_equivalence_ledger_absent(
    tracking_database,
) -> None:
    """Absence means "no equivalences"; migration must not invent the field."""
    database = _legacy_database()
    talk = _legacy_talk(filename="v6.md")
    talk["schema_version"] = 6
    database["talks"] = [talk]

    migrated = tracking_database.migrate_tracking_database(database).database

    assert "source_title_equivalence" not in migrated["talks"][0]


def test_a_v1_nested_equivalence_is_lifted_into_the_collection(tracking_database):
    """A database written by the release that shipped the nested ledger (#333).

    Readers consult the top-level collection only, so a v1 entry left on the
    talk would be ignored and its talk would re-gate on a title mismatch its
    owner had already approved — the approval silently lost.
    """
    database = _legacy_database()
    database["talks"][0]["schema_version"] = 1
    database["talks"][0]["source_title_equivalence"] = [
        {
            "schema_version": 1,
            "video_id": "QS-_4k7o7A4",
            "catalog_title": "Spring config battle (Ru)",
            "provider_title": "JavaDay Kiev 2014: Spring - битва конфигураций",
            "reason": "cross_language_title",
            "evidence": "owner-reviewed translation",
            "verified_at": "2026-08-18T12:00:00Z",
        }
    ]

    result = tracking_database.migrate_tracking_database(database)

    lifted = result.database["source_title_equivalences"]
    assert len(lifted) == 1
    assert lifted[0]["schema_version"] == 2
    assert lifted[0]["talk_filename"] == database["talks"][0]["filename"]
    assert lifted[0]["video_id"] == "QS-_4k7o7A4"
    # The nested copy is gone, so no reader can honor a stale shape.
    assert "source_title_equivalence" not in result.database["talks"][0]
    assert result.record_counts["source_title_equivalences"] == 1
    # The input object is never mutated.
    assert "source_title_equivalence" in database["talks"][0]


def test_lifting_an_equivalence_is_idempotent(tracking_database):
    database = _legacy_database()
    database["talks"][0]["schema_version"] = 1
    database["talks"][0]["source_title_equivalence"] = [
        {
            "schema_version": 1,
            "video_id": "QS-_4k7o7A4",
            "catalog_title": "Spring config battle (Ru)",
            "provider_title": "JavaDay Kiev 2014: Spring - битва конфигураций",
            "reason": "cross_language_title",
            "evidence": "owner-reviewed translation",
            "verified_at": "2026-08-18T12:00:00Z",
        }
    ]

    once = tracking_database.migrate_tracking_database(database).database
    twice = tracking_database.migrate_tracking_database(once)

    assert twice.record_counts["source_title_equivalences"] == 0
    assert len(twice.database["source_title_equivalences"]) == 1


def _talk_with_nested_ledger(database, nested):
    database["talks"][0]["schema_version"] = 1
    database["talks"][0]["source_title_equivalence"] = nested
    return database


def test_an_empty_nested_ledger_is_removed_and_counted(tracking_database):
    """Removing it changes the database, so it must not report no change.

    A migration that alters bytes while counting zero breaks the no-op contract
    the caller relies on to decide whether anything was written.
    """
    database = _talk_with_nested_ledger(_legacy_database(), [])

    result = tracking_database.migrate_tracking_database(database)

    assert "source_title_equivalence" not in result.database["talks"][0]
    assert result.record_counts["source_title_equivalences"] == 1
    assert result.changed is True


@pytest.mark.parametrize(
    "nested",
    [
        "not-an-array",
        {"video_id": "QS-_4k7o7A4"},
        42,
    ],
)
def test_a_malformed_nested_ledger_is_refused_not_discarded(
    tracking_database, nested: object
):
    """Assessment no longer inspects the nested shape, so discarding it here
    would destroy owner state with nothing left to report it."""
    database = _talk_with_nested_ledger(_legacy_database(), nested)

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="must be an array"
    ):
        tracking_database.migrate_tracking_database(database)


def test_a_malformed_nested_entry_is_refused_not_skipped(tracking_database):
    database = _talk_with_nested_ledger(_legacy_database(), ["not-an-object"])

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="must be a JSON object"
    ):
        tracking_database.migrate_tracking_database(database)


def test_a_refused_ledger_leaves_the_input_untouched(tracking_database):
    """Validation runs before any removal, so nothing is lost on refusal."""
    database = _talk_with_nested_ledger(_legacy_database(), ["not-an-object"])

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.migrate_tracking_database(database)

    assert database["talks"][0]["source_title_equivalence"] == ["not-an-object"]


def _legacy_equivalence(**updates):
    record = {
        "schema_version": 1,
        "video_id": "QS-_4k7o7A4",
        "catalog_title": "Spring config battle (Ru)",
        "provider_title": "JavaDay Kiev 2014: Spring - битва конфигураций",
        "reason": "cross_language_title",
        "evidence": "owner-reviewed translation",
        "verified_at": "2026-08-18T12:00:00Z",
    }
    record.update(updates)
    return record


@pytest.mark.parametrize("version", [2, 3, 0, True, "1"])
def test_a_foreign_generation_nested_entry_is_refused(tracking_database, version):
    """A newer generation is unusable state, never something to coerce to v2."""
    database = _talk_with_nested_ledger(
        _legacy_database(), [_legacy_equivalence(schema_version=version)]
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="schema_version must be"
    ):
        tracking_database.migrate_tracking_database(database)


@pytest.mark.parametrize(
    "broken",
    [
        {"reason": "looked_close_enough"},
        {"evidence": ""},
        {"verified_at": "2026-08-18T12:00:00"},
    ],
)
def test_a_malformed_v1_entry_is_refused_before_it_is_lifted(tracking_database, broken):
    database = _talk_with_nested_ledger(
        _legacy_database(), [_legacy_equivalence(**broken)]
    )

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.migrate_tracking_database(database)

    assert database["talks"][0]["source_title_equivalence"]


def test_a_v1_entry_already_naming_a_talk_is_refused(tracking_database):
    """v1 had no owning filename; carrying one means it is not a v1 record."""
    database = _talk_with_nested_ledger(
        _legacy_database(), [_legacy_equivalence(talk_filename="somewhere.md")]
    )

    with pytest.raises(tracking_database.TrackingDatabaseError, match="unknown fields"):
        tracking_database.migrate_tracking_database(database)


# Registered markdown deck sources (#318).


def _deck(**updates):
    record = {
        "schema_version": 1,
        "talk_filename": "one.md",
        "deck_source_path": "/repos/spring-rag/slides.md",
    }
    record.update(updates)
    return record


def _database_with_decks(tracking_database, decks):
    migrated = tracking_database.migrate_tracking_database(_legacy_database()).database
    migrated["markdown_decks"] = decks
    return migrated


def test_a_registered_deck_leaves_the_database_current(tracking_database):
    """The collection is optional and additive: no talk record changes shape."""
    database = _database_with_decks(tracking_database, [_deck()])

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.state == "current"
    assert assessment.usable is True


def test_a_database_without_the_collection_stays_current(tracking_database):
    """Absent means no registered deck — every database written before today."""
    database = tracking_database.migrate_tracking_database(_legacy_database()).database

    assert "markdown_decks" not in database
    assert tracking_database.assess_tracking_database(database).state == "current"


def test_a_deck_naming_no_talk_refuses_the_database(tracking_database):
    """An orphaned record would send a renderer at a path no reader can place."""
    database = _database_with_decks(
        tracking_database, [_deck(talk_filename="absent.md")]
    )

    with pytest.raises(tracking_database.TrackingDatabaseError, match="names no talk"):
        tracking_database.assess_tracking_database(database)


def test_a_second_deck_for_one_talk_refuses_the_database(tracking_database):
    database = _database_with_decks(
        tracking_database,
        [_deck(), _deck(deck_source_path="/repos/other/slides.md")],
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="a talk has one authored deck"
    ):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize("version", [2, 0, True, "1"])
def test_a_foreign_deck_generation_is_refused(tracking_database, version):
    database = _database_with_decks(tracking_database, [_deck(schema_version=version)])

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="schema_version must be"
    ):
        tracking_database.assess_tracking_database(database)


def test_a_deck_record_carrying_an_unknown_field_is_refused(tracking_database):
    database = _database_with_decks(tracking_database, [_deck(flavor="slidev")])

    with pytest.raises(tracking_database.TrackingDatabaseError, match="unknown fields"):
        tracking_database.assess_tracking_database(database)


def test_a_deck_that_is_not_a_markdown_file_is_refused(tracking_database):
    database = _database_with_decks(
        tracking_database, [_deck(deck_source_path="/repos/x/deck.pptx")]
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="markdown deck source"
    ):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize(
    "path",
    ["/repos/spring-rag/slides.md/", "/repos/spring-rag/"],
)
def test_a_deck_path_ending_in_a_separator_is_refused(tracking_database, path):
    """An absolute locator may carry a trailing slash and still classify.

    `PurePosixPath(value).name` then strips it, so `/repos/slides.md/` reached
    the suffix check looking like a file and passed — the renderer would have
    been handed a directory.
    """
    database = _database_with_decks(tracking_database, [_deck(deck_source_path=path)])

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="names a directory"
    ):
        tracking_database.assess_tracking_database(database)


def test_a_malformed_current_database_names_its_own_generation(tracking_database):
    """The diagnostic read v1 after the root moved, sending readers at the wrong
    generation."""
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["talks"] = [{"filename": "broken.md", "schema_version": "not-an-int"}]

    with pytest.raises(tracking_database.TrackingDatabaseError) as excinfo:
        tracking_database.require_current_tracking_database(database)

    assert f"schema v{CURRENT_ROOT}" in str(excinfo.value)


@pytest.mark.parametrize("root", [None, 1])
def test_a_pre_v2_root_carrying_the_deck_collection_is_not_current(
    tracking_database,
    root,
):
    """The collection IS the root v2 shape, so it is not usable on an older root.

    Refusing it outright in the assessment was a dead end: the migration
    assesses before it stamps, so the diagnostic sent an owner at the one
    command that would refuse them. Usability is gated one level up instead —
    a pre-v2 root is never `current`, so nothing requiring current state takes
    it, and the migration is the way forward rather than a wall.
    """
    database = _legacy_database()
    if root is not None:
        database["schema_version"] = root
    database["markdown_decks"] = [_deck(talk_filename=database["talks"][0]["filename"])]

    assert tracking_database.assess_tracking_database(database).state != "current"
    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.require_current_tracking_database(database)


@pytest.mark.parametrize("root", [None, 1])
def test_migrating_a_pre_v2_root_stamps_it_and_keeps_the_deck_collection(
    tracking_database,
    root,
):
    """A preservation migration: the root advances, the records survive."""
    database = _legacy_database()
    if root is not None:
        database["schema_version"] = root
    deck = _deck(talk_filename=database["talks"][0]["filename"])
    database["markdown_decks"] = [deck]

    result = tracking_database.migrate_tracking_database(database)

    assert result.to_schema_version == CURRENT_ROOT
    assert result.database["markdown_decks"] == [deck]
    tracking_database.require_current_tracking_database(result.database)


def test_migrating_a_pre_v2_root_without_the_collection_reaches_v2(
    tracking_database,
):
    """The ordinary path: nothing carries the new shape until an owner adds it."""
    database = _legacy_database()
    database["schema_version"] = 1

    result = tracking_database.migrate_tracking_database(database)

    assert result.from_schema_version == 1
    assert result.to_schema_version == CURRENT_ROOT
    assert "markdown_decks" not in result.database
    assert tracking_database.assess_tracking_database(result.database).state == (
        "current"
    )


# How a talk's delivery date was established (#430).


def _provenance(**updates):
    record = {
        # Read from the owner so a generation bump is one line here rather than
        # a hunt through every fixture that pinned it.
        "schema_version": (_tracking_database.DATE_PROVENANCE_RECORD_SCHEMA_VERSION),
        "talk_filename": "one.md",
        "method": "organizer_program",
        "evidence": "DevNexus 2015 published schedule, session page, retrieved 2026-09-08",
        "established_at": "2026-09-08T00:00:00Z",
    }
    record.update(updates)
    return record


def _database_with_provenance(tracking_database, records, *, talk_date=None):
    migrated = tracking_database.migrate_tracking_database(_legacy_database()).database
    if talk_date is not None:
        migrated["talks"][0]["date"] = talk_date
    migrated["date_provenance"] = records
    return migrated


def test_a_provenance_record_leaves_the_database_current(tracking_database):
    """The collection is optional and additive: no talk record changes shape."""
    database = _database_with_provenance(tracking_database, [_provenance()])

    assessment = tracking_database.assess_tracking_database(database)

    assert assessment.state == "current"
    assert assessment.usable is True
    # The talk record is untouched: provenance lives beside it, so a legacy
    # record keeps its own generation and needs no migration to carry one.
    without = tracking_database.migrate_tracking_database(_legacy_database()).database
    assert database["talks"] == without["talks"]


def test_a_database_without_the_provenance_collection_stays_current(tracking_database):
    """Absent means nothing recorded — the state half the catalog is in."""
    database = tracking_database.migrate_tracking_database(_legacy_database()).database

    assert "date_provenance" not in database
    assert tracking_database.assess_tracking_database(database).state == "current"


@pytest.mark.parametrize(
    "method,basis",
    [
        ("live_broadcast_release", "proved"),
        ("organizer_program", "proved"),
        ("event_opening_day", "inferred"),
        ("provider_upload_ceiling", "bounded"),
    ],
)
def test_strength_is_read_from_the_method_never_stored(
    tracking_database, method, basis
):
    """A record cannot claim a strength its method does not support."""
    assert tracking_database.date_provenance_basis(method) == basis


@pytest.mark.parametrize("method", ["proved", "guess", "", None, 3])
def test_an_unknown_method_refuses_the_database(tracking_database, method):
    database = _database_with_provenance(
        tracking_database,
        [_provenance(method=method, not_later_than="2016-01-21")],
    )

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.assess_tracking_database(database)


def test_a_ceiling_only_method_must_carry_its_ceiling(tracking_database):
    """`provider_upload_ceiling` establishes no day, so without one it says nothing."""
    database = _database_with_provenance(
        tracking_database, [_provenance(method="provider_upload_ceiling")]
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="not_later_than is required"
    ):
        tracking_database.assess_tracking_database(database)


def test_a_ceiling_that_contradicts_the_catalog_date_refuses(tracking_database):
    """A provider upload cannot precede the recording it publishes."""
    database = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2014-01-21")],
        talk_date="2016-03-04",
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="cannot contradict"
    ):
        tracking_database.assess_tracking_database(database)


def test_a_ceiling_inside_the_timezone_grace_is_accepted(tracking_database):
    """Same comparator and same grace as the live source-identity audit."""
    database = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2016-03-03")],
        talk_date="2016-03-04",
    )

    assert tracking_database.assess_tracking_database(database).state == "current"


def test_a_ceiling_stands_alone_when_the_talk_has_no_date(tracking_database):
    """The case this collection exists for: no date, but still a known bound."""
    database = _database_with_provenance(
        tracking_database,
        [
            _provenance(
                method="provider_upload_ceiling",
                evidence="youtube upload_date for 5jhzguKLEr4, captured 2026-08-18",
                not_later_than="2016-01-21",
            )
        ],
    )

    assert "date" not in database["talks"][0]
    assert tracking_database.assess_tracking_database(database).state == "current"


def test_a_provenance_naming_no_talk_refuses_the_database(tracking_database):
    database = _database_with_provenance(
        tracking_database, [_provenance(talk_filename="absent.md")]
    )

    with pytest.raises(tracking_database.TrackingDatabaseError, match="names no talk"):
        tracking_database.assess_tracking_database(database)


def test_a_second_provenance_for_one_talk_refuses_the_database(tracking_database):
    """A date established again is a replacement, never an append."""
    database = _database_with_provenance(
        tracking_database, [_provenance(), _provenance(method="event_opening_day")]
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="second date provenance"
    ):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize(
    "field", ["talk_filename", "method", "evidence", "established_at"]
)
def test_a_missing_required_field_refuses_the_database(tracking_database, field):
    record = _provenance()
    del record[field]
    database = _database_with_provenance(tracking_database, [record])

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.assess_tracking_database(database)


def test_an_unknown_field_refuses_the_database(tracking_database):
    database = _database_with_provenance(
        tracking_database, [_provenance(confidence="high")]
    )

    with pytest.raises(tracking_database.TrackingDatabaseError, match="unknown fields"):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize("version", [0, 3, "2", True, None])
def test_a_record_generation_this_reader_cannot_name_refuses(
    tracking_database, version
):
    """v1 is readable and restamped by the owner migration, the way a v5 talk
    record is; every other generation refuses."""
    database = _database_with_provenance(
        tracking_database, [_provenance(schema_version=version)]
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="schema_version must be"
    ):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize(
    "value", ["2026-09-08", "not-a-time", "2026-09-08T00:00:00", ""]
)
def test_a_naive_or_malformed_timestamp_refuses(tracking_database, value):
    database = _database_with_provenance(
        tracking_database, [_provenance(established_at=value)]
    )

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize("value", ["2016", "2016-01", "20160121", "", 20160121])
def test_a_ceiling_that_is_not_a_calendar_date_refuses(tracking_database, value):
    """A ceiling is a day: a year would silently widen the bound it asserts."""
    database = _database_with_provenance(
        tracking_database, [_provenance(not_later_than=value)]
    )

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.assess_tracking_database(database)


def test_the_collection_must_be_an_array(tracking_database):
    database = _database_with_provenance(tracking_database, {"one.md": _provenance()})

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="must be an array"
    ):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize("value", [[], {}, ["one.md"], 3, None, True, ""])
def test_a_malformed_talk_filename_refuses_with_a_named_field(tracking_database, value):
    """An unhashable value must name the field, not raise on set membership."""
    database = _database_with_provenance(
        tracking_database, [_provenance(talk_filename=value)]
    )

    with pytest.raises(tracking_database.TrackingDatabaseError) as exc:
        tracking_database.assess_tracking_database(database)
    assert "date_provenance[0].talk_filename" in str(exc.value)


def test_shape_alone_is_checkable_without_a_catalog(tracking_database):
    """Omitting the map checks the record without binding it to a talk."""
    tracking_database.validate_date_provenance(
        _provenance(talk_filename="not-in-any-catalog.md"), label="record"
    )


@pytest.mark.parametrize("talk_date", ["spring 2016", "2016-3", "16-03-04", "2016-13"])
def test_a_ceiling_refuses_when_the_catalog_date_cannot_be_compared(
    tracking_database, talk_date
):
    """A bound nothing checks is worse than no bound: `parse_catalog_date`
    reads YYYY and ISO days only, so month precision would skip the
    contradiction check silently."""
    database = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2014-01-21")],
        talk_date=talk_date,
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="cannot be checked against"
    ):
        tracking_database.assess_tracking_database(database)


@pytest.mark.parametrize("talk_date", ["", "   "])
def test_an_empty_catalog_date_still_lets_a_ceiling_stand_alone(
    tracking_database, talk_date
):
    """Absent is not the same as unreadable — absent is what this is for."""
    database = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2014-01-21")],
        talk_date=talk_date,
    )

    assert tracking_database.assess_tracking_database(database).state == "current"


def test_a_bare_year_catalog_date_is_comparable(tracking_database):
    """Year precision reaches the comparator, so the ceiling is checked."""
    database = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2016-06-01")],
        talk_date="2016",
    )

    assert tracking_database.assess_tracking_database(database).state == "current"

    contradicting = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2014-06-01")],
        talk_date="2016",
    )
    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="cannot contradict"
    ):
        tracking_database.assess_tracking_database(contradicting)


@pytest.mark.parametrize(
    "talk_date",
    [
        2016,
        ["2016-03-04"],
        {"year": 2016},
        True,
        20160304,
        "0000",
        "0001",
        "0001-05-05",
    ],
)
def test_a_present_but_uncomparable_date_refuses_a_ceiling(
    tracking_database, talk_date
):
    """The guard is about presence, not type: only absent lets a ceiling stand."""
    database = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2014-01-21")],
        talk_date=talk_date,
    )

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="cannot be checked against"
    ):
        tracking_database.assess_tracking_database(database)


def test_a_missing_date_key_still_lets_a_ceiling_stand_alone(tracking_database):
    database = _database_with_provenance(
        tracking_database, [_provenance(not_later_than="2014-01-21")]
    )
    database["talks"][0].pop("date", None)

    assert tracking_database.assess_tracking_database(database).state == "current"


def test_a_month_precision_date_is_now_comparable_against_a_ceiling(tracking_database):
    """`parse_catalog_date` reads YYYY-MM as its year, so a ceiling that
    contradicts the year refuses instead of being stored unchecked."""
    inside = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2016-06-01")],
        talk_date="2016-03",
    )
    assert tracking_database.assess_tracking_database(inside).state == "current"

    contradicting = _database_with_provenance(
        tracking_database,
        [_provenance(not_later_than="2014-06-01")],
        talk_date="2016-03",
    )
    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="cannot contradict"
    ):
        tracking_database.assess_tracking_database(contradicting)


def _v1_provenance(**updates):
    record = _provenance(**updates)
    record["schema_version"] = (
        _tracking_database.LEGACY_DATE_PROVENANCE_RECORD_SCHEMA_VERSION
    )
    return record


def test_a_v1_provenance_record_is_upgraded_by_the_owner_migration(tracking_database):
    """The release that shipped v1 also shipped its writer, so v1 records exist."""
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["date_provenance"] = [_v1_provenance(not_later_than="2016-01-21")]

    result = tracking_database.migrate_tracking_database(database)

    upgraded = result.database["date_provenance"][0]
    assert upgraded["schema_version"] == (
        tracking_database.DATE_PROVENANCE_RECORD_SCHEMA_VERSION
    )
    assert result.record_counts["date_provenance"] == 1
    assert result.changed is True
    # Nothing but the generation moves.
    assert {k: v for k, v in upgraded.items() if k != "schema_version"} == {
        k: v
        for k, v in _v1_provenance(not_later_than="2016-01-21").items()
        if k != "schema_version"
    }
    assert (
        tracking_database.assess_tracking_database(result.database).state == "current"
    )


def test_upgrading_a_v1_record_is_idempotent(tracking_database):
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["date_provenance"] = [_v1_provenance()]
    once = tracking_database.migrate_tracking_database(database).database

    twice = tracking_database.migrate_tracking_database(once)

    assert twice.record_counts["date_provenance"] == 0
    assert twice.changed is False
    assert twice.database == once


def test_a_malformed_v1_record_refuses_rather_than_being_restamped(tracking_database):
    """Coercing it into the current shape would manufacture validity."""
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["date_provenance"] = [_v1_provenance(evidence="")]

    with pytest.raises(tracking_database.TrackingDatabaseError):
        tracking_database.migrate_tracking_database(database)


def test_a_v1_record_naming_a_v2_only_method_refuses(tracking_database):
    """v1 could not write `third_party_record`, so one claiming it is malformed."""
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["date_provenance"] = [_v1_provenance(method="third_party_record")]

    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="at generation 1"
    ):
        tracking_database.migrate_tracking_database(database)


def test_a_v1_record_is_readable_so_the_database_can_be_assessed(tracking_database):
    """A generation the migration must upgrade has to be readable first, or the
    database carrying it cannot be assessed at all."""
    database = _database_with_provenance(tracking_database, [_v1_provenance()])

    assert tracking_database.assess_tracking_database(database).usable is True


# An owner's declaration of a talk's local audio recording (#485).


def _audio(**updates):
    record = {
        "schema_version": _tracking_database.LOCAL_AUDIO_RECORD_SCHEMA_VERSION,
        "talk_filename": "one.md",
        "audio_local_path": "recordings/one/infoq.mp3",
        "declared_at": "2026-10-19T00:00:00Z",
    }
    record.update(updates)
    return record


def _database_with_audio(tracking_database, records):
    migrated = tracking_database.migrate_tracking_database(_legacy_database()).database
    migrated["local_audio"] = records
    return migrated


def test_a_local_audio_declaration_leaves_the_database_current(tracking_database):
    database = _database_with_audio(tracking_database, [_audio()])
    assessment = tracking_database.assess_tracking_database(database)
    assert assessment.state == "current"
    assert tracking_database.local_audio_declarations(database) == {
        "one.md": "recordings/one/infoq.mp3"
    }


@pytest.mark.parametrize(
    "record,detail",
    [
        (_audio(schema_version=2), "schema_version must be"),
        ({**_audio(), "extra": 1}, "extra"),
        (_audio(audio_local_path="../outside.mp3"), "not a usable artifact locator"),
        (_audio(audio_local_path="recordings/"), "not a usable artifact locator"),
        (_audio(declared_at="2026-10-19T00:00:00"), "timezone-aware"),
        (_audio(talk_filename="nobody.md"), "names no talk"),
        (_audio(audio_local_path="videos/one.mp4"), "must name an audio file"),
        (
            _audio(audio_local_path="recordings/one/infoq"),
            "must name an audio file",
        ),
    ],
    ids=[
        "version",
        "closed-shape",
        "locator",
        "directory",
        "naive-time",
        "no-talk",
        "video-suffix",
        "no-suffix",
    ],
)
def test_a_malformed_local_audio_declaration_is_refused(
    tracking_database, record, detail
):
    with pytest.raises(tracking_database.TrackingDatabaseError, match=detail):
        tracking_database.assess_tracking_database(
            _database_with_audio(tracking_database, [record])
        )


def test_a_talk_declares_one_audio_recording(tracking_database):
    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="second local audio"
    ):
        tracking_database.assess_tracking_database(
            _database_with_audio(
                tracking_database,
                [_audio(), _audio(audio_local_path="recordings/one/other.m4a")],
            )
        )


@pytest.mark.parametrize("version", [4, 5])
def test_previous_roots_migrate_without_inventing_deck_decisions(
    tracking_database, version
):
    """The collection is a new top-level key, so it moves the root generation."""
    current = tracking_database.migrate_tracking_database(_legacy_database()).database
    previous = {**current, "schema_version": version}
    assessment = tracking_database.assess_tracking_database(previous)
    assert assessment.usable is True
    assert assessment.state != "current"
    migrated = tracking_database.migrate_tracking_database(previous)
    assert migrated.database == current
    assert "pptx_attestations" not in migrated.database
    assert tracking_database.assess_tracking_database(migrated.database).state == (
        "current"
    )


# The session counter and the ledger runs it includes (#466).


@pytest.mark.parametrize(
    "config_fields,detail",
    [
        ({"clarification_sessions_completed": -1}, "non-negative integer"),
        ({"clarification_sessions_completed": True}, "non-negative integer"),
        ({"clarification_counted_runs": "run-a"}, "array of run ids"),
        (
            {
                "clarification_sessions_completed": 2,
                "clarification_counted_runs": ["a", "a"],
            },
            "twice",
        ),
        (
            {
                "clarification_sessions_completed": 1,
                "clarification_counted_runs": ["a", "b"],
            },
            "names 2 counted sessions",
        ),
        ({"clarification_counted_runs": ["run a"]}, "whitespace"),
    ],
    ids=["negative", "bool", "not-a-list", "duplicate", "more-than-counted", "bad-id"],
)
def test_a_malformed_session_counter_is_refused(
    tracking_database, config_fields, detail
):
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["config"].update(config_fields)
    with pytest.raises(tracking_database.TrackingDatabaseError, match=detail):
        tracking_database.assess_tracking_database(database)


def test_counted_runs_within_the_counter_leave_the_database_current(tracking_database):
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["config"]["clarification_sessions_completed"] = 15
    database["config"]["clarification_counted_runs"] = ["run-a"]
    assert tracking_database.assess_tracking_database(database).state == "current"
    assert tracking_database.counted_clarification_runs(database["config"]) == {"run-a"}


def test_a_v2_config_restamps_to_v3_unchanged(tracking_database):
    """Config v3 only adds the optional counted-runs list (#466)."""
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["config"]["schema_version"] = 2
    database["config"]["clarification_sessions_completed"] = 4
    before = copy.deepcopy(database["config"])
    assert tracking_database.assess_tracking_database(database).state == "legacy"

    migrated = tracking_database.migrate_tracking_database(database)

    assert migrated.changed is True
    assert migrated.record_counts["config"] == 1
    assert migrated.database["config"] == {**before, "schema_version": 3}
    assert tracking_database.assess_tracking_database(migrated.database).state == (
        "current"
    )


def test_a_v2_config_carrying_counted_runs_is_refused(tracking_database):
    database = tracking_database.migrate_tracking_database(_legacy_database()).database
    database["config"]["schema_version"] = 2
    database["config"]["clarification_sessions_completed"] = 1
    database["config"]["clarification_counted_runs"] = ["run-a"]
    with pytest.raises(
        tracking_database.TrackingDatabaseError, match="belongs to config"
    ):
        tracking_database.assess_tracking_database(database)
