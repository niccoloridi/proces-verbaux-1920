"""Positions: three meetings, four members, six propositions, plus sparse/empty cases."""

import json
import sqlite3
from collections import Counter
from pathlib import Path

import networkx as nx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pv1920 import paths
from pv1920.positions import kg_stage as stage
from pv1920.positions.cells import build_cells
from pv1920.positions.coalitions import analyze, compare_cells
from pv1920.positions.events import article_refs, merge_events
from pv1920.positions.kg import matching_versions
from pv1920.server.routes_positions import router

FIXTURE = Path(__file__).parent / "fixtures/positions/debate.json"


@pytest.fixture
def fixture():
    return json.loads(FIXTURE.read_text())


def merged(fixture):
    return merge_events(
        fixture["pass_a"], fixture["pass_b"], fixture["tables"]["segment"], fixture["tables"]["proposition"]
    )


def make_database(path, tables):
    with sqlite3.connect(path) as connection:
        for name, rows in tables.items():
            columns = sorted({key for row in rows for key in row})
            definition = ",".join(
                f'"{key}" {"INTEGER" if key in {"n", "meeting", "ord"} else "TEXT"}' for key in columns
            )
            connection.execute(f'CREATE TABLE "{name}" ({definition})')
            placeholders = ",".join("?" for _ in columns)
            connection.executemany(
                f'INSERT INTO "{name}" VALUES ({placeholders})',
                [
                    [
                        json.dumps(row.get(key)) if isinstance(row.get(key), dict | list) else row.get(key)
                        for key in columns
                    ]
                    for row in rows
                ],
            )


def configure(monkeypatch, tmp_path, fixture=None):
    monkeypatch.setattr(paths, "DB", tmp_path / "pv.sqlite")
    monkeypatch.setattr(stage, "OUTPUT", tmp_path / "kg")
    monkeypatch.setattr(stage, "CURATED", tmp_path / "curated")
    monkeypatch.setattr(stage, "PASS_A", tmp_path / "a.jsonl")
    monkeypatch.setattr(stage, "PASS_B", tmp_path / "b.jsonl")
    monkeypatch.setattr(stage, "LEDGER", tmp_path / "ledger.jsonl")
    if fixture:
        import yaml

        make_database(paths.DB, fixture["tables"])
        stage.CURATED.mkdir()
        for key in ("issues", "phases"):
            (stage.CURATED / f"{key}.yaml").write_text(yaml.safe_dump({key: fixture[key]}))
        for key, path in (("pass_a", stage.PASS_A), ("pass_b", stage.PASS_B)):
            path.write_text("".join(json.dumps(r) + "\n" for r in fixture[key]))


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    fixture = json.loads(FIXTURE.read_text())
    tmp_path = tmp_path_factory.mktemp("kg")
    with pytest.MonkeyPatch.context() as patch:
        configure(patch, tmp_path, fixture)
        summary = stage.run()
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            yield {"client": client, "summary": summary, "output": stage.OUTPUT, "db": paths.DB}


def test_agreement_and_provenance(fixture):
    events, tallies, audit = merged(fixture)
    assert Counter(e["layer"] for e in events) == {"primary": 70, "disputed": 3, "vote": 2}
    assert audit["agreement"]["agreed"] == 72
    assert audit["agreement"]["disputed"] == 2
    primary = next(e for e in events if e["layer"] == "primary")
    assert primary["pass_a"][0]["prov"]["pass"] == "a"
    assert primary["pass_b"][0]["prov"]["pass"] == "b"
    assert len(tallies) == 1 and len(tallies[0]["sources"]) == 2
    assert audit["tally_violations"] == [
        {"prop_id": "p1", "meeting": 3, "seg_id": "s3.01", "field": "for", "printed": 1, "named": 2}
    ]
    assert not audit["invalid_rows"]


