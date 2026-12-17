"""The standalone publisher's interpreter comes from the vault, never PATH (#458)."""

from __future__ import annotations

import json
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from conftest import CURRENT_ROOT_SCHEMA_VERSION, current_tracking_config

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills/shownotes-publisher/scripts/resolve-runtime.py"
)


def _database(vault: Path, **config: object) -> Path:
    vault.mkdir(parents=True, exist_ok=True)
    path = vault / "tracking-database.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_ROOT_SCHEMA_VERSION,
                "config": current_tracking_config(**config),
                "talks": [],
                "pptx_catalog": [],
                "qr_codes": [],
                "resources": [],
                "thumbnails": [],
                "confirmed_intents": [],
                "improvement_goals": [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _resolve(database: Path, *options: str):
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--database", str(database), *options],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, json.loads(completed.stdout), completed.stderr


def _refused(database: Path, reason_code: str) -> str:
    code, payload, stderr = _resolve(database)
    assert code == 1
    assert payload["ok"] is False
    assert payload["reason_code"] == reason_code
    assert payload["handoff"] == "vault-ingress Step 1"
    assert payload["error"] in stderr
    return payload["error"]


def test_python39_host_gets_a_json_refusal(tmp_path):
    database = tmp_path / "tracking-database.json"
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import ast
from pathlib import Path
import runpy
import sys
import typing

script = sys.argv.pop(1)
ast.parse(Path(script).read_text(encoding="utf-8"), feature_version=(3, 9))
sys.version_info = (3, 9, 0, "final", 0)
del typing.TypeGuard
runpy.run_path(script, run_name="__main__")
""",
            str(SCRIPT),
            "--database",
            str(database),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert completed.stdout, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["reason_code"] == "host_interpreter_unsupported"
    assert payload["handoff"] == "vault-ingress Step 1"
    assert payload["database"] == str(database)
    assert "Python 3.10" in payload["error"]
    assert completed.stderr == f"FAIL: {payload['error']}\n"


def test_the_documented_symlinked_locator_resolves_the_configured_interpreter(
    tmp_path,
):
    vault = tmp_path / "drive" / "vault"
    _database(vault, python_path=sys.executable, vault_root=str(vault))
    link = tmp_path / "claude-vault"
    link.symlink_to(vault, target_is_directory=True)

    code, payload, stderr = _resolve(link / "tracking-database.json")

    assert code == 0, stderr
    assert payload["ok"] is True
    assert payload["python_path"] == sys.executable
    # The root is the locator's directory, as the caller spelled it.
    assert payload["vault_root"] == str(link)
    assert len(payload["database_sha256"]) == 64


def test_source_video_can_return_the_verified_tracking_database(tmp_path):
    database = _database(tmp_path, python_path=sys.executable)
    code, payload, stderr = _resolve(
        database, "--read-only", "--lane", "source-video", "--include-database"
    )
    assert code == 0, stderr
    assert payload["lane"] == "source-video"
    assert payload["database"] == str(database)
    assert payload["tracking_database"] == json.loads(database.read_text())


def test_core_returns_the_verified_database_without_media_tools(tmp_path, monkeypatch):
    database = _database(tmp_path, python_path=sys.executable)
    monkeypatch.setenv("PATH", str(tmp_path))

    code, payload, stderr = _resolve(
        database, "--read-only", "--lane", "core", "--include-database"
    )

    assert code == 0, stderr
    assert payload["lane"] == "core"
    assert payload["python_path"] == sys.executable
    assert payload["tracking_database"] == json.loads(database.read_text())


def test_core_routes_missing_pyyaml_to_runtime_repair(tmp_path, monkeypatch):
    database = _database(tmp_path, python_path=sys.executable)
    (tmp_path / "yaml.py").write_text("raise ImportError('PyYAML absent')\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    code, payload, stderr = _resolve(
        database, "--read-only", "--lane", "core", "--include-database"
    )

    assert code == 1
    assert payload["reason_code"] == "runtime_lane_unavailable"
    assert payload["handoff"] == "vault-ingress Step 1"
    assert payload["database"] == str(database)
    assert "install the toolkit requirements" in stderr


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_absent_or_blank_python_path_is_refused(tmp_path, value):
    vault = tmp_path / "vault"
    config = {} if value is None else {"python_path": value}
    database = _database(vault, **config)
    assert "config.python_path" in _refused(database, "config_incomplete")


@pytest.mark.parametrize("value", ["python3", ".venv/bin/python"])
def test_a_bare_or_relative_interpreter_is_refused(tmp_path, value):
    """Copilot on #494: a bare name resolves through PATH and a relative one
    through whatever directory a later command runs in."""
    database = _database(tmp_path / "vault", python_path=value)
    assert value in _refused(database, "interpreter_not_absolute")


@pytest.mark.parametrize("vault_root", [None, "~/somewhere-else", "/stale/vault"])
def test_config_vault_root_is_never_the_authority(tmp_path, vault_root):
    vault = tmp_path / "vault"
    config = {"python_path": sys.executable}
    if vault_root is not None:
        config["vault_root"] = vault_root
    database = _database(vault, **config)
    code, payload, stderr = _resolve(database)
    assert code == 0, stderr
    assert payload["vault_root"] == str(vault)


def test_a_legacy_database_is_handed_to_the_owner_migration(tmp_path):
    database = _database(tmp_path / "vault", python_path=sys.executable)
    data = json.loads(database.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_ROOT_SCHEMA_VERSION - 1
    database.write_text(json.dumps(data), encoding="utf-8")
    assert "owner migration" in _refused(database, "database_not_current")


def test_read_only_authoring_accepts_legacy_without_migrating_it(tmp_path):
    database = _database(tmp_path / "vault", python_path=sys.executable)
    data = json.loads(database.read_text())
    data["schema_version"] = CURRENT_ROOT_SCHEMA_VERSION - 1
    database.write_text(json.dumps(data))
    before = database.read_bytes()

    code, payload, stderr = _resolve(database, "--read-only")

    assert code == 0, stderr
    assert payload["database_state"] == "legacy"
    assert payload["lane"] == "outline"
    assert database.read_bytes() == before
    # A later paired publishing effect still requires the write-mode gate.
    assert "owner migration" in _refused(database, "database_not_current")
    assert database.read_bytes() == before


@pytest.mark.parametrize("action", ["cfp", "catalog", "export"])
def test_text_and_export_runtime_work_without_outline_dependencies_or_vault_docs(
    tmp_path, action
):
    """The selected core lane executes despite an unavailable outline lane."""
    interpreter = _fake_interpreter(
        tmp_path,
        f"python-for-{action}",
        'case "$1" in *check-runtime.py)\n'
        '  case " $* " in *" --require-lanes outline "*)\n'
        f"    echo '{MISSING_PYDANTIC}'; exit 1;;\n"
        "  esac;;\n"
        "esac",
    )
    vault = tmp_path / "vault"
    database = _database(vault, python_path=str(interpreter))
    before = database.read_bytes()

    code, payload, stderr = _resolve(database, "--read-only", "--lane", "core")

    assert code == 0, stderr
    assert payload["python_path"] == str(interpreter)
    assert payload["lane"] == "core"
    assert sorted(p.name for p in vault.iterdir()) == ["tracking-database.json"]
    assert database.read_bytes() == before
    _refused(database, "runtime_lane_unavailable")


def test_read_only_mode_still_refuses_future_generations(tmp_path):
    database = _database(tmp_path / "vault", python_path=sys.executable)
    data = json.loads(database.read_text())
    data["schema_version"] = CURRENT_ROOT_SCHEMA_VERSION + 1
    database.write_text(json.dumps(data))
    before = database.read_bytes()

    code, payload, _ = _resolve(database, "--read-only", "--lane", "core")

    assert code == 1
    assert payload["reason_code"] == "owner_read_failed"
    assert database.read_bytes() == before


def test_a_future_database_fails_the_owner_read(tmp_path):
    """Only a readable older generation is the owner migration's to repair."""
    database = _database(tmp_path / "vault", python_path=sys.executable)
    data = json.loads(database.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_ROOT_SCHEMA_VERSION + 1
    database.write_text(json.dumps(data), encoding="utf-8")
    _refused(database, "owner_read_failed")


def test_an_interpreter_that_does_not_exist_is_refused_not_replaced(tmp_path):
    vault = tmp_path / "vault"
    database = _database(
        vault, python_path=str(tmp_path / "missing-python"), vault_root=str(vault)
    )
    _refused(database, "interpreter_unusable")


def _fake_interpreter(tmp_path: Path, name: str, branch: str) -> Path:
    """A strict bash wrapper: ``branch`` handles one script, the rest run for real."""
    interpreter = tmp_path / name
    interpreter.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"{branch}\n"
        f'exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    interpreter.chmod(interpreter.stat().st_mode | stat.S_IXUSR)
    return interpreter


MISSING_PYDANTIC = json.dumps(
    {
        "ok": False,
        "python_version": "3.12.4",
        "minimum_python": "3.10",
        "blocking_lanes": ["outline"],
        "lanes": {
            "outline": {
                "missing_modules": ["pydantic"],
                "unresolved_modules": [],
                "missing_commands": [],
            }
        },
    }
)


def test_an_interpreter_without_the_outline_lane_is_refused(tmp_path):
    """Only the outline lane fails, so a core-only resolver would accept it."""
    interpreter = _fake_interpreter(
        tmp_path,
        "python-without-pydantic",
        'case "$1" in *check-runtime.py)\n'
        '  case " $* " in *" --require-lanes outline "*)\n'
        f"    echo '{MISSING_PYDANTIC}'; exit 1;;\n"
        "  esac\n"
        "  exit 0;;\n"
        "esac",
    )
    vault = tmp_path / "vault"
    database = _database(vault, python_path=str(interpreter), vault_root=str(vault))
    assert "install the toolkit requirements" in _refused(
        database, "runtime_lane_unavailable"
    )


def test_an_interpreter_that_cannot_run_the_owner_read_is_unusable(tmp_path):
    """It launches but fails the second read: an interpreter repair, not a DB one."""
    interpreter = _fake_interpreter(
        tmp_path,
        "python-broken",
        'case "$1" in *read-tracking-database.py) exit 1;; esac',
    )
    database = _database(tmp_path / "vault", python_path=str(interpreter))
    _refused(database, "interpreter_unusable")


def _runtime_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("resolve_runtime_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _verdict(**fields):
    report = {
        "ok": False,
        "python_version": "3.12.4",
        "minimum_python": "3.10",
        "blocking_lanes": ["outline"],
        "lanes": {
            "outline": {
                "missing_modules": [],
                "unresolved_modules": [],
                "missing_commands": [],
            }
        },
    }
    report.update(fields)
    return json.dumps(report)


@pytest.mark.parametrize(
    "returncode,stdout,expected",
    [
        (
            0,
            _verdict(
                ok=True,
                schema_version=3,
                blocking_lanes=[],
                lanes={"outline": {"available": True}},
            ),
            None,
        ),
        (0, json.dumps({"ok": True}), "runtime_probe_failed"),
        (
            0,
            _verdict(
                ok=True,
                schema_version=3,
                blocking_lanes=[],
                lanes={"outline": {"available": False}},
            ),
            "runtime_probe_failed",
        ),
        (1, _verdict(python_version="3.9.18"), "interpreter_unsupported"),
        (
            1,
            _verdict(
                lanes={
                    "outline": {
                        "missing_modules": ["pydantic"],
                        "unresolved_modules": ["pydantic"],
                        "module_failures": {"pydantic": {"reason": "timeout"}},
                        "missing_commands": [],
                    }
                }
            ),
            "runtime_lane_unresolved",
        ),
        (
            1,
            _verdict(
                lanes={
                    "outline": {
                        "missing_modules": ["pydantic", "yaml"],
                        "unresolved_modules": ["pydantic", "yaml"],
                        "module_failures": {
                            "pydantic": {"reason": "timeout"},
                            "yaml": {"reason": "probe_start_failure"},
                        },
                        "missing_commands": [],
                    }
                }
            ),
            "runtime_probe_failed",
        ),
        (
            1,
            _verdict(
                lanes={
                    "outline": {
                        "missing_modules": ["pydantic"],
                        "unresolved_modules": ["pydantic"],
                        "missing_commands": [],
                    }
                }
            ),
            "runtime_probe_failed",
        ),
        (
            1,
            _verdict(
                lanes={
                    "outline": {
                        "missing_modules": ["yaml"],
                        "unresolved_modules": [],
                        "missing_commands": [],
                    }
                }
            ),
            "runtime_lane_unavailable",
        ),
        (
            2,
            _verdict(blocking_lanes=["runtime-probe"], lanes={}),
            "runtime_probe_failed",
        ),
        (1, "not json", "runtime_probe_failed"),
    ],
    ids=[
        "ok",
        "bare-ok",
        "ok-but-lane-unavailable",
        "old-python",
        "cold-imports",
        "probe-could-not-start",
        "unresolved-without-a-reason",
        "missing-module",
        "probe-fault",
        "garbage",
    ],
)
def test_each_runtime_verdict_routes_to_its_own_repair(returncode, stdout, expected):
    module = _runtime_module()
    assert module.classify_runtime_check(returncode, stdout, "outline") == expected


def test_an_unreadable_database_is_refused(tmp_path):
    missing = tmp_path / "nowhere" / "tracking-database.json"
    _refused(missing, "owner_read_failed")


@pytest.mark.parametrize(
    "call,failure,expected",
    [
        (1, subprocess.TimeoutExpired("python", 120), "owner_read_failed"),
        (1, OSError("exec format error"), "owner_read_failed"),
        (2, subprocess.TimeoutExpired("python", 120), "owner_read_failed"),
        (2, OSError("exec format error"), "interpreter_unusable"),
        (3, subprocess.TimeoutExpired("python", 120), "runtime_probe_failed"),
        (3, OSError("exec format error"), "interpreter_unusable"),
    ],
    ids=[
        "host-read-timeout",
        "host-read-launch",
        "configured-read-timeout",
        "configured-read-launch",
        "runtime-check-timeout",
        "runtime-check-launch",
    ],
)
def test_each_call_site_names_its_own_repair(
    tmp_path, monkeypatch, call, failure, expected
):
    """A host read that hangs is never routed to replacing config.python_path."""
    module = _runtime_module()
    database = _database(tmp_path / "vault", python_path=sys.executable)
    real_run = subprocess.run
    calls: list[list[str]] = []

    def failing_at(command, **kwargs):
        calls.append(command)
        if len(calls) == call:
            raise failure
        return real_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", failing_at)

    with pytest.raises(module.RuntimeResolutionError) as refused:
        module.resolve(database)

    assert refused.value.reason_code == expected
    assert len(calls) == call


def test_a_stored_root_elsewhere_refuses_the_locator(tmp_path):
    """config.vault_storage_path is a root assertion every reader enforces."""
    vault = tmp_path / "vault"
    database = _database(
        vault, python_path=sys.executable, vault_storage_path="/somewhere/else"
    )
    error = _refused(database, "vault_root_invalid")
    assert "vault_storage_path" in error


def test_a_stored_root_that_matches_resolves(tmp_path):
    vault = tmp_path / "vault"
    database = _database(
        vault, python_path=sys.executable, vault_storage_path=str(vault)
    )
    code, payload, stderr = _resolve(database)
    assert code == 0, stderr
    assert payload["vault_root"] == str(vault)


OWNER_CONFLICT = json.dumps(
    {
        "schema_version": 1,
        "ok": False,
        "code": "database_generation_conflict",
        "error": "tracking database changed while it was being read; rerun the "
        "operation against the current generation",
    }
)
OWNER_DAMAGED = json.dumps(
    {
        "schema_version": 1,
        "ok": False,
        "code": "database_json_invalid",
        "error": "tracking database is not valid JSON",
    }
)


@pytest.mark.parametrize(
    "owner_report,reason_code",
    [
        (OWNER_CONFLICT, "database_generation_conflict"),
        (OWNER_DAMAGED, "owner_read_failed"),
    ],
    ids=["generation-conflict", "damaged"],
)
def test_the_owner_s_classification_survives_the_configured_read(
    tmp_path, owner_report, reason_code
):
    """A concurrent write is a rerun, never an interpreter or no-repair verdict."""
    interpreter = _fake_interpreter(
        tmp_path,
        "python-mid-write",
        f"case \"$1\" in *read-tracking-database.py) echo '{owner_report}'; exit 2;; esac",
    )
    database = _database(tmp_path / "vault", python_path=str(interpreter))
    code, payload, stderr = _resolve(database)
    assert code == 1
    assert payload["reason_code"] == reason_code
    owner = json.loads(owner_report)
    assert payload["owner_code"] == owner["code"]
    assert owner["error"] in payload["error"]
    assert payload["error"] in stderr


def test_the_host_read_keeps_the_owner_s_classification(tmp_path, monkeypatch):
    module = _runtime_module()
    database = _database(tmp_path / "vault", python_path=sys.executable)

    def conflicted(command, **_kwargs):
        return subprocess.CompletedProcess(command, 2, OWNER_CONFLICT, "")

    monkeypatch.setattr(module.subprocess, "run", conflicted)
    with pytest.raises(module.RuntimeResolutionError) as refused:
        module.resolve(database)
    assert refused.value.reason_code == "database_generation_conflict"
    assert refused.value.owner_code == "database_generation_conflict"


def test_a_refusal_names_the_absolute_database_it_read(tmp_path, monkeypatch):
    """The repair handoff must act on this database, never the default vault."""
    vault = tmp_path / "vault"
    _database(vault, python_path="relative/python")
    monkeypatch.chdir(tmp_path)
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--database", "vault/tracking-database.json"],
        capture_output=True,
        text=True,
        check=False,
    )
    payload = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert payload["reason_code"] == "interpreter_not_absolute"
    assert payload["database"] == str(vault / "tracking-database.json")
