"""Image formats and numbered build frames shared by generation and deck assembly."""

import re
from pathlib import Path

# The first extension is the output spelling; discovery accepts every alias.
MIME_EXTENSIONS = {
    "image/jpeg": (".jpg", ".jpeg"),
    "image/png": (".png",),
    "image/webp": (".webp",),
    "image/gif": (".gif",),
}
EXT_MIME_MAP = {ext: mime for mime, exts in MIME_EXTENSIONS.items() for ext in exts}

FRAME_RE = re.compile(r"slide-\d+-build-(\d+)\.[A-Za-z0-9]+$")


def build_frames(directory: str | Path, slide: int) -> dict[int, Path]:
    frames = {}
    for path in sorted(Path(directory).glob(f"slide-{slide:02d}-build-*")):
        match = FRAME_RE.fullmatch(path.name)
        if not match or path.suffix.lower() not in EXT_MIME_MAP:
            continue
        if not path.is_file():
            raise SystemExit(f"{path.name} is not a file. Move it outside {directory}.")
        index = int(match[1])
        if index in frames:
            raise SystemExit(
                f"Move one of the duplicate frames {frames[index]} or {path} "
                f"outside {directory}, or append .bak to its name."
            )
        frames[index] = path
    return frames
