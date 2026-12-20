# Style-Explore Schema

`--style-explore` has two artifacts: `candidates.json` (input the agent writes)
and `rendered.json` (output the script writes). One doc owns both.

- **Owner skill**: illustrations (Step 8 — Render the Exploration Grid)
- **Location**: both live in `style-explore/` in the talk working directory

## candidates.json — input

- **Writers**. The catalog owner script emits v3 from selected catalog entries.
  The illustrations skill adds optional poster text fields for the talk.
- **Reader**: `generate-illustrations.py --style-explore`

## Catalog-backed schema (schema_version 3)

The root requires `schema_version: 3`, `slides`, `models`, and `styles`. It
accepts optional `footer`, the talk-wide literal footer text. Each style
preserves the closed catalog-v1 entry and `catalog_source` receipt. It accepts
optional `footer_treatment`, a non-blank string that replaces the default
model-drawn footer styling. Optional `title_cap_height_pct` and
`footer_cap_height_pct` request cap heights as percentages of the frame height.
Use numbers greater than 0 and at most 20.

Poster grids render the outline's `style_anchor.embedded_footer` when set and
fall back to `footer` before bake. Each cell uses its candidate's footer treatment
and cap heights when supplied. The contact sheet labels the preview as
model-drawn. Deck application handles stamping.

The reader accepts v1, v2, and v3 without rewriting input. Use a new v3
projection to add poster text fields to an older grid. Older toolkits refuse v3.

## Legacy schema (schema_version 1)

```json
{
  "schema_version": 1,
  "slides": { "FULL": 7, "IMG+TXT": 12 },
  "models": ["gemini-3-pro-image", "gemini-3.1-flash-image"],
  "styles": [
    {
      "name": "Blueprint Schematic",
      "anchors": {
        "FULL": "Full-bleed style anchor paragraph for this style.",
        "IMG+TXT": "Portrait anchor paragraph for this style."
      }
    }
  ]
}
```

## Fields

- `schema_version` — integer `1` for legacy hand-authored inputs.
- `slides` — maps each format to one representative slide number from the
  outline. The render pulls that slide's scene prompt and substitutes each
  style's anchor for the `[STYLE ANCHOR]` token. A format whose slide has no
  image prompt in the outline is skipped with a warning.
- `models` — the shortlisted model ids (from `model_registry.py --shortlist`),
  best-first. Each is rendered for every style × format. Codenames resolve via
  the registry alias map before dispatch.
- `styles` — candidate styles. Each needs a `name` and an `anchors` map of
  format → anchor text. A style that omits a format is skipped for that format.

## Legacy catalog-backed schema (schema_version 2)

The root has exactly `schema_version: 2`, `slides`, `models`, and `styles`.
Every style is a complete closed catalog-v1 entry plus its versioned
`catalog_source` receipt. The entry retains both anchors, conventions,
composition, text treatment, tags, sample, and provenance; none is dropped
during projection. The entry, receipt, and selection command are owned by
[skills/illustrations/references/style-catalog.md](style-catalog.md).

The generator validates catalog-backed candidates before loading credentials or rendering.
One grid uses one composition; posters use FULL only, require an actual
representative-slide `text_overlay` (never `"none"`), and reject safe zones.
Poster prompts use the candidate's text treatment, not a previously baked
style's lettering. The normal compose-only guard and render-before-bake gate
still apply.

## rendered.json — output

- **Writer**: `generate-illustrations.py --style-explore` (`write_rendered_manifest`)
- **Readers**: `generate-illustrations.py --check-style-explore` and the
  `run_generate` / `run_build` render-before-bake guards; strategy consumers use
  the `--check-style-explore` verdict, not their own manifest parser
- **Purpose**: the machine-readable record of what actually rendered, so the gate
  can confirm a baked model was rendered. `index.md` is the human contact sheet;
  `rendered.json` is the gate's source of truth.

```json
{
  "schema_version": 3,
  "outline": "outline.yaml",
  "outline_dir": "devnexus26-robocoders",
  "rendered_at": "2026-06-08T12:00:00Z",
  "models_rendered_ok": ["gemini-3-pro-image"],
  "cells": [
    {"style": "Blueprint Schematic", "format": "FULL",
     "model": "nano-banana-pro", "model_resolved": "gemini-3-pro-image",
     "status": "OK", "rel_path": "blueprint-schematic/full/gemini-3-pro-image.png",
     "provenance": {
       "lane": {"family": "gemini", "lane": "api", "operation": "generate",
                "requested_model": "gemini-3-pro-image", "served_model": "gemini-3-pro-image",
                "geometry": "requested", "reason_code": "family_api_only",
                "binary": null, "version": null},
       "width": null, "height": null, "sha256": null, "warning_count": 0}},
    {"style": "Blueprint Schematic", "format": "FULL",
     "model": "gpt-image-2.5-flare", "model_resolved": "gpt-image-2.5-flare-2026-09-08",
     "status": "FAIL", "error": "rate limited", "provenance": null}
  ]
}
```

Fields:

- `outline` — outline filename; `outline_dir` — talk-directory name. Together a
  per-talk discriminator.
- `models_rendered_ok` — human-readable summary of successful **served** model
  identities, not a list of bake-eligible requested models.
- `cells` — one entry per rendered cell: `model` / `model_resolved` (codenames
  resolve via the registry alias map), `format`, `style`, `status`, and `rel_path`
  (relative to `style-explore/`) or `error`, plus `provenance`.
- `provenance` — `null` for a failure before selection; otherwise `lane` carries
  the dispatch plan's fields shown above. `width`, `height`, and `sha256` are
  populated from verified native output, or `null` when unavailable. API output
  keeps its existing adapter contract; these fields do not invent an inspection.
  `warning_count` is a non-negative integer counting native non-fatal item
  diagnostics, also announced on stderr; API outcomes use zero.
- Native `lane: cli` uses served model `codex-native-image-model-unpinned`,
  `geometry: native_observed`, and the resolved absolute binary/version. Such a
  cell cannot prove a dated API model, even if `model_resolved` names one.
- V3 adds `lane: openrouter` (opt-in gateway), with the served OpenRouter
  catalog slug (`google/<id>` or `openai/<id>` without a snapshot date) and
  `geometry: aspect_ratio`.

The writer emits v3. The reader accepts historical API-only v1, v2 and v3;
reading any version is read-only. V1 has no native cells, so its historical
model identity remains usable subject to existing live-file checks. V2 and V3
never infer absent provenance, and only V3 cells may use the OpenRouter lane.
The next owner `--style-explore` run replaces its prior grid manifest with v3
from actual new render outcomes; no
reader stamps old images with guessed native metadata. Missing, malformed, or
future versions provide no usable prior state and return an actionable failure.
Other skills must not rewrite this artifact or initiate a paid rerender merely
to migrate it.

The render-before-bake gate's eligibility predicate — which cells count, the
live-file evidence check, path containment, and the per-talk copied/stale
checks — is owned by `generate-illustrations.py` `check_style_explore` (the source
of truth); it is deliberately not restated here. The render overwrites
`rendered.json` each run (idempotent), so it always reflects the latest grid.

The render also writes `style-explore/<style-slug>/<format-slug>/<model>.<ext>`
per cell and `style-explore/index.md`, a contact sheet grouped by style linking
each rendered image.
