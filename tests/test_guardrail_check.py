"""Tests for guardrail-check.py — profile-aware checks against outline.yaml."""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


FIXTURE = Path(__file__).parent / "fixtures" / "outline-example.yaml"


PROFILE = {
    "rhetoric_defaults": {
        "default_duration_minutes": 30,
        "profanity_calibration": "verbal-only — never on slides",
    },
    "guardrail_sources": {
        "slide_budgets": [
            {"duration_minutes": 30, "max_slides": 30},
        ],
        "act1_ratio_limits": [
            {"max_percentage": 45},
        ],
    },
    "design_rules": {
        "footer": {
            "elements": ["@speaker", "#conference"],
        },
    },
}


@pytest.fixture(scope="session")
def outline(outline_schema):
    return outline_schema.load_outline(FIXTURE)


@pytest.fixture(scope="session")
def base_data():
    return yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))


def test_main_emits_one_structured_json_report(guardrail_check, capsys):
    return_code = guardrail_check.main(["guardrail-check.py", str(FIXTURE), "-"])
    captured = capsys.readouterr()

    assert return_code == 0
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["schema_version"] == 1
    assert report["talk_title"]
    assert [check["name"] for check in report["checks"]] == [
        "Pattern history",
        "Slide budget",
        "Act 1 ratio",
        "Branding",
        "Profanity",
        "Data attribution",
        "Closing",
        "Cut lines",
    ]
    assert report["pattern_history"]["history_enabled"] is False
    assert report["pattern_history"]["suppressed_fields"]
    assert report["recurring_antipatterns"] == []
    assert report["contextual_taxonomy_scan"] == {
        "enabled": True,
        "history_independent": True,
        "scope": "current_outline",
    }
    assert report["required_companion_check"].endswith("check-rhetorical.py")


def run_footer_check(footer, profile):
    script = (
        Path(__file__).resolve().parents[1]
        / "skills/presentation-creator/scripts/guardrail-check.py"
    )

    return subprocess.run(
        [sys.executable, str(script), "--embedded-footer", footer, str(profile)],
        capture_output=True,
        text=True,
    )


def test_embedded_footer_warns_without_profile():
    result = run_footer_check("pro.ti o", "-")

    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert report["status"] == "WARN"
    assert "design_rules.footer.elements" in report["detail"]


