"""Tests for deckops-doctor.py — the deck-layer setup probe.

The doctor answers three questions the skill previously guessed at: is this the
user's first use, where is the macro container, and is the imported macro current.
The live half drives PowerPoint and cannot run in CI (rules/deck-editing-rules.md);
everything deterministic — path derivation, probe-output parsing, and the verdict
table — is covered here by feeding `verdict()` synthetic probe results.
"""

import json
from pathlib import Path

import pytest


@pytest.fixture
def on_darwin(deckops_doctor, monkeypatch):
    """Pin the platform `main()` reads.

    main() takes it from sys.platform, so on the Ubuntu CI runner every verdict
    short-circuits to unsupported_platform and a test asserting anything else
    passes locally on a Mac and fails in CI. verdict() takes platform as an
    argument and needs no patching; only the main()/diagnose() paths do.
    """
    monkeypatch.setattr(deckops_doctor.sys, "platform", "darwin")


def _ok_probe(stamp="abc123"):
    return {"state": "ok", "stamp": stamp}


def _verdict(deckops_doctor, **kw):
    base = {
        "platform": "darwin",
        "driver_problems": [],
        "container_exists": True,
        "expected_stamp": "abc123",
        "probe": _ok_probe(),
    }
    base.update(kw)
    return deckops_doctor.verdict(**base)


# --- container paths ---------------------------------------------------------


def test_container_paths_are_derived_from_the_vault_root(deckops_doctor, tmp_path):
    paths = deckops_doctor.container_paths(tmp_path)
    assert paths["container"] == tmp_path / ".deckops" / "DeckOps.pptm"
    assert paths["import_source"] == tmp_path / ".deckops" / "RunDeckOps.bas"
    assert paths["dir"] == tmp_path / ".deckops"


def test_import_source_sits_outside_the_plugin_tree(deckops_doctor, tmp_path):
    """The whole point: a path the VBA-editor Import panel can actually show.

    An installed plugin lives under a hidden install directory such as
    `.claude/skills/`, so the .bas must
    be reachable from the vault instead.
    """
    paths = deckops_doctor.container_paths(tmp_path)
    assert ".claude" not in str(paths["import_source"])
    assert paths["import_source"].parent == paths["container"].parent


# --- probe parsing -----------------------------------------------------------


def test_parse_probe_reads_key_value_lines(deckops_doctor):
    fields = deckops_doctor.parse_probe("state=ok\nstamp=deadbeef\n")
    assert fields == {"state": "ok", "stamp": "deadbeef"}


def test_parse_probe_keeps_equals_and_semicolons_in_a_value(deckops_doctor):
    """Container paths are user-chosen; they may contain the delimiters."""
    weird = "/Users/x/My Drive/a=b;c/.deckops/DeckOps.pptm"
    fields = deckops_doctor.parse_probe(f"state=ok\nstamp=aa\ncontainer={weird}")
    assert fields["container"] == weird


def test_parse_probe_drops_unparseable_lines(deckops_doctor):
    fields = deckops_doctor.parse_probe("state=ok\nnoise without a delimiter\n\n")
    assert fields == {"state": "ok"}


def test_parse_probe_of_empty_output_yields_no_state(deckops_doctor):
    assert deckops_doctor.parse_probe("") == {}


# --- verdict -----------------------------------------------------------------


def test_verdict_ok_when_everything_lines_up(deckops_doctor):
    assert _verdict(deckops_doctor) == "ok"


def test_verdict_flags_a_foreign_platform_first(deckops_doctor):
    assert (
        _verdict(deckops_doctor, platform="linux", container_exists=False)
        == "unsupported_platform"
    )


def test_verdict_driver_drift_outranks_a_missing_container(deckops_doctor):
    """Drift means the shipped drivers cannot be trusted, so report that first."""
    assert (
        _verdict(
            deckops_doctor, driver_problems=["mirror X drifted"], container_exists=False
        )
        == "driver_drift"
    )


def test_verdict_setup_required_when_no_container_exists_or_is_open(deckops_doctor):
    """Absent on disk AND absent from the running PowerPoint — nothing set up."""
    assert (
        _verdict(
            deckops_doctor,
            container_exists=False,
            probe={"state": "macro_unreachable"},
        )
        == "setup_required"
    )


def test_verdict_distinguishes_powerpoint_closed_from_macro_missing(deckops_doctor):
    """Two different asks: launch the app, versus finish the one-time import."""
    assert (
        _verdict(deckops_doctor, probe={"state": "not_running"})
        == "powerpoint_not_running"
    )
    assert (
        _verdict(deckops_doctor, probe={"state": "macro_unreachable", "detail": "-18"})
        == "macro_unreachable"
    )


