"""Generic-media admission, worker boundaries, generation races and cleanup."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest

from conftest import SCRIPTS_VI, _import_script


@pytest.fixture
def media():
    return _import_script(
        Path(SCRIPTS_VI) / "local_media_evidence.py", "local_media_evidence"
    )


def test_snapshot_read_deadlock_reports_cloud_placeholder(media, tmp_path, monkeypatch):
    artifact = tmp_path / "online.wav"
    artifact.write_bytes(b"fixture")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def blocked_read(_descriptor, _size):
        raise OSError(errno.EDEADLK, os.strerror(errno.EDEADLK))

    monkeypatch.setattr(os, "read", blocked_read)
    generation = media.FileGeneration.from_stat(artifact.stat())
    with pytest.raises(
        media.LocalMediaError, match="media_cloud_placeholder_unavailable"
    ):
        with media._private_snapshot(artifact, generation, workspace):
            pytest.fail("online-only source reached the parser")


def _audio(path, codec):
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=16000",
            "-t",
            "1",
            "-c:a",
            codec,
            "-y",
            str(path),
        ],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    return path.read_bytes()


@pytest.mark.parametrize(
    "suffix,codec,container",
    [
        (".mp3", "libmp3lame", "mp3"),
        (".wav", "pcm_s16le", "wav"),
        (".m4a", "aac", "iso_bmff"),
        (".mp4", "aac", "iso_bmff"),
        (".mov", "aac", "iso_bmff"),
        (".mkv", "flac", "matroska_webm"),
        (".webm", "libopus", "matroska_webm"),
    ],
)
def test_real_worker_accepts_audio_only_and_binds_exact_bytes(
    media, tmp_path, suffix, codec, container
):
    path = tmp_path / f"speech{suffix}"
    raw = _audio(path, codec)
    result = media.probe_local_media(path.name, trusted_root=tmp_path)
    assert result.source_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.source_size_bytes == len(raw)
    assert result.generation == media.FileGeneration.from_stat(path.lstat())
    assert result.container_family == container
    assert result.duration_seconds == pytest.approx(1.0, abs=0.15)
    assert result.audio_stream_count == 1
    assert result.video_stream_count == 0
    assert result.stream_count == 1
    media.check_media_generation(path.name, result, trusted_root=tmp_path)
    assert path.read_bytes() == raw


@pytest.mark.parametrize(
    "case,reason",
    [
        ("empty", "media_size_limit"),
        ("corrupt", "media_parser_rejected"),
        ("wrong_suffix", "media_invalid_container"),
        ("truncated", "media_parser_rejected"),
        ("directory", "media_artifact_unavailable"),
        ("missing", "media_artifact_unavailable"),
    ],
)
def test_real_worker_rejects_invalid_media_without_exposing_paths(
    media, tmp_path, case, reason
):
    path = tmp_path / "private-recording.mp3"
    if case == "empty":
        path.touch()
    elif case == "corrupt":
        path.write_bytes(b"not an audio container")
    elif case == "wrong_suffix":
        wav = tmp_path / "source.wav"
        path.write_bytes(_audio(wav, "pcm_s16le"))
    elif case == "truncated":
        path.write_bytes(_audio(path, "libmp3lame")[:10])
    elif case == "directory":
        path.mkdir()
    with pytest.raises(media.LocalMediaError) as caught:
        media.probe_local_media(path.name, trusted_root=tmp_path)
    assert caught.value.reason_code == reason
    assert str(path) not in str(caught.value)


def test_real_worker_refuses_a_recording_without_audio(media, tmp_path):
    path = tmp_path / "silent.mp4"
    created = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=160x90:r=2",
            "-t",
            "1",
            "-an",
            "-c:v",
            "mpeg4",
            str(path),
        ],
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert created.returncode == 0, created.stderr.decode("utf-8", errors="replace")
    with pytest.raises(media.LocalMediaError, match="media_no_audio_stream"):
        media.probe_local_media(path, trusted_root=tmp_path)


@pytest.mark.parametrize("path", ["../private.mp3", "bad\0path.mp3", "speech.avi"])
def test_invalid_locator_does_not_launch_a_worker(media, tmp_path, monkeypatch, path):
    monkeypatch.setattr(
        media,
        "run_authenticated_worker",
        lambda *a, **kw: pytest.fail("invalid locator launched worker"),
    )
    with pytest.raises(media.LocalMediaError):
        media.probe_local_media(path, trusted_root=tmp_path)


@pytest.mark.parametrize("attribute", [0x1000, 0x40000, 0x400000, 0x400])
def test_cloud_flags_block_all_byte_io(media, tmp_path, monkeypatch, attribute):
    generation = media.FileGeneration(
        100, 1, 2, 3, 4, stat.S_IFREG | 0o600, file_attributes=attribute
    )
    receipt = media.ArtifactMetadataReceipt(generation, None, None)
    monkeypatch.setattr(media, "inspect_metadata_generation", lambda *a, **kw: receipt)
    monkeypatch.setattr(
        media.os, "open", lambda *a, **kw: pytest.fail("cloud placeholder opened")
    )
    with pytest.raises(media.LocalMediaError):
        media._inspect(tmp_path / "speech.mp3", None)


def test_dataless_mac_metadata_blocks_before_copy(media, tmp_path, monkeypatch):
    # Inject the platform-independent interpretation; do not depend on runner OS.
    import artifact_metadata

    generation = media.FileGeneration(
        100, 1, 2, 3, 4, stat.S_IFREG | 0o600, flags=0x40000000
    )
    unavailable = artifact_metadata.ArtifactAvailability.from_generation(
        generation, macos_dataless_flag=0x40000000
    )
    monkeypatch.setattr(
        artifact_metadata.ArtifactAvailability,
        "from_generation",
        lambda value: unavailable,
    )
    receipt = media.ArtifactMetadataReceipt(generation, None, None)
    monkeypatch.setattr(media, "inspect_metadata_generation", lambda *a, **kw: receipt)
    monkeypatch.setattr(
        media.os, "open", lambda *a, **kw: pytest.fail("dataless source opened")
    )
    with pytest.raises(
        media.LocalMediaError, match="media_cloud_placeholder_unavailable"
    ):
        media._inspect(tmp_path / "speech.mp3", None)


@pytest.mark.parametrize(
    "failure,reason",
    [
        ("worker_timeout", "media_worker_timeout"),
        ("worker_memory_limit_exceeded", "media_worker_resource_limit"),
        ("worker_process_limit_exceeded", "media_worker_resource_limit"),
        ("worker_input_limit_exceeded", "media_worker_resource_limit"),
        ("worker_output_limit_exceeded", "media_worker_resource_limit"),
        ("worker_diagnostic_limit_exceeded", "media_worker_resource_limit"),
        ("worker_generation_changed", "media_generation_changed"),
        ("worker_cleanup_failed", "media_cleanup_failed"),
        ("worker_exit", "media_worker_failed"),
        ("worker_monitor_unavailable", "media_worker_failed"),
        ("worker_response_authentication_failed", "media_worker_failed"),
    ],
)
def test_supervisor_failure_mapping_is_closed_and_redacted(
    media, monkeypatch, failure, reason
):
    def fail(*args, **kwargs):
        raise media.SupervisorError(failure, {"private": "/private/recording.mp3"})

    monkeypatch.setattr(media, "run_authenticated_worker", fail)
    with pytest.raises(media.LocalMediaError) as caught:
        media._invoke_worker(
            media.METADATA_OPERATION, {}, {}, media.MEDIA_METADATA_LIMITS
        )
    assert caught.value.reason_code == reason
    assert "/private/recording.mp3" not in str(caught.value)


@pytest.mark.parametrize(
    "failure", ["worker_timeout", "worker_exit", "worker_cleanup_failed"]
)
def test_owner_removes_partial_workspace_after_worker_failure(
    media, tmp_path, monkeypatch, failure
):
    path = tmp_path / "speech.wav"
    _audio(path, "pcm_s16le")
    original = media.run_authenticated_worker
    workspaces = []

    def invoke(command, operation, expected, payload, limits, **kwargs):
        if operation == media.PROBE_OPERATION:
            workspace = Path(payload["workspace"]["path"])
            workspaces.append(workspace)
            partial = workspace / "source.wav"
            partial.write_bytes(b"partial private copy")
            partial.chmod(stat.S_IREAD)
            raise media.SupervisorError(failure)
        return original(command, operation, expected, payload, limits, **kwargs)

    monkeypatch.setattr(media, "run_authenticated_worker", invoke)
    with pytest.raises(media.LocalMediaError):
        media.probe_local_media(path, trusted_root=tmp_path)
    assert len(workspaces) == 1
    assert not workspaces[0].exists()


def test_workspace_is_fresh_private_and_cleanup_is_not_suppressed(media, monkeypatch):
    from tempfile import TemporaryDirectory

    original = TemporaryDirectory.cleanup
    workspaces = []
    directories = []

    def directory_factory(**kwargs):
        directory = TemporaryDirectory(**kwargs)
        directories.append(directory)
        return directory

    monkeypatch.setattr(media.tempfile, "TemporaryDirectory", directory_factory)

    def cannot_cleanup(self):
        raise OSError("private cleanup failure")

    with pytest.raises(
        media.LocalMediaError, match="media_workspace_cleanup_failed"
    ) as caught:
        with media.private_media_workspace() as workspace:
            path = Path(workspace["path"])
            workspaces.append(path)
            assert list(path.iterdir()) == []
            if os.name != "nt":
                assert stat.S_IMODE(path.stat().st_mode) == 0o700
            monkeypatch.setattr(TemporaryDirectory, "cleanup", cannot_cleanup)
    monkeypatch.setattr(TemporaryDirectory, "cleanup", original)
    # An error the retry cannot be about is refused on the first attempt.
    assert caught.value.details["cleanup_attempts"] == 1
    assert len(workspaces) == 1
    original(directories[0])
    assert not workspaces[0].exists()


def test_workspace_teardown_survives_a_lost_race_against_a_concurrent_create(
    media, monkeypatch
):
    """The #438 fault: rmtree lists a directory, then removes it.

    An entry created between those two steps fails the removal with ENOTEMPTY.
    One attempt used to make that fatal, and a cohort tears a workspace down
    twice per recording.
    """
    from tempfile import TemporaryDirectory

    original = TemporaryDirectory.cleanup
    attempts = []
    slept = []
    monkeypatch.setattr(media.time, "sleep", slept.append)

    def racy_cleanup(self):
        attempts.append(self.name)
        if len(attempts) < 3:
            straggler = Path(self.name) / f"fragment-{len(attempts)}.part"
            straggler.write_bytes(b"a tool flushed this after the scan")
            raise OSError(errno.ENOTEMPTY, "Directory not empty", self.name)
        return original(self)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", racy_cleanup)
    with media.private_media_workspace() as workspace:
        path = Path(workspace["path"])
    assert len(attempts) == 3
    assert slept == [media.WORKSPACE_CLEANUP_BACKOFF_SECONDS] * 2
    assert not path.exists()


def test_workspace_teardown_still_fails_when_the_race_is_never_won(media, monkeypatch):
    """A bounded retry, not an unbounded one: a writer that keeps producing
    entries exhausts the attempts and the owner still refuses."""
    from tempfile import TemporaryDirectory

    original = TemporaryDirectory.cleanup
    attempts = []
    monkeypatch.setattr(media.time, "sleep", lambda _seconds: None)

    def never_empty(self):
        attempts.append(self.name)
        raise OSError(errno.ENOTEMPTY, "Directory not empty", self.name)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", never_empty)
    opened: list[Path] = []
    with pytest.raises(media.LocalMediaError) as caught:
        with media.private_media_workspace() as workspace:
            opened.append(Path(workspace["path"]))
    assert len(attempts) == media.WORKSPACE_CLEANUP_ATTEMPTS
    assert caught.value.reason_code == "media_workspace_cleanup_failed"
    # Bare `media_cleanup_failed` cost three investigations (#438).
    assert caught.value.details == {
        "cleanup_error_type": "OSError",
        "cleanup_errno": errno.ENOTEMPTY,
        "cleanup_errno_name": "ENOTEMPTY",
        "cleanup_attempts": media.WORKSPACE_CLEANUP_ATTEMPTS,
    }
    monkeypatch.setattr(TemporaryDirectory, "cleanup", original)
    shutil.rmtree(opened[0], ignore_errors=True)


@pytest.mark.parametrize("number", sorted({errno.ENOTEMPTY, errno.EEXIST, errno.EBUSY}))
def test_workspace_teardown_retries_every_occupied_directory_errno(
    media, monkeypatch, number
):
    """POSIX lets a non-empty removal answer ENOTEMPTY or EEXIST; a held-open
    entry answers EBUSY. All three mean something is in the directory."""
    from tempfile import TemporaryDirectory

    original = TemporaryDirectory.cleanup
    attempts = []
    monkeypatch.setattr(media.time, "sleep", lambda _seconds: None)

    def occupied_once(self):
        attempts.append(self.name)
        if len(attempts) == 1:
            raise OSError(number, os.strerror(number), self.name)
        return original(self)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", occupied_once)
    with media.private_media_workspace() as workspace:
        path = Path(workspace["path"])
    assert len(attempts) == 2
    assert not path.exists()


def test_a_teardown_failure_never_displaces_a_containment_failure(
    media, monkeypatch, capsys
):
    """Both failures at once: the caller must still see the one that stops it.

    `media_workspace_cleanup_failed` is a per-recording exclusion, so raising it
    over a containment failure would let calibration keep spawning workers with
    containment unconfirmed.
    """
    from tempfile import TemporaryDirectory

    original = TemporaryDirectory.cleanup
    monkeypatch.setattr(media.time, "sleep", lambda _seconds: None)
    opened: list[Path] = []

    def never_empty(self):
        raise OSError(errno.ENOTEMPTY, "Directory not empty", self.name)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", never_empty)
    with pytest.raises(media.LocalMediaError) as caught:
        with media.private_media_workspace() as workspace:
            opened.append(Path(workspace["path"]))
            raise media.LocalMediaError("media_cleanup_failed")

    assert caught.value.reason_code == "media_cleanup_failed"
    # Reported beside the containment failure, not in place of it.
    reported = capsys.readouterr().err
    assert "media_workspace_cleanup_failed" in reported
    assert str(opened[0]) not in reported
    monkeypatch.setattr(TemporaryDirectory, "cleanup", original)
    shutil.rmtree(opened[0], ignore_errors=True)


def test_a_teardown_failure_never_displaces_an_interrupt(media, monkeypatch):
    """An interrupt outranks a scratch directory; the owner stays killable."""
    from tempfile import TemporaryDirectory

    original = TemporaryDirectory.cleanup
    monkeypatch.setattr(media.time, "sleep", lambda _seconds: None)
    opened: list[Path] = []

    def never_empty(self):
        raise OSError(errno.ENOTEMPTY, "Directory not empty", self.name)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", never_empty)
    with pytest.raises(KeyboardInterrupt):
        with media.private_media_workspace() as workspace:
            opened.append(Path(workspace["path"]))
            raise KeyboardInterrupt
    monkeypatch.setattr(TemporaryDirectory, "cleanup", original)
    shutil.rmtree(opened[0], ignore_errors=True)


def test_a_teardown_failure_still_raises_around_an_unrelated_handled_error(
    media, monkeypatch
):
    """A workspace that closed cleanly is not an excuse to drop its own
    failure: the caller merely handling something else must not suppress it."""
    from tempfile import TemporaryDirectory

    original = TemporaryDirectory.cleanup
    monkeypatch.setattr(media.time, "sleep", lambda _seconds: None)
    opened: list[Path] = []

    def never_empty(self):
        raise OSError(errno.ENOTEMPTY, "Directory not empty", self.name)

    try:
        raise ValueError("something the caller is already handling")
    except ValueError:
        monkeypatch.setattr(TemporaryDirectory, "cleanup", never_empty)
        with pytest.raises(media.LocalMediaError) as caught:
            with media.private_media_workspace() as workspace:
                opened.append(Path(workspace["path"]))
    assert caught.value.reason_code == "media_workspace_cleanup_failed"
    monkeypatch.setattr(TemporaryDirectory, "cleanup", original)
    shutil.rmtree(opened[0], ignore_errors=True)


def test_workspace_teardown_does_not_retry_an_unrelated_failure(media, monkeypatch):
    """The retry is for a lost race, not for a directory that cannot be
    removed at all: EACCES fails on the first attempt, as it always did."""
    from tempfile import TemporaryDirectory

    original = TemporaryDirectory.cleanup
    attempts = []

    def denied(self):
        attempts.append(self.name)
        raise OSError(errno.EACCES, "Permission denied", self.name)

    monkeypatch.setattr(TemporaryDirectory, "cleanup", denied)
    opened: list[Path] = []
    with pytest.raises(media.LocalMediaError) as caught:
        with media.private_media_workspace() as workspace:
            opened.append(Path(workspace["path"]))
    assert attempts == [str(opened[0])]
    assert caught.value.details["cleanup_errno_name"] == "EACCES"
    monkeypatch.setattr(TemporaryDirectory, "cleanup", original)
    shutil.rmtree(opened[0], ignore_errors=True)


@pytest.mark.parametrize("cover_art", [False, True])
def test_real_worker_distinguishes_delivery_video_from_cover_art(
    media, tmp_path, cover_art
):
    path = tmp_path / ("cover-art.m4a" if cover_art else "delivery.mp4")
    command = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=160x90:r=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=16000",
        "-t",
        "1",
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-c:a",
        "aac",
        "-c:v",
        "mjpeg" if cover_art else "mpeg4",
    ]
    if cover_art:
        command += ["-frames:v", "1", "-disposition:v", "attached_pic"]
    created = subprocess.run(
        command + [str(path)], capture_output=True, check=False, timeout=30
    )
    assert created.returncode == 0, created.stderr.decode("utf-8", errors="replace")
    probe = media.probe_local_media(path, trusted_root=tmp_path)
    assert probe.audio_stream_count == 1
    assert probe.video_stream_count == int(not cover_art)
    assert probe.attached_picture_count == int(cover_art)
    assert probe.stream_count == 2


@pytest.mark.parametrize("change", ["replace", "mutate", "truncate"])
def test_source_generation_races_reject_before_any_probe(
    media, tmp_path, monkeypatch, change
):
    path = tmp_path / "speech.wav"
    _audio(path, "pcm_s16le")
    before = media._inspect(path, tmp_path)
    if change == "replace":
        replacement = tmp_path / "replacement.wav"
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)
    elif change == "mutate":
        path.write_bytes(b"different" + path.read_bytes()[9:])
    else:
        path.write_bytes(b"short")
    monkeypatch.setattr(
        media, "_run_ffprobe", lambda *a: pytest.fail("stale source reached ffprobe")
    )
    with media.private_media_workspace() as workspace:
        with pytest.raises(media.LocalMediaError, match="media_generation_changed"):
            media._probe(path, tmp_path, before, Path(workspace["path"]))


@pytest.mark.parametrize("target", ["source", "snapshot"])
def test_probe_rejects_mutation_during_parser(media, tmp_path, monkeypatch, target):
    path = tmp_path / "speech.wav"
    raw = _audio(path, "pcm_s16le")
    before = media._inspect(path, tmp_path)

    def probe(snapshot):
        selected = path if target == "source" else snapshot
        selected.chmod(stat.S_IREAD | stat.S_IWRITE)
        selected.write_bytes(b"changed" + raw[7:])
        return json.dumps(
            {
                "format": {"format_name": "wav", "duration": "1"},
                "streams": [
                    {
                        "codec_type": "audio",
                        "codec_name": "pcm_s16le",
                        "channels": 1,
                        "sample_rate": "16000",
                    }
                ],
            }
        ).encode(), media.DiagnosticReceipt.empty()

    monkeypatch.setattr(media, "_run_ffprobe", probe)
    with media.private_media_workspace() as workspace:
        with pytest.raises(media.LocalMediaError, match="media_generation_changed"):
            media._probe(path, tmp_path, before, Path(workspace["path"]))


@pytest.mark.parametrize(
    "program,reason",
    [
        (
            "import sys; sys.stdout.buffer.write(b'x' * 262145)",
            "media_ffprobe_stdout_limit",
        ),
        (
            "import sys; sys.stderr.buffer.write(b'x' * 65537)",
            "media_ffprobe_stderr_limit",
        ),
        (
            "import sys; sys.stderr.write('/private/source.wav')",
            "media_parser_repair_required",
        ),
        ("raise SystemExit(3)", "media_parser_rejected"),
    ],
)
def test_parser_output_limits_and_nonzero_are_typed(
    media, tmp_path, monkeypatch, program, reason
):
    real_popen = subprocess.Popen
    monkeypatch.setattr(media.shutil, "which", lambda name: sys.executable)
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda command, **kwargs: real_popen([sys.executable, "-c", program], **kwargs),
    )
    with pytest.raises(media.LocalMediaError) as caught:
        media._run_ffprobe(tmp_path / "speech.wav")
    assert caught.value.reason_code == reason
    assert "/private/source.wav" not in str(caught.value)


@pytest.mark.parametrize(
    "raw", [b'{"format":{},"format":{}}', b'{"value":NaN}', b"\xff", b"[]"]
)
def test_malformed_parser_json_is_not_evidence(media, tmp_path, monkeypatch, raw):
    path = tmp_path / "speech.wav"
    _audio(path, "pcm_s16le")
    before = media._inspect(path, tmp_path)
    monkeypatch.setattr(
        media, "_run_ffprobe", lambda path: (raw, media.DiagnosticReceipt.empty())
    )
    with media.private_media_workspace() as workspace:
        with pytest.raises(media.LocalMediaError, match="media_parser_rejected"):
            media._probe(path, tmp_path, before, Path(workspace["path"]))


def test_generation_recheck_rejects_replaced_source(media, tmp_path):
    path = tmp_path / "speech.wav"
    _audio(path, "pcm_s16le")
    probe = media.probe_local_media(path, trusted_root=tmp_path)
    path.write_bytes(b"replaced source")
    with pytest.raises(media.LocalMediaError, match="media_generation_changed"):
        media.check_media_generation(path, probe, trusted_root=tmp_path)


# ── #487: sync-provider metadata churn on a just-written source ─────────


def _stale(probe, **changes):
    from dataclasses import replace

    return replace(probe, generation=replace(probe.generation, **changes))


def test_an_unchanged_source_keeps_its_probe(media, tmp_path):
    path = tmp_path / "speech.wav"
    _audio(path, "pcm_s16le")
    probe = media.probe_local_media(path, trusted_root=tmp_path)
    assert media.check_media_generation(path, probe, trusted_root=tmp_path) is probe


def test_a_change_time_only_drift_over_identical_bytes_rebinds_the_probe(
    media, tmp_path
):
    path = tmp_path / "speech.wav"
    _audio(path, "pcm_s16le")
    live = media.probe_local_media(path, trusted_root=tmp_path)
    stale = _stale(live, ctime_ns=live.generation.ctime_ns - 1)

    settled = media.check_media_generation(path, stale, trusted_root=tmp_path)

    assert settled.generation == live.generation
    assert settled.source_sha256 == live.source_sha256


@pytest.mark.parametrize("field", ["mtime_ns", "size", "inode"])
def test_any_other_drift_still_refuses_without_a_second_probe(
    media, tmp_path, monkeypatch, field
):
    path = tmp_path / "speech.wav"
    _audio(path, "pcm_s16le")
    live = media.probe_local_media(path, trusted_root=tmp_path)
    stale = _stale(live, **{field: getattr(live.generation, field) + 1})
    monkeypatch.setattr(
        media,
        "probe_local_media",
        lambda *_a, **_k: pytest.fail("only a change-time drift is re-probed"),
    )
    with pytest.raises(media.LocalMediaError, match="media_generation_changed"):
        media.check_media_generation(path, stale, trusted_root=tmp_path)


def test_a_rewrite_with_its_modification_time_restored_still_refuses(media, tmp_path):
    """Same inode, size and mtime: only ctime betrays the write, so the
    re-probed digest is what refuses it."""
    path = tmp_path / "speech.wav"
    raw = _audio(path, "pcm_s16le")
    probe = media.probe_local_media(path, trusted_root=tmp_path)
    before = path.stat()
    with path.open("r+b") as handle:
        handle.seek(len(raw) - 1)
        handle.write(bytes([raw[-1] ^ 0xFF]))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns), follow_symlinks=False)

    with pytest.raises(media.LocalMediaError, match="media_generation_changed"):
        media.check_media_generation(path, probe, trusted_root=tmp_path)


@pytest.mark.parametrize("field", ["inode", "mtime_ns"])
def test_a_byte_identical_replacement_during_the_re_probe_still_refuses(
    media, tmp_path, monkeypatch, field
):
    """Copilot on #496: the settled probe must be the same object, not just the
    same bytes."""
    path = tmp_path / "speech.wav"
    _audio(path, "pcm_s16le")
    live = media.probe_local_media(path, trusted_root=tmp_path)
    stale = _stale(live, ctime_ns=live.generation.ctime_ns - 1)
    swapped = _stale(live, **{field: getattr(live.generation, field) + 1})
    monkeypatch.setattr(media, "probe_local_media", lambda *_a, **_k: swapped)

    with pytest.raises(media.LocalMediaError, match="media_generation_changed"):
        media.check_media_generation(path, stale, trusted_root=tmp_path)
