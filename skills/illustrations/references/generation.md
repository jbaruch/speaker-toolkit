# Deck Illustration Generation — Detail

Reference for Step 10 (deck illustrations) and Step 12 (apply to deck) in
`SKILL.md`. First read [illustration-rules](illustration-rules.md) and [title-overlay-rules](title-overlay-rules.md) in full.

## Runtime Preflight

Set `host_python` to an absolute Python 3.10+ interpreter path and run the
[shared runtime resolver](../../presentation-creator/references/runtime-and-context.md#resolve-the-runtime):

```bash
"{host_python}" "{speaker_toolkit_root}/skills/shownotes-publisher/scripts/resolve-runtime.py" --read-only --lane outline
```

On exit 0, use `python_path` from the JSON result for every toolkit Python
command in Steps 10–13 and their references. On refusal, follow the shared runtime
resolver's repair instructions before generating.

## Setup

Before generating, ensure:

1. **Lane and credentials** — `--image-lane auto` prefers a compatible
   subscription CLI. Existing pinned-model/exact-size requests use API;
   `--allow-cli-native` explicitly permits OpenAI's unpinned native model and
   observed dimensions. Force HTTP with `--image-lane api`, or require native
   Codex with `--image-lane cli --allow-cli-native`. Gemini and Imagen remain
   API-only. `--image-lane openrouter` is an opt-in gateway for fresh Gemini
   and GPT Image renders and `--style-explore`, never chosen automatically. See [image-provider-lanes.md](image-provider-lanes.md) for the
   capability/authentication boundary and diagnostics.

   API requests dispatch by model-name prefix:
   `gpt-image-*` → OpenAI; `imagen-*` and `gemini-*` / `nano-banana-*` →
   Google. Add whichever keys the run will actually use to
   `{vault}/secrets.json` (preferred):
   ```json
   {
     "gemini": { "api_key": "your-google-key" },
     "openai": { "api_key": "your-openai-key" },
     "openrouter": { "api_key": "your-openrouter-key" }
   }
   ```
   Only vendors that select API need keys. Native-only runs never read
   `secrets.json` or require an API key. Mixed comparison/exploration runs check
   each API vendor on first use; provide those keys before starting to avoid
   a partially rendered grid. A present but failing CLI never retries API.
   Env-var fallbacks: `GEMINI_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`
   (the OpenRouter lane only). Get keys from
   https://aistudio.google.com/app/apikey (Google),
   https://platform.openai.com/api-keys (OpenAI) and
   https://openrouter.ai/settings/keys (OpenRouter).

2. **Model availability** — verify the baked model is accessible with your key.
   The script reads it from `outline.yaml`'s `style_anchor.model` field.
   Imagen models have no edit endpoint — `--edit`, `--build`, and `--fix`
   require a Gemini or OpenAI model.

3. **Python 3.10+** — install the project's declared dependencies from
   `pyproject.toml`. API-only plain generation uses the standard library;
   masked edits need Pillow. The native lane also uses the co-shipped process
   supervisor and its declared psutil dependency.

## Slide Selection Modes

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" outline.yaml remaining
```

`remaining` skips slides whose images already exist; `all` regenerates every
slide; specific slides can be passed as `2 5 9` or a range `2-10`.

Gemini renders and edits, including build steps, request the slide format's
aspect ratio. Full slides use 16:9 and portrait `IMG+TXT` images use 2:3.
Nano Banana 3 and Gemini 3 Pro Image request 2K by default. Use that default
and pass `--image-size 4K` only when the speaker asks. The flag accepts
`1K`, `2K`, or `4K` and overrides the model's registered default. Other models
send Gemini no size unless the flag is given. API size rejections surface as
render errors.

Build edits reuse the base image's saved Gemini aspect ratio and size. For
older or imported images without matching request metadata, use the same
outline format and `--image-size` setting used for the base. Masked build edits
are composited at the source frame's dimensions.

## Model & Style Selection

Phase 2 strategy uses `--style-explore` (renders candidate styles × the
priority-driven model shortlist × formats into a structured `style-explore/`
grid) — see [strategy.md](strategy.md) Sub-steps 3 and 5.

`--compare` remains a quick single-slide model spot-check: it renders one
slide's prompt across the cached `COMPARE_MODELS` roster.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" outline.yaml --compare 2
```

Output lands in `illustrations/model-comparison/`. The roster, vendor aliases,
and per-model attributes live in `skills/illustrations/scripts/model_registry.py`.

## Per-Slide Illustration Brief

- Let the title and one to three dominant elements carry the argument at first
  glance. Reward a second look with small text or visual detail in the style's
  idiom.
- Put humour on the things carrying the argument, never on decorative extras
  unrelated to it. Use their natural text carriers. In styles without text
  carriers, use humour visually or not at all.
- Write the requested text verbatim in the slide brief. Declare scene labels
  as `labels` entries with `object` and `text` in `outline.yaml`. End
  `image_prompt` with a tone cue in the deck's register, such as “Warm, wry.”
  Never explain a joke, label it as a joke, or cap the humour with instructions
  like “no other jokes.”
- Welcome unrequested detail that fits the style. Flag it only if it competes
  with the title or contradicts the slide. To permit additional small text,
  set a positive integer `label_licence`. It applies only to existing things
  in that scene, outside the title.

## Deck Style References

Put approved hero slide paths in `style_anchor.style_references` (outline
schema 4). These images guide style, paper, recurring characters, and the
model-drawn footer. Keep per-slide briefs short. Paths follow the same directory,
file, and API lane rules as likeness references below. Generation and comparison
attach the hero images after any likeness photos and label the two groups in
the prompt. Build, edit, and fix already have the rendered frame as input.
The exploration grid renders its candidate styles without deck references.

## Likeness References

A slide that depicts a real person, such as the speaker's bio plate, can name
real photos of that person in `outline.yaml`:

```yaml
- n: 2
  format: FULL
  text_overlay: "none"
  image_prompt: |
    [STYLE ANCHOR]. A field-guide engraving of the speaker in his signature hat.
  reference_images:
    - photos/speaker.jpg        # relative to the talk directory, inside it
    - /Users/me/photos/side.png # or absolute
```

Field contract (owned by presentation-creator's `outline_schema.py`): outline
schema 3, up to four entries, each a `.jpg` / `.jpeg` / `.png` / `.webp` file
that decodes as that format, on a slide with an `image_prompt`. Every outline
load validates the files and names the fix for a missing, escaping, undecodable
or misnamed photo.

| Command | Reference photos |
|---------|------------------|
| `all` / `remaining` / `N` / `-v N` | Sent as image inputs |
| `--compare N` | Sent to every compared model |
| `--style-explore` | Not sent; a stderr warning names the slide |
| `--edit` / `--fix` / `--build` | Not sent; they edit the rendered image, which already carries the likeness |

Re-render one slide as a new version, leaving the current image in place:

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/generate-illustrations.py" outline.yaml -v 2
```

Providers and lanes:

- OpenAI `gpt-image-*`: the photos go to `/images/edits` (`image` for one,
  repeated `image[]` for several) with the slide's prompt and size.
- Gemini / Nano Banana: the photos go to `generateContent` as inline image
  parts ahead of the prompt.
- Imagen: refused; it has no image input. Bake a Gemini or OpenAI model.
- API lane only. `--image-lane auto` stays on API and reports
  `cli_likeness_reference_unverified`; `--image-lane cli` refuses with that
  reason. The Codex adapter can only edit its one reference.

The prompt gains a `LIKENESS REFERENCE` note after the safe-zone or poster
directives: the photos guide facial likeness only, the scene decides pose,
clothing and props, everything renders in the slide's style anchor medium, and
the photo is never pasted in. It is graphic-composition framing per
[thumbnail-generation-rules](thumbnail-generation-rules.md) §6. Poster-theatrical slides keep their embedded
title and footer directives. Put the hat, glasses and other signature items in
the `image_prompt` too; the photo alone does not decide clothing.

## Post-Render Text Check

Run this review after generating deck illustrations and before applying them.
It requires macOS and Swift.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/check-illustration-text.py" outline.yaml
```

The default inputs are the base illustrations next to the outline. To review
specific images or versioned fixes, pass their paths after `outline.yaml` and
recheck the chosen base images before applying them. For a corner marking,
declare its text as a label or in the footer. The checker covers the illustration
layer. Review title overlays and intermediate build frames visually.

Stdout is a JSON array with `slide`, `image`, `misses`, `extras`, and
`licensed` per reviewed image. `misses` lists declarations with missing words.
`extras` and `licensed` show undeclared words grouped by OCR line, with the
text licence applied to those groups. Compare the report with the image and
the author's intent before choosing a correction. OCR can miss or misread
stylized text and cannot verify placement or size. If a footer is stamped during
deck application, the checker uses a temporary preview and leaves the
illustration intact.

- Exit `0` means the check completed without text differences.
- Exit `1` means at least one image has a miss or extra.
- Exit `2` means the check could not complete. Read stderr and any per-image
  `error` fields. If the host lacks Apple Vision or Swift, report that OCR was
  unavailable and inspect the illustrations with the author.

See [Illustration OCR Validation Authority](illustration-ocr-validation-authority.md)
for the macOS validation procedure.

## Edit / Fix / Versioned Generation

| Command | When to use | Output |
|---------|-------------|--------|
| `--edit N "<prompt>"` | Removing content from an existing image | `slide-NN-vM.ext` |
| `--fix N "<prompt>"` | Iterating on a near-perfect image (90%+ correct) | `slide-NN-vM.ext` (next version) |
| `-v 2 5 9` | Generate without overwriting the base image | `slide-NN-vM.ext` |

`--edit` and `--fix` start from the promoted base image `slide-NN.ext`, the
same one `--build` uses, even when newer `-vM` experiments exist; the script
names those on stderr. To work on an experiment instead, pass
`--from PATH` (for example `--from illustrations/slide-05-v2.jpg`).

`--edit` and `--fix` auto-append the safety suffixes (`DO NOT add any new
elements`, `Let background continue naturally`). The explicit preservation
list (`Keep the X. Keep the Y.`) must always be added manually — the script
cannot know what to preserve.

## Slide Format Vocabulary

Each slide's `format` field defines its format code. The
`apply-illustrations-to-deck.py` script maps each code to a layout +
positioning:

| Outline Format | Layout | Image Handling |
|----------------|--------|----------------|
| `FULL` | BLANK | Full-bleed image at 16:9 slide dimensions (`left=0, top=0, width=13.333", height=7.5"`); title repositioned into the declared Safe zone |
| `FULL` + text overlay | BLANK | Full-bleed image + text overlay |
| `IMG+TXT` | TITLE only (no body) | Image ~60% of slide on the left, title + body on the right. Exact geometry is owned by the `IMGTXT_*` constants in `skills/illustrations/scripts/apply-illustrations-to-deck.py` (image `left=0.3", top=0.8", width=8.0", height=5.9"`; text column `left=8.5", width≈4.5"`) — read the constants when debugging layout, not the table |
| `EXCEPTION` | Per content type | No generated image — real asset from `[IMAGE NN]` placeholder; handled by presentation-creator's slide walk, not by this skill |

## File Layout

```
{talk-dir}/illustrations/
├── slide-01.jpg               ← one file per illustrated slide
├── slide-02.png
├── slide-05-v2.jpg            ← versioned iterations (--fix / --edit / -v)
├── builds/                    ← progressive reveal build steps (see builds.md)
│   ├── slide-05-build-00.jpg
│   ├── slide-05-build-01.jpg
│   └── slide-05-build-02.jpg
└── model-comparison/          ← --compare output

{talk-dir}/style-explore/      ← --style-explore output (Phase 2 strategy)
├── candidates.json            ← agent-written input (styles × shortlist × formats)
├── index.md                   ← contact sheet grouping every render by style
└── <style-slug>/<format>/<model>.<ext>
```

The illustrations generator owns the Gemini geometry receipt at
`illustrations/.<base-image-filename>.gemini-geometry.json`. After writing a
generated Gemini base image, it writes a JSON object with integer
`schema_version` set to `1`, the base image's hex `sha256`, and `geometry`
as `[aspect_ratio, image_size]` with a string aspect ratio and a string size
or `null` for the provider default. Later `--build` edits reuse the request
geometry when the receipt version is supported and the image hash matches.
You can safely delete the receipt. With no usable receipt, builds use the
outline format and `--image-size` (or the model default). Unversioned,
unsupported, or malformed receipts emit a warning naming the file.

## Title Safe Zone

The `Safe zone:` line in each FULL slide block tells the script to append a
`TITLE SAFE ZONE` directive to the prompt before generation. Five zones are
supported: `upper_third`, `middle_third`, `lower_third`, `left_half`,
`right_half`. See [skills/illustrations/references/title-placement.md](title-placement.md)
for the outline schema and [title-overlay-rules](title-overlay-rules.md)
for the full policy.

## Apply to Deck

```bash
"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/apply-illustrations-to-deck.py" \
  deck.pptx illustrations/ outline.yaml \
  --out deck-with-titles.pptx \
  --scrim-color 100903 --scrim-alpha 47553   # omit for plain 45% black
```

The script:

1. For each FULL slide (a `Safe zone:` field), records the illustration in a
   backgrounds manifest (`--backgrounds-out`, default `<out_stem>.backgrounds.json`)
   for the PowerPoint background pass below — it does NOT insert a picture shape.
2. Adds a zone-sized scrim rectangle above the (later) background and below the title.
3. Repositions title text boxes into the declared safe zone.
4. For each slide with `format: IMG+TXT`, applies the IMG+TXT layout
   (image ~60% on the left as a picture shape, title placeholder + body on the right).
5. Inserts build sequences (see [skills/illustrations/references/builds.md](builds.md)) for any slide with a
   `builds:` block.

Then set the FULL-slide backgrounds via the real PowerPoint app, so each
illustration becomes the slide BACKGROUND FILL and survives — a python-pptx
round-trip would drop it. The template halftone stays hidden unless you pass
`--layout-graphics show`. This requires a standard deck with at least one slide
with `safe_zone`, a non-empty `image_prompt`, and no builds.

`apply-illustrations-to-deck.py` owns and writes the backgrounds manifest.
Version 1 contains the integer `schema_version: 1`, explicit
`layout_graphics` (`hide` by default or `show`), and a `backgrounds` object
mapping 1-based slide numbers to absolute image paths.
`backgrounds-manifest-to-spec.py` reads version 1 and legacy unversioned
manifests. Legacy manifests with no `layout_graphics` keep the layout graphics
visible. An explicit setting is honored on either version. The reader exits 1
for any other schema version. Regenerate the manifest with
`apply-illustrations-to-deck.py --backgrounds-out` from the reader's toolkit release.

Run this as the FINAL write of the build, AFTER speaker notes are injected:

```bash
# operate on a uniquely-named copy — PowerPoint keys open decks by filename
cp deck-with-titles.pptx deck-bg-src.pptx
bash "{speaker_toolkit_root}/skills/presentation-creator/scripts/apply-backgrounds.sh" \
  deck-bg-src.pptx deck-final.pptx deck-with-titles.backgrounds.json
```

macOS + Microsoft PowerPoint only; see [deck-editing-rules](../../presentation-builder/references/deck-editing-rules.md).

If no scrim color is supplied, run `"{python_path}" "{speaker_toolkit_root}/skills/illustrations/scripts/suggest-scrim-color.py" illustrations/`
first to sample a deck-tuned color. For warm or cool styled decks, the
sampled color reads as "deeper shadow in the same style" instead of a flat
black film.
