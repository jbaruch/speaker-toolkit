#!/usr/bin/env python3
"""Convert a backgrounds manifest JSON into the ApplyBackgrounds spec string.

The manifest is produced by `apply-illustrations-to-deck.py --backgrounds-out`:

    {"schema_version": 1, "layout_graphics": "hide"|"show",
     "backgrounds": {"<1-based slide #>": "/abs/image", ...}}

Legacy unversioned manifests default to ``show`` when the setting is absent.
A leading ``layout_graphics=hide|show`` token is always emitted.
The spec string consumed by the ApplyBackgrounds VBA macro is
`layout_graphics=hide|show;<#>=<path>;<#>=<path>...`, sorted by slide number.
Paths may not contain the
`;` or `=` delimiters. This deterministic conversion is split out of
`apply-backgrounds.sh` so it can be unit-tested (the VBA side cannot run in CI).

Usage:
    backgrounds-manifest-to-spec.py <manifest.json>   # prints the spec to stdout
"""

import json
import sys
from pathlib import Path


def manifest_to_spec(manifest: object) -> str:
    """Return the ApplyBackgrounds spec with a graphics token and sorted slides.

    Raises ValueError (with an actionable message) on any malformed input: a
    non-object manifest, a non-object `backgrounds`, an empty manifest, a
    non-integer slide key, a non-string path, or a path containing a `;`/`=`
    delimiter (which would corrupt the spec the macro parses), an unsupported
    version, or an invalid graphics setting.
    """
    if not isinstance(manifest, dict):
        raise ValueError(
            "manifest must be a JSON object like "
            '{"backgrounds": {"<slide #>": "/abs/image", ...}}'
        )
    if "schema_version" in manifest:
        version = manifest["schema_version"]
        if type(version) is not int or version != 1:
            raise ValueError(
                f"unsupported backgrounds manifest schema_version {version!r} "
                "(expected integer 1 or an unversioned legacy manifest). "
                "Regenerate it with apply-illustrations-to-deck.py --backgrounds-out "
                "from the same toolkit release as this reader."
            )
        layout_graphics = manifest.get("layout_graphics")
    else:
        layout_graphics = manifest.get("layout_graphics", "show")
    if layout_graphics not in ("hide", "show"):
        raise ValueError(
            "manifest 'layout_graphics' must be 'hide' or 'show', "
            f"got {layout_graphics!r}"
        )

    backgrounds = manifest.get("backgrounds", {})
    if not isinstance(backgrounds, dict):
        raise ValueError(
            "manifest 'backgrounds' must be an object mapping slide # -> image path"
        )
    if not backgrounds:
        raise ValueError(
            "manifest has no 'backgrounds' entries — nothing to apply; skip the "
            "ApplyBackgrounds pass when there are no FULL (Safe zone) slides"
        )

    def slide_num(key: object) -> int:
        # JSON object keys are strings; an int key can only come from a manifest
        # built in-process. Anything else takes the same rejection path it
        # always did, now without asking int() to consume an arbitrary object.
        if isinstance(key, (str, int)):
            try:
                return int(key)
            except ValueError:
                pass
        raise ValueError(f"slide key {key!r} is not an integer")

    tokens = [f"layout_graphics={layout_graphics}"]
    for key in sorted(backgrounds, key=slide_num):
        path = backgrounds[key]
        if not isinstance(path, str):
            raise ValueError(
                f"image path for slide {key} must be a string, got {type(path).__name__}"
            )
        if ";" in path or "=" in path:
            raise ValueError(
                f"image path for slide {key} contains a reserved spec delimiter "
                f"(';' or '='): {path!r} — rename the file so its path has neither"
            )
        tokens.append(f"{slide_num(key)}={path}")
    return ";".join(tokens)


def main() -> None:
    if len(sys.argv) != 2:
        print("usage: backgrounds-manifest-to-spec.py <manifest.json>", file=sys.stderr)
        sys.exit(2)
    path = Path(sys.argv[1])
    try:
        raw = path.read_text()
    except OSError as exc:
        print(
            f"ERROR: cannot read manifest {path}: {exc.strerror or exc} — "
            f"generate it with apply-illustrations-to-deck.py --backgrounds-out",
            file=sys.stderr,
        )
        sys.exit(1)
    try:
        manifest = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"ERROR: manifest {path} is not valid JSON: {exc}", file=sys.stderr)
        sys.exit(1)
    try:
        print(manifest_to_spec(manifest))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
