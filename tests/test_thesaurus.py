"""Thesaurus: corpus acceptance, evidence integrity, curation and isolated API regressions."""

import hashlib
import json
import sqlite3
from collections import Counter

import numpy as np
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pv1920 import paths
from pv1920.server import routes_thesaurus as routes
from pv1920.thesaurus import cluster, facets, postings, stage


def base_signature():
    with sqlite3.connect(paths.DB) as db:
        return {
            table: hashlib.sha256(
                repr(db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()).encode()
            ).hexdigest()
            for table in ("meeting", "segment", "annex", "page", "note", "turn", "turn_segment", "person")
        }


@pytest.fixture(scope="module")
def built():
    before = base_signature()
    result = stage.run()
    assert base_signature() == before
    return result


@pytest.fixture()
def client(built):
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        yield client


def test_curated_acceptance_and_idempotence(built):
    assert built["curated"] is True
    assert built["facets"] == 15
    # The curated thesaurus maps 415 of the 462 printed-index nodes; continuation sub-entries stay unmapped.
    assert built["printed_assigned"] / built["printed_nodes"] >= 0.85
    assert built["polyhierarchy_share"] >= 0.1
    files = [stage.OUTPUT / f"{name}.jsonl" for name in ("concepts", "postings", "merge_suggestions")]
    hashes = [hashlib.sha256(f.read_bytes()).hexdigest() for f in files]
    assert stage.run() == built
    assert hashes == [hashlib.sha256(f.read_bytes()).hexdigest() for f in files]
    concepts = stage.read_jsonl(stage.OUTPUT / "concepts.jsonl")
    stage.validate(concepts)
    assert all(c["status"] == "curated" for c in concepts)
    roots = {c["id"] for c in concepts if not c["broader"]}
    assert len(roots) == 15 and all(r.startswith("facet.") for r in roots)
    reached = set(roots)
    for _ in concepts:
        reached |= {c["id"] for c in concepts if set(c["broader"]) & reached}
    assert len(reached) == len(concepts)
    linked = {node for c in concepts for node in c.get("printed") or []}
    assert len(linked) == built["printed_assigned"]
    multiple = {c["id"] for c in concepts if len(c["broader"]) > 1}
    assert len(multiple) / len(concepts) >= 0.1
    with sqlite3.connect(paths.DB) as db:
        assert db.execute("SELECT count(*) FROM concept").fetchone()[0] == built["concepts"]
        assert dict(db.execute("SELECT source,count(*) FROM posting GROUP BY source")) == built["by_source"]
        assert (
            db.execute(
                "SELECT count(*) FROM posting p LEFT JOIN segment s ON s.id=p.seg_id WHERE s.id IS NULL"
            ).fetchone()[0]
            == 0
        )
        db.execute("INSERT INTO concept_fts(concept_fts,rank) VALUES ('integrity-check',1)")
    provenance = json.loads((stage.OUTPUT / "prov.json").read_text())
    assert provenance["counts"] == built
    assert provenance["elapsed_seconds"] > 0
    for entry in provenance["inputs"]:
        file = paths.ROOT / entry["path"]
        assert hashlib.sha256(file.read_bytes()).hexdigest() == entry["sha256"]


def test_compulsory_jurisdiction_in_meetings_9_to_14(built):
    # The edition's own sources (rules and model-assisted tags) cover the whole debate of meetings 9-14;
    # meetings 9 and 12 never use the literal labels, so rules alone cannot reach them.
    with sqlite3.connect(paths.DB) as db:
        rows = db.execute(
            "SELECT s.meeting,s.fr_text,s.en_text,s.full_text,p.evidence FROM posting p "
            "JOIN segment s ON s.id=p.seg_id WHERE p.concept=? AND p.source IN ('rule','llm')",
            ("c.compulsory-jurisdiction",),
        ).fetchall()
    assert set(range(9, 15)) <= {r[0] for r in rows}
    for _meeting, fr, en, full, raw in rows:
        evidence = json.loads(raw)
        text = {"fr": fr, "en": en, "full": full}[evidence["lang"]]
        assert text[evidence["start"] : evidence["end"]] == evidence["quote"]


