"""Segment-level turn boundaries. No silent repair or sentence-level text rewriting."""

import re
from collections import Counter
from dataclasses import asdict

from .crosscheck import crosscheck
from .cues import METADATA, fold
from .roster import attendance

CLOSING = re.compile(
    r"^\s*(?:La séance est levée|The meeting (?:was )?(?:rose|closed|adjourned))\b", re.I
)
OPENING = re.compile(
    r"^\s*(?:La séance (?:est ouverte|n'est ouverte)|The meeting (?:was )?opened)\b", re.I
)
DECISION = re.compile(
    r"\b(?:(?:est|sont) (?:également |donc |ainsi )?(?:mis[es]? aux voix|adopté[es]?)|"
    r"à l['’]unanimité|On décide|It was decided|was put to the vote|"
    r"(?:is|was|were) (?:also |thus )?(?:adopted|approved)|"
    r"(?:On|Le Comité) (?:se met d'accord|convient|décide)|"
    r"The Committee agreed|Le vote .* (?:adoption|affirmative))\b|"
    r"^\s*(?:Approuvé[es]?|Sont adoptés|Adopted|Approved)\b", re.I
)
SPEECH = re.compile(
    r"\s+(?:répond\w*|fait observer|déclare\w*|propose\w*|replied|pointed out|stated)\b", re.I
)
MENTION = re.compile(
    r"\b(?:M\.|Mr\.|MR\.|Lord|LORD|Dr\.)\s+(?:(?:de|van|le|baron)\s+)*"
    r"(?P<name>[^\W\d_]+(?:[-‐‑][^\W\d_]+)?(?:\s+Busatti)?)|"
    r"\b(?:Le|The)\s+(?P<chair>Président|President)\b", re.UNICODE
)
WORDS = re.compile(r"[^\W\d_]+(?:['’‐‑-][^\W\d_]+)*", re.UNICODE)
HEADING = re.compile(
    r"^\s*(?:\d+\S*\s+(?:SÉANCE|MEETING)\b.*|"
    r"Articles?\s+\d+(?:\s*(?:bis|ter|to|et|[—–-]|\d+))*\s*(?:\([^)]*\))?[.:]?)\s*$", re.I
)


def word_count(text: str) -> int:
    return len(WORDS.findall(text))


def subturn_candidate(text: str, speaker: str | None, present: set[str], persons: dict) -> bool:
    for match in MENTION.finditer(text):
        name = match["name"] or match["chair"]
        if name.isupper() or not SPEECH.match(text, match.end()):
            continue
        for pid in present - {speaker, "collective"}:
            if persons[pid]["role"] == "member" and any(
                fold(name) == fold(k) for k in persons[pid].get("cue_keys", [])
            ):
                return True
    return False


def build_turns(segments: list[dict], roster: dict) -> tuple[list[dict], list[dict], dict]:
    persons = {p["id"]: p for p in roster["persons"]}
    meetings = {m["n"]: m for m in roster["meetings"]}
    minutes = sorted((s for s in segments if s["doc"] == "minutes" and s.get("meeting") in meetings),
                     key=lambda s: (s["pdf_from"], s["ord"]))
    turns, repair = [], []
    counts, current, meeting_n, closed = Counter(), None, None, False
    cued_segments = disagreements = 0
    for i, segment in enumerate(minutes):
        number = segment["meeting"]
        if number != meeting_n:
            current, closed, meeting_n = None, False, number
        texts = [segment.get(f"{lang}_text", "") for lang in ("fr", "en")]
        if any(CLOSING.search(t) for t in texts):
            current, closed = None, True
            continue
        # Closing formulas end the sitting, including its signatures and appended reports.
        if closed:
            continue
        if segment["kind"] == "title" or any(HEADING.fullmatch(t) for t in texts):
            current = None
            continue
        if any(METADATA.search(t) or OPENING.search(t) for t in texts):
            continue
        if not any(t.strip() for t in texts) and not segment.get("full_text", "").strip():
            continue
        context = [s["id"] for s in minutes[max(0, i - 1):i + 2] if s["meeting"] == number]
        fr, en, flags, cases = crosscheck(segment, meetings[number], context)
        repair.extend(cases)
        cued_segments += bool(fr or en)
        disagreements += "fr_en_disagree" in flags
        cue = fr or en  # FR has precedence on conflict; both witnesses remain visible for repair.
        collective = not cue and any(DECISION.search(t) for t in texts)
        if cue or collective or current is None or current["speaker_id"] == "collective":
            speaker = cue.person_id if cue else "collective" if collective else None
            counts[number] += 1
            chair = speaker == "descamps" and any(c and "PRESIDENT" in fold(c.form) for c in (fr, en))
            current = {"id": f"m{number:02d}.t{counts[number]:03d}", "meeting": number,
                       "n": counts[number], "speaker_id": speaker,
                       "capacity": "chair" if chair else persons[speaker]["role"] if speaker else None,
                       "seg_ids": [], "conf": "cued" if cue else "inferred" if collective else "unresolved",
                       "orig_lang": persons[speaker]["orig_lang"] if speaker else None,
                       "cue_fr": asdict(fr) if fr else None, "cue_en": asdict(en) if en else None,
                       "flags": [], "words_fr": 0, "words_en": 0}
            turns.append(current)
            if speaker is None:
                repair.append({"seg_id": segment["id"], "meeting": number,
                               "reasons": ["unresolved"], "fr_cue": None, "en_cue": None,
                               "context_ids": context, "fr_text": texts[0], "en_text": texts[1]})
        current["seg_ids"].append(segment["id"])
        for lang, text in zip(("fr", "en"), texts, strict=True):
            current[f"words_{lang}"] += word_count(text)
            if subturn_candidate(text, current["speaker_id"], attendance(meetings[number]), persons):
                flags.append("subturn_candidate")
        current["flags"] = sorted(set(current["flags"] + flags))
    stats = {"turns_per_meeting": {str(n): counts[n] for n in range(1, 36)},
             "confidence": dict(Counter(t["conf"] for t in turns)),
             "collective": sum(t["speaker_id"] == "collective" for t in turns),
             "cued_segments": cued_segments, "disagreements": disagreements,
             "disagreement_rate": disagreements / cued_segments if cued_segments else 0,
             "repair_queue": len(repair),
             "flags": dict(Counter(f for t in turns for f in t["flags"]))}
    return turns, repair, stats
