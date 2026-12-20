"""Interim reading edition of the Procès-verbaux: one JSON that HTML and DOCX renderers share.

Input : data/derived/mistral/pv/p0001.json (Mistral 4.1 blocks + corrected roles/columns/footnotes)
        data/curated/meeting_starts_ia.json (35 meeting start pages + dates)
Output: data/derived/interim/pv_interim.json

Per page: layout (bilingual | mono2col | full | blank), printed page number, meeting, and `rows`:
  bilingual  rows pair FR and EN blocks whose vertical extents overlap (the printer aligned the columns)
  mono2col   two columns of one language (Index analytique): FR column then EN column, as single-text rows
  full       full-width text/tables (synopsis of earlier plans): blocks in vertical order
Footnotes travel with their page; markers carry note ids. Text stays as Mistral markdown.

  uv run python scripts/build_interim.py
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "data/derived/mistral/pv"
OUT = ROOT / "data/derived/interim/pv_interim.json"

FR_SW = set("le la les de des du et est que qui une un dans pour par au aux sur ne pas il elle sont été cette ces".split())
EN_SW = set("the of and to is that which a an in for by on be not it was were this these has have with".split())
WORD = re.compile(r"[A-Za-zÀ-ÿ']+")
MONTHS = {"June": "06", "July": "07"}


def lang_of(texts: list[str]) -> str | None:
    words = [w.lower() for t in texts for w in WORD.findall(t)]
    fr = sum(w in FR_SW for w in words)
    en = sum(w in EN_SW for w in words)
    if fr + en < 6:
        return None
    return "fr" if fr > en else "en"


def seg(page: dict, i: int) -> dict:
    b, r = page["blocks"][i], page["roles"][i]
    W, H = page["dimensions"]["width"], page["dimensions"]["height"]
    return {
        "i": i,
        "kind": "title" if r["role"] == "title" else b["type"],
        "md": b["content"],
        "bbox": [round(b["top_left_x"] / W, 4), round(b["top_left_y"] / H, 4),
                 round(b["bottom_right_x"] / W, 4), round(b["bottom_right_y"] / H, 4)],
        "markers": [{"offset": m["offset"], "n": m["n"], "note_id": m["note_id"]}
                    for m in page["markers"] if m["block"] == i],
    }


def overlap(a: dict, b: dict) -> float:
    lo, hi = max(a["y0"], b["y0"]), min(a["y1"], b["y1"])
    return max(0.0, hi - lo) / max(1e-6, min(a["y1"] - a["y0"], b["y1"] - b["y0"]))


def pair_rows(page: dict, idx_fr: list[int], idx_en: list[int], idx_full: list[int]) -> list[dict]:
    roles = page["roles"]
    items = [{"i": i, "col": roles[i]["col"], "y0": roles[i]["y0"], "y1": roles[i]["y1"]}
             for i in idx_fr + idx_en]
    parent = {it["i"]: it["i"] for it in items}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    frs = [it for it in items if it["col"] == "fr"]
    ens = [it for it in items if it["col"] == "en"]
    for a in frs:
        for b in ens:
            if overlap(a, b) > 0.3:
                parent[find(a["i"])] = find(b["i"])
    comps: dict[int, list[dict]] = {}
    for it in items:
        comps.setdefault(find(it["i"]), []).append(it)
    rows = []
    for comp in comps.values():
        fr = sorted((c for c in comp if c["col"] == "fr"), key=lambda c: c["y0"])
        en = sorted((c for c in comp if c["col"] == "en"), key=lambda c: c["y0"])
        rows.append({"type": "pair", "y": min(c["y0"] for c in comp),
                     "fr": [seg(page, c["i"]) for c in fr], "en": [seg(page, c["i"]) for c in en]})
    for i in idx_full:
        rows.append({"type": "full", "y": roles[i]["y0"], "full": [seg(page, i)]})
    rows.sort(key=lambda r: r["y"])
    return rows


def build_page(page: dict) -> dict:
    pdf = page["pdf_page"]
    folio = next((page["blocks"][i]["content"] for i, r in enumerate(page["roles"]) if r["role"] == "folio"), None)
    out = {"pdf": pdf, "printed": pdf - 10 if pdf > 10 else None, "folio": folio, "layout": "blank", "rows": [],
           "notes": [{"id": n["id"], "col": n["col"], "n": n["n"],
                      "md": re.sub(r"^\s*(?:\\?\*|\(?[\d¹²³⁴⁵⁶⁷⁸⁹⁰]{1,2}\)?)\)?\s*", "", n["text"], count=1)}
                     for n in page["notes"]]}
    if page["page_role"] == "blank":
        return out
    keep = [i for i, r in enumerate(page["roles"]) if r["role"] in ("body", "title")]
    fr = [i for i in keep if page["roles"][i]["col"] == "fr"]
    en = [i for i in keep if page["roles"][i]["col"] == "en"]
    full = [i for i in keep if page["roles"][i]["col"] == "full"]
    if not keep:
        return out
    lf = lang_of([page["blocks"][i]["content"] for i in fr])
    le = lang_of([page["blocks"][i]["content"] for i in en])
    tables = sum(page["blocks"][i]["type"] == "table" for i in keep)
    if fr and en and lf == "fr" and le == "en" and tables == 0:
        out["layout"] = "bilingual"
        out["rows"] = pair_rows(page, fr, en, full)
    elif fr and en and lf == le and tables == 0 and page.get("gutter"):
        out["layout"] = "mono2col"
        order = sorted(full, key=lambda i: page["roles"][i]["y0"])
        order += sorted(fr, key=lambda i: page["roles"][i]["y0"]) + sorted(en, key=lambda i: page["roles"][i]["y0"])
        out["rows"] = [{"type": "full", "y": page["roles"][i]["y0"], "full": [seg(page, i)]} for i in order]
    else:
        out["layout"] = "full"
        order = sorted(keep, key=lambda i: (page["roles"][i]["y0"], page["roles"][i]["col"]))
        out["rows"] = [{"type": "full", "y": page["roles"][i]["y0"], "full": [seg(page, i)]} for i in order]
    return out


def meeting_table() -> list[dict]:
    starts_file = ROOT / "data/curated/meeting_starts_ia.json"
    if not starts_file.exists():  # earlier location
        starts_file = ROOT / "work/meeting_starts_ia.json"
    starts = json.loads(starts_file.read_text())
    ms = []
    for k, s in enumerate(starts, 1):
        m = re.search(r"(June|July)\s+(\d{1,2})", s["date"] or "")
        iso = f"1920-{MONTHS[m.group(1)]}-{int(m.group(2)):02d}" if m else None
        end = starts[k]["pdf"] - 1 if k < len(starts) else 774
        ms.append({"n": k, "date": iso, "pdf_start": s["pdf"], "pdf_end": end})
    return ms


def first_titles(pages: dict[int, dict], pdf: int) -> tuple[str | None, str | None]:
    p = pages.get(pdf)
    if not p:
        return None, None
    fr = en = None
    pat_fr = re.compile(r"S[ÉE]ANCE", re.I)
    pat_en = re.compile(r"MEETING", re.I)
    for row in p["rows"]:
        for s in row.get("fr", []) + row.get("full", []):
            if fr is None and pat_fr.search(s["md"][:80]):
                fr = clean_title(s["md"])
        for s in row.get("en", []):
            if en is None and pat_en.search(s["md"][:80]):
                en = clean_title(s["md"])
    return fr, en


def clean_title(md: str) -> str:
    t = re.sub(r"\$\^\{?([^}$]*)\}?\$", r"\1", md)  # 2$^{IEME}$ -> 2IEME
    t = re.sub(r"[#*_]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def main() -> None:
    pages = {}
    for f in sorted(SRC.glob("p*.json")):
        pages[int(f.stem[1:])] = build_page(json.loads(f.read_text()))
    meetings = meeting_table()
    for m in meetings:
        m["title_fr"], m["title_en"] = first_titles(pages, m["pdf_start"])
        for p in range(m["pdf_start"], m["pdf_end"] + 1):
            if p in pages:
                pages[p]["meeting"] = m["n"]
        annexes = []
        for p in range(m["pdf_start"], m["pdf_end"] + 1):
            for row in pages.get(p, {}).get("rows", []):
                for s in row.get("fr", []) + row.get("full", []):
                    t = re.sub(r"[#*_]", "", s["md"]).strip()
                    if s["kind"] == "title" and re.match(r"ANNEXE\s+No", t, re.I):
                        en = next((e["md"] for e in row.get("en", []) if e["kind"] == "title"), None)
                        annexes.append({"pdf": p, "label_fr": t, "label_en": re.sub(r"[#*_]", "", en).strip() if en
                                        else None, "anchor": f"p{p:04d}"})
        m["annexes"] = annexes
    sections = [
        {"id": "front", "label": "Front matter and preface", "pdf_start": 1, "pdf_end": 10},
        *[{"id": f"m{m['n']:02d}", "label": f"Meeting {m['n']}", **m} for m in meetings],
        {"id": "index", "label": "Index analytique", "pdf_start": 775, "pdf_end": 796},
    ]
    stats = {k: sum(1 for p in pages.values() if p["layout"] == k) for k in ("bilingual", "mono2col", "full", "blank")}
    doc = {"title": "Procès-verbaux of the Proceedings of the Advisory Committee of Jurists, 16 June – 24 July 1920",
           "source": "Resources/procsverbauxof00leaguoft.pdf (Internet Archive scan, University of Toronto copy)",
           "ocr": "Mistral OCR mistral-ocr-4-1; footnotes/roles corrected by scripts/fix_footnotes.py",
           "status": "uncorrected OCR, not yet reconciled with Apple Vision or proofread",
           "generated": datetime.now(UTC).isoformat(timespec="seconds"),
           "stats": stats, "sections": sections, "pages": [pages[k] for k in sorted(pages)]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(doc, ensure_ascii=False))
    print(json.dumps(stats), f"{OUT.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
