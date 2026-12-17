# QR Publication

Read `publishing_process.qr_code`. Before provider or deck effects, resolve the
shared runtime without `--read-only` and require the owner-current database.
Read the confirmed slug and URL from the non-owner outline JSON. Verify the
configured target is live before encoding it. Require only the selected direct
API provider token, not Gemini/image-provider keys. MCP-preresolved and explicit
`shortener: none` do not require direct API credentials.

For the configured workflow, skip when disabled; a direct QR request selects
this action explicitly. Follow the provider/domain choices below:

1. Determine the URL to encode:
   - If `target` is `shownotes_url`, use the shownotes URL from the verified shownotes result
   - If `target` is `custom_url`, use the `custom_url` field

2. Resolve URL shortening using one of these paths:

| Path | Short URL resolution | QR image |
|---|---|---|
| MCP (preferred when configured) | Agent calls Bitly/Rebrandly MCP tool, passes `--short-url` **and** `--shownotes-url` to script | Script generates locally from the resolved URL |
| Direct API | Script calls bit.ly/rebrand.ly REST API via `secrets.json` | Script generates locally |
| None (explicit `"shortener": "none"` only) | Script uses the raw shownotes URL | Script generates locally |

**MCP path (preferred when Bitly or Rebrandly MCP server is installed):**
- Bitly MCP: `npx @bitly/mcp` — covers link creation, update, QR, and analytics
- Rebrandly MCP: see rebrandly.com MCP documentation
- For an update, inspect the existing link read-only and use its exact short
  URL. For creation, confirm the domain decision ([§8](qr-generation-rules.md#8-first-short-link--ask--save-the-custom-domain)) and use
  `https://<domain>/<talk_slug>`. The confirmed slug is the Bitly custom
  back-half or Rebrandly slashtag. Use `publishing_process.qr_code.bitly_domain`
  (`null` means `bit.ly`) or `publishing_process.qr_code.rebrandly_domain`
  (`null` means the provider default). Resolve any uncertain domain or URL
  through a read-only MCP lookup. Stop if the exact slug URL cannot be known
  before mutation.
- Run `generate-qr.py` with `--dry-run --short-url SHORT_URL` using that exact
  prospective URL and the same deck, `--talk-slug`, `--shownotes-url`, `--slides`
  and `--rect` arguments as the real run. This identifies existing QRs even
  without a catalog record. Stop on a nonzero exit.
- Only after success, create or update that link via MCP. Verify the returned
  URL matches the preflight URL before running the same command without
  `--dry-run`. Stop on a mismatch.
- `--shownotes-url` is ALWAYS required — it is the canonical redirect target the
  catalog records. Passing only the short URL would make the record claim the
  short link redirects to itself
- Pass `--short-provider` and `--short-link-id` so the catalog keeps the real
  provider identity instead of the generic `mcp_preresolved` marker

**Direct API path (when MCP is not available):**
- API keys must be stored in `{vault_root}/secrets.json` with `chmod 600`:
  ```json
  {
    "bitly": {"api_token": "..."}
  }
  ```
- The example is for Bitly; Rebrandly uses `rebrandly.api_key` instead.
- Script reads `secrets.json` and calls the chosen shortener's REST API directly
- The `shortener` field in the profile controls which service to use.
- Before creating a Rebrandly link for a deck with `rebrandly_domain: null`,
  the script checks the default domain through a read-only API request and uses
  the prospective URL for collision checks. If the lookup fails, `--rect` runs
  stop before creating a link. Runs without `--rect` check for collisions
  again using the returned URL and report any created link in the unfinalized
  effects receipt if a conflict blocks publication.

**None path (no shortening):**
- Requires an explicit `"shortener": "none"` in the profile
- Script encodes the raw shownotes URL directly into the QR code
- Any other resolution failure exits non-zero without generating a QR
  ([qr-generation-rules](qr-generation-rules.md) §2, §6, §7)

**First short link — confirm the custom domain:** before a short link is created
for the first time, ensure `publishing_process.qr_code.{shortener}_domain` is
recorded in the profile. If the key is absent, ASK the user whether they have a
custom domain (e.g. `jbaru.ch`) and SAVE the answer — the domain, or `null` for
"no custom domain" — then proceed. See [qr-generation-rules](qr-generation-rules.md) §8. The
Direct API path enforces this (the script STOPS if the key is absent); on the MCP
path make the check before resolving the link.

3. Run the QR generation script:
   ```bash
   # MCP-preresolved mode (--shownotes-url is the canonical redirect target):
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-creator/scripts/generate-qr.py" deck.pptx \
     --talk-slug SLUG --shownotes-url SHOWNOTES_URL --short-url SHORT_URL \
     --short-provider bitly --short-link-id LINK_ID

   # Direct API mode:
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-creator/scripts/generate-qr.py" deck.pptx \
     --talk-slug SLUG --shownotes-url SHOWNOTES_URL \
     --vault /path/to/vault

   # No shortening:
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-creator/scripts/generate-qr.py" deck.pptx \
     --talk-slug SLUG --shownotes-url SHOWNOTES_URL

   # Poster-theatrical example with measured boxes on slides 4 and 17:
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-creator/scripts/generate-qr.py" deck.pptx \
     --talk-slug SLUG --shownotes-url SHOWNOTES_URL --slides 4,17 \
     --rect 4:1.25,2,1.5 --rect 17:6,3,1.75,345

   # PNG-only (no deck — for presenterm, PDF, or standalone use):
   "{python_path}" "{speaker_toolkit_root}/skills/presentation-creator/scripts/generate-qr.py" --png-only \
     --talk-slug SLUG --shownotes-url SHOWNOTES_URL \
     --output /path/to/qr.png --bg-color 128,0,128
   ```

   Measure each square's unrotated left and top from the slide's top-left
   corner, and its side length, in inches. Supply those values as
   `--rect SLIDE:x,y,size[,rotation]`. Rotation is clockwise in degrees about
   the square's center and defaults to zero.
   Use one `--rect` per new insertion. The entire rotated square must fit
   inside the slide. Omit `--rect` on slides with a tracked QR to preserve
   its position, size and rotation. Invalid rectangles and overrides on
   tracked or untargeted slides exit 1 before shortening or writing.
   Combining `--rect` with `--png-only` exits 2.

   Use the current DeckOps VBA module for rectangle placement. Follow the
   re-import steps in [DeckOps setup](../../presentation-builder/references/deck-editing-setup.md)
   if the module is stale. To verify placement in PowerPoint, run the deck
   command on a disposable copy with a rotated reserved box and inspect the QR's
   position, size and rotation. Run it again without `--rect` and confirm
   that each box still contains exactly one QR at the requested geometry.

   The script is a non-owner dual reader and a current-schema writer. Dry-run
   accepts every readable database generation without changing it; the generations
   are defined by the [owner schema](../../vault-ingress/references/schemas-db.md).
   A real run requires the current database schema before URL-shortener calls, deck edits,
   or tracking persistence. Route a legacy database through vault-ingress Step 1.
   An unsupported future database or record version is no usable prior state.

4. The script will:
   - Match the QR background color to the target slide (walks slide → layout → master
     for solid fill; falls back to white with a warning for theme-colored fills)
   - Auto-select foreground color (black on light backgrounds, white on dark) using
     WCAG relative luminance
   - Replace tracked QRs in place at their existing size and rotation,
     and leave every other QR with a warning
     naming its slide, per §9 of the QR generation rules
   - Exit 1 before any shortener call, naming the slides, when the new QR would
     overlap a QR it doesn't track or a replacement would delete another picture
     at the tracked QR's position and size; nothing is written
   - Exit 1 before any shortener call when the deck can't be read as a .pptx;
     re-save or re-export it from PowerPoint
   - Insert a new QR at the supplied rectangle or default to a 2" square in the bottom-right corner
   - Serialize concurrent publication of the same talk and hold that
     serialization across the external effects — see
     `skills/presentation-creator/scripts/generate-qr.py` (`qr_publication_lock`
     docstring) for the lock's scope and placement
   - Commit the QR record against the current database generation — see the
     `commit_qr_record` docstring in the same script for what it rebases and
     what it refuses
   - On a rejected commit: exit non-zero having written one JSON document to
     stderr — `{"error": "qr_publication_unfinalized", ...}` with `retry`,
     `atomic_rollback`, and an `effects[]` entry per landed effect, each
     carrying its own `rollback` action. Render it for the operator; do not
     restate its fields here. See `unfinalized_effects_payload` in
     `skills/presentation-creator/scripts/generate-qr.py`. The run makes no
     tracking-database change in that case
   - Persist schema-v2 QR metadata in `qr_codes[]` — including one
     `artifacts[]` receipt per generated PNG — through the shared
     tracking-database transaction used by `generate-qr.py`
   - Refuse to write when the database moved underneath the run — the exact
     generation and same-talk conditions live in `commit_qr_record`

5. Re-running for the same `talk_slug` with a different target URL is safe:
   printed QR codes stay valid. Which link a run reuses, retargets, or creates is
   decided by `resolve_short_url` in
   `skills/presentation-creator/scripts/generate-qr.py` — see its docstring.

**No raw-dogging:** NEVER bypass `generate-qr.py` with hand-rolled python-pptx or
direct `qrcode` library calls. If the script targets the wrong slides, uses the wrong
shortener, or produces the wrong colors — fix the inputs (profile config, secrets,
arguments), don't patch the outputs with ad-hoc code. The script is the single source
of truth for QR generation; working around it silently drops shortening, tracking,
and color matching.

Dependencies and failure behavior belong to `generate-qr.py`; use the configured interpreter and runtime repair flow when a dependency is unavailable.
