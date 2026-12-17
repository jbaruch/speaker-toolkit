"""Recording publication boundaries with local media and YouTube doubles."""

import argparse
import json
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
        for arg in cmd:
            if arg.endswith((".mp4", ".wav")):
                Path(arg).touch()

    monkeypatch.setattr(st.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(st.subprocess, "run", run)
    if drift:
        with pytest.raises(ValueError, match="Duration mismatch"):
            st.stitch(clips, output, tmp_path)
        assert not output.exists()
    else:
        receipt = st.stitch(clips, output, tmp_path)
        assert receipt["video_local_path"] == "recordings/talk-720p.mp4"
        assert (tmp_path / receipt["video_local_path"]).is_file()


@pytest.mark.parametrize("starts", [[0, 10, 22], [0, 9, 22], [1, 11, 22], [0, 10]])
def test_chapters(starts):
    phrases = ["opening", "lesson", "recap"]
    segments = [
        {"start_seconds": s, "end_seconds": s + 10, "text": p}
        for s, p in zip(starts, phrases)
    ]
    segments[0]["text"] += " recap"
    markers = [{"title": p.title(), "phrase": p} for p in phrases[: len(starts)]]
    if starts == [0, 10, 22]:
        assert (
            yt.chapters({"segments": segments}, markers)
            == "00:00 Opening\n00:10 Lesson\n00:22 Recap"
        )
    else:
        with pytest.raises(ValueError):
            yt.chapters(segments, markers)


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
    resume = HTTPError("url", 308, "resume", headers, None)
    transient = HTTPError("url", 503, "busy", headers, None)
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
    assert sleep.call_count == 18


def test_refresh_expired_user_token(tmp_path, monkeypatch):
    path = tmp_path / "token.json"
    path.write_text(
        json.dumps(
            dict(
                token="old",
                refresh_token="refresh",
                client_secret="secret",
                client_id="client",
                token_uri="https://oauth.example/token",
                expiry="2000-01-01T00:00:00Z",
            )
        )
    )
    exchange = Mock(side_effect=[({}, {"access_token": "fresh"}), ({}, {"items": []})])
    monkeypatch.setattr(yt, "exchange", exchange)
    client = yt.Client(path)
    client.call("GET", yt.API + "channels")
    request, api = [call.args[0] for call in exchange.call_args_list]
    assert request.full_url == "https://oauth.example/token"
    assert parse_qs(request.data.decode())["refresh_token"] == ["refresh"]
    assert api.get_header("Authorization") == "Bearer fresh"


@pytest.mark.parametrize("command", ["set-thumb", "publish", "show"])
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
    args = argparse.Namespace(command=command, profile="profile", id="video")
    channels = ({}, {"items": [{"id": "speaker"}]})
    snippet = dict(title="Original", categoryId="28", tags=["one"], description="Old")
    current = {
        "id": "video",
        "snippet": snippet,
        "status": {"privacyStatus": "private"},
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
        args.privacy = "public"
        args.description = tmp_path / "description.txt"
        args.description.write_text("Reviewed chapters")
        client.call.side_effect = [channels, videos, ({}, {"id": "video"})]
        yt.run(args)
        body = json.loads(client.call.call_args.args[2])
        assert body == {
            "id": "video",
            "snippet": dict(snippet, description="Reviewed chapters"),
            "status": {"privacyStatus": "public"},
        }
    assert client.call.call_args_list[0].args == (
        "GET",
        yt.API + "channels?part=id&mine=true",
    )
