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
                str(args.recording.resolve()),
            ],
            stdout=subprocess.PIPE,
            check=True,
            timeout=60,
        )
        allowed = passthrough(json.loads(result.stdout))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "passthrough": allowed}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
