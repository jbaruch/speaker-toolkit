---
alwaysApply: true
---

# Title Overlay Rules

## Required Read

- Before generating any illustration that will carry an overlaid title, generating, placing or applying titles on illustrated slides, or relying on any exception to this rule, read `skills/illustrations/references/title-overlay-rules.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

Bake a `TITLE SAFE ZONE` directive into the image prompt before generating any illustration that will carry an overlaid title. Reserve clean TITLE SAFE ZONE geometry before generating FULL overlays and always apply a scrim. For a matching bookend callback, edit the base output.

Only `style_anchor.composition: poster-theatrical` bypasses sections 1–7. Every illustrated slide is FULL. Embed `text_overlay` (default to title, case-insensitive “none” suppresses title). Render the canonical footer even without a title, unless `footer_style` requires reserving a quiet strip and stamping the footer onto slides and build frames. No safe zone, scrim or overlay. Apply background fills only. QR is the only allowed added shape. Keep non-illustrated slides separate and ungenerated.
