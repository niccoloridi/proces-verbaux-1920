"""Independent bilingual checks; retain contrary evidence for human repair."""

from dataclasses import asdict

from .cues import Cue, detect_cue
from .roster import attendance


def crosscheck(segment: dict, meeting: dict, context_ids: list[str]) -> tuple[
    Cue | None, Cue | None, list[str], list[dict]
]:
    fr = detect_cue(segment.get("fr_text", ""), "fr")
    en = detect_cue(segment.get("en_text", ""), "en")
    flags, reasons = [], []
    if (fr.person_id if fr else None) != (en.person_id if en else None):
        flags.append("fr_en_disagree")
        reasons.append("fr_en_disagree")
    if any(c and c.person_id not in attendance(meeting) for c in (fr, en)):
        flags.append("absent_speaker")
        reasons.append("absent_speaker")
    cases = []
    if reasons:
        cases.append({"seg_id": segment["id"], "meeting": segment["meeting"], "reasons": reasons,
                      "fr_cue": asdict(fr) if fr else None, "en_cue": asdict(en) if en else None,
                      "context_ids": context_ids, "fr_text": segment.get("fr_text", ""),
                      "en_text": segment.get("en_text", "")})
    return fr, en, flags, cases
