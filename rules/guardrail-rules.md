---
alwaysApply: false
applyTo: "skills/presentation-creator/** — when generating or checking a presentation outline"
---

# Guardrail Rules

## Required Read

- Before generating or checking a presentation outline, or relying on any exception to this rule, read `skills/presentation-creator/references/guardrail-rules.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

Run `guardrail-check.py`. Retain independent profile checks and the current-taxonomy outline scan even without history. Require the exact authorized history domain for each derived field. Raw rows and resets prove no classification or progress.
Render all script `recurring_antipatterns` unchanged as `[RECURRING]` without filtering or adding movement data. Label current-only findings `[CONTEXTUAL]`. Complete the manual checks. Delegate AI writing scans only to `blog-writer` for reporting, never automatic edits.
