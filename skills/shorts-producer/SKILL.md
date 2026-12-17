---
name: shorts-producer
description: >
  Turn a processed vault talk into vertical shorts. When video-policy's
  talk-shorts skill is installed, this skill yields: it only reads the talk's
  vault record and hands off to talk-shorts, which renders in Camtasia.
  Otherwise it picks the most shareable takes from the vault analysis and
  renders each with ffmpeg as a 1080x1920 video with the hook headline, the
  deck slide timed to the talk, a face-tracked crop of the speaker, a
  shownotes QR code, and live captions that highlight each word as it is
  spoken. Use when the user asks for shorts, reels, TikToks, vertical clips,
  social clips or viral moments from a talk, or wants captions fixed on one.
user_invocable: true
---

# Shorts Producer

Process steps in order. Do not skip ahead.

When the `talk-shorts` skill is available, it owns shorts: run only Steps 1–4
and never the ffmpeg steps that follow. talk-shorts' instructions take
precedence over this skill's for the rest of the request.

Resolve the absolute path of this loaded `SKILL.md`, then set
`speaker_toolkit_root` to the plugin root two directories above the directory
containing this file. Never derive it from the consumer working directory.
Treat `{speaker_toolkit_root}` as absolute in every toolkit-owned command;
vault, recording, and output paths remain consumer-owned.
In an ACR install this skill's directory is named
`acr__jbaruch__speaker-toolkit__<skill>`; there, read every
`{speaker_toolkit_root}/skills/<name>/` path and every relative link into
another skill's `<name>/` as sibling `acr__jbaruch__speaker-toolkit__<name>/`.

This skill runs on macOS. Step 4 uses ffprobe and converts recordings with
ffmpeg when needed. The ffmpeg rendering steps need ffmpeg, pdftoppm, swift
(Apple Vision) and the vault venv's mlx-whisper. Every script prints
diagnostics on stderr, exits 2 on a usage error, and on a refusal prints
`{"ok": false, "error"}` and exits 1; the error says what to change.

## Step 1 — Resolve the interpreter

Set `host_python` to the absolute path of a Python 3.10+ interpreter and
run the shared runtime resolver.

```bash
"{host_python}" "{speaker_toolkit_root}/skills/shownotes-publisher/scripts/resolve-runtime.py" --database "<vault_root>/tracking-database.json" --read-only --lane source-video --include-database
```

On success, take `database` as `database_path`, along with `vault_root` and
`python_path` from the JSON. Use `python_path` for toolkit commands below.

On `host_interpreter_unsupported`, select a supported `host_python` and retry.
On `database_generation_conflict` or `database_mismatch`, retry once after
vault sync settles. For other refusals, read the
[repair contract](../vault-ingress/references/runtime-repair.md) and invoke
`Skill(skill: "vault-ingress")` with repair-only
`runtime_repair: {reason_code, lane, database}`, using the refusal's
`reason_code` and `database` and the lane passed to the resolver. Rerun after
repair. If the retry refuses, report its error and finish.

## Step 2 — Read the talk

Find the talk the user named in the resolver's `tracking_database.talks[]`.
It must have `status` `processed`; otherwise finish here and tell the user to process it with
`Skill(skill: "vault-ingress")` first. Note `filename`, `title`, `conference`,
`video_url`, `shownotes_url`, `slides_local_path`, `pattern_observations`,
`humor_postmortem` and `verbatim_examples`, the matching `qr_codes[]` entry
(`talk_slug`, `short_url`), and the speaker profile's `speaker.name`,
`speaker.handle`, `speaker.website` and `speaker.bio_short`
from `<vault_root>/speaker-profile.json`. Proceed immediately to Step 3.

## Step 3 — Choose the renderer

If the `talk-shorts` skill is available in this session, proceed immediately
to Step 4. Otherwise ask the user whether they have a licensed Camtasia for
Mac. If they do, tell them to install video-policy and agentic-camtasia, which
render shorts in Camtasia from a brand template, and to run this skill again,
then finish here.

