"""Explicit renumbering evidence only; offsets always index the original segment markdown."""

import re

from .units import NUMBER, clean, number

NUM = rf"(?P<num>{NUMBER})(?!\w)"
REF = re.compile(rf"(?:articles?|art\.)\s+({NUMBER})(?!\w)", re.I)
PAREN = re.compile(r"\((?:ancien(?:s|ne|nes)?|former(?:ly)?|old numbers?)\s+[^)]+\)", re.I)
TRIGGER = re.compile(
    r"devient|deviendra|deviennent|portera\s+le\s+n[o°]\.?:?|sera\s+numéroté|renuméroté|"
    r"becomes|renumbered|was now numbered|was previously|formerly|"
    r"(?:prend|prennent)\s+le(?:s)?\s+numéro(?:s)?|"
    r"nouvel\s+article|new\s+article|ancien\s+article|former\s+article", re.I)
NEW = re.compile(rf"(?:nouvel|new)\s+article\s+({NUMBER})(?!\w)", re.I)
OLD = re.compile(rf"(?:ancien(?:ne)?|former|old)\s+article\s+({NUMBER})(?!\w)", re.I)
LEDGER_HEAD = re.compile(r"^Articles?\s+(\d+(?:\s*(?:to|and|et|à|[—–,-])\s*\d+)*)\.?$", re.I)


def evidence(row, lang, start=0, end=None):
    raw = row.get(f"{lang}_md", "")
    end = len(raw) if end is None else end
    return {"seg_id": row["id"], "lang": "fr" if lang == "full" else lang,
            "source_field": f"{lang}_md", "start": start, "end": end, "quote": raw[start:end]}


def numbers(text):
    """Expand ledger ranges but keep bis/ter suffixes intact."""
    text = clean(text)
    match = re.search(r"(\d+)\s*(?:to|à|[—–-])\s*(\d+)", text, re.I)
    if match:
        a, b = int(match[1]), int(match[2])
        if 0 < b - a < 100:
            return [str(n) for n in range(a, b + 1)]
    return [number(m[0]) for m in re.finditer(NUMBER, text, re.I)]


def harvest(segments):
    cues, seen = [], set()
    previous = {}

    def add(kind, source, target, ev, **extra):
        key = (kind, source, target, ev["seg_id"], ev["lang"], ev["start"], ev["end"])
        if key in seen:
            return
        seen.add(key)
        cues.append({"id": f"cue.{ev['seg_id']}.{ev['lang']}.{ev['start']}.{len(cues) + 1}",
                     "kind": kind, "from": {"num": source}, "to": {"num": target},
                     "evidence": ev, **extra})

    for row in segments:
        for lang in ("fr", "en", "full"):
            raw = row.get(f"{lang}_md", "")
            if not raw:
                continue
            plain = clean(raw)
            key = (row.get("meeting"), lang)
            ledger_head = LEDGER_HEAD.fullmatch(plain)
            if ledger_head:
                previous[key] = (numbers(ledger_head[1]), row)
            covered = []
            for match in PAREN.finditer(raw):
                prefix = list(REF.finditer(raw[:match.start()]))
                target = number(prefix[-1][1]) if prefix else None
                # A paragraph number after the comma is not a former article number.
                sources = numbers(re.split(r",|alinéa|para\.", match[0], flags=re.I)[0])
                for source in sources:
                    add("merge" if len(sources) > 1 else "derived_from", source, target,
                        evidence(row, lang, prefix[-1].start() if prefix else match.start(), match.end()))
                covered.append(match.span())
            old = list(OLD.finditer(raw))
            new = list(NEW.finditer(raw))
            ranges = re.search(r"Articles formerly numbered\s+(.*?)\s+were now numbered\s+([^.]*)",
                               raw, re.I)
            if ranges:
                sources, targets = numbers(ranges[1]), numbers(ranges[2])
                if len(sources) == len(targets):
                    for a, b in zip(sources, targets, strict=True):
                        add("renumber", a, b, evidence(row, lang))
                    covered.append((0, len(raw)))
            shifted = re.search(r"former numbers\s+(.*?)\s+now became numbers\s+([^.]*)", raw, re.I)
            if shifted:
                sources, targets = numbers(shifted[1]), numbers(shifted[2])
                if len(sources) == len(targets):
                    for a, b in zip(sources, targets, strict=True):
                        add("renumber", a, b, evidence(row, lang, shifted.start(), shifted.end()))
                    covered.append(shifted.span())
            # PDF 623 states both the parent article and the two resulting articles explicitly.
            if old and new:
                source = number(old[0][1])
                targets = [number(m[1]) for m in new]
                carried = re.search(rf"portera\s+le\s+n[o°]\.?\s*({NUMBER})", raw, re.I)
                if carried:
                    targets.insert(0, number(carried[1]))
                for target in dict.fromkeys(targets):
                    add("split" if len(set(targets)) > 1 else "derived_from", source, target,
                        evidence(row, lang), paragraphs=re.findall(r"alinéas?\s+([\d àet]+)", raw))
                covered.append((0, len(raw)))
            for match in TRIGGER.finditer(raw):
                if any(a <= match.start() < b for a, b in covered):
                    continue
                trigger = match[0].lower()
                ev = evidence(row, lang)  # full segment makes interpretation reviewable
                before, after = raw[:match.start()], raw[match.end():]
                refs = list(REF.finditer(before))
                source = number(refs[-1][1]) if refs else None
                target_match = re.match(rf"\s*(?:as\s+|article\s+|n[o°]\.\s*)?({NUMBER})(?!\w)", after, re.I)
                target = number(target_match[1]) if target_match else None
                if trigger.startswith(("nouvel", "new")):
                    if target:
                        add("new", None, target, ev)
                elif trigger.startswith(("ancien", "former", "was previously")):
                    if target:
                        add("derived_from", target, source, ev)
                else:
                    context = previous.get(key)
                    sources = numbers(before[refs[-1].start():]) if refs else context[0] if context else []
                    targets = numbers(after.split(".")[0])
                    if len(sources) == len(targets) and sources:
                        for a, b in zip(sources, targets, strict=True):
                            add("renumber", a, b, ev,
                                **({"context": evidence(context[1], lang)} if not source and context else {}))
                    elif target:
                        add("renumber", source, target, ev)
    return cues


