"""Static checks of the Mini App files (P13, Plan §12, §14).

Labels equal the bot's, no provider name, no external URL or runtime request, no unsafe
DOM or storage API, the bundle budget, the pinned font, and only allow-listed files.
"""

import gzip
import hashlib
import html
import json
import re
from pathlib import Path

import pytest

from image_inspector.export.builder import PARTS
from image_inspector.export.manager import ACTIVE, FAILURES, FINAL
from image_inspector.review import render
from image_inspector.webapi import help_fa
from image_inspector.webapi.static import ROOT, SHELL_CSP, TYPES, load
from tests.test_user_texts_no_provider import PHRASE, PROVIDER_RE

FONT = ROOT / "fonts" / "vazirmatn-subset.woff2"
FONT_SHA256 = "331354ccd79e4c3d4bbd53abe3e391016b7dddb82700910aadfcd4a087e5c6ec"
CODE_BUDGET_GZIP = 150 * 1024  # HTML, CSS and JavaScript, compressed (Plan §12.1)
FONT_BUDGET = 60 * 1024
TEXT_SUFFIXES = (".js", ".css", ".html")


def _text_files() -> list[Path]:
    return sorted(p for p in ROOT.rglob("*") if p.suffix in TEXT_SUFFIXES)


def _decoded(path: Path) -> str:
    """The text as the browser sees it: JS ``\\uXXXX`` escapes and HTML entities resolved."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    return html.unescape(text) if path.suffix == ".html" else text


def _labels() -> dict[str, dict[str, dict[str, object]]]:
    source = (ROOT / "js" / "labels.js").read_text(encoding="utf-8")
    match = re.search(r"/\*JSON\*/(.*)/\*END\*/", source, re.S)
    assert match is not None
    data: dict[str, dict[str, dict[str, object]]] = json.loads(match.group(1))
    return data


def test_shared_labels_equal_the_bot_labels() -> None:
    shared = _labels()["shared"]
    assert shared["kind"] == render.KIND_LABELS
    assert shared["value"] == render.VALUE_LABELS
    assert shared["finding"] == render.FINDING_LABELS
    assert shared["reason"] == render.REASON_LABELS


def test_export_labels_cover_every_code() -> None:
    app = _labels()["app"]
    assert set(app["export_part"]) == set(PARTS)
    assert set(app["export_status"]) == set(ACTIVE) | set(FINAL)
    assert set(app["export_failure"]) == set(FAILURES)


@pytest.mark.parametrize("path", _text_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_provider_name(path: Path) -> None:
    assert not PROVIDER_RE.search(_decoded(path))


def test_help_names_the_processor_generically() -> None:
    text = json.dumps(help_fa.HELP, ensure_ascii=False)
    assert not PROVIDER_RE.search(text)
    assert PHRASE in text


# Our own bridge posts to Telegram's web client (tg.js); SVG needs its namespace URI.
ALLOWED_URLS = {"https://web.telegram.org", "http://www.w3.org/2000/svg"}


@pytest.mark.parametrize("path", _text_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_external_urls(path: Path) -> None:
    code = path.read_text(encoding="utf-8")
    if path.suffix == ".js":  # comments may cite documentation
        code = re.sub(r"^\s*//.*$|/\*.*?\*/", "", code, flags=re.M | re.S)
    urls = set(re.findall(r"(?:https?:)?//[A-Za-z0-9.-]+\.[A-Za-z]{2,}[^\s'\")]*", code))
    assert urls <= ALLOWED_URLS, urls - ALLOWED_URLS


FORBIDDEN_JS = (
    r"\.innerHTML\b", r"\.outerHTML\b", r"insertAdjacentHTML", r"document\.write",
    r"\beval\s*\(", r"new\s+Function\b", r"\b(?:localStorage|sessionStorage|indexedDB)\b\s*\.",
    r"document\.cookie", r"\bimport\s*\(", r"setTimeout\(\s*['\"`]", r"\.setAttribute\(\s*'on",
    r"\bfetch\(\s*['\"`]https?:",
)  # fmt: skip


@pytest.mark.parametrize("path", sorted(ROOT.rglob("*.js")), ids=lambda p: p.name)
def test_no_unsafe_dom_or_storage_api(path: Path) -> None:
    code = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)  # comments (JSDoc types use import())
    found = [p for p in FORBIDDEN_JS if re.search(p, code)]
    assert found == []


def test_html_has_no_inline_script_or_style() -> None:
    page = (ROOT / "index.html").read_text(encoding="utf-8")
    assert re.findall(r"<script(?![^>]*\bsrc=)", page) == []
    assert "<style" not in page
    assert " style=" not in page
    assert not re.search(r"\son[a-z]+=", page)


def test_telegram_script_is_not_vendored_or_loaded() -> None:
    """Telegram's script has no licence statement, so it is neither shipped nor fetched
    (Q7); ``js/tg.js`` is the project's own bridge. See ``docs/THIRD_PARTY.md``."""
    names = {p.name for p in ROOT.rglob("*")}
    assert not any("telegram" in n.lower() for n in names)
    for path in _text_files():
        assert "telegram.org/js" not in path.read_text(encoding="utf-8")


