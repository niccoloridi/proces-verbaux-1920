"""Evidence-preserving two-pass stance reconciliation and named-vote audit."""

import hashlib
import json
import re
from collections import defaultdict

from pv1920.annotate.agree import compare


def unpack(value, default=None):
    if value is None or value == "":
        return [] if default is None else default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def article_refs(value):
    """Require a stage-qualified reference; bare numbers never imply a concordance."""
    text = json.dumps(value) if not isinstance(value, str) else value
    return {
        (stage.upper(), num)
        for stage, num in re.findall(
            r"\b(S[0-5](?:[abc])?)[. :/\-]*(?:c\d+[. :/\-]*)?(?:art(?:icle)?\.?\s*|a)?(\d+)(?!\d)", text, re.I
        )
    }


def event_order(row):
    return (row.get("meeting") or 0, row.get("ord") or 0, row.get("seg_id") or "", row.get("id") or "")


def merge_events(pass_a, pass_b, segments=(), propositions=(), ledger=()):
    segments = {r["id"]: r for r in segments}
    audit = {"unmapped_ledger": [], "tally_violations": [], "invalid_rows": []}

    def normalize(row):
        row = dict(row)
        evidence = row.get("evidence") or {}
        row["seg_id"] = row.get("seg_id") or evidence.get("seg_id")
        seg = segments.get(row["seg_id"], {})
        row["meeting"] = seg.get("meeting") or row.get("meeting")
        row["ord"] = seg.get("ord", 0)
        row["quote"] = row.get("quote") or evidence.get("quote", "")
        row["lang"] = row.get("lang") or evidence.get("lang")
        # A speech and a named vote in the same segment are separate observations.
        row["_unit"] = [row["seg_id"], row.get("person_id"), row.get("mode")]
        return row

    passes = [[normalize(r) for r in rows] for rows in (pass_a, pass_b)]
    speech, tallies, events = [[], []], [], []
    for index, rows in enumerate(passes):
        for row in rows:
            if not row.get("prop_id") or not row.get("seg_id") or row.get("meeting") is None:
                audit["invalid_rows"].append({"pass": index, "row": row})
            elif row.get("kind") == "tally":
                tallies.append(row | {"pass": "a" if index == 0 else "b"})
            elif row.get("person_id"):
                speech[index].append(row)
            else:
                audit["invalid_rows"].append({"pass": index, "row": row})
    agreement = compare(*speech, unit="_unit", item_key="prop_id", categorical_fields=("stance",))

    def add(row, layer, left, right):
        row = {k: v for k, v in row.items() if k != "_unit"}
        row.update(layer="vote" if row.get("mode") == "vote" else layer, pass_a=left, pass_b=right)
        row["id"] = "ev." + hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:24]
        events.append(row)

    for row in agreement["primary"]:
        left = [r for r in speech[0] if r["_unit"] == row["_unit"] and r["prop_id"] == row["prop_id"]]
        right = [r for r in speech[1] if r["_unit"] == row["_unit"] and r["prop_id"] == row["prop_id"]]
        # A vote/speech mismatch is not evidence that a speech was a named vote.
        if left[0].get("mode") != right[0].get("mode"):
            for candidate in (left[0], right[0]):
                add(candidate, "disputed", left, right)
        else:
            add(row, "primary", left, right)
    for dispute in agreement["disputes"]:
        unique = {}
        for row in dispute["pass_a"] + dispute["pass_b"]:
            unique[json.dumps(row, sort_keys=True)] = row
        for row in unique.values():
            add(row | {"dispute_reason": dispute["reason"]}, "disputed", dispute["pass_a"], dispute["pass_b"])

    for line in ledger:
        refs = {(stage, str(line.get("article"))) for stage in ("S3", "S4")}
        matches = [p for p in propositions if article_refs(p.get("article_ref", "")) & refs]
        if not matches:
            audit["unmapped_ledger"].append(line)
        for prop in matches:
            base = normalize(line | {"prop_id": prop["id"], "meeting": 31, "kind": "tally"})
            tallies.append(base | {"pass": "ledger"})
            for key, stance in (("for", "support"), ("against", "oppose"), ("abstain", "abstain")):
                for person in (line.get("named") or {}).get(key, []):
                    add(
                        base | {"person_id": person, "stance": stance, "mode": "vote", "kind": "event"},
                        "vote",
                        [],
                        [],
                    )

    # Collapse identical ledger/coder votes without discarding the other provenance.
    unique = {}
    for event in events:
        key = tuple(event.get(k) for k in ("seg_id", "person_id", "prop_id", "stance", "mode", "layer"))
        if key in unique:
            previous = unique[key]
            previous["pass_a"].extend(x for x in event["pass_a"] if x not in previous["pass_a"])
            previous["pass_b"].extend(x for x in event["pass_b"] if x not in previous["pass_b"])
        else:
            unique[key] = event
    events = sorted(unique.values(), key=event_order)
    unique_tallies = {}
    for row in tallies:
        tally = {k: row.get(k) for k in ("prop_id", "meeting", "seg_id", "outcome", "quote")}
        for key in ("for", "against", "abstain"):
            tally[key] = row.get(f"tally_{key}", row.get(key))
        key = json.dumps(tally, sort_keys=True)
        unique_tallies.setdefault(key, tally | {"sources": []})["sources"].append(row)
    tallies = list(unique_tallies.values())
    named = defaultdict(set)
    for row in events:
        if row["layer"] == "vote":
            named[row["prop_id"], row["meeting"], row.get("stance")].add(row["person_id"])
    for tally in tallies:
        for field, stance in (("for", "support"), ("against", "oppose"), ("abstain", "abstain")):
            count = tally[field]
            found = len(named[tally["prop_id"], tally["meeting"], stance])
            if count is not None and found > count:
                audit["tally_violations"].append(
                    {
                        "prop_id": tally["prop_id"],
                        "meeting": tally["meeting"],
                        "seg_id": tally["seg_id"],
                        "field": field,
                        "printed": count,
                        "named": found,
                    }
                )
    audit["agreement"] = {k: v for k, v in agreement.items() if k not in {"primary", "disputes"}}
    return events, tallies, audit
