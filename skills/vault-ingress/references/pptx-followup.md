# PPTX Follow-up and Visual Finalization

This is the complete normative Step 7 contract for `vault-ingress`. It covers
post-batch PPTX selection, bounded extraction, current-schema admission,
rendered-page evidence, matching, and cross-talk visual updates.

Runs once after all Step 3 batches have completed.

The bounded directory invocation walks every eligible deck and accepts no
include list, so it is the extraction step that runs, unchanged.
`classify-pptx-evidence.py` gates what happens to its results: persist a new
receipt for the records it reports `needs_extraction`. Keep `current` receipts
unless catalog selects the row for a copy-role transition described below.
For `dataless` rows, use the download inventory and rerun classification after
the provider finishes downloading the listed files.
Unmatched entries and PDF-primary talks with a PPTX already report
`pending`, so naming them separately can only overwrite a record the classifier
proved current. The gate is never a boolean read: a stale, legacy, or
unverifiable record can carry `visual_extracted: true` and still need a fresh
receipt — see
[bootstrap-and-preflight.md](bootstrap-and-preflight.md) for the command and its
output contract. Use the bounded directory invocation from that same reference
and select the root-relative results it names; do not replace it with
`**/*.pptx` or a shell/per-file extraction loop. Reuse the exact config-derived `{template_skip_arguments}` and
`{directory_exclusion_arguments}` (including zero arguments for either empty
array), keep the explicit `--directory` flag, preserve every bounded skip
receipt, and never admit a `~$` Office lock file. Require the public schema-v1
`pptx_directory_batch` envelope. Safely extracted results from a partial batch
remain usable, but only `complete: true` authorizes a full-catalog conclusion,
a claim that a missing deck does not exist, or absence inferred from an empty
result. Legacy unversioned batch output has unknown completeness and must be
rerun before any such claim.

One owner path persists that envelope, for new decks and cataloged rows alike:
save it and run `catalog-pptx-deck.py` on it without `--deck` (command and
output contract in [bootstrap-and-preflight.md](bootstrap-and-preflight.md)).
It selects uncataloged decks, rows the classifier reports `needs_extraction`,
and current rows eligible for copy-role transitions under the default catalog
rules. This includes a stored v4 copy whose latest owner decision assigns it a
delivery or another non-copy role. A refresh uses `record_pptx` with the exact
stored row as its expectation and carries the new receipt. It keeps the row's
binding with an assessment re-derived from the receipt's source bytes unless
the owner has ruled otherwise. Catalog reports an unsupported refresh as
`review_required`.
Use `sweep-pptx-talk-identity.py` for other current-row decisions. Apply the
catalog `mutation_plan` through `mutate-tracking-database.py`'s dry-run and apply.
If a precondition refusal reports a changed row, rerun the command
against the current database. Never hand-build a `record_pptx` record or its
artifact.

Require schema v4 for current analysis. Regenerate v0-v3 output and stop on an
unknown future schema rather than interpreting missing fields as zero. When
rendered pages were inspected, rerun that selected deck as one supervised
single-artifact invocation with `--rendered-pdf <path.pdf>` and one or more
`--inspected-pages <PAGE|START-END>` arguments so the extraction receipt binds the
exact artifacts and covered pages. A non-empty `archive_recovery`
blocks a required native-deck claim until the source is restored or re-exported.
For every catalog finding or citation, OCR is affirmative only at the individual
receipt level: use `recovered_text` only when that same receipt has
`trustworthy_text: true`. Never promote `ocr_text` or an OCR channel's aggregate
`text` directly; both retain low-confidence text for review.

**PPTX matching rules:** The .pptx files are in `Conference/Year/TalkName.pptx` and
shownotes entries have `conference` and `title` fields. Fuzzy-match by: normalize
conference names (strip year, "Days", "Conference"), match by date proximity and title
substring. Skip Office locks beginning `~$`, files with "static" in name, conflict
copies matching `(N).pptx`, and files matching `config.template_skip_patterns`.
Configured `pptx_directory_exclusions` prune a real directory only by
case-insensitive exact component identity after symlink/reparse rejection; they
do not match substrings or authored file names. Preserve the single
`pptx_batch_directory_excluded` receipt and do not scan below it.
Some talks have multiple .pptx files
(one per delivery) — match to the closest date.

