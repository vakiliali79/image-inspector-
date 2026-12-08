"""RapidOCR (ONNX Runtime) runner. Run with the interpreter of a venv that has rapidocr."""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from rapidocr import RapidOCR

from tools.ocr_bench.common import Line, run_all

parser = argparse.ArgumentParser()
parser.add_argument("set_dir", type=Path)
parser.add_argument("out", type=Path)
parser.add_argument("--det", type=Path, required=True)
parser.add_argument("--rec", type=Path, required=True)
parser.add_argument("--cls", type=Path)
parser.add_argument("--threads", type=int, default=1)
parser.add_argument("--name", default="rapidocr")
parser.add_argument(
    "--arabic-postprocess",
    action="store_true",
    help="emulate PaddleOCR's Arabic post-processing: reverse each recognised segment "
    "keeping [a-zA-Z0-9 :*./%%+-] runs, then group segments into lines right to left",
)
args = parser.parse_args()

params = {
    "Global.log_level": "error",
    "Global.use_cls": args.cls is not None,
    "Det.model_path": str(args.det),
    "Rec.model_path": str(args.rec),
    "EngineConfig.onnxruntime.intra_op_num_threads": args.threads,
    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
}
if args.cls is not None:
    params["Cls.model_path"] = str(args.cls)
engine = RapidOCR(params=params)


_KEEP = re.compile(r"[a-zA-Z0-9 :*./%+-]")


def paddle_pred_reverse(pred: str) -> str:
    """Copy of PaddleOCR's ``BaseRecLabelDecode.pred_reverse`` (Apache-2.0)."""
    out: list[str] = []
    current = ""
    for c in pred:
        if not _KEEP.search(c):
            if current:
                out.append(current)
            out.append(c)
            current = ""
        else:
            current += c
    if current:
        out.append(current)
    return "".join(out[::-1])


def group_rtl(segments: list[Line]) -> list[Line]:
    rows: list[list[Line]] = []
    for seg in sorted(segments, key=lambda s: min(p[1] for p in s["box"])):
        y0, y1 = min(p[1] for p in seg["box"]), max(p[1] for p in seg["box"])
        for row in rows:
            r0 = min(p[1] for s in row for p in s["box"])
            r1 = max(p[1] for s in row for p in s["box"])
            if min(y1, r1) - max(y0, r0) > 0.5 * min(y1 - y0, r1 - r0):
                row.append(seg)
                break
        else:
            rows.append([seg])
    lines: list[Line] = []
    for row in rows:
        row.sort(key=lambda s: -max(p[0] for p in s["box"]))
        text = " ".join(s["text"] for s in row)
        conf = sum(s["conf"] * len(s["text"]) for s in row) / max(
            1, sum(len(s["text"]) for s in row)
        )
        pts = [p for s in row for p in s["box"]]
        x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
        x1, y1 = max(p[0] for p in pts), max(p[1] for p in pts)
        lines.append({"text": text, "conf": conf, "box": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]})
    return lines


def recognise(path: Path) -> list[Line]:
    result = engine(str(path))
    if result.txts is None:
        return []
    segments: list[Line] = [
        {"text": t, "conf": float(s), "box": [[float(x), float(y)] for x, y in b]}
        for t, s, b in zip(result.txts, result.scores, result.boxes, strict=True)
    ]
    if args.arabic_postprocess:
        for seg in segments:
            seg["text"] = paddle_pred_reverse(seg["text"])
        return group_rtl(segments)
    return segments


run_all(args.set_dir, args.out, args.name, recognise, warmup=args.set_dir / "clean_fa_00.png")