def test_latest_mixed_ambiguous_and_members(fixture):
    events, _, _ = merged(fixture)
    cells = build_cells(events, set("abcd"))
    assert len(cells) == 24
    a1 = next(c for c in cells if (c["person_id"], c["prop_id"]) == ("a", "p1"))
    assert a1["stance"] == "support" and a1["mixed"] and a1["n_events"] == 4
    disputed = build_cells(events, set("abcd"), layer="+disputed", meetings={1})
    d5 = next(c for c in disputed if (c["person_id"], c["prop_id"]) == ("d", "p5"))
    assert d5["ambiguous"] and d5["stance"] == "unclear"
    assert not build_cells(events, {"clerk"})
    assert len(build_cells(events, set("abcd"), layer="votes-only")) == 2
    with pytest.raises(ValueError):
        build_cells(events, set("abcd"), layer="invented")


def test_pair_statistics_ci_and_seed(fixture):
    events, _, _ = merged(fixture)
    cells = build_cells(events, set("abcd"))
    first = analyze(cells, set("abcd"), bootstraps=2000, permutations=1000)
    assert first == analyze(cells, set("abcd"), bootstraps=2000, permutations=1000)
    ab = next(p for p in first["pairs"] if (p["a"], p["b"]) == ("a", "b"))
    ac = next(p for p in first["pairs"] if (p["a"], p["b"]) == ("a", "c"))
    assert ab["shared"] == 6 and ab["agree"] == 5 and ab["conflict"] == 0
    assert ab["sim"] == pytest.approx(5 / 6)
    assert 0 <= ab["ci"][0] <= ab["sim"] <= ab["ci"][1] <= 1
    assert ac["sim"] == -1 and ac["ci"] == [-1.0, -1.0]
    assert 0 < first["null_p"] <= 1
    assert all(c["null_p"] < 0.05 for c in first["clusters"])
    assert all(0 <= d["stability"] <= 1 for d in first["dendrogram"])
    assert first["louvain"]["method"] == "positive_edges_robustness_only"
    comparison = compare_cells(cells, "a", "b")
    assert len(comparison["agree"]) == 5 and len(comparison["qualified"]) == 1


def test_sparse_null_and_no_issue_clustering():
    same = [{"person_id": p, "prop_id": str(i), "stance": "support"} for p in "abcd" for i in range(6)]
    unanimous = analyze(same, set("abcd"), bootstraps=30, permutations=49)
    assert unanimous["null_p"] == 1 and not unanimous["clusters"]
    assert unanimous["verdict"] == "not_above_null"
    sparse = analyze(
        [c for c in same if c["prop_id"] in {"0", "1", "2", "3"}], set("abcd"), bootstraps=30, permutations=49
    )
    assert all(not p["eligible"] for p in sparse["pairs"]) and not sparse["clusters"]
    issue = analyze(same, set("abcd"), scope="iss.one", bootstraps=30, permutations=49)
    assert not issue["clusters"] and not issue["dendrogram"] and not issue["louvain"]["groups"]
    assert issue["verdict"] == "issue_descriptive"


def test_ledger_mapping_and_unmapped():
    ledger = [
        {
            "article": "1",
            "named": {"against": ["a"], "abstain": ["b"]},
            "outcome": "adopted",
            "evidence": {"seg_id": "s31", "quote": "a opposed; b abstained", "lang": "en"},
        },
        {"article": "10", "named": {}, "evidence": {"seg_id": "s31"}},
    ]
    props = [
        {"id": "p1", "article_ref": "S3.a1"},
        {"id": "p2", "article_ref": "S3.a11"},
        {"id": "p3", "article_ref": "S1.c2.a1"},
    ]
    events, tallies, audit = merge_events([], [], [{"id": "s31", "meeting": 31}], props, ledger)
    assert len(events) == 2 and {e["prop_id"] for e in events} == {"p1"}
    assert {e["stance"] for e in events} == {"oppose", "abstain"}
    assert len(tallies) == 1 and audit["unmapped_ledger"] == [ledger[1]]
    assert article_refs("S1.c2.a31; S3 article 35; S4.a35") == {("S1", "31"), ("S3", "35"), ("S4", "35")}


