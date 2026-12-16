# Illustration Strategy — Detail

The Steps 3-9 collaboration in `SKILL.md`. Produces the `style_anchor` block
written into `outline.yaml`, and guarantees the baked model came from a
rendered grid the speaker saw.

Not every talk needs generated illustrations — demo-heavy, data-heavy, or
screenshot-driven talks may not. When the author wants AI-generated
illustrations, this protocol walks the visual identity collaboratively, in step
order: source the ideas, decide what to optimize for, narrow the models by data,
render styles and models together, pick visually, then bake and verify.

## Step 3: Source Style Ideas (the wizard)

Ask where the visual ideas come from before proposing anything — even when the
speaker has visual history. Present an `AskUserQuestion` **multi-select**
(checkboxes, not radio); the checked sources decide which buckets the 3-4
proposals (Step 7) span. This is the visual-layer instance of the shared
idea-sourcing shape: [../../presentation-creator/references/idea-sourcing-wizard.md](../../presentation-creator/references/idea-sourcing-wizard.md).

The talk's own concepts, metaphors, and narrative are always-on grounding — state
them above the menu, not as a checkbox. The six sources, each mapped to its field
under `speaker-profile.json → visual_style_history`:

1. **Your Usual** — `default_illustration_style` (and `default_image_source`).
2. **Mode / Series Match** — `mode_visual_profiles[]` (match `mode_id` →
   `typical_style`) + `style_departures[]` whose `talks[]` overlap this
   series/mode. Surfaces "your vault shows you use X for this talk type."
3. **New To You** — an aesthetic absent from `default_illustration_style` and
   `style_departures[].style`, filtered for concept fit.
4. **Wild Card (дичь)** — a deliberately provocative aesthetic, NOT filtered for
   fit. Provocation, not prescription.
5. **What's Trending** — `WebSearch` for current illustration / AI-art
   aesthetics. No vault field; this is judgment, the only source that reaches the
   network.
6. **I'll Drive** — speaker-supplied direction + reference examples (paths/URLs
   the speaker provides).

Multi-select → the proposals span the checked sources for variety (e.g. one Your
Usual + one Mode Match + one Wild Card).

**Quick-default fast path.** A menu entry that renders `default_illustration_style`
against one sensible shortlisted model immediately, writes `style-explore/` +
`rendered.json` + `index.md`, and shows the result — deferring deeper refinement.
It is the sanctioned way to go fast: it still renders and shows, never silently
bakes. A poster-theatrical quick default still runs the Step 5 footer
check before it renders. Mechanically it is a one-style, one-model `candidates.json` fed to the same
`--style-explore`, so it flows through the same Step 9 gate — no separate path.

**No-profile / summary-only.** When `visual_style_history` is null or absent,
sources 1-2 have no data — present them as "no history yet" or omit them. Sources
3-6 still work from concept fit + the talk. Quick-default falls back to a
concept-fit default. The grid and gate are unchanged: the wizard degrades, the
enforcement does not.

Never skip this step silently. Never bake a model or style from this menu by
reasoning — every candidate reaches the speaker as a rendered sample.

## Step 4: Establish Optimization Priorities

Ask what the speaker optimizes for. The priorities drive which models reach the
shortlist (Step 6):

- **cost** — cheaper per-image generation
- **speed** — faster turnaround per image
- **quality** — top-tier fidelity
- **build-editability** — the model must support image editing; required for
  progressive-reveal builds and edit/fix iteration

Present with `AskUserQuestion` as a **multi-select** (checkboxes, not radio) — the
speaker can pick several (e.g. `quality,build-editability`). Pass every chosen
priority to `--shortlist` (Step 6).

Auto-flag `build-editability` when any slide carries a `Builds:` block — build
frames are produced by editing the previous frame, so the model must support
editing. A deck with no builds can drop the constraint. With builds, carry only
the edit-stable models from the Step 6 shortlist into the exploration render;
any other editor enters only on the speaker's explicit request.

Per-model attributes and how priorities rank them live in
`skills/illustrations/scripts/model_registry.py` (the `MODEL_REGISTRY` entries and
`shortlist_models`). Don't restate the tiers here.

## Step 5: Define Format Vocabulary & Aspect Ratios

Define the slide format types for this talk:

