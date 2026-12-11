---
name: vault-ingress
description: >
  Parses presentation talks to catalog rhetoric patterns: opening hooks, humor style,
  pacing, transitions, audience interaction, slide design, and verbal signatures.
  Downloads YouTube transcripts and analyzes slides (from PPTX, Google Drive PDFs, or
  video extraction), examining HOW the speaker presents. Processes talks in parallel
  batches, interviews the speaker about what the recordings could not show, then
  updates the rhetoric summary and profile.
  Triggers: "parse my talks", "run the rhetoric analyzer", "analyze my presentation style",
  "how many talks have been processed", "update the rhetoric knowledge base",
  "check rhetoric vault status", "process remaining talks for style patterns".
user-invocable: true
---

# Vault Ingress — Incremental Talk Parser

Process steps in order. Do not skip ahead.

Each step's output (tracking DB state, batch results, per-talk artifacts) feeds the next.

Resolve the absolute path of this loaded `SKILL.md`, then set
`speaker_toolkit_root` to the plugin root two directories above the directory
containing this file. Never derive it from the consumer working directory.
Treat `{speaker_toolkit_root}` as absolute in every toolkit-owned command;
vault and source-artifact paths remain consumer-owned.
In an ACR install this skill's directory is named
`acr__jbaruch__speaker-toolkit__<skill>`; there, read every
`{speaker_toolkit_root}/skills/<name>/` path and every relative link into
another skill's `<name>/` as sibling `acr__jbaruch__speaker-toolkit__<name>/`.

Each run processes **unprocessed** talks, extracts rhetoric/style observations,
and refines the summary guidance. The vault lives at
`~/.claude/rhetoric-knowledge-vault/` (may be a symlink to a custom location).
All paths are relative to this **vault root**.

## Quick Reference

| Step | Required outcome |
|---:|---|
| 1 | Bootstrap/migrate, discover sources, and clear catalog/source preflight gates |
| 2 | Normalize the queue and claim one exact versioned batch |
| 3 | Run up to five per-talk workers in parallel |
| 4 | Validate, persist, render, and aggregate feedback transactionally |
| 5 | Interview the speaker about what the analysis could not see, before any further work |
| 6 | Apply speaker-approved narrative updates and write policy-bound Section 15 v3 |
| 7 | Finish pending PPTX visual evidence |
| 8 | Regenerate an existing speaker profile, then return here |
| 9 | Verify active improvement goals and record the downstream steps |
| 10 | Offer opt-in contribution of new visually evidenced styles |
| 11 | Deliver the end report and close the run's obligations |

## Key Files & References

| File / Reference | Purpose |
|------------------|---------|
| `tracking-database.json` | Source of truth — talks, status, config, confirmed intents |
| `rhetoric-style-summary.md` | Rhetoric & style guidance |
| `slide-design-spec.md` | Visual design rules from PDF + PPTX analysis |
| [references/schemas-db.md](references/schemas-db.md) | DB + subagent schemas; extraction output schemas |
| [references/bootstrap-and-preflight.md](references/bootstrap-and-preflight.md) | Step 1 vault bootstrap, runtime, discovery, and preflight workflow |
| [references/batch-persistence.md](references/batch-persistence.md) | Step 4 validation, persistence, rendering, and feedback sequence |
| [references/queue-selection.md](references/queue-selection.md) | Step 2 normalization, claims, freshness, replay, and recovery contract |
| [references/pptx-followup.md](references/pptx-followup.md) | Step 7 bounded PPTX follow-up and visual-evidence contract |
| [references/clarification-handoff.md](references/clarification-handoff.md) | Step 5 interview: topic selection, offer, disposition, and session contract |
| [references/end-report.md](references/end-report.md) | Step 11 speaker-facing end report contract |
| [references/schemas-obligations.md](references/schemas-obligations.md) | Run obligations ledger — clarification and report state that outlives a claim |
| [references/rhetoric-dimensions.md](references/rhetoric-dimensions.md) | 14 analysis dimensions |
| [references/subagent-instructions.md](references/subagent-instructions.md) | Step 3 per-talk procedure — transcript download, slide acquisition, fallback chains, return-JSON shape |
| [references/local-media-acquisition.md](references/local-media-acquisition.md) | Bounded audio/video acquisition, runtime gates, fact reuse, and failure preservation |
| [references/video-slide-extraction.md](references/video-slide-extraction.md) | Video-to-slides pipeline — layout heuristics, tuning, limitations |
| [references/crop-review.md](references/crop-review.md) | Reproducible contact sheets, individual-frame proposals, and owner crop approval |
| [references/markdown-decks.md](references/markdown-decks.md) | Slidev/presenterm/Marp/reveal-md decks — render lanes, register-and-requeue, reveal structure |
| [references/source-identity-preflight.md](references/source-identity-preflight.md) | Offline identity, duplicate-source, enum, and artifact integrity contracts |
| [references/source-identity-audit.md](references/source-identity-audit.md) | Networked, read-only capture of live provider identity evidence and review findings |
| [references/source-aliases.md](references/source-aliases.md) | Owner-reviewed recording aliases; hash-bound append, official-upload promotion, superseded history, and scan verification |
| [references/catalog-feedback-intake.md](references/catalog-feedback-intake.md) | Five-lane catalog-feedback schema, polarity, recurrence, and review contract |
| [references/pattern-catalog-contract.md](references/pattern-catalog-contract.md) | Read-only catalog graph, polarity, source-gate, and semantic-debt contract |
| [references/processing-rules.md](references/processing-rules.md) | Language policy, pattern migration logic, structured field rules |
| [references/known-issues.md](references/known-issues.md) | Edge cases — wide-angle recordings, Whisper hallucination, non-speaker talks |
| [references/entrypoint-failure-contracts.md](references/entrypoint-failure-contracts.md) | Per-script stdout, stderr, exit-code, and commit-position contract on failure |

