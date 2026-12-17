# Phase 3: Content Development — Detail

`outline.yaml` is the source of truth for the talk's content. The schema is
defined in `scripts/outline_schema.py` (pydantic v2 model); validate any draft
with `"{python_path}" "{speaker_toolkit_root}/skills/presentation-creator/scripts/outline_schema.py" outline.yaml`. The derived
artifacts (`narrative.md`, `script.md`, `slides.md`, `rhetorical-review.md`, `labels.md`)
regenerate deterministically — never hand-edit them.

A complete worked example lives at `tests/fixtures/outline-example.yaml`.

New outlines declare root `schema_version: 7`. Each optional field requires its
introducing version or later. V2 adds `style_anchor.footer_style`, v3 adds
`slides[].reference_images`, v4 adds four optional `style_anchor` fields,
v5 adds `slides[].labels` and `slides[].label_licence`, and v6 adds
`footer_style.color: auto` with optional `light_color` and `dark_color` hex
inks. V7 adds slide-level `master.variants` and `builds[].frame` for
[walk-around builds](../../illustrations/references/builds.md#walk-around-builds). Fixed `#RRGGBB` colors still default to `#F2EFE6`. See
[stamped footer settings](../../illustrations/references/title-overlay-rules.md#0-poster-theatrical-composition-opts-out-entirely).

- `footer_treatment` is non-blank free text that replaces the default
  model-drawn footer styling. The exact single-line footer text still comes
  from `embedded_footer`.
- `title_cap_height_pct` and `footer_cap_height_pct` are model-rendered cap
  heights as percentages of frame height. Use numeric values greater than 0
  and at most 20.
- `style_references` lists approved deck reference images. Each path is
  absolute or relative to the outline directory. JPEG, PNG, and WebP files must
  exist and decode. See [the generation contract](../../illustrations/references/generation.md#deck-style-references).

Every outline carries the root stamp: no reader defaults a missing one.
presentation-creator owns the file and migrates an older one before consuming
it: the validation command above, its first read of any outline, restamps an
integer schema version 1 through 6 to 7 in place and reports the migration on
stderr before validation. `--migrate outline.yaml` runs that restamp
alone. An outline written before versioning has the schema 1 shape: add
`schema_version: 1` as its first root key, then validate. Other skills' readers
never run the migration or edit the file: every refusal of the file itself
hands it to presentation-creator. A missing, non-integer or
unsupported root version, and text that is not UTF-8, fail closed with the fix
named. A poster-theatrical
outline illustrates FULL slides only: an `image_prompt` on any other format is
refused.

## Writing the Outline

The outline needs to be:

1. **Structurally complete** — every chapter, every slide, every transition, every interaction cue
2. **Voice-authentic** — `script:` items in the speaker's actual voice (multi-speaker talks attribute every line)
3. **Visually directional** — `visual:` / `text_overlay:` / `image_prompt:` rich enough to build slides from
4. **Flexible** — `cuttable: true` on chapters or slides that drop for short slots

## The `talk:` block

Authored in Phase 1; never re-edited carelessly. Field reference (see
`outline_schema.py:TalkMetadata` for the authoritative list):

| Field | Required | Notes |
|-------|----------|-------|
| `title` | yes | Talk title — appears in extracted artifact headers |
| `slug` | yes | Kebab-case (`venue-year-topic`) — names the deck file and shownotes path |
| `speakers` | yes | List of speaker names; multi-speaker talks force `speaker:` on every script line |
| `duration_min` | yes | Slot length in minutes |
| `audience`, `mode`, `venue` | yes | Short prose |
| `audience_spread` | yes | `heterogeneous` (cover all four registers) or `homogeneous` (match one). Set at intake — see `phase0-intake.md` — Read the Audience Spread and `patterns/prepare/walk-around.md` |
| `dominant_register` | conditional | `A` \| `B` \| `C` \| `D`. Required iff `audience_spread: homogeneous`; rejected otherwise |
| `slide_budget` | yes | Integer; expanded build count is validated against this |
| `pacing_rate` | yes for new outlines | Complete typed narration rate from owner planning output; see `skills/vault-profile/references/speech-rates.md` |
| `pacing_wpm` | legacy only | Ordered positive `[low, high]` integer tuple; an unverified narration assumption retaining internal gaps ≤2 s, never a measurement. Cannot coexist with `pacing_rate` |
| `architecture` | yes | One of: `narrative-arc`, `sparkline`, `fourthought`, `triad`, `talklet`, `expansion-joints`, `lightning-talk`, `takahashi`, `cave-painting`. Filled in Phase 2 — leave a placeholder at Phase 1 |
| `engine` | yes | `pptx` \| `presenterm`. Filled in Phase 2 Decision #2 |
| `deck_theme` | yes | Free-string theme/template pointer. Phase 2 Decision #2 |
| `engine_source` | yes | Provenance of the engine choice. Phase 2 Decision #2 |
| `applied_patterns` | optional | Talk-level patterns (e.g., `bookends`, `mentor`, `anti-sell`) |
| `thesis` | optional | Elaborated paragraph; the slide-ready single sentence lives on the call-to-adventure slide via `big_idea_text` |
| `tldr` | optional | Short distillation of `thesis` (a couple of paragraphs or a bulleted list); `narrative.md` renders it verbatim as the TL;DR and never reprints `thesis` |
| `shownotes_url_base` | optional | e.g., `https://speaking.example.com/` — used by `presentation-publisher` |
| `commercial_intent`, `profanity_register` | optional | Free prose |
| `must_include`, `must_avoid` | optional | Lists of strings |
| `catalog_reference` | optional | Pointer to sessions-catalog entry |
| `delivery_count`, `delivery_date` | optional | First delivery = 1; date in ISO YYYY-MM-DD |

For long-form duration planning, use
`"{python_path}" "{speaker_toolkit_root}/skills/vault-profile/scripts/speech_rates.py"` with `intended_metric: narration`.
Keep a measured profile's complete rate and provenance when copying it into
`talk.pacing_rate`. Use an explicit assumption only when no measured profile
exists; a present invalid profile is an owner error, not a fallback trigger.
The reader supports both v1 equal-sample and v3 family-balanced rates; a retired
v2 rate is refused until it is copied again from the regenerated owner profile. A
present low-confidence profile also requires owner attention, not an assumed default.
Keep the family-balanced mean, conservative-planning rate, historical range and
selected-family mean interval separate. A conservative estimate is not proof that a recording fits.
The full contract and command shapes are in
`skills/vault-profile/references/speech-rates.md`. Recording verification uses
actual complete-recording duration and aligned words, independently of the
planning estimate. Keep timeline, narration, short-phrase, and articulation
values labeled in reports.

## The `chapters:` block

Authored in Phase 2; section-level scaffolding for `narrative.md`. Each chapter:

```yaml
- id: ch1                   # stable kebab id, referenced by slides[].chapter
  title: "Cold Open"
  target_min: 6             # rough time allocation; sum is checked against duration
  accent: red               # optional — visual theme tag (e.g., color code per section)
  cuttable: false           # set true on sections that drop for short slots
  argument_beats:
    - text: "Beat as a paragraph. Slide refs natural in the prose."
      slide_refs: [1, 2]    # validated against slides[].n at load time
      tags: [hook]          # free-form authoring tags
```

`argument_beats[].text` is the *prose argument* of the narrative arc and the
body of the **partial** `narrative.md` (Phases 1–2). Keep it dense and
one-paragraph per beat. Once slides are authored, the **full** `narrative.md`
switches to a one-line-per-slide walk and no longer renders the beats. The beats
are Phase 2 scaffolding, not final-artifact copy. The `slide_refs` field stays a
structured cross-reference: the schema validator rejects any ref that doesn't
match a real slide number in `slides[]`.

## The `slides:` and `interludes:` blocks

Slides are the deck-facing units; interludes are between-slide events
(live demos, terminal switches) anchored by `after_slide:`.

### Slide field reference

```yaml
- n: 17                     # slide number; unique and ascending; n=0 allowed for title cards
  chapter: ch3              # must reference a valid chapter id
  title: "Five Pillars"
  format: FULL              # FULL | IMG+TXT | EXCEPTION | TITLE | DEMO
  format_justification: ""  # required when format == EXCEPTION
  cuttable: false
  visual: "Five classical pillars, with a plaque on the first."
  text_overlay: "Five pillars. Most teams have one."   # what's literally on screen; "none" for image-only
  image_prompt: |           # only when style_anchor is set + format != EXCEPTION
    [STYLE ANCHOR]. Five classical pillars. A brass plaque on the first.
    Dry, understated.
  labels:                  # optional, schema 5: non-blank strings, preserved verbatim
    - { object: "brass plaque on the first pillar", text: "Installed Monday" }
  label_licence: 1          # optional, schema 5: positive integer for additional small text
  reference_images:         # optional, schema 3: likeness photos of a person the scene depicts
    - photos/speaker.jpg    # relative to the talk directory (inside it) or absolute
  builds:                   # progressive reveals; each step expands to one deck slide
    - { step: 0, desc: "Empty frame" }
    - { step: 1, desc: "First pillar reveal" }
  script:                   # screenplay form — see Script section below
    - cue: "SLIDE 17 UP"
    - parenthetical: "(beat)"
    - line: "Five pillars. Most teams have one."        # single-speaker
    - { speaker: "Patrick", line: "..." }               # multi-speaker
  applied_patterns:
    - { id: star-moment, subtype: shocking-statistic }
    - { id: walk-around, registers: [C, D] }   # which questions this claim answers
  callbacks:
    - { kind: plant, id: receipt-motif }
    - { kind: pay,   id: same-model-same-task, variation: "Same model. Same question." }
  progressive_lists:
    - { id: cheat-sheet, item_index: 2 }
  running_gags:
    - { id: mod-7, appearance_index: 3 }
  placeholders: ["AUTHOR-04", "DATA-02"]
  big_idea: true            # exactly ONE slide in the talk has this true
  thesis: preview           # "preview" or "payoff" — preview must come before payoff
```

### Interlude field reference

```yaml
- id: demo-04
  after_slide: 13           # plays between slide 13 and slide 14
  chapter: ch-wrong-tool
  title: "DEMO 04 — The Wrong Tool (RIGHT)"
  cuttable: false
  script: [...]             # same shape as slide.script
  callbacks: [...]
  applied_patterns: [...]
```

Interludes have no `n`, no `visual`, no `image_prompt` — they're production
events. They appear in `script.md` (rehearsal), not in `slides.md` (deck build).

### Slide copy

Write down what the audience should remember about this slide. Try a plain
headline and one that draws on the slide’s example, image, or callback. Pick the
line that makes the takeaway easiest to grasp. Read it beside the preceding and
following headlines. Cut generic labels, internal task wording, and text the
image already conveys. For a visual-only slide, use a useful internal `title` and
keep `text_overlay: "none"`. Put visible copy in the fields the layout renders.

- **Principle.** Use “Frontmatter Matters” for a slide explaining why skill
  frontmatter affects discovery. “Change description first” belongs in the
  procedure or the speaker notes. The pun works here because it names the subject
  and makes the point in two words.
- **Procedure.** “Add a Trigger Phrase to the Description” works when the slide
  actually shows that edit. An imperative earns its place by helping the audience
  perform the step.

### Writing the illustration brief

- Carry the argument at first glance with the title and one to three dominant
  elements. Use smaller text or visual detail to reward a second look.
- Put humour on the subjects that carry the argument, never on decorative
  extras unrelated to it. Use the style's natural text carriers. In styles
  without text carriers, use humour visually or not at all.
- Write requested on-image text verbatim. Put the title in `text_overlay` and
  record each in-scene label with its named object in `labels`. Keep these
  requests local to the slide. For numeric claims in labels, name the source in
  `visual` or `text_overlay`. See [Data Attribution](phase4-guardrails.md#5-data-attribution)
  for what counts as a claim. End `image_prompt` with a tone cue in the
  deck's register, such as “Dry, understated.” Never explain a joke, label it
  as a joke, or cap the humour with instructions like “no other jokes.”
- Welcome incidental detail in the style's idiom. Flag it only if it competes
  with the title or contradicts the slide. Use `label_licence` to permit up to
  that many extra small text elements on existing objects, outside the title.

## The `style_anchor:` block (optional)

Only present when Phase 2 produced an illustration strategy. Talks without
this block use `visual:` + `text_overlay:` only; `image_prompt:` is omitted.

```yaml
style_anchor:
  model: "gemini-3-pro-image"
  full: |
    Full-bleed style anchor paragraph — describes the FULL (1920×1080) format.
  imgtxt: |
    IMG+TXT style anchor paragraph — describes the portrait (1024×1536) format.
  conventions: |
    Visual continuity rules (numbering scheme, recurring motifs, annotation style).
```

The `[STYLE ANCHOR]` token in each slide's `image_prompt` is replaced by the
illustrations pipeline with the format-appropriate anchor text at generation
time. Slides with no illustration (text-only or EXCEPTION) omit `image_prompt`.

`reference_images` lists up to four real photos of a person the slide's scene
depicts, such as the speaker on a bio plate. Fresh generation sends them to the
model as likeness references; the scene and the style anchor still decide what
is drawn and how. Each entry is a path relative to the talk directory, staying
inside it, or an absolute path. The file must exist, carry a `.jpg`, `.jpeg`,
`.png` or `.webp` extension, and decode as that format. The slide must have an
`image_prompt`. For anything else, validation refuses and names the fix.
Generation details: `skills/illustrations/references/generation.md`.

## Script (`script:` items)

A slide's or interlude's `script:` is a flat list of three item shapes; exactly
one of `{cue, parenthetical, line}` is set on each:

| Item shape | Meaning | Speaker attribution |
|------------|---------|---------------------|
| `{ cue: "..." }` | Production direction (slide change, terminal up, build advance) | Never — cues are scene-level |
| `{ parenthetical: "(beat)" }` | Delivery direction (pause, tone, gesture, audience interaction) | Optional in multi-speaker mode; forbidden in single-speaker mode |
| `{ line: "..." }` | Spoken dialogue | Required in multi-speaker; forbidden in single-speaker |
| `{ speaker: "Name", parenthetical: "(to Baruch)" }` | Speaker-attributed stage direction | Common in screenplay form |
| `{ speaker: "Name", line: "..." }` | Multi-speaker dialogue line | The speaker must be in `talk.speakers` |

Consecutive items with the same `speaker:` group as one block in `script.md`.
Floating parentheticals (no speaker) describe the room ("many hands go up");
attributed parentheticals describe a specific speaker's action.

`script.md` shows every cue. Presenter notes (`notes-map.py`) leave out the
`SLIDE N UP` part of a cue, keeping any direction after it, and production-only
cues, which start with `PUBLISHING:`; other cues, such as `PRE-SHOW:` or
`Q&A RESERVE:`, appear as `[CUE]`. Start
any instruction meant for production rather than the presenter with
`PUBLISHING:`.

## Pattern Application — Closed Taxonomy

Patterns are declared via `applied_patterns:` on slides, interludes, or the
talk itself. Pattern IDs come from the closed enum discovered at runtime from
`references/patterns/{prepare,build,deliver}/*.md` — the filesystem is the source of
truth, and `references/patterns/_index.md` mirrors it for human readers. Antipatterns
are never declared in
`outline.yaml` — they surface as detections in `rhetorical-review.md`.

### Opening PUNCH (slide-level)

```yaml
applied_patterns:
  - id: opening-punch
    flavors: [personal, unexpected, challenging]   # ≥1 from: personal, unexpected, novel, challenging, humorous
```

Strong openings stack 2–3 PUNCH flavors. The first ~10% of the deck must
declare `opening-punch` with at least one flavor or the rhetorical-review
flags a missing-hook gap.

### Big Idea + Thesis (slide-level)

```yaml
- n: 17
  big_idea: true                    # exactly one slide in the talk has this
  thesis: preview                   # this slide previews the thesis; a later slide pays it off
  applied_patterns:
    - id: call-to-adventure
      big_idea_text: "Treat context as an engineering artifact."
```

The single-sentence form lives on `big_idea_text:`. The elaborated thesis
lives on `talk.thesis`. Preview must come before payoff.

### Sparkline Structural Elements (when architecture is `sparkline`)

```yaml
# Call to Adventure — turning point 1, 10–25% into the talk
applied_patterns:
  - { id: call-to-adventure, big_idea_text: "..." }

# Call to Action — turning point 2, last 15–25%
applied_patterns:
  - id: call-to-action
    asks:
      doer: "specific immediately-executable ask"
      supplier: "..."
      influencer: "..."
      innovator: "..."

# New Bliss — immediately after Call to Action
applied_patterns:
  - { id: new-bliss }

# S.T.A.R. moments — at peaks in the persuasive middle (≥1 required for sparkline)
applied_patterns:
  - { id: star-moment, subtype: shocking-statistic }
  # subtype values: memorable-dramatization | repeatable-sound-bite | evocative-visual
  #                 | emotive-storytelling | shocking-statistic
```

### Master Story (talks 30+ min)

```yaml
# First telling
- n: 8
  applied_patterns:
    - { id: master-story, story_id: pandy, beat: introduce }

# Subsequent recalls — each beat: recall-1, recall-2, recall-3
- n: 22
  applied_patterns:
    - { id: master-story, story_id: pandy, beat: recall-1 }
```

`introduce` must be the first beat for any `story_id`; recalls are ordered.

### Inoculation Beats (persuasive talks; ≤3 per talk)

```yaml
applied_patterns:
  - id: inoculation
    resistance_vector: politics         # one of: comfort-zone | fear | vulnerabilities
                                        # | misunderstanding | obstacles | politics
```

Reserve for objections that would derail the room. The rhetorical-review
flags >3 inoculations as a defensive-feeling talk.

### Callbacks (slide-level ledger)

```yaml
# Plant a callback
callbacks:
  - { kind: plant, id: receipt-motif }

# Pay it off later
callbacks:
  - { kind: pay, id: receipt-motif, variation: "Revealed in full" }
```

Every plant must have at least one pay; every pay must reference a planted id.
The schema rejects unpaired ledger entries before the rhetorical-review even
runs.

### Progressive Lists & Running Gags

```yaml
# A list that grows across slides
progressive_lists:
  - { id: cheat-sheet, item_index: 1 }   # later slides increment item_index

# A gag that escalates across appearances
running_gags:
  - { id: mod-7, appearance_index: 1 }
```

Indexes must be contiguous starting at 1. Running gags need ≥2 appearances
(otherwise it's a one-shot meme, not a gag).

### Talk-level patterns

`applied_patterns:` on the talk itself for patterns that span the whole talk
(`bookends`, `mentor`, `anti-sell`, `delayed-self-introduction`,
`unifying-visual-theme`, `master-story`, `meme-as-argument`,
`a-la-carte-content`, `greek-chorus`, `live-demo`, etc.). These don't carry
slide-level instance metadata.

## Builds (Progressive Reveals)

When a slide needs progressive-reveal builds:

```yaml
- n: 5
  format: FULL
  visual: "Five pillars, labeled."
  image_prompt: |
    [STYLE ANCHOR]. Five classical pillars, all labeled.
  builds:
    - { step: 0, desc: "Empty frame — title and borders only, no pillars" }
    - { step: 1, desc: "First pillar (Transparency)" }
    - { step: 2, desc: "Add second pillar (Accountability)" }
    - { step: 3, desc: "Add third pillar (Fairness)" }
    - { step: 4, desc: "Add fourth pillar (Safety)" }
    - { step: 5, desc: "All five pillars" }
```

Conventions:

- In an ordinary chain, `step: 0` is the empty frame (title and borders only)
  and the final step matches the full slide image
- In a walk-around build, each step shows its declared station, empty plate,
  or erase result. Use the numbered output for every step, including the
  final one
- `desc` is the additive reveal — what the audience sees at that step. It is
  human-facing (renders in `slides.md`) and is what you author here
- The illustrations skill authors the backwards-chaining `erase` prompts
  with "Keep …" clauses during generation. Ordinary chains require `erase`
  on non-final steps. Walk-around steps with a declared `frame` omit `erase`.
  See
  `skills/illustrations/references/builds.md`
- Each build counts toward `slide_budget` (the validator expands `max(len(builds), 1)`)
- Script cues mid-slide reference the build steps: `cue: "BUILD 01"`. Lines
  before the first cue are spoken over frame 00; each cue moves the lines after
  it onto that frame. Place every cue where its reveal is spoken — the build
  expansion splits the slide's notes at those cues

## Voice Calibration

Choose delivered examples and review spoken lines using the
[editorial pass](editorial-review.md#start-with-the-speaker-and-the-material).
Read verbal signatures from the vault summary (recurring phrases section) and
the profile's `instrument_catalog.verbal_signatures[]`. Place them where they
fit organically in `script:` items — don't force them.

General placement principles:

- **Confirmation tags** — after explaining something, not every sentence
- **Transition fillers** — into the next point, sparingly
- **Bold claim framers** — before provocative statements, max once per talk
- **Dismissal phrases** — when rejecting a concept the audience might believe in
- **Profanity** — only in the speaker's natural rhythm, calibrated to `profanity_register`
- **Self-deprecating humor** — most effective in openings and transitions
- **Bullet symbols** — read default from `design_rules.default_bullet_symbol`

The specific phrases come from the vault, not from this file.

## Opening PUNCH — framework reminder

The first 1–2 minutes of the talk are the highest-stakes real estate. Audiences
grant a roughly two-minute "honeymoon period" before forming a verdict on whether
the talk is worth their attention. The opening section must contain at least one
of five hook flavors, per Reynolds's PUNCH framework:

- **P**ersonal — a relevant story (not a credentials parade)
- **U**nexpected — a counterintuitive fact, surprising statistic, or claim that violates received wisdom
- **N**ovel — fresh data, never-published image, or working demo of something new
- **C**hallenging — a provocative question or assumption-reframing
- **H**umorous — observational humor, a wry aside, or anecdote with a relevant payoff (not a joke)

Strong openings stack 2–3 PUNCH elements. Tag every opening slide that contains
a flavor (see `applied_patterns` example above). If the opening contains none of
the PUNCH flavors — agenda slide, "let me introduce myself," "thanks for having me"
filler — the rhetorical-review will flag it.

See `patterns/prepare/opening-punch.md` for the full pattern.

## Contrast as a Structural Device

Reynolds: "Contrast is about differences, and we are hardwired to notice
differences." When choosing how to frame a chapter or transition, look for the
inherent contrast pair:

- before / after
- past / future
- problem / solution
- received wisdom / actual finding
- naive expectation / messy reality
- competitor approach / your approach
- pessimism / optimism
- decline / growth

Contrast structures naturally produce dramatic tension and make the resolution
feel earned. If a chapter feels flat, ask: *what is the contrast pair here?*
If you can't name one, the chapter is not yet sharpened. (Contrast is rhetorical
guidance, not a tagged pattern — it shapes how you write `argument_beats[].text`.)

## Placeholder Types

Every placeholder requiring author input MUST use a typed tag — never
generic `TODO` or `TBD`. Independent numbering per type (each starts at 01):

| Tag | Use |
|-----|-----|
| `AUTHOR-NN` | Speaker's specific data or story for this point |
| `DEMO-NN` | Description of what to demo |
| `DATA-NN` | Survey stat needed — describe what's needed |
| `SCREENSHOT-NN` | Description of what to capture (no illustration strategy) |
| `IMAGE-NN` | Real photo/screenshot/data viz needed (for EXCEPTION slides) |
| `MEME-NN` | Meme placeholder — see brief format below |

`IMAGE-NN` replaces `SCREENSHOT-NN` in illustration-aware outlines. `SCREENSHOT-NN`
still works for talks without an illustration strategy.

Placeholders go in the slide's `placeholders:` list. For memes, include a
structured brief in the surrounding context (free prose in `visual:` or a
separate notes block):

```
MEME-01
Template: [meme template name]
Search query: "[search terms to find the template image]"
Overlay text: [specific text to apply]
Rhetorical function: [what argument this meme serves]
```