def test_all_rule_offsets_are_verbatim(built):
    with sqlite3.connect(paths.DB) as db:
        rows = db.execute(
            "SELECT s.fr_text,s.en_text,s.full_text,p.evidence FROM posting p "
            "JOIN segment s ON s.id=p.seg_id WHERE p.source='rule'"
        )
        for fr, en, full, raw in rows:
            e = json.loads(raw)
            assert {"fr": fr, "en": en, "full": full}[e["lang"]][e["start"] : e["end"]] == e["quote"]


def test_clusters_and_deputy_merge(client, built):
    data = client.get("/api/thesaurus/clusters").json()
    suggestions = data["merge_suggestions"]
    assert any(
        "Deputy Judges" in row["labels"] and "Juges suppléants" in row["labels"] for row in suggestions
    )
    for level in ("fine", "coarse"):
        rows = data["clusters"][level]
        assert len(rows) == built["clusters"][level]
        members = [m for row in rows for m in row["members"]]
        # Clusters are computed over the harvested candidates, before curation merges them.
        candidates = stage.read_jsonl(stage.OUTPUT / "candidates.jsonl")
        assert len(members) == len(set(members)) == len(candidates)
        assert all(row["medoid"] in row["members"] for row in rows)


@pytest.mark.parametrize("query", ["deputy", "suppléants", "suppleants", "supléants"])
def test_bilingual_label_search(client, query):
    response = client.get("/api/thesaurus/search", params={"q": query, "passages": "false"})
    assert response.status_code == 200
    assert "c.deputy-judges" in {c["id"] for c in response.json()["concepts"]}
    assert response.json()["passages"] == []


def test_search_passage_delegation_and_safe_fts(client, monkeypatch):
    calls = []

    def search(q, k):
        calls.append((q, k))
        return [{"seg_id": "example"}]

    monkeypatch.setattr(routes.hybrid, "search", search)
    for query in ['"', "OR NOT near:*", "<script>alert(1)</script>", "deputy"]:
        response = client.get("/api/thesaurus/search", params={"q": query})
        assert response.status_code == 200
        assert response.json()["passages"] == [{"seg_id": "example"}]
    assert all(k == 5 for _, k in calls)
    assert client.get("/api/thesaurus/search?q=").json() == {"concepts": [], "passages": []}
    assert client.get("/api/thesaurus/search", params={"q": "x" * 2001}).status_code == 422


def test_tree_counts_and_polyhierarchy(client):
    data = client.get("/api/thesaurus/tree").json()
    assert len(data["facets"]) == 15
    assert data["sources"] == ["rule", "llm"]
    appearances = Counter()

    def visit(node, path):
        assert node["id"] not in path
        appearances[node["id"]] += 1
        assert node["propagated_count"] >= node["direct_count"]
        assert node["parent"] not in {c["id"] for c in node["also_under"]}
        for child in node["children"]:
            visit(child, {*path, node["id"]})

    for facet in data["facets"]:
        visit(facet, set())
    assert any(count > 1 for count in appearances.values())
    assert set(appearances) == {c["id"] for c in data["nodes"]}
    concepts = {c["id"]: c for c in stage.read_jsonl(stage.OUTPUT / "concepts.jsonl")}
    wanted = {"facet.jurisdiction"}
    for _ in concepts:
        wanted |= {cid for cid, c in concepts.items() if set(c["broader"]) & wanted}
    with sqlite3.connect(paths.DB) as db:
        expected = {
            sid
            for cid, sid in db.execute("SELECT concept,seg_id FROM posting WHERE source!='printed'")
            if cid in wanted
        }
    assert next(c for c in data["facets"] if c["id"] == "facet.jurisdiction")["propagated_count"] == len(
        expected
    )


