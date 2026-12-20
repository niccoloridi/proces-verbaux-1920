"""Stable row segments with auditable page-break joins."""

import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import yaml

from pv1920 import paths
from pv1920.ingest.markdown import md_to_html, md_to_text, strip_marker
from pv1920.ingest.meetings import annex_number

TERMINAL = '.:;!?»”")'
LANGS = ("fr", "en", "full")
FUNCTION_WORD = re.compile(
    r"(?:\b(?:de|du|des|la|le|les|et|à|au|aux|un|une|par|que|qui|en|sur|pour|dans|avec|ou)|\bl['’])$", re.I)
# A reviewed continuation reads "plusieurs petits / Etats". The adjective is
# outside the function-word rule; keep this reviewed boundary explicit and narrow.
CAPITAL_CONTINUATIONS = {("s0115.05", "s0116.01")}
STOPWORDS = {
    "fr": {"le", "la", "les", "de", "du", "des", "un", "une", "et", "à", "au", "aux", "en", "pour", "dans",
           "sur", "avec", "que", "qui", "est", "sont", "il", "elle", "ce", "ces", "ne", "pas", "par",
           "ou", "l", "d"},
    "en": {"the", "a", "an", "of", "and", "to", "in", "for", "on", "with", "that", "which", "is", "are", "it",
           "he", "she", "this", "these", "not", "by", "or", "from", "as", "be", "shall"},
}


def text_sha(segment: dict) -> str:
    return hashlib.sha256("|".join(segment[f"{lang}_text"] for lang in LANGS).encode()).hexdigest()


def full_language(text: str) -> str:
    words = re.findall(r"[^\W\d_]+", text.lower())
    counts = {lang: sum(word in stopwords for word in words) for lang, stopwords in STOPWORDS.items()}
    if sum(counts.values()) < 6 or counts["fr"] == counts["en"]:
        return "und"
    return max(counts, key=counts.get)


def _join_text(left: str, right: str) -> str:
    if not left or not right:
        return left or right
    if left.endswith("-") and right[0].isalpha():
        return (left[:-1] if right[0].islower() else left) + right
    return left + " " + right


def _join_html(left: str, right: str, before: str, after: str) -> str:
    if left.endswith("</p>") and right.startswith("<p>"):
        end, start = left[:-4], right[3:]
        join = " "
        if before.endswith("-") and after and after[0].isalpha():
            join = ""
            if after[0].islower():
                end = re.sub(r"-(?=(?:</[^>]+>)*$)", "", end)
        return end + join + start
    return left + right


def eligible_pages(data: dict) -> list[dict]:
    return [p for p in data["pages"] if p["layout"] != "blank" and p["pdf"] not in (1, 6)]


def _bbox(blocks: list[dict]) -> list[float] | None:
    boxes = [b["bbox"] for b in blocks if b.get("bbox")]
    if not boxes:
        return None
    return [max(0, min(1, value)) for value in
            (min(b[0] for b in boxes), min(b[1] for b in boxes),
             max(b[2] for b in boxes), max(b[3] for b in boxes))]


def _kind(kinds: set[str]) -> str:
    return next(iter(kinds)) if len(kinds) == 1 and kinds <= {"title", "text", "list", "table"} else "mixed"