def test_bundle_budget() -> None:
    code = sum(len(gzip.compress(p.read_bytes(), 9)) for p in _text_files())
    assert code <= CODE_BUDGET_GZIP, code
    assert FONT.stat().st_size <= FONT_BUDGET


def test_font_is_the_pinned_subset() -> None:
    assert hashlib.sha256(FONT.read_bytes()).hexdigest() == FONT_SHA256
    assert (ROOT / "fonts" / "OFL.txt").read_text(encoding="utf-8").startswith("Copyright")


def test_only_allow_listed_files() -> None:
    every = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if p.is_file()
                   and "__pycache__" not in p.parts)  # fmt: skip
    assert all(Path(p).suffix in TYPES for p in every), every
    assert sorted(load()) == every
    assert "index.html" in every
    assert "js/main.js" in every


def test_every_module_is_reachable_from_main() -> None:
    seen: set[Path] = set()
    todo = [ROOT / "js" / "main.js"]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for spec in re.findall(r"from '(\.{1,2}/[^']+)'", path.read_text(encoding="utf-8")):
            todo.append((path.parent / spec).resolve())
    assert seen == {p.resolve() for p in ROOT.rglob("*.js")}


def test_shell_csp_is_strict() -> None:
    assert "'unsafe-inline'" not in SHELL_CSP
    assert "'unsafe-eval'" not in SHELL_CSP
    directives = dict(d.strip().split(" ", 1) for d in SHELL_CSP.split(";"))
    assert directives["default-src"] == "'none'"
    for name in ("script-src", "style-src", "font-src", "connect-src"):
        assert directives[name] == "'self'", name
    assert directives["img-src"] == "'self' blob:"
    assert directives["base-uri"] == "'none'"
    assert directives["form-action"] == "'none'"


# ------------------------------------------------------------------ contrast (WCAG AA)


def _vars(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", block))


def _themes() -> dict[str, dict[str, str]]:
    css = (ROOT / "css" / "app.css").read_text(encoding="utf-8")
    root = _vars(re.search(r":root\s*\{(.*?)\n\}", css, re.S).group(1))  # type: ignore[union-attr]
    dark = _vars(re.search(r"\[data-theme='dark'\]\s*\{(.*?)\n\}", css, re.S).group(1))  # type: ignore[union-attr]
    return {"light": root, "dark": {**root, **dark}}


def _rgba(value: str, under: tuple[float, ...] = (1.0, 1.0, 1.0)) -> tuple[float, ...]:
    value = value.strip()
    if value.startswith("#"):
        return tuple(int(value[i : i + 2], 16) / 255 for i in (1, 3, 5))
    parts = [float(x) for x in re.findall(r"[\d.]+", value)]
    alpha = parts[3]
    return tuple(c / 255 * alpha + u * (1 - alpha) for c, u in zip(parts[:3], under, strict=True))


def _luminance(rgb: tuple[float, ...]) -> float:
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _ratio(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_contrast(theme: str) -> None:
    """Text on every surface of the glass system (docs/MINIAPP_DESIGN.md): the scene, each
    glass tier over the scene and over the brightest aurora pool, and each opaque tier."""
    v = _themes()[theme]
    bg = _rgba(v["--bg"])
    surfaces = {"bg": bg}
    for stop in ("--scene-0", "--scene-1", "--scene-2"):
        surfaces[stop] = _rgba(v[stop])
    for n in (1, 2, 3):
        for under_name in ("--scene-0", "--scene-2", "--aurora-1", "--aurora-2", "--aurora-3"):
            scene = _rgba(v["--scene-0"])
            under = _rgba(v[under_name], scene) if "aurora" in under_name else _rgba(v[under_name])
            surfaces[f"glass-{n} over {under_name}"] = _rgba(v[f"--glass-{n}"], under)
        surfaces[f"solid-{n}"] = _rgba(v[f"--solid-{n}"])
    surfaces["glass"] = _rgba(v["--glass"], bg)
    surfaces["solid"] = _rgba(v["--glass-solid"])
    low: list[str] = []
    for fg in ("--text", "--muted"):
        for name, surface in surfaces.items():
            if _ratio(_rgba(v[fg]), surface) < 4.5:
                low.append(f"{fg} on {name}")
    solid = surfaces["solid"]
    for tone in ("good", "warn", "bad"):
        chip_bg = _rgba(v[f"--{tone}-bg"], solid)
        if _ratio(_rgba(v[f"--{tone}"]), chip_bg) < 4.5:
            low.append(f"{tone} chip")
        if _ratio(_rgba(v[f"--{tone}"]), solid) < 4.5:
            low.append(f"{tone} text")
    info = _rgba(v["--info-bg"], solid)
    if _ratio(_rgba(v["--text"]), info) < 4.5:
        low.append("text on info")
    if _ratio(_rgba(v["--accent-text"]), _rgba(v["--accent"])) < 4.5:
        low.append("primary button")
    if _ratio((1.0, 1.0, 1.0), _rgba("#b42318")) < 4.5:
        low.append("danger button")
    assert low == []
