"""Static files of the Mini App (P13, Plan §12.1, §14.1).

The files under ``image_inspector/webapp`` are read once into memory at start-up. Only
files with an allow-listed extension are served, and only by their exact relative path:
there is no directory listing, no path joining with request data and no access to any
other file. Every response carries the shell's own strict CSP (same-origin scripts,
styles, fonts and API calls; ``blob:`` images for the decrypted thumbnails), an ETag and
``Cache-Control: no-cache``; the session token never appears in a URL.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from aiohttp import web

TELEGRAM_FRAME_ANCESTORS: Final[str] = "https://web.telegram.org https://*.telegram.org"
ROOT: Final[Path] = Path(__file__).resolve().parent.parent / "webapp"
PREFIX: Final[str] = "/app"
TYPES: Final[dict[str, str]] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
SHELL_CSP: Final[str] = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:;"
    " font-src 'self'; connect-src 'self'; frame-ancestors " + TELEGRAM_FRAME_ANCESTORS + ";"
    " base-uri 'none'; form-action 'none'"
)


@dataclass(frozen=True, slots=True)
class StaticFile:
    body: bytes
    content_type: str
    etag: str


def load(root: Path = ROOT) -> dict[str, StaticFile]:
    """Relative path (``js/main.js``) to file, for every allow-listed file under ``root``."""
    files: dict[str, StaticFile] = {}
    for path in sorted(root.rglob("*")):
        kind = TYPES.get(path.suffix)
        if kind is None or not path.is_file() or path.is_symlink():
            continue
        body = path.read_bytes()
        rel = path.relative_to(root).as_posix()
        files[rel] = StaticFile(body, kind, '"' + hashlib.sha256(body).hexdigest()[:32] + '"')
    return files


def respond(request: web.Request, item: StaticFile) -> web.Response:
    headers = {
        "Content-Security-Policy": SHELL_CSP,
        "Cache-Control": "no-cache",
        "ETag": item.etag,
    }
    if request.headers.get("If-None-Match") == item.etag:
        return web.Response(status=304, headers=headers)
    return web.Response(body=item.body, headers={**headers, "Content-Type": item.content_type})
