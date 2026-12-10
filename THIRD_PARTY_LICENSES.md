# Third-Party Licences

Inventory as of Phase 7 (2026-12-09; Phase 3 on 2026-12-08; first written in Phase 1 on 2026-12-07). Versions are the exact pins in `uv.lock`,
`requirements.lock` (runtime) and `requirements-dev.lock` (development). Licences are taken
from each installed distribution's own package metadata (`License-Expression`, `License`
or licence classifier), cross-checked against its bundled licence file name. Source for
every Python package: the Python Package Index, `https://pypi.org/project/<name>/<version>/`.
Installs are hash-verified (`--require-hashes` in Docker, `uv.lock` hashes locally).

Phase 2 adds the Telegram framework (aiogram and its HTTP stack) and Pillow (image
decoding and sanitisation). **DeepSeek migration (2026-12-09):** the OCR engine
(Tesseract, Leptonica) and its model files are no longer built or shipped; the sections on
them below are kept as history. `aiohttp` is now also a direct dependency (the DeepSeek
API client). No ML framework and no model file is included.

External service (not a shipped component): the **DeepSeek API** (`deepseek-flash`, https://api.deepseek.com)
processes every image under DeepSeek's own terms of service. Its API guides state no data
retention or training policy; the owner must review DeepSeek's terms and privacy policy.

**Phase 7 (2026-12-09):** `cryptography` added for encryption at rest, with `cffi` and
`pycparser`; `pip-audit` added as a development tool with its dependencies. Licences read
from each distribution's metadata; all are on or compatible with the NFR-LIC-02 list
(MIT-0 is MIT without the attribution condition; PSF-2.0 as below). The `cryptography`
wheel bundles a statically linked OpenSSL 3 (Apache-2.0). No GPL/AGPL component.

**Phase 13 (2026-12-10):** `playwright` added as a development tool (browser tests of the
Mini App) with `greenlet` and `pyee`; licences read from each distribution's metadata. The
Mini App frontend ships one third-party file, the Vazirmatn font subset (SIL OFL 1.1), and
deliberately does not ship Telegram's Mini App script (no licence statement): see
`docs/THIRD_PARTY.md`.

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
| aiogram | 3.34.0 | MIT | direct (Phase 2: Telegram Bot API framework) |
| pillow | 13.0.0 | MIT-CMU (an HPND-style permissive licence) | direct (Phase 2: image decoding; bundled native libraries below) |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT (vendored llhttp parser: MIT) | direct (DeepSeek API client) and aiogram |
| aiofiles | 25.1.0 | Apache-2.0 | aiogram |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 | aiohttp |
| aiosignal | 1.4.0 | Apache-2.0 | aiohttp |
| attrs | 26.1.0 | MIT | aiohttp |
| frozenlist | 1.8.0 | Apache-2.0 | aiohttp, aiosignal |
| multidict | 7.2.1 | Apache-2.0 | aiohttp, yarl |
| propcache | 0.5.4 | Apache-2.0 | aiohttp, yarl |
| yarl | 1.25.1 | Apache-2.0 | aiohttp |
| idna | 3.21 | BSD-3-Clause | yarl |
| magic-filter | 1.0.12 | MIT | aiogram |
| certifi | 2026.11.20 | **MPL-2.0** | aiogram (CA bundle for HTTPS to the Telegram Bot API) |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | direct (Phase 7: AES-256-GCM, HMAC; used under Apache-2.0) |
| cffi | 2.1.1 | MIT-0 | cryptography |
| pycparser | 3.12 | BSD-3-Clause | cffi |

### Licences outside the NFR-LIC-02 list

NFR-LIC-02 lists Apache-2.0, MIT, BSD and HPND as the accepted runtime licences.

- **certifi (MPL-2.0)** is a runtime dependency of aiogram. MPL-2.0 is a *file-level*
  weak copyleft licence: obligations apply only to modified MPL-covered files. certifi is
  used unmodified (it ships Mozilla's CA bundle as a data file plus a small loader), so no
  source-disclosure obligation arises from use or redistribution of the unmodified
  package. It is not GPL/AGPL. **The owner explicitly approved certifi under MPL-2.0 in
  the Phase 2 review.**
- **aiohappyeyeballs (PSF-2.0)** is permissive. PSF-2.0 was already present in Phase 1
  (typing-extensions) and is the licence of CPython itself.

### Native libraries bundled in the Pillow wheel (`pillow.libs/`, manylinux x86_64)

Licence texts are in Pillow's bundled `LICENSE` file (`pillow-13.0.0.dist-info/licenses/`),
which was read for this table. Library versions are from the shared-object file names.

| Library | Version (from file name) | Licence (per Pillow's LICENSE file) | Used by this project |
|---|---|---|---|
| libjpeg (libjpeg-turbo) | 62.4.0 ABI | IJG + BSD-3-Clause + zlib | yes (JPEG) |
| libpng16 | 16.58.0 | libpng licence (permissive) | yes (PNG) |
| libwebp, libwebpdemux, libwebpmux, libsharpyuv | 7.2.0 / 2.0.17 / 3.1.2 / 0.1.2 | BSD-3-Clause | yes (WEBP) |
| libtiff | 6.3.0 | libtiff licence (BSD-like) | yes (TIFF) |
| liblzma (XZ Utils) | 5.8.4 | 0BSD / public domain | via libtiff |
| libzstd | 1.5.7 | BSD-3-Clause (dual BSD/GPLv2; used under BSD) | via libtiff |
| lcms2 | 2.0.19 | MIT | loaded by Pillow |
| openjpeg (libopenjp2) | 2.5.4 | BSD-2-Clause | not used (JPEG 2000 is not an allowed format) |
| libavif (with AOM and dav1d codecs per the LICENSE file) | 16.4.2 | BSD-2-Clause (AOM: BSD-2-Clause plus the AOM patent licence) | not used (AVIF is not an allowed format) |
| freetype | 6.20.6 | dual FreeType License (FTL) / GPLv2; the FTL applies here | not used (no text rendering) |
| harfbuzz | 0.61450.0 | "Old MIT" | not used |
| brotli (common, dec) | 1.2.0 | MIT | via freetype (WOFF2) |
| libxcb, libXau | 1.1.0 / 6.0.0 | MIT/X11 | not used (no screen grab) |

`Image.open` is called with an explicit list of allowed formats (JPEG, PNG, WEBP, BMP,
TIFF), so the AVIF and JPEG 2000 decoders are never invoked on user files. The libavif
section of Pillow's LICENSE file also lists contributor components (for example a
gdk-pixbuf plugin) that are not part of the compiled library; whether any of them is
compiled into the wheel was **not verified** beyond reading that file.

## Development dependencies (local tooling and the `test` Docker stage only; not in the runtime image)

| Package | Version | Licence | Purpose |
|---|---|---|---|
| pytest | 9.2.0 | MIT | test runner |
| pip-audit | 2.10.1 | Apache-2.0 | dependency vulnerability audit (Phase 7) |
| boolean-py | 5.0 | BSD-2-Clause | pip-audit (via license-expression) |
| cachecontrol | 0.15.0 | Apache-2.0 | pip-audit |
| charset-normalizer | 3.5.3 | MIT | requests |
| cyclonedx-python-lib | 9.1.0 | Apache-2.0 | pip-audit |
| defusedxml | 0.7.1 | PSF-2.0 | cyclonedx-python-lib |
| filelock | 4.4.1 | MIT | cachecontrol |
| license-expression | 30.4.4 | Apache-2.0 | cyclonedx-python-lib |
| markdown-it-py | 4.3.0 | MIT | rich |
| mdurl | 0.1.2 | MIT | markdown-it-py |
| msgpack | 1.2.4 | Apache-2.0 | cachecontrol |
| packageurl-python | 0.17.6 | MIT | cyclonedx-python-lib |
| pip | 26.3 | MIT | pip-api |
| pip-api | 0.0.35 | Apache-2.0 | pip-audit |
| pip-requirements-parser | 32.0.1 | MIT | pip-audit |
| platformdirs | 4.14.10 | MIT | pip-audit |
| py-serializable | 2.2.0 | Apache-2.0 | cyclonedx-python-lib |
| pyparsing | 3.3.3 | MIT | pip-requirements-parser |
| requests | 2.34.2 | Apache-2.0 | pip-audit |
| rich | 15.0.0 | MIT | pip-audit |
| tomli | 2.5.0 | MIT | pip-audit |
| tomli-w | 1.2.0 | MIT | pip-audit |
| urllib3 | 2.8.0 | MIT | requests |
| pytest-cov | 7.1.0 | MIT | coverage plugin |
| pytest-asyncio | 1.5.0 | Apache-2.0 | asyncio tests (Phase 2) |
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
| playwright | 1.63.0 | Apache-2.0 | Mini App browser tests (Phase 13); drives the preinstalled Chromium |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | playwright |
| pyee | 13.0.1 | MIT | playwright |

MPL-2.0 (hypothesis, pathspec) is a file-level copyleft licence. Both packages are
development tools only: they are used unmodified, are not distributed in the runtime image,
and are not imported by application code.

## OCR engine and models (Phase 3; RETIRED, no longer shipped)

Every file is listed with its URL, size and SHA-256 in `models/MANIFEST.json`; the Docker
build fails on any mismatch. Licences were read from the files shipped with each release.
The licence texts are shipped in the runtime image: `/opt/tesseract/licenses/`
(Tesseract `LICENSE`, Leptonica `leptonica-license.txt`) and `/opt/tesseract/tessdata/LICENSE`.

| Component | Version | Licence | Source | Notes |
|---|---|---|---|---|
| Tesseract OCR (`libtesseract.so.5.3.4`) | 5.3.4 | Apache-2.0 | `tesseract_5.3.4.orig.tar.gz` (Debian copy of the upstream release), snapshot.debian.org | Built with `docker/build_tesseract.sh`: no image codecs, no libcurl, no libarchive, no OpenMP, no training tools |
| Leptonica (`libleptonica.so.6`) | 1.86.0 | BSD-2-Clause (Leptonica licence) | `leptonlib_1.86.0.orig.tar.gz`, snapshot.debian.org | Built with zlib, PNG, GIF, JPEG, TIFF, WebP and OpenJPEG support **disabled**, so no codec library is linked; in particular no libtiff and therefore no GPL-2+ JBIG-KIT |
| `fas.traineddata` | tessdata_fast 4.1.0 | Apache-2.0 | github.com/tesseract-ocr/tessdata_fast | Persian LSTM model |
| `eng.traineddata` | tessdata_fast 4.1.0 | Apache-2.0 | github.com/tesseract-ocr/tessdata_fast | English LSTM model |
| `osd.traineddata` | tessdata 4.1.0 | Apache-2.0 | github.com/tesseract-ocr/tessdata | Orientation and script detection |
| tessdata `LICENSE` | 4.1.0 | Apache-2.0 (text) | github.com/tesseract-ocr/tessdata_fast | Shipped next to the models in `/opt/tesseract/tessdata` |

Runtime linkage of the built libraries: `libstdc++.so.6`, `libgcc_s.so.1`, `libm`, `libc`
from the base image (GCC libraries under GPL-3.0 **with the GCC Runtime Library
Exception**, which permits use by non-GPL programs; glibc LGPL-2.1+). Nothing else.

Build-only tools in the `tesseract` Docker stage (not in the runtime image): Debian
bookworm `g++`, `cmake`, `ninja-build`, `pkg-config` (GPL/BSD-family licences; used only
to compile).

Rejected in Phase 3 for licence reasons: the Debian/Ubuntu `tesseract-ocr` package and the
`tesserocr` wheel, because their libtiff links JBIG-KIT (GPL-2+), which NFR-LIC-02 forbids at
runtime. Benchmarked but not shipped (no licence obstacle; rejected on accuracy and
memory, PHASE_3.md §3): paddleocr 3.8.0, paddlepaddle 3.3.1, paddlex 3.8.0, rapidocr
3.10.1, onnxruntime 1.32.0 and the PP-OCRv5/v4 ONNX models (Apache-2.0).

Benchmark fonts (development only, not in any image): Vazirmatn, Noto Naskh Arabic, Noto
Sans Arabic, DejaVu Sans (SIL OFL 1.1 / Bitstream Vera-derived free licence), from the
Ubuntu packages `fonts-vazirmatn`, `fonts-noto-core`, `fonts-dejavu-core`.

## Separate containers (not in the runtime image)

| Component | Version | Licence | Source | Use |
|---|---|---|---|---|
| OpenBao | 2.7.3, image `quay.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9` | MPL-2.0 | https://github.com/openbao/openbao | Self-hosted KMS (Transit engine), own container, Compose profile `kms` (docs/OPENBAO_FA.md). |

No OpenBao code is copied into or linked with Image Inspector; the key holder and the reaper
talk to it over HTTP on a Unix socket. MPL-2.0 is a file-level copyleft that would apply
only to modified OpenBao files we distributed; none are modified or distributed.

## Base image and system components

| Component | Version | Licence | Source |
|---|---|---|---|
| Docker base image `python:3.12-slim-bookworm` | digest `sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64` (CPython 3.12.16 at pull time) | CPython: PSF-2.0; Debian bookworm packages: various free-software licences (see `/usr/share/doc/*/copyright` in the image) | Docker Hub official image `python` |

## OCR runtime candidates: Python 3.12 wheel availability (Phase 1 check; nothing installed; historical)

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