@pytest.mark.parametrize(
    ("contents", "field"),
    [
        (
            '{"design_rules":{"footer":{"elements":"port.io"}}}',
            "design_rules.footer.elements",
        ),
        (
            '{"design_rules":{"footer":{"elements":[" "]}}}',
            "design_rules.footer.elements",
        ),
        (
            '{"design_rules":{"footer":{"elements":[1]}}}',
            "design_rules.footer.elements",
        ),
        ('{"design_rules":null}', "design_rules"),
        ('{"design_rules":{"footer":[]}}', "design_rules.footer"),
        ('{"speaker":[]}', "speaker"),
        ('{"speaker":{"handle":1}}', "speaker.handle"),
        ('{"speaker":{"website":true}}', "speaker.website"),
        (None, "speaker-profile.json"),
    ],
)
def test_embedded_footer_rejects_invalid_profile(tmp_path, contents, field):
    profile = tmp_path / "speaker-profile.json"
    if contents is not None:
        profile.write_text(contents, encoding="utf-8")

    result = run_footer_check("pro.ti o", profile)

    assert result.returncode == 2
    assert result.stdout == ""
    assert field in result.stderr
    assert "rerun" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("footer", "exit_code"),
    [
        ("@jbaruch #AIAgentsSeattle speaking.jbaru.ch", 1),
        ("@jbaruch #AIAgentsSeattle port.io speaking.jbaru.ch", 0),
    ],
)
def test_embedded_footer_gate(tmp_path, footer, exit_code):
    profile = tmp_path / "speaker-profile.json"
    profile.write_text(
        json.dumps(
            {
                "speaker": {"handle": "@jbaruch", "website": "speaking.jbaru.ch"},
                "design_rules": {
                    "footer": {
                        "elements": ["@handle", "#conference", "port.io", "website"]
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    result = run_footer_check(footer, profile)

    assert result.returncode == exit_code
    if exit_code:
        assert "port.io" in result.stderr
    else:
        assert json.loads(result.stdout)["status"] == "PASS"


def test_main_rejects_invalid_input_without_stdout(guardrail_check, tmp_path, capsys):
    missing_outline = tmp_path / "missing-outline.yaml"

    return_code = guardrail_check.main(
        ["guardrail-check.py", str(missing_outline), "-"]
    )
    captured = capsys.readouterr()

    assert return_code == 1
    assert captured.out == ""
    assert f"failed to load {missing_outline}" in captured.err


# ── Pattern-history domains ─────────────────────────────────


def _history_status(guardrail_check, *domains):
    return guardrail_check.CreatorPatternHistoryStatus(
        history_enabled=bool(domains),
        history_source="profile" if domains else None,
        profile_schema_version=5,
        scored_talk_count=12,
        reason_codes=(),
        reasons=(),
        eligible_talk_count=12,
        opportunity_rows_available=True,
        classification_fields_available=bool(domains),
        available_classification_domains=tuple(domains),
        policy_semantic_sha256="a" * 64 if domains else None,
    )


def _classified_antipatterns():
    def row(pattern_id, classification, detected_count):
        return {
            "pattern_id": pattern_id,
            "classification": classification,
            "evidence": {
                "applicable_count": 12,
                "evaluable_count": 12,
                "detected_count": detected_count,
            },
        }

    return {
        "antipattern_frequency": [
            {
                "pattern_id": "raw-occurrence-must-not-leak",
                "severity": "recurring",
            }
        ],
        "antipattern_classifications": [
            row("high", "high_frequency", 8),
            row("moderate", "moderate_frequency", 4),
            row("occasional", "occasional", 1),
            row("none", "confirmed_none", 0),
        ],
        "trend_analysis": {
            "antipattern_movements": [
                {"pattern_id": "high", "movement": "increasing"},
                {"pattern_id": "moderate", "movement": "stable"},
                {"pattern_id": "occasional", "movement": "decreasing"},
            ]
        },
    }


def test_recurring_history_requires_recurrence_domain(guardrail_check):
    status = _history_status(guardrail_check, "mastery_and_novelty")

    items = guardrail_check.recurring_pattern_history_items(
        _classified_antipatterns(), status
    )

    assert items == []


def test_recurring_history_uses_only_high_and_moderate_classifications(
    guardrail_check,
):
    status = _history_status(guardrail_check, "antipattern_recurrence")

    items = guardrail_check.recurring_pattern_history_items(
        _classified_antipatterns(), status
    )

    assert [item["pattern_id"] for item in items] == ["high", "moderate"]
    assert "raw-occurrence-must-not-leak" not in {item["pattern_id"] for item in items}
    assert [item["recurrence_classification"] for item in items] == [
        "high_frequency",
        "moderate_frequency",
    ]
    assert all("trend" not in item for item in items)


def test_recurring_history_adds_trend_only_when_trend_domain_is_available(
    guardrail_check,
):
    status = _history_status(guardrail_check, "antipattern_recurrence", "trends")

    items = guardrail_check.recurring_pattern_history_items(
        _classified_antipatterns(), status
    )

    assert [(item["pattern_id"], item["trend"]) for item in items] == [
        ("high", "increasing"),
        ("moderate", "stable"),
    ]


def test_suppressed_history_fields_follow_independent_domains(guardrail_check):
    status = _history_status(
        guardrail_check,
        "mastery_and_novelty",
        "underuse",
        "antipattern_recurrence",
    )

    suppressed = guardrail_check.suppressed_pattern_history_fields(status)

    assert "mastery_levels" not in suppressed
    assert "never_used_patterns" not in suppressed
    assert "underused_patterns" not in suppressed
    assert "recurring_antipatterns" not in suppressed
    assert "signature_combinations" in suppressed
    assert "score_trend" in suppressed
    assert "by_mode" in suppressed


# ── Slide budget ─────────────────────────────────────────────────────


def test_budget_pass(guardrail_check, outline):
    label, _ = guardrail_check.check_slide_budget(outline, PROFILE)
    assert label == "PASS"


def test_budget_fail(guardrail_check, outline_schema, base_data):
    """If the profile budget is well below the expanded slide count, FAIL."""
    data = copy.deepcopy(base_data)
    o = outline_schema.Outline.model_validate(data)
    profile = copy.deepcopy(PROFILE)
    profile["guardrail_sources"]["slide_budgets"] = [
        {"duration_minutes": 30, "max_slides": 5},
    ]
    label, _ = guardrail_check.check_slide_budget(o, profile)
    assert label == "FAIL"


def test_budget_warn_near_limit(guardrail_check, outline_schema, base_data):
    """At-or-near the budget cap → WARN."""
    data = copy.deepcopy(base_data)
    o = outline_schema.Outline.model_validate(data)
    # expanded count is 11; set budget = 11 → slack=0, within 5% → WARN
    profile = copy.deepcopy(PROFILE)
    profile["guardrail_sources"]["slide_budgets"] = [
        {"duration_minutes": 30, "max_slides": 11},
    ]
    label, _ = guardrail_check.check_slide_budget(o, profile)
    assert label == "WARN"


# ── Act 1 ratio ──────────────────────────────────────────────────────


def test_act1_ratio_pass(guardrail_check, outline):
    """Fixture's Act 1 = ch1 = 6/30 = 20%, well under the 45% cap → PASS exactly."""
    label, _ = guardrail_check.check_act1_ratio(outline, PROFILE)
    assert label == "PASS"


def test_act1_ratio_fail(guardrail_check, outline_schema, base_data):
    """Inflate the first chapter past the Act 1 limit."""
    data = copy.deepcopy(base_data)
    data["chapters"][0]["target_min"] = 20  # 20/30 = 66% > 45%
    o = outline_schema.Outline.model_validate(data)
    label, _ = guardrail_check.check_act1_ratio(o, PROFILE)
    assert label == "FAIL"


# ── Closing ──────────────────────────────────────────────────────────


def test_closing_pass(guardrail_check, outline):
    """Fixture's last chapter includes Call to Action ('Doers, write the rule...')
    and the New Bliss slide. The closing detection should find CTA + social signals."""
    label, detail = guardrail_check.check_closing(outline)
    assert label == "PASS"
    # Confirm the structured summary string is present regardless of pass/fail
    assert "summary=" in detail and "CTA=" in detail and "social=" in detail


def test_closing_fail_when_signals_missing(guardrail_check, outline_schema, base_data):
    """Strip the last chapter's slides of any closing signals."""
    data = copy.deepcopy(base_data)
    last_chapter_id = data["chapters"][-1]["id"]
    for slide in data["slides"]:
        if slide["chapter"] == last_chapter_id:
            slide["text_overlay"] = "none"
            slide["visual"] = "blank"
            slide["script"] = [{"line": "an unrelated sentence"}]
    o = outline_schema.Outline.model_validate(data)
    label, detail = guardrail_check.check_closing(o)
    assert label == "FAIL"
    assert "missing" in detail


# ── Cut lines ────────────────────────────────────────────────────────


def test_cut_lines_pass_when_chapter_cuttable(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    data["chapters"][1]["cuttable"] = True
    o = outline_schema.Outline.model_validate(data)
    profile = copy.deepcopy(PROFILE)
    profile.setdefault("rhetoric_defaults", {})["modular_design"] = True
    label, _ = guardrail_check.check_cut_lines(o, profile)
    assert label == "PASS"


def test_cut_lines_pass_when_slide_cuttable(guardrail_check, outline_schema, base_data):
    data = copy.deepcopy(base_data)
    data["slides"][-1]["cuttable"] = True
    o = outline_schema.Outline.model_validate(data)
    profile = copy.deepcopy(PROFILE)
    profile.setdefault("rhetoric_defaults", {})["modular_design"] = True
    label, _ = guardrail_check.check_cut_lines(o, profile)
    assert label == "PASS"


def test_cut_lines_fail_when_none_cuttable_and_modular_enabled(
    guardrail_check, outline
):
    """Base fixture has no cuttable markers — FAIL when profile expects modularity."""
    profile = copy.deepcopy(PROFILE)
    profile.setdefault("rhetoric_defaults", {})["modular_design"] = True
    label, _ = guardrail_check.check_cut_lines(outline, profile)
    assert label == "FAIL"


def test_cut_lines_pass_when_modular_disabled(guardrail_check, outline):
    """Speakers without modular_design opt out of the cut-lines requirement."""
    profile = copy.deepcopy(PROFILE)
    profile.setdefault("rhetoric_defaults", {})["modular_design"] = False
    label, detail = guardrail_check.check_cut_lines(outline, profile)
    assert label == "PASS"
    assert "modular_design disabled" in detail


# ── Profanity ────────────────────────────────────────────────────────


def test_profanity_pass_clean(guardrail_check, outline):
    label, _ = guardrail_check.check_profanity(outline, PROFILE)
    assert label == "PASS"


def test_profanity_warn_on_slide(guardrail_check, outline_schema, base_data):
    """Verbal-allowed register + on-slide token → WARN (limits deck reuse)."""
    data = copy.deepcopy(base_data)
    data["talk"]["profanity_register"] = "moderate"
    data["slides"][0]["text_overlay"] = "Some damn good code."
    o = outline_schema.Outline.model_validate(data)
    label, detail = guardrail_check.check_profanity(o, PROFILE)
    assert label == "WARN"


def test_profanity_fail_on_slide_when_forbidden(
    guardrail_check,
    outline_schema,
    base_data,
):
    data = copy.deepcopy(base_data)
    data["talk"]["profanity_register"] = "verbal-only — never on slide"
    data["slides"][0]["text_overlay"] = "Some damn good code."
    o = outline_schema.Outline.model_validate(data)
    label, _ = guardrail_check.check_profanity(o, PROFILE)
    assert label == "FAIL"


def test_profanity_fail_when_none_register(guardrail_check, outline_schema, base_data):
    data = copy.deepcopy(base_data)
    data["talk"]["profanity_register"] = "none"
    # Put a spoken hit so register='none' fires
    data["slides"][0]["script"].append({"line": "what the hell"})
    o = outline_schema.Outline.model_validate(data)
    label, _ = guardrail_check.check_profanity(o, PROFILE)
    assert label == "FAIL"


def test_profanity_fails_on_declared_label(guardrail_check, outline_schema, base_data):
    data = copy.deepcopy(base_data)
    data["talk"]["profanity_register"] = "verbal-only — never on slide"
    data["slides"][0]["labels"] = [{"object": "sign", "text": "Some damn good code."}]
    outline = outline_schema.Outline.model_validate(data)

    status, detail = guardrail_check.check_profanity(outline, PROFILE)

    assert status == "FAIL"
    assert '"damn" on slide 1' in detail


# ── Data attribution ─────────────────────────────────────────────────


def test_data_attribution_pass_clean(guardrail_check, outline):
    # The fixture's slide 2 text_overlay contains no percentages
    label, _ = guardrail_check.check_data_attribution(outline)
    assert label == "PASS"


def test_data_attribution_fail_when_orphan_pct(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    data["slides"][0]["text_overlay"] = "84% of developers are tired."
    o = outline_schema.Outline.model_validate(data)
    label, _ = guardrail_check.check_data_attribution(o)
    assert label == "FAIL"


def test_data_attribution_pass_when_source_present(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    data["slides"][0]["text_overlay"] = (
        "84% of developers (source: Stack Overflow 2024)"
    )
    o = outline_schema.Outline.model_validate(data)
    label, _ = guardrail_check.check_data_attribution(o)
    assert label == "PASS"


def test_data_attribution_field_manual(guardrail_check, outline_schema, base_data):
    data = copy.deepcopy(base_data)
    data["slides"][0]["title"] = "1899"
    data["slides"][0]["visual"] = "The front cover of a worn 1944 field manual"
    data["slides"][1]["title"] = "A worn 1944 field manual"
    data["slides"][1]["labels"] = [
        {"object": "sign", "text": "REVIEW TOOLING (1944 MODEL)"}
    ]
    data["slides"][2]["text_overlay"] = "ORDERS FOR MONDAY, 0900"
    data["slides"][2]["title"] = "Report at 0900 hours"
    data["slides"][3]["labels"] = [
        {"object": "sign", "text": "ASSERTS REAL BEHAVIOR (90%)"}
    ]
    outline = outline_schema.Outline.model_validate(data)

    status, detail = guardrail_check.check_data_attribution(outline)

    assert status == "FAIL"
    assert detail.endswith("slides [5]")

    data["slides"][3]["visual"] = "Include the source name, the testing audit."
    outline = outline_schema.Outline.model_validate(data)
    status, detail = guardrail_check.check_data_attribution(outline)
    # "1944 field manual" may be a count to a regex: the author decides.
    assert status == "WARN"
    assert detail.endswith("slides [2]")


@pytest.mark.parametrize(
    "claim",
    [
        "1,500 developers",
        "3,000 tests",
        "2500",
        "1500+ developers",
        "90%",
        "$5M",
        "11M",
        "3 million",
    ],
)
def test_data_attribution_flags_quantities_in_slide_content(
    guardrail_check, outline_schema, base_data, claim
):
    data = copy.deepcopy(base_data)
    data["slides"][0]["visual"] = f"Illustrate {claim} without rendering text."
    data["slides"][1]["title"] = claim
    data["slides"][2]["text_overlay"] = claim
    outline = outline_schema.Outline.model_validate(data)

    status, detail = guardrail_check.check_data_attribution(outline)

    assert status == "FAIL"
    assert detail.endswith("slides [2, 3]")


def test_data_attribution_keeps_fields_apart(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    data["slides"][1]["text_overlay"] = "ORDERS FOR MONDAY, 0900"
    data["slides"][1]["labels"] = [{"object": "sign", "text": "Developers"}]
    outline = outline_schema.Outline.model_validate(data)

    assert guardrail_check.check_data_attribution(outline)[0] == "PASS"


@pytest.mark.parametrize(
    "text",
    [
        "1944",
        "REVIEW TOOLING (1944)",
        "Pi is 3.1415 rad",
        "ORDERS FOR MONDAY, 0900",
        "Report at 0900 hours",
    ],
)
def test_data_attribution_passes_years_and_times(
    guardrail_check, outline_schema, base_data, text
):
    data = copy.deepcopy(base_data)
    data["slides"][1]["title"] = text
    data["slides"][2]["labels"] = [{"object": "sign", "text": text}]
    outline = outline_schema.Outline.model_validate(data)

    assert guardrail_check.check_data_attribution(outline)[0] == "PASS"


@pytest.mark.parametrize(
    "text",
    [
        "1500 developers",
        "2024 users",
        "1944 kg",
        "1500 byte payload limit",
        "1500 second timeout",
        "1500 test cases",
        "1500 developer accounts",
        "1500 3D printers",
        "1500 .NET developers",
        "1500\u00a0developers",
        "1500\ndevelopers",
        "1500-strong team",
        "One city,1500 developers",
        "1980 hours saved",
        "1999 hrs of downtime",
        "1200 hours saved",
        "1730 hrs of downtime",
        "1200 hours, saved annually",
        "1730 hrs: downtime",
        "Since 1944, nothing changed.",
        "1944 \u2014 the year",
        "A worn 1944 field manual",
        "REVIEW TOOLING (1944 MODEL)",
        "1944 marks a turning point",
        "In 2018 Kubernetes shipped",
    ],
)
def test_data_attribution_warns_on_year_shaped_counts(
    guardrail_check, outline_schema, base_data, text
):
    data = copy.deepcopy(base_data)
    data["slides"][1]["title"] = text
    outline = outline_schema.Outline.model_validate(data)

    status, detail = guardrail_check.check_data_attribution(outline)
    assert status == "WARN"
    assert detail.endswith("slides [2]")

    data["slides"][1]["visual"] = "Source: the 2026 developer survey."
    outline = outline_schema.Outline.model_validate(data)
    assert guardrail_check.check_data_attribution(outline)[0] == "PASS"


# ── Branding ─────────────────────────────────────────────────────────


def test_branding_warns_when_no_footer_elements(guardrail_check, outline):
    profile = {"design_rules": {"footer": {"elements": []}}}
    label, _ = guardrail_check.check_branding(outline, profile)
    assert label == "WARN"


@pytest.mark.parametrize(
    ("source", "elements", "missing"),
    [
        ("baked", ["@handle", "#conference", "#topic", "website"], []),
        ("baked", ["@handle", "#conference", "port.io", "website"], ["port.io"]),
        ("stamped", ["speaking.jbaru.ch"], []),
        ("overlay", ["@JBARUCH {speaker}", "#conference", "website"], []),
    ],
    ids=["baked-descriptors", "missing-literal", "stamped-literal", "overlay"],
)
def test_branding_footer_sources(
    guardrail_check, outline_schema, base_data, source, elements, missing
):
    data = copy.deepcopy(base_data)
    footer = "@jbaruch  #AIAgentsSeattle  #ContextEngineering  speaking.jbaru.ch"
    for slide in data["slides"]:
        slide.update(text_overlay="Slide title", visual="A brass compass")
    if source == "overlay":
        data["slides"][0]["text_overlay"] = footer
    else:
        for slide in data["slides"]:
            slide.pop("image_prompt", None)
        data["style_anchor"].update(
            composition="poster-theatrical", embedded_footer=footer
        )
        if source == "stamped":
            data["style_anchor"]["footer_style"] = {}
    outline = outline_schema.Outline.model_validate(data)
    profile = {"design_rules": {"footer": {"elements": elements}}}

    label, message = guardrail_check.check_branding(outline, profile)

    if missing:
        assert label == "FAIL"
        assert message.endswith(str(missing))
    else:
        assert label == "PASS"


@pytest.mark.parametrize(
    ("footer_style", "title", "missing"),
    [
        ({}, "Port.io architecture", "port.io"),
        (None, "Open demo.py", "website"),
    ],
    ids=["stamped-literal", "baked-website"],
)
def test_poster_title_does_not_satisfy_footer_branding(
    guardrail_check, outline_schema, base_data, footer_style, title, missing
):
    data = copy.deepcopy(base_data)
    for slide in data["slides"]:
        slide.pop("image_prompt", None)
        slide.update(text_overlay="Slide title", visual="A brass compass")
    data["slides"][0]["text_overlay"] = title
    data["style_anchor"].update(
        composition="poster-theatrical",
        embedded_footer="@jbaruch #AIAgentsSeattle",
        footer_style=footer_style,
    )
    outline = outline_schema.Outline.model_validate(data)
    profile = {"design_rules": {"footer": {"elements": ["@handle", missing]}}}

    label, message = guardrail_check.check_branding(outline, profile)

    assert label == "FAIL"
    assert message.endswith(str([missing]))


@pytest.mark.parametrize("footer", [None, ""])
def test_poster_deck_without_footer_fails_branding(
    guardrail_check, outline_schema, base_data, footer
):
    data = copy.deepcopy(base_data)
    for slide in data["slides"]:
        slide.pop("image_prompt", None)
        slide.update(text_overlay="Port.io architecture", visual="A brass compass")
    data["style_anchor"].update(
        composition="poster-theatrical", embedded_footer=footer, footer_style=None
    )
    outline = outline_schema.Outline.model_validate(data)
    profile = {"design_rules": {"footer": {"elements": ["port.io"]}}}

    assert guardrail_check.check_branding(outline, profile)[0] == "FAIL"


def test_one_hashtag_does_not_satisfy_two_hashtag_descriptors(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    for slide in data["slides"]:
        slide.pop("image_prompt", None)
        slide.update(text_overlay="Slide title", visual="A #1a2b3c compass")
    data["style_anchor"].update(
        composition="poster-theatrical", embedded_footer="@jbaruch #AIAgentsSeattle"
    )
    outline = outline_schema.Outline.model_validate(data)
    profile = {"design_rules": {"footer": {"elements": ["#conference", "#topic"]}}}

    label, message = guardrail_check.check_branding(outline, profile)

    assert label == "FAIL"
    assert message.endswith("['#topic']")

    data["style_anchor"]["embedded_footer"] = "@jbaruch #Devoxx #DDD"
    outline = outline_schema.Outline.model_validate(data)
    assert guardrail_check.check_branding(outline, profile)[0] == "PASS"


def test_visual_colour_is_not_a_footer_hashtag(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    for slide in data["slides"]:
        slide.update(text_overlay="Slide title", visual="Grey #DDD ink on paper")
    data["slides"][0]["text_overlay"] = "#AIAgentsSeattle"
    outline = outline_schema.Outline.model_validate(data)
    profile = {"design_rules": {"footer": {"elements": ["#conference", "#topic"]}}}

    label, message = guardrail_check.check_branding(outline, profile)

    assert label == "FAIL"
    assert message.endswith("['#topic']")


@pytest.mark.parametrize("colour", ["#0f0", "#1a2b", "#1a2b3c", "#1a2b3c4d"])
def test_overlay_hex_colour_is_not_a_hashtag(
    guardrail_check, outline_schema, base_data, colour
):
    data = copy.deepcopy(base_data)
    for slide in data["slides"]:
        slide.update(text_overlay=f"Ink {colour} on paper", visual="A brass compass")
    data["slides"][0]["text_overlay"] = "#AIAgentsSeattle"
    outline = outline_schema.Outline.model_validate(data)
    profile = {"design_rules": {"footer": {"elements": ["#conference", "#topic"]}}}

    label, message = guardrail_check.check_branding(outline, profile)

    assert label == "FAIL"
    assert message.endswith("['#topic']")


def test_profile_website_and_handle_are_required_literally(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    for slide in data["slides"]:
        slide.update(text_overlay="Open demo.py with @Override", visual="A compass")
    outline = outline_schema.Outline.model_validate(data)
    profile = {
        "speaker": {"handle": "jbaruch", "website": "https://speaking.jbaru.ch/"},
        "design_rules": {"footer": {"elements": ["@handle", "website"]}},
    }

    label, message = guardrail_check.check_branding(outline, profile)
    assert label == "FAIL"
    assert message.endswith("['@handle', 'website']")

    data["slides"][0]["text_overlay"] = "@JBaruch · speaking.jbaru.ch"
    outline = outline_schema.Outline.model_validate(data)
    assert guardrail_check.check_branding(outline, profile)[0] == "PASS"


@pytest.mark.parametrize(
    ("website", "overlay", "status"),
    [
        ("https://x.io/talks", "@jbaruch2 x.io/talks2", "FAIL"),
        ("x.io", "@jbaruch examplex.io", "FAIL"),
        ("x.io", "@jbaruch x.io.example.com", "FAIL"),
        ("x.io", "@jbaruch, x.io.", "PASS"),
        ("www.x.io", "@jbaruch x.io", "PASS"),
        ("HTTPS://WWW.X.IO/", "@JBaruch x.io", "PASS"),
        ("x.io", "@jbaruch https://www.x.io/", "PASS"),
    ],
)
def test_profile_values_match_whole_tokens(
    guardrail_check, outline_schema, base_data, website, overlay, status
):
    data = copy.deepcopy(base_data)
    for slide in data["slides"]:
        slide.update(text_overlay="Slide title", visual="A compass")
    data["slides"][0]["text_overlay"] = overlay
    outline = outline_schema.Outline.model_validate(data)
    profile = {
        "speaker": {"handle": "@jbaruch", "website": website},
        "design_rules": {"footer": {"elements": ["@handle", "website"]}},
    }

    assert guardrail_check.check_branding(outline, profile)[0] == status


def test_standard_deck_branding_ignores_embedded_footer(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    for slide in data["slides"]:
        slide.update(text_overlay="Slide title", visual="A brass compass")
    data["slides"][0]["text_overlay"] = "example.com"
    data["style_anchor"].update(composition=None, embedded_footer="port.io")
    outline = outline_schema.Outline.model_validate(data)

    def branding(element):
        profile = {"design_rules": {"footer": {"elements": [element]}}}
        return guardrail_check.check_branding(outline, profile)[0]

    assert branding("example.com") == "PASS"
    assert branding("port.io") == "FAIL"


def test_label_text_does_not_satisfy_footer_branding(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    profile = {"design_rules": {"footer": {"elements": ["@labelspeaker"]}}}
    data["slides"][0]["labels"] = [{"object": "sign", "text": "@LabelSpeaker"}]
    outline = outline_schema.Outline.model_validate(data)

    assert guardrail_check.check_branding(outline, profile)[0] == "FAIL"


def test_label_text_does_not_satisfy_data_attribution(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    data["slides"][0]["text_overlay"] = "The company reduced costs by 70%"
    outline = outline_schema.Outline.model_validate(data)
    before = guardrail_check.check_data_attribution(outline)[0]
    data["slides"][0]["labels"] = [{"object": "crate", "text": "Source code"}]
    outline = outline_schema.Outline.model_validate(data)

    assert guardrail_check.check_data_attribution(outline)[0] == before


def test_unsourced_claim_in_label_fails_attribution(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    data["slides"][0]["labels"] = [{"object": "chart", "text": "Adoption: 84%"}]
    outline = outline_schema.Outline.model_validate(data)

    assert guardrail_check.check_data_attribution(outline)[0] == "FAIL"


@pytest.mark.parametrize(
    "label",
    [
        "Source: JetBrains Developer Ecosystem Survey (2024) — 84%",
        "Source: Gartner",
        "https://www.jetbrains.com/lp/devecosystem-2024/",
        "Source code",
    ],
)
def test_labels_never_supply_attribution(
    guardrail_check, outline_schema, base_data, label
):
    """Deadpan labels imitate citations, so only slide text can cite."""
    data = copy.deepcopy(base_data)
    data["slides"][0]["text_overlay"] = "Adoption: 84%"
    data["slides"][0]["labels"] = [{"object": "sign", "text": label}]
    outline = outline_schema.Outline.model_validate(data)

    assert guardrail_check.check_data_attribution(outline)[0] == "FAIL"


def test_label_claim_sourced_in_slide_text_passes(
    guardrail_check, outline_schema, base_data
):
    data = copy.deepcopy(base_data)
    data["slides"][0]["text_overlay"] = "Source: JetBrains Developer Ecosystem Survey"
    data["slides"][0]["labels"] = [{"object": "chart", "text": "ADOPTION (84%)"}]
    outline = outline_schema.Outline.model_validate(data)

    assert guardrail_check.check_data_attribution(outline)[0] == "PASS"
