#!/usr/bin/env python3
"""Verify that the Drive slide PDF matches the toolkit export.

Inputs are the exported local PDF, the selected Drive file ID, and the raw
Drive v3 files.get JSON on stdin or a signed-out PDF supplied via --downloaded.
The caller obtains fresh Drive data after upload and checks anonymous preview access.

Exit 0 prints JSON with the verified file_id, preview_url and checksum_algorithm.
Verification failures exit 1 with a diagnostic on stderr and no preview URL.
Usage errors exit 2. This command makes no network calls or writes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

DRIVE_ID = re.compile(r"[A-Za-z0-9_-]+")


def drive_checksum(metadata: dict[str, object]) -> tuple[str, str]:
    for field, algorithm, length in (
        ("sha256Checksum", "sha256", 64),
        ("md5Checksum", "md5", 32),
    ):
        value = metadata.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or not re.fullmatch(
            rf"[0-9a-fA-F]{{{length}}}", value
        ):
            raise ValueError(
                f"Drive returned an invalid {field}. Read fresh file metadata."
            )
        return algorithm, value.lower()
    raise ValueError(
        "Drive returned no PDF checksum. Wait for the upload and read metadata again."
    )


def metadata_checksum(file_id: str, metadata: object) -> tuple[str, str]:
    if not isinstance(metadata, dict) or metadata.get("id") != file_id:
        raise ValueError("Read Drive files.get metadata for the selected file ID.")
    if (
        metadata.get("mimeType") != "application/pdf"
        or metadata.get("trashed") is not False
    ):
        raise ValueError(
            "Select an active PDF in Drive and request its mimeType and trashed fields."
        )

    return drive_checksum(metadata)


def pdf_checksum(pdf: Path, algorithm: str, invalid_pdf: str) -> str:
    # Drive may return only MD5 for an older binary. This compares revisions
    # using authenticated provider metadata and makes no security decision.
    digest = hashlib.new(algorithm, usedforsecurity=False)
    with pdf.open("rb") as stream:
        header = stream.read(5)
        if header != b"%PDF-":
            raise ValueError(invalid_pdf)
        digest.update(header)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_checksum(downloaded: Path) -> str:
    try:
        return pdf_checksum(
            downloaded,
            "sha256",
            "The downloaded file is not a PDF. If Drive returned an HTML interstitial "
            "or sign-in page, obtain the PDF in a signed-out session and retry.",
        )
    except OSError as exc:
        raise ValueError(
            f"Cannot read the downloaded PDF at {downloaded}: {exc.strerror}. "
            "Pass a readable signed-out download path."
        ) from exc


def verify(
    pdf: Path, file_id: str, algorithm: str, expected: str, retry: str
) -> dict[str, str]:
    if (
        pdf_checksum(pdf, algorithm, "Pass the PDF produced by the slide export.")
        != expected
    ):
        raise ValueError(
            "The Drive PDF differs from the export. Sync or update the existing "
            f"Drive file, then {retry} and verify again."
        )
    return {
        "file_id": file_id,
        "preview_url": f"https://drive.google.com/file/d/{file_id}/preview",
        "checksum_algorithm": algorithm,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("file_id")
    parser.add_argument(
        "--downloaded", type=Path, metavar="FILE", help="signed-out Drive PDF download"
    )
    args = parser.parse_args()
    metadata: object = None
    try:
        if args.downloaded is None:
            try:
                metadata = json.load(sys.stdin)
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
                raise ValueError("Supply fresh Drive files.get JSON on stdin.") from exc
        if not DRIVE_ID.fullmatch(args.file_id):
            raise ValueError("Pass the selected Drive file ID.")
        if args.downloaded is None:
            algorithm, expected = metadata_checksum(args.file_id, metadata)
            retry = "read fresh metadata"
        else:
            algorithm, expected = "sha256", download_checksum(args.downloaded)
            retry = "fetch a fresh signed-out download"
        result = verify(args.pdf, args.file_id, algorithm, expected, retry)
    except OSError as exc:
        print(
            f"ERROR: Cannot read the PDF at {args.pdf}: {exc.strerror}. "
            "Pass a readable slide-export path.",
            file=sys.stderr,
        )
        return 1
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
