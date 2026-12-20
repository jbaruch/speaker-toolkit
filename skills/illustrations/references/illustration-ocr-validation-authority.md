# Illustration OCR Validation Authority

## Carve-Out Claimed

- `jbaruch/coding-policy: testing-standards` Platform-Bound Untestable Carve-Out.
- Apple Vision requires a proprietary macOS runtime. The illustrations test suite
  runs on Ubuntu. The macOS CI lane runs the artifact-platform contracts.
- Scope covers the text recognition request in
  [illustration-ocr.swift](../scripts/illustration-ocr.swift) and the actual
  macOS invocation in [check-illustration-text.py](../scripts/check-illustration-text.py).

## CI-Runnable Coverage

`tests/test_check_illustration_text.py` checks the copied Swift source and
uses fixed OCR responses to exercise declaration selection, matching, reports,
and error exits without invoking Apple Vision.

## Manual Validation

On macOS with Swift, use a talk outline and a poster illustration that clearly
renders its title, a declared label, and its footer. Use the
[post-render text check](generation.md#post-render-text-check) with the image path.

1. Check the image as rendered. Exit `0` and empty `misses` and `extras` confirm
   that the declared text was recognized.
2. In a copy of the outline, change the label to a distinctly different string
   without changing the image. Exit `1` must report the new label as a miss and
   the original visible label as an extra. Use a slide without a text licence.
3. Pass an unreadable image with the same slide filename in a different
   directory. Exit `2` must include an image-specific diagnostic on stderr and
   an `error` in that image's report.

All three observations are required. The carve-out covers the Vision request
and its macOS execution. The Python checker and its inputs and outputs remain
covered by the regular tests.