After 3+ extractions, populate `slide-design-spec.md`; after 5+, analyze cross-talk
patterns (colors, fonts, footers).

## Owner review

1. For a `review_required` deck, show the path, material candidates from
   `assessment.candidates`, and their agreements and conflicts. Use
   AskUserQuestion with the candidate deliveries and “none of these”.
   If none fit, ask whether another filename applies or this is a
   non-delivery. Confirm its role and the evidence for the decision.
   Leave an undecided deck in review.
2. Create a private temporary plan file.
   Keep the same shell for generation, dry-run, and apply.
   Substitute each vault-derived value (vault root, deck path, filename, and
   evidence) as a shell-quoted argument using `shlex.quote` form.

   ```bash
   decision_plan="$(mktemp "${TMPDIR:-/tmp}/pptx-decision.XXXXXXXX")" &&
     "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/attest-pptx-deck.py" \
       {vault_root} --deck {pptx_path} --talk {filename} --evidence {why} > "$decision_plan"
   ```

   The planner takes the vault root or tracking database, `--deck`, `--evidence`,
   and one of `--talk`, `--no-talk --role`, or `--retire`. Include `--replace`
   exactly when displacing another deck's claim. Exit 0 emits a schema-v2
   mutation plan JSON object with one `record_pptx_attestation` mutation on
   stdout, or usage when invoked with `--help`. Exit 1 prints the refusal reason
   to stderr for invalid decisions, invalid or unreadable tracking data, unreadable
   deck bytes, or retirement that fails the source checks. Exit 2 prints usage and
   the argument error to stderr. The planner reads the tracking database and checks the deck source,
   reading deck bytes for decisions and present competing retirements. It
   writes no files.

   For a non-delivery substitute `--no-talk --role backup` for the talk
   option, using the confirmed role (`backup`, `master`, `static_export`, or
   `copy`). Use `--no-talk --role copy` for an owner-confirmed copy whose
   original has no stored fingerprint. A `pptx_identical_copy_review` finding
   on uncataloged decks names the other paths. Confirm which paths are copies
   before applying a decision and rerunning catalog. A
   `pptx_copy_conflicts_with_owner_delivery` finding requires reviewing the
   earlier delivery decision for a deck whose bytes match a cataloged original.
   If a different deck already claims the delivery, show its row and ask
   for explicit replacement before adding `--replace`.
   If duplicate links create a `pptx_attestation_conflict`, show the named
   decks and confirm which decision to keep. Use `--replace` with that deck
   and the resolved delivery to supersede all competing decisions in one plan.
   Use `--retire` to withdraw an individual competing decision, including
   when its deck is still present and its bytes match the decision.
   Retirement also removes the catalog bindings and all pointers to that deck.
3. Dry-run and apply `"$decision_plan"` through `mutate-tracking-database.py`
   using the dry-run hashes. Run `rm -- "$decision_plan"` when finished or
   abandoning the plan. Regenerate on changed expectations. Rerun
   `catalog-pptx-deck.py` after every copy decision or when a new owner decision
   gives a stored v4 copy a delivery, backup, or other non-copy role. Use catalog
   for these transitions even when the extraction receipt is current, and for
   new decks or refreshes. For other decisions on current rows, rerun
   `sweep-pptx-talk-identity.py --emit-mutations` and review the applicable
   move, proof or sever plan before dry-run and apply. If preflight reports
   changed bytes, review the live deck again. If the deck is missing, use
   `--retire` in place of the talk or no-talk option, with the old
   `--deck` path and `--evidence` explaining the retirement. Dry-run and
   apply the retirement through the same writer while the PPTX source root
   is available and readable.