def test_verdict_catches_a_stale_import(deckops_doctor):
    """The finding nothing could see before: the macro runs, but it is OLD code."""
    assert (
        _verdict(deckops_doctor, probe=_ok_probe("0000old"), expected_stamp="abc123")
        == "macro_stale"
    )


def test_verdict_without_a_stamp_in_the_probe_is_stale_not_ok(deckops_doctor):
    assert _verdict(deckops_doctor, probe={"state": "ok"}) == "macro_stale"


def test_verdict_offline_stops_at_the_container_check(deckops_doctor):
    """--offline answers first-use and location, and claims nothing about liveness."""
    assert _verdict(deckops_doctor, probe=None) == "ok"
    assert (
        _verdict(deckops_doctor, probe=None, container_exists=False) == "setup_required"
    )


# --- report ------------------------------------------------------------------


def _scripts_dir() -> Path:
    return (
        Path(__file__).resolve().parent.parent
        / "skills"
        / "presentation-creator"
        / "scripts"
    )


def test_diagnose_offline_reports_setup_required_on_an_empty_vault(
    deckops_doctor, tmp_path
):
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), True, "darwin")
    assert report["status"] == "setup_required"
    assert report["setup_complete"] is False
    assert report["container"]["exists"] is False
    assert report["live"] == {"state": "skipped"}
    assert report["drivers"]["problems"] == []
    # the stamp the doctor compares a live macro against comes from the shipped .bas
    assert len(report["expected_stamp"]) == 16


def test_diagnose_offline_is_ok_once_the_container_exists(deckops_doctor, tmp_path):
    container = tmp_path / ".deckops" / "DeckOps.pptm"
    container.parent.mkdir(parents=True)
    container.write_bytes(b"not a real pptm, but present")
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), True, "darwin")
    assert report["status"] == "ok"
    assert report["setup_complete"] is True


def test_diagnose_tracks_whether_the_exported_bas_is_current(deckops_doctor, tmp_path):
    """A .bas exported before a plugin update must not read as current."""
    scripts = _scripts_dir()
    deckops = tmp_path / ".deckops"
    deckops.mkdir()
    (deckops / "DeckOps.pptm").write_bytes(b"present")

    (deckops / "RunDeckOps.bas").write_text("stale copy", encoding="utf-8")
    stale = deckops_doctor.diagnose(tmp_path, scripts, True, "darwin")
    assert stale["import_source"]["exists"] is True
    assert stale["import_source"]["current"] is False

    (deckops / "RunDeckOps.bas").write_bytes((scripts / "RunDeckOps.bas").read_bytes())
    fresh = deckops_doctor.diagnose(tmp_path, scripts, True, "darwin")
    assert fresh["import_source"]["current"] is True


def test_every_status_has_a_formattable_next_step(deckops_doctor):
    """next_step is what the agent acts on — an unformattable one would KeyError."""
    for status, template in deckops_doctor.STATUSES.items():
        rendered = template.format(
            container="/v/.deckops/DeckOps.pptm", found="aaa", expected="bbb"
        )
        assert rendered and "{" not in rendered, status


def test_main_rejects_a_missing_vault_root(deckops_doctor, tmp_path, capsys):
    rc = deckops_doctor.main(["--vault-root", str(tmp_path / "nope"), "--offline"])
    assert rc == 1
    assert "vault root not found" in capsys.readouterr().err


def test_main_exits_zero_with_a_verdict_when_setup_is_missing(
    deckops_doctor, tmp_path, capsys, on_darwin
):
    """A verdict IS success — the caller reads `status`, not the exit code."""
    rc = deckops_doctor.main(["--vault-root", str(tmp_path), "--offline"])
    out = capsys.readouterr()
    assert rc == 0
    assert json.loads(out.out)["status"] == "setup_required"
    assert "setup_required" in out.err


# --- the smoke-test fixture --------------------------------------------------


def test_smoke_test_fixture_is_a_valid_three_slide_op_sequence(validate_deckops):
    """Step 5 of the setup walkthrough ships this instead of asking for a deck."""
    ops = (_scripts_dir() / "smoke-test-ops.txt").read_text(encoding="utf-8")
    assert validate_deckops.validate_ops(ops) == []
    assert sum(1 for ln in ops.splitlines() if ln.startswith("SLIDE")) == 3


@pytest.mark.parametrize("layout_dependent_op", ["BULLET", "BODY"])
def test_smoke_test_fixture_avoids_layout_dependent_placeholders(layout_dependent_op):
    """It runs against an unknown template, so it must not need a body placeholder."""
    ops = (_scripts_dir() / "smoke-test-ops.txt").read_text(encoding="utf-8")
    assert layout_dependent_op not in ops


# --- review regressions (PR #412) --------------------------------------------


