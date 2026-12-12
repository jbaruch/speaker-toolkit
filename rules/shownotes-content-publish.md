---
alwaysApply: true
---

# Shownotes Content Publish

## Required Read

- Before each shownotes publishing decision, or relying on any exception to this rule, read `skills/shownotes-publisher/references/shownotes-content-publish.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

The ci-safety Content-Only Direct-Push Carve-Out (Form B) permits direct push only to the shownotes site's `main` and only for `_talks/**` and `assets/images/thumbnails/**`.
No code, rule, skill, script, manifest, workflow file, or configuration is in scope.
Step 10 must run `skills/shownotes-publisher/scripts/content-only-gate.sh` before publishing. Require exit 0 over every path in `origin/main..HEAD` and all staged, unstaged and untracked changes. Any other path (including `_skills/**`), mixed scope, failure or unknown result sends the entire change through a branch and PR. No override. Keep both lists of globs synchronized with `ALLOWED_PREFIXES` or the exemption lapses.
Direct push skips gh-aw policy, human and Copilot PR reviews. Watch Pages through success and verify HTTP 200 at the live URL. No other branch or repository qualifies. All speaker-toolkit changes require PRs.