def test_lineage_reference_windows_and_chapters():
    versions = [
        {"id": "S1.c1.a2", "text_id": "S1", "stage": "S1", "num": "2"},
        {"id": "S1.c2.a2", "text_id": "S1", "stage": "S1", "num": "2"},
        {"id": "S3.a2", "text_id": "S3", "stage": "S3", "num": "2"},
    ]
    texts = [
        {"id": "S1", "stage": "S1", "data": json.dumps({"meeting": 25})},
        {"id": "S3", "stage": "S3", "data": json.dumps({"meeting": 31})},
    ]
    prop = {"article_ref": "S1.c2.a2", "first_meeting": 26, "last_meeting": 30}
    assert [r["id"] for r in matching_versions(prop, versions, texts)] == ["S1.c2.a2"]
    assert not matching_versions(prop | {"article_ref": "S3.a2"}, versions, texts)
    assert not matching_versions(prop | {"first_meeting": 32}, versions, texts)
    assert not matching_versions(prop | {"article_ref": "Article 2"}, versions, texts)


def test_tally_zero_abstentions_and_single_pass_votes():
    rows = [
        {
            "kind": "event",
            "seg_id": "s1",
            "meeting": 1,
            "person_id": "a",
            "prop_id": "p1",
            "stance": "abstain",
            "mode": "vote",
            "quote": "I abstain.",
        },
        {"kind": "tally", "seg_id": "s1", "meeting": 1, "prop_id": "p1", "tally_abstain": 0},
    ]
    events, tallies, audit = merge_events(rows, [])
    assert len(events) == 1 and events[0]["layer"] == "vote"
    assert audit["tally_violations"][0]["field"] == "abstain"
    assert len(tallies) == 1 and audit["agreement"]["agreed"] == 0


def test_exports_and_stage_counts(built):
    summary = built["summary"]
    assert summary["events"] == 75 and summary["tallies"] == 1 and summary["tally_violations"] == 1
    assert summary["scopes"] == 4 and summary["pair_stats"] == 72
    graph = nx.read_graphml(built["output"] / "kg.graphml")
    assert graph.number_of_nodes() == summary["nodes"] and graph.number_of_edges() == summary["edges"]
    assert nx.read_gexf(built["output"] / "kg.gexf").number_of_edges() == summary["edges"]
    assert {e["rel"] for *_, e in graph.edges(data=True)} >= {
        "supports",
        "opposes",
        "conditional",
        "proposes",
        "authored",
        "concerns",
        "refines",
        "rival_of",
        "outcome",
        "debated_in",
        "about",
        "continues",
    }
    assert graph.nodes["proposition:p1"]["type"] == "proposition"
    assert any(a == "proposition:p1" and b == "lineage:L1" for a, b in graph.edges())
    data = json.loads((built["output"] / "kg.jsonld").read_text())
    assert "skos" in data["@context"] and len(data["@graph"]) == summary["nodes"] + summary["edges"]
    prov = json.loads((built["output"] / "prov.json").read_text())
    assert prov["seconds"] >= 0 and prov["bootstraps"] == 2000 and prov["permutations"] == 1000
    assert all(i["sha256"] for i in prov["inputs"] if i.get("exists") or i.get("table"))


