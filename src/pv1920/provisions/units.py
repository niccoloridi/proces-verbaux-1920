"""Extract source-backed provision units, keeping OCR and missing translations visible."""

import re
from collections import Counter

ROMAN = {"I": "1", "II": "2", "III": "3", "IV": "4", "PREMIER": "1", "FIRST": "1"}
NUMBER = r"(?:premier|first|\d+(?:er|st)?\s*(?:quater|bis|ter)?)"
ARTICLE = re.compile(rf"^(?:Article|Art\.)\s+({NUMBER})(?!\w)\s*([.]?)(\s*\([^)]*\))?", re.I)
CHAPTER = re.compile(r"^(?:CHAPITRE|CHAPTER)\s+(\d+|[IVX]+|PREMIER|FIRST)\b[. :—-]*(.*)$", re.I)


def clean(text):
    """Remove presentation markup, including OCR's LaTeX ordinal suffixes."""
    text = re.sub(r"\$?\^\{([^}]+)\}\$?", r"\1", text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[#$*]", "", text)
    return text.strip()


def number(text):
    text = re.sub(r"\s+", "", text.lower())
    if text in {"premier", "first"}:
        return "1"
    return re.sub(r"^(\d+)(?:er|st)", r"\1", text)


def num_sort(num):
    match = re.fullmatch(r"(\d+)(bis|ter|quater)?", num)
    return int(match[1]) * 10 + {None: 0, "bis": 1, "ter": 2, "quater": 3}[match[2]] if match else 0


def heading(text):
    """Return heading metadata plus its inline body; references in prose do not match."""
    text = clean(text)
    match = ARTICLE.match(text)
    if not match:
        return None
    tail = text[match.end():].lstrip(" .:—–-\n")
    # A heading may be followed immediately by the provision, but not a reference's comma.
    if tail.startswith(",") or re.match(r"du\s+[Pp]rojet\b", tail):
        return None
    return {"num": number(match[1]), "heading": text[:match.end()].strip(),
            "note": (match[3] or "").strip(), "body": tail}


def box(row):
    value = row.get("bbox_full") or row.get("bbox_fr") or [0, 0, 1, 1]
    return value[0]["bbox"] if value and isinstance(value[0], dict) else value


def source_rows(text, segments):
    """The mono pages have deliberations at left, actual French provisions at right."""
    selected = [r for r in segments if text["pdf"][0] <= r["pdf_from"] <= text["pdf"][1]]
    result = []
    for row in selected:
        annex = str(text.get("annex", ""))
        if text["stage"] == "S0" and row.get("annex_id") != f"m{text['meeting']}.a{annex}":
            continue
        fr, en = row.get("fr_md", ""), row.get("en_md", "")
        mono = bool(row.get("full_md")) and text["stage"] == "S2"
        if mono:
            fr = row["full_md"]
            b = box(row)
            centered = b[0] > .32 and (b[2] < .72 or heading(fr))
            right = b[0] >= .48 and b[2] >= .8
            if not (centered or right):
                continue
            boxes = row.get("bbox_full")
            if (right and boxes and isinstance(boxes[0], dict) and len(boxes) == 2
                    and boxes[1]["bbox"][0] < .2 and fr.count("\n") == 1):
                # The segment build joined a right-column provision to next page's left-column minutes.
                # The two-block case has one unambiguous join boundary; retain an audit.
                start = fr.index("\n")
                issue = {"text_id": text["id"], "issue": "cross_column_merge_excluded",
                         "seg_id": row["id"], "start": start, "end": len(fr), "quote": fr[start:]}
                row = {**row, "source_warnings": [issue], "pdf_to": row["pdf_from"]}
                fr = fr[:start]
        result.append({**row, "fr": clean(fr), "en": clean(en), "mono": mono})
    # The segment build preserves column OCR order on mono pages; restore the interleaved vertical order.
    return sorted(result, key=lambda r: (r["pdf_from"], box(r)[1] if r["mono"] else r["ord"]))


def _pieces(row, bare=False):
    """Some OCR blocks contain several heading lines; retain one alinéa per segment otherwise."""
    fr, en = row["fr"], row["en"]
    if bare:
        # This reprint labels Arts. 29–32 with bare numbers; 1–4 are list items in Art. 31.
        fr = re.sub(r"(?m)^(29|30|31|32)\.\s*[—–-]?\s*", r"Article \1. ", fr)
        en = re.sub(r"(?m)^(29|30|31|32)\.\s*[—–-]?\s*", r"Article \1. ", en)
    # The Loder block has six inline 'Article N conforme...' provisions.
    pattern = r"(?=^Article\s)"
    fr_parts = [p.strip() for p in re.split(pattern, fr, flags=re.M) if p.strip()]
    en_parts = [p.strip() for p in re.split(pattern, en, flags=re.M) if p.strip()]
    for i, part in enumerate(fr_parts or [""]):
        other = en_parts[i] if i < len(en_parts) else ""
        yield part, other


def extract_text(text, rows):
    """Extract a registered text. Unnumbered proposals use an explicitly flagged 'u1' unit."""
    if text["stage"] == "R":
        return [], []
    versions, warnings = [], []
    chapter, title_fr, title_en, current, waiting_title = "0", "", "", None, False
    bare = text["id"] == "S0.m24.a3"

    def start(num, fr, en, row, note="", implicit=False):
        return {"text_id": text["id"], "stage": text["stage"], "chapter": chapter,
                "chapter_title_fr": title_fr, "chapter_title_en": title_en, "num": num,
                "num_sort": num_sort(num), "heading_fr": fr, "heading_en": en, "heading_note": note,
                "paras": [], "seg_ids": [row["id"]], "pdf_from": row["pdf_from"],
                "pdf_to": row["pdf_to"], "authors": text.get("authors", []),
                "src": text["src"], "meeting": text.get("meeting"),
                "flags": ["unnumbered"] if implicit else []}

    def finish():
        if current:
            current["fr"] = "\n\n".join(p["fr"] for p in current["paras"] if p["fr"])
            current["en"] = "\n\n".join(p["en"] for p in current["paras"] if p["en"])
            if current["fr"]:
                if not current["en"]:
                    current["flags"].append("en_missing")
                versions.append(current)
            else:
                warnings.append({"text_id": text["id"], "num": current["num"],
                                 "issue": "heading_without_provision_text", "seg_ids": current["seg_ids"]})

    explicit = bare or any(heading(r["fr"]) for r in rows)
    body_started = False
    unnumbered = 0
    for row in rows:
        warnings.extend(row.get("source_warnings", []))
        fr, en = row["fr"], row["en"]
        if not (fr or en):
            continue
        ch = CHAPTER.match(fr) or CHAPTER.match(en)
        if ch:
            finish()
            current = None
            chapter = ROMAN.get(ch[1].upper(), ch[1])
            title_fr, title_en = "", ""
            waiting_title = True
            continue
        if waiting_title:
            title_fr, title_en = fr, en
            waiting_title = False
            if not heading(fr):
                continue
            title_fr, title_en = "", ""
        # An annex marker ends the previous unit, even where the curated range spans two annexes.
        if re.match(r"^ANNEX(?:E)?\s", fr, re.I):
            finish()
            current, body_started = None, False
            continue
        if not explicit:
            if row.get("kind") == "title" or row.get("role") == "title":
                continue
            if not body_started and (fr.startswith("(Voir") or fr.startswith("(See") or
                                     fr.startswith("(signé") or ("présenté" in fr and row == rows[1])):
                continue
            placeholder = re.match(r"^(?:Art\.|Article)\s+\.\s*(?:\.\s*)*", fr)
            if placeholder and body_started:
                finish()
                current, body_started = None, False
            if not body_started:
                unnumbered += 1
                current = start(f"u{unnumbered}", "Proposition sans numéro", "Unnumbered proposal",
                                row, implicit=True)
                body_started = True
            if placeholder:
                row = {**row, "fr": fr[placeholder.end():],
                       "en": re.sub(r"^(?:Art\.|Article)\s+\.\s*(?:\.\s*)*", "", en)}
        for part, other in _pieces(row, bare):
            h, eh = heading(part), heading(other)
            if h:
                # Repeated amendment paragraphs belong to the same numbered article.
                if not (current and current["num"] == h["num"] and h["body"].startswith("par.")):
                    finish()
                    current = start(h["num"], h["heading"], eh["heading"] if eh else "", row, h["note"])
                part, other = h["body"], eh["body"] if eh else other
            if not current:
                continue
            if row.get("kind") == "title" and not h:
                finish()
                current = None
                continue
            if part or other:
                current["paras"].append({"n": len(current["paras"]) + 1, "fr": part, "en": other,
                                         "seg_id": row["id"]})
            if row["id"] not in current["seg_ids"]:
                current["seg_ids"].append(row["id"])
            current["pdf_to"] = max(current["pdf_to"], row["pdf_to"])
    finish()
    # Prefer the bilingual reprint to the duplicate French-only deliberation table.
    # The first S2b annex omits chapter labels. The following bilingual reprint supplies
    # unambiguous chapter numbers for those same article labels (no content matching).
    if text["id"] == "S2b":
        chapter_by_num = {v["num"]: v["chapter"] for v in versions if v["en"] and v["chapter"] != "0"}
        titles = {v["chapter"]: (v["chapter_title_fr"], v["chapter_title_en"])
                  for v in versions if v["en"] and v["chapter"] != "0"}
        for version in versions:
            if version["chapter"] == "0" and version["num"] in chapter_by_num:
                version["chapter"] = chapter_by_num[version["num"]]
                version["chapter_title_fr"], version["chapter_title_en"] = titles[version["chapter"]]
    groups = {}
    for version in versions:
        groups.setdefault((version["chapter"], version["num"]), []).append(version)
    unique = []
    for candidates in groups.values():
        best = max(candidates, key=lambda v: (bool(v["en"]), len(v["fr"])))
        unique.append(best)
        if len(candidates) > 1:
            best["alternate_sources"] = [v for v in candidates if v is not best]
            warnings.append({"text_id": text["id"], "num": best["num"], "issue": "duplicate_reprint",
                             "selected_seg_ids": best["seg_ids"]})
    chapters_by_num = {}
    for version in unique:
        chapters_by_num.setdefault(version["num"], set()).add(version["chapter"])
    restarts = any(len(chapters) > 1 for chapters in chapters_by_num.values())
    unique.sort(key=lambda v: (int(v["chapter"]), v["num_sort"], v["pdf_from"]))
    for version in unique:
        suffix = f".c{version['chapter']}" if restarts else ""
        version["id"] = f"{text['id']}{suffix}.a{version['num']}"
        for para in version["paras"]:
            para["id"] = f"{version['id']}#p{para['n']}"
    return unique, warnings


def extract_pv(texts, segments):
    versions, warnings = [], []
    for text in texts:
        if text["src"] == "pv":
            units, issues = extract_text(text, source_rows(text, segments))
            versions.extend(units)
            warnings.extend(issues)
    return versions, warnings


def d01_rows(text, pages, lang):
    rows = []
    for page in pages:
        pdf = page["pdf_page"]
        if (pdf % 2 == 0) != (lang == "fr"):
            continue
        for i, (block, role) in enumerate(zip(page["blocks"], page["roles"], strict=True)):
            if role["role"] not in {"body", "title", "list"}:
                continue
            content = clean(block["content"])
            rows.append({"id": f"d01.p{pdf:04d}.b{i + 1:02d}", "pdf_from": pdf, "pdf_to": pdf,
                         "fr": content, "en": "", "kind": "text", "role": role["role"]})
    return rows


def extract_d01(text, pages):
    fr, warnings = extract_text(text, d01_rows(text, pages, "fr"))
    en, _ = extract_text(text, d01_rows(text, pages, "en"))
    translations = {v["num"]: v for v in en}
    for version in fr:
        translation = translations.get(version["num"])
        if not translation:
            continue
        version["en"] = translation["fr"]
        version["heading_en"] = translation["heading_fr"]
        version["chapter_title_en"] = translation["chapter_title_fr"]
        version["seg_ids"] += translation["seg_ids"]
        version["pdf_to"] = max(version["pdf_to"], translation["pdf_to"])
        version["flags"] = [f for f in version["flags"] if f != "en_missing"]
        version["paragraph_alignment"] = "facing-page block order; not verified sentence alignment"
        # Facing pages may split paragraphs differently: retain each language's block boundary.
        for i in range(max(len(version["paras"]), len(translation["paras"]))):
            if i == len(version["paras"]):
                version["paras"].append({"n": i + 1, "fr": "", "en": "", "seg_id": None,
                                         "id": f"{version['id']}#p{i + 1}"})
            para = version["paras"][i]
            if i < len(translation["paras"]):
                para["en"] = translation["paras"][i]["fr"]
                para["seg_id_en"] = translation["paras"][i]["seg_id"]
    assert Counter(v["num"] for v in fr) == Counter(v["num"] for v in en), "D01 heading mismatch"
    return fr, warnings