```
SLIDE FORMAT VOCABULARY
========================
FULL     — full-bleed illustration, 1-2 sentences overlaid
           → Landscape 16:9 (1920×1080)
IMG+TXT  — illustration ~60% of slide, text beside/below
           → Portrait 2:3 (1024×1536)
EXCEPTION — real photo, data table, bio, or primary source
           → No generated illustration; uses [IMAGE NN] placeholder
========================
```

Format names and ratios are talk-specific — the author may rename them or add
formats (e.g., DIAGRAM for technical slides, QUOTE for attributed quotations).

**Composition choice.** Also decide how text meets the image:

- **Standard overlay** (default) — titles and footers are overlaid at apply time;
  generation reserves a `Safe zone:` per slide (sections 1–7 of
  [title-overlay-rules](title-overlay-rules.md)).
- **Poster-theatrical** — every slide is full-bleed and the title is rendered
  INTO the image, stylized and blended in the deck's own visual vocabulary;
  nothing is overlaid except the QR code. No safe zones. Choose this when the
  speaker wants a unified "all art, no chrome" poster look. Capture the deck
  footer string now (handles/hashtags/URL). The footer then takes one of two
  modes: **model-rendered** (Bleed) bakes it into every image, so exact small
  text may be approximated and need a re-roll or `--edit` touch-up;
  **stamped** (Bleed, stamped footer) leaves it out of generation and stamps it
  identically after, per Step 9. Confirm the footer mode with the speaker
  after they see the Step 8 model-drawn preview.

For poster-theatrical composition, check the captured text before any image
generation, including the Step 8 exploration grid. Pass the exact proposed
`style_anchor.embedded_footer` as one argument and the resolved
`speaker-profile.json` path (`-` when no profile is available). Run it with
the configured `python_path`, resolved through the tracking database owner
reader as in [thumbnails.md](thumbnails.md) Pre-Flight item 5; never fall back
to a PATH interpreter.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/presentation-creator/scripts/guardrail-check.py" \
  --embedded-footer "<captured footer text>" "<speaker-profile.json>"
```

The check writes no files. Exit 0 reports JSON `status` and `detail`. Surface
a `WARN` when no requirements are configured. Exit 1 lists missing required
elements on stderr. Stop, correct the footer with the speaker, and rerun the
check until it exits 0. A different footer convention belongs in the profile:
hand it to `Skill(skill: "vault-profile")`, then rerun the check against the
regenerated profile. Exit 2 indicates invalid inputs. Correct them and rerun before rendering.

## Step 6: Narrow the Model Shortlist

Filter the roster by the Step 4 priorities before rendering anything. This stages
the cost — data-driven narrowing first, pixels later:

```bash
python3 "{speaker_toolkit_root}/skills/illustrations/scripts/model_registry.py" --shortlist <priorities>
```

Pass the priorities comma-separated (e.g. `quality,build-editability`). The script
returns the ranked candidate models as JSON, best first. Carry the top 1-3 into
the exploration render. The ranking and filter logic are in
`skills/illustrations/scripts/model_registry.py`: `EDIT_RANKING`,
`PRIORITY_RANKINGS`, and the `edit` attribute comment at the top of the file.
Read the JSON, don't reimplement them.

The roster is a seed cache, not an allowlist. When the speaker wants a model not
in it — or Step 2 surfaced a new flagship — WebSearch its cost, speed, quality,
and edit support, then rank it alongside the cached set without editing the table:

```bash
python3 "{speaker_toolkit_root}/skills/illustrations/scripts/model_registry.py" \
  --shortlist <priorities> --add '[{"id":"...","family":"...","cost":"...","speed":"...","quality":"...","edit":"..."}]'
