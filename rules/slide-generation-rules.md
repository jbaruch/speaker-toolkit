---
alwaysApply: false
applyTo: "skills/presentation-builder/** — when generating or editing presentation slide structure"
---

# Slide Generation Rules

## Required Read

- Before generating or editing presentation slide structure or speaker notes, or relying on any exception to this rule, read `skills/presentation-builder/references/slide-generation-rules.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

Emit flat ops for real PowerPoint `BuildDeck`. Strip template demos there before creating slides. Never generate via python-pptx or MCP. Inject notes separately after creation with `inject-notes.sh` via PowerPoint's AppleScript object model. Never patch notes XML manually.
Use thin rectangles for lines, never connectors. Never create shapes with python-pptx then remove them via raw XML in the same flow.
