"""Relabel Mistral blocks by role, recover footnotes, and link note markers.

Mistral's own block types are unreliable for this volume: footnotes ("1) Lors d'une séance secrète…") come back as
`header` (FR column) and `footer` (EN column), sometimes as `text`; blank flyleaves come back with hallucinated text.
This pass assigns each block a column and a role from position + form, never from the Mistral type alone:

  role   body | title | folio | footnote | furniture | blank
  col    fr | en | full      (gutter from the Vision full pass, data/raw/vision/pv/gutter.jsonl; default 0.5)

Footnotes: within a column, the first block in the lower half of the page whose text starts with a note number
("1)", "(1)", "2)", "*)") opens a note; every block below it in that column belongs to the notes (a new number opens
a new note, otherwise it continues the previous one). Markers: "N)" in body/title blocks of the same column are
linked to note N of that column on the same page; unmatched markers or notes are reported, never guessed.

Input : data/raw/mistral/{src}/pages/p0001.json (+ vision full pass for blank detection and gutter)
Output: data/derived/mistral/{src}/p0001.json   — the raw page + `roles` (per block) + `notes` + `markers`
        data/derived/mistral/{src}/footnotes_report.json
Raw files are never modified.

  uv run python scripts/fix_footnotes.py --src pv [--pages 11-20]
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw/mistral"
VIS = ROOT / "data/raw/vision"
OUT = ROOT / "data/derived/mistral"

# Note numbers as Mistral writes them: "1)", "(1)", "¹)", "*)", and markdown-escaped "\*)" (PDF pp. 561, 746).
_NUM = r"(\d{1,2}|[¹²³⁴⁵⁶⁷⁸⁹⁰]{1,2}|(?:\\?\*){1,3})"
NOTE_START = re.compile(r"^\s*(?:\*\*|_)?\s*\(?" + _NUM + r"\)\s+\S")
FOLIO = re.compile(r"^[\s\-–—_]*([0-9]{1,3}|[IVXLC]{1,6})[\s\-–—_]*$")
MARKER = re.compile(r"(?<=[\w.,;:»”\")\]*\\])\s?\(?" + _NUM + r"\)(?=[\s.,;:]|$)")
MARKER_TEX = re.compile(r"\$\^\{?\(?" + _NUM + r"\)?\}?\$")  # LaTeX superscripts "$^{1)}$" (PDF pp. 308, 390)


def iter_markers(text: str):
    """Yield (offset, number) for note markers; skips a ")" that closes "(Voir annexe 1)"."""
    for m in MARKER.finditer(text):
        before = text[: m.start()]
        if not m.group(0).lstrip().startswith("(") and before.rfind("(") > before.rfind(")"):
            continue
        yield m.start(1), m.group(1)
    for m in MARKER_TEX.finditer(text):
        yield m.start(1), m.group(1)
_SUP = str.maketrans("¹²³⁴⁵⁶⁷⁸⁹⁰", "1234567890")
HEADING = re.compile(r"^\s*#")


def load_gutters(src: str) -> dict[int, float]:
    p = VIS / src / "gutter.jsonl"
    if not p.exists():
        return {}
    out = {}
    for line in p.read_text().splitlines():
        if line.strip():
            g = json.loads(line)
            if g.get("gutter"):
                out[g["page"]] = g["gutter"]
    return out


def vision_lines(src: str, page: int) -> int | None:
    p = VIS / src / "full" / f"p{page:04d}.json"
    if not p.exists():
        return None
    return sum(1 for ln in json.loads(p.read_text())["lines"] if len(ln["t"].strip()) > 2)


def mistral_gutter(rec: dict) -> float | None:
    """Fallback gutter from Mistral block edges, for pages where the Vision full pass merged FR+EN lines across the
    gutter and yielded none (e.g. PDF pp. 32, 234, 301). Needs >= 1 narrow block on each side and a clear gap
    (short end-of-annex pages such as pp. 266, 288 have one block per column)."""
    W = rec["dimensions"]["width"]
    bs = [b for b in rec.get("blocks") or [] if (b["bottom_right_x"] - b["top_left_x"]) < 0.6 * W
          and len(b.get("content") or "") > 20]
    left = sorted(b["bottom_right_x"] / W for b in bs if (b["top_left_x"] + b["bottom_right_x"]) / 2 < 0.5 * W)
    right = sorted(b["top_left_x"] / W for b in bs if (b["top_left_x"] + b["bottom_right_x"]) / 2 > 0.5 * W)
    if not left or not right:
        return None
    gl, gr = left[int(0.9 * (len(left) - 1))], right[int(0.1 * (len(right) - 1))]
    return round((gl + gr) / 2, 4) if gl < gr else None


def column(b: dict, W: float, g: float | None) -> str:
    if g is None:
        return "full"
    x0, x1 = b["top_left_x"] / W, b["bottom_right_x"] / W
    if x0 < g - 0.05 and x1 > g + 0.05:
        return "full"
    return "fr" if (x0 + x1) / 2 < g else "en"


def note_key(tok: str) -> str:
    tok = tok.replace("\\", "").translate(_SUP)
    return tok if tok.isdigit() else "*" * len(tok)


def load_vlines(src: str, page: int) -> tuple[dict[str, list], float, float]:
    """Vision lines per column (crop passes) and the full pass; page size in points."""
    out, vw, vh = {}, 1.0, 1.0
    for c in ("fr", "en", "full"):
        p = VIS / src / c / f"p{page:04d}.json"
        if p.exists():
            d = json.loads(p.read_text())
            out[c], vw, vh = d["lines"], d["w"], d["h"]
    return out, vw, vh


def process(rec: dict, g: float | None, n_vision: int | None,
            vis: tuple[dict[str, list], float, float] = ({}, 1.0, 1.0)) -> dict:
    W, H = rec["dimensions"]["width"], rec["dimensions"]["height"]
    vlines, vw, vh = vis
    blocks = rec.get("blocks") or []
    roles: list[dict] = []
    if n_vision is not None and n_vision < 3:  # Vision sees (almost) nothing: blank / flyleaf / colour target
        return {**rec, "page_role": "blank",
                "roles": [{"role": "blank", "col": "full", "mistral_type": b["type"]} for b in blocks],
                "notes": [], "markers": [], "issues": ["blank_page_mistral_content_dropped"] if blocks else []}

    for b in blocks:
        y0, y1 = b["top_left_y"] / H, b["bottom_right_y"] / H
        txt = b.get("content") or ""
        col = column(b, W, g)
        role = "body"
        if y1 < 0.12 and FOLIO.match(txt):
            role, col = "folio", "full"
        elif b["type"] == "title" or HEADING.match(txt):
            role = "title"
        elif b["type"] in ("header", "footer") and (y1 < 0.12 or y0 > 0.92) and not NOTE_START.match(txt):
            role = "furniture"  # library stamps, running heads that are not folios, IA footer
        roles.append({"role": role, "col": col, "mistral_type": b["type"], "y0": round(y0, 4), "y1": round(y1, 4)})

    def marker_above(col: str, n: str, y: float) -> bool:
        for b, r in zip(blocks, roles):
            if r["col"] != col or r["role"] not in ("body", "title") or r["y0"] >= y:
                continue
            if any(note_key(num) == n for _, num in iter_markers(b.get("content") or "")):
                return True
        return False

    def opens_notes(i: int, m: re.Match) -> bool:
        """A note-number block opens the notes area only with corroboration: a marker above it in the same
        column, Mistral typing it as page furniture/references, or small type. Otherwise "(1) Conditions à
        remplir…" is an enumeration in the body (PDF p. 45). Mistral `list` blocks never open notes (Series D
        Rules: "(1) a statement of law; (2) …")."""
        r = roles[i]
        if r["y0"] <= 0.5 or blocks[i]["type"] == "list":
            return False
        return (marker_above(r["col"], note_key(m.group(1)), r["y0"])
                or blocks[i]["type"] in ("header", "footer", "references") or small_type(i))

    def small_type(i: int) -> bool:
        """Notes are set in smaller type: median Vision line height inside the block < 0.88 x the column's body
        median (p. 11: notes ~9.7 pt vs body 12.2 pt; p. 45 enumerations 12.6-14.9 pt)."""
        if not vlines:
            return False
        r, b = roles[i], blocks[i]
        pool = vlines.get(r["col"]) or vlines.get("full") or []
        body = [ln["b"][3] - ln["b"][1] for ln in pool if len(ln["t"]) > 20]
        if len(body) < 8:
            return False
        x0, x1 = b["top_left_x"] / W, b["bottom_right_x"] / W
        y0, y1 = b["top_left_y"] / H, b["bottom_right_y"] / H
        inside = [ln["b"][3] - ln["b"][1] for ln in pool if len(ln["t"]) > 8
                  and x0 - 0.01 <= ((ln["b"][0] + ln["b"][2]) / 2) / vw <= x1 + 0.01
                  and y0 - 0.005 <= ((ln["b"][1] + ln["b"][3]) / 2) / vh <= y1 + 0.005]
        return bool(inside) and statistics.median(inside) < 0.88 * statistics.median(body)

    # footnotes per column: first corroborated note-start block in the lower half opens the notes area
    notes: list[dict] = []
    for col in ("fr", "en", "full"):
        idx = sorted((i for i, r in enumerate(roles) if r["col"] == col and r["role"] in ("body", "furniture")),
                     key=lambda i: roles[i]["y0"])
        start_y = None
        cur = None
        for i in idx:
            txt = blocks[i].get("content") or ""
            m = NOTE_START.match(txt)
            if start_y is None:
                if m and opens_notes(i, m):
                    start_y = roles[i]["y0"]
                else:
                    continue
            if roles[i]["y0"] < start_y:
                continue
            if m:
                cur = {"id": f"p{rec['pdf_page']:04d}.{col}.n{note_key(m.group(1))}", "col": col,
                       "n": note_key(m.group(1)), "blocks": [i], "text": txt.strip()}
                notes.append(cur)
            elif cur is not None:
                cur["blocks"].append(i)
                cur["text"] += "\n" + txt.strip()
            roles[i]["role"] = "footnote"
            roles[i]["note_id"] = cur["id"] if cur else None

    for nt in notes:
        bs = [blocks[i] for i in nt["blocks"]]
        nt["bbox"] = [min(b["top_left_x"] for b in bs) / W, min(b["top_left_y"] for b in bs) / H,
                      max(b["bottom_right_x"] for b in bs) / W, max(b["bottom_right_y"] for b in bs) / H]
        nt["bbox"] = [round(v, 4) for v in nt["bbox"]]

    # markers in body/title blocks, linked to a note with the same number in the same column
    by_key = {(nt["col"], nt["n"]): nt["id"] for nt in notes}
    markers, issues = [], []
    for i, (b, r) in enumerate(zip(blocks, roles)):
        if r["role"] not in ("body", "title"):
            continue
        for off, num in iter_markers(b.get("content") or ""):
            k = (r["col"], note_key(num))
            nid = by_key.get(k)
            if nid is None:
                continue  # "1)" without a note on the page: an enumeration, not a marker
            markers.append({"block": i, "offset": off, "n": k[1], "col": r["col"], "note_id": nid})
    linked = {mk["note_id"] for mk in markers}
    for nt in notes:
        nt["linked"] = nt["id"] in linked
        if not nt["linked"]:
            issues.append(f"note_without_marker:{nt['id']}")
    for col in ("fr", "en"):
        a = sorted(n["n"] for n in notes if n["col"] == col)
        b_ = sorted(n["n"] for n in notes if n["col"] == ("en" if col == "fr" else "fr"))
        if col == "fr" and a != b_:
            issues.append(f"fr_en_note_mismatch:fr={a},en={b_}")
    return {**rec, "page_role": "content", "gutter": g, "roles": roles, "notes": notes, "markers": markers,
            "issues": issues}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="pv")
    ap.add_argument("--pages")
    a = ap.parse_args()
    files = sorted((RAW / a.src / "pages").glob("p*.json"))
    if a.pages:
        lo, hi = map(int, a.pages.split("-"))
        files = [f for f in files if lo <= int(f.stem[1:]) <= hi]
    gut = load_gutters(a.src)
    out = OUT / a.src
    out.mkdir(parents=True, exist_ok=True)
    rep = {"pages": 0, "blank": [], "notes": 0, "linked": 0, "issues": {}}
    for f in files:
        rec = json.loads(f.read_text())
        p = rec["pdf_page"]
        g = gut.get(p)
        g_src = "vision"
        if g is None and a.src == "pv":
            g, g_src = mistral_gutter(rec), "mistral"
        res = process(rec, g, vision_lines(a.src, p), load_vlines(a.src, p))
        res["gutter_source"] = g_src if g is not None else None
        (out / f.name).write_text(json.dumps(res, ensure_ascii=False))
        rep["pages"] += 1
        if res["page_role"] == "blank":
            rep["blank"].append(p)
        rep["notes"] += len(res["notes"])
        rep["linked"] += sum(n["linked"] for n in res["notes"])
        if res["issues"]:
            rep["issues"][p] = res["issues"]
    (out / "footnotes_report.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False))
    print(json.dumps({k: (v if k != "issues" else len(v)) for k, v in rep.items()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
