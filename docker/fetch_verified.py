"""Download the files listed in models/MANIFEST.json and verify size and SHA-256.

Used only by the Docker build (standard library only). A file is written under its
manifest name only after its size and digest match; any mismatch aborts the build.

Usage: python fetch_verified.py MANIFEST SECTION DEST_DIR
Optional: env FETCH_CAFILE, a CA bundle for building behind a TLS-intercepting proxy.
"""

import hashlib
import json
import os
import ssl
import sys
import urllib.request
from pathlib import Path

CHUNK = 1 << 16


def fetch(entry: dict[str, object], dest: Path, context: ssl.SSLContext) -> None:
    name, url = str(entry["name"]), str(entry["url"])
    size, digest = int(str(entry["size"])), str(entry["sha256"])
    if "/" in name or not url.startswith("https://"):
        raise SystemExit(f"bad manifest entry: {name}")
    target = dest / name
    partial = dest / (name + ".part")
    sha = hashlib.sha256()
    received = 0
    with urllib.request.urlopen(url, timeout=120, context=context) as response:  # noqa: S310
        with partial.open("wb") as out:
            while chunk := response.read(CHUNK):
                received += len(chunk)
                if received > size:
                    raise SystemExit(f"{name}: larger than the manifest size")
                sha.update(chunk)
                out.write(chunk)
    if received != size or sha.hexdigest() != digest:
        partial.unlink()
        raise SystemExit(f"{name}: size or SHA-256 mismatch")
    partial.rename(target)
    print(f"verified {name} {digest}")


def main() -> None:
    manifest, section, dest = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    entries = json.loads(manifest.read_text(encoding="utf-8"))[section]
    cafile = os.environ.get("FETCH_CAFILE") or None
    context = ssl.create_default_context(cafile=cafile)
    dest.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        fetch(entry, dest, context)


if __name__ == "__main__":
    main()