```

You can also drop the new id straight into `candidates.json` to render it — the
exploration picks visually, so a ranking isn't required. Any id from a supported
vendor family (`gemini-*`, `imagen-*`, `gpt-image-*`) renders with no code change;
only a new vendor family needs a `_call_<vendor>` adapter. Persistent additions
belong in the registry via the Step 2 refresh; per-talk injections don't touch the
table.

## Step 7: Propose Styles Across the Checked Sources

Read the public/personal merged catalog through the owner command in
[skills/illustrations/references/style-catalog.md](style-catalog.md). Choose
reusable entries by slug across the selected idea sources. Catalog membership
does not establish concept fit, personal history, or rendered approval. A novel
style can be added to the personal layer through the owner preview/apply flow.

Present 3-4 style options spanning the Step 3 sources, each informed by **three
inputs**:

1. **The talk's own concepts, metaphors, and narrative** — the style should
   reinforce the thesis, not be decorative wallpaper.
2. **The vault's visual history** — `speaker-profile.json → visual_style_history`:
   `default_illustration_style`, `style_departures[]`, `mode_visual_profiles[]`,
   `confirmed_visual_intents[]`. Also the Slide Design & Visual Rhetoric section
   of `rhetoric-style-summary.md`, `slide-design-spec.md`, and `design_rules`.
3. **Historical precedent for this mode/context** — `mode_visual_profiles` for the
   matching mode ID. If the vault shows the speaker uses a particular aesthetic
   for this talk type, surface that. If this talk's mode/context has no precedent
   in `style_departures`, say so.

Each option includes: a name, **why it fits this talk's concepts**, **how it
relates to the speaker's visual history** (continuation vs. departure), and a
**sample prompt excerpt** showing a specific slide from THIS talk in the style.

```
ILLUSTRATION STYLE OPTIONS for "{talk title}"
=========================================================

A. [STYLE NAME]  (source: your usual | mode match | new | wild | trending | yours)
   CONCEPT FIT: [Why this style reinforces the talk's thesis,
   metaphors, and narrative arc — not just what it looks like]

   VAULT CONTEXT: [Continuation of default, intentional departure,
   or precedent from similar talk types]

   Sample prompt (Slide N — [slide title]):
   "[Complete prompt showing this specific slide rendered
   in the proposed style]"

B. [STYLE NAME]
   ...

