---
alwaysApply: false
applyTo: "skills/vault-ingress/scripts/fetch-transcript.py, skills/vault-ingress/scripts/local_media_*.py, skills/vault-ingress/scripts/transcript_quality.py, skills/vault-ingress/scripts/transcript_timing.py, skills/vault-ingress/scripts/vtt-cleanup.py, pyproject.toml — when changing transcript acquisition, VTT import, quality/timing receipts, or the mlx-whisper dependency"
description: Authority of record for the Whisper transcription layer's Platform-Bound Untestable Carve-Out
---

# Transcript Fetch Authority

## Required Read

- Before changing transcript fetch, local media, VTT import, timing, quality, provenance, dependencies or exemptions, or relying on any exception to this rule, read `skills/vault-ingress/references/transcript-fetch-authority.md` in full. Missing or unreadable content stops the affected action. Never `@`-import the reference.

## Boundary

The testing-standards Platform-Bound Untestable Carve-Out covers only Apple Silicon native MLX imports and calls in `local_media_transcription.py`'s `_transcribe_with_mlx`. Require Precondition 2 manual validation. Keep `mlx-whisper` optional in the `whisper` extra. Test all orchestration and caption paths. Further exemptions require a named artifact and procedure.

Use only `fetch-transcript.py --audio` for non-YouTube talks. Bind trusted duration to video ID or probed media digest. Enforce the 400-word and duration floors. No worker or caller override. Bind timing (`.segments.json`) and quality (`.quality.json`) separately to exact bytes. Never relabel recorded provenance. Only when absent may validated YouTube caption or Whisper timing establish it with matching bytes, video ID and trusted owner duration within one second.
Use stable bounded snapshots. Reject bundle symlinks and symlinked or escaping VTT inputs. Never overwrite transcript bytes without `--force`. Fail closed on unsafe input or worker failure. Restore text and both receipts on bundle-write failure.
