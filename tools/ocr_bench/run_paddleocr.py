"""PaddleOCR (PaddlePaddle runtime) runner: the official pipeline, with its own
visual-to-logical post-processing for Arabic-script models."""

import argparse
import os
import sys
from pathlib import Path

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from paddleocr import PaddleOCR

from tools.ocr_bench.common import Line, run_all

parser = argparse.ArgumentParser()
parser.add_argument("set_dir", type=Path)
parser.add_argument("out", type=Path)
parser.add_argument("--det", default="PP-OCRv5_server_det")
parser.add_argument("--rec", default="arabic_PP-OCRv5_mobile_rec")
parser.add_argument("--name", default="paddleocr")
args = parser.parse_args()
ocr = PaddleOCR(
    text_detection_model_name=args.det,
    text_recognition_model_name=args.rec,
    use_doc_orientation_classify=False,
    use_doc_unwarping=False,
    use_textline_orientation=False,
    enable_mkldnn=False,
    cpu_threads=1,
)


def recognise(path: Path) -> list[Line]:
    r = ocr.predict(str(path))[0]
    return [
        {"text": t, "conf": float(s), "box": [[float(x), float(y)] for x, y in b]}
        for t, s, b in zip(
            r["rec_texts"],
            r["rec_scores"],
            [p.tolist() if hasattr(p, "tolist") else p for p in r["rec_polys"]],
            strict=True,
        )
    ]


run_all(args.set_dir, args.out, args.name, recognise, warmup=args.set_dir / "clean_fa_00.png")