def meeting31_ledger(segments):
    """Per-article outcomes and explicit names; stop before the whole-plan roll call."""
    records, articles, speaker = [], [], None
    for row in segments:
        if row.get("meeting") != 31 or not 655 <= row["pdf_from"] <= 661:
            continue
        raw = row.get("en_md", "")
        text = clean(raw)
        if "plan as a whole" in text:
            break
        head = LEDGER_HEAD.fullmatch(text)
        if head:
            articles = numbers(head[1])
            speaker = None
            continue
        if not articles:
            continue
        named = {"against": [], "abstain": []}
        abstains = re.search(r"abstain|did not vote|not take part in the vote", text, re.I)
        against = re.search(r"voted? against", text, re.I)
        names = [("lapradelle", r"DE LAPRADELLE"), ("hagerup", r"HAGERUP"),
                 ("ricci-busatti", r"RICCI[-\s]BUSATTI"), ("altamira", r"ALTAMIRA"),
                 ("adatci", r"ADATCI"), ("root", r"\bROOT\b"), ("loder", r"LODER"),
                 ("phillimore", r"PHILLIMORE"), ("fernandes", r"FERNANDES"),
                 ("descamps", r"DESCAMPS")]
        line_speakers = []
        for person, pattern in names:
            if re.search(pattern, text, re.I):
                line_speakers.append(person)
                if abstains:
                    named["abstain"].append(person)
                if against:
                    named["against"].append(person)
        context = None
        if abstains and not line_speakers and speaker and re.match(r"^(?:As he|He)\b", text):
            named["abstain"].append(speaker[0])
            context = evidence(speaker[1], "en")
        if len(line_speakers) == 1:
            speaker = (line_speakers[0], row)
        outcomes = []
        renumbered = re.search(r"renumbered|was now numbered|were now numbered", text, re.I)
        adopted = re.search(r"Article(?:\s+\d+)?\s+(?:was\s+)?adopted|^Adopted|^Approved|"
                            r"^This Article was adopted|Article was approved|no amendment was made|"
                            r"Paragraphs?\s+\d.*?were adopted|two first Paragraphs were adopted", text, re.I)
        if renumbered:
            outcomes.append("renumbered")
        elif adopted:
            outcomes.append("adopted")
        if abstains:
            outcomes.append("abstain")
        if against:
            outcomes.append("against")
        for outcome in outcomes:
            targets = articles
            if outcome == "renumbered":
                old_range = re.search(r"Articles formerly numbered\s+(.*?)\s+were now numbered", text, re.I)
                shifted_range = re.search(r"former numbers\s+(.*?)\s+now became numbers", text, re.I)
                if old_range:
                    targets = numbers(old_range[1])
                elif shifted_range:
                    targets = list(dict.fromkeys([*targets, *numbers(shifted_range[1])]))
            explicit = re.search(r"against Articles?\s+([\d and—-]+)", text, re.I)
            if outcome == "against" and explicit:
                targets = numbers(explicit[1])
            for article in targets:
                records.append({"article": article, "outcome": outcome, "named": named,
                                "quote": raw, "evidence": evidence(row, "en"),
                                **({"context": context} if context else {})})
    return records
