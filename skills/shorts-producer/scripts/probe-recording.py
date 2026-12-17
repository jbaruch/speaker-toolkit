#!/usr/bin/env python3
"""Check that a recording has picture and sound and can pass to talk-shorts."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

MP4_BRANDS = {"isom", "mp41", "mp42", "avc1", *(f"iso{i}" for i in range(2, 10))}


def passthrough(probe: dict) -> bool:
    streams = probe["streams"]
    video = [
        stream
        for stream in streams
        if stream["codec_type"] == "video" and not stream["disposition"]["attached_pic"]
    ]
    audio = [stream for stream in streams if stream["codec_type"] == "audio"]
    if not video:
        raise ValueError("No video stream. Supply a recording with picture and sound.")
    if not audio:
        raise ValueError("No audio stream. Supply a recording with the talk audio.")
    container = probe["format"]
    return (
        "mp4" in container["format_name"].split(",")
        and container.get("tags", {}).get("major_brand") in MP4_BRANDS
        and all(stream.get("codec_name") == "h264" for stream in video)
        and all(stream.get("codec_name") == "aac" for stream in audio)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    args = parser.parse_args()
    unreadable = (
        f"ffprobe could not read {args.recording}. Supply a readable recording."
    )
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=format_name:format_tags=major_brand:stream=codec_type,codec_name:stream_disposition=attached_pic",
                "-of",
                "json",
                str(args.recording.absolute()),
            ],
            stdout=subprocess.PIPE,
            check=True,
            timeout=60,
        )
        allowed = passthrough(json.loads(result.stdout))
    except FileNotFoundError:
        error = (
            "ffprobe is missing. Install ffmpeg or restore ffprobe to PATH and rerun."
        )
    except subprocess.TimeoutExpired:
        error = (
            f"ffprobe timed out reading {args.recording}. Check that the file is "
            "readable and downloaded locally, then rerun."
        )
    except OSError as exc:
        error = f"Could not run ffprobe ({exc}). Check that ffprobe is executable."
    except (
        subprocess.CalledProcessError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        error = unreadable
    except ValueError as exc:
        error = str(exc)
    else:
        print(json.dumps({"ok": True, "passthrough": allowed}))
        return 0
    print(json.dumps({"ok": False, "error": error}))
    print(error, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
