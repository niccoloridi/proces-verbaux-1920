"""Re-validate rejected concept tags (audit of 2026-11-24).

Reads the rejected log; writes revalidated.jsonl. Does not touch the database or the accepted annotations.

  uv run python scripts/revalidate_concept_tags.py data \
      data/build/annotate/concept_tags_luna/revalidated.jsonl \
      data/derived/annotations/concept_tags/revalidated.p1.jsonl

The optional third path receives the slim rows the thesaurus stage reads (seg_id, concept, quote,
lang, salience); the full audit trail (class, model segment and quote, original reason, provenance)
stays in the second path."""

import collections
import difflib
import json
import random
import re
import sqlite3
import sys
import unicodedata

U = sys.argv[1]
OUT = sys.argv[2]
with open(U + "/build/annotate/concept_tags_luna/rejected.jsonl") as fh:
    R = [json.loads(line) for line in fh]
with open(U + "/derived/annotations/concept_tags_luna/m01-m35.p1.jsonl") as fh:
    A = [json.loads(line) for line in fh]
db = sqlite3.connect(U + "/build/pv.sqlite")
db.row_factory = sqlite3.Row
S = {
    r["id"]: dict(r) for r in db.execute("select id,meeting,ord,fr_text,en_text,full_text,lang from segment")
}
byord = {s["ord"]: s for s in S.values()}
QUOTES = dict.fromkeys("„“”«»\"'’‘‚", '"')
DASHES = dict.fromkeys("‐‑‒–—−", "-")


def _normalize(text):
    chars = []
    removed = set()
    for m in re.finditer(r"(?<=[^\W\d_])[-‐‑‒–—−­]\s+(?=[^\W\d_])", text):
        removed.update(range(m.start(), m.end()))
    for i, ch in enumerate(text):
        if i in removed or ch == "­":
            continue
        ch = QUOTES.get(ch, DASHES.get(ch, ch))
        if ch.isspace():
            if chars and chars[-1][0] == " ":
                chars[-1] = (" ", chars[-1][1], i + 1)
            else:
                chars.append((" ", i, i + 1))
        else:
            chars.append((ch, i, i + 1))
    while chars and chars[0][0] == " ":
        chars.pop(0)
    while chars and chars[-1][0] == " ":
        chars.pop()
    return "".join(c[0] for c in chars), [(c[1], c[2]) for c in chars]


def quote_ok(seg_text, quote):
    text, off = _normalize(seg_text)
    needle, _ = _normalize(quote)
    if not needle or len(needle.split()) > 40:
        return None
    st = text.find(needle)
    if st < 0:
        return None
    return off[st][0], off[st + len(needle) - 1][1]


def fold(c):
    c = unicodedata.normalize("NFKD", c).casefold()
    c = "".join(x for x in c if not unicodedata.combining(x))
    return c if (c.isalnum() or c == " ") else ""


def loose(text):
    t, off = _normalize(text)
    out = []
    o = []
    for ch, (a, b) in zip(t, off, strict=True):
        f = fold(ch)
        for x in f:
            if x == " " and out and out[-1] == " ":
                continue
            out.append(x)
            o.append((a, b))
    return "".join(out), o


def near(seg_text, quote):
    t, o = loose(seg_text)
    q, _ = loose(quote)
    q = q.strip()
    if not q or not t or len(q.split()) > 40:
        return None
    i = t.find(q)
    if i >= 0:
        return o[i][0], o[i + len(q) - 1][1], 1.0
    sm = difflib.SequenceMatcher(None, q, t, autojunk=False)
    bl = [b for b in sm.get_matching_blocks() if b.size]
    if not bl:
        return None
    ratio = sum(b.size for b in bl) / len(q)
    a = bl[0].b
    e = bl[-1].b + bl[-1].size
    if ratio >= 0.92 and 0.9 * len(q) <= (e - a) <= 1.15 * len(q):
        return o[a][0], o[e - 1][1], ratio
    return None


concepts = {r[0] for r in db.execute("select id from concept")}
rows = []
C = collections.Counter()
for r in R:
    row = r["row"]
    sid = row["seg_id"]
    q = row["quote"]
    lang = row["lang"]
    if row["concept"] not in concepts:
        C["discard: unknown concept"] += 1
        continue
    s = S[sid]
    hit = None
    for f in [lang] + [x for x in ("full", "fr", "en") if x != lang]:
        off = quote_ok(s.get(f + "_text") or "", q)
        if off:
            hit = ("exact_field", sid, f, off, q)
            break
    if not hit:
        for d in (1, -1, 2, -2):
            x = byord.get(s["ord"] + d)
            if not x:
                continue
            for f in (lang, "full", "fr", "en"):
                off = quote_ok(x.get(f + "_text") or "", q)
                if off:
                    hit = ("reattached", x["id"], f, off, q)
                    break
            if hit:
                break
    if not hit:
        best = None
        for f in [lang] + [x for x in ("full", "fr", "en") if x != lang]:
            n = near(s.get(f + "_text") or "", q)
            if n and (best is None or n[2] > best[1][2]):
                best = (f, n)
        if best:
            f, (a, b, ratio) = best
            hit = ("near", sid, f, (a, b), s[f + "_text"][a:b])
    if not hit:
        C["discard: no anchor"] += 1
        continue
    cls, seg, f, (a, b), quote = hit
    C[cls] += 1
    rows.append(
        {
            "seg_id": seg,
            "concept": row["concept"],
            "salience": row["salience"],
            "quote": quote,
            "lang": lang,
            "evidence": {"seg_id": seg, "lang": f, "start": a, "end": b, "quote": quote},
            "source": "llm",
            "revalidation": {
                "class": cls,
                "model_seg_id": sid,
                "model_quote": q,
                "original_reason": r["reason"],
            },
            "prov": r["prov"],
        }
    )
for k, v in C.most_common():
    print(v, k)
acc = {(a["seg_id"], a["concept"]) for a in A}
new = {(x["seg_id"], x["concept"]) for x in rows}
print(
    "recovered rows",
    len(rows),
    "distinct (seg,concept)",
    len(new),
    "already accepted",
    len(new & acc),
    "net new",
    len(new - acc),
)
print("total distinct after", len(acc | new), "proposed", len(A) + len(R))
print("segments gaining first model tag", len({s for s, _ in new} - {s for s, _ in acc}))
print("by seg lang", collections.Counter(S[x["seg_id"]]["lang"] for x in rows))
with open(OUT, "w") as f:
    for x in rows:
        f.write(json.dumps(x, ensure_ascii=False) + "\n")
if len(sys.argv) > 3:
    with open(sys.argv[3], "w") as f:
        for x in rows:
            slim = {
                "seg_id": x["seg_id"],
                "concept": x["concept"],
                "quote": x["quote"],
                "lang": x["evidence"]["lang"],
                "salience": x["salience"],
            }
            f.write(json.dumps(slim, ensure_ascii=False) + "\n")
random.seed(3)
for x in random.sample(
    [
        x
        for x in rows
        if x["revalidation"]["class"] == "near"
        and x["quote"].casefold() != x["revalidation"]["model_quote"].casefold()
    ],
    12,
):
    print("M:", x["revalidation"]["model_quote"])
    print("S:", x["quote"])