def test_all_api_shapes(built):
    client = built["client"]
    debate = client.get("/api/positions/meetings/2/debate").json()
    assert debate["meeting"] == 2 and len(debate["members"]) == 4
    assert next(m for m in debate["members"] if m["id"] == "d")["present"] is False
    assert len(debate["issues"]) == 2
    assert all(len(p["cells"]) == 4 for g in debate["issues"] for p in g["propositions"])
    prop = client.get("/api/positions/propositions/p1").json()
    assert prop["lineages"] == ["L1"] and prop["timeline"] and prop["outcomes"]
    person = client.get("/api/positions/persons/a/positions").json()
    assert any(p["reversal"] for g in person["issues"] for p in g["propositions"] if p["id"] == "p1")
    assert person["proposals"] and person["closest"][0]["ci"]
    compare = client.get("/api/positions/compare", params={"a": "a", "b": "c"}).json()
    assert len(compare["conflict"]) == 6 and compare["issues"]
    coal = client.get("/api/positions/coalitions").json()
    assert len(coal["pairs"]) == 6 and len(coal["matrix"]) == 4 and len(coal["scopes"]) == 4
    assert len(coal["order"]) == 4
    disputed = client.get("/api/positions/meetings/1/debate", params={"layer": "+disputed"}).json()
    assert next(
        c
        for g in disputed["issues"]
        for p in g["propositions"]
        if p["id"] == "p5"
        for c in p["cells"]
        if c["person_id"] == "d"
    )["ambiguous"]
    vote = client.get("/api/positions/meetings/3/debate", params={"layer": "votes-only"}).json()
    assert all(
        c.get("layer") in {None, "vote"}
        for g in vote["issues"]
        for p in g["propositions"]
        for c in p["cells"]
    )
    assert client.get("/api/positions/coalitions", params={"scope": "phase.ph1"}).status_code == 200
    assert (
        client.get("/api/positions/meetings/2/debate", params={"issue": "iss.one"}).json()["issues"][0][
            "issue"
        ]["id"]
        == "iss.one"
    )


@pytest.mark.parametrize(
    "url,status",
    [
        ("meetings/0/debate", 422),
        ("meetings/36/debate", 422),
        ("meetings/4/debate", 404),
        ("coalitions?scope=unknown", 404),
        ("coalitions?layer=unknown", 422),
        ("persons/unknown/positions", 404),
        ("propositions/unknown", 404),
        ("compare?a=a&b=a", 422),
        ("compare?a=a&b=clerk", 404),
        ("compare", 422),
    ],
)
def test_api_errors(built, url, status):
    assert built["client"].get(f"/api/positions/{url}").status_code == status


def test_empty_idempotence_and_read_only_inputs(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path)
    make_database(paths.DB, {"sentinel": [{"value": "preserve"}]})
    first = stage.run()
    products = {p.name: p.read_bytes() for p in stage.OUTPUT.iterdir() if p.name != "prov.json"}
    assert first == stage.run()
    assert first["events"] == 0 and first["nodes"] == 0 and first["stance_inputs_present"] == [False, False]
    assert products == {p.name: p.read_bytes() for p in stage.OUTPUT.iterdir() if p.name != "prov.json"}
    with sqlite3.connect(paths.DB) as connection:
        assert connection.execute("SELECT value FROM sentinel").fetchone() == ("preserve",)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/api/positions/coalitions").json()["pairs"] == []
        assert client.get("/api/positions/meetings/1/debate").json()["issues"] == []


def test_curated_yaml_dates(monkeypatch, tmp_path):
    configure(monkeypatch, tmp_path)
    stage.CURATED.mkdir()
    (stage.CURATED / "phases.yaml").write_text(
        "phases:\n  - id: ph1\n    meetings: [1, 3]\n    dates: [1920-06-16, 1920-06-18]\n"
    )
    assert stage.run()["scopes"] == 2
    data = json.loads((stage.OUTPUT / "coalitions.json").read_text())
    assert data["scopes"][1]["dates"] == ["1920-06-16", "1920-06-18"]


def test_fixture_rebuild_preserves_upstream(monkeypatch, tmp_path, fixture):
    configure(monkeypatch, tmp_path, fixture)
    with sqlite3.connect(paths.DB) as connection:
        before = {t: connection.execute(f'SELECT * FROM "{t}"').fetchall() for t in fixture["tables"]}
    first = stage.run()
    products = {p.name: p.read_bytes() for p in stage.OUTPUT.iterdir() if p.name != "prov.json"}
    assert first == stage.run()
    assert products == {p.name: p.read_bytes() for p in stage.OUTPUT.iterdir() if p.name != "prov.json"}
    with sqlite3.connect(paths.DB) as connection:
        assert all(
            connection.execute(f'SELECT * FROM "{t}"').fetchall() == rows for t, rows in before.items()
        )


def test_missing_stage_is_service_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "DB", tmp_path / "missing.sqlite")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/api/positions/coalitions").status_code == 503
