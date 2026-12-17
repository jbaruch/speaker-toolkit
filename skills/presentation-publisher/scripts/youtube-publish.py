"""Publish self-recorded talks using a validated speaker profile and Google user consent.

Commands print the YouTube API result as JSON, except chapters (pasteable text).
Errors exit nonzero. Upload reads bounded chunks and reconciles interrupted PUTs.
"""

import argparse
import datetime as dt
import http.client
import json
import mimetypes
import re
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

API = "https://www.googleapis.com/youtube/v3/"
MEDIA = "https://www.googleapis.com/upload/youtube/v3/"
CHUNK = 8 * 1024 * 1024
CONSENT = "Complete Google authorized-user consent for YouTube outside the toolkit and configure token_path with the resulting token JSON."


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class NoRedirect(HTTPRedirectHandler):
    """Keep authorization headers and token exchanges on the selected endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def exchange(request):
    with build_opener(NoRedirect).open(request, timeout=120) as response:
        return response.headers, json.loads(response.read() or b"{}")


class Client:
    def __init__(self, path):
        path = Path(path).expanduser()
        if path.is_dir():
            path = path / "token.json"
        try:
            self.credentials = read_json(path)
            self.token = self.credentials.get("token")
            expiry = self.credentials.get("expiry")
            expires_at = None
            if expiry:
                expires_at = dt.datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                if expires_at.tzinfo is None:
                    expires_at = expires_at.replace(tzinfo=dt.timezone.utc)
            if not self.token or (expires_at and expires_at.timestamp() <= time.time()):
                self.refresh()
        except (OSError, ValueError, AttributeError) as exc:
            raise ValueError(CONSENT) from exc

    def refresh(self):
        try:
            form = {
                k: self.credentials[k]
                for k in ("client_id", "client_secret", "refresh_token")
            }
            uri = self.credentials["token_uri"]
            if urlsplit(uri).scheme != "https":
                raise ValueError(CONSENT)
            _, data = exchange(
                Request(
                    uri, data=urlencode(dict(form, grant_type="refresh_token")).encode()
                )
            )
            self.token = data["access_token"]
            if not self.token:
                raise ValueError(CONSENT)
        except (KeyError, OSError, ValueError, http.client.HTTPException) as exc:
            raise ValueError(CONSENT) from exc

    def call(self, method, url, data=None, **headers):
        request = Request(url, data=data, method=method, headers=headers)
        for attempt in range(2):
            request.add_header("Authorization", f"Bearer {self.token}")
            try:
                return exchange(request)
            except HTTPError as exc:
                if exc.code != 401:
                    raise
                if attempt:
                    raise ValueError(CONSENT) from exc
                self.refresh()
        raise AssertionError("unreachable")


def guard(client, expected):
    _, result = client.call("GET", API + "channels?part=id&mine=true")
    if not expected or [item["id"] for item in result["items"]] != [expected]:
        raise ValueError(
            "Channel mismatch: check channel_id and the account used for consent"
        )


def upload(client, path, metadata):
    size = path.stat().st_size
    if not size:
        raise ValueError("Choose a nonempty stitched MP4")
    url = (
        MEDIA
        + "videos?uploadType=resumable&part=snippet,status,recordingDetails&notifySubscribers=false"
    )
    offset = failures = 0
    session = None
    probe = False
    with path.open("rb") as video:
        while True:
            try:
                if not session:
                    headers, _ = client.call(
                        "POST",
                        url,
                        json.dumps(metadata).encode(),
                        **{
                            "Content-Type": "application/json",
                            "X-Upload-Content-Length": str(size),
                            "X-Upload-Content-Type": "video/mp4",
                        },
                    )
                    failures = 0
                    session = headers["Location"]
                    if (
                        urlsplit(session).scheme != "https"
                        or urlsplit(session).hostname != "www.googleapis.com"
                    ):
                        raise ValueError("Unexpected YouTube resumable session host")
                video.seek(offset)
                data = b"" if probe else video.read(CHUNK)
                extent = "*" if probe else f"{offset}-{offset + len(data) - 1}"
                _, result = client.call(
                    "PUT",
                    session,
                    data,
                    **{
                        "Content-Type": "video/mp4",
                        "Content-Range": f"bytes {extent}/{size}",
                    },
                )
                if not result.get("id"):
                    raise ValueError(
                        "Upload completed without a video ID; inspect YouTube Studio"
                    )
                return result
            except HTTPError as exc:
                if exc.code == 308:
                    acknowledged = exc.headers.get("Range")
                    end = (
                        int(acknowledged.removeprefix("bytes=0-")) + 1
                        if acknowledged
                        else 0
                    )
                    if not offset <= end < size:
                        raise ValueError("Unexpected resumable upload offset")
                    if end > offset:
                        failures = 0
                    elif not probe:
                        raise ValueError("YouTube acknowledged no upload progress")
                    offset, probe = end, False
                    continue
                if not 500 <= exc.code < 600:
                    raise
            except (
                URLError,
                ConnectionError,
                TimeoutError,
                http.client.IncompleteRead,
            ):
                pass  # Reconcile server offset before retransmitting any bytes.
            failures += 1
            if failures >= 10:
                raise ValueError(
                    "Upload stopped after 10 consecutive failures; inspect YouTube Studio before retrying"
                )
            time.sleep(min(2 ** (failures - 1), 32))
            probe = bool(session)


def chapters(timing, markers):
    segments = timing["segments"] if isinstance(timing, dict) else timing
    if len(markers) < 3:
        raise ValueError("Supply at least three chapter markers")
    previous = -10
    lines = []
    remaining = iter(segments)
    for marker in markers:
        title, phrase = marker["title"].strip(), marker["phrase"].strip().casefold()
        if not title or len(title.splitlines()) != 1 or not phrase:
            raise ValueError("Each marker needs a single-line title and a phrase")
        segment = next((s for s in remaining if phrase in s["text"].casefold()), None)
        if segment is None:
            raise ValueError(f"Could not match {title} in sequence")
        start = int(segment.get("start_seconds", segment.get("start")))
        if (not lines and start != 0) or start - previous < 10:
            raise ValueError(
                "Chapters must begin at 00:00 and be at least ten seconds apart"
            )
        lines.append(f"{start // 60:02}:{start % 60:02} {title}")
        previous = start
    last = segments[-1]
    end = last.get("end_seconds", last.get("end"))
    if isinstance(timing, dict):
        duration = timing.get("provenance", {}).get("duration_seconds")
        if duration is not None:
            end = duration
    if end is not None and end - previous < 10:
        raise ValueError("Final chapter is shorter than ten seconds")
    return "\n".join(lines)


def run(args):
    if args.command == "chapters":
        return chapters(read_json(args.segments), read_json(args.markers))
    profile = read_json(args.profile)
    config = profile["publishing_process"]["video_publishing"]
    if (
        profile["schema_version"] != 5
        or type(config.get("schema_version")) is not int
        or config["schema_version"] != 1
        or config.get("enabled") is not True
        or config["self_recorded_host"] != "youtube"
        or config["default_privacy_until_shownotes"] != "private"
    ):
        raise ValueError(
            "Regenerate the self-recorded publishing configuration with vault-profile"
        )
    client = Client(config.get("token_path", "~/.config/youtube-upload/"))
    if args.command != "show":
        guard(client, config["channel_id"])
    if args.command == "upload":
        date = dt.date.fromisoformat(args.date)
        fields = dict(
            title=args.title,
            conference=args.event,
            year=str(date.year),
            shownotes_url=args.shownotes_url,
        )
        title = re.sub(
            r"<Title>|<Event Year>",
            lambda m: args.title if m[0] == "<Title>" else f"{args.event} {date.year}",
            config["title_template"],
        )
        return upload(
            client,
            args.video,
            {
                "snippet": {
                    "title": title,
                    "description": config["video_description_template"].format(
                        **fields
                    ),
                    "categoryId": "28",
                },
                "status": {"privacyStatus": "private"},
                "recordingDetails": {"recordingDate": date.isoformat() + "T00:00:00Z"},
            },
        )
    if args.command == "set-thumb":
        url = (
            MEDIA
            + "thumbnails/set?"
            + urlencode({"videoId": args.id, "uploadType": "media"})
        )
        return client.call(
            "POST",
            url,
            args.image.read_bytes(),
            **{
                "Content-Type": mimetypes.guess_type(args.image.name)[0]
                or "application/octet-stream"
            },
        )[1]
    url = API + "videos?" + urlencode({"id": args.id, "part": "snippet,status"})
    items = client.call("GET", url)[1]["items"]
    if len(items) != 1:
        raise ValueError("Video unavailable; check the ID and channel")
    if args.command == "show":
        return items[0]
    snippet = {
        k: v
        for k, v in items[0]["snippet"].items()
        if k in ("title", "categoryId", "tags", "defaultLanguage")
    }
    snippet["description"] = args.description.read_text(encoding="utf-8")
    body = dict(id=args.id, snippet=snippet, status={"privacyStatus": args.privacy})
    return client.call(
        "PUT",
        API + "videos?part=snippet,status",
        json.dumps(body).encode(),
        **{"Content-Type": "application/json"},
    )[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ("upload", "publish", "show", "set-thumb", "chapters"):
        sub = subs.add_parser(name)
        if name == "chapters":
            sub.add_argument("segments")
            sub.add_argument("markers")
            continue
        sub.add_argument("--profile", required=True)
        if name == "upload":
            sub.add_argument("video", type=Path)
            for option in ("title", "event", "date"):
                sub.add_argument("--" + option, required=True)
            sub.add_argument("--shownotes-url", default="")
        else:
            sub.add_argument("id")
        if name == "set-thumb":
            sub.add_argument("image", type=Path)
        if name == "publish":
            sub.add_argument("--description", required=True, type=Path)
            sub.add_argument(
                "--privacy", required=True, choices=("private", "unlisted", "public")
            )
    try:
        result = run(parser.parse_args())
        print(result if isinstance(result, str) else json.dumps(result))
    except HTTPError as exc:
        parser.exit(
            1,
            f"YouTube returned HTTP {exc.code}; check channel access, quota and request metadata\n",
        )
    except (ValueError, KeyError, OSError, http.client.HTTPException) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
