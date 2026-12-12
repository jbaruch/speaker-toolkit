---
alwaysApply: true
---

# Deck Editing Rules

## Required Read

- Before each structural deck edit, import, background application or build expansion, or relying on any exception to this rule, read `skills/presentation-builder/references/deck-editing-rules.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

Use real macOS PowerPoint via RunDeckOps on uniquely named copies. Preserve originals and background fills. Use `Slides.InsertFromFile` for imports. Never use structural python-pptx or clipboard paste. Expand before indexed passes and apply FULL backgrounds as fills on the final write.

Only the PowerPoint-driving layer is CI-exempt. Follow `skills/presentation-builder/references/deck-editing-setup.md` for manual validation.
- Step 0 covers `deckops-version.applescript` and the AppleScript probe in `deckops-doctor.py`.
- Step 5 smoke tests `RunDeckOps.bas` and `build-deck.applescript`. Run its Notes driver check for `inject-notes.applescript`.
- Step 6 item 5 covers `run-deck-ops.applescript`, `apply-backgrounds.applescript`, `expand-builds.applescript`, `insert-qr.applescript`, `make-bg-slide.applescript` and `make-placeholder-slide.applescript`. Reopen in PowerPoint and Keynote without repair and verify slides, art and fills.
- List each new driver with its procedure. Unit-test deterministic helpers including doctor paths, parsing and verdicts.
