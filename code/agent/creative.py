"""Evidence-grounded creative observations. Offline and deterministic.

What is (and is NOT) established:
* Asset-level facts come from the file system: existence, size, SHA-256, image dimensions (Pillow, if importable) and MP4 duration
  (stdlib parse of the `mvhd` atom). No pixel interpretation, OCR, audio, scene or object recognition is performed: those are
  reported as `visual_content: "not_analyzed"`. The coding assistant's own vision is NOT available to this runtime agent and no
  assistant-written annotations are stored.
* Copy facts come from ads.sqlite (exact lines, CTA, script, language-vs-scope comparison).
* Video behaviour comes from video_segment_metrics (measured per segment, from the start of the ORIGINAL video). A segment's
  CTA rate is a measurement, not a cause.
Observations, hypotheses and recommendations are labelled separately (kind).
"""
from __future__ import annotations

import hashlib
import re
import struct
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Optional

from .evidence import CaseEvidence
from .records import Ad, VideoSegment

try:  # Pillow is optional
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None


@dataclass(frozen=True)
class AssetObservation:
    path: str
    status: str  # "ok" | "missing" | "unreadable" | "outside_dataset"
    kind: str  # "image" | "video" | "other"
    size_bytes: Optional[int]
    sha256: Optional[str]
    width: Optional[int]
    height: Optional[int]
    duration_ms: Optional[int]
    method: str
    visual_content: str = "not_analyzed"

    def to_json(self) -> dict:
        return {k: getattr(self, k) for k in ("path", "status", "kind", "size_bytes", "sha256", "width", "height",
                                              "duration_ms", "method", "visual_content")}


_CACHE: dict[str, AssetObservation] = {}


def _mp4_duration_ms(path: Path) -> Optional[int]:
    """Parse moov/mvhd from an MP4 (stdlib). Returns None if not found."""
    try:
        with path.open("rb") as fh:
            size = path.stat().st_size

            def walk(start: int, end: int) -> Optional[int]:
                pos = start
                while pos + 8 <= end:
                    fh.seek(pos)
                    hdr = fh.read(8)
                    if len(hdr) < 8:
                        return None
                    sz, typ = struct.unpack(">I4s", hdr)
                    hdr_len = 8
                    if sz == 1:
                        sz = struct.unpack(">Q", fh.read(8))[0]
                        hdr_len = 16
                    elif sz == 0:
                        sz = end - pos
                    if sz < hdr_len:
                        return None
                    if typ == b"moov":
                        r = walk(pos + hdr_len, pos + sz)
                        if r is not None:
                            return r
                    elif typ == b"mvhd":
                        ver = fh.read(1)[0]
                        fh.read(3)
                        if ver == 1:
                            fh.read(16)
                            ts, dur = struct.unpack(">IQ", fh.read(12))
                        else:
                            fh.read(8)
                            ts, dur = struct.unpack(">II", fh.read(8))
                        return int(dur * 1000 / ts) if ts else None
                    pos += sz
                return None

            return walk(0, size)
    except Exception:
        return None


def observe_asset(root: Path, rel: str) -> AssetObservation:
    key = f"{root}|{rel}"
    if key in _CACHE:
        return _CACHE[key]
    p = (root / rel).resolve()
    rt = root.resolve()
    ext = rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
    kind = "image" if ext in ("jpg", "jpeg", "png", "webp", "gif") else "video" if ext in ("mp4", "mov", "webm") else "other"
    if rt != p and rt not in p.parents:
        obs = AssetObservation(rel, "outside_dataset", kind, None, None, None, None, None, "path_check")
    elif not p.is_file():
        obs = AssetObservation(rel, "missing", kind, None, None, None, None, None, "filesystem")
    else:
        data = p.read_bytes()
        w = h = dur = None
        status, method = "ok", "filesystem+sha256"
        if kind == "image":
            if Image is None:
                method += "; Pillow unavailable"
            else:
                try:
                    with Image.open(p) as im:
                        w, h = im.size
                    method += "+Pillow(size)"
                except Exception:
                    status = "unreadable"
        elif kind == "video":
            dur = _mp4_duration_ms(p)
            method += "+mp4 mvhd atom"
            if dur is None:
                status = "unreadable"
        obs = AssetObservation(rel, status, kind, len(data), hashlib.sha256(data).hexdigest(), w, h, dur, method)
    _CACHE[key] = obs
    return obs


# ---------------------------------------------------------------- copy
def scripts_in(text: str) -> tuple[str, ...]:
    return tuple(sorted({unicodedata.name(c, "?").split()[0] for c in text if c.isalpha()}))


_SCRIPT_LANG = {"DEVANAGARI": ("hi", "mr"), "TELUGU": ("te",), "TAMIL": ("ta",), "BENGALI": ("bn",), "ARABIC": ("ar",),
                "HIRAGANA": ("ja",), "KATAKANA": ("ja",), "CJK": ("zh", "ja"), "HANGUL": ("ko",), "CYRILLIC": ("ru", "uk")}