def _installed_scripts(tmp_path, *, with_bas: bool = True) -> Path:
    """A scripts dir shaped like an installed plugin: the real files, no mirrors."""
    import shutil

    scripts = tmp_path / "installed"
    scripts.mkdir()
    for f in _scripts_dir().glob("*.py"):
        shutil.copyfile(f, scripts / f.name)
    if with_bas:
        shutil.copyfile(_scripts_dir() / "RunDeckOps.bas", scripts / "RunDeckOps.bas")
    return scripts


def test_an_installed_plugin_with_its_real_driver_has_no_drift(
    deckops_doctor, tmp_path
):
    scripts = _installed_scripts(tmp_path)
    vault = tmp_path / "vault"
    vault.mkdir()
    report = deckops_doctor.diagnose(vault, scripts, True, "darwin")
    assert report["drivers"]["problems"] == []
    assert "materialized" not in report["drivers"]
    assert report["status"] == "setup_required"
    assert report["expected_stamp"]


def test_a_missing_driver_is_reported_not_restored(deckops_doctor, tmp_path):
    """The doctor reads the real driver only; it never recreates one from a .txt."""
    scripts = _installed_scripts(tmp_path, with_bas=False)
    (scripts / "RunDeckOps.bas.txt").write_text("a leftover, never read")
    report = deckops_doctor.diagnose(tmp_path, scripts, True, "darwin")
    assert report["status"] == "driver_drift"
    assert report["expected_stamp"] == ""
    assert any("reinstall the plugin" in p for p in report["drivers"]["problems"])
    assert not (scripts / "RunDeckOps.bas").exists()


@pytest.mark.parametrize(
    ("stamp_text", "problem"),
    [
        ("Option Explicit\n' no stamp line\n", "has no"),
        ('Public Const DECKOPS_STAMP As String = "unfinished\n', "unterminated"),
        ('Public Const DECKOPS_STAMP As String = "abc"\n' * 2, "more than one"),
    ],
)
def test_a_malformed_stamp_reports_drift_instead_of_crashing(
    deckops_doctor, tmp_path, stamp_text, problem
):
    """A damaged real driver gets one actionable stamp diagnostic, not two."""
    scripts = _installed_scripts(tmp_path)
    (scripts / "RunDeckOps.bas").write_text(stamp_text, encoding="utf-8")
    report = deckops_doctor.diagnose(tmp_path, scripts, True, "darwin")
    assert report["status"] == "driver_drift"
    assert report["expected_stamp"] == ""
    problems = report["drivers"]["problems"]
    assert sum(problem in p for p in problems) == 1
    assert len(problems) == len(set(problems))


def test_a_container_open_elsewhere_still_counts_as_set_up(deckops_doctor):
    """A DeckOps.pptm predating the canonical path is set up, not unconfigured."""
    assert (
        _verdict(
            deckops_doctor,
            container_exists=False,
            probe={
                "state": "ok",
                "stamp": "abc123",
                "container": "/elsewhere/DeckOps.pptm",
            },
        )
        == "ok"
    )


def test_an_unreachable_macro_with_a_container_open_is_not_setup_required(
    deckops_doctor,
):
    """The ask is "import the module", not "create a second container"."""
    assert (
        _verdict(
            deckops_doctor,
            container_exists=False,
            probe={
                "state": "macro_unreachable",
                "container": "/elsewhere/DeckOps.pptm",
            },
        )
        == "macro_unreachable"
    )


def test_powerpoint_closed_with_no_canonical_container_is_not_setup_required(
    deckops_doctor,
):
    """#640: a closed PowerPoint names no open container, so an empty canonical
    path cannot prove first use; a working container may live elsewhere."""
    assert (
        _verdict(deckops_doctor, container_exists=False, probe={"state": "not_running"})
        == "container_not_found"
    )


def test_container_not_found_next_step_offers_both_paths(
    deckops_doctor, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        deckops_doctor, "run_probe", lambda scripts_dir: {"state": "not_running"}
    )
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), False, "darwin")
    assert report["status"] == "container_not_found"
    assert report["setup_complete"] is False
    assert str(report["container"]["canonical_path"]) in report["next_step"]
    assert "elsewhere" in report["next_step"]
    assert "deck-editing-setup.md" in report["next_step"]


def test_a_dangling_canonical_symlink_is_reported_as_a_broken_link(
    deckops_doctor, tmp_path
):
    canonical = deckops_doctor.container_paths(tmp_path)["container"]
    canonical.parent.mkdir(parents=True)
    canonical.symlink_to(tmp_path / "gone" / "DeckOps.pptm")
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), True, "darwin")
    assert report["container"]["exists"] is False
    assert report["container"]["broken_link"] is True


def test_a_real_canonical_container_is_not_a_broken_link(deckops_doctor, tmp_path):
    canonical = deckops_doctor.container_paths(tmp_path)["container"]
    canonical.parent.mkdir(parents=True)
    canonical.write_bytes(b"")
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), True, "darwin")
    assert report["container"]["broken_link"] is False


