---
alwaysApply: false
applyTo: "skills/presentation-publisher/** — when generating or replacing QR codes during the presentation publishing flow"
---

# QR Generation Rules

## Required Read

- Before generating or replacing QR codes during presentation publishing, or relying on any exception to this rule, read `skills/presentation-publisher/references/qr-generation-rules.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

Use only `generate-qr.py`. Stop and ask for missing shortener configuration. Stop for missing direct API credentials (MCP-preresolved links need none). Ask about an unset custom domain and save the answer, including null. Use only the talk slug as back-half. Encode raw URLs only for explicit `shortener: none`.
Catalog every artifact. Replace only tracked codes in place at their original sizes and rotations. Use `--rect` only for new QRs that fit on the slide after rotation. Protect unrelated images and stop on conflicts before provider calls. Closing means last visible slide. Respect explicit `--slides` and report tracked codes outside it.