def make_segments(data: dict, texts: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    if texts is None:
        texts = yaml.safe_load((paths.CURATED / "texts.yaml").read_text())["texts"]
    segments, merges = [], []
    previous_page = []
    annex_id = None
    last_meeting = None
    for page in eligible_pages(data):
        pdf, meeting = page["pdf"], page.get("meeting")
        if meeting != last_meeting:
            annex_id = None
        last_meeting = meeting
        notes = {note["id"]: note for note in page["notes"]}
        marked = {m["note_id"] for row in page["rows"] for lang in LANGS for block in row.get(lang, [])
                  for m in block.get("markers", [])}
        orphaned = [note for note in page["notes"] if note["id"] not in marked]
        current_page = []
        if len(page["rows"]) > 99:
            raise ValueError(f"PDF {pdf}: row exceeds frozen two-digit ID range (99)")
        for row_ord, row in enumerate(page["rows"], 1):
            labels = [" ".join(md_to_text(b["md"]) for b in row.get(lang, []))
                      for lang in ("fr", "full")]
            number = next((n for label in labels if (n := annex_number(label)) is not None), None)
            if number is not None and meeting is not None:
                annex_id = f"m{meeting}.a{number}"
            doc = "front" if pdf <= 10 else "index" if pdf >= 775 else "annex" if annex_id else "minutes"
            kinds = {b["kind"] for lang in LANGS for b in row.get(lang, [])}
            segment = {"id": f"s{pdf:04d}.{row_ord:02d}", "meeting": meeting, "doc": doc,
                       "annex_id": annex_id, "pdf_from": pdf, "pdf_to": pdf,
                       "printed_from": page.get("printed"), "ord": len(segments) + 1,
                       "layout": page["layout"], "kind": _kind(kinds), "row_type": row["type"],
                       "bbox_fr": _bbox(row.get("fr", [])), "bbox_en": _bbox(row.get("en", [])),
                       "bbox_full": _bbox(row.get("full", [])), "notes": [], "merged_ids": [],
                       "page_markers": [{"pdf": pdf, "printed": page.get("printed")} ]}
            for lang in LANGS:
                blocks = row.get(lang, [])
                segment[f"{lang}_md"] = "\n".join(b["md"] for b in blocks)
                segment[f"{lang}_html"] = "".join(md_to_html(b["md"], b.get("markers", []), notes)
                                                  for b in blocks)
                segment[f"{lang}_text"] = " ".join(md_to_text(strip_marker(b["md"], b.get("markers", [])))
                                                   for b in blocks).strip()
                segment["notes"].extend(m["note_id"] for b in blocks for m in b.get("markers", []))
                for note in orphaned[:]:
                    if blocks and note["col"] == lang:
                        token = f"\x01{note['id']}\x02"
                        segment[f"{lang}_html"] += md_to_html(token, [], notes)
                        segment["notes"].append(note["id"])
                        orphaned.remove(note)
            segments.append(segment)
            segment["parts"] = [{"pdf": pdf, **{f"{lang}_md": segment[f"{lang}_md"] for lang in LANGS}}]
            segment["section"] = "front" if pdf <= 10 else "index" if pdf >= 775 else f"m{meeting:02d}"
            segment["text_id"] = next((t["id"] for t in texts if t.get("src") == "pv"
                                       and t["pdf"][0] <= pdf <= t["pdf"][1]), None)
            current_page.append(segment)

        # Compare the last/first row of each type across consecutive nonblank pages.
        for row_type, lang in (("pair", "fr"), ("full", "full")):
            left = next((s for s in reversed(previous_page) if s["row_type"] == row_type), None)
            right = next((s for s in current_page if s["row_type"] == row_type), None)
            if not left or not right:
                continue
            if row_type == "full" and {left["layout"], right["layout"]} & {"mono2col", "full"}:
                continue
            before, after = left[f"{lang}_text"].rstrip(), right[f"{lang}_text"].lstrip()
            continuation = after and (after[0].islower() or (
                row_type == "pair" and after[0].isupper() and right["kind"] != "title"
                and (before.endswith("-") or FUNCTION_WORD.search(before)
                     or (left["id"], right["id"]) in CAPITAL_CONTINUATIONS)))
            if (not before or not after or before[-1] in TERMINAL or not continuation
                    or any(left[key] != right[key] for key in ("meeting", "doc", "annex_id"))):
                continue
            merges.append({"id": left["id"], "merged_id": right["id"], "before": before[-60:],
                           "after": after[:60], "from_pdf": left["pdf_to"], "to_pdf": pdf})
            for column in LANGS:
                text_key, html_key, md_key = (f"{column}_{form}" for form in ("text", "html", "md"))
                left[html_key] = _join_html(left[html_key], right[html_key], left[text_key], right[text_key])
                left[text_key] = _join_text(left[text_key], right[text_key])
                left[md_key] = "\n".join(part for part in (left[md_key], right[md_key]) if part)
                key = f"bbox_{column}"
                if not left["merged_ids"]:
                    left[key] = [{"pdf": left["pdf_from"], "bbox": left[key]}]
                left[key].append({"pdf": pdf, "bbox": right[key]})
            left["pdf_to"] = pdf
            left["merged_ids"].append(right["id"])
            left["page_markers"].extend(right["page_markers"])
            left["parts"].extend(right["parts"])
            left["notes"].extend(right["notes"])
            if left["kind"] != right["kind"]:
                left["kind"] = "mixed"
            segments.remove(right)
            # Retain this page's position for multi-page continuation chains.
            current_page[current_page.index(right)] = left
        previous_page = current_page
    section_orders = Counter()
    for order, segment in enumerate(segments, 1):
        segment["ord"] = order
        section_orders[segment["section"]] += 1
        segment["ord_in_meeting"] = section_orders[segment["section"]]
        segment["lang"] = "both" if segment["row_type"] == "pair" else full_language(segment["full_text"])
        segment["align_flag"] = ("one_sided" if segment["row_type"] == "pair"
                                 and bool(segment["fr_text"]) != bool(segment["en_text"]) else None)
        segment["text_sha"] = text_sha(segment)
    return segments, merges


def build_segments(input_path: Path | None = None, output_dir: Path | None = None) -> dict:
    input_path, output_dir = input_path or paths.INTERIM, output_dir or paths.SEGMENTS
    raw = input_path.read_bytes()
    data = json.loads(raw)
    segments, merges = make_segments(data)
    provenance = {"input_sha256": hashlib.sha256(raw).hexdigest(),
                  "build_utc": datetime.now(UTC).isoformat(), "version": "2",
                  "counts": {"rows": sum(len(p["rows"]) for p in eligible_pages(data)),
                             "segments": len(segments), "merges": len(merges),
                             "per_doc": dict(Counter(s["doc"] for s in segments)),
                             "notes": sum(len(p["notes"]) for p in data["pages"])}, "merges": merges}
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "segments.jsonl").write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in segments), encoding="utf-8")
    (output_dir / "prov.json").write_text(
        json.dumps(provenance, ensure_ascii=False, indent=2), encoding="utf-8")
    return provenance