def test_report_flags_a_container_open_off_the_canonical_path(deckops_doctor, tmp_path):
    scripts = _scripts_dir()
    report = deckops_doctor.diagnose(tmp_path, scripts, True, "darwin")
    assert report["container"]["canonical_mismatch"] is False  # nothing open offline


def test_next_step_names_the_open_container_not_the_canonical_one(
    deckops_doctor, tmp_path, monkeypatch
):
    """Sending the user to the canonical path spawns a second container."""
    monkeypatch.setattr(
        deckops_doctor,
        "run_probe",
        lambda _d: {
            "state": "macro_unreachable",
            "container": "/open/here/DeckOps.pptm",
        },
    )
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), False, "darwin")
    assert "/open/here/DeckOps.pptm" in report["next_step"]


# --- probe failures are not verdicts (PR #412 round 3) -----------------------


@pytest.mark.parametrize("failed_state", ["probe_failed", "probe_missing"])
def test_a_probe_that_could_not_run_is_not_a_setup_verdict(
    deckops_doctor, failed_state
):
    """Denied Automation consent must not read as "create a container".

    The driver returns macro_unreachable (exit 0) for the one EXPECTED failure.
    Anything else means the question was never asked, so no fix is prescribed.
    """
    assert (
        _verdict(
            deckops_doctor,
            container_exists=False,
            probe={"state": failed_state, "detail": "not authorised"},
        )
        == failed_state
    )


def test_a_probe_failure_outranks_a_present_container(deckops_doctor):
    assert _verdict(deckops_doctor, probe={"state": "probe_failed"}) == "probe_failed"


def test_an_unparseable_probe_reads_as_failure_not_unreachable(deckops_doctor):
    """An empty probe payload means the driver said nothing, not "no macro"."""
    assert _verdict(deckops_doctor, probe={}) == "probe_failed"


def test_run_probe_maps_a_nonzero_osascript_exit_to_probe_failed(
    deckops_doctor, tmp_path, monkeypatch
):
    import subprocess as sp

    def fake_run(*_a, **_k):
        return sp.CompletedProcess(_a[0], 1, "", "Not authorised to send Apple events")

    monkeypatch.setattr(deckops_doctor.subprocess, "run", fake_run)
    probe = deckops_doctor.run_probe(_scripts_dir())
    assert probe["state"] == "probe_failed"
    assert "Not authorised" in probe["detail"]


def test_run_probe_maps_a_timeout_to_probe_failed(deckops_doctor, monkeypatch):
    import subprocess as sp

    def fake_run(*_a, **_k):
        raise sp.TimeoutExpired(cmd="osascript", timeout=1)

    monkeypatch.setattr(deckops_doctor.subprocess, "run", fake_run)
    probe = deckops_doctor.run_probe(_scripts_dir())
    assert probe["state"] == "probe_failed"
    assert "modal dialog" in probe["detail"]


def test_main_exits_nonzero_when_the_probe_could_not_run(
    deckops_doctor, tmp_path, monkeypatch, capsys, on_darwin
):
    """No verdict was reached, so this is a script failure, not a finding."""
    monkeypatch.setattr(
        deckops_doctor,
        "run_probe",
        lambda _d: {"state": "probe_failed", "detail": "not authorised"},
    )
    rc = deckops_doctor.main(["--vault-root", str(tmp_path)])
    out = capsys.readouterr()
    assert rc == 1
    assert json.loads(out.out)["status"] == "probe_failed"
    assert "UNKNOWN" in out.err


def test_docstring_states_that_drivers_are_reported_not_repaired(deckops_doctor):
    doc = deckops_doctor.__doc__
    assert "never repaired" in doc
    assert "materialize" not in doc


def test_main_on_a_foreign_platform_says_so_and_still_returns_a_verdict(
    deckops_doctor, tmp_path, monkeypatch, capsys
):
    """The Ubuntu-CI path: a verdict, exit 0, and no PowerPoint probe attempted."""
    monkeypatch.setattr(deckops_doctor.sys, "platform", "linux")
    monkeypatch.setattr(
        deckops_doctor,
        "run_probe",
        lambda _d: pytest.fail("the probe must not run off macOS"),
    )
    rc = deckops_doctor.main(["--vault-root", str(tmp_path)])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["status"] == "unsupported_platform"


def test_a_corrupt_sibling_script_raises_an_actionable_import_error(
    deckops_doctor, tmp_path, monkeypatch
):
    """A raw traceback would replace the diagnostic this script exists to give."""
    broken = tmp_path / "sync-deck-drivers.py"
    broken.write_text("def (((\n", encoding="utf-8")
    monkeypatch.setattr(deckops_doctor, "__file__", str(tmp_path / "deckops-doctor.py"))
    with pytest.raises(ImportError, match="reinstall the plugin"):
        deckops_doctor._load_sibling("sync_deck_drivers", "sync-deck-drivers.py")


