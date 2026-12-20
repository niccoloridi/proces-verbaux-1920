"""Search: corpus acceptance plus isolated ranking, cache, safety and API regressions."""

import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pv1920 import paths
from pv1920.embed import bakeoff
from pv1920.embed.build import language, windows
from pv1920.embed.engine import BUILD, CachedEngine, GeminiEmbed, LocalST, MistralEmbed
from pv1920.search import fts, hybrid
from pv1920.server.routes_search import router


@pytest.fixture(scope="module", autouse=True)
def indexed():
    # Build only the search tables; the base corpus comes from the segment build.
    summary = fts.run()
    assert summary["segments"] > 6000


def test_fts_acceptance():
    for q, lang in [("principes généraux", "fr"), ("general principles", "en")]:
        results = hybrid.search(q, "exact", lang=lang)
        assert any(r["seg_id"].startswith("s0345.") for r in results)
        assert any("<mark>" in r[f"snippet_{lang}"] for r in results)
    assert [r["seg_id"] for r in hybrid.search("competence obligatoire", "exact", lang="fr")] == [
        r["seg_id"] for r in hybrid.search("compétence obligatoire", "exact", lang="fr")
    ]


def test_stage_idempotent_and_content_linked():
    first = fts.run()
    second = fts.run()
    assert first["counts"] == second["counts"]
    with sqlite3.connect(paths.DB) as db:
        assert db.execute("SELECT COUNT(*) FROM search_text").fetchone()[0] == first["segments"]
        assert (
            db.execute(
                "SELECT COUNT(*) FROM search_text t LEFT JOIN segment s ON s.id=t.id WHERE s.id IS NULL"
            ).fetchone()[0]
            == 0
        )
        for lang in ("fr", "en"):
            db.execute(f"INSERT INTO seg_fts_{lang}(seg_fts_{lang},rank) VALUES('integrity-check',1)")


def test_full_rows_language_and_windows():
    assert language("The Court shall decide the case in the absence of a party") == "en"
    assert language("La Cour doit statuer sur la question dans le cas de la partie") == "fr"
    text = " ".join(f"w{i}" for i in range(751))
    chunks = windows(text)
    assert all(len(c.split()) <= 300 for c in chunks)
    assert chunks[0].split()[-50:] == chunks[1].split()[:50]
    assert chunks[-1].split()[-1] == "w750"
    assert len(windows("word " * 350)) == 1
    with sqlite3.connect(paths.DB) as db:
        rows = db.execute(
            "SELECT s.full_text,t.fr_text,t.en_text FROM segment s "
            "JOIN search_text t ON t.id=s.id WHERE s.row_type='full'"
        ).fetchall()
    assert rows
    assert all(full in (fr, en) for full, fr, en in rows if full)


