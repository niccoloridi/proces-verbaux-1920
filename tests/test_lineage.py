"""Lineages: corpus gates, adversarial matching, replay, API and isolation checks."""

import hashlib
import json
import re
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pv1920 import paths
from pv1920.provisions import lineage_stage as stage
from pv1920.provisions.diff import diff, reconstruct
from pv1920.provisions.lineage import build_lineages, infer
from pv1920.provisions.match import Scorer, assign, relation
from pv1920.server.routes_provisions import router


@pytest.fixture(scope="module")
def corpus():
    # Rebuild only in this package's product directory; the provisions build stays untouched.
    with tempfile.TemporaryDirectory(dir=stage.OUTPUT, prefix="test-lineage-") as directory:
        directory = Path(directory)
        original_db = paths.DB
        for name in ("versions", "texts", "cues", "m31_ledger"):
            (directory / f"{name}.jsonl").write_bytes((stage.OUTPUT / f"{name}.jsonl").read_bytes())
        with (sqlite3.connect(f"{original_db.as_uri()}?mode=ro", uri=True) as src,
              sqlite3.connect(directory / "pv.sqlite") as dst):
            src.backup(dst)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(paths, "DB", directory / "pv.sqlite")
            patch.setattr(stage, "OUTPUT", directory)
            patch.setattr(stage, "DECISIONS", directory / "decisions.jsonl")
            with sqlite3.connect(paths.DB) as db:
                before = db.execute("SELECT id,data FROM provision_version ORDER BY id").fetchall()
                db.execute("CREATE TABLE IF NOT EXISTS lineage_other(value TEXT)")
                db.execute("INSERT INTO lineage_other VALUES ('preserve')")
            first = stage.run()
            products = {name: (directory / name).read_bytes() for name in ["review_queue.jsonl"]}
            second = stage.run()
            assert first == second
            assert products == {name: (directory / name).read_bytes() for name in products}
            with sqlite3.connect(paths.DB) as db:
                assert db.execute("SELECT id,data FROM provision_version ORDER BY id").fetchall() == before
                assert db.execute("SELECT value FROM lineage_other").fetchall() == [("preserve",)]
                assert not db.execute("PRAGMA foreign_key_check").fetchall()
            yield {"directory": directory, "db": paths.DB, "summary": second}


def test_l38_and_compulsory_jurisdiction(corpus):
    with sqlite3.connect(corpus["db"]) as db:
        versions = {r[0] for r in db.execute("SELECT version_id FROM lineage_member WHERE lineage_id='L38'")}
        assert {"S5.a38", "S4.a35", "S3.a35", "S1.c2.a31", "S2a.a31", "S2b.c2.a31",
                "S2c.c0.a31", "S0.m15.a1.au1", "S0.m13.a3.au1"} <= versions
        assert db.execute("SELECT relation FROM lineage_edge WHERE from_ver='S4.a34' AND to_ver='S5.a36'"
                          ).fetchone() == ("revised",)


def test_cue_hard_constraints(corpus):
    with sqlite3.connect(corpus["db"]) as db:
        merges = db.execute("SELECT from_ver,relation,score,cue_id FROM lineage_edge "
                            "WHERE to_ver='S2b.c1.a25bis'").fetchall()
        assert {r[0] for r in merges if r[1] == "merged"} >= {"S1.c1.a13", "S2a.a19"}
        assert all(r[2] == 1. and r[3] for r in merges)
        row = db.execute("SELECT from_ver,score,cue_id FROM lineage_edge WHERE to_ver='S3.a47'").fetchone()
        assert row[0] == "S2b.c3.a13" and row[1] == 1 and "s0660.06" in row[2]
    report = json.loads((corpus["directory"] / "lineage_report.json").read_text())
    assert len(report["cue_audit"]) == 61
    assert not any(c["status"] == "unresolved" for c in report["cue_audit"])


