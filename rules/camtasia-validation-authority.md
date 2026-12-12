---
alwaysApply: false
applyTo: "skills/screencast-editor/scripts/build-project.py, skills/screencast-editor/scripts/apply-captions.py, skills/screencast-editor/scripts/camtasia_model.py, skills/screencast-editor/scripts/camtasia-effects.json — when changing what the screencast editor writes into a Camtasia project"
description: Authority of record for the Camtasia rendering boundary's Platform-Bound Untestable Carve-Out
---

# Camtasia Validation Authority

## Required Read

- Before changing screencast project output, effects, captions or open-project probing, or relying on any exception to this rule, read `skills/screencast-editor/references/camtasia-validation-authority.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

Camtasia for Mac only. Under the testing-standards Platform-Bound Untestable Carve-Out, only Camtasia opening and rendering `build-project.py` and `apply-captions.py` output and the live `camtasia_open_files` probe are exempt from CI.
Require all six manual observations in Precondition 2. Test every write, decision (including stubbed probe results), refusal and ffmpeg operation. Any further exemption requires its own named artifact and validation procedure.
