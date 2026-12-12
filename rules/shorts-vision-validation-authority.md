---
alwaysApply: false
applyTo: "skills/shorts-producer/scripts/vision.swift, skills/shorts-producer/scripts/prepare-clip.py, skills/shorts-producer/scripts/verify-short.py — when changing how the shorts producer asks Apple Vision for faces or QR payloads"
description: Authority of record for the shorts producer's Apple Vision boundary under the Platform-Bound Untestable Carve-Out
---

# Shorts Vision Validation Authority

## Required Read

- Before changing how shorts detect faces or QR payloads with Apple Vision, or relying on any exception to this rule, read `skills/shorts-producer/references/shorts-vision-validation-authority.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

The testing-standards Platform-Bound Untestable Carve-Out covers only macOS Apple Vision requests in `vision.swift` (`faces` and `qr`) and their invocation in `detect_faces` and `_scan_qr`. Require all four manual observations in Precondition 2.
Test script copying and all downstream logic including rendering and verification. Name any further exempt artifact with its own procedure. Word timing falls under `skills/vault-ingress/references/transcript-fetch-authority.md`.
