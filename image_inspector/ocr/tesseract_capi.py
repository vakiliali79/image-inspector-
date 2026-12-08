"""Minimal ctypes binding to the Tesseract C API (``tesseract/capi.h``).

Only the functions this project needs are bound. The library is loaded from an explicit
path (``OCR_TESSERACT_LIB``); nothing is searched on ``LD_LIBRARY_PATH`` implicitly
except the library's own dependency (leptonica), which is found through the library's
``$ORIGIN`` run path in our build.

Tesseract runs **in the worker process**: there is no helper subprocess. Killing the
worker (timeout, crash, bot death) kills the native code with it (ARCHITECTURE §11).

Pixel data is passed as an 8-bit grayscale buffer owned by Python; Tesseract copies it
(``SetImage``), so no Python object needs to outlive the call. Every string returned by
Tesseract is copied into Python and freed with ``TessDeleteText``.
"""

import ctypes
from collections.abc import Iterator
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Final

from image_inspector.errors import OcrUnavailableError


class Level(IntEnum):
    BLOCK = 0
    PARA = 1
    TEXTLINE = 2
    WORD = 3
    SYMBOL = 4


class PageSegMode(IntEnum):
    OSD_ONLY = 0
    AUTO = 3
    SINGLE_COLUMN = 4
    SINGLE_BLOCK = 6
    SINGLE_LINE = 7
    RAW_LINE = 13


_BOOL = ctypes.c_int
_HANDLE = ctypes.c_void_p


@dataclass(frozen=True, slots=True)
class Word:
    """One recognised word, in the engine's reading order (logical order)."""

    text: str  # exactly as returned by Tesseract (UTF-8 decoded, nothing else)
    confidence: float  # 0-100, as reported by Tesseract
    box: tuple[int, int, int, int]  # left, top, right, bottom in the recognised image
    line_start: bool  # first word of a text line
    block_start: bool  # first word of a block
    language: str  # model that produced the word ("fas" or "eng")


@dataclass(frozen=True, slots=True)
class Orientation:
    degrees: int  # 0/90/180/270: counter-clockwise rotation that makes the page upright
    confidence: float
    script: str
    script_confidence: float


class TesseractLibrary:
    """Loaded ``libtesseract`` with the function signatures declared."""

    def __init__(self, path: Path) -> None:
        try:
            lib = ctypes.CDLL(str(path))
        except OSError:
            raise OcrUnavailableError("tesseract library could not be loaded") from None
        self._lib = lib
        sig = {
            "TessVersion": ([], ctypes.c_char_p),
            "TessBaseAPICreate": ([], _HANDLE),
            "TessBaseAPIDelete": ([_HANDLE], None),
            "TessBaseAPIEnd": ([_HANDLE], None),
            "TessBaseAPIInit3": ([_HANDLE, ctypes.c_char_p, ctypes.c_char_p], ctypes.c_int),
            "TessBaseAPISetVariable": ([_HANDLE, ctypes.c_char_p, ctypes.c_char_p], _BOOL),
            "TessBaseAPISetPageSegMode": ([_HANDLE, ctypes.c_int], None),
            "TessBaseAPISetImage": (
                [_HANDLE, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int],
                None,
            ),
            "TessBaseAPISetSourceResolution": ([_HANDLE, ctypes.c_int], None),
            "TessBaseAPIRecognize": ([_HANDLE, ctypes.c_void_p], ctypes.c_int),
            "TessBaseAPIClear": ([_HANDLE], None),
            "TessBaseAPIGetIterator": ([_HANDLE], _HANDLE),
            "TessBaseAPIAnalyseLayout": ([_HANDLE], _HANDLE),
            "TessBaseAPIDetectOrientationScript": (
                [
                    _HANDLE,
                    ctypes.POINTER(ctypes.c_int),
                    ctypes.POINTER(ctypes.c_float),
                    ctypes.POINTER(ctypes.c_char_p),
                    ctypes.POINTER(ctypes.c_float),
                ],
                _BOOL,
            ),
            "TessResultIteratorDelete": ([_HANDLE], None),
            "TessResultIteratorNext": ([_HANDLE, ctypes.c_int], _BOOL),
            "TessResultIteratorGetUTF8Text": ([_HANDLE, ctypes.c_int], ctypes.c_void_p),
            "TessResultIteratorConfidence": ([_HANDLE, ctypes.c_int], ctypes.c_float),
            "TessResultIteratorWordRecognitionLanguage": ([_HANDLE], ctypes.c_char_p),
            "TessResultIteratorGetPageIteratorConst": ([_HANDLE], _HANDLE),
            "TessPageIteratorDelete": ([_HANDLE], None),
            "TessPageIteratorNext": ([_HANDLE, ctypes.c_int], _BOOL),
            "TessPageIteratorIsAtBeginningOf": ([_HANDLE, ctypes.c_int], _BOOL),
            "TessPageIteratorBoundingBox": (
                [_HANDLE, ctypes.c_int] + [ctypes.POINTER(ctypes.c_int)] * 4,
                _BOOL,
            ),
            "TessDeleteText": ([ctypes.c_void_p], None),
        }
        for name, (argtypes, restype) in sig.items():
            try:
                fn = getattr(lib, name)
            except AttributeError:
                raise OcrUnavailableError("tesseract library lacks a required function") from None
            fn.argtypes = argtypes
            fn.restype = restype

    @property
    def lib(self) -> ctypes.CDLL:
        return self._lib

    def version(self) -> str:
        raw = self._lib.TessVersion()
        return raw.decode("ascii", "replace") if raw else "unknown"


