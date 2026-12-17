# Vault Bootstrap and Preflight

This is the complete normative Step 1 contract for `vault-ingress`. Execute
each section in order; later sections assume every earlier gate succeeded.

**Vault discovery** — canonical path is always `~/.claude/rhetoric-knowledge-vault/`.

1. **Path exists** — use as `vault_root`, then load the database with the strict
   owner read command in
   [schemas-db.md](schemas-db.md#owner-read-and-mutation-contract).
2. **Path missing** — first-time setup: ask preferred location via `AskUserQuestion`,
   create the directory (and symlink if a custom path was chosen), then use a sole
   `initialize_database` mutation carrying only `kind` and `config`. Omit
   `config.schema_version`: the initializer stamps the current database and
   config schema versions and creates the empty `talks`, `pptx_catalog`,
   `qr_codes`, `resources`, `thumbnails`, `confirmed_intents`, and
   `improvement_goals` arrays itself. The plan may also omit
   `pptx_directory_exclusions`; the initializer supplies the canonical default
   defined by the [PPTX scan contract](#scan-for-pptx-files). Include that field
   only when the speaker explicitly requests a valid customization.
   Review the dry-run and apply it with `--expected-sha256 missing`; never create
   the JSON file directly.

**Schema gate** — vault-ingress owns the tracking database shape and migrations.
The stdlib-only strict reader may use the host interpreter for the initial
bootstrap read only. Read `config.python_path` from an existing database, or ask
for the interpreter path without writing the database when that field is absent.
Immediately re-read the same canonical path with that configured interpreter and
require the same SHA-256; restart discovery if the generation changed. Use the
configured interpreter for migration, queue commands, and every later toolkit
command.

If an unusable QR schema blocks that initial read, follow the speaker-authorized
[explicit QR-version recovery](schemas-db.md#explicit-qr-version-recovery)
contract. Stop on refusal; never lower the root version to force a migration.

Before that migration runs, and only when this run is a migration or a reparse,
capture the corpus-wide persisted-observation audit against a COPY of the
database:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/audit-persisted-pattern-observations.py" \
  "{path_to_database_copy}"
```

It runs here, before the migration, because migration restamps and may repair
the very observations the report is meant to describe — the same audit run
afterwards describes the repaired corpus, not the one the reparse decision is
about. Read-only, which is what makes a copy safe to point it at.

Stdout is stable JSON carrying per-reason-code counts and the filenames behind
each. Exit 1 means at least one talk's persisted observations are unusable: a
finding about the corpus, not a failure of the audit, and the report is still on
stdout. Exit 3 is a broken audit with empty stdout. Attach the counts to the
repair/reparse report.

Run the owner migration before any other database mutation:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/migrate-tracking-database.py" \
  "{vault_root}/tracking-database.json"
```

Exit 0 writes one dry-run JSON report with `input_sha256`, source and target
schema versions, `output_sha256`, `record_counts`, `persisted_observations`,
`changed`,
`database_written: false`, `warnings`, and the deterministic backup path. A
changed report authorizes this exact apply command:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/migrate-tracking-database.py" \
  "{vault_root}/tracking-database.json" --apply --expected-sha256 "{input_sha256}"
```

Exit 0 from apply writes one JSON report with `database_written: true`, preserves
the complete original bytes under `{vault_root}/.backups/`, and atomically
installs the current root from the [owner compatibility contract](schemas-db.md#schema-versioning)
with config schema v3. A current root with config
schema v1 or v2 is also a migration: root `from_schema_version` and
`to_schema_version` both remain at that current root, while `record_counts.config` records the
config upgrade.

`persisted_observations` reports what the migration did to corrupt persisted
pattern observations: `repaired` counts talks whose exact inverse-schema field
swap was undone in place, `requeued` counts talks whose defect it refused to
guess at, which keep their original bytes and return to the queue with
`reprocess_reason: persisted_observation_invalid`. A non-zero count in either
field means the migration changed state and is a real write, not a no-op. The
decision predicate is `gate_persisted_observations` in
`skills/vault-ingress/scripts/migrate-tracking-database.py`. A non-empty `warnings` array means replacement
completed with a durability warning and must not be reported as a failed/no-write
run. Exit 2 writes one error object to stdout plus a diagnostic to stderr and
leaves the database unchanged. Recover or
complete every active queue claim named by the diagnostic. For an unversioned
database, use `queue-state.py ... inspect` to identify the lease and
`queue-state.py ... recover` to close it. Those two commands accept schema 0;
recovery changes only queue-lease/status state and does not stamp or migrate the
database or talk record. The existing queue transition may advance a recovered
legacy claim receipt from schema v1 to v2 while adding its release fields. Rerun
migration dry-run, then apply its new exact digest. Do not copy a digest across
runs. `queue-state.py ... normalize` and `queue-state.py ... claim` require
the owner-current database schema.

**Config bootstrapping** — ask once per missing user-owned field and persist to the tracking
database with expectation-bound `set_config` mutations. Re-read after every
successful apply and use the new hash for the next plan. Core fields: `shownotes` (enabled, source.type, source.path_or_url,
source.talks_subdir, url.base, url.template, thumbnail_path_template,
slug_convention), `pptx_source_dir`, `python_path`, `template_skip_patterns`,
and `pptx_directory_exclusions`. The exclusion field is not a missing-field
question: initialization supplies the canonical default, while migration supplies
that default when absent or preserves an existing valid custom list. Ask about or
change it only when the speaker explicitly wants to customize directory pruning.
See [schemas-db.md](schemas-db.md) for the full schema and
[schemas-config.md](../../vault-profile/references/schemas-config.md) for
field-by-field semantics and migration notes.

When switching `pptx_source_dir`, use a separate `set_config` plan from owner
decisions and attested deck updates. Include `expect_pointers` for the absolute
talk pointers under the old root so the switch clears them in the same write.
Review the removal entries in the dry run before applying.

`python_path` is the interpreter authority for every operational command below;
never fall back to whichever `python3` happens to be on `PATH`. Installed plugin
bundles do not include `pyproject.toml`, so immediately probe the configured
runtime with the shipped stdlib-only checker:

Remove obsolete config fields with `delete: true`; never pass the missing marker
as a `value`. If the owner read exposes that marker as a present legacy value,
use the expectation-bound deletion in
[schemas-db.md](schemas-db.md#owner-read-and-mutation-contract), then re-read
before another config write.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py" \
  --lanes core,pdf,pptx
```

All owner-authored tracking writes below require the owner-current database and config
schema 3 after this gate. Preserve every independent record version and validate the complete
candidate before installing it. Only `migrate-tracking-database.py` may move
readable legacy roots to the current schema; its hash precondition binds replacement to the exact input
bytes as documented above.

Core requires Python 3.10+ and PyYAML and is blocking. The PDF lane requires
pypdf plus psutil; the PPTX lane requires python-pptx plus psutil. Both parser
lanes run behind bounded worker supervision. Preserved source-video evidence has
its own narrow `source-video` lane requiring psutil plus `ffprobe`; require that
lane before
preflight, persistence, queue, or profile work will inspect a local recording
declared by `structured_data.video_extraction.source_video_path`,
`video_local_path`, or `video_path`.
The canonical vault locator may be the configured symlink; the PDF
boundary and the persisted-evidence freshness check map that trusted root to
storage while still rejecting every descendant symlink/reparse redirect. Trusted-root bindings retain the directory
object's stable identity and policy attributes, not mutable child-content size or
timestamps; PDF and PPTX leaf generations remain exact. The checker emits report
schema v3. It checks module and command availability. `pyproject.toml` owns the
version pins. Generic audio/video acquisition uses `source-media`;
its runtime and owner boundaries are documented in
[Bounded Local-Media Acquisition](local-media-acquisition.md).
Use `youtube-download` for callers that run `"{python_path}" -m yt_dlp`.
The lane requires psutil and a successful `"{python_path}" -m yt_dlp --version`
run. The v3 report records yt-dlp under
`modules`. Audio acquisition through the console script uses
`youtube-download-console`, which requires psutil and records yt-dlp under
`commands` using the acquisition owner's executable resolution.
A missing optional lane is reported as degraded and must not erase a healthy
transcript or alternate slide lane.
Require a lane before using it, for example `--require-lanes core,pdf`. Remote
Drive acquisition additionally needs the `gdown` module; captions need
`youtube-transcript-api`; audio download fallback needs `yt-dlp`; rendered PDF
inspection needs `pdftoppm`; video extraction needs Pillow, ImageHash, numpy,
and filelock, plus `ffmpeg` and `ffprobe`; local Whisper needs `mlx-whisper`, psutil, `ffmpeg`, and `ffprobe`; rendering a
markdown-authored deck needs that deck's own tool, one lane per flavor (see
[markdown-decks.md](markdown-decks.md)).
Inspect those with the checker's `google-drive`, `captions`,
`youtube-download-console`, `pdf-render`, `video`, `whisper`, and `markdown-deck-*`
lanes as selected talks
require; use `source-video` for evidence over an already-preserved recording and
`video` for frame extraction. Each lane is independent: a failed optional
import/tool disables only that lane. Import failure details appear under the
lane's `module_failures`;
dependency absence, initializer exceptions, native crashes, and timeouts
degrade an optional lane or block a required lane without
breaking the one-JSON contract. The checker writes a recovery instruction to
stderr whenever a lane is unavailable.

**Scan for new talks:** run the deterministic scanner in its default read-only
mode:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/scan-shownotes.py" \
  "{vault_root}/tracking-database.json"
```

Read the structured report before any mutation. `add` and `update` entries are
safe deterministic proposals; `review_required` entries need a human decision.
The scanner uses exact filename identity, derives supported YouTube and Google
Drive IDs, and keeps every matching `source_rejections` identity inactive.
For comparison only, title equality applies Unicode NFC and maps straight/curly
single and double quote glyphs to the same narrow equivalents. It preserves
case, other punctuation, and wording. Conference equality applies NFC plus
casefold only and preserves whitespace. The scanner never writes these
comparison transforms back to the database or report. Incomplete metadata,
substantive conflicts, and normalized filename collisions remain proposals.
Disabled, `remote_url`, and `none` sources return a structured no-op.

For an exact-filename match, pass the stored and proposed title plus stored
conference/date context to the shared title-agreement contract documented in
[schemas-db.md](schemas-db.md#shownotes-scanimport-report). Agreement keeps the
authored title unchanged. Disagreement emits `existing_title_conflict` and
leaves the entry `review_required`.

Apply the reviewed deterministic proposals with the same command plus
`--apply`. Only `add` and `update` entries mutate the tracking database. New
records receive current `schema_version` and status `"pending"`; exact-filename
updates fill empty fields without overwriting established values. The write is
atomic and rejects a tracking-database symlink. See
[schemas-db.md](schemas-db.md#shownotes-scanimport-report)
for the complete report and mutation contract.

## Scan for PPTX files

Use directory extraction for the PPTX follow-up or an explicit catalog
maintenance run. Before claiming an intake batch, extract and register only
the delivered decks identified for the selected talks. The same catalog writer
accepts a single-deck extraction result.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/pptx-extraction.py" \
  "<selected-pptx-path>"
```

For directory extraction, use the bounded discovery entrypoint. It owns
symlink/reparse-point rejection and aggregate file/input/output/wall budgets.
Pass the resolved vault root with `--vault-root`. When the vault is a strict
descendant of `pptx_source_dir` after resolving symlinks and filesystem case
aliases, discovery prunes that exact subtree before descending into it. If
the vault and source roots resolve to the same directory, the vault option
does not prune it. Sibling directories remain eligible even if they share the
vault directory's name.

Read the exact `config.template_skip_patterns` and
`config.pptx_directory_exclusions` arrays from the strict owner-read result.
Set `{template_skip_arguments}` to one separately shell-quoted
`--skip=<exact-value>` argument per array entry, preserving its order. An empty
array produces zero arguments; never add an implicit default.
Set `{directory_exclusion_arguments}` the same way, using one
`--exclude-directory=<exact-component>` argument per exclusion. These are
case-insensitive exact directory-name components at any descendant depth—not
substrings, paths, globs, or regular expressions. The sole owner-default
source is
`skills/vault-ingress/scripts/pptx_discovery_contract.py::DEFAULT_PPTX_DIRECTORY_EXCLUSIONS`;
do not copy or reconstruct that list in workflow prose.
Do not broaden that code-owned default to plausible authored-content directory
names without an explicit speaker-specific customization.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/pptx-extraction.py" \
  --directory "{pptx_source_dir}" --vault-root "{vault_root}" {template_skip_arguments} \
  {directory_exclusion_arguments}
```

Require exit status zero before consuming the public schema-v1
`pptx_directory_batch` envelope's `results[]` or `skipped[]`. A
whole-root discovery failure exits nonzero and emits a compact top-level
`error` containing the public `reason_code` plus any closed
`details.supervisor_reason_code`; report both and stop the PPTX scan. Never
reinterpret that failure's root `skipped[]` receipt as a successful empty scan.

On exit zero, `complete` is true exactly when `incomplete_reason_codes` is
empty. A partial scan deliberately still exits zero so its safely extracted
per-deck results can be reviewed and persisted. Preserve those results and all
skip receipts, report the incomplete reasons, and rerun after remediation. Only
`complete: true` proves that all eligible descendants were considered; without
it, never claim full catalog coverage, infer that a missing deck does not exist,
or convert an empty result into an absence conclusion. Legacy unversioned
`{"results": ..., "skipped": ...}` output has unknown completeness and must be
rerun before any coverage or absence claim.

Use root-relative `results[].pptx_path` identities to fuzzy-match `talks[]` entries
and retain every `skipped[]` receipt. Treat the envelope's `complete` and
`incomplete_reason_codes` fields as authoritative; never reclassify receipts by
reason string. Configured exclusion dirents use a separate bounded
policy-enumeration allowance rather than the eligible-entry budget, so policy
pruning cannot hide an authored sibling; exhausting that allowance fails closed.
Directory intent must remain explicit:
do not omit `--directory` or
pre-probe the root with `find`, a recursive glob, or a per-file loop. The bounded
authenticated discovery worker owns root validation and enumeration. Report counts,
then use `catalog-pptx-deck.py` to plan the reviewed writes. The owner catalog
command emits `record_pptx` mutations with schema version 3 for ordinary
records and version 4 for copies. Never hand-build either shape. The command
includes the exact prior catalog record and, for a match, the talk's exact
prior `pptx_path` expectation. A record whose deck has
had no extraction attempt carries `visual_evidence: null`; a record claiming
visual evidence carries the receipt binding extractor schema, pipeline version,
exact source fingerprint, and artifact identity.

A matched record also carries `identity_assessment`: the assessment produced by
`skills/vault-ingress/scripts/pptx_talk_identity.py` for that exact deck against
the database's talks, serialized whole. Obtain it by assessing the deck BEFORE
deciding the binding — the assessment is what decides it, not a confirmation of a
decision already made. An unmatched record carries `identity_assessment: null`.

For a deck not yet in the catalog, and for a cataloged row whose evidence
`classify-pptx-evidence.py` reports `needs_extraction`, one command plans all of
that from the saved extraction output:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/catalog-pptx-deck.py" \
  "{vault_root}" --extraction extraction.json [--deck <pptx_path>]... \
  [--artifact-dir <vault-relative>] [--dry-run]
```

- Input: a schema-v1 `--directory` envelope or one deck's result, every result at
  the current extraction schema and pipeline. Anything else is refused.
- Selection: without `--deck`, every uncataloged deck in the input and every
  cataloged one the classifier reports `needs_extraction`. The default also selects
  current rows in the input in the following cases.
  - The latest owner decision assigns a stored copy a non-copy role.
  - The latest owner decision marks a stored non-copy as a copy.
  - A stored copy no longer matches a cataloged original and has no owner copy decision.
  - A stored unbound non-copy now matches a cataloged original and has no owner
    decision or an owner delivery decision.

  Other current rows require `--deck`. With `--deck`, only selected decks
  are opened. Matching fingerprints in the extraction input can still flag
  a possible copy among unselected decks for review.
  A selected online-only deck or catalog extraction artifact reports
  `deck_unreadable` with reason `artifact_dataless` and a download inventory.
  Download the listed file and rerun before applying a refresh.
- Side effect: unless `--dry-run`, each planned deck's extraction result is written
  to `<artifact-dir>/<sha256>.json` under the vault (default `pptx-extractions`).
  Content addressing makes a rerun write nothing new. A symlinked component below the
  vault root refuses the write. The database is never written.
- Exit 0: stdout is one JSON report with `decks[]`, `artifacts_planned`,
  `artifacts_written` and `mutation_plan`. A `review_required` deck is a finding, not
  a failure.
- Exit 2: the database, the extraction result, `--artifact-dir` or an artifact write
  is unusable. Stdout is `{ok: false, code, error}` and stderr one line. Stop there,
  consume no `mutation_plan`, and fix the input it names.

After exit 0, apply its `mutation_plan` through `mutate-tracking-database.py`'s usual
dry-run and apply. Read `decks[]` first. A `review_required` deck is in no plan and goes to owner
review; the dispositions and their reason codes are in the script's module docstring.
A new talk's folder often holds several revisions, and each one proves the same talk,
so name the delivered one with `--deck`. A `refresh` replaces the stored row's
receipt and the assessment behind the binding it already has, expecting that exact
row. A live [owner decision](pptx-followup.md#owner-review) can instead bind,
rebind or unbind during receipt renewal. Use the sweep for other current rows.
Both scripts assess every talk record. Evidence from an explicit duplicate
`source_relation` counts toward its target regardless of talk status. An
existing deck claim through either record holds a new binding for review.
Missing, unknown, or cyclic duplicate targets stop assessment with
`pptx_duplicate_target_invalid`.
The writer rejects an assessment that does not authorize the binding; the
predicate is `binding_refusal` in
`skills/vault-ingress/scripts/pptx_talk_identity.py`, shared with preflight. Route a rejected deck to owner review
rather than persisting it.

Rows bound before that writer existed carry no assessment. Preflight blocks
unproven bindings for talks in its evidence scope. For explicit catalog
maintenance, assess the whole catalog at once with:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/sweep-pptx-talk-identity.py" \
  "{vault_root}"
```

Read-only. Stdout is one JSON object carrying `disposition_counts`,
`unresolved_binding_count`, and a `rows[]` entry per catalog row. Exit 0 means
the catalog was assessed — contradictions included, since this reports rather
than gates; preflight is the gate. Exit 2 means the database is unusable and
writes an error object with a closed `code` to stdout plus one diagnostic line
to stderr; stop there and repair the database, never consume a failed report as
if the catalog were clean. The disposition taxonomy and the signals it observes
are in the script's module docstring.

`binding_contradicted` names a deck feeding one talk's evidence to another and
is owner-review work before any reparse; `binding_confirmed` supplies the
assessment a `record_pptx` write carries. `--dispositions` narrows the reported
rows without changing the counts.

`--emit-mutations` builds owner plans from the whole catalog.
`move_plan` moves a duplicate's binding when fresh proof selects its target and
the target is available. It also enacts an attested move between unrelated
talks or a first binding on an unbound row. Apply the sever and `record_pptx` together as one plan.
`mutation_plan` severs the remaining unproven bindings and clears a talk's
`pptx_path` when it points to the severed deck. `proof_plan` stores confirmation
through `record_pptx`. Moves and confirmations preserve a visual receipt when
the resolved delivery is unchanged and its source fingerprint matches the
current deck. Otherwise they clear the receipt so it can be regenerated.

Discard v1 plans and re-run the sweep to account for duplicate pointers.
Each v2 plan is exactly the `{schema_version, mutations}` envelope
`mutate-tracking-database.py` accepts, so lift one out of the report and apply
it as-is. The report's own `unseverable[]` sits beside them, never inside:
it names every row no plan could address, so a complete-looking plan cannot
hide a binding it left in place. A nonempty `unseverable[]` is owner work
before the reparse, not something to apply.

Review and dry-run one plan at a time. Use the sweep's `sha256` as the expected
input digest to pin the duplicate links and other assessed state. Each plan
also pins the exact catalog rows and talk paths it writes. Re-run the sweep
after applying a plan.
Never decide from
`visual_extracted` alone whether a deck needs extraction. Run:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/classify-pptx-evidence.py" \
  "{vault_root}"
```

It classifies every catalog record and prints one JSON object. Extract the records
whose `needs_extraction` is true. For a `dataless` row, review its
`cloud_artifacts` inventory, download the listed file with the cloud provider,
and rerun classification before scheduling extraction. See the script's
module docstring for arguments, output shape, and exit codes. A legacy record's
bare claim reads as unknown-generation evidence, and an unreadable deck or a deleted artifact reads
as unverified — never as current (see [schemas-db.md](schemas-db.md) —
`pptx_catalog` v1 -> v2). See
[schemas-db.md](schemas-db.md) for the PPTX extraction output
schema (per-slide visual data, shape types, global design stats).
Consume current schema v4. A v0/v1 record has unknown timing, not zero timing;
v2 has the pre-build timing lanes but lacks raw build-list evidence,
archive-recovery, and exact native/render audit receipts; v3 lacks required
shape/image capability bindings. Regenerate v0-v3
output for current analysis. An unknown future
schema is unusable until this reader is updated. The vault-profile layout-only
consumer is the documented v1/v2/v3/v4 exception for the unchanged
`template_layouts` field. Non-empty `archive_recovery` is degraded evidence:
restore or re-export a required native deck before claiming or returning it.

**Pattern taxonomy recovery:** See [processing-rules.md](processing-rules.md) for the queue-owned
contract. Step 2 normalization deterministically routes processed results outside
the active pattern-scoring generation back to `needs-reprocessing`; do not infer
generation currency from processing date or hand-edit those statuses.

**Pattern catalog preflight:** Before source selection or re-analysis, run:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/audit-pattern-catalog.py"
```

Stdout is stable JSON. Exit 1 means structural catalog errors: stop before
scoring. Exit 0 may include `semantic_debts`; present those for human review and
do not auto-edit names, aliases, definitions, or graph relationships. The input,
report, and no-write contracts are defined in
[pattern-catalog-contract.md](pattern-catalog-contract.md).

**Conditional source-video runtime gate:** Use only the selected records from
the strict owner-read database payload to determine whether preflight may inspect any
preserved local recording declared by
`structured_data.video_extraction.source_video_path`, `video_local_path`, or
`video_path`. When it may, require the configured runtime before invoking
preflight:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py" \
  --lanes core,source-video --require-lanes core,source-video
```

Do not pre-open, hash, hydrate, or invoke `ffprobe` directly on the recording.
The supervised source-video assessor owns availability, exact-generation hashing,
media inspection, caching, and diagnostics. Repair a failed required lane before
allowing preflight to inspect that recording. An unavailable or unreadable video
disables only source-video evidence; it must not erase or invalidate independently
verified transcript, rendered-PDF, or native-PPTX evidence.

**Conditional declared-audio runtime gate:** When a selected talk has a
declaration in `local_audio`, require its lane before invoking preflight.
The bounded media owner probes those declarations.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py" \
  --lanes core,source-media --require-lanes core,source-media
```

Repair a failed required lane before preflight inspects declared audio. Never
probe the audio directly; an unusable declaration unbinds only the transcript
and timing receipts it would have bound.

**Catalog preflight (Step 1):** After bootstrapping and shownotes import, run
the read-only offline gate before selecting talks. This checks database
structure, stored identity and duplicate sources across the catalog.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/preflight-vault.py" \
  "{vault_root}" --catalog-only
```

**Selected-source preflight (Step 2):** Before claiming, run the same gate with
one `--filename` per selected talk in place of `--catalog-only`. Pass the
conditional runtime checks above for those talks. The gate keeps the
catalog-wide metadata checks and verifies local artifacts for those filenames.
Use the command without either option for a deliberate full-vault audit.

Exit 1 means one or more blocking integrity errors (identity disagreement,
unqualified duplicate recording, invalid source claim, or a claimed completed
artifact that is missing): stop and repair those records/artifacts before
processing. Exit 0 may still carry warnings for legacy evidence gaps or pending
artifacts; report them, but they do not make the vault unusable. Exit 2 carries
a real report whose single blocking `preflight_unexpected_failure` finding means
the gate never completed — treat the vault as unverified, not clean, per
[Entrypoint Failure Contracts](entrypoint-failure-contracts.md). The stable JSON
report and evidence shape are defined in
[source-identity-preflight.md](source-identity-preflight.md).

After selected-source preflight, capture and compare live YouTube provider
evidence for the same filenames:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/audit-source-identities.py" \
  "{vault_root}" --filename <filename> [--filename <filename> ...]
```

This networked audit invokes `yt-dlp` once per selected active YouTube ID and
prints deterministic JSON without changing the vault. Review every proposed
`source_identity` block and finding, especially `likely_non_delivery_clip` and
`same_id_cross_talk_collision`. Provider uploader is not speaker evidence,
upload date is not recorded date, and the provider webpage URL must never be
auto-applied as an active source. See
[source-identity-audit.md](source-identity-audit.md).
If shownotes reported a source conflict for a selected talk, add
`--candidates-from "{scan_report_path}"` to that same command.

Only after that human review, write a source-repair plan containing supported
facts and exact old-value preconditions. If any repair in the plan sets
`video_local_path` or `video_path`, require both runtime lanes before dry-run
and apply, including when the current database has no local video locator:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py" \
  --lanes core,source-video --require-lanes core,source-video
```

Repair any failed required lane before running the source repair. If the repair
reports `video_dependency_unavailable`, use the runtime check to identify and
restore the missing dependency. Then dry-run the plan before applying:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/apply-source-repairs.py" \
  {vault_root}/tracking-database.json source-repair-plan.json
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/apply-source-repairs.py" \
  {vault_root}/tracking-database.json source-repair-plan.json --apply
```

To register a local recording, place a copy (for example, at 720p with the
original timeline) under the vault's `recordings/` directory. Set
`video_local_path` to the vault-relative path in the source-repair plan. Repair
and preflight also accept absolute `video_local_path` and `video_path` locators
within the vault. Both forms must stay within the vault and avoid symlinks below
its root. Repair refuses invalid locators, and preflight reports them as
blocking findings for the affected talks.

The apply command validates the whole plan before mutation, refuses active queue
claims, writes a byte-for-byte backup under `{vault_root}/.backups/`, and replaces
the DB atomically. Rerun preflight for the same filenames after applying.
Claim only after blocking findings reach zero.

Registering a source that did not exist at analysis time — a markdown-authored
deck exported to PDF, a recording that finally published, a hand-recovered
transcript — is the same plan plus a deliberate requeue. One repair sets the
new source fields, `status: "needs-reprocessing"`, and
`reprocess_reason: "source_added"`. `apply-source-repairs.py` refuses a plan
that adds a source to an already-analyzed talk without that pair.
`queue-state.py normalize` will not do it:
normalization requeues drifted evidence, and a source that arrived is not
drift. The reasons that let a completed claim's `result_status` disagree with
the talk status are named in
`skills/vault-ingress/scripts/queue_claim_contract.py`
(`DELIBERATE_REPROCESS_REASONS`).

A speaker correction is the same requeue with nothing to register. When
`vault-clarification` records a ruling that invalidates a persisted finding, one
repair sets `status: "needs-reprocessing"` and
`reprocess_reason: "speaker_correction"`, with `expect` holding their current values.
Normalization won't do this either, since nothing drifted. The next claim hands
workers the ruling through `confirmed_intents`, and the reparse replaces the analysis
through the normal claim, validate, persist and render path.

The summary's status block is owner-generated, never hand-edited. Refresh it at
safe checkpoints — after migration or recovery, after normalization, and after a
batch persists — with:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/render-vault-status.py" \
  "{vault_root}" --generated-at "{iso_timestamp}"
```

That is a dry run: it writes nothing and prints one JSON object on stdout.
`--summary` overrides the summary path; `--generated-at` is required and is
recorded in the block, so a render is reproducible.

The report fields this workflow reads:

- `summary_sha256` — the digest to pass back as `--expected-sha256`
- `changed` — false means the installed block already matches; skip the apply
- `summary_written` — true only after an apply installed new bytes
- `status` — the derived counts, and `block` the exact text that would install

Apply with the digest the dry run reported:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/render-vault-status.py" \
  "{vault_root}" --generated-at "{iso_timestamp}" \
  --apply --expected-sha256 "{summary_sha256_from_dry_run}"
```

Exit 0 succeeded. Exit 3 is the precondition alone: the summary's bytes are no
longer the ones the digest named, so re-run the dry run and apply with the new
digest — never force it. Exit 2 is every other failure — the database or the
summary could not be read, locked, or installed — and its JSON carries a typed
`code` plus an actionable `error`; act on that, do not retry blindly.

The block carries the database SHA-256 it was derived from, so a consumer can
tell a stale block from a current one; the tracking database stays the authority
and prose counts are never trusted on their own.

Read `rhetoric-style-summary.md` and `slide-design-spec.md`. Report:
"X processed, Y remaining. PPTX: A cataloged, B matched, C extracted."

Then check for a run that persisted talks but never finished with the speaker:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/run-obligations.py" \
  "{vault_root}/tracking-database.json" pending
```

`adopt_required: true` means this vault has no obligations ledger yet: adopt
it now, before any batch, so every claim already closed is recorded as
history by its exact identity and every claim closed from here on is
reconciled, then read `pending` again:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/run-obligations.py" \
  "{vault_root}/tracking-database.json" adopt --now "{iso_timestamp}"
```

Read all three lists. `open_required` names persisted talks the ledger does
not cover (a crash between the merge and `open`), each with a `reason`: for
`unrecorded_run` and `missing_talks`, run `open` for that run with exactly the
talks listed, then treat it like any pending run; for
`talks_persisted_after_completion` and `talks_persisted_after_answer`, open
those talks under a fresh run id with `--from-run "{listed run_id}"`, which
binds them to the exact fact that was left uncovered even when another run
has merged the same talk since. An `unrecorded_run` the speaker decides not
to pursue is dismissed instead, with the reason in their words, so it stops
being listed (only a listed run can be dismissed, and a fact it persists
later is listed again):

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/run-obligations.py" \
  "{vault_root}/tracking-database.json" dismiss \
  --run-id "{run_id}" --now "{iso_timestamp}" --reason-from "{reason_file}"
```

Write the speaker's reason, in their words, to `{reason_file}` first: it is
free text and never goes through a shell string.

Every listed run is opened or dismissed; none is left for a later run to
hide.
`pending` lists runs owing an answer, downstream steps, or a report: before
selecting any new work, resume each at the earliest step its `next_action`
names, using that run's recorded `run_id` — `offer_clarification`,
`await_disposition`, and `complete_clarification_session` at Step 5 through
[clarification-handoff.md](clarification-handoff.md);
`complete_downstream_steps` at Step 4's rendering (when that batch's returns
are still on disk; otherwise note the missing analyses for the end report) and
then Steps 6–9, ending with `record-downstream`; `deliver_end_report` at
Step 11 through [end-report.md](end-report.md). `next_action` names the
interview before the downstream steps, so a resumed run asks the speaker
first. `deferred_offers` lists offers
the speaker deferred with their return conditions; one whose condition is now
met is raised again at Step 5, and the rest stay listed for their conditions
without blocking anything. A pending run with nothing left to process still
owes the speaker its answer or its report; a completed processing claim never
stands in for either. Proceed to Step 2 once `pending` and `open_required` are
empty and no deferred offer's condition has been met. Ledger shape and the
`next_action` vocabulary: [schemas-obligations.md](schemas-obligations.md).