def language_compatibility(copy: Optional[str], scope_language: Optional[str]) -> dict:
    """Compare the copy's SCRIPT against the audience language setting. Latin script cannot identify a language, so
    Latin copy against a non-Latin audience language (e.g. mr-IN) is flagged as a possible mismatch, never asserted."""
    if not copy:
        return {"status": "no_copy", "scripts": [], "scope_language": scope_language}
    scripts = scripts_in(copy)
    lang = (scope_language or "").split("-")[0].lower()
    status = "unknown"
    if not lang:
        status = "audience_language_missing"
    elif scripts == ("LATIN",):
        status = "latin_copy_vs_non_english_audience_possible_mismatch" if lang not in ("en", "es", "fr", "de", "nl", "sv", "pt", "vi", "cy") else "latin_copy_audience_latin_language"
    else:
        expected = {l for s in scripts for l in _SCRIPT_LANG.get(s, ())}
        status = "script_matches_audience_language" if lang in expected else "script_differs_from_audience_language"
    return {"status": status, "scripts": list(scripts), "scope_language": scope_language}


def copy_lines(copy: Optional[str]) -> list[str]:
    if not copy:
        return []
    parts = re.split(r"(?<=[.!?])\s+|\n+", copy.strip())
    return [p.strip() for p in parts if p.strip()]


# ---------------------------------------------------------------- video
def fmt_ms(ms: int) -> str:
    s = ms / 1000
    m, sec = divmod(s, 60)
    whole = int(sec)
    frac = round(sec - whole, 1)
    txt = f"{int(m):02d}:{whole:02d}" + (f".{int(round(frac * 10))}" if frac else "")
    return txt


def window(seg: VideoSegment) -> str:
    return f"{fmt_ms(seg.segment_start_ms)}–{fmt_ms(seg.segment_end_ms)}"


@dataclass(frozen=True)
class SegmentObservation:
    segment_id: str
    delivery_id: str
    window: str
    start_ms: int
    end_ms: int
    playbacks_at_start: int
    playbacks_at_end: int
    cta_clicks: Optional[int]
    cta_per_100_starts: Optional[Fraction]
    retained_pct: Optional[Fraction]

    def to_json(self) -> dict:
        return {"segment_id": self.segment_id, "delivery_id": self.delivery_id, "window": self.window,
                "playbacks_at_start": self.playbacks_at_start, "playbacks_at_end": self.playbacks_at_end,
                "cta_clicks": self.cta_clicks,
                "cta_per_100_starts": float(self.cta_per_100_starts) if self.cta_per_100_starts is not None else None,
                "retained_pct": float(self.retained_pct) if self.retained_pct is not None else None}


def segment_observations(ev: CaseEvidence, ad_id: str) -> list[SegmentObservation]:
    out = []
    for s in sorted(ev.video_segments(ad_id=ad_id), key=lambda s: (s.delivery_id, s.segment_start_ms, s.segment_report_id)):
        cta = Fraction(100 * s.cta_clicks, s.playbacks_at_start) if (s.cta_clicks is not None and s.playbacks_at_start > 0) else None
        ret = Fraction(100 * s.playbacks_at_end, s.playbacks_at_start) if s.playbacks_at_start > 0 else None
        out.append(SegmentObservation(s.segment_report_id, s.delivery_id, window(s), s.segment_start_ms, s.segment_end_ms,
                                      s.playbacks_at_start, s.playbacks_at_end, s.cta_clicks, cta, ret))
    return out


# ---------------------------------------------------------------- per-ad profile
@dataclass(frozen=True)
class CreativeProfile:
    ad_id: str
    brand: str
    cta: Optional[str]
    copy: Optional[str]
    copy_lines: tuple[str, ...]
    text_only: bool
    assets: tuple[AssetObservation, ...]
    segments: tuple[SegmentObservation, ...]
    language: dict
    warnings: tuple[str, ...]
    source_ids: tuple[str, ...]

    def to_json(self) -> dict:
        return {"ad_id": self.ad_id, "brand": self.brand, "cta": self.cta, "copy_lines": list(self.copy_lines),
                "text_only": self.text_only, "assets": [a.to_json() for a in self.assets],
                "segments": [s.to_json() for s in self.segments], "language": self.language,
                "warnings": list(self.warnings), "source_ids": list(self.source_ids)}


def profile_ad(ev: CaseEvidence, ad_id: str, scope_language: Optional[str] = None) -> CreativeProfile:
    ad: Ad = ev.ad(ad_id)
    root = ev.store.dataset
    assets = []
    warn = []
    if root is not None:
        for rel in ad.media_paths:
            o = observe_asset(Path(root), rel)
            assets.append(o)
            if o.status != "ok":
                warn.append(f"ASSET_{o.status.upper()}:{rel}")
    if root is None and ad.media_paths:
        warn.append("ASSET_ROOT_UNAVAILABLE: media files cannot be inspected without a dataset directory")
    segs = segment_observations(ev, ad_id)
    has_video = any(a.kind == "video" for a in assets) or any(p.lower().endswith(".mp4") for p in ad.media_paths)
    if has_video and not segs:
        warn.append("VIDEO_WITHOUT_VISIBLE_SEGMENT_METRICS: no timestamp can be cited")
    if not ad.ad_copy:
        warn.append("MISSING_COPY")
    warn.append("VISUAL_CONTENT_NOT_ANALYZED")
    return CreativeProfile(ad_id, ad.brand, ad.cta, ad.ad_copy, tuple(copy_lines(ad.ad_copy)), not ad.media_paths,
                           tuple(assets), tuple(segs), language_compatibility(ad.ad_copy, scope_language), tuple(warn),
                           (ad_id,) + tuple(s.segment_id for s in segs))