def test_a_missing_sibling_script_raises_an_actionable_import_error(
    deckops_doctor, tmp_path, monkeypatch
):
    monkeypatch.setattr(deckops_doctor, "__file__", str(tmp_path / "deckops-doctor.py"))
    with pytest.raises(ImportError, match="reinstall the plugin"):
        deckops_doctor._load_sibling("nope", "not-here.py")


# --- container introspection -------------------------------------------------
#
# The live probe asks for DeckOpsVersion, which a pre-stamp module does not have,
# so an OLD import and NO import both come back as "macro unavailable". Every user
# upgrading from a pre-stamp plugin is in the first state, and being told the
# module was never imported sends them to redo setup instead of re-importing.


def _pptm(path: Path, *, vba: bytes | None) -> Path:
    """A .pptm shaped enough for the inspector. Built, never a checked-in binary."""
    import zipfile

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("ppt/presentation.xml", "<p:presentation/>")
        if vba is not None:
            z.writestr("ppt/vbaProject.bin", vba)
    return path


OLD_VBA = b"\x00\x01DeckOps\x00RunDeckOps\x00BuildDeck\x00"  # pre-stamp build
NEW_VBA = OLD_VBA + b"DeckOpsVersion\x00DECKOPS_STAMP\x00"


def test_inspect_container_reports_a_missing_file(deckops_doctor, tmp_path):
    r = deckops_doctor.inspect_container(tmp_path / "nope.pptm")
    assert r == {
        "exists": False,
        "readable": False,
        "has_module": False,
        "has_stamp_macro": False,
    }


def test_inspect_container_sees_an_old_module(deckops_doctor, tmp_path):
    r = deckops_doctor.inspect_container(_pptm(tmp_path / "DeckOps.pptm", vba=OLD_VBA))
    assert r["exists"] and r["readable"]
    assert r["has_module"] is True
    assert r["has_stamp_macro"] is False


def test_inspect_container_sees_a_current_module(deckops_doctor, tmp_path):
    r = deckops_doctor.inspect_container(_pptm(tmp_path / "DeckOps.pptm", vba=NEW_VBA))
    assert r["has_module"] is True
    assert r["has_stamp_macro"] is True


def test_inspect_container_handles_a_pptm_with_no_vba_at_all(deckops_doctor, tmp_path):
    """A container saved before any import — readable, but empty of macros."""
    r = deckops_doctor.inspect_container(_pptm(tmp_path / "DeckOps.pptm", vba=None))
    assert r["readable"] is True
    assert r["has_module"] is False


def test_inspect_container_never_raises_on_a_corrupt_file(deckops_doctor, tmp_path):
    """This refines a diagnostic; it must never become one."""
    bad = tmp_path / "DeckOps.pptm"
    bad.write_bytes(b"not a zip at all")
    r = deckops_doctor.inspect_container(bad)
    assert r["exists"] is True
    assert r["readable"] is False
    assert r["has_module"] is False


def test_an_old_module_reads_as_stale_not_never_imported(deckops_doctor):
    """The upgrade path: re-import, not redo setup."""
    assert (
        _verdict(
            deckops_doctor,
            container_exists=True,
            probe={
                "state": "macro_unreachable",
                "container": "/v/.deckops/DeckOps.pptm",
            },
            container_holds_old_module=True,
        )
        == "macro_stale_inferred"
    )


def test_no_module_at_all_still_reads_as_unreachable(deckops_doctor):
    assert (
        _verdict(
            deckops_doctor,
            container_exists=True,
            probe={"state": "macro_unreachable"},
            container_holds_old_module=False,
        )
        == "macro_unreachable"
    )


def test_an_answering_macro_outranks_container_introspection(deckops_doctor):
    """The live probe is the authority; the file read is only a hint."""
    assert (
        _verdict(
            deckops_doctor,
            container_exists=True,
            probe=_ok_probe(),
            container_holds_old_module=True,
        )
        == "ok"
    )


def test_diagnose_reports_a_stale_container_at_the_canonical_path(
    deckops_doctor, tmp_path, monkeypatch
):
    open_at = _pptm(tmp_path / ".deckops" / "DeckOps.pptm", vba=OLD_VBA)
    monkeypatch.setattr(
        deckops_doctor,
        "run_probe",
        lambda _d: {"state": "macro_unreachable", "container": str(open_at)},
    )
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), False, "darwin")
    assert report["status"] == "macro_stale_inferred"
    assert report["container"]["holds_module"] is True
    assert report["container"]["holds_stamp_macro"] is False
    assert "re-import" in report["next_step"]
    assert "predating the stamp" in report["next_step"]


