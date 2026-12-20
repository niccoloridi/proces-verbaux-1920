"""Roster-constrained, language-specific small-cap speaker cues.

Offsets always address the supplied text, not a folded or whitespace-normalised copy.
Only an initial cue or a comma-delimited preposed clause is accepted; mentions inside
sentences and the meeting's presidency/presence metadata are not speech cues.
"""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from rapidfuzz.fuzz import ratio

from .roster import load_roster


@dataclass(frozen=True)
class Cue:
    person_id: str
    form: str
    start: int
    end: int
    preposed: bool


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^A-Z0-9]", "", text.upper())


HONORS = {
    "fr": r"(?:M\.|Mr\.|MR\.|LORD|Lord|Le\s+Docteur|Dr\.|BARON|JONKHEER)\s+",
    "en": r"(?:M\.|Mr\.|MR\.|LORD|Lord|Dr\.|BARON|JONKHEER)\s+",
}
WORD = re.compile(r"[^\W\d_]+(?:[-‐‑–—'’][^\W\d_]+)*", re.UNICODE)
PARTICLE = re.compile(r"(?:(?:le|the|BARON|JONKHEER|DE|VAN|de|van)\s+)+")
PREPOSED = re.compile(
    r"^(?:Pour|Selon|D'après|Puis|A ce propos|À ce propos|A ce dernier article|À ce dernier article|"
    r"As|In|According to)\s*$|"
    r"^(?:Dès l'ouverture|At the opening|Au cours de la discussion|During the discussion|"
    r"La parole est à|Au sujet|Concerning|In connection with)\b", re.I
)
METADATA = re.compile(
    r"^\s*(?:Présidence\b|Sont\s+présents\b|Present\s*:|\(sign[eé]d?\))|\bin the chair[.]?\s*$",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def _keys() -> tuple[tuple[str, str], ...]:
    keys = []
    for person in load_roster()["persons"]:
        for key in person.get("cue_keys", []):
            keys.append((fold(key), person["id"]))
        # The roster's full forms also license given names, e.g. LÉON BOURGEOIS.
        for form in person.get("forms_fr", []) + person.get("forms_en", []):
            if not person.get("cue_keys"):
                continue
            form = re.sub(r"^(?:M\.|Mr\.|MR\.|LORD|Lord|Le Docteur|Dr\.|Le|The)\s+", "", form)
            form = PARTICLE.sub("", form, count=1) if PARTICLE.match(form) else form
            keys.append((fold(form), person["id"]))
    return tuple(sorted(set(keys)))


def detect_cue(text: str, lang: str) -> Cue | None:
    if lang not in HONORS:
        raise ValueError("Cue language must be fr or en")
    if not text or METADATA.search(text):
        return None
    president = r"(?:(?:Le|LE|le)\s+)?PR[ÉE]SIDENT" if lang == "fr" else r"(?:(?:The|THE|the)\s+)?PRESIDENT"
    pattern = re.compile(rf"(?<!\w)(?:{president}\b|{HONORS[lang]})")
    for match in pattern.finditer(text, 0, 120):
        prefix = text[:match.start()].strip(" \n\t\r“\"„«")
        if prefix and not PREPOSED.match(prefix) and (
            not prefix.endswith(",") or re.search(r"(?<!\d)[.;:!?]", prefix)
        ):
            continue
        if "PRESIDENT" in fold(match.group()):
            form = match.group()
            return Cue("descamps", form, match.start(), match.end(), bool(prefix))
        start = match.end()
        particles = PARTICLE.match(text, start)
        if particles:
            start = particles.end()
        pos = start
        candidates = []
        for _ in range(4):
            word = WORD.match(text, pos)
            if not word or word.end() > 120:
                break
            letters = [c for c in text[start:word.end()] if c.isalpha()]
            if letters and sum(c.isupper() for c in letters) / len(letters) >= 0.8:
                key = fold(text[start:word.end()])
                score, person = max((ratio(key, k), pid) for k, pid in _keys())
                if score >= 90:
                    candidates.append((score, word.end(), person))
            gap = re.match(r"\s+", text[word.end():])
            if not gap:
                break
            pos = word.end() + gap.end()
        if candidates:
            _, end, person = max(candidates)
            return Cue(person, text[match.start():end], match.start(), end, bool(prefix))
    return None
