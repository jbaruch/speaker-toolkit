# Publish a Recording

For an existing conference-hosted URL, use the existing-page update below.
For camera clips, run the following sequence with the validated speaker
profile. If the versioned recording settings are missing, invoke
`Skill(skill: "vault-profile")` to configure them. Stop if disabled.

1. Stitch the selected camera files. Supply a new MP4 filename under an
   existing directory inside `{vault_root}/recordings/`. The receipt names the
   master, its adjacent mono WAV and the vault-relative video proxy on the
   same timeline. Keep the WAV in place so its vault-relative locator can bind
   the transcript.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/stitch-recording.py" --directory "{camera_dir}" --glob "DJI_*_D.MP4" --output "{stitched_mp4}" --vault "{vault_root}"
   ```

2. Upload the master privately. Enable the YouTube Data API and complete
   one-time OAuth consent outside the toolkit for the intended channel with
   the youtube scope. Store the authorized-user JSON at the profile token
   path. Keep credentials out of transcripts and logs.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" upload --profile "{profile}" "{stitched_mp4}" --title "{title}" --event "{conference}" --date "{YYYY-MM-DD}" --shownotes-url "{shownotes_url}"
   ```

   Stop on nonzero exit. Retain the returned ID for retries of later steps
   and form `https://www.youtube.com/watch?v={id}` for the thumbnail and
   shownotes handoffs. The upload ID also fixes the transcript filename before
   its YouTube identity becomes active in the catalog.

3. Invoke `Skill(skill: "vault-ingress")` to register both local sources
   before selected-source preflight and claim. Use the receipt's vault-relative
   proxy as `video_local_path`. Use `recordings/…` for the exact WAV locator in
   a `declare_local_audio` mutation, with the current locator or missing
   marker in `expect`. Acquire the Whisper transcript from that WAV, keeping
   its timing sidecar for chapters. Use its canonical vault-relative
   `transcript_path`, `transcripts/{id}.txt`, and register
   `transcript_source: whisper` after successful acquisition through source
   repair. Review exact old values, include the deliberate source-added
   requeue on an analyzed talk, and complete both owner writes before preflight.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py" --lanes core,source-video,source-media,whisper --require-lanes core,source-video,source-media,whisper
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/fetch-transcript.py" "{id}" --audio "{vault_root}/{audio_local_path}" --method whisper --out "{vault_root}/transcripts/{id}.txt"
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/apply-source-repairs.py" "{vault_root}/tracking-database.json" "{local_source_plan}"
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/apply-source-repairs.py" "{vault_root}/tracking-database.json" "{local_source_plan}" --apply
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/mutate-tracking-database.py" "{vault_root}/tracking-database.json" "{audio_plan}"
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/mutate-tracking-database.py" "{vault_root}/tracking-database.json" "{audio_plan}" --apply --expected-sha256 "{input_sha256}"
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/preflight-vault.py" "{vault_root}" --filename "{talk_filename}"
   ```

   Use the [source repair](../../vault-ingress/references/bootstrap-and-preflight.md)
   and [audio declaration](../../vault-ingress/references/local-media-acquisition.md#declaring-an-audio-recording)
   contracts. Require verified transcript ownership and verified delivery
   video before claiming. Keep the private YouTube URL out of the active
   source fields while the local proxy is registered.

4. With the private video's actual URL, invoke `Skill(skill: "illustrations")`
   with `thumbnail_scope: source_only` and obtain speaker approval. Use the
   returned absolute `thumbnail_source` for YouTube and pass that same
   approved source to shownotes in Step 6.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" set-thumb --profile "{profile}" "{id}" "{thumbnail_source}"
   ```

5. Supply ordered JSON markers with `title` and `phrase`. The opening phrase
   still needs a match when the recording starts with silence. Its chapter
   begins at `00:00`. Listen at the timestamps, correct mismatches and append
   approved lines to the rendered video description. Save the complete
   replacement as UTF-8.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" chapters "{segments_json}" "{markers_json}"
   ```

6. Invoke `Skill(skill: "shownotes-publisher")` with the video URL and the
   approved `thumbnail_source` to stage the Video line and refresh the talk
   skill. Hold the PR open. When shownotes are ready, publish the video and
   verify the ID, public status and signed-out embed playback.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" publish --profile "{profile}" "{id}" --description "{description_file}" --privacy public
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" show --profile "{profile}" "{id}"
   ```

