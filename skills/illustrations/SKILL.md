---
name: illustrations
description: >
  Create deck illustrations, progressive-reveal image builds, and YouTube
  thumbnails. Establish a shared visual style, generate or edit slide art, and
  apply approved images to a deck. Use for illustration strategy, slide visuals,
  image fixes, build sequences, or standalone thumbnail requests. Talk authoring
  invokes strategy; presentation-builder invokes deck application.
user-invocable: true
---

# Illustrations

This skill is an action router — pick the step that matches the user's intent and execute only that step. Do not run other steps; do not parallelize.

Resolve the absolute path of this loaded `SKILL.md`, then set
`speaker_toolkit_root` to the plugin root two directories above the directory
containing this file. Never derive it from the consumer working directory.
Treat `{speaker_toolkit_root}` as absolute in every toolkit-owned command;
talk, vault, and output paths remain consumer-owned.
In an ACR install this skill's directory is named
`acr__jbaruch__speaker-toolkit__<skill>`; there, read every
`{speaker_toolkit_root}/skills/<name>/` path and every relative link into
another skill's `<name>/` as sibling `acr__jbaruch__speaker-toolkit__<name>/`.

Step 1 inspects the request and the talk-directory state to decide the mode (Strategy / Generation / Thumbnail) and which subsequent step is the entry point. The "Multi-mode chaining" section at the end of Step 1 is the one explicit exception, and only triggers when a single invocation requests multiple modes.

Owns every AI-generated image the toolkit produces: deck illustrations, build
chains, and thumbnails. Reads the vault for visual history, `outline.yaml` for
the style anchor and slide-level prompts, and the `speaker-profile.json`
for `visual_style_history` and `publishing_process.thumbnail` config.

Before each affected step, read the applicable contracts in full.
- [illustration-rules](references/illustration-rules.md) covers edits, build chains and iteration.
- [title-overlay-rules](references/title-overlay-rules.md) covers title placement.
- [thumbnail-generation-rules](references/thumbnail-generation-rules.md) covers thumbnail composition.

## Key Files & References

| File / Reference | Purpose |
|------------------|---------|
| `outline.yaml` | Source of truth — `style_anchor` + per-slide `format` / `image_prompt` / `text_overlay` / `labels` / `label_licence` / `safe_zone` / `reference_images` / `builds` |
| `speaker-profile.json` → `visual_style_history` | Default style, departures, mode profiles, confirmed visual intents |
| `speaker-profile.json` → `publishing_process.thumbnail` | Speaker photo path + aesthetic preference |
| `illustrations/` (alongside outline) | Generated images, builds, model-comparison output |
| `style-explore/` (alongside outline) | Phase 2 exploration grid (style × model × format) + `index.md` + `rendered.json` manifest |
| [skills/illustrations/references/strategy.md](references/strategy.md) | Phase 2 detail — idea-sourcing wizard, optimization priorities, model shortlist, style proposals, exploration render, the render-before-bake gate, continuity devices |
| [skills/illustrations/references/generation.md](references/generation.md) | Deck generation, edit/fix workflow, model comparison |
| [skills/illustrations/references/image-provider-lanes.md](references/image-provider-lanes.md) | Subscription CLI capability, authentication, failure handling, and renewal |
| [skills/illustrations/references/builds.md](references/builds.md) | Backwards-chained build generation |
| [skills/illustrations/references/thumbnails.md](references/thumbnails.md) | Thumbnail composition + slide selection |
| [skills/illustrations/references/style-explore-candidates-schema.md](references/style-explore-candidates-schema.md) | `--style-explore` contract — `candidates.json` input + `rendered.json` output |
| `skills/illustrations/scripts/model_registry.py` | Model roster, aliases, attributes; `--check-freshness` + `--shortlist` |
| [skills/illustrations/references/style-catalog.md](references/style-catalog.md) | Packaged/public + personal style catalog, selection, owner writes, and opt-in contributions |
| `skills/illustrations/scripts/generate-illustrations.py` | Deck illustrations, edits, fixes, builds, model comparison, style exploration |
| `skills/illustrations/scripts/apply-illustrations-to-deck.py` | Insert illustrations + builds into a .pptx |
| `skills/illustrations/scripts/generate-thumbnail.py` | YouTube thumbnail composition |

## Step 1 — Route by Mode

Determine which of three modes applies and execute only the matching steps.
The illustration scripts read outline schema 6 only and never migrate or edit
`outline.yaml`. When a refusal says to hand off, stop: invoke
`Skill(skill: "presentation-creator")` for its outline handoff, then re-run the
refused script. For any other refusal, apply the fix it names.