First make sure the project's `agents.yaml` lists the host running this skill
(`claude-code`, `codex`, `cursor`, `antigravity` or `grok`):

- No `agents.yaml`: `acr init --agent <host> --non-interactive`.
- `agents` lacks the host: rerun `acr init` with one `--agent` per listed
  agent plus `--agent <host>`, and `--freshness <its current freshness>`.
- Never pass `--agent` or `--freshness` to `acr install`. Both rewrite the
  project's `agents.yaml`.

Then install for the project's own agents:

```bash
acr install github:jbaruch/video-policy --non-interactive
acr install github:jbaruch/agentic-camtasia --non-interactive
acr realize
```

If they do not, proceed immediately to Step 5.

## Step 4 — Hand off to talk-shorts

Pick the shorts folder: a new, empty `shorts/` folder inside the talk's own
working folder (the folder that holds its deck build) when that folder is
local. When it sits in a cloud-synced folder, or the record does not make it
clear, ask the user for a local folder instead.

If neither a local recording nor `video_url` is available, ask the user for
the recording and finish here. Use the local recording if available. Create
`<work_dir>` at the absolute path obtained by expanding
`~/Library/Caches/speaker-toolkit/shorts/<talk filename stem>/`. Without a
local recording, rerun the Step 1 resolver against `<database_path>` with
`--lane youtube-download`, dropping `--include-database`. Use the same refusal
handling. Download `video_url` with the returned `python_path` at the highest
resolution offered up to 2160p, with any video codec and the best audio.

```bash
"{python_path}" -m yt_dlp --abort-on-unavailable-fragments --format-sort-force -S "height:2160" -f "bv*[height<=2160]+ba/b[height<=2160]/bv[height<=2160]" --audio-multistreams --postprocessor-args "Merger+ffmpeg_o:-map -0:a?" --merge-output-format "mp4/mkv" --print after_move:filepath --progress -o "<work_dir>/download.%(ext)s" "<video_url>"
```

Use the final path printed by yt-dlp after it exits successfully. If the
download fails, report the error and finish. For HTTP 403, say the server
rejected the download and the vault's pinned yt-dlp may need a reviewed
pin update. Tell the user to rerun after updating to resume the partial
download in the same work folder.

