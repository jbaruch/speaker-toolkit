"""Tests for guarded, auditable vault source repairs."""

import hashlib
import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import CURRENT_ROOT_SCHEMA_VERSION as CURRENT_ROOT
from conftest import current_tracking_config

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills/vault-ingress/scripts/apply-source-repairs.py"
)


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def base_database():
    return {
        "schema_version": CURRENT_ROOT,
        "config": current_tracking_config(),
        "talks": [
            {
                "schema_version": 5,
                "filename": "talk.md",
                "status": "processed",
                "video_url": "https://youtu.be/AbCdEfGhI_1",
                "youtube_id": "AbCdEfGhI_1",
                "transcript_source": "youtube_auto",
            }
        ],
        "pptx_catalog": [],
        "qr_codes": [],
        "resources": [],
        "thumbnails": [],
        "confirmed_intents": [],
        "improvement_goals": [],
    }


def repair_plan(**overrides):
    repair = {
        "filename": "talk.md",
        "reason": "provider metadata identifies a demo rather than a delivery",
        "expect": {
            "video_url": "https://youtu.be/AbCdEfGhI_1",
            "youtube_id": "AbCdEfGhI_1",
            "transcript_source": "youtube_auto",
            "status": "processed",
            "reprocess_reason": {"$missing": True},
        },
        "clear": ["video_url", "youtube_id"],
        "set": {
            "transcript_source": "none",
            "status": "needs-reprocessing",
            "reprocess_reason": "source_identity_correction",
        },
    }
    repair.update(overrides)
    return {"schema_version": 1, "repairs": [repair]}