- **Strategy** — outline has no STYLE ANCHOR yet, or the author wants to revise
  it. Run Step 2 (freshness), then Steps 3-9 (style strategy), then stop unless
  generation was also requested.
- **Generation** — outline has a STYLE ANCHOR and per-slide prompts. Run
  Step 2 (freshness), Step 10 (illustrations), Step 11 (builds, if any slides
  have a `builds:` block), and Step 12 (apply to deck, if a .pptx exists).
- **Thumbnail** — a delivered talk with a video URL, or a
  `thumbnail_scope: source_only` handoff from shownotes-publisher.
  Skip to Step 13.

### Multi-mode chaining

If — and only if — a single invocation requests multiple modes (e.g., "design
the visual style, then generate everything"), run them in order
Strategy → Generation → Thumbnail. Proceed immediately to the first applicable
step; do not pause for confirmation between modes. A single-mode invocation
runs exactly the one matching step's chain and stops.

"Proceed immediately" governs handoff between modes — it never overrides the
within-Strategy human gates (Steps 3, 4, 9). Those stop for the speaker even in a
chained invocation.

## Step 2 — Check Image-Model Freshness

Run the freshness precheck.

```bash
python3 "{speaker_toolkit_root}/skills/illustrations/scripts/model_registry.py" --check-freshness
```

Report `last_reviewed`, `age_days`, and the `stale` verdict from the JSON in
one line before proceeding.

- **`stale: true`**
  - Use `WebSearch` across all vendors for image models released after `last_reviewed`.
  - For each, research repeatable small text (e.g., identical slide footers
    without `footer_style` stamping), style and layout across separate
    generations, reference-image limits, masked or object-level edit stability,
    and native sizes and aspect ratios (16:9).
  - Report vendor claims as unverified pending a real render. Promote edit
    tiers only after a successful chained build.
  - List models without an API or a family adapter in the report only.
  - Propose registry edits. Add supported flagships, drop discontinued models,
    refresh tiers, and bump `REGISTRY_LAST_REVIEWED`. Fold codenames into the
    matching entry's `aliases` (Nano Banana Pro = Gemini 3 Pro Image). The
    speaker approves the edits.
- **`stale: false`** — the roster is current; do not web-search.

For Generation mode entering an existing outline, also confirm the outline's
baked model is still in the roster. Check it against the JSON `models` list
(the alias map resolves codenames). If absent or clearly superseded, surface
that to the speaker — they keep the baked model or re-run the exploration
(Step 3). Never silently swap the model.

`generate-illustrations.py` dispatches by family: `gemini-*` / `nano-banana-*`
(Google `generateContent`), `imagen-*` (Google `:predict`), `gpt-image-*`
(OpenAI). A model from a new vendor family needs a `model_family()` +
`_call_<vendor>` adapter before it can render — surface that as a follow-up
script change.

Both generators default to `--image-lane auto`: prefer a compatible subscription
CLI; preserve pinned models and exact geometry on API. Use `--image-lane api`
to force HTTP. Use `--image-lane cli --allow-cli-native` for OpenAI native,
unpinned output at observed dimensions. Gemini, Imagen, masked edits,
likeness references, and multi-reference thumbnails remain API-only. Report the emitted lane and any
failure; never retry a failing CLI through API without an explicit API choice.
Read [skills/illustrations/references/image-provider-lanes.md](references/image-provider-lanes.md)
before selecting native output. Native previews are not dated-model bake evidence.

Proceed immediately to Step 3 or Step 10 per Step 1's routing.

## Step 3 — Source Style Ideas

Open the strategy collaboration by asking where the visual ideas come from.
Present an `AskUserQuestion` multi-select of idea sources — your usual, mode /
series match, new to you, wild card, what's trending, "I'll drive (here are my
references)" — plus a Quick-default fast path. The 3-4 proposals in Step 7 span
the checked sources. Never skip this step silently; never bake a model or style
from this menu by reasoning — every candidate reaches the speaker as a rendered
sample in Steps 8-9.

Source vocabulary, the Quick-default path, no-profile degradation:
[skills/illustrations/references/strategy.md](references/strategy.md).

Proceed immediately to Step 4.

## Step 4 — Establish Optimization Priorities

Elicit what the speaker optimizes for with an `AskUserQuestion` multi-select
(checkboxes, not radio): cost, speed, quality, build-editability. Auto-add
build-editability when any slide has a `Builds:` block. With builds, carry only
the edit-stable models from the Step 6 shortlist into the exploration render
unless the speaker explicitly asks for another editor. Edit tiers:
[skills/illustrations/references/strategy.md](references/strategy.md) Step 6.
Never skip this step silently — the priorities drive the shortlist in Step 6.

Proceed immediately to Step 5.

## Step 5 — Define Format Vocabulary + Composition

Use `AskUserQuestion` to choose a composition with the speaker:

- **Bleed** — the model embeds titles and footers into the art.
- **Bleed, stamped footer** — the model embeds titles. Deck application stamps
  footers with identical geometry (identical ink too, unless `color: auto`).
- **Overlay** — PowerPoint adds editable text over per-slide safe zones.
  Use FULL / IMG+TXT / EXCEPTION and any talk-specific formats.

Both Bleed options use `poster-theatrical`. Every slide with an `image_prompt`
is FULL with no safe zone. Capture the footer text and confirm the footer mode
with the speaker after showing the Step 8 model-drawn preview.

Detail: [skills/illustrations/references/strategy.md](references/strategy.md).

Proceed immediately to Step 6.

## Step 6 — Narrow the Model Shortlist

Filter the roster to a shortlist by the Step 4 priorities — no render yet:

```bash
python3 "{speaker_toolkit_root}/skills/illustrations/scripts/model_registry.py" --shortlist <priorities>
```

The roster is a seed cache, not an allowlist. To rank a model not in it (a new
flagship from Step 2, or one the speaker names), WebSearch its attributes and
pass `--add '<json>'`, or list its id directly in `candidates.json` — see
strategy.md.

Proceed immediately to Step 7.

## Step 7 — Propose Styles Across the Checked Sources

Read the merged catalog using
[skills/illustrations/references/style-catalog.md](references/style-catalog.md).
Use its reusable entries across the checked sources; personal styles shadow
public styles by slug. Surface unavailable catalog layers before proposing.

Propose 3-4 style options spanning the Step 3 sources, grounded in concept fit +
vault context (the speaker's `visual_style_history`, the Slide Design & Visual
Rhetoric section of `rhetoric-style-summary.md`). These are candidates for the
render, not a commitment — the speaker picks from rendered pixels, not prose.
Option template:
[skills/illustrations/references/strategy.md](references/strategy.md).

Proceed immediately to Step 8.

## Step 8 — Render the Exploration Grid

For catalog styles, generate `style-explore/candidates.json` with the catalog
owner's selection command in
[skills/illustrations/references/style-catalog.md](references/style-catalog.md).
Use the Step 6 shortlist and representative slides. For posters, set `footer`
in `candidates.json` and set candidate `footer_treatment` and cap heights as needed:

```bash
python3 "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" \
  <outline> --style-explore style-explore/candidates.json
```

This writes the grid under `style-explore/`, an `index.md` contact sheet, and a
`rendered.json` manifest of what actually rendered. The grid is the only place a
model becomes eligible to bake. Never skip this step silently. The speaker picks
a style + model from `style-explore/index.md`.

`candidates.json` input + `rendered.json` output contract:
[skills/illustrations/references/style-explore-candidates-schema.md](references/style-explore-candidates-schema.md).

Proceed immediately to Step 9.

## Step 9 — Bake the Anchor, Then Verify

Write the `style_anchor` block — chosen model + per-format anchors + visual
continuity devices (`conventions`) — into `outline.yaml`. For poster-theatrical
composition, also set `style_anchor.composition: poster-theatrical`,
`style_anchor.embedded_footer: <text>`, and `style_anchor.text_treatment: <how
the baked title is rendered>` (e.g. "glowing hand-script neon on an in-scene
surface"). Copy the chosen candidate's `footer_treatment`, `title_cap_height_pct`,
and `footer_cap_height_pct` when set. For a stamped footer, set
`style_anchor.footer_style` (`{}` takes the defaults) per
[the strategy](references/strategy.md).

Lock style, cast, and footer by listing an approved hero slide under
`style_anchor.style_references`. With a hero slide, `footer_treatment` may say
"copy the footer from the reference". Keep per-slide briefs short. Put the scene
in `image_prompt` and the literal title in `text_overlay`. Use
`text_overlay: "none"` for a title-free plate with the footer.

Then run the deterministic precheck and report its verdict in one line; never
skip this step silently:

```bash
python3 "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" \
  <outline> --check-style-explore
```

It confirms the baked model was rendered in the grid (exit 0) or refuses with an
actionable message (exit non-zero). On failure the baked model was never shown —
pick a rendered model from `style-explore/index.md` and re-verify, or re-render
(Step 8). Step 10 generation re-runs the same gate, so a baked-but-unrendered
model cannot generate.

Full protocol — the option template, continuity options, the gate contract:
[skills/illustrations/references/strategy.md](references/strategy.md).

For a newly discovered reusable style, follow the separate opt-in contribution
offer in [skills/illustrations/references/style-catalog.md](references/style-catalog.md).
Proceed immediately to Step 10 if generation was also requested; otherwise finish here.

## Step 10 — Generate Deck Illustrations

Before generating, resolve `python_path` in the
[runtime preflight](references/generation.md#runtime-preflight).

Batch-generate every missing slide illustration from the outline:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" \
  outline.yaml remaining
```

Use the 2K default for Nano Banana 3 and Gemini 3 Pro Image. Pass
`--image-size 4K` only when the speaker asks. For references, sizes, and
versioned renders, see [generation.md](references/generation.md).

Run the [post-render text check](references/generation.md#post-render-text-check)
before reviewing the illustrations with the author. Bring reported differences
and any OCR failure to that review. For targeted corrections use `--fix` (preserves the
near-good output); for additions use full regeneration; for removals use
`--edit`. The edit-vs-regenerate asymmetry rule ([illustration-rules](references/illustration-rules.md) §1)
governs which to pick. Save iteration versions (`v2`, `v3`) instead of
overwriting — see [illustration-rules](references/illustration-rules.md) Iteration Hygiene.

Operational detail (compare modes, prompt patterns, retry ladder):
[skills/illustrations/references/generation.md](references/generation.md).

Proceed immediately to Step 11.

## Step 11 — Generate Builds

If any slides in the outline have a `builds:` block, generate the
backwards-chained build images. Each step's input is the previous step's
output — never regenerate independently from prompts. The edit prompt for each
step comes from `builds[].erase` (the additive `builds[].desc` is the
human-facing reveal); `--build` skips any non-final step whose `erase` prompt
lacks a "Keep ..." clause.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" \
  outline.yaml --build all
```

Output: `illustrations/builds/slide-NN-build-MM.<ext>` where `<ext>` is
the MIME-derived extension for each step (`.jpg` / `.png` / `.webp`
depending on the model and source image). Build-00 is the empty frame;
build-N is the full image. Detail and the per-step contract:
[skills/illustrations/references/builds.md](references/builds.md).

If no slides specify builds, proceed silently to Step 12.

## Step 12 — Apply Illustrations to Deck

Insert generated illustrations and build sequences into the .pptx. Build
slides replace their parent slide rather than duplicating after it; each build
frame carries the notes spoken over it, split at its `[BUILD NN]` cues
([builds.md](references/builds.md)).

The script contract is `DECK ILLUSTRATIONS_DIR OUTLINE_YAML` (positional, in
that order), with optional `--out`, `--image-ext`, `--scrim-color`,
`--scrim-alpha` and `--layout-graphics hide|show`. It writes a new
`<stem>-with-titles.pptx` next to the input deck unless `--out` is given.
Layout graphics (the template's texture overlay, slide number, footer and
date) are hidden by default. `show` records the setting in the backgrounds
manifest and requires at least one slide with `safe_zone`, a non-empty
`image_prompt`, and no builds. Otherwise the script exits 1.
Poster-theatrical decks always hide layout graphics and reject `show` with exit 1.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/apply-illustrations-to-deck.py" \
  deck.pptx illustrations/ outline.yaml
```

Stdout is one JSON summary: `deck`, `updated`, `eligible`, per-slide
`results`, and `backgrounds_manifest`, keyed by post-ExpandBuilds slide number;
progress goes to stderr. A non-zero exit
is a refusal whose fix is on stderr. An eligible slide with no image, or past
the deck's end, refuses before any deck is written: generate the missing images
or fix the outline, then re-run.

If no .pptx exists yet, finish here. `Skill(skill: "presentation-builder")`
resumes this skill at Step 12 once the deck is built.

## Step 13 — Generate Thumbnail

First read [the thumbnail workflow](references/thumbnails.md) for its scope and
runtime preflight. Surface 3–5 candidate slides ranked by visual impact, let the
speaker pick, then compose:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/generate-thumbnail.py" \
  --slide-image illustrations/slide-NN.png \
  --speaker-photo "$SPEAKER_PHOTO" \
  --title "HOOK TITLE" \
  --aesthetic <photo|comic_book>
```

Aesthetic precedence ([thumbnail-generation-rules](references/thumbnail-generation-rules.md) §7): explicit speaker
preference → `default_illustration_style` → confirmed intents → `photo`.
For illustrated decks, also pass `--portrait-style "<anchor>"` so the
portrait is pre-stylized to match the deck.

Iteration is conversational — change one thing at a time (style variant,
expression, colors, title text, slide). Detail:
[skills/illustrations/references/thumbnails.md](references/thumbnails.md).

Finish here.