def test_detail_filters_breadcrumbs_speakers_and_histogram(client):
    base = "/api/thesaurus/concepts/c.compulsory-jurisdiction"
    data = client.get(base).json()
    assert data["pref_en"] == "Compulsory jurisdiction"
    assert len(data["histogram"]) == 35
    assert data["printed_entries"][0]["entries"][0]["raw"]
    assert all(path[-1]["id"] == data["id"] and path[0]["is_facet"] for path in data["breadcrumb_paths"])
    passages = [p for g in data["groups"] for p in g["passages"]]
    assert len(passages) == len({p["seg_id"] for p in passages}) == data["passage_count"]
    assert all("printed" not in p["sources"] for p in passages)
    assert any(p["speaker"] for p in passages)
    assert data["members"]
    assert all("<mark>" in "".join(p["highlighted"].values()) for p in passages)
    assert sum(row["count"] for row in data["histogram"]) == sum(bool(p["meeting"]) for p in passages)
    printed = client.get(base, params={"source": "printed"}).json()
    assert all(p["sources"] == ["printed"] for g in printed["groups"] for p in g["passages"])
    combined = client.get(base, params={"include_printed": "true"}).json()
    assert combined["passage_count"] >= data["passage_count"]
    assert client.get(base, params={"source": "invalid"}).status_code == 422
    assert client.get("/api/thesaurus/concepts/missing").status_code == 404
    facet = client.get("/api/thesaurus/concepts/facet.jurisdiction?descendants=true").json()
    assert facet["passage_count"] == facet["propagated_count"]


@pytest.mark.parametrize(
    "concepts,match",
    [
        ([{"id": "a"}, {"id": "a"}], "Duplicate"),
        ([{"id": "a", "pref_en": "a", "broader": ["b"]}], "Unknown broader"),
        (
            [{"id": "a", "pref_en": "a", "broader": ["b"]}, {"id": "b", "pref_en": "b", "broader": ["a"]}],
            "Cycle",
        ),
    ],
)
def test_curated_validation(concepts, match):
    with pytest.raises(ValueError, match=match):
        stage.validate(concepts)


def test_curated_stage_uses_supplied_graph(built, tmp_path, monkeypatch):
    curated = tmp_path / "curated.yaml"
    curated.write_text(
        yaml.safe_dump(
            {
                "concepts": [
                    {
                        "id": "curated.deputy",
                        "type": "concept",
                        "pref_fr": "Juges suppléants",
                        "pref_en": "Deputy judges",
                        "alt_fr": ["Suppléants"],
                        "alt_en": [],
                        "scope_note_en": "Curated note",
                        "broader": ["facet.composition", "facet.judges"],
                        "related": [],
                        "printed": ["t.suppleants"],
                        "issues": ["iss.composition"],
                    }
                ]
            }
        )
    )
    # Copy the database for the curated rebuild so the corpus build remains provisional.
    copy = tmp_path / "pv.sqlite"
    with sqlite3.connect(paths.DB) as source, sqlite3.connect(copy) as target:
        source.backup(target)
    cached_vectors = np.load(stage.OUTPUT / "candidate_vectors.npy")
    monkeypatch.setattr(paths, "DB", copy)
    monkeypatch.setattr(stage, "CURATED", curated)
    monkeypatch.setattr(stage, "OUTPUT", tmp_path / "build")
    monkeypatch.setattr(stage.cluster, "evidence_vectors", lambda *args: cached_vectors)
    result = stage.run()
    assert result["curated"] and result["concepts"] == 16
    with sqlite3.connect(copy) as db:
        c = json.loads(db.execute("SELECT data FROM concept WHERE id='curated.deputy'").fetchone()[0])
        assert c["scope_note_en"] == "Curated note" and c["status"] == "curated"
        assert c["broader"] == ["facet.composition", "facet.judges"]
        assert db.execute("SELECT count(*) FROM posting WHERE source='rule'").fetchone()[0] > 0