def test_diagnose_inspects_the_open_container_over_the_canonical_one(
    deckops_doctor, tmp_path, monkeypatch
):
    """PowerPoint's open file is where the running macro came from."""
    _pptm(tmp_path / ".deckops" / "DeckOps.pptm", vba=NEW_VBA)
    elsewhere = _pptm(tmp_path / "elsewhere" / "DeckOps.pptm", vba=OLD_VBA)
    monkeypatch.setattr(
        deckops_doctor,
        "run_probe",
        lambda _d: {"state": "macro_unreachable", "container": str(elsewhere)},
    )
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), False, "darwin")
    assert report["container"]["inspected_path"] == str(elsewhere)
    assert report["status"] == "macro_stale_inferred"


def test_a_stale_next_step_names_the_absent_version_readably(
    deckops_doctor, tmp_path, monkeypatch
):
    """ "unknown" at a user holding a good container is a worse answer than the truth."""
    open_at = _pptm(tmp_path / ".deckops" / "DeckOps.pptm", vba=OLD_VBA)
    monkeypatch.setattr(
        deckops_doctor,
        "run_probe",
        lambda _d: {"state": "macro_unreachable", "container": str(open_at)},
    )
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), False, "darwin")
    assert "predating the stamp" in report["next_step"]
    assert "unknown" not in report["next_step"]


def _corrupt_deflate_pptm(path: Path, *, compresslevel: int = 6) -> Path:
    """A structurally valid .pptm whose vbaProject.bin deflate stream is garbage.

    Distinct from a non-zip file: the archive parses, the member is listed, and
    the failure only appears on decompression — as zlib.error, which descends
    from Exception rather than OSError and so escapes an OSError handler.
    """
    import io
    import struct
    import zipfile

    data = b"DeckOps RunDeckOps " * 300
    buf = io.BytesIO()
    with zipfile.ZipFile(
        buf, "w", zipfile.ZIP_DEFLATED, compresslevel=compresslevel
    ) as z:
        z.writestr("ppt/vbaProject.bin", data)
        info = z.getinfo("ppt/vbaProject.bin")
    blob = bytearray(buf.getvalue())
    # Local-header lengths locate the actual bytes, independent of compressor output.
    name_size, extra_size = struct.unpack_from("<HH", blob, info.header_offset + 26)
    start = info.header_offset + 30 + name_size + extra_size
    assert info.compress_size > 0 and start + info.compress_size <= len(blob)
    # RFC 1951 section 3.2.3: BTYPE=11 is invalid; BFINAL and all other bits stay put.
    blob[start] |= 0b110
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(blob))
    return path


@pytest.mark.parametrize("compresslevel", [0, 1, 6, 9])
def test_corrupt_deflate_fixture_preserves_zip_but_breaks_decompression(
    tmp_path, compresslevel
):
    import zipfile
    import zlib

    path = _corrupt_deflate_pptm(tmp_path / "DeckOps.pptm", compresslevel=compresslevel)
    with zipfile.ZipFile(path) as archive:
        assert archive.namelist() == ["ppt/vbaProject.bin"]
        info = archive.getinfo("ppt/vbaProject.bin")
        assert info.compress_type == zipfile.ZIP_DEFLATED
        assert info.file_size == len(b"DeckOps RunDeckOps " * 300)
        with pytest.raises(zlib.error, match="invalid block type"):
            archive.read(info)


def test_corrupt_compressed_vba_does_not_abort_the_diagnosis(deckops_doctor, tmp_path):
    """zlib.error is not an OSError, so it escaped the original handler.

    The crash took down the whole diagnosis, including cases where the live probe
    had already answered — a refinement turning itself into a fatal error.
    """
    p = _corrupt_deflate_pptm(tmp_path / "DeckOps.pptm")
    r = deckops_doctor.inspect_container(p)
    assert r["exists"] is True
    assert r["readable"] is False
    assert r["has_module"] is False
    assert r["has_stamp_macro"] is False


def test_a_corrupt_container_still_yields_a_verdict(
    deckops_doctor, tmp_path, monkeypatch
):
    _corrupt_deflate_pptm(tmp_path / ".deckops" / "DeckOps.pptm")
    stamp = deckops_doctor.sync_deck_drivers.read_stamp(
        (_scripts_dir() / "RunDeckOps.bas").read_text(encoding="utf-8")
    )
    monkeypatch.setattr(
        deckops_doctor, "run_probe", lambda _d: {"state": "ok", "stamp": stamp}
    )
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), False, "darwin")
    assert report["status"] == "ok"
    assert report["container"]["readable"] is False


