"""Stage ``kg``: idempotent private tables, research products and provenance.

Only kg_stage.run is wired by the integrator; positions.stage remains the registry
loader. DDL lives here, next to the stage that owns these tables.
"""

import hashlib
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime

import yaml

from pv1920 import paths

from .cells import LAYERS, build_cells
from .coalitions import BOOTSTRAPS, PERMUTATIONS, SEED, analyze
from .events import merge_events, unpack
from .kg import build_graph, export_graph, read_table

OUTPUT = paths.ROOT / "data/build/kg"
PASS_A = paths.ROOT / "data/derived/annotations/stances_a/all.p1.jsonl"
PASS_B = paths.ROOT / "data/derived/annotations/stances_b/all.p1.jsonl"
LEDGER = paths.ROOT / "data/build/provisions/m31_ledger.jsonl"
CURATED = paths.ROOT / "data/curated"
INPUT_TABLES = (
    "proposition",
    "meeting",
    "segment",
    "person",
    "presence",
    "turn",
    "turn_segment",
    "lineage",
    "lineage_member",
    "lineage_edge",
    "provision_version",
    "provision_text",
    "concept",
    "posting",
    "document",
    "document_author",
    "annex",
)
OWN_TABLES = ("stance_event", "tally", "kg_node", "kg_edge", "pair_stat", "coalition", "kg_scope", "kg_meta")
SCHEMA = """
CREATE TABLE IF NOT EXISTS stance_event (
 id TEXT PRIMARY KEY, meeting INTEGER, seg_id TEXT, person_id TEXT, prop_id TEXT, stance TEXT,
 mode TEXT, layer TEXT, quote TEXT, lang TEXT, condition TEXT, context_seg_id TEXT,
 pass_a TEXT, pass_b TEXT, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS stance_event_prop ON stance_event(prop_id,meeting);
CREATE INDEX IF NOT EXISTS stance_event_person ON stance_event(person_id,meeting);
CREATE TABLE IF NOT EXISTS tally (
 prop_id TEXT, meeting INTEGER, seg_id TEXT, "for" INTEGER, against INTEGER, abstain INTEGER,
 outcome TEXT, quote TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kg_node (id TEXT PRIMARY KEY, type TEXT, label_fr TEXT, label_en TEXT, attrs TEXT);
CREATE TABLE IF NOT EXISTS kg_edge (
 src TEXT, rel TEXT, dst TEXT, attrs TEXT, layer TEXT, evidence_seg TEXT, quote TEXT);
CREATE INDEX IF NOT EXISTS kg_edge_src ON kg_edge(src,rel);
CREATE TABLE IF NOT EXISTS pair_stat (
 a TEXT, b TEXT, scope TEXT, layer TEXT, shared INTEGER, agree INTEGER, conflict INTEGER, sim REAL,
 ci_low REAL, ci_high REAL, stability REAL, PRIMARY KEY(a,b,scope,layer));
CREATE TABLE IF NOT EXISTS coalition (
 scope TEXT, layer TEXT, method TEXT, members TEXT, stability REAL, null_p REAL, data TEXT);
CREATE TABLE IF NOT EXISTS kg_scope (scope TEXT, layer TEXT, data TEXT, PRIMARY KEY(scope,layer));
CREATE TABLE IF NOT EXISTS kg_meta (key TEXT PRIMARY KEY, data TEXT);
"""


def dumps(value):
    def encode(item):
        if isinstance(item, date):
            return item.isoformat()
        raise TypeError(f"Unsupported JSON value: {type(item).__name__}")

    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, default=encode)


