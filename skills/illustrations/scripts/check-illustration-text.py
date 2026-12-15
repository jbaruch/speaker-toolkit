#!/usr/bin/env python3
"""Review base or versioned slide illustrations against outline.yaml using macOS Vision.

Without image arguments, review each prompt-bearing slide's base image from
illustrations/ alongside the outline. Explicit slide-NN[-vM] images select what
to review. Output a JSON array with slide, image, misses, extras and licensed
text for each image. An unreadable image gets an error field. Exit 0 for a clean
review, 1 for text differences, or 2 when review could not complete.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from collections import defaultdict, deque
from difflib import SequenceMatcher
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import yaml
from pydantic import ValidationError

from footer_stamp import FooterStampError, stamp_footer_file, stamp_spec

_SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(
    0,
    str(
        _SKILL.with_name(_SKILL.name.replace("illustrations", "presentation-creator"))
        / "scripts"
    ),
)
from outline_schema import (  # noqa: E402  (path inserted above)
    Composition,
    OutlineVersionError,
    Slide,
    StyleAnchor,
    load_outline_partial,
    require_current_outline,
)

MATCH_RATIO = 0.80
MIN_FUZZY_LENGTH = 5
# Runs of letters and digits in any script; every other visible character is
# a token of its own. Words and symbols ($, %, @, #, ©, →) are compared;
# punctuation counts only for a declaration made of nothing else.
_TEXT_TOKEN = re.compile(r"[^\W_]+|[^\w\s]|_")
_RAW_WORD = re.compile(r"\S+")
_IMAGE_NAME = re.compile(r"slide-(\d+)(?:-v\d+)?\.(?:jpe?g|png|webp|gif)")
OcrPosition = tuple[int, int, int]
DeclarationOccurrence = tuple[str, int]


class ReviewError(ValueError):
    """The requested review could not be completed."""


def _declared_text(slide: Slide, anchor: StyleAnchor | None) -> list[str]:
    """Collect text rendered on the plate or added by its footer stamp.

    Standard titles are PowerPoint overlays. For poster plates the generator
    uses the literal overlay, falls back to the title, and honors "none".
    Schema 6 has no separate corner-marking field. Declare it as a label or
    as part of the footer.
    """
    declared = [label.text for label in slide.labels]
    if anchor and anchor.composition == Composition.poster_theatrical:
        overlay = (slide.text_overlay or "").strip()
        title = overlay or slide.title
        if overlay.lower() != "none" and title.strip():
            declared.insert(0, title)
        if anchor.embedded_footer and anchor.embedded_footer.strip():
            declared.append(anchor.embedded_footer)
    return declared


def _match_fuzzy(
    expected: dict[str, deque[int]], unmatched_ocr: dict[str, list[OcrPosition]]
) -> set[OcrPosition]:
    """Consume declared occurrences in a maximum fuzzy matching."""
    # Score each spelling pair once and visit candidates in score order, with
    # ties broken by spelling and then by occurrence order.
    candidates: list[tuple[float, str, str]] = []
    fuzzy_ocr = [word for word in unmatched_ocr if len(word) >= MIN_FUZZY_LENGTH]
    for expected_word, occurrences in expected.items():
        if not occurrences or len(expected_word) < MIN_FUZZY_LENGTH:
            continue
        for ocr_word in fuzzy_ocr:
            matcher = SequenceMatcher(None, expected_word, ocr_word, autojunk=False)
            if matcher.real_quick_ratio() <= MATCH_RATIO:
                continue
            score = matcher.ratio()
            # A single substitution in a five-letter word reaches 0.80
            # and can conceal a different word, such as DRAFT for CRAFT.
            if score > MATCH_RATIO:
                candidates.append((-score, expected_word, ocr_word))
    neighbors: dict[str, list[str]] = defaultdict(list)
    for _, expected_word, ocr_word in sorted(candidates):
        neighbors[expected_word].append(ocr_word)

    matched_ocr: dict[OcrPosition, DeclarationOccurrence] = {}
    matched_expected: dict[DeclarationOccurrence, OcrPosition] = {}
    for word in neighbors:
        for index in range(len(expected[word])):
            pending = deque([(word, index)])
            parents: dict[OcrPosition, DeclarationOccurrence] = {}
            visited_words: set[str] = set()
            while pending:
                occurrence = pending.popleft()
                for ocr_word in neighbors[occurrence[0]]:
                    if ocr_word in visited_words:
                        continue
                    visited_words.add(ocr_word)
                    for position in unmatched_ocr[ocr_word]:
                        parents[position] = occurrence
                        if position in matched_ocr:
                            pending.append(matched_ocr[position])
                            continue

                        # Walk back from the free OCR token, reassigning each
                        # match along the path to gain one additional match.
                        free_position: OcrPosition | None = position
                        while free_position is not None:
                            owner = parents[free_position]
                            matched_ocr[free_position] = owner
                            previous = matched_expected.get(owner)
                            matched_expected[owner] = free_position
                            free_position = previous
                        pending.clear()
                        break
                    else:
                        continue
                    break

    for word, _ in matched_expected:
        expected[word].popleft()
    return set(matched_ocr)


def _fold_char(char: str) -> str:
    """Uppercase without accents, so OCR "CAFE" matches declared "Café"."""
    decomposed = unicodedata.normalize("NFKD", char)
    folded = "".join(c for c in decomposed if not unicodedata.combining(c)).upper()
    # A spacing accent such as "´" decomposes to a space: keep the character.
    return char if folded.isspace() and not char.isspace() else folded


def _fold(text: str) -> str:
    return "".join(_fold_char(char) for char in text)


def _is_punctuation(token: str) -> bool:
    return (
        len(token) == 1
        and unicodedata.category(token).startswith("P")
        and (token not in "%@#")
    )


def _declared_tokens(value: str) -> list[str]:
    tokens = _TEXT_TOKEN.findall(_fold(value))
    # A declaration of punctuation alone ("!!!") is still compared, and one
    # that folds to nothing (a lone combining mark) is compared as written.
    return [t for t in tokens if not _is_punctuation(t)] or tokens or value.split()


def _extra_fragments(
    word: str, tokens: list[re.Match[str]], indices: list[int]
) -> list[str]:
    if len(indices) == len(tokens):
        return [word]

    # Map offsets back to the original spelling, including characters whose
    # folded form expands or drops accents. Keep punctuation attached to unmatched runs.
    offsets = [index for index, char in enumerate(word) for _ in _fold_char(char)]
    fragments = []
    for _, run in groupby(enumerate(indices), key=lambda pair: pair[1] - pair[0]):
        token_indices = [index for _, index in run]
        first, last = token_indices[0], token_indices[-1]
        start = offsets[tokens[first].start()] if first else 0
        end = (
            offsets[tokens[last].end() - 1] + 1 if last + 1 < len(tokens) else len(word)
        )
        # A trailing combining mark folds to nothing but belongs to its letter.
        while end < len(word) and unicodedata.combining(word[end]):
            end += 1
        fragments.append(word[start:end])
    return fragments


def diff_text(
    declared: list[str], ocr_lines: list[str], licence: int = 0
) -> dict[str, list[str]]:
    """Match token occurrences and group undeclared text by OCR line."""
    expected: dict[str, deque[int]] = defaultdict(deque)
    for declaration_index, value in enumerate(declared):
        for token in _declared_tokens(value):
            expected[token].append(declaration_index)

    # Keep source words and token spans so extras retain their OCR spelling.
    lines = [
        [
            (
                word,
                list(_TEXT_TOKEN.finditer(_fold(word)))
                or list(_RAW_WORD.finditer(word)),
            )
            for word in line.split()
        ]
        for line in ocr_lines
    ]
    unmatched_ocr: dict[str, list[OcrPosition]] = defaultdict(list)
    for line_index, words in enumerate(lines):
        for word_index, (_, tokens) in enumerate(words):
            for token_index, token in enumerate(tokens):
                spelling = token[0]
                if expected.get(spelling):
                    expected[spelling].popleft()
                else:
                    unmatched_ocr[spelling].append(
                        (line_index, word_index, token_index)
                    )

    fuzzy_matches = _match_fuzzy(expected, unmatched_ocr)

    missing = {index for occurrences in expected.values() for index in occurrences}
    # Unmatched punctuation is OCR noise, not undeclared text.
    remaining = sorted(
        position
        for spelling, positions in unmatched_ocr.items()
        if not _is_punctuation(spelling)
        for position in positions
        if position not in fuzzy_matches
    )
    extra_words: dict[int, list[str]] = defaultdict(list)
    for (line_index, word_index), positions in groupby(remaining, key=lambda p: p[:2]):
        word, tokens = lines[line_index][word_index]
        # Cut fragments around words and symbols; punctuation stays attached.
        kept = [i for i, token in enumerate(tokens) if not _is_punctuation(token[0])]
        unmatched_indices = {token_index for _, _, token_index in positions}
        indices = [n for n, i in enumerate(kept) if i in unmatched_indices]
        extra_words[line_index].extend(
            _extra_fragments(word, [tokens[i] for i in kept], indices)
        )
    unmatched = [" ".join(words) for words in extra_words.values()]
    return {
        "misses": [value for i, value in enumerate(declared) if i in missing],
        "extras": unmatched[licence:],
        "licensed": unmatched[:licence],
    }


def _select_images(
    slides: dict[int, Slide], folder: Path, images: list[Path]
) -> list[tuple[int, Path]]:
    if images:
        selected = []
        for image in images:
            match = _IMAGE_NAME.fullmatch(image.name)
            if not match or int(match[1]) not in slides:
                raise ReviewError(
                    f"{image} does not name a slide illustration declared in the outline. "
                    "Pass a slide-NN or slide-NN-vM image for an illustrated slide."
                )
            selected.append((int(match[1]), image))
        return selected

    if not slides:
        raise ReviewError("The outline has no illustrated slides to review.")
    selected = []
    for n in slides:
        stem = f"slide-{n:02d}"
        matches = sorted(
            p
            for p in folder.glob(f"{stem}.*")
            if _IMAGE_NAME.fullmatch(p.name) and p.is_file()
        )
        if len(matches) != 1:
            raise ReviewError(
                f"Expected one base image for slide {n} in {folder}, found {len(matches)}. "
                "Generate the missing image or pass the image paths to review explicitly."
            )
        selected.append((n, matches[0]))
    return selected


def _scan(swift: str, script: Path, images: list[Path]) -> list[list[str] | str]:
    result = subprocess.run(
        [swift, str(script), *map(str, images)], capture_output=True, text=True
    )
    if result.returncode:
        raise ReviewError(
            f"Apple Vision OCR exited {result.returncode}. "
            f"Check the Swift toolchain and retry. {result.stderr.strip()}"
        )
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr)
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or len(rows) != len(images):
        raise ReviewError(
            "Apple Vision returned an invalid OCR batch. Retry the review."
        )
    detections: list[list[str] | str] = []
    for row in rows:
        if isinstance(row, dict):
            error = row.get("error")
            if isinstance(error, str):
                detections.append(error)
                continue
            lines = row.get("lines")
            if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
                detections.append(lines)
                continue
        raise ReviewError("Apple Vision returned an invalid OCR row. Retry the review.")
    return detections


def _review(outline_path: Path, images: list[Path], swift: str) -> int:
    require_current_outline(outline_path)
    outline = load_outline_partial(outline_path)
    slides = {slide.n: slide for slide in outline.slides if slide.image_prompt}
    selected = _select_images(slides, outline_path.parent / "illustrations", images)
    stamp = stamp_spec(outline.style_anchor)
    reports = []
    with TemporaryDirectory(prefix="illustration-ocr-") as work_dir:
        work = Path(work_dir)
        # Like shorts_plan.vision_script, copy to a runnable .swift filename
        # in the work folder. The package stays read-only.
        script = work / "illustration-ocr.swift"
        shutil.copyfile(Path(__file__).with_name(script.name), script)
        inputs: list[Path] = []
        pending = []
        for n, image in selected:
            report: dict[str, Any] = {
                "slide": n,
                "image": str(image),
                "misses": [],
                "extras": [],
                "licensed": [],
            }
            reports.append(report)
            try:
                source = (
                    stamp_footer_file(image, work / str(len(reports)), *stamp)
                    if stamp
                    else image
                )
            except (FooterStampError, OSError) as exc:
                report["error"] = f"Cannot stamp the review image: {exc}"
                continue
            pending.append(report)
            inputs.append(source)

        for report, detection in zip(
            pending, _scan(swift, script, inputs) if inputs else []
        ):
            if isinstance(detection, str):
                report["error"] = detection
                continue
            slide = slides[report["slide"]]
            report.update(
                diff_text(
                    _declared_text(slide, outline.style_anchor),
                    detection,
                    slide.label_licence or 0,
                )
            )

    print(json.dumps(reports, ensure_ascii=False))
    if any("error" in report for report in reports):
        for report in reports:
            if "error" in report:
                print(
                    f"ERROR: {report['image']}: {report['error']}. "
                    "Check the image and regenerate it if needed.",
                    file=sys.stderr,
                )
        return 2
    return int(any(report["misses"] or report["extras"] for report in reports))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outline", type=Path, help="Path to outline.yaml")
    parser.add_argument("images", type=Path, nargs="*")
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        print(
            "ERROR: Illustration OCR needs Apple Vision. Run on macOS.", file=sys.stderr
        )
        return 2
    swift = shutil.which("swift")
    if not swift:
        print(
            "ERROR: Swift is unavailable. Install the macOS command line tools with xcode-select --install.",
            file=sys.stderr,
        )
        return 2
    try:
        return _review(args.outline, args.images, swift)
    except OutlineVersionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
    except (ValidationError, yaml.YAMLError) as exc:
        print(f"ERROR: Fix the outline at {args.outline}: {exc}", file=sys.stderr)
    except json.JSONDecodeError as exc:
        print(
            f"ERROR: Apple Vision returned invalid JSON. Retry the review: {exc}",
            file=sys.stderr,
        )
    except (OSError, ReviewError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
