# Third-Party Licences

Inventory as of Phase 1 (2026-12-07). Versions are the exact pins in `uv.lock`,
`requirements.lock` (runtime) and `requirements-dev.lock` (development). Licences are taken
from each installed distribution's own package metadata (`License-Expression`, `License`
or licence classifier), cross-checked against its bundled licence file name. Source for
every Python package: the Python Package Index, `https://pypi.org/project/<name>/<version>/`.
Installs are hash-verified (`--require-hashes` in Docker, `uv.lock` hashes locally).

No OCR engine, model runtime, ML framework, image-processing library or model weights are
included in Phase 1.

## Runtime dependencies (shipped in the Docker runtime image)

| Package | Version | Licence | Required by |
|---|---|---|---|
| pydantic | 2.14.4 | MIT | direct |
| pydantic-settings | 2.16.4 | MIT | direct |
| pydantic-core | 2.50.5 | MIT | pydantic |
| annotated-types | 0.8.0 | MIT | pydantic |
| typing-extensions | 4.16.0 | PSF-2.0 | pydantic, pydantic-core |
| typing-inspection | 0.4.5 | MIT | pydantic, pydantic-settings |
| python-dotenv | 1.2.4 | BSD-3-Clause | pydantic-settings (the application does not load `.env` files itself) |

## Development dependencies (local tooling and the `test` Docker stage only; not in the runtime image)

| Package | Version | Licence | Purpose |
|---|---|---|---|
| pytest | 9.2.0 | MIT | test runner |
| pytest-cov | 7.1.0 | MIT | coverage plugin |
| coverage | 7.18.0 | Apache-2.0 | coverage measurement |
| hypothesis | 6.170.32 | MPL-2.0 | property-based tests |
| ruff | 0.17.6 | MIT | lint and format |
| mypy | 2.4.1 | MIT | static type checking |
| mypy-extensions | 1.2.0 | MIT | mypy |
| ast-serialize | 0.13.1 | MIT | mypy |
| librt | 0.17.0 | MIT | mypy |
| pathspec | 1.1.1 | MPL-2.0 | mypy |
| iniconfig | 2.3.1 | MIT | pytest |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | pytest |
| pluggy | 1.7.0 | MIT | pytest |
| pygments | 2.21.0 | BSD-2-Clause | pytest |
| sortedcontainers | 2.4.0 | Apache-2.0 | hypothesis |

MPL-2.0 (hypothesis, pathspec) is a file-level copyleft licence. Both packages are
development tools only: they are used unmodified, are not distributed in the runtime image,
and are not imported by application code.

## Base image and system components

| Component | Version | Licence | Source |
|---|---|---|---|
| Docker base image `python:3.12-slim-bookworm` | digest `sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64` (CPython 3.12.16 at pull time) | CPython: PSF-2.0; Debian bookworm packages: various free-software licences (see `/usr/share/doc/*/copyright` in the image) | Docker Hub official image `python` |

## OCR runtime candidates: Python 3.12 wheel availability (Phase 1 check; nothing installed)

Phase 1 acceptance requires checking cp312 wheel availability for the OCR runtime
candidates. The VPS CPU architecture is **not yet known**, so both x86_64 and aarch64 were
checked. Source: PyPI JSON metadata (`https://pypi.org/pypi/<name>/json`) and the Debian
sources API (`https://sources.debian.org/api/src/tesseract/`), read on 2026-12-07. No
package was downloaded or installed, and no model was fetched.

| Candidate | Latest version | Linux cp312 wheel (or pure Python) | Licence per PyPI metadata (to be verified in Phase 3) |
|---|---|---|---|
| onnxruntime | 1.32.0 | x86_64 **yes** (`manylinux_2_28_x86_64`), aarch64 **yes** (`manylinux_2_28_aarch64`) | MIT |
| paddlepaddle | 3.3.1 | x86_64 **yes** (`manylinux1_x86_64`), aarch64 **no wheel on PyPI** | Apache-2.0 |
| paddleocr | 3.8.0 | pure Python (`py3-none-any`); needs paddlepaddle | Apache-2.0 |
| rapidocr | 3.10.0 | pure Python (`py3-none-any`); runs on onnxruntime | Apache-2.0 |
| rapidocr-onnxruntime | 1.4.4 (last release 2025-01-17; `requires_python <3.13`) | pure Python | Apache-2.0 |
| pytesseract (wrapper) | 0.3.13 | pure Python; needs the Tesseract binary | Apache-2.0 |
| Tesseract engine (Debian package `tesseract-ocr`) | 5.3.0-2 in bookworm | system package, not a wheel | to verify in Phase 3 |
| easyocr (low priority, TD-03) | 1.7.2 | pure Python; needs PyTorch | Apache-2.0 |

Consequences for later phases (no decision is taken here):
- On an **aarch64** VPS, PaddlePaddle has no PyPI cp312 wheel. The PaddleOCR candidate
  would need another source or would drop out. RapidOCR/ONNX Runtime and Tesseract remain
  available.
- `rapidocr-onnxruntime` is an older package line. The maintained package is `rapidocr`.
- These are **package** licences from metadata. Model file licences, usage restrictions and
  redistribution terms are separate and must be verified per model file in Phase 3 (TD-17).
