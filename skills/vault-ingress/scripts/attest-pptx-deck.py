#!/usr/bin/env python3
"""Plan an owner decision for a PPTX deck.

Pass the vault root or tracking database, --deck, --evidence, and one of
--talk FILENAME, --no-talk --role ROLE, or --retire. Use --replace exactly
when the decision displaces another deck's claim on the delivery.

Exit 0 prints a schema-v2 mutation plan JSON object with one
record_pptx_attestation mutation to stdout. With --help, exit 0 prints usage
instead. Exit 1 prints the refusal reason to stderr for invalid decisions,
invalid or unreadable tracking data, unreadable deck bytes, or a retirement
that fails the source checks.
Exit 2 prints argparse usage and the argument error to stderr.
The planner reads the tracking database and checks the deck source, reading
deck bytes for decisions and present competing retirements. It writes no files.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from typing import Any

from pptx_catalog_assessment import (
    RETIREMENT_SOURCE_REQUIRED,
    attestation_deck_path,
    attestation_expectations,
    can_retire_deck,
    resolve_input,
    resolve_pptx_source_dir,
    resolved_talk_filenames,
    talks_by_filename,
)
from pptx_catalog_selection import observed_source_fingerprint
from pptx_talk_identity import ARTIFACT_ROLES, ROLE_COPY, ROLE_DELIVERY
from tracking_database import (
    MUTATION_PLAN_SCHEMA_VERSION,
    PPTX_ATTESTATION_RECORD_SCHEMA_VERSION,
    PPTX_COPY_ATTESTATION_RECORD_SCHEMA_VERSION,
    require_current_tracking_database,
    validate_pptx_attestation,
)
from tracking_database_io import (
    snapshot_tracking_database,
    decode_json_object,
    TrackingDatabaseIOError,
)


def plan(
    value: str,
    *,
    deck: str,
    talk: str | None,
    role: str | None,
    evidence: str,
    replace: bool = False,
    retire: bool = False,
) -> dict[str, Any]:
    root, path = resolve_input(value)
    db = require_current_tracking_database(
        decode_json_object(snapshot_tracking_database(path))
    )
    resolved = resolved_talk_filenames(talks_by_filename(db))
    if talk is not None and talk not in resolved:
        raise ValueError(
            f"unknown talk {talk!r}: pass --talk with the filename of an existing "
            "talk record, or use --no-talk --role for a non-delivery deck"
        )
    target = resolved[talk] if talk is not None else None
    source = resolve_pptx_source_dir(db, vault_root=root)
    deck = attestation_deck_path(db, deck, source)
    expected, replaces = attestation_expectations(
        db, deck, target, source=source, retire=retire
    )
    if replace != ("replace" in expected or "replace_attestation" in expected):
        raise ValueError(
            "--replace is required exactly when displacing another deck: add "
            "--replace to supersede the existing decision, or omit it otherwise"
        )
    record: dict[str, Any] = {
        "schema_version": (
            PPTX_COPY_ATTESTATION_RECORD_SCHEMA_VERSION
            if role == ROLE_COPY
            else PPTX_ATTESTATION_RECORD_SCHEMA_VERSION
        ),
        "kind": "retirement" if retire else "decision",
        "pptx_path": deck,
        "decided_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "evidence": evidence,
    }
    if retire:
        if talk is not None or role is not None:
            raise ValueError(
                "--retire takes neither a talk nor a role: drop --talk and --role"
            )
        validate_pptx_attestation(record, label="record")
        if not can_retire_deck(
            expected["expect"],
            source,
            expected["expect_pointers"].values(),
            competing="expect_conflict" in expected,
        ):
            raise ValueError(RETIREMENT_SOURCE_REQUIRED)
    else:
        identity = observed_source_fingerprint(deck, source)
        if identity is None:
            raise ValueError(
                f"cannot read the deck {deck!r}: restore a readable copy under the "
                f"configured PPTX source {str(source)!r}, then rerun"
            )
        record.update(
            talk_filename=target,
            role=role if target is None else ROLE_DELIVERY,
            source_identity=identity,
            replaces=replaces,
        )
        validate_pptx_attestation(record, label="record")
    return {
        "schema_version": MUTATION_PLAN_SCHEMA_VERSION,
        "mutations": [
            {"kind": "record_pptx_attestation", "record": record, **expected}
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vault")
    parser.add_argument("--deck", required=True)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--talk")
    choice.add_argument("--no-talk", action="store_true")
    choice.add_argument("--retire", action="store_true")
    parser.add_argument("--role", choices=sorted(ARTIFACT_ROLES - {ROLE_DELIVERY}))
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--replace", action="store_true")
    args = vars(parser.parse_args())
    if args.pop("no_talk") != bool(args["role"]):
        parser.error("--role is required only with --no-talk")
    try:
        print(json.dumps(plan(args.pop("vault"), **args), indent=2))
    except (ValueError, TrackingDatabaseIOError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
