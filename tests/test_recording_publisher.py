"""Recording publication boundaries with local media and YouTube doubles."""

import argparse
import json
import shlex
from email.message import Message
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.parse import parse_qs

import pytest

from conftest import _import_script

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/presentation-publisher/scripts"
yt = _import_script(str(SCRIPTS / "youtube-publish.py"), "youtube_publish")
st = _import_script(str(SCRIPTS / "stitch-recording.py"), "stitch_recording")


@pytest.mark.parametrize("codec,drift", [("hevc", 0), ("h264", 0), ("hevc", 1)])
def test_stitched_outputs(tmp_path, monkeypatch, codec, drift):
    clips = [tmp_path / name for name in ("z.mp4", "a'b.mp4")]
    for path in clips:
        path.touch()
    output = tmp_path / "talk.mp4"

    def run(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            duration = 3 if Path(cmd[-1]) in clips else 6 + drift
            return Mock(
                stdout=json.dumps(
                    {
                        "format": {"duration": duration},
                        "streams": [{"codec_name": codec}],
                    }
                )
            )
        manifest = Path(cmd[cmd.index("-i") + 1]).read_text().splitlines()
        assert manifest == [
            "file '" + str(clips[1]).replace("'", "'\\''") + "'",
            f"file '{clips[0]}'",
        ]
        assert ("hvc1" in cmd) == (codec == "hevc")
        assert cmd[cmd.index("-map") : cmd.index("-c") + 2] == [
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c",
            "copy",
        ]
        assert cmd[-9:-1] == [
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
        ]
        for arg in cmd:
            if arg.endswith((".mp4", ".wav")):
                Path(arg).touch()

    monkeypatch.setattr(st.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(st.subprocess, "run", run)
    if drift:
        with pytest.raises(ValueError, match="Duration mismatch"):
            st.stitch(clips, output)
        assert not output.exists()
        assert not output.with_suffix(".wav").exists()
    else:
        receipt = st.stitch(clips, output)
        assert receipt == {
            "video": str(output),
            "audio": str(output.with_suffix(".wav")),
            "duration_seconds": 6,
        }
        assert output.is_file()
        assert output.with_suffix(".wav").is_file()
        with pytest.raises(ValueError, match="Choose a fresh output path"):
            st.stitch(clips, output)


def test_stitch_refuses_output_folder_without_hard_links(tmp_path, monkeypatch):
    clip = tmp_path / "a.mp4"
    clip.touch()
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd[0])
        return Mock(
            stdout=json.dumps(
                {"format": {"duration": 3}, "streams": [{"codec_name": "h264"}]}
            )
        )

    def no_links(self, target):
        raise OSError(45, "Operation not supported")

    monkeypatch.setattr(st.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(st.subprocess, "run", run)
    monkeypatch.setattr(st.Path, "hardlink_to", no_links)
    with pytest.raises(ValueError, match="filesystem with hard links"):
        st.stitch([clip], tmp_path / "talk.mp4")
    assert "ffmpeg" not in calls


@pytest.mark.parametrize("starts", [[0, 10, 22], [0, 9, 22], [1, 11, 22], [0, 10]])
def test_chapters(starts):
    phrases = ["opening", "lesson", "recap"]
    segments = [
        {"start_seconds": s, "end_seconds": s + 10, "text": p}
        for s, p in zip(starts, phrases)
    ]
    segments[0]["text"] += " recap"
    markers = [{"title": p.title(), "phrase": p} for p in phrases[: len(starts)]]
    if starts in ([0, 10, 22], [1, 11, 22]):
        assert (
            yt.chapters({"segments": segments}, markers)
            == f"00:00 Opening\n00:{starts[1]:02} Lesson\n00:22 Recap"
        )
    else:
        with pytest.raises(ValueError):
            yt.chapters(segments, markers)


def test_chapters_switch_to_hour_format():
    segments = [
        {"start": 0, "text": "Opening"},
        {"start": 3590, "text": "Before the hour"},
        {"start": 3600, "text": "At the hour"},
        {"start": 4530, "end": 4540, "text": "Wrap up"},
    ]
    markers = [{"title": s["text"], "phrase": s["text"]} for s in segments]

    assert yt.chapters(segments, markers).splitlines() == [
        "00:00 Opening",
        "59:50 Before the hour",
        "1:00:00 At the hour",
        "1:15:30 Wrap up",
    ]


def test_chapters_cli_reports_missing_start(tmp_path, monkeypatch, capsys):
    segments = tmp_path / "segments.json"
    markers = tmp_path / "markers.json"
    segments.write_text('[{"text": "Opening", "start": 0}, {"text": "Lesson"}]')
    markers.write_text(
        json.dumps(
            [
                {"title": phrase, "phrase": phrase}
                for phrase in ("Opening", "Lesson", "Recap")
            ]
        )
    )
    monkeypatch.setattr(
        "sys.argv", ["youtube-publish.py", "chapters", str(segments), str(markers)]
    )

    with pytest.raises(SystemExit) as result:
        yt.main()

    assert result.value.code == 1
    assert (
        "Segment matched for Lesson needs a numeric start_seconds or start"
        in capsys.readouterr().err
    )


def test_upload_request_and_guard(tmp_path, monkeypatch):
    path = tmp_path / "profile"
    config = {
        "schema_version": 1,
        "enabled": True,
        "self_recorded_host": "youtube",
        "default_privacy_until_shownotes": "private",
        "channel_id": "mine",
        "title_template": "<Title> | <Event Year>",
        "video_description_template": "{conference} in {year}: {shownotes_url}",
    }
    path.write_text(
        json.dumps(
            {"schema_version": 5, "publishing_process": {"video_publishing": config}}
        )
    )
    video = tmp_path / "video"
    video.write_bytes(b"media")
    args = argparse.Namespace(
        command="upload",
        profile=path,
        title="Talk",
        event="Event",
        date="2020-01-02",
        shownotes_url="url",
        video=video,
    )
    client = Mock()
    monkeypatch.setattr(yt, "Client", lambda _: client)
    client.call.side_effect = [({}, {"items": [{"id": "other"}]})]
    with pytest.raises(ValueError, match="Channel mismatch"):
        yt.run(args)
    assert client.call.call_count == 1
    client.reset_mock()
    client.call.side_effect = [
        ({}, {"items": [{"id": "mine"}]}),
        ({"Location": yt.MEDIA + "session"}, {}),
        ({}, {"id": "ok"}),
    ]
    assert yt.run(args)["id"] == "ok"
    guard, insert, put = client.call.call_args_list
    assert "mine=true" in guard.args[1]
    assert (
        "notifySubscribers=false" in insert.args[1]
        and "uploadType=resumable" in insert.args[1]
    )
    assert json.loads(insert.args[2]) == {
        "snippet": {
            "title": "Talk | Event 2020",
            "description": "Event in 2020: url",
            "categoryId": "28",
        },
        "status": {"privacyStatus": "private"},
        "recordingDetails": {"recordingDate": "2020-01-02T00:00:00Z"},
    }
    assert put.args[2] == b"media"


def test_reconcile_and_bound_retries(tmp_path, monkeypatch):
    video = tmp_path / "video"
    video.write_bytes(b"abcdef")
    client = Mock()
    sleep = Mock()
    monkeypatch.setattr(yt.time, "sleep", sleep)
    headers = Message()
    headers["Range"] = "bytes=0-2"
    headers["Retry-After"] = "90"
    resume = HTTPError("url", 308, "resume", headers, None)
    transient = HTTPError("url", 503, "busy", Message(), None)
    client.call.side_effect = [
        ({"Location": yt.MEDIA + "session"}, {}),
        *([transient] * 9),
        resume,
        *([TimeoutError()] * 10),
    ]
    with pytest.raises(ValueError, match="10 consecutive"):
        yt.upload(client, video, {})
    assert client.call.call_args_list[2].kwargs["Content-Range"] == "bytes */6"
    assert client.call.call_args_list[11].args[2] == b"def"
    assert sleep.call_count == 19
    assert sleep.call_args_list[9].args == (90,)


@pytest.mark.parametrize("token_uri", [None, "https://oauth.example/token"])
def test_refresh_expired_user_token(tmp_path, monkeypatch, token_uri):
    path = tmp_path / "token.json"
    credentials = dict(
        token="old",
        refresh_token="refresh",
        client_secret="secret",
        client_id="client",
        expiry="2000-01-01T00:00:00Z",
    )
    if token_uri is not None:
        credentials["token_uri"] = token_uri
    path.write_text(json.dumps(credentials))
    exchange = Mock(side_effect=[({}, {"access_token": "fresh"}), ({}, {"items": []})])
    monkeypatch.setattr(yt, "exchange", exchange)
    client = yt.Client(path)
    client.call("GET", yt.API + "channels")
    request, api = [call.args[0] for call in exchange.call_args_list]
    assert request.full_url == (token_uri or "https://oauth2.googleapis.com/token")
    assert parse_qs(request.data.decode())["refresh_token"] == ["refresh"]
    assert api.get_header("Authorization") == "Bearer fresh"


@pytest.mark.parametrize("refreshed", ["fresh", ""])
def test_empty_cached_token_refreshes_before_api_call(tmp_path, monkeypatch, refreshed):
    path = tmp_path / "token.json"
    path.write_text(
        json.dumps(
            dict(
                token="",
                refresh_token="refresh",
                client_secret="secret",
                client_id="client",
            )
        )
    )
    exchange = Mock(side_effect=[({}, {"access_token": refreshed}), ({}, {})])
    monkeypatch.setattr(yt, "exchange", exchange)
    if not refreshed:
        with pytest.raises(ValueError, match=yt.CONSENT):
            yt.Client(path)
        assert exchange.call_count == 1
    else:
        yt.Client(path).call("GET", yt.API + "channels")
        assert exchange.call_count == 2
        assert exchange.call_args.args[0].get_header("Authorization") == "Bearer fresh"
    assert exchange.call_args_list[0].args[0].full_url == yt.TOKEN_URI


@pytest.mark.parametrize("command", ["set-thumb", "publish", "keep-private", "show"])
def test_post_upload_commands(tmp_path, monkeypatch, command):
    client = Mock()
    monkeypatch.setattr(yt, "Client", lambda _: client)
    monkeypatch.setattr(
        yt,
        "read_json",
        lambda _: {
            "schema_version": 5,
            "publishing_process": {
                "video_publishing": {
                    "schema_version": 1,
                    "self_recorded_host": "youtube",
                    "enabled": True,
                    "default_privacy_until_shownotes": "private",
                    "channel_id": "speaker",
                }
            },
        },
    )
    args = argparse.Namespace(
        command="publish" if command == "keep-private" else command,
        profile="profile",
        id="video",
    )
    channels = ({}, {"items": [{"id": "speaker"}]})
    snippet = dict(
        title="Original",
        categoryId="28",
        tags=["one"],
        description="Old",
        defaultAudioLanguage="fr",
        defaultLanguage="en",
    )
    writable_status = dict(
        embeddable=True,
        license="creativeCommon",
        publicStatsViewable=True,
        selfDeclaredMadeForKids=False,
        containsSyntheticMedia=True,
    )
    # The API double supplies an opaque value for the field-preservation check.
    scheduled = "2000-01-01T00:00:00Z"
    current = {
        "id": "video",
        "snippet": snippet,
        "status": dict(
            writable_status,
            privacyStatus="private",
            uploadStatus="processed",
            madeForKids=False,
            publishAt=scheduled,
        ),
    }
    videos = ({}, {"items": [current]})
    if command == "show":
        client.call.return_value = videos
        assert yt.run(args) == current
        assert client.call.call_count == 1
        return
    if command == "set-thumb":
        args.image = tmp_path / "approved.png"
        args.image.write_bytes(b"thumbnail")
        client.call.side_effect = [channels, ({}, {"items": []})]
        yt.run(args)
        assert client.call.call_args.args == (
            "POST",
            yt.MEDIA + "thumbnails/set?videoId=video&uploadType=media",
            b"thumbnail",
        )
        assert client.call.call_args.kwargs["Content-Type"] == "image/png"
    else:
        args.privacy = "private" if command == "keep-private" else "public"
        args.description = tmp_path / "description.txt"
        args.description.write_text("Reviewed chapters")
        client.call.side_effect = [channels, videos, ({}, {"id": "video"})]
        yt.run(args)
        body = json.loads(client.call.call_args.args[2])
        expected_status = dict(writable_status, privacyStatus=args.privacy)
        if command == "keep-private":
            expected_status["publishAt"] = scheduled
        assert body == {
            "id": "video",
            "snippet": dict(snippet, description="Reviewed chapters"),
            "status": expected_status,
        }
    assert client.call.call_args_list[0].args == (
        "GET",
        yt.API + "channels?part=id&mine=true",
    )


def test_transient_channel_check_and_mid_upload_refresh(tmp_path, monkeypatch):
    token_path = tmp_path / "token.json"
    token_path.write_text(
        json.dumps(
            dict(
                token="old",
                client_id="client",
                client_secret="secret",
                refresh_token="refresh",
                token_uri="https://oauth.example/token",
            )
        )
    )
    video = tmp_path / "video"
    video.write_bytes(b"abcdef")
    session = yt.MEDIA + "session"
    busy = HTTPError("url", 503, "busy", Message(), None)
    unauthorized = HTTPError("url", 401, "expired", Message(), None)
    exchange = Mock(
        side_effect=[
            busy,
            ({}, {"items": [{"id": "speaker"}]}),
            ({"Location": session}, {}),
            unauthorized,
            busy,
            ({}, {"access_token": "fresh"}),
            ({}, {"id": "uploaded"}),
        ]
    )
    sleep = Mock()
    monkeypatch.setattr(yt, "exchange", exchange)
    monkeypatch.setattr(yt.time, "sleep", sleep)
    client = yt.Client(token_path)

    yt.guard(client, "speaker")
    assert yt.upload(client, video, {}) == {"id": "uploaded"}
    first_put, final_put = (exchange.call_args_list[i].args[0] for i in (3, 6))
    assert first_put.full_url == final_put.full_url == session
    assert final_put.data == b"abcdef"
    assert final_put.get_header("Authorization") == "Bearer fresh"
    assert [call.args for call in sleep.call_args_list] == [(1,), (1,)]


@pytest.mark.parametrize("credential_source", ["file", "refresh", "transport"])
def test_cli_does_not_print_bearer_values(monkeypatch, capsys, credential_source):
    secret = "sensitive-example-token"
    credentials = dict(
        token=secret,
        client_id="client",
        client_secret="secret",
        refresh_token="refresh",
        token_uri="https://oauth.example/token",
    )
    if credential_source == "file":
        credentials["token"] += "\n"
    elif credential_source == "refresh":
        del credentials["token"]

    def exchange(request):
        if request.full_url == credentials["token_uri"]:
            return {}, {"access_token": secret + "\n"}
        raise ValueError(f"Invalid header: {request.get_header('Authorization')}")

    profile = {
        "schema_version": 5,
        "publishing_process": {
            "video_publishing": {
                "schema_version": 1,
                "enabled": True,
                "self_recorded_host": "youtube",
                "default_privacy_until_shownotes": "private",
                "token_path": "credentials",
            }
        },
    }
    monkeypatch.setattr(
        yt, "read_json", lambda path: profile if path == "profile" else credentials
    )
    monkeypatch.setattr(yt, "exchange", Mock(side_effect=exchange))
    monkeypatch.setattr(
        "sys.argv", ["youtube-publish.py", "show", "--profile", "profile", "id"]
    )
    with pytest.raises(SystemExit) as result:
        yt.main()
    assert result.value.code == 1
    stderr = capsys.readouterr().err
    assert secret not in stderr
    if credential_source == "transport":
        assert "Invalid request or response" in stderr
    else:
        assert yt.CONSENT in stderr
    assert yt.exchange.call_count == (0 if credential_source == "file" else 1)


SKILLS = SCRIPTS.parents[1]
RECORDING = SKILLS / "presentation-publisher/references/recording.md"


def test_recording_workflow_hands_off_to_ingress_after_publication_and_merge():
    doc = RECORDING.read_text()
    steps = [
        'stitch-recording.py"',
        "upload --profile",
        'Skill(skill: "illustrations")',
        "set-thumb --profile",
        "--require-lanes core,source-media,whisper",
        'fetch-transcript.py"',
        'youtube-publish.py" chapters',
        'Skill(skill: "shownotes-publisher")',
        "stage the Video line",
        "--privacy public",
        "show --profile",
        "After signed-out playback passes, release the merge gate",
        "verify the merged page",
        'Skill(skill: "vault-ingress")',
        "import the Video line from published shownotes",
        "live provider audit",
        "genuine YouTube rendition",
    ]
    offsets = [doc.index(step) for step in steps]
    assert offsets == sorted(offsets)
    assert "public `video_url`" in doc[offsets[-4] :]
    assert "outside the vault's `transcripts/` directory" in doc
    for removed in (
        "--rename-proxy",
        "video_local_path",
        "apply-source-repairs.py",
        "declare_local_audio",
        "assess_persisted_pattern_evidence_freshness",
    ):
        assert removed not in doc
    shownotes = (SKILLS / "shownotes-publisher/SKILL.md").read_text()
    gate = shownotes.split("For self-recorded uploads,", 1)[1].split("\n\n", 1)[0]
    assert (
        "Hold merge and auto-merge until the video is public and signed-out embed playback passes"
        in " ".join(gate.split())
    )
    assert "return the open PR URL" in shownotes
    brief = (SKILLS / "shownotes-publisher/references/talk-skill.md").read_text()
    staging = brief.split("### Self-recorded uploads awaiting publication", 1)[1]
    staging = " ".join(staging.split("### Synthesis", 1)[0].split())
    assert (
        "defer any analysis handoff until the recording workflow publishes the video and merges shownotes"
        in staging
    )
    assert (
        "use already-bound analysis if available and otherwise use the prepared sources"
        in staging
    )


@pytest.mark.parametrize("command", ["set-thumb", "publish", "show"])
def test_documented_youtube_commands_accept_leading_hyphen_ids(monkeypatch, command):
    line = next(
        line
        for line in RECORDING.read_text().splitlines()
        if f'youtube-publish.py" {command} ' in line
    )
    video_id = "-bcdefghij0"
    run = Mock(return_value={})
    monkeypatch.setattr(yt, "run", run)
    monkeypatch.setattr("sys.argv", shlex.split(line.replace("{id}", video_id))[1:])
    yt.main()
    assert run.call_args.args[0].id == video_id


def test_documented_chapter_transcription_uses_local_audio(monkeypatch):
    fetch = _import_script(
        str(SKILLS / "vault-ingress/scripts/fetch-transcript.py"), "fetch_transcript"
    )
    line = next(
        line
        for line in RECORDING.read_text().splitlines()
        if 'fetch-transcript.py"' in line
    )
    handle = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(fetch, "_handle_local_audio", handle)
    with pytest.raises(SystemExit) as result:
        fetch.main(shlex.split(line)[2:])
    assert result.value.code == 0
    args = handle.call_args.args[0]
    assert args.audio == "{stitched_wav}"
    assert args.out == "{chapter_transcript}"
    assert args.method == "whisper"


def test_ingress_transcript_command_accepts_leading_hyphen_id(monkeypatch):
    fetch = _import_script(
        str(SKILLS / "vault-ingress/scripts/fetch-transcript.py"), "fetch_transcript"
    )
    worker = (SKILLS / "vault-ingress/references/subagent-instructions.md").read_text()
    command = next(
        block for block in worker.split("```") if 'fetch-transcript.py"' in block
    )
    video_id = "-bcdefghij0"
    command = (
        command.removeprefix("bash")
        .replace("[--duration-seconds {seconds}]", "")
        .replace("{talk.transcript_source|unknown}", "unknown")
        .replace("{youtube_id}", video_id)
    )
    command = command.replace("\\" + "\n", "")
    resolve_id = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(fetch, "resolve_video_id", resolve_id)
    with pytest.raises(SystemExit) as result:
        fetch.main(shlex.split(command)[2:])
    assert result.value.code == 0
    resolve_id.assert_called_once_with(video_id)


def test_recording_workflow_uses_one_approved_thumbnail():
    doc = RECORDING.read_text()
    assert doc.index("upload --profile") < doc.index("`thumbnail_scope: source_only`")
    assert doc.index("`thumbnail_scope: source_only`") < doc.index(
        "set-thumb --profile"
    )
    assert 'set-thumb --profile "{profile}" -- "{id}" "{thumbnail_source}"' in doc
    assert "approved `thumbnail_source` to stage the Video line" in doc
    placement = (SKILLS / "shownotes-publisher/references/thumbnails.md").read_text()
    assert placement.index("supplies an approved `thumbnail_source`") < placement.index(
        "This run adds the"
    )
    illustrations = (SKILLS / "illustrations/references/thumbnails.md").read_text()
    assert "self-recorded presentation-publisher workflow" in illustrations


def test_video_publishing_survives_profile_regeneration():
    schema = (SKILLS / "vault-profile/references/speaker-profile-schema.md").read_text()
    migration = schema.split("**Migration:**", 1)[1].split("**Generation reset:**", 1)[
        0
    ]
    for setting in (
        "infrastructure.template_layouts[].use_for",
        "publishing_process.video_publishing",
        "publishing_process.video_upload",
    ):
        assert setting in migration
    assert "only value" not in migration


def test_recording_quota_accounts_for_expected_volume_and_existing_load():
    doc = RECORDING.read_text()
    quota = doc.split("Expect a few talks per month.", 1)[1]
    for text in (
        "100 uploads/day",
        "105 units per talk",
        "10,000 shared units/day",
        "measured",
        "Quotas page",
        "Subtract usage",
        "remaining",
    ):
        assert text in quota


def test_stitch_reports_unreadable_clip_with_ffprobe_reason(tmp_path, monkeypatch):
    clip = tmp_path / "broken.mp4"
    clip.touch()

    def run(cmd, **kwargs):
        raise st.subprocess.CalledProcessError(
            1, cmd, output="", stderr="moov atom not found\n"
        )

    monkeypatch.setattr(st.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(st.subprocess, "run", run)
    with pytest.raises(ValueError, match="moov atom not found.*Repair or replace"):
        st.stitch([clip], tmp_path / "talk.mp4")


@pytest.mark.parametrize(
    "markers",
    [
        [{"title": "Opening"}, {"title": "Lesson", "phrase": "lesson"}, {}],
        ["opening", "lesson", "recap"],
        {"title": "Opening", "phrase": "opening"},
    ],
)
def test_chapters_reject_malformed_markers(markers):
    segments = [{"start_seconds": 0, "end_seconds": 10, "text": "opening"}]
    with pytest.raises(ValueError, match="Supply markers as a JSON list"):
        yt.chapters(segments, markers)


@pytest.mark.parametrize("timing", [[], ["text"], {"segments": None}, [{"start": 0}]])
def test_chapters_reject_malformed_segments(timing):
    markers = [{"title": t, "phrase": t} for t in ("a", "b", "c")]
    with pytest.raises(ValueError, match="Supply Whisper segments"):
        yt.chapters(timing, markers)


@pytest.mark.parametrize(
    "timing,match",
    [
        (
            [
                {"start": 0, "end": 10, "text": "a"},
                {"start": [], "end": 20, "text": "b"},
                {"start": 20, "end": 40, "text": "c"},
            ],
            "numeric start",
        ),
        (
            [
                {"start": 0, "end": 10, "text": "a"},
                {"start": 10, "end": 20, "text": "b"},
                {"start": 20, "end": "30", "text": "c"},
            ],
            "must be numbers",
        ),
    ],
)
def test_chapters_reject_non_numeric_times(timing, match):
    markers = [{"title": t, "phrase": t} for t in ("a", "b", "c")]
    with pytest.raises(ValueError, match=match):
        yt.chapters(timing, markers)


def test_stitch_reports_unreadable_output_without_blaming_clips(tmp_path, monkeypatch):
    clip = tmp_path / "a.mp4"
    clip.touch()

    def run(cmd, **kwargs):
        if cmd[0] == "ffprobe" and Path(cmd[-1]) != clip:
            raise st.subprocess.CalledProcessError(1, cmd, output="", stderr="bad\n")
        if cmd[0] == "ffprobe":
            return Mock(
                stdout=json.dumps(
                    {"format": {"duration": 3}, "streams": [{"codec_name": "h264"}]}
                )
            )
        for arg in cmd:
            if arg.endswith((".mp4", ".wav")):
                Path(arg).touch()

    monkeypatch.setattr(st.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(st.subprocess, "run", run)
    with pytest.raises(ValueError, match="stitched MP4 output failed verification"):
        st.stitch([clip], tmp_path / "talk.mp4")


@pytest.mark.parametrize(
    "failure,expected",
    [
        (lambda: HTTPError("u", 429, "slow", Message(), None), "HTTP 429.*quota"),
        (lambda: HTTPError("u", 503, "down", Message(), None), "HTTP 503.*service"),
        (lambda: TimeoutError("t"), "TimeoutError.*network connection"),
    ],
)
def test_retry_exhaustion_names_last_failure_and_remedy(monkeypatch, failure, expected):
    monkeypatch.setattr(yt.time, "sleep", lambda seconds: None)

    def operation():
        raise failure()

    with pytest.raises(
        ValueError, match=f"10 consecutive failures \\(last: {expected}"
    ):
        yt.retry_transient(operation)


@pytest.mark.parametrize("bad", [float("inf"), float("nan")])
def test_chapters_reject_non_finite_times(bad):
    markers = [{"title": t, "phrase": t} for t in ("a", "b", "c")]
    starts = [
        {"start": 0, "end": 10, "text": "a"},
        {"start": bad, "end": 20, "text": "b"},
        {"start": 20, "end": 40, "text": "c"},
    ]
    with pytest.raises(ValueError, match="numeric start"):
        yt.chapters(starts, markers)
    ends = [
        {"start": 0, "end": 10, "text": "a"},
        {"start": 10, "end": 20, "text": "b"},
        {"start": 20, "end": bad, "text": "c"},
    ]
    with pytest.raises(ValueError, match="must be numbers"):
        yt.chapters(ends, markers)


@pytest.mark.parametrize(
    "start,end,match",
    [
        ("1" + "0" * 400, "40.0", "numeric start"),
        ("1" + "0" * 400, "40", "numeric start"),
        ("20", "1" + "0" * 400, "must be numbers"),
        ("-5", "40", "numeric start"),
    ],
)
def test_chapters_cli_rejects_out_of_range_times(
    tmp_path, monkeypatch, capsys, start, end, match
):
    segments = tmp_path / "segments.json"
    segments.write_text(
        '[{"start": 0, "end": 10, "text": "a"}, '
        '{"start": 10, "end": 20, "text": "b"}, '
        f'{{"start": {start}, "end": {end}, "text": "c"}}]'
    )
    markers = tmp_path / "markers.json"
    markers.write_text(json.dumps([{"title": t, "phrase": t} for t in "abc"]))
    monkeypatch.setattr(
        "sys.argv", ["youtube-publish.py", "chapters", str(segments), str(markers)]
    )
    with pytest.raises(SystemExit) as exit_:
        yt.main()
    assert exit_.value.code == 1
    assert match in capsys.readouterr().err


def test_missing_profile_field_names_field_and_remedy(monkeypatch, capsys):
    monkeypatch.setattr(yt, "read_json", lambda path: {"schema_version": 5})
    monkeypatch.setattr(
        "sys.argv", ["youtube-publish.py", "show", "--profile", "profile", "id"]
    )
    with pytest.raises(SystemExit) as exit_:
        yt.main()
    assert exit_.value.code == 1
    stderr = capsys.readouterr().err
    assert "'publishing_process'" in stderr
    assert "vault-profile" in stderr