Every agent-driven read of `tracking-database.json` must go through
`read-tracking-database.py`. Every agent-driven write not already owned by a
specialized toolkit script must go through `mutate-tracking-database.py`; never
parse or rewrite the file directly. Both commands and the mutation-plan contract
are documented in [references/schemas-db.md](references/schemas-db.md#owner-read-and-mutation-contract).

A talk is processable when preflight confirms at least one usable transcript,
slide, or video source. A talk may be transcript-only or slides-only and
finish `processed_partial`; `video_url` is not a queue prerequisite. Slide sources,
in order of preference:
1. `pptx_path` — richest data (exact colors, fonts, shapes via python-pptx)
2. `slides_url` — download PDF from Google Drive
3. a markdown deck (Slidev, presenterm, Marp, reveal-md) — render it to
   `slides/{talk}.pdf` and register it as a normal PDF source, per
   [references/markdown-decks.md](references/markdown-decks.md)
4. `video_url` — extract slides from the video using ffmpeg + perceptual dedup
5. none — transcript-only analysis (`processed_partial`)

The `slide_source` field tracks which path: `"pptx"`, `"pdf"`, `"both"`,
`"video_extracted"`, `"markdown"` (a Slidev/presenterm/Marp deck — provenance
only, it yields no slide evidence until rendered to PDF and re-registered as
`"pdf"`), or `"none"`. The top-level `markdown_decks` collection names the file
that deck was authored in and outlives the re-registration, so a changed deck
re-renders without being located again. The `pptx_catalog` array fuzzy-matches
`.pptx` files to shownotes entries.

## Step 1 — Bootstrap Vault State

For an explicitly requested standalone catalog metadata repair, use the
[root-only owner migration](references/schemas-db.md#root-only-owner-migration)
before the reviewed metadata transaction. Re-read through the owner, verify the
changes, report, and finish here. Do not select a batch, reparse, or regenerate
derived artifacts. A `runtime_repair` handoff from another skill's resolver
runs only [Runtime Repair](references/runtime-repair.md) for its `reason_code`,
then finishes here. Processing runs continue through bootstrap below.

Follow [Bootstrap and Preflight](references/bootstrap-and-preflight.md).
Complete migration, shownotes import, and catalog-only preflight before
selecting work. Read the summary/spec and report processed, remaining,
cataloged, matched, and extracted counts. Resume any unanswered clarification
offer or undelivered end report before selecting work.
Proceed immediately to Step 2.

## Step 2 — Select Talks to Process

Follow [Queue Selection](references/queue-selection.md) in full. Normalize once:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/queue-state.py" \
  "{vault_root}/tracking-database.json" normalize --intake
```

Select the filenames, pass their source-video and `local_audio` source-media
runtime gates as needed, and run the selected-source
preflight and provider audit in
[Bootstrap and Preflight](references/bootstrap-and-preflight.md).
Then claim those filenames only:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/queue-state.py" \
  "{vault_root}/tracking-database.json" claim --run-id <stable-run> \
  --batch-id <stable-batch> --now <timezone-aware-ISO> --intake \
  --filename <filename> [--filename <filename> ...]
```

Fresh claims are schema v7 and require return v7. A v7 return carries the v6
weighted score contract plus `provider_auto` transcript provenance. Use the stored claim on replay;
recover a stranded lease and issue a new generation. Set the best verified slide
source, use `skipped_no_sources` only when every source is unavailable, and honor
an explicit filename/title argument as a one-talk selection. Proceed immediately
to Step 3.

## Step 3 — Process Talks via Parallel Subagents (Batches of 5)

Launch up to five claimed talks in parallel, then complete Steps 4 and 6 before
the next batch. Step 5 runs once, between Steps 4 and 6 of the final batch.
Each worker must execute
[Per-Talk Subagent Instructions](references/subagent-instructions.md), A → B →
B2 → C, against its claim and current summary.

The claim fixes the return schema and immutable numeric baseline. Workers must
not parse Section 15 for numeric adherence or return engine-owned enrichment;
they return only observed analysis, raw inspection coverage, and citations.

## Step 4 — Persist Subagent Results

If any batch return declares a preserved local recording through
`structured_data.video_extraction.source_video_path`, `video_local_path`, or
`video_path`, first require the same `core,source-video` runtime gate from Step
2. One successful check gates validation, persistence, and analysis rendering
for that exact batch.

Then execute [Batch Persistence](references/batch-persistence.md) in order:

1. Validate the complete claimed batch.
2. Persist it atomically; never hand-map fields.
3. Render analyses from the same returns and persisted effective state.
4. After the final batch, aggregate catalog feedback without editing the catalog.

Any failure stops the sequence. A successful merge closes the lease and emits
the complete post-batch baseline. Then record the batch's obligations (the
reference's obligations bullet). After the run's final batch, proceed
immediately to Step 5; after an earlier batch, proceed to Step 6.

## Step 5 — Interview the Speaker

Ask the speaker now, before any further work. The recording cannot show what
the speaker meant, improvised, or cut, and their memory of the delivery fades
by the hour. The summary, profile, and goal steps that follow consume the
answers, so the interview never waits for them.

Follow [Clarification Handoff](references/clarification-handoff.md) exactly.
The ledger's `next_action` and `offer_mode` decide what to offer. Record the
offer, ask one question, wait for the speaker's reply, and record the answer
they gave; never answer on their behalf. An accepted session runs now through
`Skill(skill: "vault-clarification")` and is recorded when it returns. An
unanswered offer stays pending for the next run; it is never a decline, and
`record-downstream` refuses until the speaker answers.

A run that persisted no talks and resumed no obligations has no obligations
record and nothing to ask; it skips this step.

Proceed immediately to Step 6.

## Step 6 — Update Rhetoric Summary

Present `summary_updates` and `new_patterns` as a per-heading diff against the
statements they change, and apply only speaker-approved changes (unless this
batch was pre-authorized).
Follow the [Rhetoric Summary contract](references/processing-rules.md): rebuild
Section 15 only after the complete batch persists, never from a date cohort or
partial merge, and recount the database rather than incrementing totals. Its reader
accepts legacy inline blocks; every replacement writes v3 (schema-v5 policy stamp,
deterministic classifications) to the `rhetoric-pattern-history.json` sidecar.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-profile/scripts/section15_pattern_history.py" replace \
  {vault_root}/rhetoric-style-summary.md pattern-profile-candidate.json \
  {vault_root}/tracking-database.json
```

A stale candidate, invalid optional policy override, or nonzero exit makes no write;
absence of an override automatically selects bundled `speaker-toolkit-default@1`.
This step re-analyzes persisted outcomes without reparsing talks or changing raw
tracking/opportunity rows. Report the batch outcome, then continue the loop with the
next batch at Step 3, or, after the final batch, proceed to Step 7.

## Step 7 — Extract Remaining PPTX Visual Data

Follow [PPTX Follow-up](references/pptx-followup.md). Run one bounded directory
extraction — that invocation walks every eligible deck and takes no include
list. `classify-pptx-evidence.py` decides what to do with the results: persist a
new receipt only for the records it reports `needs_extraction`, and leave a
`current` record's receipt untouched. Never decide from `visual_extracted`
alone; a stale, legacy, or unverifiable record can carry `visual_extracted:
true` and still need one. See
[Bootstrap and Preflight](references/bootstrap-and-preflight.md).

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/pptx-extraction.py" \
  --directory "{pptx_source_dir}" {template_skip_arguments} \
  {directory_exclusion_arguments}
```

Use both exact config-derived argument sets from the
[PPTX scan contract](references/bootstrap-and-preflight.md#scan-for-pptx-files).
Safely extracted deck
results in a partial schema-v1 directory envelope remain usable, but only
`complete: true` authorizes a full-catalog or missing-deck conclusion. Use only
current schema-v4, artifact-bound deck evidence and the reference's matching,
rendered-page, OCR, and cross-talk rules. Proceed to Step 8.

## Step 8 — Regenerate Speaker Profile

If `{vault_root}/speaker-profile.json` exists, invoke `Skill(skill: "vault-profile")`
with the updated tracking database plus the resolved `{vault_root}` and exact
database-configured `{python_path}` as handoff context. The profile skill re-reads
the database and rejects a missing or mismatched interpreter; never let the handoff
fall back to `python3` on `PATH`. It writes speaker-profile schema v5 by classifying the existing raw
outcomes, including anything the Step 5 interview changed; this does not reparse
talks. Speaker-profile schema versions are independent of the return, claim, and
talk schema versions. Report the diff of changes (added fields, changed values)
so the speaker can verify. The profile skill's "Finish here" ends that skill,
not this run: when it returns, continue here.

If the profile doesn't exist, skip this step silently.

Proceed immediately to Step 9.

## Step 9 — Verify Improvement Goals and Record the Downstream Steps

With no active goal, skip the goal assessment and go straight to the
downstream record below. Otherwise follow
[Improvement Goal Verification](references/processing-rules.md#improvement-goal-verification)
using every active goal and the current full-cohort baseline:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-clarification/scripts/goal_generation_provenance.py" \
  < goal-generation-input.json
```

Require one valid assessment per goal before one expectation-bound transaction,
then re-read and report comparable, rebaseline, and unverifiable outcomes.
Then, with or without active goals, record that the run's downstream steps
are done. Exit 2 with `invalid_transition` means the Step 5 interview is still
owed: go back to Step 5, re-run Step 8 when its answers changed profile inputs
and the goal check above when they changed a goal, then record again. A run
that persisted no talks and resumed no obligations has no record to update:
skip this command. Such a run finishes here; Steps 10 and 11 do not run for it.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/run-obligations.py" \
  "{vault_root}/tracking-database.json" record-downstream \
  --run-id "{run_id}" --now "{iso_timestamp}"
```

Proceed to Step 10.

## Step 10 — Offer Style Contribution

For a newly discovered, visually evidenced reusable style, follow
[skills/illustrations/references/style-catalog.md](../illustrations/references/style-catalog.md#discoveries-and-opt-in-contribution).
Offer contribution as one separate question; never upload automatically.
If no new reusable style was observed, proceed silently to Step 11. Otherwise
proceed to Step 11 after the contribution decision and any explicitly approved
submission.

## Step 11 — Deliver the End Report

Compose and deliver the speaker-facing report per
[End Report](references/end-report.md): scope, findings, patterns and
antipatterns with their evidence, goal outcomes, profile changes, badges or an
explicit no-new-badges line, and the clarification outcome, under its
provenance restrictions. Deliver it in the conversation; artifact paths
supplement it. Then record it:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/run-obligations.py" \
  "{vault_root}/tracking-database.json" record-report \
  --run-id "{run_id}" --now "{iso_timestamp}" --report-file "{delivered_report_path}"
```

Exit 0 closes the run's obligations. Exit 2 with `invalid_transition` names
which prerequisite is missing: the clarification interview (return to Step 5)
or the downstream record (return to Step 4's rendering and Steps 6–9). Finish
here.

## Error Handling

| Transcript | Slides (PPTX/PDF) | Video | Status | Action |
|-----------|-------------------|-------|--------|--------|
| OK | OK | — | `processed` | Full analysis |
| OK | FAIL | OK | `processed` | Extract slides from video, then full analysis |
| OK | FAIL | FAIL | `processed_partial` | Transcript only (no visual analysis) |
| FAIL | OK | — | `processed_partial` | Slides only |
| FAIL | FAIL | OK | `processed_partial` | Extract slides from video, visual only |
| FAIL | FAIL | FAIL | `skipped_download_failed` | Skip, move on |

Persistence mechanically rechecks terminal reasons against the claimed talk.
`skipped_no_sources` requires no live capability; `skipped_download_failed`
requires a remote acquisition path and no verified local transcript/PPTX/PDF/video
artifact; stale or unreadable local declarations are not capabilities;
`skipped_duplicate` requires a bound duplicate `source_relation` target.

## Important Notes

- Create `transcripts/`, `slides/`, `analyses/` dirs if missing.
- Re-read tracking DB before writing (single source of truth).
- Merge summary changes into existing statements and retire superseded ones;
  never append a dated per-talk paragraph.
- Auto-score only source-located observations for `observable: true` catalog entries.
  Hidden preparation/provenance belongs in clarification, not pattern inference.
- Raw-score, breadth, and adherence comparisons are permitted only across an
  exact matching `opportunity_coverage_identity`. A mismatched or mixed cohort
  uses the explicit unavailable/empty sentinel; never normalize denominators.
- Classification availability is per domain. Use each domain and row's explicit
  status/reasons; never let an unavailable trend or mode erase available mastery,
  recurrence, underuse, or combination classifications.

For input-quality edge cases that require non-default handling — wide-angle
room recordings, Whisper hallucination on bad audio, non-speaker talks
slipping into playlists — see
[references/known-issues.md](references/known-issues.md).
