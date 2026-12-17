"""Stitch filename-ordered camera clips into a new MP4, WAV and optional vault proxy.

On success print JSON paths and verified duration. Existing outputs are refused.
Use --rename-proxy after private upload to name the existing proxy for its video ID.
"""

import argparse
import json
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from contextlib import ExitStack


def probe(path):
    result = subprocess.run(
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
    info = json.loads(result.stdout)
    return float(info["format"]["duration"]), info["streams"]


def stitch(clips, output, vault):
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
    if vault:
        directory = vault.resolve(strict=True) / "recordings"
        if directory.is_symlink():
            raise ValueError("Use a real recordings directory under the vault")
        directory.mkdir(exist_ok=True)
        outputs.append(directory / (output.stem + "-720p.mp4"))
    with ExitStack() as stack:
        staged = []
        for target in outputs:
            if target.exists() or target.is_symlink():
                raise ValueError(f"Choose a fresh output path: {target}")
            folder = stack.enter_context(tempfile.TemporaryDirectory(dir=target.parent))
            staged.append(Path(folder) / target.name)
        manifest = staged[0].parent / "clips.ffconcat"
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
        if vault:
            cmd.extend(
                [
                    *maps,
                    "-vf",
                    "scale=-2:720",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    str(staged[2]),
                ]
            )
        subprocess.run(cmd, check=True)
        for path in staged:
            if not math.isclose(probe(path)[0], total, rel_tol=0, abs_tol=0.25):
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
        "video_local_path": str(outputs[2].relative_to(vault.resolve()))
        if vault
        else None,
    }


def rename_proxy(vault: Path, locator: Path, video_id: str) -> dict[str, str]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError("Supply the 11-character YouTube video ID")
    if locator.parent != Path("recordings") or locator.suffix != ".mp4":
        raise ValueError("Supply the vault-relative recordings/*.mp4 proxy path")
    root = vault.resolve(strict=True)
    source = root / locator
    if source.parent.is_symlink() or source.is_symlink() or not source.is_file():
        raise ValueError(
            "Supply an existing regular proxy under the vault recordings directory"
        )
    target = source.with_name(f"{video_id}.mp4")
    if target != source:
        # A hard link preserves the proxy bytes and refuses an occupied name.
        with ExitStack() as rollback:
            target.hardlink_to(source)
            rollback.callback(target.unlink)
            source.unlink()
            rollback.pop_all()
    return {"video_local_path": target.relative_to(root).as_posix()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clips", nargs="*", type=Path)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--glob", default="*.MP4")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--vault", type=Path)
    parser.add_argument("--rename-proxy", type=Path, metavar="VAULT_RELATIVE_MP4")
    parser.add_argument("--video-id", help="use --video-id=ID for rename mode")
    args = parser.parse_args()
    try:
        if args.rename_proxy is not None:
            if (
                not args.vault
                or not args.video_id
                or args.output
                or args.directory
                or args.clips
            ):
                parser.error("Use --rename-proxy with --vault and --video-id only")
            receipt = rename_proxy(args.vault, args.rename_proxy, args.video_id)
        else:
            if (
                args.video_id is not None
                or bool(args.directory) == bool(args.clips)
                or args.output is None
                or args.output.suffix.lower() != ".mp4"
            ):
                parser.error("Supply clips or --directory, and an .mp4 output")
            receipt = stitch(
                args.directory.glob(args.glob) if args.directory else args.clips,
                args.output.absolute(),
                args.vault,
            )
        print(json.dumps(receipt))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
