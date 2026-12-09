"""Word accuracy per confidence tier on the benchmark set (descriptive, not calibration).

Usage::

    python -m tools.ocr_bench.tier_accuracy SET_DIR --lib LIB --tessdata DIR [--json OUT]

Runs the product engine (default configuration, as shipped) on every image of the set.
For each image, the product's words (``text_norm``, in reading order) are aligned with the
ground-truth words (normalised with the same default rules) by a word-level edit-distance
alignment. A product word is *correct* only if it is aligned to an identical ground-truth
word (exact code points, ZWNJ included); substituted and inserted words are incorrect.
Ground-truth words the product did not output at all (deletions) have no tier and are
counted separately.

The result describes how often words in each tier were exactly right **on this small
synthetic set**. It is not a calibration of Tesseract's confidence, and the rates must
not be read as probabilities for other images.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from PIL import Image

from image_inspector.ocr.engine import OcrConfig, TesseractOcr
from image_inspector.ocr.normalize import NormalizationConfig, normalize

TIERS = ("confident", "low", "unreadable")


def align(hyp: list[str], ref: list[str]) -> tuple[list[bool], int]:
    """Per hypothesis word: aligned to an identical reference word? Plus deletions."""
    n, m = len(hyp), len(ref)
    dist = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        dist[i][0] = i
    for j in range(m + 1):
        dist[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            same = hyp[i - 1] == ref[j - 1]
            dist[i][j] = min(
                dist[i - 1][j - 1] + (0 if same else 1), dist[i - 1][j] + 1, dist[i][j - 1] + 1
            )
    correct = [False] * n
    deletions = 0
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and hyp[i - 1] == ref[j - 1] and dist[i][j] == dist[i - 1][j - 1]:
            correct[i - 1] = True
            i, j = i - 1, j - 1
        elif i > 0 and j > 0 and dist[i][j] == dist[i - 1][j - 1] + 1:
            i, j = i - 1, j - 1  # substitution
        elif i > 0 and dist[i][j] == dist[i - 1][j] + 1:
            i -= 1  # inserted word
        else:
            deletions += 1
            j -= 1
    return correct, deletions


def category(item: dict[str, Any]) -> str:
    name = str(item["file"])
    if name.startswith("order_"):
        return "order"
    return f"{item['set']}_{item['script']}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("set_dir", type=Path)
    parser.add_argument("--lib", type=Path, required=True)
    parser.add_argument("--tessdata", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    engine = TesseractOcr(OcrConfig(tesseract_lib=args.lib, tessdata_dir=args.tessdata))
    norm = NormalizationConfig()
    manifest = json.loads((args.set_dir / "manifest.json").read_text(encoding="utf-8"))

    counts: Counter[tuple[str, str, bool]] = Counter()  # (category, tier, correct)
    disputed: Counter[tuple[str, bool]] = Counter()  # (tier, correct) of disputed words
    digit_words: Counter[tuple[str, bool]] = Counter()  # (tier, correct) of digit words
    deletions: Counter[str] = Counter()
    ref_words: Counter[str] = Counter()
    images: Counter[str] = Counter()
    for item in manifest["items"]:
        with Image.open(args.set_dir / item["file"]) as im:
            result = engine.recognise(im.convert("RGB"))
        words = [w for line in result.lines for w in line.words]
        ref = " ".join(normalize(t, norm)[0] for t in item["lines"]).split()
        correct, missing = align([w.text_norm for w in words], ref)
        cat = category(item)
        images[cat] += 1
        ref_words[cat] += len(ref)
        deletions[cat] += missing
        for w, ok in zip(words, correct, strict=True):
            counts[(cat, w.tier, ok)] += 1
            if w.disputed:
                disputed[(w.tier, ok)] += 1
            if any(ch.isdigit() for ch in w.text_norm):
                digit_words[(w.tier, ok)] += 1

    cats = sorted(images)
    rows: list[dict[str, Any]] = []
    for cat in [*cats, "all"]:
        sel = cats if cat == "all" else [cat]
        row: dict[str, Any] = {
            "category": cat,
            "images": sum(images[c] for c in sel),
            "reference_words": sum(ref_words[c] for c in sel),
            "missed_reference_words": sum(deletions[c] for c in sel),
        }
        for tier in TIERS:
            ok = sum(counts[(c, tier, True)] for c in sel)
            bad = sum(counts[(c, tier, False)] for c in sel)
            row[tier] = {"words": ok + bad, "correct": ok}
        rows.append(row)

    def cell(entry: dict[str, int]) -> str:
        if not entry["words"]:
            return "0 words"
        rate = 100 * entry["correct"] / entry["words"]
        return f"{entry['correct']}/{entry['words']} ({rate:.1f}%)"

    print("| Category | Images | Reference words | Missed | confident | low | unreadable |")
    print("|---|---|---|---|---|---|---|")
    for row in rows:
        print(
            f"| {row['category']} | {row['images']} | {row['reference_words']} | "
            f"{row['missed_reference_words']} | " + " | ".join(cell(row[t]) for t in TIERS) + " |"
        )
    for label, counter in (("words with digits", digit_words), ("disputed words", disputed)):
        parts = [
            f"{t}: {counter[(t, True)]}/{counter[(t, True)] + counter[(t, False)]} correct"
            for t in TIERS
        ]
        print(f"\n{label}: " + "; ".join(parts))
    if args.json:
        args.json.write_text(
            json.dumps(
                {
                    "rows": rows,
                    "digit_words": {f"{t}|{ok}": n for (t, ok), n in digit_words.items()},
                    "disputed": {f"{t}|{ok}": n for (t, ok), n in disputed.items()},
                },
                indent=1,
            ),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