def _pptm_with_method(path: Path, method: int) -> Path:
    """A .pptm whose member declares an unsupported compression method."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ppt/vbaProject.bin", b"DeckOps RunDeckOps")
    blob = bytearray(buf.getvalue())
    for sig, off in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):
        i = blob.find(sig)
        blob[i + off : i + off + 2] = method.to_bytes(2, "little")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(blob))
    return path


def test_an_unsupported_compression_method_does_not_abort(deckops_doctor, tmp_path):
    """Method 99 (AE-x encrypted) raises NotImplementedError, not an OSError."""
    p = _pptm_with_method(tmp_path / "DeckOps.pptm", 99)
    r = deckops_doctor.inspect_container(p)
    assert r["exists"] is True
    assert r["readable"] is False
    assert r["has_module"] is False


def test_an_embedded_nul_in_the_path_does_not_abort(deckops_doctor, tmp_path):
    """Path validation raises ValueError before any I/O happens."""
    r = deckops_doctor.inspect_container(Path(str(tmp_path / "Deck\x00Ops.pptm")))
    assert r["readable"] is False
    assert r["has_module"] is False


def test_a_directory_in_place_of_a_container_does_not_abort(deckops_doctor, tmp_path):
    d = tmp_path / "DeckOps.pptm"
    d.mkdir()
    r = deckops_doctor.inspect_container(d)
    assert r["readable"] is False


def test_every_enumerated_read_error_is_handled(deckops_doctor, tmp_path, monkeypatch):
    """Each named class is handled. NOT a completeness check — see the next test.

    This iterates CONTAINER_READ_ERRORS, so a class MISSING from the tuple is
    invisible to it. That is exactly how RuntimeError (encrypted member) reached
    review. Completeness is covered by real artifacts below, which raise whatever
    the stdlib raises without consulting the tuple.
    """
    import zipfile

    real = tmp_path / "DeckOps.pptm"
    _pptm(real, vba=NEW_VBA)
    for exc in deckops_doctor.CONTAINER_READ_ERRORS:

        def boom(*_a, **_k):
            raise exc("simulated")

        monkeypatch.setattr(zipfile.ZipFile, "open", boom)
        r = deckops_doctor.inspect_container(real)
        assert r["readable"] is False, exc.__name__
        assert r["has_module"] is False, exc.__name__


def _encrypted_member_pptm(path: Path) -> Path:
    """A .pptm whose member is flagged encrypted — zipfile raises RuntimeError."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ppt/vbaProject.bin", b"DeckOps RunDeckOps")
    blob = bytearray(buf.getvalue())
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = blob.find(sig)
        flag = int.from_bytes(blob[i + off : i + off + 2], "little") | 0x1
        blob[i + off : i + off + 2] = flag.to_bytes(2, "little")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(blob))
    return path


def test_an_encrypted_member_does_not_abort(deckops_doctor, tmp_path):
    """RuntimeError — the fifth class found one review round at a time."""
    r = deckops_doctor.inspect_container(_encrypted_member_pptm(tmp_path / "D.pptm"))
    assert r["exists"] is True
    assert r["readable"] is False
    assert r["has_module"] is False


def test_real_malformed_containers_never_raise(deckops_doctor, tmp_path):
    """Completeness check that does NOT consult CONTAINER_READ_ERRORS.

    Each artifact is built to break a different stage of the read, and each raises
    whatever the stdlib actually raises. A class missing from the tuple surfaces
    here as an escaping exception rather than as a silent pass.
    """

    builders = {
        "not-a-zip": lambda p: p.write_bytes(b"definitely not a zip"),
        "empty-file": lambda p: p.write_bytes(b""),
        "truncated": lambda p: p.write_bytes(
            _pptm(tmp_path / "src.pptm", vba=NEW_VBA).read_bytes()[:40]
        ),
        "corrupt-deflate": lambda p: p.write_bytes(
            _corrupt_deflate_pptm(tmp_path / "cd.pptm").read_bytes()
        ),
        "bad-method": lambda p: p.write_bytes(
            _pptm_with_method(tmp_path / "bm.pptm", 99).read_bytes()
        ),
        "encrypted": lambda p: p.write_bytes(
            _encrypted_member_pptm(tmp_path / "en.pptm").read_bytes()
        ),
        "zip-without-vba": lambda p: p.write_bytes(
            _pptm(tmp_path / "nv.pptm", vba=None).read_bytes()
        ),
    }
    for name, build in builders.items():
        target = tmp_path / f"{name}.pptm"
        build(target)
        r = deckops_doctor.inspect_container(target)  # must not raise
        assert r["has_module"] is False, name
        assert r["has_stamp_macro"] is False, name
        if name != "zip-without-vba":
            assert r["readable"] is False, name