RECOMMENDATION: [Which option and why — grounded in concept
fit and vault context, not just aesthetic preference]
=========================================================
```

These are candidates for the render, not a commitment — the speaker doesn't
commit from prose.

## Step 8: Render the Exploration Grid

Models produce meaningfully different aesthetics from the same prompt, and so do
styles. The decision is visual — made from rendered output, not prose — and style
and model are picked together.

1. **Build `style-explore/candidates.json`** through the catalog owner's selection
   command for catalog styles. Legacy hand-authored v1 inputs remain readable.
   Include the shortlisted models, the
   candidate styles with their per-format anchor paragraphs, and one
   representative slide per format (central to the deck's concept, not the title
   slide, not an edge case; each slide must already have a complete `[STYLE
   ANCHOR]. <scene description>` Image prompt). For poster grids, set the
   checked text from Step 5 as `footer` and each candidate's `footer_treatment` to suit its
   palette, such as deep navy ink on cream paper. The render prefers an existing
   `style_anchor.embedded_footer` in the outline over `footer`. When the outline
   already has a `style_anchor` (an adapted or revised outline may carry a stale
   footer), set that field to the checked text; never remove it, since a stamped
   footer's `footer_style` requires it. Without an anchor, leave it absent and
   rely on `footer`. See
   [style-explore-candidates-schema.md](style-explore-candidates-schema.md).
2. **Render the grid:**
   ```bash
   python3 "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" \
     <outline> --style-explore style-explore/candidates.json
   ```
   Output lands in `style-explore/<style-slug>/<format>/<model>.<ext>` with a
   `style-explore/index.md` contact sheet and a `style-explore/rendered.json`
   manifest recording which models actually rendered OK (the gate's source of
   truth).
3. **Present the grid.** Walk the speaker through `index.md`. Lead with a brief
   read of each cell — what each style+model emphasized — but the visual decision
   is the speaker's, not the agent's.

If the speaker dislikes every cell, iterate — swap a representative slide, revise
an anchor paragraph, or re-run `--shortlist` with different priorities to widen
the model set — then re-render.

## Step 9: Bake the Anchor, Then Verify

Bake the choice into `outline.yaml`'s `style_anchor`: the chosen model goes in
`style_anchor.model`; the chosen style's anchor paragraphs become `style_anchor.full`
and `style_anchor.imgtxt`; the visual continuity devices go in
`style_anchor.conventions`. Bake model-specific prompt conventions (negative
prompts, aspect-ratio tokens, reserved keywords) into the anchor at the same time.

When the composition is poster-theatrical, also set
`style_anchor.composition: poster-theatrical`,
`style_anchor.embedded_footer: <checked footer text from Step 5>`, and
`style_anchor.text_treatment: <how the baked title renders>` (e.g. "glowing
hand-script neon on an in-scene surface"). Copy the chosen candidate's
`footer_treatment` and any cap heights into `style_anchor`. Generation embeds the
title and any model-rendered footer in each image without safe zones. Apply
and deck-build use the images as backgrounds and add only the QR code as a
shape. Standard-overlay decks omit these fields.

The anchor owns everything that must stay consistent: the per-format style, the
`text_treatment`, and the full `embedded_footer`. The per-slide `image_prompt`
carries only the scene; `text_overlay` carries only that slide's literal title
string — never the text styling. `text_overlay: "none"` bakes no title (a
title-free plate such as a speaker bio) while the footer is still applied,
model-rendered or stamped; an absent `text_overlay` bakes the slide's `title`.
Putting the treatment in the anchor is what keeps every baked title consistent
across the deck. `footer_treatment` replaces the default model-rendered footer
styling. A stamped footer uses `footer_style`. If the footer text changes after Step 5,
repeat its check before the next render.

An image model rendering the same literal footer still varies its font, size,
spacing and baseline from slide to slide. To take the footer out of its hands
(the confirmed "Bleed, stamped footer" choice), also set `style_anchor.footer_style` (fields and defaults:
`skills/presentation-creator/scripts/outline_schema.py` `FooterStyle`; `{}`
takes them all). Generation then reserves a quiet strip at the bottom and
renders no footer, and `{speaker_toolkit_root}/skills/illustrations/scripts/apply-illustrations-to-deck.py`
stamps `embedded_footer` onto a PNG copy of every poster slide in
`illustrations/footer-stamped/` with that font and geometry, verifying each
stamp; `{speaker_toolkit_root}/skills/illustrations/scripts/build-expansion-manifest.py` does the same
for those slides' build frames in `illustrations/builds/footer-stamped/`.
Glyphs are drawn without antialiasing, so the footer's glyph geometry is
identical across the deck whatever the scene, and regenerating a slide cannot
change it. With a fixed `color` every footer pixel is identical; with
`color: auto` each slide and build frame gets the higher-contrast ink of the
pair. The generated images stay footer-free for edits and builds. A strip too close to
the footer colour to read it, or a geometry that would push glyphs off the
frame, is refused with the fix (`{speaker_toolkit_root}/skills/illustrations/scripts/footer_stamp.py`,
module docstring). Point `font_path` at a TrueType/OpenType file
that matches the deck; without one the renderer's bundled sans-serif is used.
Without `footer_style`, the model renders the footer from one canonical
deck-wide block appended verbatim to every slide.

The anchor, including `conventions`, is injected into **every** slide, so it must be
**STYLE ONLY** — medium, palette, rendering, lettering, recurring-character
conventions. Keep per-slide scene content and page-furniture (parts
inventories, step strips, numbered stations, exploded diagrams, callouts) out
of it and in the slide's own `image_prompt`; otherwise the whole deck's
furniture renders on every slide. This is acute for document-style aesthetics
(instruction booklet, blueprint, newspaper) where furniture masquerades as a
style convention. See *Style-Anchor Discipline* in [illustration-rules](illustration-rules.md).

Then run the render-before-bake gate and report its one-line verdict:

```bash
python3 "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" \
  <outline> --check-style-explore
```

It reads the baked `style_anchor.model`, resolves codenames to canonical ids, and confirms
the model appears among `rendered.json`'s OK renders. Exit 0 = the speaker saw
this model; exit non-zero = the baked model was never rendered. On failure, pick a
rendered model from `index.md` and re-verify, or re-render (Step 8). Step 10
generation re-runs the same gate, so a baked-but-unrendered model can't generate.

**Visual continuity devices** — recurring elements that tie the deck together:

- **Sequential numbering** (e.g., "FIG. N") — ties the deck together as one
  document. Imperfect rendering of the numbers is acceptable.
- **Recurring characters/motifs** in consistent style (same uniforms, same
  species, same rendering across all appearances).
- **Checklist / progressive elements** with explicit base-image tracking — a
  shared base image edited to add checkmarks, fill-ins, or stamps. Use image
  editing (not regeneration) to preserve consistency; document which slide is the
  base.
- **Annotation style** (callout labels, footnotes, stamps) — keep labels
  funny/deadpan if that's the tone; the gags in labels ARE the point.

## Gate

The author approves the optimization priorities, format vocabulary, style anchor
paragraphs, and model choice; these become the `style_anchor` block in
`outline.yaml`. The `--check-style-explore` verdict is the machine-checked
precondition — once it passes, Step 10 generation can run.
