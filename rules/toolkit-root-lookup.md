---
alwaysApply: false
applyTo: "skills/*/SKILL.md, skills/*/references/**/*.md — when writing or reviewing a command that runs a co-shipped toolkit script or reads a co-shipped file"
description: Named lookup rule for the {speaker_toolkit_root} path form toolkit commands use in a clone and an installed mount
---

# Toolkit Root Lookup

## Required Read

- Before authoring or reviewing toolkit commands or reads of co-shipped files in skills or references, or relying on any exception to this rule, read `skills/presentation-creator/references/toolkit-root-lookup.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

This is the named lookup for skill-authoring and script-delegation. Resolve `speaker_toolkit_root` only from the loaded `SKILL.md` absolute path, two directories above its containing directory. Never use consumer cwd, PATH, environment or git remote.
In a clone resolve `skills/<name>/` under that root. In ACR resolve skill paths and relative cross-skill links to `acr__jbaruch__speaker-toolkit__<name>/` beside the loaded skill.
Only literal co-shipped files or data directories under `skills/` or `rules/` resolving inside this plugin qualify. Exclude consumer talk, vault and site paths. Lookup grants no execution authority. Preserve target contracts, configured `{python_path}` and every gate.