def test_membership_report_and_lossless_diffs(corpus):
    with sqlite3.connect(corpus["db"]) as db:
        assert not db.execute("SELECT v.id,COUNT(m.version_id) FROM provision_version v "
                              "LEFT JOIN lineage_member m ON m.version_id=v.id WHERE v.stage IN ('S3','S4') "
                              "GROUP BY v.id HAVING COUNT(m.version_id) != 1").fetchall()
        db.row_factory = sqlite3.Row
        edges = [dict(r) for r in db.execute("SELECT * FROM lineage_edge")]
        versions = {r["id"]: dict(r) for r in db.execute("SELECT * FROM provision_version")}
        for edge in edges:
            for lang in ("fr", "en"):
                old, new = versions[edge["from_ver"]][lang], versions[edge["to_ver"]][lang]
                ops = diff(old, new)
                assert reconstruct(ops) == new
                assert reconstruct(ops, target=False) == old
        report = json.loads((corpus["directory"] / "lineage_report.json").read_text())
        assert report["per_status"] == dict(Counter(r[0] for r in db.execute("SELECT status FROM lineage")))
        expected = [e for e in edges if e["status"] == "review"]
        assert sorted(report["review"], key=lambda e: (e["from_ver"], e["to_ver"])) == sorted(
            expected, key=lambda e: (e["from_ver"], e["to_ver"]))
        final = [e for e in edges if versions[e["from_ver"]]["stage"] == "S4" and
                 versions[e["to_ver"]]["stage"] == "S5" and e["status"] in {"auto", "confirmed"}]
        assert report["precision_proxy"] == sum(e["cos"] >= .8 for e in final) / len(final)
    prov = json.loads((corpus["directory"] / "lineage_prov.json").read_text())
    assert prov["model"] == "BAAI/bge-m3"
    assert prov["elapsed_seconds"] > 0
    for item in prov["inputs"]:
        assert hashlib.sha256((paths.ROOT / item["path"]).read_bytes()).hexdigest() == item["sha256"]


@pytest.mark.parametrize(("old", "new"), [("", ""), ("", "é—à\n\t!"), ("foo\r\nbar", "foo bar"),
                                          ("**<script>**", "& État’s « loi »."),
                                          ("mot " * 300, "mot " * 280 + "fin\n")])
def test_diff_whitespace_unicode_and_repetition(old, new):
    ops = diff(old, new)
    assert reconstruct(ops) == new
    assert reconstruct(ops, target=False) == old


def test_thresholds_and_dummy_assignment():
    assert [relation(v) for v in [.3999, .4, .55, .7999, .8]] == [
        None, "revised", "revised", "revised", "continues"]
    assert assign(np.array([[.9, .39], [.8, .0]])) == [(0, 0)]
    assert assign(np.empty((0, 3))) == []


def version(text, num, paras, page, chapter="1"):
    return {"id": f"{text}.a{num}", "text_id": text, "stage": text[:2], "num": str(num),
            "num_sort": int(num) * 10, "chapter": chapter, "pdf_from": page,
            "fr": "\n\n".join(paras), "en": "\n\n".join(paras),
            "paras": [{"fr": p, "en": p} for p in paras]}


class WordEngine:
    model_id = "test-only-word-vectors"

    def embed(self, texts):
        vocab = sorted({w for t in texts for w in re.findall(r"\w+", t.lower())})
        return np.array([[re.findall(r"\w+", t.lower()).count(w) for w in vocab] for t in texts])


A = "alpha bravo charlie delta echo foxtrot golf hotel india juliet"
B = "kilo lima mike november oscar papa quebec romeo sierra tango"
C = "uniform victor whiskey xray yankee zulu ant bear cat dog"


def test_partial_revisions_bridge_uncovered_s1():
    versions = [version("S1", 1, [A], 1), version("S1", 2, [B], 1),
                version("S2a", 1, [A], 2), version("S3", 1, [A], 3), version("S3", 2, [B], 3)]
    edges, _ = infer(versions, [], Scorer(versions, WordEngine()))
    pairs = {(e["from_ver"], e["to_ver"]) for e in edges}
    assert ("S1.a2", "S3.a2") in pairs
    assert ("S2a.a1", "S3.a1") in pairs
    assert ("S1.a1", "S3.a1") not in pairs


def test_content_split_and_merge():
    merged = [version("S1", 1, [A], 1), version("S1", 2, [B], 1),
              version("S2a", 1, [A, B], 2)]
    edges, _ = infer(merged, [], Scorer(merged, WordEngine()))
    assert len(edges) == 2 and all(e["relation"] == "merged" for e in edges)
    split = [version("S1", 1, [A, B], 1), version("S2a", 1, [A], 2), version("S2a", 2, [B], 2)]
    edges, _ = infer(split, [], Scorer(split, WordEngine()))
    assert len(edges) == 2 and all(e["relation"] == "split" for e in edges)
    lineages, members = build_lineages(split, edges)
    assert len(lineages) == 2
    assert all(count == 1 for count in Counter(m["version_id"] for m in members).values())


