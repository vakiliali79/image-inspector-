"""Score benchmark runner outputs: CER/WER, output order, latency, peak RSS.

Usage::

    python -m tools.ocr_bench.score SET_DIR RESULT.json [RESULT.json ...] [--json OUT.json]

Text comparison:
- ``raw``: engine output vs ground truth, code point by code point (only whitespace runs
  are collapsed to one space; lines are joined with ``\\n`` in the engine's order).
- ``norm``: what ``text_norm`` does: rule N1 (Persian/Arabic-Indic digits -> ASCII) and
  rule N5 (remove the bidi marks LRM/RLM/ALM that an engine inserts), on both sides.
- ``n4``: ``norm`` plus rule N4 (Arabic Yeh/Kaf -> Persian Yeh/Kaf; default off in the
  product, diagnostic here for Arabic-trained models).
- ``nozwnj``: like ``norm``, and ZWNJ is treated as a space on both sides (diagnostic:
  shows how much of the error is only ZWNJ).
"""

import argparse
import json
import re
import statistics
from pathlib import Path
from typing import Any

ZWNJ = chr(0x200C)
_DIGITS = {**{0x06F0 + i: 0x30 + i for i in range(10)}, **{0x0660 + i: 0x30 + i for i in range(10)}}


def levenshtein(a: list[str] | str, b: list[str] | str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def clean(text: str) -> str:
    return "\n".join(
        re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n") if line.strip()
    )


_MARKS = {0x200E: None, 0x200F: None, 0x061C: None}
_N4 = {0x064A: 0x06CC, 0x0643: 0x06A9}


def variant(text: str, kind: str) -> str:
    if kind in ("norm", "nozwnj", "n4"):
        text = clean(text.translate(_DIGITS).translate(_MARKS))
    if kind == "n4":
        text = text.translate(_N4)
    if kind == "nozwnj":
        text = clean(text.replace(ZWNJ, " "))
    return text


def page_errors(ref: str, hyp: str) -> tuple[int, int, int, int]:
    return levenshtein(ref, hyp), len(ref), levenshtein(ref.split(), hyp.split()), len(ref.split())


def score(set_dir: Path, result_path: Path) -> dict[str, Any]:
    manifest = json.loads((set_dir / "manifest.json").read_text(encoding="utf-8"))
    items = {item["file"]: item for item in manifest["items"]}
    data = json.loads(result_path.read_text(encoding="utf-8"))
    buckets: dict[str, list[int]] = {}
    order_total = order_ok = order_norm = 0
    order_fail: list[dict[str, str]] = []
    latencies: dict[str, list[float]] = {}
    for res in data["results"]:
        item = items[res["file"]]
        ref = clean("\n".join(item["lines"]))
        hyp = clean("\n".join(line["text"] for line in res["lines"]))
        if item["set"] == "order":
            order_total += 1
            if variant(hyp, "norm") == variant(ref, "norm"):
                order_norm += 1
            if hyp == ref:
                order_ok += 1
            else:
                order_fail.append({"file": item["file"], "ref": ref, "hyp": hyp})
            continue
        latencies.setdefault(item["set"], []).append(res["ms"])
        for kind in ("raw", "norm", "nozwnj", "n4"):
            c, n, w, wn = page_errors(variant(ref, kind), variant(hyp, kind))
            key = f"{item['set']}|{item['script']}|{kind}"
            acc = buckets.setdefault(key, [0, 0, 0, 0])
            acc[0] += c
            acc[1] += n
            acc[2] += w
            acc[3] += wn
    metrics = {k: {"cer": v[0] / v[1], "wer": v[2] / v[3]} for k, v in buckets.items()}
    all_ms = [ms for values in latencies.values() for ms in values]
    q = statistics.quantiles(all_ms, n=20)
    return {
        "engine": data["engine"],
        "metrics": metrics,
        "order": {
            "passed": order_ok,
            "passed_norm": order_norm,
            "total": order_total,
            "failures": order_fail,
        },
        "latency_ms": {
            "p50": statistics.median(all_ms),
            "p95": q[18],
            "mean": statistics.fmean(all_ms),
        },
        "peak_rss_mib": max(data["peak_rss_kib_self"], data["peak_rss_kib_children"]) / 1024,
        "peak_rss_kib_self": data["peak_rss_kib_self"],
        "peak_rss_kib_children": data["peak_rss_kib_children"],
    }


def markdown(scores: list[dict[str, Any]], kind: str) -> str:
    cols = [
        ("clean", "persian"),
        ("clean", "english"),
        ("clean", "mixed"),
        ("degraded", "persian"),
        ("degraded", "english"),
        ("degraded", "mixed"),
    ]
    head = (
        "| Engine | "
        + " | ".join(f"{s} {sc} CER / WER" for s, sc in cols)
        + " | order | p50 ms | p95 ms | peak RSS MiB |"
    )
    rows = [head, "|" + "---|" * (len(cols) + 5)]
    for s in scores:
        cells = []
        for st, sc in cols:
            m = s["metrics"].get(f"{st}|{sc}|{kind}")
            cells.append(f"{m['cer']:.1%} / {m['wer']:.1%}" if m else "-")
        rows.append(
            f"| {s['engine']} | "
            + " | ".join(cells)
            + f" | {s['order']['passed']}/{s['order']['total']} raw,"
            f" {s['order']['passed_norm']}/{s['order']['total']} norm"
            f" | {s['latency_ms']['p50']:.0f} | {s['latency_ms']['p95']:.0f}"
            f" | {s['peak_rss_mib']:.0f} |"
        )
    return "\n".join(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("set_dir", type=Path)
    parser.add_argument("results", type=Path, nargs="+")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    scores = [score(args.set_dir, path) for path in args.results]
    for kind in ("raw", "norm", "n4", "nozwnj"):
        print(f"\n### {kind}\n")
        print(markdown(scores, kind))
    if args.json:
        args.json.write_text(json.dumps(scores, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
