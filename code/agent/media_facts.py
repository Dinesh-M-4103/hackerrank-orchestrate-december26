"""Reproducible, offline MEDIA FACTS (geometry and container metadata only).

This is NOT visual understanding: no scene, object, text (OCR), audio or meaning is recognised. It only reports what the file
format itself states: image width/height (Pillow), and for MP4 the movie duration and video track size (stdlib box parser).
Every fact carries the file's SHA-256 and the method used. Use: sanity-check that a cited video timestamp lies inside the
video, and expose aspect ratio for crop/format questions; never to claim what a creative shows.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class MediaFact:
    path: str
    sha256: str
    kind: str  # image | video | unknown
    width: Optional[int]
    height: Optional[int]
    duration_ms: Optional[int]
    method: str
    note: str = ""

    @property
    def aspect(self) -> Optional[float]:
        return round(self.width / self.height, 4) if self.width and self.height else None

    def to_json(self) -> dict:
        d = asdict(self)
        d["aspect_ratio"] = self.aspect
        return d


def _boxes(data: bytes, start: int, end: int):
    i = start
    while i + 8 <= end:
        size, typ = struct.unpack(">I4s", data[i:i + 8])
        hdr = 8
        if size == 1 and i + 16 <= end:
            size = struct.unpack(">Q", data[i + 8:i + 16])[0]; hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            return
        yield typ.decode("latin1"), i + hdr, i + size
        i += size


def _mp4(data: bytes) -> tuple[Optional[int], Optional[int], Optional[int]]:
    dur = w = h = None
    for typ, s, e in _boxes(data, 0, len(data)):
        if typ != "moov":
            continue
        for t2, s2, e2 in _boxes(data, s, e):
            if t2 == "mvhd":
                ver = data[s2]
                if ver == 1:
                    ts, d = struct.unpack(">IQ", data[s2 + 20:s2 + 32])
                else:
                    ts, d = struct.unpack(">II", data[s2 + 12:s2 + 20])
                dur = int(d * 1000 / ts) if ts else None
            elif t2 == "trak":
                for t3, s3, e3 in _boxes(data, s2, e2):
                    if t3 == "tkhd":
                        ver = data[s3]
                        off = s3 + (88 if ver == 1 else 76)
                        tw, th = struct.unpack(">II", data[off:off + 8])
                        if tw and th and w is None:
                            w, h = tw >> 16, th >> 16
    return dur, w, h


def probe(path: Path) -> MediaFact:
    p = Path(path)
    data = p.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    ext = p.suffix.lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        try:
            from PIL import Image
            with Image.open(p) as im:
                return MediaFact(p.name, sha, "image", im.width, im.height, None, "Pillow Image.open (header only)")
        except Exception as e:  # corrupt or Pillow absent: say so, do not guess
            return MediaFact(p.name, sha, "image", None, None, None, "Pillow", f"unreadable: {type(e).__name__}")
    if ext in (".mp4", ".mov", ".m4v"):
        try:
            d, w, h = _mp4(data)
            return MediaFact(p.name, sha, "video", w, h, d, "stdlib ISO-BMFF moov/mvhd/tkhd parse")
        except Exception as e:
            return MediaFact(p.name, sha, "video", None, None, None, "stdlib ISO-BMFF parse", f"unreadable: {type(e).__name__}")
    return MediaFact(p.name, sha, "unknown", None, None, None, "none", "unsupported extension")
