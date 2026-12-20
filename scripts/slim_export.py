"""Slim a static export's assets tree for publication (size budget for the GitHub Pages site repo).

1. Thesaurus concept files: passages keep only an excerpt (≈ 500 chars) around the first highlighted match (or the first
   300 chars when nothing is highlighted); full text stays available in the meeting files / context panel.
2. Facsimiles: re-encode WebP to 1100 px width, quality 50.

  uv run python scripts/slim_export.py <assets_dir>
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

from PIL import Image

TAG = re.compile(r"<[^>]*>")


def excerpt_html(h: str, before: int = 200, after: int = 320) -> str:
    i = h.find("<mark>")
    if i < 0:
        plain = TAG.sub("", h)
        return html.escape(html.unescape(plain[:300])) + ("…" if len(plain) > 300 else "")
    a, b = max(0, i - before), min(len(h), i + after)
    # do not cut inside a tag or entity
    while a > 0 and "<" in h[a:i] and h.rfind(">", a, i) < h.rfind("<", a, i):
        a -= 1
    lt, gt = h.rfind("<", 0, b), h.rfind(">", 0, b)
    if lt > gt:
        b = lt
    amp = h.rfind("&", a, b)
    if amp >= 0 and ";" not in h[amp:b]:
        b = amp
    frag = h[a:b]
    # balance <mark>
    if frag.count("<mark>") > frag.count("</mark>"):
        frag += "</mark>"
    frag = re.sub(r"^[^<]*?>", "", frag) if a > 0 and frag.find(">") < frag.find("<") else frag
    return ("…" if a > 0 else "") + frag + ("…" if b < len(h) else "")


def slim_passage(p: dict, before: int = 220, after: int = 360) -> None:
    """Keep a window of each text around its first evidence span, shifting evidence offsets accordingly; the static
    shim rebuilds highlights from texts + evidence, so precomputed `highlighted` is dropped."""
    p.pop("highlighted", None)
    texts = p.get("texts") or {}
    ev = p.get("evidence") or []
    keep_ev = []
    for key, text in list(texts.items()):
        if not text:
            continue
        lang = "full" if key == "full_text" else key
        spans = sorted((e for e in ev if e.get("lang") == lang and isinstance(e.get("start"), int)),
                       key=lambda e: e["start"])
        chars = list(text)
        if spans:
            a = max(0, spans[0]["start"] - before)
            b = min(len(chars), spans[0]["end"] + after)
            prefix = "…" if a > 0 else ""
            texts[key] = prefix + "".join(chars[a:b]) + ("…" if b < len(chars) else "")
            shift = len(prefix) - a
            for e in spans:
                if e["start"] >= a and e["end"] <= b:
                    keep_ev.append({**e, "start": e["start"] + shift, "end": e["end"] + shift})
        elif len(chars) > 300:
            texts[key] = "".join(chars[:300]).rsplit(" ", 1)[0] + "…"
    # evidence without offsets (e.g. printed-page postings) is kept as-is so source filters keep working
    keep_ev += [e for e in ev if not isinstance(e.get("start"), int)]
    p["evidence"] = keep_ev
    for e in p["evidence"]:
        e.pop("quote", None)


def slim_concepts(data: Path) -> tuple[int, int]:
    before = after = 0
    for f in (data / "thesaurus" / "concepts").rglob("*.json"):
        raw = f.read_bytes()
        before += len(raw)
        d = json.loads(raw)
        for g in d.get("groups") or []:
            for p in g.get("passages") or []:
                slim_passage(p)
        for p in d.get("passages") or []:
            if isinstance(p, dict):
                slim_passage(p)
        out = json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode()
        f.write_bytes(out)
        after += len(out)
    return before, after


def slim_pages(pages: Path, width: int = 1100, quality: int = 50) -> tuple[int, int]:
    before = after = 0
    for f in pages.rglob("*.webp"):
        before += f.stat().st_size
        im = Image.open(f)
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
        im.save(f, "WEBP", quality=quality, method=6)
        after += f.stat().st_size
    return before, after


def main() -> int:
    assets = Path(sys.argv[1])
    b, a = slim_concepts(assets / "data")
    print(f"concepts: {b / 1e6:.1f} MB -> {a / 1e6:.1f} MB")
    b, a = slim_pages(assets / "pages")
    print(f"pages: {b / 1e6:.1f} MB -> {a / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
