"""Parse the printed analytical index, retaining source text and reference diagnostics.

Ranges expand inclusively. ``seq.`` marks only the named page: its unspecified
end is never guessed. Preface/note references retain their raw spelling and are
flagged; Roman preface folios have no inferred Arabic-page mapping.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from pv1920.paths import PDF_PRINTED_OFFSET

Record = dict[str, Any]
NUMBER = re.compile(r"(?<![\w/])(\d+)(?:\s*[/–-]\s*(\d+))?(?![\w/])")
ARTICLE = re.compile(r"Arts?\.\s*(\d+(?:bis)?)(?:/(\d+))?\s*[—–-]\s*", re.I)
SEE = re.compile(r"\b(?:voir(?:\s+aussi)?|see(?:\s+also)?|cf\.)\s+", re.I)
PERSON = re.compile(
    r"^(.+?,\s*(?:M\.(?:\s+(?:Raoul|Albert|Léon|Louis|van|de|le Baron|R\.))*|Mr\.\s+Elihu|"
    r"Sir\s+\w+|Chancellor|Lord|Baron))(?:[.,:]|\s*[—–])?\s*",
    re.I,
)
BOUNDS = {"fr": (775, 780), "en": (781, 786)}


def clean_label(text: str) -> str:
    """Remove OCR Markdown decoration without destroying words or article numbers."""
    text = re.sub(r"\$\^\{[^}]*\}\$", "", text)
    text = re.sub(r"\\?\*|^\s*#+\s*", "", text)
    return re.sub(r"\s+", " ", text).strip(" \t\n,;:.—[]")


def range_end(start: int, end: str) -> int:
    """Expand 224/32, 615/6 and rollover forms such as 1198/200."""
    value = int(end)
    if len(end) < len(str(start)):
        scale = 10 ** len(end)
        value += start // scale * scale
        if value < start:
            value += scale
    if value < start:
        raise ValueError(f"Descending range {start}/{end}")
    return value


def extract_see(text: str) -> tuple[str, list[str]]:
    """Extract textual cross-references; numeric cf./see references remain pages."""
    targets: list[str] = []

    def replace(match: re.Match) -> str:
        body = match.group(0)
        cue = SEE.search(body)
        if cue is None:
            return body
        target = body[cue.end() :].strip(" .;:()")
        if re.match(r"\d", target):
            return body
        # A missing closing parenthesis in the English Double vote entry must
        # not swallow its explicit page references.
        numeric = re.search(r"\s+(?=\d)", target)
        tail = ""
        if numeric:
            target, tail = target[: numeric.start()], target[numeric.end() :]
        if target:
            targets.append(target)
        return tail

    text = re.sub(r"\([^()]*\b(?:voir|see|cf\.)(?=\s)[^()]*\)?", replace, text, flags=re.I)
    # Also handles bare 'voir (Commission) Militaire, Navale et Aérienne'.
    text = re.sub(r"\b(?:voir(?:\s+aussi)?|see(?:\s+also)?|cf\.)\s+[^;\n]+", replace, text, flags=re.I)
    return text, targets


def _outside_numbers(text: str):
    """Numbers in parenthetical qualifiers are labels, never page references."""
    depth = 0
    for match in re.finditer(r"\(|\)|(?<![\w/])\d+(?:\s*[/–-]\s*\d+)?(?![\w/])", text):
        if match.group() == "(":
            depth += 1
        elif match.group() == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            yield match


@dataclass
class Audit:
    tokens: int = 0
    parsed: int = 0
    unparsed: list[Record] = field(default_factory=list)


def parse_refs(
    text: str, *, context: str = "", source_pdf: int | None = None, audit: Audit | None = None
) -> list[Record]:
    """Parse and expand a reference tail, including flags and article qualifiers.

    Every numeric candidate is counted even if invalid. Unexpected prose in a
    reference tail is retained as an unparsed token rather than silently dropped.
    Parenthetical descriptions are retained as art_qual on the preceding ref.
    """
    audit = audit if audit is not None else Audit()
    text, _ = extract_see(text)
    text = re.sub(r"\((?:cf\.|see)\s+(\d[^()]*)\)", r", \1", text, flags=re.I)
    refs: list[Record] = []
    matches = list(_outside_numbers(text))
    for i, match in enumerate(matches):
        token = match.group()
        audit.tokens += 1
        end_pos = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        suffix = text[match.end() : end_pos]
        seq = bool(re.match(r"\s*(?:et\s+)?seq\.?", suffix, re.I))
        flags = ["seq"] if seq else []
        qualifiers = re.findall(r"\(([^()]*)\)", suffix)
        if any(re.fullmatch(r"text(?:e|es|s)?", q.strip(), re.I) for q in qualifiers):
            flags.append("texte")
        art_qual = [
            q.strip()
            for q in qualifiers
            if not re.fullmatch(r"text(?:e|es|s)?", q.strip(), re.I) and not SEE.match(q.strip())
        ]
        note = bool(
            re.search(r"[—–-]\s*$", text[: match.start()]) and re.match(r"\s*[—–-]\s*note", suffix, re.I)
        )
        if note:
            flags.append("note")
        parts = re.split(r"\s*[/–-]\s*", token)
        start = int(parts[0])
        try:
            end = range_end(start, parts[1]) if len(parts) == 2 else start
            if start < 1 or end > 2000 or end - start > 1000:
                raise ValueError("Implausible page range")
        except ValueError as error:
            audit.unparsed.append(
                {"token": token, "context": context or text, "source_pdf": source_pdf, "reason": str(error)}
            )
            continue
        audit.parsed += 1
        raw = text.strip() if note else text[match.start() : end_pos].strip(" ,.;")
        for page in range(start, end + 1):
            refs.append(
                {
                    "printed": page,
                    "pdf": page + PDF_PRINTED_OFFSET,
                    "seq": seq,
                    "flags": flags.copy(),
                    "art_qual": "; ".join(art_qual) or None,
                    "raw": raw,
                }
            )
    # Audit residual text independently of successful numeric extraction.
    residue = NUMBER.sub("", text)
    residue = re.sub(r"\([^()]*\)", "", residue)
    residue = re.sub(r"\b(?:et\s+)?seq\.?|\bcf\.|\bsee\b|\bnote\b", "", residue, flags=re.I)
    residue = residue.strip(" \t\n,.;:—–-[]()")
    if residue:
        audit.unparsed.append(
            {
                "token": residue,
                "context": context or text,
                "source_pdf": source_pdf,
                "reason": "reference-tail residue",
            }
        )
    return refs


def page_lines(pages: list[Record], lang: str) -> list[tuple[int, str]]:
    """Reconstruct logical lines from full rows, Markdown/HTML tables and wraps."""
    lines: list[tuple[int, str]] = []
    for page in pages:
        if not BOUNDS[lang][0] <= page["pdf"] <= BOUNDS[lang][1]:
            continue
        for row in page["rows"]:
            for seg in row.get("full", []):
                md = seg["md"]
                md = re.sub(
                    r"<tr>\s*<td>(.*?)</td>\s*<td>(.*?)</td>\s*</tr>",
                    lambda m: m[1] + " " + m[2] + "\n",
                    md,
                    flags=re.S,
                )
                md = re.sub(r"</?table>", "", md)
                for line in md.splitlines():
                    if re.fullmatch(r"[\s|:-]+", line):
                        continue
                    line = line.strip().strip("|").replace("|", " ").strip()
                    if line and not re.fullmatch(r"#+\s*[A-Z]\.", line):
                        lines.append((page["pdf"], line))
    # Mistral's full-page reading order on 779 places a continuation of the
    # right column before the left column. Reattach it to its literal antecedent.
    if lang == "fr":
        continuation = next(((p, s) for p, s in lines if p == 779 and s.startswith("129, 130")), None)
        if continuation:
            lines.remove(continuation)
            pos = next(i for i, (_, s) in enumerate(lines) if s.startswith("Des formes de civilisation"))
            p, s = lines[pos]
            lines[pos] = (p, s + " " + continuation[1])
        # The left column's vote list continues on 780 before the right
        # column's R/S entries, although the OCR interleaves the columns on 779.
        vote_tail = [(p, s) for p, s in lines if p == 780 and ARTICLE.match(s)]
        if vote_tail:
            lines = [item for item in lines if item not in vote_tail]
            pos = next(i for i, (_, s) in enumerate(lines) if s.startswith("Art. 19"))
            lines[pos + 1 : pos + 1] = vote_tail
    logical: list[tuple[int, str]] = []
    for pdf, line in lines:
        if logical:
            previous = clean_label(logical[-1][1])
            # Wrapped entries can start with numbers, lower-case prose, or an
            # upper-case word after an unfinished label. Colon headings are
            # intentionally separate so the next line becomes a sub-entry.
            prev_raw = logical[-1][1].rstrip()
            unfinished = not re.search(r"[.:;)]$", prev_raw) and not re.fullmatch(
                r"[A-Z]\.", prev_raw.lstrip("# ")
            )
            wrap = (
                (prev_raw.count("(") > prev_raw.count(")") and not prev_raw.endswith("."))
                or prev_raw.count("[") > prev_raw.count("]")
                or (len(prev_raw) > 3 and prev_raw.endswith("M.") and _ref_start(prev_raw) is None)
                or bool(re.match(r"^\d", line))
                or prev_raw.endswith((",", "-"))
                or (unfinished and not ARTICLE.match(line) and not line.startswith(("#", "Art.", "Arts.")))
            )
            if wrap and previous:
                old_pdf, old = logical[-1]
                if old.endswith("-"):
                    joined = old[:-1] + line if line[:1].islower() else old + line
                else:
                    joined = old + " " + line
                logical[-1] = (old_pdf, joined)
                continue
        logical.append((pdf, line))
    return logical


def _ref_start(text: str) -> int | None:
    # Covenant article numbers belong to the heading, not the page list.
    prefix = re.match(r"Articles?\s+\d+(?:\s+(?:et|and)\s+\d+)?\s+(?:du Pacte|of the Covenant)", text)
    date_label = re.match(r"(?:Projet de|Project of) 1907", text)
    article_labels = list(
        re.finditer(r"\b(?:art(?:icle)?s?)\.?\s+\d+(?:\s*(?:/|,|et|and)\s*\d+)*", text, re.I)
    )
    for match in _outside_numbers(text):
        if date_label and match.start() < date_label.end():
            continue
        if any(m.start() <= match.start() < m.end() for m in article_labels):
            continue
        if prefix and match.start() < prefix.end():
            continue
        return match.start()
    return None


def _label_parts(label: str) -> tuple[str, str | None]:
    qualifier = re.search(r"\(([^()]*)\)", label)
    value = qualifier[1] if qualifier else None
    if value is None and "," in label and not PERSON.match(label):
        value = clean_label(label.split(",", 1)[1])
    return clean_label(label), value


def parse_index(pages: list[Record], lang: str) -> tuple[list[Record], Audit]:
    """Parse headings, semicolon sub-entries and contextual article lists."""
    audit = Audit()
    records: list[Record] = []
    heads: list[Record] = []
    current: Record | None = None
    part: str | None = None
    article_parent: Record | None = None
    continuation_parent: Record | None = None
    subcounts: Counter = Counter()

    def add(
        heading: str,
        sub: str | None,
        tail: str,
        raw: str,
        pdf: int,
        see: list[str],
        article_ref: Record | None = None,
        parent: Record | None = None,
    ):
        nonlocal current
        if parent:
            subcounts[parent["id"]] += 1
            identifier = f"{parent['id']}.{subcounts[parent['id']]:02d}"
        else:
            identifier = f"{lang}.{len(heads) + 1:04d}"
        _, qualifier = _label_parts(sub or heading)
        record = {
            "id": identifier,
            "lang": lang,
            "heading": clean_label(heading),
            "sub": clean_label(sub) if sub else None,
            "qualifier": qualifier,
            "refs": parse_refs(tail, context=raw, source_pdf=pdf, audit=audit),
            "see": see,
            "article_ref": article_ref,
            "source_pdf": pdf,
            "raw": raw,
        }
        records.append(record)
        if not parent:
            heads.append(record)
            current = record
        return record

    for pdf, raw in page_lines(pages, lang):
        line = clean_label(raw)
        line = line.replace(
            "Resolution (homage to earlier schemes 23/7", "Resolution (homage to earlier schemes) 23/7"
        )
        if re.fullmatch(r"[A-Z]", line) or line.upper() in {"INDEX ANALYTIQUE", "ANALYTICAL INDEX"}:
            continue
        if line.startswith(("Discussion du texte", "Discussion of text")):
            article_parent = next(
                h
                for h in heads
                if h["heading"].startswith("Avant-projet" if lang == "fr" else "Draft scheme")
            )
            part = "organisation"
            continue
        if re.match(r"[ab]\)\s*", line, re.I):
            part = "procedure" if line.lower().startswith("b)") else "organisation"
            continue
        if line in {"Discussion", "Vote"}:
            article_parent = current
            part = None
            continue
        article = ARTICLE.match(line)
        if article and (article_parent or current):
            parent = article_parent or current
            art = article[1]
            article_ref = {
                "part": part,
                "art": art,
                "range": [int(art), int(article[2])] if article[2] else None,
            }
            add(
                parent["heading"],
                (part + ": " if part else "") + line[: article.end()].strip(" —–-"),
                line[article.end() :],
                raw,
                pdf,
                [],
                article_ref,
                parent,
            )
            continue
        # These multi-paragraph person entries continue after their article lists.
        if lang == "fr" and line.startswith("Amendements concernant la compétence"):
            continuation_parent = next(h for h in heads if h["heading"].startswith("Ricci-Busatti"))
        elif raw.startswith("—") and current and current["heading"].startswith("Présentation"):
            continuation_parent = current
        elif line.startswith(
            ("Plan relatif à compétence", "Plan relating to competence", "Second plan on organisation")
        ):
            continuation_parent = next(h for h in heads if h["heading"].startswith("Descamps"))
        elif (
            current
            and records[-1] is current
            and current["raw"].rstrip().endswith(":")
            and not (lang == "fr" and current["heading"].startswith("Ricci-Busatti"))
        ) or line.startswith(("Contre-proposition du Président",)):
            continuation_parent = current
        else:
            continuation_parent = None
        article_parent = None
        part = None
        # Split semicolons even inside the report's editorial bracket; they are
        # true sub-entries. Cross-reference-only parentheticals stay together.
        line = line.replace(". As electoral body", "; As electoral body")
        line = line.replace(", (Arts. 29/31)", "; amendments to the Root—Phillimore plan (Arts. 29/31)")
        line = line.replace(". Deuxième plan sur organisation", "; Deuxième plan sur organisation")
        line = line.replace("629 texte adopté en", "629; texte adopté en")
        line = line.replace(", meaning of words in the Covenant", "; meaning of words in the Covenant")
        line = line.replace("114/5, competence", "114/5; competence")
        line = line.replace(", House of", "; House of")
        # One unclosed article qualifier in the English report entry.
        line = line.replace("(Arts. 1 to 6, and 9;", "(Arts. 1 to 6, and 9);")
        clauses = re.split(r";\s*(?![^()]*\))", line)
        parent = continuation_parent
        for index, clause in enumerate(clauses):
            body, see = extract_see(clause)
            start = _ref_start(body)
            label = body[:start] if start is not None else body
            tail = body[start:] if start is not None else ""
            if index and not clean_label(label) and not tail:
                records[-1]["see"].extend(see)
                continue
            if index and not tail and not see and label.startswith("("):
                records[-1]["qualifier"] = clean_label(label).strip("()")
                continue
            if index == 0 and parent is None:
                person = PERSON.match(label)
                # Preserve the note pointer embedded in Descamps' role qualifier.
                note = re.search(r"[—–]\s*1\s*[—–]\s*note", label)
                if person and not label[person.end() :].strip(" .:—"):
                    person = None
                if person:
                    heading = clean_label(person[1])
                    parent = add(heading, None, note.group() if note else "", raw, pdf, [])
                    label = label[person.end() :]
                    if note:
                        label = re.sub(r"\([^)]*note\)\.?", "", label).strip()
                    add(
                        heading,
                        label or ("Déclaration" if lang == "fr" else "Statement"),
                        tail,
                        raw,
                        pdf,
                        see,
                        parent=parent,
                    )
                elif ":" in label and not label.startswith("Bruxelles"):
                    heading, sub = label.split(":", 1)
                    parent = add(
                        heading,
                        None,
                        tail if not clean_label(sub) else "",
                        raw,
                        pdf,
                        see if not clean_label(sub) else [],
                    )
                    if clean_label(sub):
                        add(heading, sub or None, tail, raw, pdf, see, parent=parent)
                else:
                    parent = add(label or clause, None, tail, raw, pdf, see)
            else:
                add(parent["heading"], label or None, tail, raw, pdf, see, parent=parent)
    return records, audit
