# Verify the Slide PDF in Google Drive

Use this check when adding or replacing slides on the Jekyll shownotes site.
The approved local export is the reference. Resolve the specific PDF's file ID
in the talk's existing Drive folder. When replacing slides, update the file
already linked on the page. Reuse its ID. Moving or renaming the synced PDF
locally moves or renames the shared Drive file because Drive follows the file
ID. Overwrite the existing PDF in place. Never use `mv` to replace it with a
new export.

After export and upload, read fresh Drive v3 `files.get` metadata for that ID
through the connected Drive tool or another authorized Drive client. Request
`id,mimeType,trashed,sha256Checksum,md5Checksum`. Save the returned File object
as temporary JSON. Drive exposes checksums for binary files such as PDFs.
[Google Drive File resource](https://developers.google.com/workspace/drive/api/reference/rest/v3/files)

Run the verifier before writing the Slides field and again after any later
export or upload intended to replace that PDF.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shownotes-publisher/scripts/verify-drive-slides.py" \
  "{exported_pdf}" "{drive_file_id}" < "{drive_metadata_json}"
```

The metadata check establishes that the selected active Drive PDF matched the
export at the time of the metadata read. Check that the preview opens as a
signed-out reader before using the URL.

## Fall back to a signed-out download

If the available metadata lacks checksums, fetch the same file ID after upload
using a signed-out browser or an HTTP client without credentials or cookies.
Save the response to a temporary path separate from the local export. For
example, use curl with its user config disabled and follow redirects.

```bash
curl -q --fail --location --output "{downloaded_pdf}" \
  "https://drive.usercontent.google.com/download?id={drive_file_id}&export=download&confirm=t"
```

After the fetch succeeds, run the verifier with the saved response.

```bash
"{python_path}" "{speaker_toolkit_root}/skills/shownotes-publisher/scripts/verify-drive-slides.py" \
  "{exported_pdf}" "{drive_file_id}" --downloaded "{downloaded_pdf}"
```

A matching signed-out download establishes byte equality and public download
access at fetch time. The caller must fetch the selected ID while signed out.
Check the preview URL separately before using it. If Drive returns an HTML
interstitial or sign-in page, obtain the PDF in a signed-out session and retry.

## Interpret the result

Exit 0 emits JSON with `file_id`, `preview_url`, and `checksum_algorithm`.
Download mode reports `sha256`. Exit 2 reports invalid CLI usage. The verifier
reads the export and either stdin or the downloaded file. It performs no writes
or network calls.

Exit 1 prints the verification failure to stderr and emits no URL. If the
checksum differs, let the existing upload finish or update the same Drive
file, then obtain fresh metadata or a fresh signed-out download and retry.
A rendering iframe can still show the previous revision. If verification or
anonymous access fails, report slides publication as incomplete. Omit the Slides field on a new page. On a slide
update, hold the replacement until it can be verified and preserve the
published page. Keep site-hosted PDFs out of this workflow.
