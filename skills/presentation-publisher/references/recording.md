# Publish a Recording

For an existing conference-hosted URL, use the existing-page update below.
For camera clips, run the following sequence with the validated speaker
profile. If the versioned recording settings are missing, invoke
`Skill(skill: "vault-profile")` to configure them. Stop if disabled.

1. Stitch the selected camera files. Supply an existing output directory and
   a new MP4 filename. The JSON receipt names the full-resolution MP4, mono
   WAV and vault-relative proxy on the same timeline.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/stitch-recording.py" --directory "{camera_dir}" --glob "DJI_*_D.MP4" --output "{stitched_mp4}" --vault "{vault_root}"
   ```

2. Before claiming analysis, invoke `Skill(skill: "vault-ingress")` for source
   repair. Set `video_local_path` to the receipt's `recordings/...` value.
   For previously analyzed talks include the requeue in the same plan. Use
   exact old values, check the required lanes, dry-run, review and apply.
   Rerun selected-source preflight before claim. Private uploads require the
   local video for delivery evidence. [Repair contract](../../vault-ingress/references/bootstrap-and-preflight.md)

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py" --lanes core,source-video --require-lanes core,source-video
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/apply-source-repairs.py" "{vault_root}/tracking-database.json" "{plan}"
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/apply-source-repairs.py" "{vault_root}/tracking-database.json" "{plan}" --apply
   ```

3. Use the ingress local-audio lane with the selected recording identifier.
   Keep the verified transcript and its Whisper segments sidecar for chapters.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/fetch-transcript.py" "{recording_id}" --audio "{wav}" --method whisper --out "{transcript_path}"
   ```

4. Invoke `Skill(skill: "illustrations")` for the talk thumbnail and obtain
   speaker approval. One-time YouTube prerequisite: enable the Data API and
   complete OAuth consent outside the toolkit for the intended channel with
   the youtube scope. Store the authorized-user JSON at the profile token
   path. Keep credentials out of transcripts and logs.

5. Upload the master privately and use the returned ID for the remaining
   operations. Stop on nonzero exit. Each network command prints API JSON.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" upload --profile "{profile}" "{stitched_mp4}" --title "{title}" --event "{conference}" --date "{YYYY-MM-DD}" --shownotes-url "{shownotes_url}"
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" set-thumb --profile "{profile}" "{id}" "{thumbnail}"
   ```

6. Supply ordered JSON markers with `title` and `phrase`. Listen at each
   printed timestamp, correct mismatches and append approved lines to the
   rendered video description. Save the complete replacement as UTF-8.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" chapters "{segments_json}" "{markers_json}"
   ```

7. Invoke `Skill(skill: "shownotes-publisher")` to stage the Video line and
   refresh the talk skill using the delivered material. Hold the PR open.
   When shownotes are ready, publish before merging that PR.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" publish --profile "{profile}" "{id}" --description "{description_file}" --privacy public
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" show --profile "{profile}" "{id}"
   ```

   Verify the ID, public status and signed-out embed playback. Release the merge
   gate only after these pass. Resume shownotes publication and verify the page.

A typical run uses one videos.insert call from its dedicated 100/day bucket.
thumbnails.set and videos.update cost 50 units each, three channel checks
and two video reads cost five more. Estimated total per recording is one
upload and 105 of the default 10,000 shared units/day, before retries or other
project traffic. Check actual usage in Cloud Console. [Google quota costs](https://developers.google.com/youtube/data/determine_quota_cost)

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
