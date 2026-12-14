"""Tests for the catalog-wide PPTX-to-talk binding sweep (#176).

Carries this issue's synthetic regressions: same-title decks across venues and
years, unrelated decks in nearby directories, master/static pairs with
different slide counts, and a published PDF that disambiguates two candidates.

Every database and every deck is built in-test from fixed literals. Nothing
reads the clock or a live vault, so a run today and a run next year agree.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import hashlib
from pathlib import Path
from typing import Any

from conftest import CURRENT_ROOT_SCHEMA_VERSION as CURRENT_ROOT

import pytest

from test_pptx_deck_facts import full_deck_members, write_deck


SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "vault-ingress" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script(module_name: str, filename: str):
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


sweep = _load_script("sweep_pptx_talk_identity", "sweep-pptx-talk-identity.py")
import pptx_deck_facts  # noqa: E402  (SCRIPTS joins sys.path above)
from tracking_database import (  # noqa: E402
    classify_pptx_visual_evidence,
    pptx_visual_evidence_needs_extraction,
)


VOXXED_TALK = {
    "filename": "2025-01-17-voxxed-ticino-devops-developers.md",
    "title": "DevOps for Developers",
    "conference": "Voxxed Days Ticino",
    "date": "2025-01-17",
}
DEVOXX_TALK = {
    "filename": "2024-11-05-devoxx-belgium-devops-developers.md",
    "title": "DevOps for Developers",
    "conference": "Devoxx Belgium",
    "date": "2024-11-05",
}
KUBECON_TALK = {
    "filename": "2025-03-02-kubecon-europe-supply-chain.md",
    "title": "Securing the Software Supply Chain",
    "conference": "KubeCon Europe",
    "date": "2025-03-02",
}


def catalog_row(pptx_path: str, talk_filename: str | None, **overrides: Any) -> dict:
    row: dict[str, Any] = {
        "pptx_path": pptx_path,
        "talk_filename": talk_filename,
        "matched": talk_filename is not None,
        "slide_count": 42,
        "visual_extracted": False,
        "schema_version": 1,
    }
    row.update(overrides)
    return row


def database(rows: list[dict], talks: list[dict], source_root: Path) -> dict:
    """One owner-current database whose only interesting part is the catalog."""
    return {
        "schema_version": CURRENT_ROOT,
        "config": {
            "schema_version": 3,
            "pptx_directory_exclusions": [],
            "pptx_source_dir": str(source_root),
        },
        "talks": [{"schema_version": 5, "status": "pending", **talk} for talk in talks],
        "pptx_catalog": rows,
        "qr_codes": [],
        "resources": [],
        "thumbnails": [],
        "confirmed_intents": [],
        "improvement_goals": [],
    }


def sweep_rows(rows: list[dict], talks: list[dict], source_root: Path) -> list[dict]:
    payload = database(rows, talks, source_root)
    return sweep.sweep_catalog(payload, pptx_source_dir=str(source_root))


@pytest.fixture()
def source_root(tmp_path: Path) -> Path:
    root = tmp_path / "Presentations"
    root.mkdir()
    return root


def deck(
    source_root: Path,
    relative: str,
    *,
    title: str = "DevOps for Developers",
    slides: int = 42,
) -> str:
    write_deck(
        source_root,
        relative,
        full_deck_members(slide_titles=[title], runs=[title], slides=slides),
    )
    return relative


class TestTheGenerationComesFromTheBytesThatWereRead:
    """One descriptor, not two opens of one path (#176 review, twice over).

    First attempt fingerprinted the path in a second open, so a deck replaced
    between the two handed generation B's digest to facts read from A. Second
    attempt bracketed the read with a fingerprint on each side, which an
    A->B->A replacement walks straight through: `before == after` while the
    facts came from B.

    Neither is fixable by comparing more. The reading digests the descriptor it
    already holds, so the digest and the facts are the same bytes by
    construction and there is no window to lose a race in.
    """

    def test_the_reading_reports_the_digest_of_the_bytes_it_parsed(
        self, source_root: Path
    ) -> None:
        relative = deck(source_root, "Conference/2024/DevOps for Developers.pptx")

        reading = sweep.read_deck_identity_facts(relative, source_root)

        assert reading.package_read
        expected = hashlib.sha256((source_root / relative).read_bytes())
        assert reading.source_identity == {
            "algorithm": "sha256",
            "digest": expected.hexdigest(),
            "size_bytes": (source_root / relative).stat().st_size,
        }

    def test_replacing_the_deck_after_the_read_cannot_change_the_recorded_generation(
        self, source_root: Path
    ) -> None:
        """The recorded generation describes what was parsed, not what is there now.

        This is the A->B->A shape reduced to its essence: whatever happens to
        the path afterwards, the reading already carries the digest of the bytes
        its facts came from.
        """
        relative = deck(source_root, "Conference/2024/DevOps for Developers.pptx")

        reading = sweep.read_deck_identity_facts(relative, source_root)
        recorded = dict(reading.source_identity)
        write_deck(
            source_root,
            relative,
            full_deck_members(
                slide_titles=["A Totally Different Talk"],
                runs=["A Totally Different Talk"],
                slides=7,
            ),
        )

        assert reading.source_identity == recorded
        assert (
            sweep.read_deck_identity_facts(relative, source_root).source_identity
            != recorded
        )

    def test_the_generation_survives_the_file_being_rewritten_in_place(
        self, source_root: Path, monkeypatch
    ) -> None:
        """The case a descriptor alone does NOT cover.

        A descriptor survives the path being repointed, but it does not freeze
        the inode: a writer that truncates and overwrites the same file between
        a digest pass and a parse pass still produces an identity describing
        different bytes from the facts. The deck is copied into a private spool
        before anything parses it, so the mutation lands on a file nothing is
        reading any more.
        """
        relative = deck(source_root, "Conference/2024/DevOps for Developers.pptx")
        target = source_root / relative
        original_bytes = target.read_bytes()
        real_read = pptx_deck_facts._read_from_stream

        def mutate_then_parse(handle, pptx_path, facts):
            # Rewrite the LIVE file in place, keeping the same inode, at the
            # moment the parse begins.
            with open(target, "r+b") as live:
                live.seek(0)
                live.write(b"\x00" * 512)
                live.truncate(512)
            return real_read(handle, pptx_path, facts)

        monkeypatch.setattr(pptx_deck_facts, "_read_from_stream", mutate_then_parse)

        reading = sweep.read_deck_identity_facts(relative, source_root)

        assert reading.package_read, "the parse read the snapshot, not the corpse"
        assert reading.source_identity == {
            "algorithm": "sha256",
            "digest": hashlib.sha256(original_bytes).hexdigest(),
            "size_bytes": len(original_bytes),
        }

    def test_a_deck_that_holds_still_is_assessed_normally(
        self, source_root: Path
    ) -> None:
        """The generation must not make every ordinary read unassessable."""
        relative = deck(source_root, "Conference/2024/DevOps for Developers.pptx")
        talk = {
            "filename": "2024-04-10-talk.md",
            "title": "DevOps for Developers",
            "conference": "Conference",
            "date": "2024-04-10",
        }

        rows = sweep_rows(
            [catalog_row(relative, talk["filename"])], [talk], source_root
        )

        assert rows[0]["disposition"] == sweep.DISPOSITION_CONFIRMED
        assert rows[0]["verdict"] == sweep.VERDICT_MATCHED


class TestDispositions:
    def test_a_binding_the_assessment_selects_is_confirmed(
        self, source_root: Path
    ) -> None:
        path = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        rows = sweep_rows(
            [catalog_row(path, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK, KUBECON_TALK],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_CONFIRMED
        assert rows[0]["selected_talk_filename"] == VOXXED_TALK["filename"]

    def test_a_deck_bound_to_another_talk_is_contradicted(
        self, source_root: Path
    ) -> None:
        """The live vault's defect: a deck feeding evidence to someone else's talk."""
        path = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        rows = sweep_rows(
            [catalog_row(path, KUBECON_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK, KUBECON_TALK],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_CONTRADICTED
        assert rows[0]["stored_talk_filename"] == KUBECON_TALK["filename"]
        assert rows[0]["selected_talk_filename"] == VOXXED_TALK["filename"]

    def test_an_unbound_row_is_never_a_proposal_to_bind_it(
        self, source_root: Path
    ) -> None:
        path = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        rows = sweep_rows(
            [catalog_row(path, None)],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_UNBOUND
        assert rows[0]["stored_talk_filename"] is None

    def test_a_row_that_is_not_an_object_is_reported_not_dropped(
        self, source_root: Path
    ) -> None:
        """A dropped row would read as a binding with nothing wrong."""
        rows = sweep_rows(["not a record"], [VOXXED_TALK], source_root)  # type: ignore[list-item]
        assert rows[0]["disposition"] == sweep.DISPOSITION_UNASSESSABLE
        assert rows[0]["reason_codes"] == ["catalog_row_not_an_object"]


class TestSameTitleAcrossVenuesAndYears:
    def test_two_deliveries_of_one_talk_stay_distinguishable(
        self, source_root: Path
    ) -> None:
        ticino = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        belgium = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        rows = sweep_rows(
            [
                catalog_row(ticino, VOXXED_TALK["filename"]),
                catalog_row(belgium, DEVOXX_TALK["filename"]),
            ],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        assert [row["disposition"] for row in rows] == [
            sweep.DISPOSITION_CONFIRMED,
            sweep.DISPOSITION_CONFIRMED,
        ]

    def test_swapping_the_two_deliveries_contradicts_both(
        self, source_root: Path
    ) -> None:
        """Identical titles must not let one delivery's deck pass as the other's."""
        ticino = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        belgium = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        rows = sweep_rows(
            [
                catalog_row(ticino, DEVOXX_TALK["filename"]),
                catalog_row(belgium, VOXXED_TALK["filename"]),
            ],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        assert [row["disposition"] for row in rows] == [
            sweep.DISPOSITION_CONTRADICTED,
            sweep.DISPOSITION_CONTRADICTED,
        ]

    def test_the_same_venue_a_year_apart_is_not_one_delivery(
        self, source_root: Path
    ) -> None:
        later = {
            "filename": "2026-01-20-voxxed-ticino-devops-developers.md",
            "title": "DevOps for Developers",
            "conference": "Voxxed Days Ticino",
            "date": "2026-01-20",
        }
        path = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        rows = sweep_rows(
            [catalog_row(path, later["filename"])],
            [VOXXED_TALK, later],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_CONTRADICTED
        assert rows[0]["selected_talk_filename"] == VOXXED_TALK["filename"]


class TestUnrelatedDecksInNearbyDirectories:
    def test_a_second_talk_at_the_same_venue_makes_the_binding_ambiguous(
        self, source_root: Path
    ) -> None:
        """Two talks fit the directory; the deck's title says which, and both
        readings are corroborated, so nothing is proven."""
        ticino_supply_chain = {
            "filename": "2025-01-18-voxxed-ticino-supply-chain.md",
            "title": "Securing the Software Supply Chain",
            "conference": "Voxxed Days Ticino",
            "date": "2025-01-18",
        }
        path = deck(
            source_root,
            "Voxxed Days Ticino/2025/Securing the Software Supply Chain.pptx",
            title="Securing the Software Supply Chain",
        )
        rows = sweep_rows(
            [catalog_row(path, VOXXED_TALK["filename"])],
            [VOXXED_TALK, ticino_supply_chain, KUBECON_TALK],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_REVIEW_REQUIRED
        assert "identity_ambiguous_candidates" in rows[0]["reason_codes"]

    def test_a_rival_the_directory_contradicts_does_not_unseat_the_binding(
        self, source_root: Path
    ) -> None:
        """The reused-talk-family case, and why a title mismatch cannot veto.

        The deck renders KubeCon's title but sits in Ticino's 2025 directory,
        and KubeCon's venue contradicts that directory. `pptx_talk_identity`
        treats a non-agreeing title as missing corroboration rather than as
        contradiction — a deck legitimately carries a punchier title than its
        catalog entry — so the venue and year decide. Asserted here because
        the opposite rule would make every reused talk's deck unprovable.
        """
        path = deck(
            source_root,
            "Voxxed Days Ticino/2025/Securing the Software Supply Chain.pptx",
            title="Securing the Software Supply Chain",
        )
        rows = sweep_rows(
            [catalog_row(path, VOXXED_TALK["filename"])],
            [VOXXED_TALK, KUBECON_TALK],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_CONFIRMED
        kubecon = next(
            entry
            for entry in rows[0]["assessment"]["candidates"]
            if entry["talk_filename"] == KUBECON_TALK["filename"]
        )
        # The rival's own standing is still reported, so the owner sees the
        # title evidence the verdict did not act on.
        assert kubecon["agreeing"] == ["title"]
        assert kubecon["conflicting"] == ["venue"]


class TestMasterAndStaticPairs:
    def test_a_master_never_confirms_a_binding(self, source_root: Path) -> None:
        path = deck(
            source_root,
            "Voxxed Days Ticino/2025/master/DevOps for Developers.pptx",
            slides=95,
        )
        rows = sweep_rows(
            [catalog_row(path, VOXXED_TALK["filename"], slide_count=95)],
            [VOXXED_TALK],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_REVIEW_REQUIRED
        assert rows[0]["artifact_role"] == "master"
        assert "identity_non_delivery_artifact" in rows[0]["reason_codes"]

    def test_the_pair_is_told_apart_by_role_and_slide_count(
        self, source_root: Path
    ) -> None:
        """One delivery, two artifacts: only the delivery deck may be confirmed."""
        delivery = deck(
            source_root,
            "Voxxed Days Ticino/2025/DevOps for Developers.pptx",
            slides=95,
        )
        export = deck(
            source_root,
            "Voxxed Days Ticino/2025/static/DevOps for Developers.pptx",
            slides=40,
        )
        rows = sweep_rows(
            [
                catalog_row(delivery, VOXXED_TALK["filename"], slide_count=95),
                catalog_row(export, VOXXED_TALK["filename"], slide_count=40),
            ],
            [VOXXED_TALK],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_CONFIRMED
        assert rows[0]["artifact_role"] == "delivery"
        assert rows[1]["disposition"] == sweep.DISPOSITION_REVIEW_REQUIRED
        assert rows[1]["artifact_role"] == "static_export"
        # The counts are what tells the owner which artifact is which, so the
        # sweep reports both the deck's own count and the row's stored claim.
        assert [row["deck_slide_count"] for row in rows] == [95, 40]
        assert [row["stored_slide_count"] for row in rows] == [95, 40]

    def test_a_deck_whose_stored_count_no_longer_matches_is_visible(
        self, source_root: Path
    ) -> None:
        path = deck(
            source_root,
            "Voxxed Days Ticino/2025/DevOps for Developers.pptx",
            slides=95,
        )
        rows = sweep_rows(
            [catalog_row(path, VOXXED_TALK["filename"], slide_count=40)],
            [VOXXED_TALK],
            source_root,
        )
        assert rows[0]["deck_slide_count"] == 95
        assert rows[0]["stored_slide_count"] == 40


class TestPublishedPdfDisambiguates:
    def test_the_pdf_identity_decides_between_two_equal_candidates(self) -> None:
        """Without the PDF both deliveries agree on title; with it, one wins.

        Asserted against the identity module rather than through the sweep,
        because the sweep has no producer for this fact: the live vault's
        talk-referenced PDFs live in the vault's own `slides/` directory and
        never beside a deck, so no deterministic deck-to-PDF binding exists to
        read. Inventing one would manufacture the evidence the module refuses
        to assume. The contract is covered so a future producer inherits it.
        """
        identity = _load_script("pptx_talk_identity", "pptx_talk_identity.py")
        ambiguous = identity.assess_pptx_talk_identity(
            {
                "pptx_path": "Decks/DevOps for Developers.pptx",
                "rendered_title": "DevOps for Developers",
            },
            [VOXXED_TALK, DEVOXX_TALK],
        )
        assert ambiguous.verdict == "review_required"
        decided = identity.assess_pptx_talk_identity(
            {
                "pptx_path": "Decks/DevOps for Developers.pptx",
                "rendered_title": "DevOps for Developers",
                "published_pdf_talk_filename": VOXXED_TALK["filename"],
            },
            [VOXXED_TALK, DEVOXX_TALK],
        )
        assert decided.verdict == "matched"
        assert decided.selected_talk_filename == VOXXED_TALK["filename"]


class TestDamagedDecks:
    def test_damage_weakens_evidence_never_the_requirement(
        self, source_root: Path
    ) -> None:
        (source_root / "Voxxed Days Ticino" / "2025").mkdir(parents=True)
        broken = "Voxxed Days Ticino/2025/DevOps for Developers.pptx"
        (source_root / broken).write_text("not a package", encoding="utf-8")
        rows = sweep_rows(
            [catalog_row(broken, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        # Venue and year still come from the path, so the binding is still
        # assessed — with the deck's own title absent, not waived.
        assert rows[0]["deck_facts_reason_code"] == "deck_facts_not_a_package"
        assert rows[0]["disposition"] == sweep.DISPOSITION_CONFIRMED
        assert rows[0]["observed_facts"] == []

    def test_a_damaged_deck_cannot_confirm_the_wrong_talk(
        self, source_root: Path
    ) -> None:
        (source_root / "Voxxed Days Ticino" / "2025").mkdir(parents=True)
        broken = "Voxxed Days Ticino/2025/DevOps for Developers.pptx"
        (source_root / broken).write_text("not a package", encoding="utf-8")
        rows = sweep_rows(
            [catalog_row(broken, DEVOXX_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        assert rows[0]["disposition"] == sweep.DISPOSITION_CONTRADICTED


class TestCandidateTable:
    def test_only_material_candidates_are_serialized(self, source_root: Path) -> None:
        """215 rows of six `unknown` verdicts is not evidence, it is noise."""
        path = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        rows = sweep_rows(
            [catalog_row(path, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK, KUBECON_TALK],
            source_root,
        )
        table = rows[0]["assessment"]["candidates"]
        assert rows[0]["assessment"]["candidates_assessed"] == 3
        assert all(
            any(verdict != "unknown" for verdict in entry["signals"].values())
            for entry in table
        )

    def test_the_selected_candidate_survives_the_trim(self, source_root: Path) -> None:
        """The trim must never remove the evidence behind the verdict."""
        path = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        rows = sweep_rows(
            [catalog_row(path, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK, KUBECON_TALK],
            source_root,
        )
        names = {
            entry["talk_filename"] for entry in rows[0]["assessment"]["candidates"]
        }
        assert VOXXED_TALK["filename"] in names

    def test_the_trimmed_assessment_still_authorizes_its_binding(
        self, source_root: Path
    ) -> None:
        """What the sweep reports must be what the owner gate would accept."""
        identity = _load_script("pptx_talk_identity", "pptx_talk_identity.py")
        path = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        rows = sweep_rows(
            [catalog_row(path, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK, KUBECON_TALK],
            source_root,
        )
        assessment = dict(rows[0]["assessment"])
        assessment.pop("candidates_assessed")
        assert (
            identity.binding_refusal(
                assessment,
                pptx_path=path,
                talk_filename=VOXXED_TALK["filename"],
                observed_source_identity=None,
            )
            is None
        )


class TestReport:
    def test_counts_cover_the_whole_catalog_even_when_rows_are_filtered(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        good = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        payload = database(
            [
                catalog_row(good, VOXXED_TALK["filename"]),
                catalog_row(bad, VOXXED_TALK["filename"]),
            ],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        report = sweep.execute(path, dispositions=[sweep.DISPOSITION_CONTRADICTED])
        assert report["catalog_row_count"] == 2
        assert report["disposition_counts"][sweep.DISPOSITION_CONFIRMED] == 1
        assert report["disposition_counts"][sweep.DISPOSITION_CONTRADICTED] == 1
        assert len(report["rows"]) == 1

    def test_unresolved_counts_every_binding_a_reparse_would_carry_forward(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        good = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        unbound = deck(source_root, "Decks/Loose.pptx", title="Loose")
        payload = database(
            [
                catalog_row(good, VOXXED_TALK["filename"]),
                catalog_row(bad, VOXXED_TALK["filename"]),
                catalog_row(unbound, None),
            ],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        report = sweep.execute(path)
        # Confirmed and unbound rows are resolved; only the contradiction is not.
        assert report["unresolved_binding_count"] == 1

    def test_the_report_is_stable_across_runs(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        path_a = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        payload = database(
            [catalog_row(path_a, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        first = sweep.execute(path)
        second = sweep.execute(path)
        assert first == second


class TestSourceDirectoryFallback:
    def test_an_absent_source_dir_falls_back_to_the_vault_root(
        self, tmp_path: Path
    ) -> None:
        """`schemas-db.md`: a null or absent `pptx_source_dir` means the vault root.

        Passing the absent value through would report every deck unreadable —
        a configuration default read as universal damage.
        """
        deck(tmp_path, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        payload = database(
            [
                catalog_row(
                    "Voxxed Days Ticino/2025/DevOps for Developers.pptx",
                    VOXXED_TALK["filename"],
                )
            ],
            [VOXXED_TALK, DEVOXX_TALK],
            tmp_path,
        )
        del payload["config"]["pptx_source_dir"]
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        report = sweep.execute(path)
        assert report["rows"][0]["deck_facts_reason_code"] == "deck_facts_read"
        assert report["rows"][0]["disposition"] == sweep.DISPOSITION_CONFIRMED

    @pytest.mark.parametrize("configured", [None, "", "   "])
    def test_a_blank_source_dir_falls_back_too(
        self, tmp_path: Path, configured: object
    ) -> None:
        deck(tmp_path, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        payload = database([], [VOXXED_TALK], tmp_path)
        payload["config"]["pptx_source_dir"] = configured
        assert sweep.resolve_pptx_source_dir(payload, vault_root=tmp_path) == tmp_path

    def test_a_configured_source_dir_wins(self, tmp_path: Path) -> None:
        payload = database([], [VOXXED_TALK], tmp_path / "Presentations")
        assert sweep.resolve_pptx_source_dir(payload, vault_root=tmp_path) == str(
            tmp_path / "Presentations"
        )


class TestVaultResolution:
    def test_a_vault_root_resolves_to_its_canonical_database(
        self, tmp_path: Path
    ) -> None:
        root, database_path = sweep.resolve_input(tmp_path)
        assert root == tmp_path
        assert database_path == tmp_path / "tracking-database.json"

    def test_a_database_path_resolves_to_its_parent_root(self, tmp_path: Path) -> None:
        given = tmp_path / "tracking-database.json"
        root, database_path = sweep.resolve_input(given)
        assert root == tmp_path
        assert database_path == given


class TestCli:
    def test_an_unreadable_database_reports_a_neutral_code(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        exit_code = sweep.main([str(tmp_path)])
        assert exit_code == 2
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert "error" in payload

    def test_a_swept_catalog_exits_zero_with_contradictions_present(
        self, tmp_path: Path, source_root: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A reporting tool, not a gate: preflight is what blocks."""
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        payload = database(
            [catalog_row(bad, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        exit_code = sweep.main([str(path)])
        assert exit_code == 0
        report = json.loads(capsys.readouterr().out)
        assert report["disposition_counts"][sweep.DISPOSITION_CONTRADICTED] == 1


class TestDuplicateDeliveries:
    @pytest.mark.parametrize(
        ("repair", "selected_after_repair"),
        [("clear", "alias.md"), ("retarget", "other.md"), ("remove", None)],
    )
    def test_preflight_and_writer_recheck_alias_evidence_before_sweep(
        self,
        tmp_path: Path,
        source_root: Path,
        preflight_vault,
        mutate_tracking_database,
        repair: str,
        selected_after_repair: str | None,
    ) -> None:
        relative = deck(source_root, "JCON/Europe/2024/DevOps for Developers.pptx")
        relation = {"type": "duplicate", "target_filename": "target.md"}
        target = {"filename": "target.md", "date": "2024-05-16"}
        alias = {
            **target,
            "filename": "alias.md",
            "conference": "JCON",
            "source_relation": relation,
        }
        other = {**target, "filename": "other.md"}
        initial = database(
            [catalog_row(relative, target["filename"])],
            [target, alias, other],
            source_root,
        )
        db_path = tmp_path / "tracking-database.json"
        db_path.write_text(json.dumps(initial), encoding="utf-8")
        report = sweep.execute(db_path, emit_mutations=True)
        proof_mutations = report["proof_plan"]["mutations"]
        proven, _ = mutate_tracking_database.build_candidate(initial, proof_mutations)
        stored = proven["pptx_catalog"][0]["identity_assessment"]
        assert stored["evidence_talk_filename"] == "alias.md"

        def binding_findings():
            validator = preflight_vault.VaultPreflight(proven, tmp_path, db_path)
            validator.config = proven["config"]
            validator._check_pptx_talk_identity()
            return validator.findings

        assert binding_findings() == []
        for db in (initial, proven):
            if repair == "clear":
                del db["talks"][1]["source_relation"]
            elif repair == "retarget":
                db["talks"][1]["source_relation"] = relation | {
                    "target_filename": "other.md"
                }
            else:
                del db["talks"][1]

        [finding] = binding_findings()
        assert finding["code"] == "pptx_talk_binding_unproven"
        assert finding["severity"] == "blocking"
        assert finding["actual"]["refusal"] == "identity_evidence_relation_changed"
        with pytest.raises(
            mutate_tracking_database.TrackingDatabaseMutationError,
            match="identity_evidence_relation_changed",
        ):
            mutate_tracking_database.build_candidate(initial, proof_mutations)

        db_path.write_text(json.dumps(proven), encoding="utf-8")
        reassessed = sweep.execute(db_path, emit_mutations=True)
        [row] = reassessed["rows"]
        assert row["assessment"]["source_identity"] == stored["source_identity"]
        assert row["selected_talk_filename"] == selected_after_repair
        assert reassessed["proof_plan"]["mutations"] == []
        [sever] = reassessed["mutation_plan"]["mutations"]
        assert sever["kind"] == "sever_pptx_talk_binding"
        recovered, _ = mutate_tracking_database.build_candidate(proven, [sever])
        assert recovered["pptx_catalog"][0]["talk_filename"] is None
        assert recovered["pptx_catalog"][0]["identity_assessment"] is None

    @pytest.mark.parametrize("with_rival", [False, True])
    @pytest.mark.parametrize("target_date", ["2024-05-16", "2025-05-16"])
    def test_duplicate_only_venue_proves_the_target(
        self, source_root: Path, with_rival: bool, target_date: str
    ) -> None:
        relative = deck(source_root, "JCON/Europe/2024/DevOps for Developers.pptx")
        target = {"filename": "target.md", "date": target_date}
        alias = {
            **target,
            "filename": "alias.md",
            "conference": "JCON",
            "date": "2024-05-16",
            "source_relation": {
                "type": "duplicate",
                "target_filename": target["filename"],
            },
        }
        talks = [target, alias]
        if with_rival:
            talks.append(DEVOXX_TALK)

        [row] = sweep_rows(
            [catalog_row(relative, target["filename"])], talks, source_root
        )

        assert row["disposition"] == "binding_confirmed"
        assert row["selected_talk_filename"] == target["filename"]
        candidates = {
            candidate["talk_filename"]: candidate
            for candidate in row["assessment"]["candidates"]
        }
        assert candidates[target["filename"]]["signals"]["venue"] == "agree"
        assert candidates[target["filename"]]["signals"]["delivery_year"] == "agree"
        assert row["assessment"]["evidence_talk_filenames"] == {
            target["filename"]: alias["filename"]
        }
        if with_rival:
            assert candidates[DEVOXX_TALK["filename"]]["signals"]["venue"] == "conflict"
        proof = sweep.stored_proof(row["assessment"])
        assert "evidence_talk_filenames" not in proof
        assert proof["evidence_talk_filename"] == alias["filename"]
        assert (
            sweep.binding_refusal(
                proof,
                pptx_path=relative,
                talk_filename=target["filename"],
                observed_source_identity=None,
                resolve_evidence_talk=sweep.resolved_talk_filenames(
                    sweep.talks_by_filename({"talks": talks})
                ).get,
            )
            is None
        )

    @pytest.mark.parametrize(
        "relative,conference,target,duplicate,bound,status,disposition",
        [
            (
                "JCON/Europe/2024/DevOps for Developers 2.pptx",
                "JCON",
                "2024-05-16-jcon-devops-developers.md",
                "2024-05-13-jcon-europe-2024-devops-for-java-developers-or.md",
                True,
                "skipped_duplicate",
                "binding_confirmed",
            ),
            (
                "Devoxx/Belgium/2024/DevOps for Developers.pptx",
                "Devoxx Belgium",
                "2024-10-09-devoxx-belgium-2024-devops-for-java-developers-or.md",
                "2024-10-09-devoxx-devops-developers.md",
                False,
                "needs-reprocessing",
                "unbound_row",
            ),
        ],
    )
    def test_assessment_proves_the_delivery_target(
        self,
        source_root,
        relative,
        conference,
        target,
        duplicate,
        bound,
        status,
        disposition,
    ) -> None:
        pptx_path = deck(source_root, relative)
        delivery = {
            "filename": target,
            "title": "DevOps for Developers",
            "conference": conference,
            "date": target[:10],
        }
        if bound:
            delivery["pptx_path"] = pptx_path
        alias = {
            **delivery,
            "filename": duplicate,
            "date": duplicate[:10],
            "status": status,
            "source_relation": {"type": "duplicate", "target_filename": target},
        }
        [row] = sweep_rows(
            [catalog_row(pptx_path, target if bound else None)],
            [alias, delivery],
            source_root,
        )
        assert row["disposition"] == disposition
        assert row["verdict"] == "matched"
        assert row["selected_talk_filename"] == target
        assert row["assessment"]["candidates_assessed"] == 1

    @pytest.mark.parametrize(
        "target_filename",
        [
            None,
            "unknown.md",
            VOXXED_TALK["filename"],
            "cycle.md",
        ],
        ids=["missing-target", "unknown-target", "self-link", "cycle"],
    )
    def test_invalid_duplicate_links_refuse_the_report(
        self, tmp_path, source_root, capsys, target_filename
    ) -> None:
        relative = "Voxxed Days Ticino/2025/DevOps for Developers.pptx"
        relation = {"type": "duplicate"}
        if target_filename is not None:
            relation["target_filename"] = target_filename
        talks = [{**VOXXED_TALK, "source_relation": relation}]
        if target_filename == "cycle.md":
            talks.append(
                {
                    "filename": target_filename,
                    "source_relation": {
                        "type": "duplicate",
                        "target_filename": VOXXED_TALK["filename"],
                    },
                }
            )
        payload = database(
            [catalog_row(relative, VOXXED_TALK["filename"])],
            talks,
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        assert sweep.main([str(path), "--emit-mutations"]) == 2
        report = json.loads(capsys.readouterr().out)
        assert report["ok"] is False
        assert report["code"] == "pptx_duplicate_target_invalid"
        assert "mutation_plan" not in report

    def test_shift_binding_moves_to_the_proven_target(
        self, tmp_path, source_root
    ) -> None:
        mutate = _load_script("mutate_tracking_database", "mutate-tracking-database.py")
        relative = deck(
            source_root, "Infobip Shift/Miami 2024/DevOps for Developers.pptx"
        )
        target = (
            "2024-04-23-shift-miami-2024-baruch-sadogursky-devops-for-developers.md"
        )
        duplicate = "2024-04-23-shift-devops-developers.md"
        delivery = {
            "filename": target,
            "title": "DevOps for Developers",
            "conference": "Infobip Shift Miami",
            "date": "2024-04-23",
            "pptx_path": relative,
        }
        alias = {
            **delivery,
            "filename": duplicate,
            "status": "needs-reprocessing",
            "source_relation": {"type": "duplicate", "target_filename": target},
        }
        stored = catalog_row(relative, duplicate)
        payload = database([stored], [alias, delivery], source_root)
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = sweep.execute(path, emit_mutations=True)
        assert report["rows"][0]["disposition"] == "binding_contradicted"
        assert report["rows"][0]["selected_talk_filename"] == target
        assert report["mutation_plan"]["mutations"] == []
        assert report["proof_plan"]["mutations"] == []
        plan = report["move_plan"]
        assert set(plan) == {"schema_version", "mutations"}
        sever, record = plan["mutations"]
        assert sever["kind"] == "sever_pptx_talk_binding"
        assert sever["expect"] == stored
        assert sever["expect_talk_pptx_path"] == relative
        assert record["kind"] == "record_pptx"
        assert record["expect"] == {**stored, "matched": False, "talk_filename": None}
        assert record["expect_talk_pptx_path"] == relative
        candidate, _ = mutate.build_candidate(payload, plan["mutations"])
        assert "pptx_path" not in candidate["talks"][0]
        assert candidate["talks"][1]["pptx_path"] == relative
        [moved] = candidate["pptx_catalog"]
        assert moved["talk_filename"] == target
        assert moved["identity_assessment"]["selected_talk_filename"] == target
        assert (
            sweep.sweep_catalog(candidate, pptx_source_dir=source_root)[0][
                "disposition"
            ]
            == "binding_confirmed"
        )

        for talk in payload["talks"]:
            original = talk.pop("pptx_path")
            with pytest.raises(
                mutate.TrackingDatabaseMutationError, match="precondition"
            ):
                mutate.build_candidate(payload, plan["mutations"])
            assert payload["pptx_catalog"] == [stored]
            talk["pptx_path"] = original

        payload["talks"][1]["pptx_path"] = "other.pptx"
        path.write_text(json.dumps(payload), encoding="utf-8")
        assert sweep.execute(path, emit_mutations=True)["move_plan"]["mutations"] == []

    def test_duplicate_binding_blocks_a_second_decks_proof(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        first = deck(source_root, "Voxxed Days Ticino/2025/One.pptx")
        second = deck(source_root, "Voxxed Days Ticino/2025/Two.pptx")
        target = {**VOXXED_TALK, "filename": "target.md", "pptx_path": first}
        alias = {
            **VOXXED_TALK,
            "filename": "alias.md",
            "source_relation": {"type": "duplicate", "target_filename": "target.md"},
        }
        payload = database(
            [catalog_row(first, "alias.md"), catalog_row(second, "target.md")],
            [target, alias],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = sweep.execute(path, emit_mutations=True)

        assert [row["disposition"] for row in report["rows"]] == [
            "binding_contradicted",
            "binding_confirmed",
        ]
        assert report["move_plan"]["mutations"] == []
        assert report["proof_plan"]["mutations"] == []
        assert report["mutation_findings"] == [
            {
                "index": 0,
                "plan": "move_plan",
                "reason_code": "delivery_points_to_another_deck",
            },
            {
                "index": 1,
                "plan": "proof_plan",
                "reason_code": "competing_delivery_claims",
            },
        ]

    def test_proof_is_held_while_a_sibling_points_to_another_deck(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        mutate = _load_script("mutate_tracking_database", "mutate-tracking-database.py")
        first = deck(source_root, "Voxxed Days Ticino/2025/One.pptx")
        second = deck(source_root, "Voxxed Days Ticino/2025/Two.pptx")
        target = {**VOXXED_TALK, "filename": "target.md", "pptx_path": first}
        alias = {
            **VOXXED_TALK,
            "filename": "alias.md",
            "source_relation": {"type": "duplicate", "target_filename": "target.md"},
        }
        sibling = {**alias, "filename": "sibling.md", "pptx_path": first}
        payload = database(
            [catalog_row(first, "alias.md"), catalog_row(second, "target.md")],
            [target, alias, sibling],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = sweep.execute(path, emit_mutations=True)
        assert report["proof_plan"]["mutations"] == []
        assert {
            (item["plan"], item["reason_code"]) for item in report["mutation_findings"]
        } >= {("proof_plan", "competing_delivery_claims")}

        # Apply the sever plan, then re-sweep: no record may still name the
        # severed deck, so nothing is left to be silently overwritten.
        candidate, _ = mutate.build_candidate(
            payload, report["mutation_plan"]["mutations"]
        )
        assert not [t for t in candidate["talks"] if t.get("pptx_path") == first]
        path.write_text(json.dumps(candidate), encoding="utf-8")
        again = sweep.execute(path, emit_mutations=True)
        assert [m["record"]["pptx_path"] for m in again["proof_plan"]["mutations"]] == [
            second
        ]

        # A pointer left on a sibling for a deck the proof does not name holds it.
        held = json.loads(json.dumps(candidate))
        held["talks"][2]["pptx_path"] = first
        path.write_text(json.dumps(held), encoding="utf-8")
        held_report = sweep.execute(path, emit_mutations=True)
        assert held_report["proof_plan"]["mutations"] == []
        assert held_report["mutation_findings"][0]["plan"] == "proof_plan"

    def test_move_leaves_no_sibling_pointer_naming_the_deck(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        mutate = _load_script("mutate_tracking_database", "mutate-tracking-database.py")
        relative = deck(
            source_root, "Infobip Shift/Miami 2024/DevOps for Developers.pptx"
        )
        target = (
            "2024-04-23-shift-miami-2024-baruch-sadogursky-devops-for-developers.md"
        )
        delivery = {
            "filename": target,
            "title": "DevOps for Developers",
            "conference": "Infobip Shift Miami",
            "date": "2024-04-23",
            "pptx_path": relative,
        }
        bound = {
            **delivery,
            "filename": "bound.md",
            "source_relation": {"type": "duplicate", "target_filename": target},
        }
        sibling = {**bound, "filename": "sibling.md", "pptx_path": relative}
        payload = database(
            [catalog_row(relative, "bound.md")], [bound, sibling, delivery], source_root
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        plan = sweep.execute(path, emit_mutations=True)["move_plan"]
        assert plan["mutations"]
        candidate, _ = mutate.build_candidate(payload, plan["mutations"])
        assert {
            talk["filename"]
            for talk in candidate["talks"]
            if talk.get("pptx_path") == relative
        } == {target}
        assert candidate["pptx_catalog"][0]["talk_filename"] == target

        # Each sibling clear carries its own exact expectation.
        payload["talks"][1]["pptx_path"] = "moved-away.pptx"
        with pytest.raises(mutate.TrackingDatabaseMutationError, match="precondition"):
            mutate.build_candidate(payload, plan["mutations"])

    @pytest.mark.parametrize("conflicting_filename", ["alias.md", "sibling.md"])
    def test_move_is_held_when_a_duplicate_points_to_another_deck(
        self, tmp_path: Path, source_root: Path, conflicting_filename: str
    ) -> None:
        mutate = _load_script("mutate_tracking_database", "mutate-tracking-database.py")
        first = deck(source_root, "Voxxed Days Ticino/2025/One.pptx")
        second = "Voxxed Days Ticino/2025/Two.pptx"
        target = {**VOXXED_TALK, "filename": "target.md"}
        alias = {
            **VOXXED_TALK,
            "filename": "alias.md",
            "source_relation": {"type": "duplicate", "target_filename": "target.md"},
        }
        sibling = {
            **alias,
            "filename": "sibling.md",
            "source_relation": {"type": "duplicate", "target_filename": "alias.md"},
        }
        talks = {talk["filename"]: talk for talk in [target, alias, sibling]}
        talks[conflicting_filename]["pptx_path"] = second
        payload = database(
            [catalog_row(first, "alias.md")], list(talks.values()), source_root
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = sweep.execute(path, emit_mutations=True)

        [row] = report["rows"]
        assert row["disposition"] == "binding_contradicted"
        assert row["selected_talk_filename"] == "target.md"
        assert report["move_plan"]["mutations"] == []
        assert report["proof_plan"]["mutations"] == []
        assert report["mutation_findings"] == [
            {
                "index": 0,
                "plan": "move_plan",
                "reason_code": "delivery_points_to_another_deck",
            }
        ]
        assert report["mutation_plan"]["mutations"][0]["expect_pointers"] == {
            conflicting_filename: second
        }
        candidate, _ = mutate.build_candidate(
            payload, report["mutation_plan"]["mutations"]
        )
        assert candidate["pptx_catalog"][0]["talk_filename"] is None
        assert all("pptx_path" not in talk for talk in candidate["talks"])


class TestSeverPlan:
    def _plan(self, tmp_path: Path, source_root: Path, rows, talks):
        payload = database(rows, talks, source_root)
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return sweep.execute(path, emit_mutations=True)["mutation_plan"]

    def test_a_contradicted_binding_is_severed(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        plan = self._plan(
            tmp_path,
            source_root,
            [catalog_row(bad, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
        )

        assert [m["kind"] for m in plan["mutations"]] == ["sever_pptx_talk_binding"]
        assert plan["mutations"][0]["pptx_path"] == bad

    def test_a_confirmed_binding_is_absent_from_the_plan(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """Proving a binding is `record_pptx`'s job; a sever plan that also
        carried proofs would be two decisions in one file."""
        good = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        plan = self._plan(
            tmp_path,
            source_root,
            [catalog_row(good, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
        )

        assert plan["mutations"] == []

    def test_an_unbound_row_is_never_severed(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        loose = deck(source_root, "Decks/Loose.pptx", title="Loose")
        plan = self._plan(
            tmp_path, source_root, [catalog_row(loose, None)], [VOXXED_TALK]
        )

        assert plan["mutations"] == []

    def test_the_plan_carries_both_exact_preconditions(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """Assessed at one moment, applied at another: anything that moved in
        between must fail the apply rather than sever silently."""
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        row = catalog_row(bad, VOXXED_TALK["filename"])
        bound_talk = {**VOXXED_TALK, "pptx_path": bad}
        plan = self._plan(tmp_path, source_root, [row], [bound_talk, DEVOXX_TALK])

        mutation = plan["mutations"][0]
        assert mutation["expect"] == row
        assert mutation["expect_talk_pptx_path"] == bad

    def test_a_talk_that_never_named_a_deck_expects_the_missing_marker(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """Expecting null and expecting absent are different preconditions."""
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        plan = self._plan(
            tmp_path,
            source_root,
            [catalog_row(bad, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
        )

        assert plan["mutations"][0]["expect_talk_pptx_path"] == {"$missing": True}

    def test_the_plan_ignores_the_disposition_filter(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """A plan that inherited `--dispositions` would sever only what the
        operator happened to be reading."""
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        payload = database(
            [catalog_row(bad, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = sweep.execute(
            path,
            dispositions=[sweep.DISPOSITION_CONFIRMED],
            emit_mutations=True,
        )

        assert report["rows"] == []
        assert len(report["mutation_plan"]["mutations"]) == 1

    def test_no_plan_without_the_flag(self, tmp_path: Path, source_root: Path) -> None:
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        payload = database(
            [catalog_row(bad, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        assert "mutation_plan" not in sweep.execute(path)

    def test_two_severs_naming_one_talk_clear_its_path_once(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """The live catalog has exactly this: two UberConf 2024 decks bound to
        one delivery. Snapshotting the stored value for both makes the second
        mutation fail a precondition the first one made false."""
        first = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        second = deck(source_root, "Devoxx Belgium/2024/Another Deck.pptx")
        bound = {**VOXXED_TALK, "pptx_path": first}
        plan = self._plan(
            tmp_path,
            source_root,
            [
                catalog_row(first, VOXXED_TALK["filename"]),
                catalog_row(second, VOXXED_TALK["filename"]),
            ],
            [bound, DEVOXX_TALK],
        )

        assert len(plan["mutations"]) == 2
        assert plan["mutations"][0]["expect_talk_pptx_path"] == first
        assert plan["mutations"][1]["expect_talk_pptx_path"] == {"$missing": True}


class TestProofPlan:
    def _plans(self, tmp_path: Path, source_root: Path, rows, talks):
        payload = database(rows, talks, source_root)
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        report = sweep.execute(path, emit_mutations=True)
        return report["mutation_plan"], report["proof_plan"]

    def test_a_confirmed_binding_gets_its_proof_written(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """A confirmed binding is not yet a proven one — preflight blocks a row
        that names a talk without an assessment."""
        good = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        _sever, proof = self._plans(
            tmp_path,
            source_root,
            [catalog_row(good, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
        )

        assert [m["kind"] for m in proof["mutations"]] == ["record_pptx"]
        record = proof["mutations"][0]["record"]
        assert record["talk_filename"] == VOXXED_TALK["filename"]
        assert record["identity_assessment"]["verdict"] == "matched"

    def test_the_written_proof_satisfies_the_owner_gate(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """What the plan writes must be what `record_pptx` would accept."""
        identity = _load_script("pptx_talk_identity", "pptx_talk_identity.py")
        good = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        _sever, proof = self._plans(
            tmp_path,
            source_root,
            [catalog_row(good, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
        )
        record = proof["mutations"][0]["record"]

        assert (
            identity.binding_refusal(
                record["identity_assessment"],
                pptx_path=record["pptx_path"],
                talk_filename=record["talk_filename"],
                observed_source_identity=None,
            )
            is None
        )

    @pytest.mark.parametrize(
        "edited",
        [
            "selected",
            "evidence",
            "rival",
            "rival_alias",
            "omitted",
            "noop",
            "same_year",
            "same_event_alias",
            "empty_speaker",
            "same_normalized_title",
        ],
    )
    def test_reviewed_metadata_edit_clears_catalog_proofs(
        self,
        tmp_path: Path,
        source_root: Path,
        preflight_vault,
        mutate_tracking_database,
        edited: str,
    ) -> None:
        relative = deck(
            source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx"
        )
        selected = {**VOXXED_TALK, "title": ""}
        unrelated = {"filename": "other.md"}
        talks = [selected, DEVOXX_TALK, unrelated]
        if edited == "evidence":
            evidence = {
                **selected,
                "filename": "alias.md",
                "source_relation": {
                    "type": "duplicate",
                    "target_filename": selected["filename"],
                },
            }
            del selected["conference"]
            talks.append(evidence)
            edited_talk = evidence
        elif edited == "rival_alias":
            edited_talk = {
                **VOXXED_TALK,
                "filename": "rival-alias.md",
                "date": "2024-01-17",
                "source_relation": {
                    "type": "duplicate",
                    "target_filename": DEVOXX_TALK["filename"],
                },
            }
            talks.append(edited_talk)
        else:
            edited_talk = {
                "rival": DEVOXX_TALK,
                "omitted": unrelated,
                "noop": DEVOXX_TALK,
            }.get(edited, selected)
        payload = database(
            [catalog_row(relative, selected["filename"])], talks, source_root
        )
        assert "speaker_name" not in payload["config"]
        db_path = tmp_path / "tracking-database.json"
        db_path.write_text(json.dumps(payload), encoding="utf-8")
        initial_plan = sweep.execute(db_path, emit_mutations=True)["proof_plan"]
        proven, _ = mutate_tracking_database.build_candidate(
            payload, initial_plan["mutations"]
        )
        stored = proven["pptx_catalog"][0]["identity_assessment"]
        candidates = {candidate["talk_filename"] for candidate in stored["candidates"]}
        assert DEVOXX_TALK["filename"] in candidates
        assert unrelated["filename"] not in candidates
        if edited == "evidence":
            assert stored["evidence_talk_filename"] == edited_talk["filename"]
            assert edited_talk["filename"] not in candidates

        if edited == "rival_alias":
            assert edited_talk["filename"] not in candidates
            assert stored["evidence_talk_filename"] != edited_talk["filename"]

        original = json.dumps(proven)
        db_path.write_text(original, encoding="utf-8")
        stale_plan = sweep.execute(db_path, emit_mutations=True)["proof_plan"]
        field, value = {
            "rival_alias": ("date", "2025-01-17"),
            "rival": ("title", "Microservices in Practice"),
            "same_year": ("date", "2025-01-18"),
            "same_event_alias": ("conference", "Voxxed Days Ticino 2025"),
            "same_normalized_title": ("title", "DEVOPS for Developers!"),
        }.get(edited, ("title", "DevOps for Developers"))
        if edited == "same_normalized_title":
            edited_talk = DEVOXX_TALK
        mutation = {
            "kind": "apply_reviewed_metadata",
            "filename": edited_talk["filename"],
            "expect": {field: edited_talk.get(field, {"$missing": True})},
            "set": {field: value},
        }
        if edited == "empty_speaker":
            mutation = {
                "kind": "set_config",
                "path": ["speaker_name"],
                "expect": {"$missing": True},
                "value": "",
            }
        plan = {
            "schema_version": stale_plan["schema_version"],
            "mutations": [mutation],
        }
        plan_path = tmp_path / "metadata-plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        dry_run = mutate_tracking_database.execute(
            db_path, plan_path, apply=False, expected_sha256=None
        )
        cleared = [
            change["identity"]
            for change in dry_run["changes"]
            if change["kind"] == "clear_pptx_identity_assessment"
        ]
        assert db_path.read_text(encoding="utf-8") == original
        preserves_proof = edited in {
            "noop",
            "same_year",
            "same_event_alias",
            "empty_speaker",
            "same_normalized_title",
        }
        assert cleared == ([] if preserves_proof else [relative])
        applied = mutate_tracking_database.execute(
            db_path, plan_path, apply=True, expected_sha256=dry_run["input_sha256"]
        )
        assert applied["changes"] == dry_run["changes"]
        edited_database = json.loads(db_path.read_text(encoding="utf-8"))
        [row] = edited_database["pptx_catalog"]
        if not cleared:
            if edited == "empty_speaker":
                assert edited_database["config"]["speaker_name"] == ""
            else:
                edited_record = next(
                    talk
                    for talk in edited_database["talks"]
                    if talk["filename"] == edited_talk["filename"]
                )
                assert edited_record[field] == value
            assert row == proven["pptx_catalog"][0]
            validator = preflight_vault.VaultPreflight(
                edited_database, tmp_path, db_path
            )
            validator.config = edited_database["config"]
            validator._check_pptx_talk_identity()
            assert validator.findings == []
            return

        assert row == {
            **proven["pptx_catalog"][0],
            "identity_assessment": {
                "schema_version": 6,
                "pptx_path": relative,
                "verdict": "review_required",
                "artifact_role": "delivery",
                "selected_talk_filename": None,
                "evidence_talk_filename": None,
                "reason_codes": ["identity_invalidated_by_vocabulary_change"],
                "source_identity": None,
                "candidates": [],
            },
        }
        validator = preflight_vault.VaultPreflight(edited_database, tmp_path, db_path)
        validator.config = edited_database["config"]
        validator._check_pptx_talk_identity()
        [finding] = validator.findings
        assert finding["severity"] == "blocking"
        assert finding["code"] == "pptx_talk_binding_unproven"
        assert (
            finding["actual"]["refusal"] == "identity_invalidated_by_vocabulary_change"
        )
        assert "Run the PPTX talk identity sweep" in finding["message"]
        with pytest.raises(
            mutate_tracking_database.TrackingDatabaseMutationError,
            match=r"pptx_catalog\[.*\] precondition failed",
        ):
            mutate_tracking_database.build_candidate(
                edited_database, stale_plan["mutations"]
            )

        refreshed = sweep.execute(db_path, emit_mutations=True)
        if edited in {"rival_alias", "omitted"}:
            [reassessed] = refreshed["rows"]
            assert "identity_ambiguous_candidates" in reassessed["reason_codes"]
            assert refreshed["proof_plan"]["mutations"] == []
            return

        assert refreshed["mutation_plan"]["mutations"] == []
        [proof] = refreshed["proof_plan"]["mutations"]
        repaired, _ = mutate_tracking_database.build_candidate(edited_database, [proof])
        assessment = repaired["pptx_catalog"][0]["identity_assessment"]
        assert assessment["verdict"] == "matched"
        assert assessment["source_identity"] == stored["source_identity"]
        assert assessment["candidates"] != stored["candidates"]
        validator = preflight_vault.VaultPreflight(repaired, tmp_path, db_path)
        validator.config = repaired["config"]
        validator._check_pptx_talk_identity()
        assert validator.findings == []

    @pytest.mark.parametrize("scenario", ["record_pptx", "net_zero", "speaker_name"])
    def test_proof_invalidation_uses_final_identity_inputs(
        self,
        tmp_path: Path,
        source_root: Path,
        mutate_tracking_database,
        scenario: str,
    ) -> None:
        relative = "Voxxed Days Ticino/2025/DevOps for Developers.pptx"
        speaker = "Art Vandelay"
        rival = {"filename": "other.md", "title": "Unrelated Subject"}
        if scenario == "speaker_name":
            rival["title"] = f"The Story of {speaker}"
        write_deck(
            source_root,
            relative,
            full_deck_members(
                slide_titles=[VOXXED_TALK["title"]],
                runs=[VOXXED_TALK["title"], speaker],
                slides=42,
            ),
        )
        payload = database(
            [catalog_row(relative, VOXXED_TALK["filename"])],
            [VOXXED_TALK, rival],
            source_root,
        )
        payload["config"]["speaker_name"] = speaker
        db_path = tmp_path / "tracking-database.json"
        db_path.write_text(json.dumps(payload), encoding="utf-8")
        plan = sweep.execute(db_path, emit_mutations=True)["proof_plan"]
        [record_proof] = plan["mutations"]
        assert record_proof["record"]["identity_assessment"]["verdict"] == "matched"

        metadata_edit = {
            "kind": "apply_reviewed_metadata",
            "filename": rival["filename"],
            "expect": {"title": rival["title"]},
            "set": {"title": VOXXED_TALK["title"]},
        }
        if scenario == "record_pptx":
            plan["mutations"] = [metadata_edit, record_proof]
        else:
            payload, _ = mutate_tracking_database.build_candidate(
                payload, [record_proof]
            )
            if scenario == "net_zero":
                plan["mutations"] = [
                    metadata_edit,
                    {
                        **metadata_edit,
                        "expect": metadata_edit["set"],
                        "set": metadata_edit["expect"],
                    },
                ]
            else:
                plan["mutations"] = [
                    {
                        "kind": "set_config",
                        "path": ["speaker_name"],
                        "expect": speaker,
                        "delete": True,
                    }
                ]

        db_path.write_text(json.dumps(payload), encoding="utf-8")
        original = db_path.read_bytes()
        plan_path = tmp_path / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        dry_run = mutate_tracking_database.execute(
            db_path, plan_path, apply=False, expected_sha256=None
        )
        assert db_path.read_bytes() == original
        assert [
            change["identity"]
            for change in dry_run["changes"]
            if change["kind"] == "clear_pptx_identity_assessment"
        ] == ([] if scenario == "net_zero" else [relative])
        applied = mutate_tracking_database.execute(
            db_path, plan_path, apply=True, expected_sha256=dry_run["input_sha256"]
        )
        assert applied["changes"] == dry_run["changes"]
        result = json.loads(db_path.read_bytes())
        if scenario == "net_zero":
            assert result == payload
        else:
            [row] = result["pptx_catalog"]
            assert row["identity_assessment"]["reason_codes"] == [
                "identity_invalidated_by_vocabulary_change"
            ]
            assert row["talk_filename"] == record_proof["record"]["talk_filename"]
            [reassessed] = sweep.execute(db_path)["rows"]
            assert "identity_ambiguous_candidates" in reassessed["reason_codes"]

    @pytest.mark.parametrize("version", [2, 3, 4, 5])
    def test_the_sweep_reassesses_an_earlier_proof_for_unchanged_bytes(
        self, tmp_path: Path, source_root: Path, mutate_tracking_database, version: int
    ) -> None:
        good = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        row = catalog_row(good, VOXXED_TALK["filename"])
        original = sweep_rows([row], [VOXXED_TALK], source_root)[0]["assessment"]
        old_proof = sweep.stored_proof(original) | {"schema_version": version}
        if version < 4:
            del old_proof["evidence_talk_filename"]
        row.update(
            schema_version=sweep.PPTX_CATALOG_RECORD_SCHEMA_VERSION,
            visual_evidence=None,
            identity_assessment=old_proof,
        )
        talks = [VOXXED_TALK, DEVOXX_TALK]

        sever, proof = self._plans(tmp_path, source_root, [row], talks)

        assert sever["mutations"] == []
        (mutation,) = proof["mutations"]
        assert mutation["expect"] == row
        new_proof = mutation["record"]["identity_assessment"]
        assert new_proof["schema_version"] == 6
        assert new_proof["source_identity"] == old_proof["source_identity"]
        assert new_proof["candidates"] != old_proof["candidates"]
        candidate, _ = mutate_tracking_database.build_candidate(
            database([row], talks, source_root), proof["mutations"]
        )
        assert candidate["pptx_catalog"][0]["identity_assessment"] == new_proof

    @pytest.mark.parametrize(
        "change", ["none", "bytes", "delivery", "malformed", "mirror"]
    )
    def test_reproof_preserves_receipt_only_for_same_delivery_and_bytes(
        self, tmp_path: Path, source_root: Path, mutate_tracking_database, change: str
    ) -> None:
        relative = deck(
            source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx"
        )
        row = catalog_row(relative, VOXXED_TALK["filename"])
        talks = [VOXXED_TALK, DEVOXX_TALK]
        [assessed] = sweep_rows([row], talks, source_root)
        old_proof = sweep.stored_proof(assessed["assessment"]) | {"schema_version": 4}
        artifact = tmp_path / "extraction.json"
        artifact.write_bytes(b"{}")
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        receipt = {
            "outcome": "succeeded",
            "extractor_schema_version": 4,
            "pipeline_version": "1.5.0",
            "source_fingerprint": old_proof["source_identity"],
            "artifact": {"path": artifact.name, "sha256": digest},
        }
        row.update(
            schema_version=sweep.PPTX_CATALOG_RECORD_SCHEMA_VERSION,
            identity_assessment=old_proof,
            visual_extracted=True,
            visual_evidence=receipt,
        )

        def classify(record):
            return classify_pptx_visual_evidence(
                record,
                extractor_schema_version=4,
                pipeline_version="1.5.0",
                observed_source_fingerprint=sweep.read_deck_identity_facts(
                    relative, source_root
                ).source_identity,
                observed_artifact_digest=digest,
            )

        assert classify(row) == "current"
        if change == "malformed":
            receipt["artifact"] = None
        if change == "mirror":
            row["visual_extracted"] = False
        if change == "bytes":
            deck(source_root, relative, slides=43)
        _, proof = self._plans(tmp_path, source_root, [row], talks)
        payload = database([row], talks, source_root)
        (mutation,) = proof["mutations"]
        if change == "delivery":
            # The sweep severs unrelated bindings. Exercise its proof-record
            # builder directly for a replacement that names a different delivery.
            row.update(talk_filename=DEVOXX_TALK["filename"])
            mutation = sweep._record_proof_mutation(
                row,
                VOXXED_TALK,
                mutation["record"]["identity_assessment"],
                sweep.resolved_talk_filenames(sweep.talks_by_filename(payload)),
            )

        assert mutation["expect"] == row
        plan_path = tmp_path / "proof.json"
        plan_path.write_text(json.dumps({**proof, "mutations": [mutation]}))
        db_path = tmp_path / "tracking-database.json"
        db_path.write_text(json.dumps(payload))
        dry_run = mutate_tracking_database.execute(
            db_path, plan_path, apply=False, expected_sha256=None
        )
        mutate_tracking_database.execute(
            db_path, plan_path, apply=True, expected_sha256=dry_run["input_sha256"]
        )
        [updated] = json.loads(db_path.read_bytes())["pptx_catalog"]
        assert updated["talk_filename"] == VOXXED_TALK["filename"]
        assert updated["identity_assessment"]["schema_version"] == 6
        preserved = change == "none"
        classification = classify(updated)
        assert classification == ("current" if preserved else "pending")
        assert pptx_visual_evidence_needs_extraction(classification) == (not preserved)
        assert updated["visual_evidence"] == (receipt if preserved else None)
        assert updated["visual_extracted"] is preserved

    def test_two_decks_confirming_one_talk_prove_neither(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """Two decks cannot both be one talk's delivery deck. Each is assessed
        alone and each agrees, so the contradiction is only visible across rows
        — and proving either would assert what the other disproves."""
        first = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        second = deck(
            source_root, "Voxxed Days Ticino/2025/DevOps for Developers 2.pptx"
        )
        _sever, proof = self._plans(
            tmp_path,
            source_root,
            [
                catalog_row(first, VOXXED_TALK["filename"]),
                catalog_row(second, VOXXED_TALK["filename"]),
            ],
            [VOXXED_TALK, DEVOXX_TALK],
        )

        assert proof["mutations"] == []

    def test_the_proof_record_drops_the_reports_own_reading_aid(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """`candidates_assessed` is this report's field; the owner gate
        validates a closed key set and would refuse the write."""
        good = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        _sever, proof = self._plans(
            tmp_path,
            source_root,
            [catalog_row(good, VOXXED_TALK["filename"])],
            [VOXXED_TALK],
        )

        assert (
            "candidates_assessed"
            not in (proof["mutations"][0]["record"]["identity_assessment"])
        )


class TestNothingIsSilentlyLeftBound:
    def test_an_unassessable_row_is_severed_like_any_unproven_one(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """ "The assessment could not run" is the strongest form of "not
        proven", and the plan claims to sever every binding it could not."""
        assert sweep.DISPOSITION_UNASSESSABLE in sweep.SEVERABLE_DISPOSITIONS

    def test_a_row_the_plan_cannot_address_is_named_not_dropped(
        self, source_root: Path
    ) -> None:
        """A plan that quietly drops what it cannot handle reads as complete
        while leaving a binding in place.

        Exercised at the builder, because a catalog the owner reader would
        reject never reaches `execute` — which is the right upstream behaviour
        and the reason this safety net needs its own test.
        """
        payload = database([], [VOXXED_TALK], source_root)
        orphan = {
            "index": 7,
            "pptx_path": "Gone.pptx",
            "stored_talk_filename": VOXXED_TALK["filename"],
            "disposition": sweep.DISPOSITION_UNASSESSABLE,
        }

        mutations, unseverable = sweep.sever_mutations(payload, [orphan])

        assert mutations == []
        assert len(unseverable) == 1
        assert unseverable[0]["index"] == 7

    def test_a_row_resolves_by_index_not_by_its_normalized_path(
        self, source_root: Path
    ) -> None:
        """A row's `pptx_path` is the deck-facts reading's normalized text, so
        a stored path with internal double spaces would not match a
        path-keyed lookup and would drop out of the plan silently."""
        stored = "Voxxed  Days/2025/Two  Spaces.pptx"
        payload = database(
            [catalog_row(stored, VOXXED_TALK["filename"])],
            [VOXXED_TALK],
            source_root,
        )
        row = {
            "index": 0,
            # Collapsed exactly as `_text` would produce it.
            "pptx_path": "Voxxed Days/2025/Two Spaces.pptx",
            "stored_talk_filename": VOXXED_TALK["filename"],
            "disposition": sweep.DISPOSITION_CONTRADICTED,
        }

        mutations, unseverable = sweep.sever_mutations(payload, [row])

        assert unseverable == []
        assert mutations[0]["pptx_path"] == stored

    def test_a_healthy_plan_reports_nothing_unseverable(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        payload = database(
            [catalog_row(bad, VOXXED_TALK["filename"])],
            [VOXXED_TALK, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = sweep.execute(path, emit_mutations=True)

        assert len(report["mutation_plan"]["mutations"]) == 1
        assert report["unseverable"] == []


class TestThePlanOnlyEmitsWhatTheWriterAccepts:
    """A plan is a file a human reviews and then runs. One that looks
    actionable and dies partway through on a precondition the builder could
    have seen is worse than one that says up front what it cannot address.
    """

    def _row(self, **overrides: Any) -> dict[str, Any]:
        row: dict[str, Any] = {
            "index": 0,
            "pptx_path": "Deck.pptx",
            "stored_talk_filename": VOXXED_TALK["filename"],
            "disposition": sweep.DISPOSITION_CONTRADICTED,
        }
        row.update(overrides)
        return row

    @pytest.mark.parametrize("bad_path", [None, "", "   ", " Deck.pptx", 17])
    def test_a_row_with_no_usable_path_is_named_not_emitted(
        self, source_root: Path, bad_path: object
    ) -> None:
        payload = database(
            [catalog_row("Deck.pptx", VOXXED_TALK["filename"])],
            [VOXXED_TALK],
            source_root,
        )
        payload["pptx_catalog"][0]["pptx_path"] = bad_path

        mutations, unseverable = sweep.sever_mutations(payload, [self._row()])

        assert mutations == []
        assert unseverable[0]["reason"] == "catalog row has no usable pptx_path"

    def test_a_dangling_talk_filename_is_named_not_emitted(
        self, source_root: Path
    ) -> None:
        """`_talk_by_filename` raises on a talk no record carries, so a plan
        naming one dies at apply with nothing said about it beforehand."""
        payload = database(
            [catalog_row("Deck.pptx", "ghost.md")],
            [VOXXED_TALK],
            source_root,
        )

        mutations, unseverable = sweep.sever_mutations(
            payload, [self._row(stored_talk_filename="ghost.md")]
        )

        assert mutations == []
        assert "binds a talk no record carries" in unseverable[0]["reason"]

    def test_a_row_pointing_past_the_catalog_is_named(self, source_root: Path) -> None:
        payload = database([], [VOXXED_TALK], source_root)

        mutations, unseverable = sweep.sever_mutations(payload, [self._row(index=9)])

        assert mutations == []
        assert unseverable[0]["reason"] == "no catalog row at this index"

    def test_the_proof_plan_applies_the_same_preconditions(
        self, source_root: Path
    ) -> None:
        payload = database(
            [catalog_row("Deck.pptx", "ghost.md")],
            [VOXXED_TALK],
            source_root,
        )
        row = self._row(
            stored_talk_filename="ghost.md",
            disposition=sweep.DISPOSITION_CONFIRMED,
            assessment={"verdict": "matched"},
        )

        assert sweep.proof_mutations(payload, [row]) == []


class TestThePlanEnvelopesAreApplyableAsIs:
    def test_each_plan_carries_only_what_load_plan_accepts(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """`load_plan` validates a CLOSED envelope, so an extra reporting key
        makes an otherwise healthy plan un-applyable."""
        bad = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        good = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        payload = database(
            [
                catalog_row(bad, DEVOXX_TALK["filename"]),
                catalog_row(good, VOXXED_TALK["filename"]),
            ],
            [VOXXED_TALK, DEVOXX_TALK, KUBECON_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = sweep.execute(path, emit_mutations=True)

        for name in ("mutation_plan", "proof_plan", "move_plan"):
            assert report[name]["schema_version"] == 2
            assert set(report[name]) == {"schema_version", "mutations"}, name
        assert "unseverable" in report


class TestOneTalkClaimedByAWrongAndARightDeck:
    def test_severing_the_wrong_deck_spares_the_right_binding(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        """One contradicted row and one confirmed row on the same talk: the
        sever must not clear a talk-side binding that names the confirmed deck.
        """
        wrong = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        right = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        bound = {**VOXXED_TALK, "pptx_path": right}
        payload = database(
            [
                catalog_row(wrong, VOXXED_TALK["filename"]),
                catalog_row(right, VOXXED_TALK["filename"]),
            ],
            [bound, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = sweep.execute(path, emit_mutations=True)
        severs = report["mutation_plan"]["mutations"]

        assert [m["pptx_path"] for m in severs] == [wrong]
        # The precondition pins what is there; the writer then leaves it,
        # because it names a different deck.
        assert severs[0]["expect_talk_pptx_path"] == right

    def test_the_writer_leaves_that_binding_in_place(
        self, tmp_path: Path, source_root: Path
    ) -> None:
        mutate = _load_script("mutate_tracking_database", "mutate-tracking-database.py")
        wrong = deck(source_root, "Devoxx Belgium/2024/DevOps for Developers.pptx")
        right = deck(source_root, "Voxxed Days Ticino/2025/DevOps for Developers.pptx")
        bound = {**VOXXED_TALK, "pptx_path": right}
        payload = database(
            [
                catalog_row(wrong, VOXXED_TALK["filename"]),
                catalog_row(right, VOXXED_TALK["filename"]),
            ],
            [bound, DEVOXX_TALK],
            source_root,
        )
        path = tmp_path / "tracking-database.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        severs = sweep.execute(path, emit_mutations=True)["mutation_plan"]["mutations"]

        candidate, _changes = mutate.build_candidate(payload, severs)

        talk = next(
            t for t in candidate["talks"] if t["filename"] == VOXXED_TALK["filename"]
        )
        assert talk["pptx_path"] == right
        assert candidate["pptx_catalog"][0]["talk_filename"] is None
        assert candidate["pptx_catalog"][1]["talk_filename"] == VOXXED_TALK["filename"]