def _jsonl(path):
    return (
        [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []
    )


def _yaml(name, key):
    path = CURATED / f"{name}.yaml"
    return (yaml.safe_load(path.read_text()) or {}).get(key, []) if path.exists() else []


def scope_specs(phases, issues):
    scopes = [{"id": "all", "label_en": "All meetings", "label_fr": "Toutes les séances"}]
    for phase in phases:
        bounds = phase.get("meetings", [])
        meetings = list(range(bounds[0], bounds[1] + 1)) if len(bounds) == 2 else bounds
        scopes.append(phase | {"id": f"phase.{phase['id']}", "meetings": meetings})
    return scopes + [issue | {"id": issue["id"], "issue_id": issue["id"]} for issue in issues]


def run() -> dict:
    started, started_utc = time.perf_counter(), datetime.now(UTC).isoformat()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    paths.DB.parent.mkdir(parents=True, exist_ok=True)
    files = [PASS_A, PASS_B, LEDGER, *(CURATED / f"{name}.yaml" for name in ("issues", "phases", "roster"))]
    inputs = [
        {
            "path": str(file),
            "exists": file.exists(),
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest() if file.exists() else None,
        }
        for file in files
    ]
    with closing(sqlite3.connect(paths.DB)) as connection:
        connection.row_factory = sqlite3.Row
        tables = {table: read_table(connection, table) for table in INPUT_TABLES}
        # Logical hashes are stable across our own writes to the shared database.
        inputs.extend(
            {
                "table": table,
                "rows": len(rows),
                "sha256": hashlib.sha256(dumps(sorted(rows, key=dumps)).encode()).hexdigest(),
            }
            for table, rows in tables.items()
        )
        props = tables["proposition"]
        for prop in props:
            for key in ("rivals", "sources", "members", "addressed_in", "origins"):
                prop[key] = unpack(prop.get(key))
        issues, phases = _yaml("issues", "issues"), _yaml("phases", "phases")
        people = tables["person"] or _yaml("roster", "persons")
        tables["person"] = people
        members = {p["id"] for p in people if p.get("role") == "member"}
        events, tallies, audit = merge_events(
            _jsonl(PASS_A), _jsonl(PASS_B), tables["segment"], props, _jsonl(LEDGER)
        )
        nodes, edges = build_graph(tables, props, events, tallies, issues)
        scopes = scope_specs(phases, issues)
        excluded = {i["id"] for i in issues if i.get("exclude_from_coalitions")}
        scope_results = []
        for scope in scopes:
            prop_ids = {
                p["id"]
                for p in props
                if p.get("issue_id") not in excluded
                and (not scope.get("issue_id") or p.get("issue_id") == scope["issue_id"])
            }
            for layer in LAYERS:
                cells = build_cells(
                    events, members, layer=layer, meetings=scope.get("meetings"), prop_ids=prop_ids
                )
                scope_results.append(analyze(cells, members, scope=scope["id"], layer=layer))
        summary = {
            "stage": "kg",
            "events": len(events),
            "layers": dict(sorted(Counter(e["layer"] for e in events).items())),
            "tallies": len(tallies),
            "nodes": len(nodes),
            "edges": len(edges),
            "scopes": len(scopes),
            "pair_stats": sum(len(r["pairs"]) for r in scope_results),
            "coalitions": sum(len(r["clusters"]) for r in scope_results),
            "tally_violations": len(audit["tally_violations"]),
            "unmapped_ledger": len(audit["unmapped_ledger"]),
            "invalid_rows": len(audit["invalid_rows"]),
            "stance_inputs_present": [PASS_A.exists(), PASS_B.exists()],
        }
        export_graph(OUTPUT, nodes, edges)
        for filename, data in (
            ("coalitions.json", {"scopes": scopes, "results": scope_results}),
            ("audit.json", audit),
            ("events.json", events),
            ("tallies.json", tallies),
        ):
            (OUTPUT / filename).write_text(dumps(data) + "\n")
        connection.executescript(SCHEMA)
        with connection:
            for table in OWN_TABLES:
                connection.execute(f'DELETE FROM "{table}"')
            connection.executemany(
                "INSERT INTO stance_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        *tuple(
                            e.get(k)
                            for k in (
                                "id",
                                "meeting",
                                "seg_id",
                                "person_id",
                                "prop_id",
                                "stance",
                                "mode",
                                "layer",
                                "quote",
                                "lang",
                                "condition",
                                "context_seg_id",
                            )
                        ),
                        dumps(e["pass_a"]),
                        dumps(e["pass_b"]),
                        dumps(e),
                    )
                    for e in events
                ],
            )
            connection.executemany(
                "INSERT INTO tally VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (
                        *tuple(
                            t.get(k)
                            for k in (
                                "prop_id",
                                "meeting",
                                "seg_id",
                                "for",
                                "against",
                                "abstain",
                                "outcome",
                                "quote",
                            )
                        ),
                        dumps(t),
                    )
                    for t in tallies
                ],
            )
            connection.executemany(
                "INSERT INTO kg_node VALUES (?,?,?,?,?)",
                [(n["id"], n["type"], n["label_fr"], n["label_en"], dumps(n["attrs"])) for n in nodes],
            )
            connection.executemany(
                "INSERT INTO kg_edge VALUES (?,?,?,?,?,?,?)",
                [
                    (
                        e["src"],
                        e["rel"],
                        e["dst"],
                        dumps(e["attrs"]),
                        e["layer"],
                        e["evidence_seg"],
                        e["quote"],
                    )
                    for e in edges
                ],
            )
            for result in scope_results:
                scope, layer = result["scope"], result["layer"]
                connection.execute("INSERT INTO kg_scope VALUES (?,?,?)", (scope, layer, dumps(result)))
                connection.executemany(
                    "INSERT INTO pair_stat VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            p["a"],
                            p["b"],
                            scope,
                            layer,
                            p["shared"],
                            p["agree"],
                            p["conflict"],
                            p["sim"],
                            *(p["ci"] or [None, None]),
                            p["stability"],
                        )
                        for p in result["pairs"]
                    ],
                )
                connection.executemany(
                    "INSERT INTO coalition VALUES (?,?,?,?,?,?,?)",
                    [
                        (
                            scope,
                            layer,
                            "average_linkage",
                            dumps(c["members"]),
                            c["stability"],
                            c["null_p"],
                            dumps(c),
                        )
                        for c in result["clusters"]
                    ],
                )
            for key, value in (("audit", audit), ("scopes", scopes), ("summary", summary)):
                connection.execute("INSERT INTO kg_meta VALUES (?,?)", (key, dumps(value)))
    provenance = {
        "stage": "kg",
        "started_utc": started_utc,
        "seconds": time.perf_counter() - started,
        "inputs": inputs,
        "counts": summary,
        "seed": SEED,
        "bootstraps": BOOTSTRAPS,
        "permutations": PERMUTATIONS,
        "layers": {key: sorted(value) for key, value in LAYERS.items()},
        "notes": [
            "Primary includes named votes; +disputed adds single-pass and contradictory codings.",
            "Missing passes do not create primary speech evidence.",
            "Conditional/unclear/abstain count as engagement, not signed agreement.",
            "Phase boundaries are provisional curated metadata; issue scopes are descriptive.",
        ],
    }
    (OUTPUT / "prov.json").write_text(dumps(provenance) + "\n")
    return summary
