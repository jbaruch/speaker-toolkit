"""Stitch filename-ordered camera clips into a new MP4 and mono WAV.

On success print JSON paths and verified duration. Existing outputs are refused.
"""

import argparse
import json
import math
import shutil
import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path


def probe(path, remedy="Repair or replace that clip, then rerun."):
    try:
        result = _ffprobe(path)
    except subprocess.CalledProcessError as exc:
        reason = (exc.stderr or "").strip()[-500:] or f"exit status {exc.returncode}"
        raise ValueError(f"ffprobe could not read {path}: {reason}. {remedy}") from exc
    info = json.loads(result.stdout)
    return float(info["format"]["duration"]), info["streams"]


def _ffprobe(path):
    return subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "format=duration:stream=codec_name",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def stitch(clips, output):
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise ValueError(f"Install FFmpeg with {tool} and add it to PATH")
    clips = sorted((p.absolute() for p in clips), key=lambda p: (p.name, str(p)))
    if not clips or any(
        not p.is_file() or "\n" in str(p) or "\r" in str(p) for p in clips
    ):
        raise ValueError("Supply existing clips with single-line filenames")
    durations, streams = zip(*(probe(p) for p in clips))
    if any(not stream for stream in streams):
        raise ValueError("Choose camera clips that each contain a video stream")
    total = sum(durations)
    tag = ["-tag:v", "hvc1"] if streams[0][0]["codec_name"] == "hevc" else []
    outputs = [output, output.with_suffix(".wav")]
    for target in outputs:
        if target.exists() or target.is_symlink():
            raise ValueError(f"Choose a fresh output path: {target}")
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        probe_file = Path(folder) / "link-probe"
        probe_file.touch()
        try:
            (Path(folder) / "link-probe-copy").hardlink_to(probe_file)
        except OSError as exc:
            raise ValueError(
                f"Choose an --output folder on a filesystem with hard links "
                f"(APFS or ext4, not exFAT or FAT): {output.parent} ({exc})"
            ) from exc
        staged = [Path(folder) / target.name for target in outputs]
        manifest = Path(folder) / "clips.ffconcat"
        manifest.write_text(
            "".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in clips)
        )
        maps = ["-map", "0:v:0", "-map", "0:a:0"]
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(manifest),
            *maps,
            "-c",
            "copy",
            *tag,
            str(staged[0]),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(staged[1]),
        ]
        subprocess.run(cmd, check=True)
        for path in staged:
            remedy = (
                f"The stitched {path.suffix[1:].upper()} output failed verification "
                "and was discarded; check the clips' streams and rerun."
            )
            if not math.isclose(probe(path, remedy)[0], total, rel_tol=0, abs_tol=0.25):
                raise ValueError(
                    f"Duration mismatch for {path.name}; check clip order and streams"
                )
        # Hard links publish complete files without overwriting a concurrent run.
        with ExitStack() as rollback:
            for stage, target in zip(staged, outputs):
                target.hardlink_to(stage)
                rollback.callback(target.unlink)
            rollback.pop_all()
    return {
        "video": str(output),
        "audio": str(outputs[1]),
        "duration_seconds": total,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clips", nargs="*", type=Path)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--glob", default="*.MP4")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if bool(args.directory) == bool(args.clips) or args.output.suffix.lower() != ".mp4":
        parser.error("Supply clips or --directory, and an .mp4 output")
    try:
        receipt = stitch(
            args.directory.glob(args.glob) if args.directory else args.clips,
            args.output.absolute(),
        )
        print(json.dumps(receipt))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