def test_accents_boundaries_weights_and_annotations(tmp_path):
    segments = {
        "s1": {
            "id": "s1",
            "doc": "minutes",
            "pdf_pages": [2, 3],
            "texts": {"fr": "Les JUGES SUPPLÉANTS et l’équité <script>.", "en": "Deputy judges."},
        },
        "s2": {"id": "s2", "doc": "minutes", "pdf_pages": [3], "texts": {"fr": "Inéquité.", "en": ""}},
    }
    concepts = [
        {
            "id": "deputy",
            "type": "concept",
            "pref_fr": "juges suppleants",
            "pref_en": "Deputy judges",
            "pages": [3],
        },
        {"id": "equity", "type": "concept", "pref_fr": "équité"},
    ]
    annotations = tmp_path / "test.p0002.jsonl"
    annotations.write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                {"seg_id": "s1", "concept": "deputy", "quote": "JUGES SUPPLÉANTS", "lang": "fr"},
                {"seg_id": "s1", "concept": "deputy", "quote": "invented", "lang": "fr"},
                {"seg_id": "missing", "concept": "deputy", "quote": "x", "lang": "fr"},
            ]
        )
    )
    rows, warnings = postings.build(concepts, segments, {3: ["s1", "s2"]}, [annotations])
    assert len(warnings) == 2
    assert len([r for r in rows if r["source"] == "llm"]) == 1
    assert all(r["seg_id"] == "s1" for r in rows if r["source"] == "rule")
    assert {r["weight"] for r in rows if r["source"] == "rule" and r["concept"] == "equity"} == {0.6}
    assert {r["weight"] for r in rows if r["source"] == "rule" and r["concept"] == "deputy"} == {1.0}
    rendered = routes.highlighted("<script>é</script>", [{"lang": "fr", "start": 8, "end": 9}], "fr")
    assert rendered == "&lt;script&gt;<mark>é</mark>&lt;/script&gt;"


def test_evidence_vector_formula_and_meeting_sampling():
    class Engine:
        def embed(self, texts):
            return np.asarray([[1.0, 0.0] for _ in texts])

    segments = {f"s{i}": {"ord": i, "meeting": i % 35 + 1} for i in range(300)}
    selected = cluster.sample_by_meeting(set(segments), segments)
    assert len(selected) == len(set(selected)) == 120
    assert {segments[s]["meeting"] for s in selected} == set(range(1, 36))
    candidate = [{"id": "x", "pref_fr": "a", "pref_en": "b", "pages": [1]}]
    vectors = cluster.evidence_vectors(
        candidate,
        segments,
        {1: ["s0"]},
        Engine(),
        np.asarray([[0.0, 1.0], [0.0, 1.0]]),
        [{"seg_id": "s0", "lang": "fr"}, {"seg_id": "s0", "lang": "en"}],
    )
    assert np.allclose(vectors[0], [2**-0.5, 2**-0.5])
    assert len(facets.concepts()) == 15


def test_curated_root_themes_need_no_undocumented_fields():
    rows = [
        {"id": "custom.root", "type": "theme", "pref_en": "My facet"},
        {"id": "custom.child", "type": "concept", "pref_en": "Child", "broader": ["custom.root"]},
    ]
    concepts = stage.curated_concepts(rows, facets.concepts())
    assert len(concepts) == 2
    assert concepts[0]["is_facet"] and concepts[0]["status"] == "curated"
    stage.validate(concepts)


def test_missing_database_is_not_created(tmp_path, monkeypatch):
    missing = tmp_path / "missing.sqlite"
    monkeypatch.setattr(paths, "DB", missing)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        assert client.get("/api/thesaurus/tree").status_code == 503
    assert not missing.exists()