def test_phrase_disables_dense_even_in_semantic_mode(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("dense path must not be used")

    monkeypatch.setattr(hybrid, "_dense", fail)
    exact = hybrid.search('"principes généraux"', "exact")
    semantic = hybrid.search('"principes généraux"', "semantic")
    assert exact and exact == semantic
    assert all(r["ranks"]["dense"] is None for r in exact)


def test_filters_and_literal_fts_input():
    for mode in ("exact",):
        results = hybrid.search("Court", mode, filters={"m": "11-15", "doc": "minutes"}, k=20)
        assert results and all(11 <= r["meeting"] <= 15 and r["doc"] == "minutes" for r in results)
    for query in ["OR NOT near:*", '"', "(((", "<script>alert(1)</script>", 'a"b']:
        assert isinstance(hybrid.search(query, "exact"), list)
    with pytest.raises(ValueError):
        hybrid.search("court", "exact", filters={"m": "15-11"})
    with pytest.raises(ValueError):
        hybrid.search("court", k=0)
    assert hybrid.search("   ") == []
    assert (
        hybrid._snippet("<script>\x01hello\x02</script>") == "&lt;script&gt;<mark>hello</mark>&lt;/script&gt;"
    )


class FakeEngine(CachedEngine):
    def __init__(self, folder):
        super().__init__("test-model", folder)
        self.calls = []

    def _encode(self, texts, kind):
        self.calls.append((texts, kind))
        return np.asarray([[len(t), 1] for t in texts])


def test_cache_is_persistent_and_separates_query_kind(tmp_path):
    engine = FakeEngine(tmp_path)
    first = engine.embed(["bonjour", "hello", "bonjour"], "doc")
    assert first.dtype == np.float32 and np.allclose(np.linalg.norm(first, axis=1), 1)
    assert len(engine.calls) == 1 and len(engine.calls[0][0]) == 2
    second = FakeEngine(tmp_path)
    assert np.array_equal(first, second.embed(["bonjour", "hello", "bonjour"], "doc"))
    assert second.calls == []
    second.embed(["bonjour"], "query")
    assert second.calls == [(["bonjour"], "query")]


def test_api_engines_batch_and_task_types(tmp_path, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    mistral, gemini = MistralEmbed(tmp_path), GeminiEmbed(tmp_path)
    requests = []

    def post(url, body, headers):
        requests.append(body)
        if "input" in body:
            return {
                "data": [{"index": i, "embedding": [1, i + 1]} for i in reversed(range(len(body["input"])))]
            }
        return {"embeddings": [{"values": [1, 2]} for _ in body["requests"]]}

    monkeypatch.setattr(mistral, "_post", post)
    monkeypatch.setattr(gemini, "_post", post)
    assert mistral.embed([f"text {i}" for i in range(65)]).shape == (65, 2)
    assert [len(r["input"]) for r in requests] == [64, 1]
    gemini.embed(["document"], "doc")
    gemini.embed(["question"], "query")
    assert requests[-2]["requests"][0]["taskType"] == "RETRIEVAL_DOCUMENT"
    assert requests[-1]["requests"][0]["taskType"] == "RETRIEVAL_QUERY"


def test_model_ready_path():
    engine = LocalST()
    lines = (BUILD / "MODEL_READY").read_text().splitlines()
    assert engine.model_id == lines[0] and engine.local_path == lines[1]
    if not Path(engine.local_path).is_dir():
        pytest.skip("bge-m3 not in the local Hugging Face cache (needed only to embed new queries)")


def test_local_mps_encoding_falls_back_to_cpu(tmp_path):
    class Model:
        def __init__(self):
            self.moves = []
            self.calls = 0

        def encode(self, texts, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("MPS operator unsupported")
            return np.array([[3, 4]], dtype=np.float32)

        def to(self, device):
            self.moves.append(device)

    engine = LocalST(cache_dir=tmp_path)
    engine.model, engine.device = Model(), "mps"
    result = engine.embed(["test"])
    assert engine.device == "cpu" and engine.model.moves == ["cpu"]
    assert np.allclose(result, [[0.6, 0.8]])


def test_api_retry_failure_does_not_expose_key(monkeypatch, tmp_path):
    import httpx

    from pv1920.embed import engine as engines

    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise httpx.ConnectError("https://example.invalid?key=secret-key")

    monkeypatch.setattr(httpx, "post", fail)
    monkeypatch.setattr(engines.time, "sleep", lambda delay: None)
    with pytest.raises(RuntimeError, match="no network") as exc:
        MistralEmbed(tmp_path)._post("https://example.invalid", {}, {})
    assert len(calls) == 3 and "secret-key" not in str(exc.value)


def test_matrix_loaded_once_and_invalidated_after_rebuild(monkeypatch, tmp_path):
    folder = tmp_path / "test-model"
    folder.mkdir()
    np.save(folder / "vectors.f16.npy", np.array([[1, 0]], dtype=np.float16))
    (folder / "index.json").write_text('[{"seg_id":"one","lang":"fr","window":0}]')
    monkeypatch.setattr(hybrid, "BUILD", tmp_path)
    original = np.load
    calls = []

    def load(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(hybrid.np, "load", load)
    hybrid.clear_cache()
    first, _ = hybrid.matrix("test-model")
    assert hybrid.matrix("test-model")[0] is first and len(calls) == 1
    np.save(folder / "vectors.f16.npy", np.array([[0, 1], [1, 0]], dtype=np.float16))
    (folder / "index.json").write_text(
        json.dumps(
            [{"seg_id": "one", "lang": "fr", "window": 0}, {"seg_id": "two", "lang": "en", "window": 0}]
        )
    )
    assert hybrid.matrix("test-model")[0].shape == (2, 2) and len(calls) == 2
    hybrid.clear_cache()


def test_dense_window_pooling_before_candidate_limit(tmp_path, monkeypatch):
    # A segment with >200 high-scoring windows must not hide all other segments.
    vectors = np.array([[1, 0]] * 201 + [[0.9, 0.1], [0.8, 0.2]], dtype=np.float32)
    index = [{"seg_id": "long", "lang": "fr", "window": i} for i in range(201)]
    index.extend(
        [{"seg_id": "next", "lang": "en", "window": 0}, {"seg_id": "last", "lang": "fr", "window": 0}]
    )
    monkeypatch.setattr(hybrid, "matrix", lambda model: (vectors, index))
    eligible = {sid: {"ord": i} for i, sid in enumerate(["long", "next", "last"])}
    assert hybrid._dense("", "both", eligible, query_vector=np.array([1, 0])) == ["long", "next", "last"]
    assert hybrid._dense("", "en", eligible, query_vector=np.array([1, 0])) == ["next"]


def test_rrf_best_ranks_and_safe_snippets():
    row = {
        "ord": 1,
        "meeting": 1,
        "doc": "minutes",
        "annex_id": None,
        "pdf_from": 1,
        "pdf_to": 1,
        "page_markers": '[{"pdf":1}]',
        "fr_text": "<b>text</b>",
        "en_text": "text",
    }
    results = hybrid._results(
        {"a": row, "b": {**row, "ord": 2}}, {"a": {"fts_fr": 10, "dense": 10}, "b": {"dense": 1}}, {}, 10
    )
    assert [r["seg_id"] for r in results] == ["a", "b"]
    assert results[0]["score"] == pytest.approx(2 / 70)
    assert results[0]["snippet_fr"] == "&lt;b&gt;text&lt;/b&gt;"


def test_router_and_validation(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        results = client.get("/api/search", params={"q": "general principles", "mode": "exact", "k": 10})
        assert results.status_code == 200 and results.json()
        for params in [{"mode": "bad"}, {"lang": "bad"}, {"k": 201}, {"m": "broken", "q": "court"}]:
            assert client.get("/api/search", params=params).status_code == 422
        assert client.get("/api/search/similar/nonexistent").status_code == 404


def test_gold_pdf_page_metrics(monkeypatch, tmp_path):
    gold = tmp_path / "gold.yaml"
    tree = tmp_path / "tree.json"
    gold.write_text("queries:\n  - {q: test, node: node, lang: en}\n")
    tree.write_text(json.dumps([{"id": "node", "pages": [345, 346, 347]}]))
    monkeypatch.setattr(bakeoff, "GOLD", gold)
    monkeypatch.setattr(bakeoff, "TREE", tree)
    monkeypatch.setattr(
        bakeoff,
        "search",
        lambda *a, **kw: [
            {"seg_id": "a", "pdf_from": 345, "pdf_to": 346, "page_markers": [{"pdf": 345}, {"pdf": 346}]},
            {"seg_id": "b", "pdf_from": 345, "pdf_to": 345, "page_markers": [{"pdf": 345}]},
        ],
    )
    result = bakeoff.gold()
    for metrics in result["modes"].values():
        assert metrics["hit_at_10"] == 1
        assert metrics["page_recall_at_10"] == 2 / 3


def test_semantic_acceptance_and_similar():
    if not (BUILD / "BAAI--bge-m3/vectors.f16.npy").exists():
        pytest.skip("Run embed stage before corpus semantic acceptance")
    optional = hybrid.search("optional clause compulsory jurisdiction", "semantic", k=20)
    assert any(
        (r["meeting"] in (11, 14) or r["annex_id"] in ("S1", "S2", "S3", "S4"))
        and ("obligatoire" in r["snippet_fr"].lower() or "compulsory" in r["snippet_en"].lower())
        for r in optional
    )
    sources = hybrid.search("sources du droit international", "semantic", k=20)
    assert any(r["meeting"] == 15 for r in sources)
    similar = hybrid.more_like_this(optional[0]["seg_id"], k=10)
    assert similar and len(similar) <= 10
    assert all(r["seg_id"] != optional[0]["seg_id"] and r["ranks"]["dense"] for r in similar)


def test_bakeoff_report():
    file = BUILD / "bakeoff.json"
    if not file.exists():
        pytest.skip("Run bakeoff after embed stage")
    report = json.loads(file.read_text())
    local = report["engines"]["BAAI/bge-m3"]
    assert local["translation"]["pairs"] > 5000
    assert 0 <= local["translation"]["top1_accuracy"] <= 1
    assert set(local["gold"]["modes"]) == {"exact", "semantic", "hybrid"}
    assert all(m["queries"] == 40 for m in local["gold"]["modes"].values())
    assert (BUILD / "bakeoff.md").exists()
