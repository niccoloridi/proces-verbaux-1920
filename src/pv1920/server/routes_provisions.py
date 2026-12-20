"""Mountable, read-only provisions API. The application wires this router in separately."""

import json
import sqlite3
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Query

from pv1920 import paths

router = APIRouter(prefix="/api/provisions", tags=["provisions"])


@contextmanager
def database():
    try:
        connection = sqlite3.connect(f"{paths.DB.as_uri()}?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        raise HTTPException(503, "Database unavailable; run pv build and the provisions stage") from exc
    try:
        yield connection
    except sqlite3.OperationalError as exc:
        raise HTTPException(503, "Provisions unavailable; run the provisions stage") from exc
    finally:
        connection.close()


@router.get("/texts")
def texts(stage: str | None = None):
    with database() as connection:
        rows = connection.execute("SELECT data FROM provision_text WHERE (? IS NULL OR stage=?) ORDER BY ord",
                                  (stage, stage))
        return [json.loads(row[0]) for row in rows]


@router.get("/texts/{text_id}")
def text(text_id: str):
    with database() as connection:
        row = connection.execute("SELECT data FROM provision_text WHERE id=?", (text_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Provision text not found")
        result = json.loads(row[0])
        result["versions"] = [json.loads(r[0]) for r in connection.execute(
            "SELECT data FROM provision_version WHERE text_id=? ORDER BY ord", (text_id,))]
        return result


@router.get("/versions/{version_id}")
def version(version_id: str):
    with database() as connection:
        row = connection.execute("SELECT data FROM provision_version WHERE id=?", (version_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Provision version not found")
        return json.loads(row[0])


@router.get("/cues")
def cues(kind: str | None = Query(default=None), seg_id: str | None = None):
    with database() as connection:
        return [json.loads(row[0]) for row in connection.execute(
            "SELECT data FROM provision_cue WHERE (? IS NULL OR kind=?) "
            "AND (? IS NULL OR seg_id=?) ORDER BY rowid", (kind, kind, seg_id, seg_id))]


# The lineage endpoints read the independent lineage stage without requiring shared app/API edits.
def _dicts(connection, sql, parameters=()):
    cursor = connection.execute(sql, parameters)
    keys = [c[0] for c in cursor.description]
    return [dict(zip(keys, row, strict=True)) for row in cursor]


def _lineage_rows(connection, status=None):
    records = _dicts(connection, "SELECT * FROM lineage WHERE (? IS NULL OR status=?)", (status, status))
    members = _dicts(connection, '''SELECT m.lineage_id, v.id, v.stage, v.text_id, v.num, v.num_sort
        FROM lineage_member m JOIN provision_version v ON v.id=m.version_id
        ORDER BY v.ord DESC''')
    for record in records:
        record["ladder"] = [m for m in members if m["lineage_id"] == record["id"]]
        record["n_stages"] = len({m["stage"] for m in record["ladder"]})
    return records


@router.get("/statute")
def statute():
    with database() as connection:
        lineages = {item["id"]: item for item in _lineage_rows(connection)}
        records = []
        for row in connection.execute(
            "SELECT data FROM provision_version WHERE stage='S5' ORDER BY num_sort"):
            version = json.loads(row[0])
            lineage = lineages.get(f"L{version['num']}")
            if lineage is None:
                raise HTTPException(503, "Lineages unavailable; run the lineage stage")
            review = connection.execute('''SELECT COUNT(*) FROM lineage_edge e
                JOIN lineage_member m ON (e.from_ver=m.version_id OR e.to_ver=m.version_id)
                WHERE m.lineage_id=? AND e.status='review' ''', (lineage["id"],)).fetchone()[0]
            records.append({**version, "lineage_id": lineage["id"], "label_fr": lineage["label_fr"],
                            "label_en": lineage["label_en"], "n_stages": lineage["n_stages"],
                            "status": lineage["status"], "flags": list(version.get("flags", [])) +
                            (["review"] if review else []) +
                            ([lineage["status"]] if lineage["status"] != "survived" else []),
                            "ladder": lineage["ladder"]})
        return records


@router.get("/lineages")
def lineages(status: str | None = None):
    if status not in {None, "survived", "dropped_in_committee", "dropped_by_assembly",
                      "added_after_committee",
                      "review"}:
        raise HTTPException(422, "Unknown lineage status")
    with database() as connection:
        return _lineage_rows(connection, status)


def _debates(connection, version):
    import re

    windows = {"S0": (version.get("meeting"), version.get("meeting")), "S1": (25, 27),
               "S2a": (28, 29), "S2b": (30, 31), "S2c": (31, 31),
               "S3": (31, 31), "S4": (32, 35)}
    window = windows.get(version["text_id"] if version["stage"] == "S2" else version["stage"])
    if not window or window[0] is None or version["num"].startswith("u"):
        return []
    # Do not match article 3 inside article 31, 3bis, or 3 bis.
    pattern = re.compile(r"\barticle\s+" + re.escape(version["num"]) +
                         r"(?!\w|\s*(?:bis|ter|quater)\b)", re.I)
    references = []
    for row in _dicts(connection, '''SELECT id, meeting, pdf_from, fr_text, en_text, full_text
            FROM segment WHERE doc='minutes' AND meeting BETWEEN ? AND ? ORDER BY ord''', window):
        matched = []
        for lang in ("fr", "en"):
            body = row[f"{lang}_text"] or (row["full_text"] if lang == "fr" else "") or ""
            found = pattern.search(body)
            if found:
                matched.append({"lang": lang, "quote": body[max(0, found.start()-80):found.end()+180]})
        if matched:
            references.append({"seg_id": row["id"], "meeting": row["meeting"],
                               "pdf_from": row["pdf_from"], "label": "possible references",
                               "stage_window": list(window), "matches": matched})
    return references


@router.get("/lineages/{lineage_id}")
def lineage_detail(lineage_id: str):
    from pv1920.provisions.diff import diff
    from pv1920.provisions.lineage import ACCEPTED, STAGES
    from pv1920.provisions.lineage_stage import OUTPUT, read_jsonl

    with database() as connection:
        rows = _dicts(connection, "SELECT * FROM lineage WHERE id=?", (lineage_id,))
        if not rows:
            raise HTTPException(404, "Lineage not found")
        result = rows[0]
        versions = {v["id"]: v for v in (json.loads(r[0]) for r in connection.execute(
            "SELECT v.data FROM lineage_member m JOIN provision_version v ON v.id=m.version_id "
            "WHERE m.lineage_id=?", (lineage_id,)))}
        all_edges = _dicts(connection, 'SELECT * FROM lineage_edge ORDER BY to_ver,from_ver')
        # Include the ancestors feeding this canonical lineage, including split branches.
        included = set(versions)
        while True:
            ancestors = {e["from_ver"] for e in all_edges
                         if e["to_ver"] in included and e["status"] in ACCEPTED}
            if ancestors <= included:
                break
            included |= ancestors
        for vid in sorted(included - versions.keys()):
            versions[vid] = json.loads(connection.execute(
                "SELECT data FROM provision_version WHERE id=?", (vid,)).fetchone()[0])
        edges = [e for e in all_edges if e["from_ver"] in included or e["to_ver"] in included]
        cue_ids = {e["cue_id"] for e in edges if e["cue_id"]}
        cues_by_id = {c["id"]: c for c in (json.loads(r[0]) for r in connection.execute(
            "SELECT data FROM provision_cue")) if c["id"] in cue_ids}
        ledger_path = OUTPUT / "m31_ledger.jsonl"
        ledger = read_jsonl(ledger_path) if ledger_path.exists() else []
        # Ledger article numbers are pre-renumbering: resolve through the cue where present.
        numbers = {v["num"] for v in versions.values() if v["stage"] == "S3"}
        for cue in cues_by_id.values():
            if cue.get("meeting") == 31 and cue["from"].get("num"):
                numbers.discard(cue["to"]["num"])
                numbers.add(cue["from"]["num"])
        ledger = [r for r in ledger if r["article"] in numbers]
        ladder = []
        for version in sorted(versions.values(), key=lambda v: (
            STAGES[v["stage"]], v["pdf_from"], v["num_sort"]), reverse=True):
            later = [e for e in edges if e["from_ver"] == version["id"] and
                     e["to_ver"] in versions and e["status"] in ACCEPTED]
            diffs = [{"to_ver": e["to_ver"], "edge": e,
                      "cue": cues_by_id.get(e["cue_id"]),
                      "ops": {lang: diff(version[lang], versions[e["to_ver"]][lang]) 
                              for lang in ("fr", "en")}}
                     for e in later]
            ladder.append({**version, "diffs": diffs, "debates": _debates(connection, version)})
        result.update(ladder=ladder, edges=edges, cues=list(cues_by_id.values()), ledger=ledger,
                      n_stages=len({v["stage"] for v in versions.values()}))
        return result
