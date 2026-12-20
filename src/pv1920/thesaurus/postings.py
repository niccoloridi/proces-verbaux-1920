"""Direct postings with original-text offsets; never materialise ancestor postings."""

import json
import re
import unicodedata

from pv1920.annotate.validate import quote_ok

from .candidates import labels


def normalized(text):
    chars, offsets = [], []
    for i, char in enumerate(text):
        for c in unicodedata.normalize("NFKD", char.casefold()):
            if not unicodedata.combining(c):
                chars.append(c)
                offsets.append(i)
    return "".join(chars), offsets


def pattern(label):
    value, _ = normalized(label)
    tokens = re.findall(r"\w+", value)
    return re.compile(r"(?<!\w)" + r"[\W_]+".join(map(re.escape, tokens)) + r"(?!\w)") if tokens else None


def build(concepts, segments, page_segments, annotation_files):
    postings, warnings = [], []
    by_id = {c["id"]: c for c in concepts}
    for c in concepts:
        for sid in sorted({sid for p in c.get("pages", []) for sid in page_segments.get(p, [])}):
            cited = sorted(set(c.get("pages", [])) & set(segments[sid]["pdf_pages"]))
            postings.append(
                {
                    "concept": c["id"],
                    "seg_id": sid,
                    "source": "printed",
                    "weight": 0.3,
                    "evidence": {"pages": cited},
                }
            )
    rules = [
        (c, label, pattern(label))
        for c in concepts
        if not c.get("is_facet") and c["id"] != "theme.instruments"
        for label in labels(c)
    ]
    # Normalise each segment once; preserve a mapping to original Unicode character offsets.
    for sid, segment in segments.items():
        if segment["doc"] == "index":
            continue
        for lang, text in segment["texts"].items():
            value, offsets = normalized(text)
            seen = set()
            for c, label, regex in rules:
                if regex is None:
                    continue
                for match in regex.finditer(value):
                    start, end = offsets[match.start()], offsets[match.end() - 1] + 1
                    key = (c["id"], start, end)
                    if key in seen:
                        continue
                    seen.add(key)
                    weight = (
                        1.0
                        if len(label.split()) >= 2 or c["type"] in ("person", "state", "instrument")
                        else 0.6
                    )
                    postings.append(
                        {
                            "concept": c["id"],
                            "seg_id": sid,
                            "source": "rule",
                            "weight": weight,
                            "evidence": {
                                "lang": lang,
                                "start": start,
                                "end": end,
                                "quote": text[start:end],
                                "label": label,
                            },
                        }
                    )
    # Model-assisted tags are anchored exactly as the annotation validator anchors them: typography-normalised
    # matching, and a quote labelled fr/en on a segment whose text sits in full_text is matched there. The
    # stored quote is the source's own span. One model tag per (concept, segment): files are read in order,
    # so the original pass wins over later re-validated rows (audit of rejected tags, 2026-11-24).
    tagged = set()
    for file in annotation_files:
        for number, line in enumerate(file.read_text().splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                sid, cid, lang, quote = (row[k] for k in ("seg_id", "concept", "lang", "quote"))
                if cid not in by_id or sid not in segments or lang not in ("fr", "en", "full") or not quote:
                    raise ValueError("unknown concept/segment/language or empty quote")
                texts = segments[sid]["texts"]
                span = quote_ok(texts.get(lang, "") or "", quote)
                if span is None and lang in ("fr", "en") and not (texts.get(lang) or "").strip():
                    lang = "full"
                    span = quote_ok(texts.get("full", "") or "", quote)
                if span is None:
                    raise ValueError("quote is not verbatim in the segment language")
                if (cid, sid) in tagged:  # validated first, so an invalid duplicate is still reported
                    continue
                start, end = span
                tagged.add((cid, sid))
                postings.append(
                    {
                        "concept": cid,
                        "seg_id": sid,
                        "source": "llm",
                        "weight": 1.0,
                        "evidence": {
                            "lang": lang,
                            "start": start,
                            "end": end,
                            "quote": texts[lang][start:end],
                            "file": file.name,
                            "line": number,
                        },
                    }
                )
            except (KeyError, ValueError, TypeError) as exc:
                warnings.append({"file": file.name, "line": number, "error": str(exc)})
    unique = {
        (p["concept"], p["seg_id"], p["source"], json.dumps(p["evidence"], sort_keys=True)): p
        for p in postings
    }
    return list(unique.values()), warnings