def test_decision_replay_and_temporal_validation():
    versions = [version("S1", 1, [A], 1), version("S3", 1, [A], 3)]
    scorer = Scorer(versions, WordEngine())
    decision = {"from_ver": "S1.a1", "to_ver": "S3.a1", "decision": "reject", "by": "editor", "why": "test"}
    edges, _ = infer(versions, [], scorer, [decision])
    assert edges[0]["status"] == "rejected"
    decision["decision"] = "confirm"
    edges, _ = infer(versions, [], scorer, [decision])
    assert edges[0]["status"] == "confirmed"
    decision["from_ver"], decision["to_ver"] = decision["to_ver"], decision["from_ver"]
    with pytest.raises(ValueError, match="temporal"):
        infer(versions, [], scorer, [decision])


def test_routes_statute_ladder_errors_and_diffs(corpus):
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        rows = client.get("/api/provisions/statute").json()
        assert len(rows) == 64 and [r["num"] for r in rows] == [str(n) for n in range(1, 65)]
        assert all(r["fr"] and r["en"] and r["lineage_id"] and r["n_stages"] for r in rows)
        response = client.get("/api/provisions/lineages/L38")
        assert response.status_code == 200
        ladder = response.json()["ladder"]
        assert ladder[0]["id"] == "S5.a38"
        by_id = {s["id"]: s for s in ladder}
        for step in ladder:
            for change in step["diffs"]:
                for lang in ("fr", "en"):
                    assert reconstruct(change["ops"][lang]) == by_id[change["to_ver"]][lang]
            assert all(d["label"] == "possible references" for d in step["debates"])
        assert response.json()["ledger"]
        assert client.get("/api/provisions/lineages/absent").status_code == 404
        assert client.get("/api/provisions/lineages?status=invalid").status_code == 422
        for status in ("dropped_in_committee", "dropped_by_assembly", "added_after_committee"):
            assert all(r["status"] == status for r in client.get(
                f"/api/provisions/lineages?status={status}").json())
        assert client.get("/api/provisions/texts/S1").status_code == 200
        assert client.get("/api/provisions/cues").status_code == 200


def test_unbuilt_api_does_not_create_database(corpus, monkeypatch):
    monkeypatch.setattr(paths, "DB", corpus["directory"] / "absent.sqlite")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/api/provisions/statute").status_code == 503
        assert client.get("/api/provisions/lineages/L38").status_code == 503
    assert not paths.DB.exists()


def test_stage_replays_decision_file(corpus, monkeypatch):
    with tempfile.TemporaryDirectory(dir=corpus["directory"], prefix="replay-") as directory:
        directory = Path(directory)
        for name in ("versions", "texts", "cues", "m31_ledger"):
            (directory / f"{name}.jsonl").write_bytes((corpus["directory"] / f"{name}.jsonl").read_bytes())
        with (sqlite3.connect(corpus["db"]) as src,
              sqlite3.connect(directory / "pv.sqlite") as dst):
            src.backup(dst)
        decisions = directory / "decisions.jsonl"
        decision = {"from_ver": "S4.a35", "to_ver": "S5.a38", "decision": "confirmed",
                    "by": "test-editor", "why": "verbatim source check"}
        decisions.write_text(json.dumps(decision) + "\n", encoding="utf-8")
        monkeypatch.setattr(paths, "DB", directory / "pv.sqlite")
        monkeypatch.setattr(stage, "OUTPUT", directory)
        monkeypatch.setattr(stage, "DECISIONS", decisions)
        summary = stage.run()
        assert summary["decisions_replayed"] == 1
        with sqlite3.connect(paths.DB) as db:
            assert db.execute("SELECT status FROM lineage_edge WHERE from_ver='S4.a35' AND to_ver='S5.a38'"
                              ).fetchone() == ("confirmed",)
        report = json.loads((directory / "lineage_report.json").read_text())
        assert report["decisions"] == [decision]
