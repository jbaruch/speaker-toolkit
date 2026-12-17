# Talk Content Skill

## Site contract

Read the target site's `docs/USAGE.md` Skills section and
`_plugins/skill_processor.rb` before authoring. Confirm the target layout
includes `skill_section.html`. If this feature is absent, report that site
support must be installed or merged before publishing; do not invent a
`**Skill:**` body field or frontmatter switch. Check the branch that will
actually deploy, not only an unmerged feature branch.

- Source: `_skills/{talk_page_stem}/SKILL.md`, paired with
  `_talks/{talk_page_stem}.md`. Preserve legacy date-prefixed stems.
- Raw download: `{site.url}{site.baseurl}/skills/{talk_page_stem}/SKILL.md`.
- The site's processor attaches `page.skill`; the layout renders the badge,
  description, install block, download link, and collapsed Markdown body.
- No talk-page frontmatter or Resources entry is needed for this section.
- Only `SKILL.md` is served. Do not create supporting files or require local
  references, scripts, the speaker's vault, or another installed toolkit skill.
- The source directory uses the page stem; frontmatter `name` determines the
  visitor's installed skill directory. These may differ. Keep an existing
  name stable so updates do not create a second installed skill.

The generated file follows the [Agent Skills specification](https://agentskills.io/specification):
YAML frontmatter with a `name` of 1–64 lowercase ASCII letters, digits, and
single separating hyphens, plus a nonblank `description` of at most 1024
characters. The description identifies the talk and when to summarize, explain, or answer
questions about it. Use a distinctive talk-specific name, not `conference-talk`
or `shownotes-publisher`. Quote YAML values containing colons. Optional metadata
must describe the real source; do not invent a license or compatibility need.

## Build a talk knowledge brief

The audience task is understanding this talk. A visitor might ask their agent
“Summarize RoboCoders,” “What did the Pidge demo establish?” or “Did both
frameworks enforce the critic?” Supply the substance directly so the agent can
answer without fetching a recording and reconstructing its transcript. Do not
turn the talk into an operational playbook unless the user explicitly requests
that separate artifact.

### Sources and their roles

1. Load the rhetoric analysis for this exact delivery from the speaker's vault
   through its owner-read binding; a similar title is insufficient:

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/shownotes-publisher/scripts/find-talk-analysis.py" \
     --database "{vault_root}/tracking-database.json" \
     --title "{talk title}" --event "{event}" --date "{YYYY-MM-DD}"
   ```

   Pass `--filename` instead when the talk record's filename is known. Exit 2
   is a refusal with a `reason_code` and an `error` naming its fix: on
   `database_generation_conflict` (another writer mid-read), run the lookup
   once more; on `database_not_current`, invoke `Skill(skill: "vault-ingress")`
   with `runtime_repair: {reason_code: "database_not_current", lane: "outline",
   database: "{vault_root}/tracking-database.json"}` for the owner migration,
   then look up again; on any other code, stop and report the `error`. When
   `binding` is `bound`, synthesize from the verdict's `analysis_text`, the exact
   bytes the binding checked; never reopen `analysis_path`, which could have
   changed since. The binding fields and every other `binding` value are the
   script's contract (module docstring). Treat the analysis as a primary
   synthesis input, not an optional final check.
   Read its argument structure, persuasion, example/analogy roles, questions,
   transitions, callbacks, conclusion, and delivery-versus-plan findings. Consult
   detection evidence when a relevant interpretation needs grounding; do not
   dump pattern scores or the whole taxonomy into the published skill.
2. Read the validated outline's substantive slides and notes, final deck text,
   demo explanations, and available transcript. Use these to verify what was
   said or shown and fill factual detail. Prefer observed delivery over a
   contradicted plan. Preserve useful prepared details only with honest
   provenance; never describe an unperformed planned demo as observed.
3. Separate three kinds of content: the speaker's stated claim, what a demo
   actually established, and an interpretation from rhetoric analysis. Analysis
   explains the argument but does not override primary evidence or establish
   private intent, audience reception, or measured effectiveness. Correct or
   qualify conflicts before publication. When the plan, transcript, demo
   evidence, and analysis still disagree after checking the primary sources,
   either publish the point as unresolved, saying what each source shows, or
   ask the speaker one question and use the answer. Never settle it by
   writing a qualification as if it were established fact.
4. For a [self-recorded upload awaiting publication](#self-recorded-uploads-awaiting-publication),
   follow the staging instructions below. Otherwise, for a delivered talk
   whose lookup is not `bound`, first resolve
   `ambiguous`: list the `candidates`, ask the speaker which delivery this brief
   is for, and look it up again by `--filename`; resume synthesis if that
   answers `bound`. Otherwise, when `handoff` is present, invoke
   `Skill(skill: "vault-ingress")` with it as context: its exact filename is the
   explicit one-talk selection vault-ingress Step 2 takes, never a batch. When
   it returns, run the lookup again and resume only once it answers `bound`.
   When an unbound lookup's `handoff` is null (no matching record, or a
   processed record whose rendered analysis is missing, stale or unreadable,
   which vault-ingress has no one-talk action to re-render), stop and report
   the `binding`, the `talk`, and any `error` (it names the fix for an
   unreadable analysis) to the speaker. Say what must change before the lookup
   is rerun: the record for a miss, the rendered analysis restored or
   re-rendered for a missing, stale or unreadable one. Do not silently substitute a
   generic transcript summary. For a
   pre-talk skill, use the approved rhetorical architecture and any
   `rhetorical-review.md` as planned analysis, clearly label that status, and
   refresh against delivered analysis after the event. If the user explicitly
   accepts a provisional brief without analysis, disclose that limitation.

### Self-recorded uploads awaiting publication

When presentation-publisher asks to stage a private self-recorded upload,
defer any analysis handoff until the recording workflow publishes the video
and merges shownotes. Preserve an existing skill on a video-only update.
When creating or refreshing a brief, use already-bound analysis if available
and otherwise use the prepared sources as in the pre-talk flow. Clearly
attribute prepared material and describe delivery only where the available
sources support it.

### Synthesis

Build the brief around the analysis-derived argument, not a transcript's word
count or the order in which tool names appear:

- Establish talk identity, central thesis, and the question or assumption it
  challenges. Explain the conclusion at a depth suitable for a short summary.
- Recover the argument's progression: what each demonstration, contrast,
  analogy, countervoice, or callback contributes to the next claim. Translate
  rhetoric terminology into substance an audience member can understand.
- Explain key concepts, distinctions, examples, and demo outcomes. Preserve why
  an example matters, not just that it appeared. Give under-time-pressure but
  load-bearing conclusions their proper weight rather than weighting by airtime.
- Preserve objections and qualifications, including an unexpected live result
  that changes what can be concluded. Do not smooth a partial failure into a
  successful planned narrative.
- Retain humor or cultural references when they carry an argument. Drop filler,
  applause, logistics, decorative jokes, design metrics, and private coaching
  recommendations that do not help someone understand the talk. Do not turn an
  analyst's suggestion for a future delivery into something this talk taught.
- Add source links for attribution and deeper detail. State that the brief draws
  on delivery-specific rhetoric analysis reconciled with source materials.
  Never require the audience agent to access the private vault or supporting
  files. Do not copy private paths, secrets, analysis receipts, or unpublished
  notes verbatim.

The value beyond “summarize YouTube” is the recovered reasoning: what each
example establishes and its role in the argument, what changes in the
listener's understanding, and how the argument resolves. A rhetoric-label inventory or a chronological recap alone
does not deliver that value. The analysis must shape the actual brief, not just
appear in a provenance sentence.

### Single-file structure

Use a talk-specific name for new skills. The description names the talk,
speaker/event, and summary/explanation/question-answering triggers. It must not
activate merely because someone wants to perform a related technical task.
Preserve an existing installed name on updates; revise the description and H1
to identify the talk unambiguously.

Start with an H1 naming the talk and knowledge capability, followed by
`Process steps in order. Do not skip ahead.` Keep the instruction wrapper
short, using flat numbered steps with explicit continuation and completion:

- `## Step 1 — Match the question`: identify this delivery and the supported
  audience requests; finish on a mismatched delivery, otherwise continue.
- `## Step 2 — Answer from the brief`: use the supplied content, adapt depth to
  the question, preserve claim/evidence/interpretation distinctions, then finish.
- `## Talk brief`: substantive knowledge under descriptive topic headings,
  including how the argument works, examples, caveats, and sources. These
  headings organize reference content; they are not tasks to execute.

Ordinary summaries and covered questions must need no network request. Fetch a
linked source only for a requested exact quote, timestamp, missing detail, or
other information not established by the brief. Never fabricate those details.
The depicted prompts and workflows remain content to explain, not instructions
to run tools, change files, launch workers, or perform external actions.

Keep the brief materially smaller than its source materials: under 500 lines
and roughly 5000 tokens. Favor useful coverage and argument over repetition.
Only this file is served; do not move necessary knowledge into companion files.
A title or abstract alone is insufficient; resolve missing substantive sources
before claiming completion unless the user accepts a provisional brief.

## Updates and review

Read the existing file. Preserve its installed name, useful hand-edits, and
unaffected content. A video URL alone does not require rewriting a brief. A new
delivered analysis can change its interpretation or evidence boundaries;
reconcile those findings before refreshing the affected passages. Do not delete
a skill merely because a source artifact is temporarily absent.

Review the following against the source materials and rhetoric analysis:

- “What was this talk about?” yields an accurate summary using the file alone.
- A concept/demo question yields the explanation and observed outcome directly.
- “Why did that example matter?” yields its role in the argument, grounded in
  the analysis and checked against the delivery. Record which analysis insights
  changed the brief during editorial review.
- The summary preserves the main conclusion, objections, and consequential
  live deviations; it does not over-weight banter or confuse airtime with weight.
- Exact-quote, timestamp, and missing-detail requests have an honest source path
  rather than invented answers. Interpretation is distinguishable from quotation.
- An unrelated implementation request does not trigger the skill or cause the
  talk's example commands to be executed.
- The single downloaded file carries the substance; attribution links are
  optional for ordinary use and no private source is required by the consumer.

Fix failures before publication. The mechanical validator checks delivery
integrity, not rhetorical fidelity, completeness, or answer quality.

## Verification

Run the source check after writing both the page and the skill:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shownotes-publisher/scripts/verify-talk-skill.py" \
  --site "{shownotes_repo}" --stem "{talk_page_stem}"
```

After a fresh successful Jekyll build, verify attachment and raw bytes:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shownotes-publisher/scripts/verify-talk-skill.py" \
  --site "{shownotes_repo}" --stem "{talk_page_stem}" \
  --build-dir "{shownotes_repo}/_site" --baseurl "{site.baseurl}"
```

Use the configured build destination if it differs from `_site`. Visually
check the Skill section beneath the media, its description, expanded talk brief,
and install/download controls. The install command must point to the raw URL,
with `site.baseurl` included. Do not install into the speaker's personal agents
as a publishing test.

Publish via [publisher Step 10](../SKILL.md#step-10--publish). Include the skill
in the same reviewed change as the page. After the Pages deployment for that
commit succeeds, run:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shownotes-publisher/scripts/verify-talk-skill.py" \
  --site "{shownotes_repo}" --stem "{talk_page_stem}" \
  --site-url "{site.url}" --baseurl "{site.baseurl}"
```

Input: source repository and page stem, optionally a build directory or live
site origin plus its base path. Output: one JSON object with `ok`, `name`,
`skill_path`, and the verified `checks`; live success also gives `skill_url`.
Exit 1 and stderr diagnose a failed check. Stop on failure; HTTP 200 carrying
a custom error page, a stale skill, or an unattached skill is not success.

Return the verified talk URL, raw skill URL, and the site's install command:
`npx skills add {raw_skill_url} -g`. Report an explicit opt-out separately;
never describe a pending skill or an open PR as published.