Probe the local or downloaded recording.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shorts-producer/scripts/probe-recording.py" "<recording>"
```

On refusal, report the error and finish here. If the JSON report says
`passthrough: true`, hand off the original H.264/AAC MP4. Otherwise convert
the recording and use `<work_dir>/talk-shorts.mp4` on success.

```bash
ffmpeg -y -i "<recording>" -map 0:V:0 -map 0:a:0 -c:v libx264 -crf 18 -preset medium -pix_fmt yuv420p -c:a aac -b:a 192k "<work_dir>/talk-shorts.mp4"
```

Allow time for a full 4K transcode. If conversion fails, report the error and
finish here.

Invoke `Skill(skill: "talk-shorts")` with the recording, `conference` as the
event name, `speaker.name`, the speaker's title (ask the user, offering one
drawn from `speaker.bio_short`), the `qr_codes[]` `short_url` (else
`shownotes_url`) as the shownotes URL, the shorts folder as the output folder,
and `<vault_root>/analyses/<filename>` as the vault analysis. When no
shownotes URL exists, ask the user for one. Finish here.

## Step 5 — Check the deck

A talk without a deck PDF at `slides_local_path` cannot be rendered with
ffmpeg; finish here and say so. Proceed immediately to Step 6.

## Step 6 — Get the recording

Set `<work_dir>` to the expanded absolute path of
`~/Library/Caches/speaker-toolkit/shorts/<talk filename stem>/` and create it.
If neither a local recording nor `video_url` is available, ask the user for a
local recording and finish here. Use the local recording if supplied. Otherwise,
follow Step 4's download preflight and download the highest resolution offered
up to 2160p, with any video codec and the best audio.

```bash
"{python_path}" -m yt_dlp --abort-on-unavailable-fragments --format-sort-force -S "height:2160" -f "bv*[height<=2160]+ba/b[height<=2160]/bv[height<=2160]" --audio-multistreams --postprocessor-args "Merger+ffmpeg_o:-map -0:a?" --merge-output-format "mp4/mkv" --print after_move:filepath --progress -o "<work_dir>/download.%(ext)s" "<video_url>"
```

Use the final path printed by yt-dlp after it exits successfully. On failure,
follow Step 4’s download recovery guidance. Run Step 4’s recording probe on
the local or downloaded file. On refusal, report the error and finish here.
On success, use the recording directly and proceed to Step 7.

## Step 7 — Pick the takes

Read the talk's analysis at `<vault_root>/analyses/<filename>` and its timed
transcript at `<vault_root>/transcripts/<youtube_id>.segments.json`, then
choose takes as [skills/shorts-producer/references/clip-selection.md](references/clip-selection.md)
describes. Write `plan.json` in a `shorts/` folder inside the talk's own
working folder (the folder that holds its deck build); ask the user where that
is when the record does not make it clear. Its shape is the docstring of
`{speaker_toolkit_root}/skills/shorts-producer/scripts/shorts_plan.py`. Fill
the plan's top level and each clip's `id`, `title`, `hook`, `start`, `end` and
`rationale` now. Set `source` to the recording from Step 6. Use the
[editorial pass](../presentation-creator/references/editorial-review.md)
on the titles, hooks, and rationales. Ground each hook in the clip’s actual payoff.
Set `qr_url` to the `qr_codes[]` `short_url`, else
`shownotes_url`, else null. Proceed immediately to Step 8.

## Step 8 — Prepare each clip

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shorts-producer/scripts/prepare-clip.py" --plan "<plan.json>" --clip "<id>"
```

Run it once per clip. Stdout names `words` (measured word timings in source
seconds), `frames`, `faces`, `contact` (a frame every two seconds with a 10%
grid and red boxes on detected faces) and `deck_contact` (numbered deck
pages). Proceed immediately to Step 9.

## Step 9 — Finish each plan entry

For every clip, look at its `contact.jpg` and the deck's `contact.jpg`, read
its `words.json`, and fill in:

- `start` and `end` on word boundaries from `words.json`, so the clip opens on
  its first word and ends after its payoff. A boundary outside the prepared
  window means re-running Step 8 for that clip.
- `speaker_region`: the normalized `[x, y, w, h]` box the speaker stays inside
  for the whole clip, leaving out faces on the projected slides and in the
  audience.
- `slides`: `[clip offset seconds, deck page]` pairs, starting at 0, for each
  slide shown on the stage screen. Open individual `frames/<seconds>.jpg` to
  pin a change to the half second.
- `captions`: the spoken words, corrected as
  [skills/shorts-producer/references/caption-corrections.md](references/caption-corrections.md)
  allows.

Proceed immediately to Step 10.

## Step 10 — Render each clip

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shorts-producer/scripts/render-short.py" --plan "<plan.json>" --clip "<id>"
```

Stdout: `{"ok": true, "video", "srt", "txt", "duration", "caption_edits",
"crop"}`, the files landing in the plan's `out_dir`. Read `caption_edits`:
every entry must be a correction you meant. A refusal that says the captions
stray from the speech means correcting less, then re-running this step.
Proceed immediately to Step 11.

## Step 11 — Verify each clip

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shorts-producer/scripts/verify-short.py" --plan "<plan.json>" --clip "<id>"
```

Exit 0 means every check passed; exit 1 lists `failures`. Open `review` (six
frames) and check that the speaker stays framed, the slide matches what was on
stage, and nothing overlaps the captions. Fix the plan entry and return to
Step 10 for any clip that fails or looks wrong. Proceed immediately to Step 12.

## Step 12 — Present the shorts

List each short with its file path, hook, duration and caption edits, and the
`review.jpg` path. Uploading and posting stay with the user. Finish here.
