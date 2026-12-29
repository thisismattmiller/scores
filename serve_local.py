#!/usr/bin/env python3
"""Local dev server for the Public Domain Score Collection static site.

Serves:
  - /           -> /Users/m/git/1930-music/site/
  - /assets/... -> ~/Data/1930-scores-split/... and ~/Data/1929-scores-split/...
                   (ONLY .mp3, .mid, .musicxml, .lrc; blocks score images!)

Includes HTTP Byte-Range support so browser MP3 scrubbing & karaoke seeking work smoothly.
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import re
import urllib.parse
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


SITE_DIR = Path(__file__).resolve().parent
ASSETS_ROOTS = [
    (Path.home() / "Data" / "1930-scores-split").resolve(),
    (Path.home() / "Data" / "1929-scores-split").resolve(),
]
ALLOWED_ASSET_EXTS = {".mp3", ".mid", ".musicxml", ".lrc"}

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/x-sqlite3", ".sqlite")
mimetypes.add_type("application/gzip", ".gz")
mimetypes.add_type("text/plain; charset=utf-8", ".lrc")
mimetypes.add_type("audio/midi", ".mid")
mimetypes.add_type("application/vnd.recordare.musicxml+xml", ".musicxml")


class ArchiveHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE_DIR), **kwargs)

    def end_headers(self) -> None:
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def _resolve_asset(self, raw_path: str) -> Path | None:
        rel = urllib.parse.unquote(raw_path[len("/assets/") :]).lstrip("/")
        for root in ASSETS_ROOTS:
            candidate = (root / rel).resolve()
            if not str(candidate).startswith(str(root) + os.sep):
                continue
            if candidate.suffix.lower() not in ALLOWED_ASSET_EXTS:
                return None
            if candidate.is_file():
                return candidate
        return None

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path.startswith("/assets/"):
            fp = self._resolve_asset(parsed.path)
            if fp is None:
                self.send_error(HTTPStatus.NOT_FOUND, "Asset not found or disallowed file type")
                return
            self._serve_file_with_range(fp)
            return
        super().do_GET()

    def _serve_file_with_range(self, fp: Path) -> None:
        size = fp.stat().st_size
        ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
        range_hdr = self.headers.get("Range")
        start, end = 0, size - 1
        status = HTTPStatus.OK

        if range_hdr:
            m = re.match(r"bytes=(\d*)-(\d*)", range_hdr)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
                if start >= size:
                    self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    return
                status = HTTPStatus.PARTIAL_CONTENT

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()

        with fp.open("rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except BrokenPipeError:
                    break
                remaining -= len(chunk)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the Public Domain Score Collection locally.")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), ArchiveHandler)
    print(f"Serving Public Domain Score Collection at http://{args.host}:{args.port}/", flush=True)
    print(f"  Static site  : {SITE_DIR}", flush=True)
    for root in ASSETS_ROOTS:
        print(f"  Public assets: {root} (.mp3, .mid, .musicxml, .lrc only)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)


if __name__ == "__main__":
    main()