def test_dry_run_reports_changes_without_writing(
    apply_source_repairs,
    tmp_path,
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    database = base_database()
    write_json(database_path, database)
    write_json(plan_path, repair_plan())
    before = database_path.read_bytes()

    report = apply_source_repairs.execute(
        database_path,
        plan_path,
        apply=False,
    )

    assert report["schema_version"] == 2
    assert report["mode"] == "dry-run"
    assert report["repair_count"] == 1
    assert report["backup"] is None
    assert report["input_sha256"] == hashlib.sha256(before).hexdigest()
    assert report["output_sha256"] != report["input_sha256"]
    assert report["database_written"] is False
    assert report["durability_state"] == "dry_run"
    assert report["warnings"] == []
    assert report["cleared_pptx_identity_assessments"] == []
    assert database_path.read_bytes() == before


def test_legacy_database_rejects_repair_dry_run_without_writing(
    apply_source_repairs,
    tmp_path,
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    database = base_database()
    database.pop("schema_version")
    database["config"].pop("schema_version")
    database["talks"][0].pop("schema_version")
    write_json(database_path, database)
    write_json(plan_path, repair_plan())
    before = database_path.read_bytes()

    with pytest.raises(
        apply_source_repairs.SourceRepairError,
        match="migrate-tracking-database.py",
    ):
        apply_source_repairs.execute(database_path, plan_path, apply=False)

    assert database_path.read_bytes() == before


@pytest.mark.parametrize("retarget", [False, True])
def test_duplicate_link_changes_clear_identity_proof(
    apply_source_repairs, pptx_talk_identity, tmp_path, retarget
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    database = base_database()
    talk = database["talks"][0]
    talk.update(title="Deterministic Ingress", conference="TestConf", date="2026-08-01")
    other = {**talk, "filename": "other.md", "status": "pending"}
    relation = {"type": "duplicate", "target_filename": "talk.md", "reason": "old"}
    other["source_relation"] = relation
    database["talks"].extend([other, {**talk, "filename": "rival.md"}])
    deck_path = "TestConf/2026/Deterministic Ingress.pptx"
    proof = pptx_talk_identity.assess_pptx_talk_identity(
        {"pptx_path": deck_path, "document_title": talk["title"]},
        [talk],
        source_identity={"algorithm": "sha256", "digest": "a" * 64, "size_bytes": 1},
    ).as_json()
    assert proof["verdict"] == "matched"
    row = {
        "schema_version": 3,
        "pptx_path": deck_path,
        "talk_filename": "talk.md",
        "matched": True,
        "slide_count": 1,
        "visual_extracted": False,
        "visual_evidence": None,
        "identity_assessment": proof,
    }
    database["pptx_catalog"] = [row]
    write_json(database_path, database)
    plan = {
        "schema_version": 1,
        "repairs": [
            *repair_plan()["repairs"],
            {
                "filename": "other.md",
                "reason": "reviewed duplicate evidence",
                "expect": {"source_relation": relation},
                "set": {
                    "source_relation": {
                        **relation,
                        "target_filename": "rival.md" if retarget else "talk.md",
                        "reason": "updated evidence",
                    }
                },
            },
        ],
    }
    write_json(plan_path, plan)
    before = database_path.read_bytes()
    dry_run = apply_source_repairs.execute(database_path, plan_path, apply=False)
    assert [change["filename"] for change in dry_run["changes"]] == [
        "talk.md",
        "other.md",
    ]
    assert all(
        "cleared_pptx_identity_assessments" not in change
        for change in dry_run["changes"]
    )
    assert dry_run["cleared_pptx_identity_assessments"] == (
        [deck_path] if retarget else []
    )
    assert database_path.read_bytes() == before
    applied = apply_source_repairs.execute(database_path, plan_path, apply=True)
    assert applied["changes"] == dry_run["changes"]
    assert (
        applied["cleared_pptx_identity_assessments"]
        == dry_run["cleared_pptx_identity_assessments"]
    )
    [stored] = json.loads(database_path.read_bytes())["pptx_catalog"]
    if retarget:
        assessment = stored["identity_assessment"]
        assert assessment["reason_codes"] == [
            "identity_invalidated_by_vocabulary_change"
        ]
        row["identity_assessment"] = assessment
    assert stored == row


def test_repair_cannot_create_unversioned_source_rejection(
    apply_source_repairs,
    tmp_path,
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    write_json(database_path, base_database())
    plan = repair_plan()
    plan["repairs"][0]["expect"]["source_rejections"] = {"$missing": True}
    plan["repairs"][0]["set"]["source_rejections"] = [
        {
            "source_type": "video",
            "url": "https://youtu.be/AbCdEfGhI_1",
            "reason": "wrong_delivery",
            "evidence": "provider metadata identifies another delivery",
            "verified_at": "2026-08-01T12:00:00+00:00",
        }
    ]
    write_json(plan_path, plan)
    before = database_path.read_bytes()

    with pytest.raises(
        apply_source_repairs.SourceRepairError,
        match="source_rejections_schema_version_missing",
    ):
        apply_source_repairs.execute(database_path, plan_path, apply=False)

    assert database_path.read_bytes() == before


def test_apply_writes_atomically_and_creates_exact_backup(
    apply_source_repairs,
    tmp_path,
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    backup_dir = tmp_path / "backups"
    write_json(database_path, base_database())
    write_json(plan_path, repair_plan())
    before = database_path.read_bytes()

    report = apply_source_repairs.execute(
        database_path,
        plan_path,
        apply=True,
        backup_dir=backup_dir,
    )

    repaired = json.loads(database_path.read_text(encoding="utf-8"))
    talk = repaired["talks"][0]
    assert "video_url" not in talk
    assert "youtube_id" not in talk
    assert talk["transcript_source"] == "none"
    assert talk["status"] == "needs-reprocessing"
    assert report["mode"] == "apply"
    assert report["repair_count"] == 1
    assert report["backup"] is not None
    assert report["schema_version"] == 2
    assert report["input_sha256"] == hashlib.sha256(before).hexdigest()
    assert (
        report["output_sha256"]
        == hashlib.sha256(database_path.read_bytes()).hexdigest()
    )
    assert report["database_written"] is True
    assert report["durability_state"] == "durable"
    assert report["input_sha256"] in Path(report["backup"]).name
    assert next(backup_dir.iterdir()).read_bytes() == before


def test_idempotent_apply_preserves_exact_bytes_inode_and_skips_backup(
    apply_source_repairs,
    tmp_path,
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    backup_dir = tmp_path / "backups"
    raw = json.dumps(base_database(), separators=(",", ":")).encode("utf-8") + b"\n"
    database_path.write_bytes(raw)
    inode = database_path.stat().st_ino
    write_json(
        plan_path,
        {
            "schema_version": 1,
            "repairs": [
                {
                    "filename": "talk.md",
                    "reason": "idempotent replay",
                    "expect": {"transcript_source": "youtube_auto"},
                    "set": {"transcript_source": "youtube_auto"},
                }
            ],
        },
    )

    report = apply_source_repairs.execute(
        database_path,
        plan_path,
        apply=True,
        backup_dir=backup_dir,
    )

    assert report["repair_count"] == 0
    assert report["database_written"] is False
    assert report["durability_state"] == "unchanged"
    assert report["input_sha256"] == report["output_sha256"]
    assert report["backup"] is None
    assert database_path.read_bytes() == raw
    assert database_path.stat().st_ino == inode
    assert not backup_dir.exists()


def test_atomic_write_cleans_stage_and_propagates_interrupt(
    apply_source_repairs,
    tracking_database_io,
    tmp_path,
    monkeypatch,
):
    target = tmp_path / "tracking-database.json"
    target.write_text('{"value": "old"}\n', encoding="utf-8")

    def interrupt(_source, _target):
        raise KeyboardInterrupt

    monkeypatch.setattr(tracking_database_io.os, "replace", interrupt)

    with pytest.raises(KeyboardInterrupt):
        apply_source_repairs.atomic_write(target, '{"value": "new"}\n')

    assert target.read_text(encoding="utf-8") == '{"value": "old"}\n'
    assert {path.name for path in tmp_path.iterdir()} == {
        target.name,
        ".tracking-database.json.lock",
    }


def test_expectation_mismatch_aborts_whole_plan_without_backup(
    apply_source_repairs,
    tmp_path,
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    backup_dir = tmp_path / "backups"
    database = base_database()
    write_json(database_path, database)
    plan = repair_plan()
    plan["repairs"][0]["expect"]["youtube_id"] = "WrongId0000"
    write_json(plan_path, plan)
    before = database_path.read_bytes()

    with pytest.raises(
        apply_source_repairs.SourceRepairError, match="preconditions failed"
    ):
        apply_source_repairs.execute(
            database_path,
            plan_path,
            apply=True,
            backup_dir=backup_dir,
        )

    assert database_path.read_bytes() == before
    assert not backup_dir.exists()


def test_missing_marker_distinguishes_absent_from_null(
    apply_source_repairs,
    tmp_path,
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    database = base_database()
    database["talks"][0].pop("youtube_id")
    write_json(database_path, database)
    plan = repair_plan(
        expect={"youtube_id": {"$missing": True}},
        clear=[],
        set={"youtube_id": "AbCdEfGhI_1"},
    )
    write_json(plan_path, plan)

    report = apply_source_repairs.execute(
        database_path,
        plan_path,
        apply=False,
    )

    assert report["changes"][0]["before"]["youtube_id"] == {"$missing": True}


def test_active_queue_claim_cannot_be_repaired(
    apply_source_repairs,
    tmp_path,
):
    database_path = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    database = base_database()
    database["talks"][0]["status"] = "reprocessing-inflight"
    database["talks"][0]["reprocess_generation"] = 1
    database["talks"][0]["_queue_claim"] = {
        "schema_version": 1,
        "run_id": "repair-blocked",
        "batch_id": "1",
        "claimed_at": "2026-08-01T12:00:00+00:00",
        "previous_status": "needs-reprocessing",
        "reprocess_generation": 1,
        "state": "claimed",
    }
    write_json(database_path, database)
    write_json(plan_path, repair_plan())

    with pytest.raises(
        apply_source_repairs.SourceRepairError, match="active queue claim"
    ):
        apply_source_repairs.execute(database_path, plan_path, apply=False)


@pytest.mark.parametrize(
    "mutation",
    [
        {"set": {"rhetoric_notes": "not a source repair"}},
        {"clear": ["rhetoric_notes"]},
        {"set": {"status": "processed"}},
    ],
)
def test_plan_rejects_out_of_scope_mutations(apply_source_repairs, mutation):
    plan = repair_plan(**mutation)

    with pytest.raises(apply_source_repairs.SourceRepairError):
        apply_source_repairs.validate_plan(plan)


def test_source_repair_schema_and_expectations_are_type_sensitive(
    apply_source_repairs,
) -> None:
    with pytest.raises(
        apply_source_repairs.SourceRepairError,
        match="schema_version must be 1",
    ):
        apply_source_repairs.validate_plan(
            {"schema_version": True, "repairs": [repair_plan()["repairs"][0]]}
        )

    database = base_database()
    database["talks"][0]["source_identity"] = {"verified": True}
    repair = {
        "filename": "talk.md",
        "reason": "type-sensitive expectation",
        "expect": {"source_identity": {"verified": 1}},
        "set": {"source_identity": {"verified": False}},
    }
    with pytest.raises(
        apply_source_repairs.SourceRepairError,
        match="preconditions failed",
    ):
        apply_source_repairs.build_repaired_database(database, [repair])


def test_source_repair_type_change_is_not_a_noop(apply_source_repairs) -> None:
    database = base_database()
    database["talks"][0]["source_identity"] = {"verified": True}
    repaired, changes = apply_source_repairs.build_repaired_database(
        database,
        [
            {
                "filename": "talk.md",
                "reason": "replace boolean with numeric evidence",
                "expect": {"source_identity": {"verified": True}},
                "set": {"source_identity": {"verified": 1}},
            }
        ],
    )

    assert changes
    assert type(repaired["talks"][0]["source_identity"]["verified"]) is int


def test_malformed_missing_marker_is_an_exact_object_not_absence(
    apply_source_repairs,
) -> None:
    database = base_database()
    repair = {
        "filename": "talk.md",
        "reason": "malformed marker must not bypass absence check",
        "expect": {"source_identity": {"$missing": 1}},
        "set": {"source_identity": {}},
    }

    with pytest.raises(
        apply_source_repairs.SourceRepairError,
        match="preconditions failed",
    ):
        apply_source_repairs.build_repaired_database(database, [repair])


def test_the_documented_render_registration_plan_applies(
    apply_source_repairs,
) -> None:
    """The register-the-render plan in references/markdown-decks.md, verbatim.

    `validate_plan` refuses a repair that changes a field it did not declare in
    `expect`, so the page's earlier recipe — which set `status` and
    `reprocess_reason` while expecting neither — could never be applied by the
    reader following it.
    """
    database = base_database()
    database["talks"][0]["slide_source"] = "markdown"
    database["talks"][0]["status"] = "processed_partial"
    plan = {
        "schema_version": 1,
        "repairs": [
            {
                "filename": "talk.md",
                "reason": "Slidev deck rendered to PDF and registered as evidence",
                "expect": {
                    "slides_local_path": {"$missing": True},
                    "slide_source": "markdown",
                    "status": "processed_partial",
                    "reprocess_reason": {"$missing": True},
                },
                "set": {
                    "slides_local_path": "slides/talk.pdf",
                    "slide_source": "pdf",
                    "status": "needs-reprocessing",
                    "reprocess_reason": "source_added",
                },
            }
        ],
    }

    repairs = apply_source_repairs.validate_plan(plan)
    repaired, changes = apply_source_repairs.build_repaired_database(database, repairs)

    talk = repaired["talks"][0]
    assert talk["slide_source"] == "pdf"
    assert talk["slides_local_path"] == "slides/talk.pdf"
    assert talk["status"] == "needs-reprocessing"
    assert changes


def preserved_media_repair(**overrides):
    """The documented registration plan for a preserved local recording."""
    repair = {
        "filename": "talk.md",
        "reason": "YouTube source deleted upstream; preserved recording is the media",
        "expect": {
            "video_local_path": {"$missing": True},
            "status": "processed",
            "reprocess_reason": {"$missing": True},
        },
        "set": {
            "video_local_path": "slides-rebuild/AbCdEfGhI_1/AbCdEfGhI_1.mp4",
            "status": "needs-reprocessing",
            "reprocess_reason": "source_added",
        },
    }
    repair.update(overrides)
    return {"schema_version": 1, "repairs": [repair]}


def test_preserved_local_media_can_be_registered(apply_source_repairs) -> None:
    """Register a preserved recording whose remote source is gone.

    `pattern_evidence._local_video_binding` trusts local media only through a
    stored `structured_data.video_extraction` manifest or a `video_local_path` /
    `video_path` on the talk. The manifest reaches the talk through the merge,
    and a transcript Whispered from that media fails its receipt owner check
    until something marks the file as the talk's. Registering the path is the
    owner's way in.
    """
    database = base_database()
    database["talks"][0]["transcript_source"] = "whisper"

    repairs = apply_source_repairs.validate_plan(preserved_media_repair())
    repaired, changes = apply_source_repairs.build_repaired_database(database, repairs)

    talk = repaired["talks"][0]
    assert talk["video_local_path"] == "slides-rebuild/AbCdEfGhI_1/AbCdEfGhI_1.mp4"
    assert talk["status"] == "needs-reprocessing"
    assert talk["reprocess_reason"] == "source_added"
    assert changes


def test_registering_a_source_without_the_requeue_is_refused(
    apply_source_repairs,
) -> None:
    """A source that appears after the analysis ran must requeue the talk.

    The stored analysis was scored without it, so leaving the talk `processed`
    publishes a score that silently ignores evidence the vault now holds.
    """
    database = base_database()
    plan = preserved_media_repair(
        expect={
            "video_local_path": {"$missing": True},
            "transcript_source": "youtube_auto",
        },
        set={
            "video_local_path": "slides-rebuild/AbCdEfGhI_1/AbCdEfGhI_1.mp4",
            "transcript_source": "whisper",
        },
    )
    repairs = apply_source_repairs.validate_plan(plan)

    with pytest.raises(
        apply_source_repairs.SourceRepairError, match="must also set status"
    ):
        apply_source_repairs.build_repaired_database(database, repairs)


def test_registering_a_source_on_a_queued_talk_needs_no_requeue(
    apply_source_repairs,
) -> None:
    """A talk already awaiting reprocessing has nothing to invalidate."""
    database = base_database()
    database["talks"][0]["status"] = "pending"
    plan = preserved_media_repair(
        expect={
            "video_local_path": {"$missing": True},
            "transcript_source": "youtube_auto",
        },
        set={
            "video_local_path": "slides-rebuild/AbCdEfGhI_1/AbCdEfGhI_1.mp4",
            "transcript_source": "whisper",
        },
    )
    repairs = apply_source_repairs.validate_plan(plan)
    repaired, _ = apply_source_repairs.build_repaired_database(database, repairs)

    assert repaired["talks"][0]["status"] == "pending"


def test_correcting_an_existing_source_is_not_a_registration(
    apply_source_repairs,
) -> None:
    """Replacing a recorded locator is an identity correction, not an addition.

    The requeue rule fires on a source the analysis could not have seen. A
    locator that was already there keeps its own repair flow.
    """
    database = base_database()
    plan = {
        "schema_version": 1,
        "repairs": [
            {
                "filename": "talk.md",
                "reason": "provider metadata identifies the correct recording",
                "expect": {"video_url": "https://youtu.be/AbCdEfGhI_1"},
                "set": {"video_url": "https://youtu.be/AbCdEfGhI_2"},
            }
        ],
    }
    repairs = apply_source_repairs.validate_plan(plan)
    repaired, _ = apply_source_repairs.build_repaired_database(database, repairs)

    assert repaired["talks"][0]["video_url"] == "https://youtu.be/AbCdEfGhI_2"
    assert repaired["talks"][0]["status"] == "processed"


def test_legacy_video_path_alias_can_be_cleared(apply_source_repairs) -> None:
    """`video_path` is the legacy alias of the same locator and clears the same way."""
    database = base_database()
    database["talks"][0]["video_path"] = "slides-rebuild/AbCdEfGhI_1/AbCdEfGhI_1.mp4"
    plan = {
        "schema_version": 1,
        "repairs": [
            {
                "filename": "talk.md",
                "reason": "preserved recording was removed from the vault",
                "expect": {
                    "video_path": "slides-rebuild/AbCdEfGhI_1/AbCdEfGhI_1.mp4",
                },
                "clear": ["video_path"],
            }
        ],
    }

    repairs = apply_source_repairs.validate_plan(plan)
    repaired, _ = apply_source_repairs.build_repaired_database(database, repairs)

    assert "video_path" not in repaired["talks"][0]


def test_backfilling_youtube_id_is_not_a_source_registration(
    apply_source_repairs,
) -> None:
    """`youtube_id` identifies a `video_url` the talk already carries.

    Recording the derived id adds no evidence the stored analysis lacked, so it
    does not drag a requeue behind it.
    """
    database = base_database()
    database["talks"][0].pop("youtube_id")
    plan = {
        "schema_version": 1,
        "repairs": [
            {
                "filename": "talk.md",
                "reason": "backfill the identifier of the recorded video_url",
                "expect": {"youtube_id": {"$missing": True}},
                "set": {"youtube_id": "AbCdEfGhI_1"},
            }
        ],
    }
    repairs = apply_source_repairs.validate_plan(plan)
    repaired, _ = apply_source_repairs.build_repaired_database(database, repairs)

    assert repaired["talks"][0]["youtube_id"] == "AbCdEfGhI_1"
    assert repaired["talks"][0]["status"] == "processed"


def test_the_documented_speaker_correction_requeue_applies(
    apply_source_repairs,
) -> None:
    """The recipe in references/bootstrap-and-preflight.md, with nothing to register."""
    database = base_database()
    database["talks"][0]["status"] = "processed"
    plan = {
        "schema_version": 1,
        "repairs": [
            {
                "filename": "talk.md",
                "reason": "Speaker ruled the mandated template out of slide scoring",
                "expect": {
                    "status": "processed",
                    "reprocess_reason": {"$missing": True},
                },
                "set": {
                    "status": "needs-reprocessing",
                    "reprocess_reason": "speaker_correction",
                },
            }
        ],
    }

    repaired, changes = apply_source_repairs.build_repaired_database(
        database, apply_source_repairs.validate_plan(plan)
    )

    assert repaired["talks"][0]["status"] == "needs-reprocessing"
    assert repaired["talks"][0]["reprocess_reason"] == "speaker_correction"
    assert changes


@pytest.mark.parametrize("field", ["video_local_path", "video_path"])
@pytest.mark.parametrize(
    "kind",
    [
        "absolute",
        "parent-escape",
        "symlink-escape",
        "absolute-inside",
        "internal-link",
        "absolute-internal-link",
        "surrogate",
    ],
)
@pytest.mark.parametrize("apply", [True, False], ids=["apply", "dry-run"])
def test_repair_video_locator(tmp_path, field, kind, apply, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    recording = tmp_path / "talk.mp4"
    recording.write_bytes(b"recording")
    database_path = vault / "tracking-database.json"
    plan_path = vault / "plan.json"
    write_json(database_path, base_database())
    plan = preserved_media_repair()
    repair = plan["repairs"][0]
    repair["expect"][field] = repair["expect"].pop("video_local_path")
    repair["set"].pop("video_local_path")
    inside = vault / "inside.mp4"
    inside.write_bytes(b"recording")
    locators = {
        "absolute-inside": str(inside),
        "internal-link": "link.mp4",
        "absolute-internal-link": str(vault / "link.mp4"),
        "surrogate": "\ud800.mp4",
        "absolute": str(recording),
        "parent-escape": "../talk.mp4",
        "symlink-escape": "link.mp4",
    }
    database_arg = str(database_path)
    if kind in {"internal-link", "absolute-internal-link"}:
        (vault / "link.mp4").symlink_to(inside)
    if kind == "symlink-escape":
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.chdir(tmp_path)
        database_arg = "~/vault/tracking-database.json"
        (vault / "link.mp4").symlink_to(recording)
    repair["set"][field] = locators[kind]
    write_json(plan_path, plan)
    before = database_path.read_bytes()

    command = [
        sys.executable,
        str(SCRIPT),
        database_arg,
        str(plan_path),
    ]
    if apply:
        command.append("--apply")
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)

    if kind == "absolute-inside":
        assert result.returncode == 0, result.stdout
        report = json.loads(result.stdout)
        assert report["ok"] is True
        assert report["database_written"] is apply
        if apply:
            assert json.loads(database_path.read_text())["talks"][0][field] == str(
                inside
            )
        else:
            assert database_path.read_bytes() == before
            assert not (vault / ".backups").exists()
        return

    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["ok"] is False
    assert f"talk.md.{field}" in report["error"]
    if kind == "surrogate":
        assert "UTF-8" in report["error"]
    if kind in {"symlink-escape", "internal-link", "absolute-internal-link"}:
        assert "symlink_or_reparse" in report["error"]
    assert "recordings/" in report["error"]
    assert "vault-relative path" in report["error"]
    assert database_path.read_bytes() == before
    assert not (vault / ".backups").exists()


@pytest.mark.parametrize("apply", [True, False], ids=["apply", "dry-run"])
def test_first_video_registration_reports_missing_dependency(
    tmp_path, apply_source_repairs, monkeypatch, capsys, apply
):
    artifact_supervisor = importlib.import_module("artifact_supervisor")
    monkeypatch.setattr(artifact_supervisor, "psutil", None)
    monkeypatch.setitem(sys.modules, "psutil", None)
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    (recordings / "talk.mp4").write_bytes(b"recording")
    database = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    write_json(database, base_database())
    plan = preserved_media_repair()
    plan["repairs"][0]["set"]["video_local_path"] = "recordings/talk.mp4"
    write_json(plan_path, plan)
    before = database.read_bytes()
    args = [str(database), str(plan_path)]
    if apply:
        args.append("--apply")

    assert apply_source_repairs.main(args) == 2

    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report["ok"] is False
    assert "video_dependency_unavailable" in report["error"]
    assert "recordings/" not in report["error"]
    assert "psutil" in report["error"]
    assert "--require-lanes core,source-video" in report["error"]
    assert report["error"] in output.err
    assert database.read_bytes() == before
    assert not (tmp_path / ".backups").exists()


def test_repair_registers_relative_video_from_parent(tmp_path):
    vault = tmp_path / "vault"
    recordings = vault / "recordings"
    recordings.mkdir(parents=True)
    (recordings / "talk.mp4").write_bytes(b"recording")
    database = vault / "tracking-database.json"
    write_json(database, base_database())
    plan = preserved_media_repair()
    locator = "recordings/talk.mp4"
    plan["repairs"][0]["set"]["video_local_path"] = locator
    write_json(vault / "plan.json", plan)

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "../vault/tracking-database.json",
            "plan.json",
            "--apply",
        ],
        cwd=vault,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout
    assert json.loads(result.stdout)["ok"] is True
    assert json.loads(database.read_text())["talks"][0]["video_local_path"] == locator


def test_directory_locator_refusal_says_to_use_a_regular_file(
    tmp_path, apply_source_repairs, capsys
):
    (tmp_path / "recordings" / "talk.mp4").mkdir(parents=True)
    database = tmp_path / "tracking-database.json"
    plan_path = tmp_path / "plan.json"
    write_json(database, base_database())
    plan = preserved_media_repair()
    plan["repairs"][0]["set"]["video_local_path"] = "recordings/talk.mp4"
    write_json(plan_path, plan)
    before = database.read_bytes()

    assert apply_source_repairs.main([str(database), str(plan_path)]) == 2

    report = json.loads(capsys.readouterr().out)
    assert "not_regular" in report["error"]
    assert "regular video file" in report["error"]
    assert database.read_bytes() == before
