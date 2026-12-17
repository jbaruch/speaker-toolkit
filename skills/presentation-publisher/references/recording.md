# Publish a Recording

For an existing conference-hosted URL, use the existing-page update below.
For camera clips, run the following sequence with the validated speaker
profile. If the versioned recording settings are missing, invoke
`Skill(skill: "vault-profile")` to configure them. Stop if disabled.

1. Stitch the selected camera files. Supply a new MP4 filename in an
   existing directory. The receipt names the master, the adjacent mono WAV
   on the same timeline and the verified duration.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/stitch-recording.py" --directory "{camera_dir}" --glob "DJI_*_D.MP4" --output "{stitched_mp4}"
   ```

2. Upload the master privately. Enable the YouTube Data API and complete
   one-time OAuth consent outside the toolkit for the intended channel with
   the youtube scope. Store the authorized-user JSON at the profile token
   path. Keep credentials out of transcripts and logs.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" upload --profile "{profile}" --title "{title}" --event "{conference}" --date "{YYYY-MM-DD}" --shownotes-url "{shownotes_url}" -- "{stitched_mp4}"
   ```

   Stop on nonzero exit. Retain the returned ID for retries of later steps
   and form `https://www.youtube.com/watch?v={id}` for the thumbnail and
   shownotes. Use that same URL throughout.

3. With the private video's actual URL, invoke `Skill(skill: "illustrations")`
   with `thumbnail_scope: source_only` and obtain speaker approval. Use the
   returned absolute `thumbnail_source` for YouTube and pass that same
   approved source to shownotes in Step 5.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" set-thumb --profile "{profile}" -- "{id}" "{thumbnail_source}"
   ```

4. Transcribe the local WAV with Whisper for chapter timing. Use the WAV
   path from Step 1 and a dedicated `{chapter_transcript}` path beside it,
   outside the vault's `transcripts/` directory. On a nonzero exit or a missing
   `timed_path` in the JSON result, stop and resolve the timing failure.
   Use `timed_path` as `{segments_json}`.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/check-runtime.py" --lanes core,source-media,whisper --require-lanes core,source-media,whisper
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/fetch-transcript.py" --audio "{stitched_wav}" --method whisper --existing-source whisper --out "{chapter_transcript}" -- recording-chapters
   ```

   Supply ordered JSON markers with `title` and `phrase`. The opening phrase
   still needs a match when the recording starts with silence. Its chapter
   begins at `00:00`. Listen at the timestamps, correct mismatches and append
   approved lines to the rendered video description. Save the complete
   replacement as UTF-8.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" chapters "{segments_json}" "{markers_json}"
   ```

5. Invoke `Skill(skill: "shownotes-publisher")` with the video URL and the
   approved `thumbnail_source` to stage the Video line for a self-recorded
   upload in a PR. Include any talk skill changes. Obtain the open PR URL
   and hold merge and auto-merge.

6. At the go-public gate, confirm the staged Video line uses the uploaded
   video's URL and shownotes are ready. Publish the video, confirm the
   returned ID and public status, and test the actual embed while signed out.
   Keep the PR open if any check fails.

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" publish --profile "{profile}" --description "{description_file}" --privacy public -- "{id}"
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-publisher/scripts/youtube-publish.py" show --profile "{profile}" -- "{id}"
   ```

7. After signed-out playback passes, release the merge gate. Resume
   shownotes publication and verify the merged page's Video line.

8. Invoke `Skill(skill: "vault-ingress")` at Step 1 with the exact talk
   filename, published shownotes location and public `video_url`. Use the
   ordinary one-talk intake: import the Video line from published shownotes,
   run selected-source preflight and the live provider audit, and acquire
   the genuine YouTube rendition through the ingress downloader for video
   analysis. If the talk was analyzed before the recording arrived, use
   ingress's [source-added requeue](../../vault-ingress/references/bootstrap-and-preflight.md)
   before claiming it. Return the ingress outcome with the publication result.

   Vault analysis waits because normal intake cannot download a private
   upload. The WAV and its transcript serve chapter timing only. Under
   the [ingress media contract](../../vault-ingress/references/local-media-acquisition.md),
   a local transcode cannot establish the published video's YouTube identity.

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