7. Before releasing the merge gate, acquire the actual published video through
   the [ingress downloader](../../vault-ingress/references/video-slide-extraction.md#step-1-download-video).
   Require its successful per-ID result and verified integrity. The camera
   proxy keeps its original name. The genuine YouTube download provides the
   owner-required `{id}.mp4` binding.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py" --lanes core,source-video,source-media,youtube-download --require-lanes core,source-video,source-media,youtube-download
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/batch-download-videos.py" "{vault_root}" "{id}"
   ```

   Through `Skill(skill: "vault-ingress")`, dry-run and apply a source repair
   as in Step 3. In one repair set `video_url` to the verified public URL,
   `youtube_id` to its ID, and `video_local_path` to
   `slides-rebuild/{id}/{id}.mp4`. Use exact current values and requeue if
   ingress requires it. Keep the registered WAV and transcript path. Require
   selected-source preflight and verify both `delivery_video` and transcript
   evidence against the new identity. Only then release the shownotes merge
   gate so the scanner sees the same registered identity. Resume shownotes
   publication and verify the page.

Expect a few talks per month. Budget one `videos.insert` call against the
default 100 uploads/day and about 105 units per talk against the default
10,000 shared units/day per project. The estimate includes two 50-unit writes,
three channel checks and two video reads. Before bulk use, read today's measured
consumption for both buckets on the YouTube Data API Quotas page in Google Cloud
Console. Subtract usage from each project's daily limit and compare the planned
batch's upload count and `105 × talk count` with the respective remaining
capacity. Allow headroom for retries.
[Google quota costs](https://developers.google.com/youtube/data/determine_quota_cost)

## Recording Updates for Other Shownotes Systems

Use this only when the site is not handled by `shownotes-publisher`. Jekyll recording updates invoke `Skill(skill: "shownotes-publisher")` and finish after its verified result.

Require the supplied recording URL, profile video-publishing settings, and existing page. Resolve the shared runtime without `--read-only` before the paired page/tracking write. Use the [owner compatibility contract](../../vault-ingress/references/schemas-db.md#schema-versioning) and [mutation contract](../../vault-ingress/references/schemas-db.md#owner-read-and-mutation-contract).

Update the existing shownotes page with the video recording link.

#### 1. Verify Shownotes Exist

Locate the existing published shownotes page. Look for:
- The shownotes URL in the strict owner-reader result for this talk
- Or construct from `publishing_process.shownotes.url.base` +
  `publishing_process.shownotes.url.template` (substitute `{slug}` and any
  date variables) — see [shownotes.md](shownotes.md) for template semantics

If shownotes don't exist, STOP and ask the speaker. Options:
- Create shownotes through a separately requested publishing action
- Provide the shownotes URL manually
- Skip this step

#### 2. Read Video Publishing Config

Read `publishing_process.video_publishing` from speaker profile:

- `enabled` — if false, skip this step
- `embed_method` — `youtube_embed`, `link_only`, or `both`
- `shownotes_video_section` — where/how the video section goes in shownotes
- `video_description_template` — template for YouTube video description

If `video_publishing` is not configured, ask interactively:
- "How should the video appear in shownotes? (embed, link, or both)"
- "Where in the shownotes should it go?"

For the Jekyll shownotes site with `_plugins/markdown_parser.rb`, invoke
`Skill(skill: "shownotes-publisher")` with the existing page and recording
URL. It preserves the existing talk skill on a video-only update, creates
one if missing, and reconciles newly available delivered teaching when a
content refresh is requested. Resume at tracking persistence after verified
publication; do not bypass its skill checks with a separate page-only push.

For other shownotes systems, continue below.

#### 3. Generate Shownotes Update

Create the video section content based on `embed_method`:

- **youtube_embed**: Full responsive YouTube embed iframe
- **link_only**: "Watch the Recording" heading with a link to the video
- **both**: Embed iframe + text link below

Include the video title, conference name, and year from the presentation spec.

#### 4. Apply Update

Use the publishing method configured for this shownotes destination:
- If git-based: create/update the shownotes file, commit, push
- If CMS: provide the content for the speaker to paste
- If manual: present the formatted content block

#### 5. Tracking Database Update

Persist `video_added_to_shownotes: true` and the YouTube `video_url` (plus the
derived `youtube_id` when absent) with one `update_talk_publishing` mutation.
The `expect` object must cover exactly the fields being set with values from the
latest strict read. Dry-run, review, apply against the reported input SHA, and
re-read through the
[owner mutation contract](../../vault-ingress/references/schemas-db.md#owner-read-and-mutation-contract).
Keep that talk record at `schema_version: 8`; this workflow is an authorized
current writer, not a schema owner or migrator.

---