def _bbox(lib: ctypes.CDLL, page_it: int, level: Level) -> tuple[int, int, int, int] | None:
    left, top, right, bottom = (ctypes.c_int() for _ in range(4))
    ok = lib.TessPageIteratorBoundingBox(
        page_it,
        level,
        ctypes.byref(left),
        ctypes.byref(top),
        ctypes.byref(right),
        ctypes.byref(bottom),
    )
    return (left.value, top.value, right.value, bottom.value) if ok else None


class TesseractApi:
    """One initialised ``TessBaseAPI`` (one language combination). Not thread-safe."""

    MAX_TEXT_BYTES: Final[int] = 1 << 20

    def __init__(self, library: TesseractLibrary, tessdata: Path, language: str) -> None:
        self._lib = library.lib
        handle = self._lib.TessBaseAPICreate()
        if not handle:
            raise OcrUnavailableError("tesseract api could not be created")
        self._handle: int | None = handle
        rc = self._lib.TessBaseAPIInit3(handle, str(tessdata).encode(), language.encode("ascii"))
        if rc != 0:
            self.close()
            raise OcrUnavailableError("tesseract model could not be loaded")
        # Never write debug files, never load user dictionaries or patterns from disk.
        self.set_variable("debug_file", "/dev/null")
        self.language = language

    def _h(self) -> int:
        if self._handle is None:
            raise OcrUnavailableError("tesseract api is closed")
        return self._handle

    def set_variable(self, name: str, value: str) -> None:
        if not self._lib.TessBaseAPISetVariable(self._h(), name.encode(), value.encode()):
            raise OcrUnavailableError("tesseract rejected a setting")

    def set_image(self, gray: bytes, width: int, height: int, ppi: int = 300) -> None:
        if len(gray) != width * height:
            raise ValueError("buffer size does not match the image size")
        buf = ctypes.create_string_buffer(gray, len(gray))
        self._lib.TessBaseAPISetImage(self._h(), buf, width, height, 1, width)
        if ppi > 0:
            self._lib.TessBaseAPISetSourceResolution(self._h(), ppi)

    def detect_orientation(self) -> Orientation | None:
        self._lib.TessBaseAPISetPageSegMode(self._h(), PageSegMode.OSD_ONLY)
        deg, conf, script_conf = ctypes.c_int(), ctypes.c_float(), ctypes.c_float()
        script = ctypes.c_char_p()
        ok = self._lib.TessBaseAPIDetectOrientationScript(
            self._h(),
            ctypes.byref(deg),
            ctypes.byref(conf),
            ctypes.byref(script),
            ctypes.byref(script_conf),
        )
        if not ok:
            return None
        name = script.value.decode("ascii", "replace") if script.value else ""
        return Orientation(int(deg.value), float(conf.value), name, float(script_conf.value))

    def line_heights(self) -> list[int]:
        """Text-line heights from layout analysis only (no recognition): cheap."""
        self._lib.TessBaseAPISetPageSegMode(self._h(), PageSegMode.AUTO)
        it = self._lib.TessBaseAPIAnalyseLayout(self._h())
        if not it:
            return []
        heights: list[int] = []
        try:
            while True:
                box = _bbox(self._lib, it, Level.TEXTLINE)
                if box is not None and box[3] > box[1]:
                    heights.append(box[3] - box[1])
                if not self._lib.TessPageIteratorNext(it, Level.TEXTLINE):
                    break
        finally:
            self._lib.TessPageIteratorDelete(it)
        return heights

    def recognise(self, psm: PageSegMode = PageSegMode.AUTO) -> list[Word]:
        h = self._h()
        self._lib.TessBaseAPISetPageSegMode(h, psm)
        if self._lib.TessBaseAPIRecognize(h, None) != 0:
            raise OcrUnavailableError("tesseract recognition failed")
        it = self._lib.TessBaseAPIGetIterator(h)
        if not it:
            return []
        try:
            return list(self._words(it))
        finally:
            self._lib.TessResultIteratorDelete(it)

    def _words(self, it: int) -> Iterator[Word]:
        lib = self._lib
        page_it = lib.TessResultIteratorGetPageIteratorConst(it)
        while True:
            ptr = lib.TessResultIteratorGetUTF8Text(it, Level.WORD)
            if ptr:
                try:
                    raw = ctypes.string_at(ptr)
                finally:
                    lib.TessDeleteText(ptr)
                box = _bbox(lib, page_it, Level.WORD)
                if box is not None and len(raw) <= self.MAX_TEXT_BYTES:
                    lang = lib.TessResultIteratorWordRecognitionLanguage(it)
                    yield Word(
                        text=raw.decode("utf-8", "replace"),
                        confidence=float(lib.TessResultIteratorConfidence(it, Level.WORD)),
                        box=box,
                        line_start=bool(
                            lib.TessPageIteratorIsAtBeginningOf(page_it, Level.TEXTLINE)
                        ),
                        block_start=bool(lib.TessPageIteratorIsAtBeginningOf(page_it, Level.BLOCK)),
                        language=lang.decode("ascii", "replace") if lang else "",
                    )
            if not lib.TessResultIteratorNext(it, Level.WORD):
                return

    def clear(self) -> None:
        if self._handle is not None:
            self._lib.TessBaseAPIClear(self._handle)

    def close(self) -> None:
        if self._handle is not None:
            self._lib.TessBaseAPIEnd(self._handle)
            self._lib.TessBaseAPIDelete(self._handle)
            self._handle = None
