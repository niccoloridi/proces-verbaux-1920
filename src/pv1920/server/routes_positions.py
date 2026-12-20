"""Read-only projections of the KG stage, mountable on a bare FastAPI app."""

import json
import sqlite3
from contextlib import contextmanager
from itertools import pairwise
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from pv1920 import paths
from pv1920.positions.cells import build_cells, select_events
from pv1920.positions.coalitions import compare_cells
from pv1920.positions.events import event_order
from pv1920.positions.kg import read_table

router = APIRouter(prefix="/api/positions", tags=["positions"])
Layer = Literal["votes-only", "primary", "+disputed"]


@contextmanager
def database():
    connection = None
    try:
        connection = sqlite3.connect(f"{paths.DB.resolve().as_uri()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='kg_meta'").fetchone():
            raise HTTPException(503, "Positions unavailable; run the kg stage")
        yield connection
    except sqlite3.OperationalError as error:
        raise HTTPException(503, "Positions unavailable; run the kg stage") from error
    finally:
        if connection:
            connection.close()


def _meta(connection, key):
    row = connection.execute("SELECT data FROM kg_meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _data(connection, table):
    return [json.loads(r["data"]) for r in read_table(connection, table)]


def _nodes(connection, kind):
    return [
        json.loads(row[0]) for row in connection.execute("SELECT attrs FROM kg_node WHERE type=?", (kind,))
    ]


def _props(connection):
    return {p["id"]: p for p in _nodes(connection, "proposition") if p.get("id")}


def _people(connection):
    return {p["id"]: p for p in _nodes(connection, "person") if p.get("id")}


def _members(connection):
    return {k: v for k, v in _people(connection).items() if v.get("role") == "member"}


def _events(connection, layer):
    return sorted(select_events(_data(connection, "stance_event"), layer), key=event_order)


def _scope(connection, scope, layer):
    row = connection.execute("SELECT data FROM kg_scope WHERE scope=? AND layer=?", (scope, layer)).fetchone()
    if not row:
        raise HTTPException(404, "Scope not found")
    return json.loads(row[0])


def _group(connection, rows):
    issues = {i["id"]: i for i in _nodes(connection, "issue") if i.get("id")}
    groups = {}
    for row in rows:
        key = row.get("issue_id") or "unassigned"
        groups.setdefault(key, {"issue": issues.get(key, {"id": key}), "propositions": []})[
            "propositions"
        ].append(row)
    return [groups[k] for k in sorted(groups)]


def _outcomes(connection, prop_id):
    return sorted(
        [t for t in _data(connection, "tally") if t["prop_id"] == prop_id],
        key=lambda t: (t.get("meeting") or 0, t.get("seg_id") or ""),
    )


@router.get("/meetings/{n}/debate")
def debate(n: int, layer: Layer = "primary", issue: str | None = None):
    if not 1 <= n <= 35:
        raise HTTPException(422, "Meeting must be within 1–35")
    with database() as connection:
        meetings = read_table(connection, "meeting")
        if meetings and not any(m["n"] == n for m in meetings):
            raise HTTPException(404, "Meeting not found")
        members, props = _members(connection), _props(connection)
        present = {
            p["person_id"]: p["kind"]
            for p in read_table(connection, "presence")
            if p["meeting"] == n and p["kind"] in {"present", "partial"}
        }
        events = _events(connection, layer)
        cells = build_cells(events, members, layer=layer, meetings={n})
        lookup = {(c["prop_id"], c["person_id"]): c for c in cells}
        addressed = {e["prop_id"] for e in events if e["meeting"] == n}
        addressed |= {
            r["src"].removeprefix("proposition:")
            for r in read_table(connection, "kg_edge")
            if r["rel"] == "debated_in" and r["dst"] == f"meeting:{n}"
        }
        audit = _meta(connection, "audit") or {}
        rows = []
        for pid in sorted(addressed & props.keys()):
            prop = props[pid]
            if issue and prop.get("issue_id") != issue:
                continue
            rows.append(
                prop
                | {
                    "cells": [
                        lookup.get((pid, person), {"person_id": person, "prop_id": pid, "stance": None})
                        | {"present": person in present}
                        for person in sorted(members)
                    ],
                    "outcomes": [o for o in _outcomes(connection, pid) if o["meeting"] == n],
                    "tally_violations": [
                        v
                        for v in audit.get("tally_violations", [])
                        if v["prop_id"] == pid and v["meeting"] == n
                    ],
                }
            )
        return {
            "meeting": n,
            "layer": layer,
            "members": [
                members[p] | {"present": p in present, "presence": present.get(p)} for p in sorted(members)
            ],
            "issues": _group(connection, rows),
            "available_issues": _nodes(connection, "issue"),
        }


@router.get("/propositions/{prop_id}")
def proposition(prop_id: str, layer: Layer = "primary"):
    with database() as connection:
        prop = _props(connection).get(prop_id)
        if not prop:
            raise HTTPException(404, "Proposition not found")
        edges = read_table(connection, "kg_edge")
        lineages = [
            e["dst"].removeprefix("lineage:")
            for e in edges
            if e["src"] == f"proposition:{prop_id}"
            and e["rel"] == "concerns"
            and e["dst"].startswith("lineage:")
        ]
        issues = {i["id"]: i for i in _nodes(connection, "issue") if i.get("id")}
        return prop | {
            "issue": issues.get(prop.get("issue_id")),
            "lineages": sorted(set(lineages)),
            "timeline": [e for e in _events(connection, layer) if e["prop_id"] == prop_id],
            "outcomes": _outcomes(connection, prop_id),
            "members": list(_members(connection).values()),
            "layer": layer,
        }


@router.get("/persons/{person_id}/positions")
def person_positions(person_id: str, layer: Layer = "primary"):
    with database() as connection:
        people, props = _people(connection), _props(connection)
        if person_id not in people:
            raise HTTPException(404, "Person not found")
        cells = build_cells(_events(connection, layer), people, layer=layer)
        rows = []
        for cell in cells:
            if cell["person_id"] != person_id or cell["prop_id"] not in props:
                continue
            # Resolve simultaneous alternatives; keep changes within a meeting too.
            signed = []
            moments = dict.fromkeys((r["meeting"], r["seg_id"]) for r in cell["timeline"])
            for moment in moments:
                moment_rows = [r for r in cell["timeline"] if (r["meeting"], r["seg_id"]) == moment]
                resolved = build_cells(moment_rows, {person_id}, layer=layer)
                stance = resolved[0]["stance"] if resolved else None
                if stance in {"support", "oppose"}:
                    signed.append(stance)
            rows.append(
                props[cell["prop_id"]]
                | {"position": cell, "reversal": any(a != b for a, b in pairwise(signed))}
            )
        authored = [
            e["dst"].removeprefix("proposition:")
            for e in read_table(connection, "kg_edge")
            if e["src"] == f"person:{person_id}" and e["rel"] == "proposes"
        ]
        proposals = [
            props[p] | {"outcomes": _outcomes(connection, p)} for p in sorted(set(authored)) if p in props
        ]
        pairs = [
            p | {"person_id": p["b"] if p["a"] == person_id else p["a"]}
            for p in _scope(connection, "all", layer)["pairs"]
            if person_id in {p["a"], p["b"]} and p["eligible"]
        ]
        pairs.sort(key=lambda p: (p["sim"], p["person_id"]))
        return {
            "person": people[person_id],
            "layer": layer,
            "issues": _group(connection, rows),
            "proposals": proposals,
            "closest": list(reversed(pairs[-3:])),
            "furthest": pairs[:3],
            "members": list(_members(connection).values()),
        }


@router.get("/compare")
def compare(a: str = Query(min_length=1), b: str = Query(min_length=1), layer: Layer = "primary"):
    if a == b:
        raise HTTPException(422, "Choose two different people")
    with database() as connection:
        members, props = _members(connection), _props(connection)
        if a not in members or b not in members:
            raise HTTPException(404, "Member not found")
        cells = build_cells(_events(connection, layer), members, layer=layer)
        result = compare_cells(cells, a, b)
        result = {
            kind: [props.get(r["prop_id"], {"id": r["prop_id"]}) | r for r in rows]
            for kind, rows in result.items()
        }
        return result | {
            "a": members[a],
            "b": members[b],
            "layer": layer,
            "issues": _group(
                connection, [r | {"comparison": kind} for kind, rows in result.items() for r in rows]
            ),
        }


@router.get("/coalitions")
def coalitions(scope: str = "all", layer: Layer = "primary"):
    with database() as connection:
        result = _scope(connection, scope, layer)
        return result | {
            "scopes": _meta(connection, "scopes"),
            "people": list(_members(connection).values()),
            "proposition_details": list(_props(connection).values()),
        }
