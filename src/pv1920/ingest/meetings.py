"""Meeting and annex identities from the interim section registry."""

import re
from datetime import date

from pv1920.ingest.markdown import md_to_text

ANNEX = re.compile(r"ANNEXE?\s+No\.?\s*([IVX\d]+)(?:\s*(bis))?\.?", re.I)


def annex_number(label: str) -> str | None:
    match = ANNEX.fullmatch(label.strip()) if len(label.strip()) <= 40 else None
    if not match:
        return None
    number = match[1].upper()
    if not number.isdigit():
        values = {"I": 1, "V": 5, "X": 10}
        number = str(sum(-values[c] if i + 1 < len(number) and values[c] < values[number[i + 1]]
                         else values[c] for i, c in enumerate(number)))
    return number + (match[2] or "").lower()


def build_meetings(data: dict, segments: list[dict]) -> tuple[list[dict], list[dict]]:
    meetings, annexes = [], []
    for section in data["sections"]:
        if "n" not in section:
            continue
        title = section.get("title_fr") or section.get("title_en") or ""
        meetings.append({key: section.get(key) for key in
                         ("n", "pdf_start", "pdf_end", "title_fr", "title_en")} |
                        {"date": date.fromisoformat(section["date"]).isoformat(),
                         "public": bool(re.search(r"\(publique|\(public", title, re.I))})
    # Row headings are authoritative; the interim annex registry misses three annexes.
    by_id = {}
    for segment in segments:
        aid = segment.get("annex_id")
        if not aid:
            continue
        if aid in by_id:
            by_id[aid]["pdf_to"] = segment["pdf_to"]
            continue
        labels = {lang: md_to_text(segment.get(f"{lang}_md", "")) or None for lang in ("fr", "en")}
        full = md_to_text(segment.get("full_md", ""))
        if full:
            labels["fr" if re.search(r"ANNEXE\b", full, re.I) else "en"] = full
        annex = {"id": aid, "meeting": segment["meeting"], "number": aid.split(".a", 1)[1],
                 "pdf": segment["pdf_from"], "pdf_to": segment["pdf_to"],
                 "label_fr": labels["fr"], "label_en": labels["en"], "seg_id": segment["id"]}
        annexes.append(annex)
        by_id[aid] = annex
    return meetings, annexes