def test_an_inferred_stale_verdict_preserves_file_approval_recovery(
    deckops_doctor, tmp_path, monkeypatch
):
    """An open container does not prove macros are on — disabled looks identical.

    Dropping that remediation would strand a user whose only problem is a
    security setting.
    """
    open_at = _pptm(tmp_path / ".deckops" / "DeckOps.pptm", vba=OLD_VBA)
    monkeypatch.setattr(
        deckops_doctor,
        "run_probe",
        lambda _d: {"state": "macro_unreachable", "container": str(open_at)},
    )
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), False, "darwin")
    assert report["status"] == "macro_stale_inferred"
    assert "re-import" in report["next_step"]
    assert "approval for that file (Step 3)" in report["next_step"]
    assert "notification setting (Step 1)" in report["next_step"]
    assert report["setup_complete"] is True


def test_an_observed_stale_verdict_needs_no_macro_caveat(deckops_doctor):
    """A macro that ANSWERED with the wrong stamp proves macros are on."""
    assert (
        _verdict(deckops_doctor, probe=_ok_probe("0000old"), expected_stamp="abc123")
        == "macro_stale"
    )


def test_the_vba_part_read_is_bounded(deckops_doctor, tmp_path):
    """A declared member size is attacker-controlled; do not decompress on trust.

    Only marker presence matters, so a bounded read answers the question without
    letting a zip bomb or a damaged size field pull an arbitrary amount into memory.
    """
    limit = deckops_doctor.VBA_PART_READ_LIMIT
    assert 0 < limit <= 64 * 1024 * 1024
    big = _pptm(tmp_path / "DeckOps.pptm", vba=NEW_VBA + b"\0" * (limit + 4096))
    r = deckops_doctor.inspect_container(big)
    assert r["readable"] is True
    assert r["has_module"] is True  # markers sit at the front, inside the bound


def test_markers_past_the_bound_are_simply_not_found(deckops_doctor, tmp_path):
    """The bound is honest about what it trades: reach, never a crash."""
    limit = deckops_doctor.VBA_PART_READ_LIMIT
    p = _pptm(tmp_path / "DeckOps.pptm", vba=b"\0" * (limit + 1024) + NEW_VBA)
    r = deckops_doctor.inspect_container(p)
    assert r["readable"] is True
    assert r["has_module"] is False


def _lzma_pptm(path: Path) -> Path:
    """A well-formed .pptm whose member uses LZMA — a codec PowerPoint never writes."""
    import zipfile

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_LZMA) as z:
        z.writestr("ppt/vbaProject.bin", NEW_VBA)
    return path


def test_an_unexpected_codec_is_refused_before_decoding(deckops_doctor, tmp_path):
    """The root fix for one-decoder-error-per-review round.

    The archive here is perfectly valid — decoding would SUCCEED and find the
    markers. It is refused anyway, because a real container never uses this codec
    and every codec brings its own exception type to escape through.
    """
    r = deckops_doctor.inspect_container(_lzma_pptm(tmp_path / "DeckOps.pptm"))
    assert r["exists"] is True
    assert r["readable"] is False
    assert r["has_module"] is False


def test_the_codecs_a_real_container_uses_are_allowed(deckops_doctor, tmp_path):
    """STORED and DEFLATE both read normally — the allowlist is not a blanket no."""
    import zipfile

    for method, name in (
        (zipfile.ZIP_STORED, "stored"),
        (zipfile.ZIP_DEFLATED, "defl"),
    ):
        p = tmp_path / f"{name}.pptm"
        with zipfile.ZipFile(p, "w", method) as z:
            z.writestr("ppt/vbaProject.bin", NEW_VBA)
        r = deckops_doctor.inspect_container(p)
        assert r["readable"] is True, name
        assert r["has_module"] is True, name
        assert r["has_stamp_macro"] is True, name


def test_a_resolving_canonical_symlink_is_not_a_broken_link(deckops_doctor, tmp_path):
    real = tmp_path / "elsewhere" / "DeckOps.pptm"
    real.parent.mkdir()
    real.write_bytes(b"")
    canonical = deckops_doctor.container_paths(tmp_path)["container"]
    canonical.parent.mkdir(parents=True)
    canonical.symlink_to(real)
    report = deckops_doctor.diagnose(tmp_path, _scripts_dir(), True, "darwin")
    assert report["container"]["exists"] is True
    assert report["container"]["broken_link"] is False


def test_main_exits_zero_for_container_not_found(
    deckops_doctor, tmp_path, capsys, on_darwin, monkeypatch
):
    """A closed PowerPoint is a verdict, not a failure to reach one."""
    monkeypatch.setattr(
        deckops_doctor, "run_probe", lambda scripts_dir: {"state": "not_running"}
    )
    rc = deckops_doctor.main(["--vault-root", str(tmp_path)])
    out = capsys.readouterr()
    assert rc == 0
    assert json.loads(out.out)["status"] == "container_not_found"
    assert "elsewhere" in out.err
