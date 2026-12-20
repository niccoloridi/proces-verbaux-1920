"""Publication policy, exact neighbours, and a complete two-tree HTTP export."""

import json
import shutil
import sqlite3
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import urlopen

import numpy as np
import pymupdf
import pytest
from fastapi import APIRouter, FastAPI
from PIL import Image

from pv1920.export import policy, stage


def test_sanitizer_preserves_history_and_removes_nested_metadata():
    value = {
        "prov": {"prompt_sha": "secret"},
        "score": 0.9,
        "status": "review",
        "source": "printed",
        "nested": [
            {"source": "llm", "confidence": 0.9, "layer": "primary", "rank": 2},
            {"conf": "inferred", "layer": "disputed"},
            {"layer": "vote"},
        ],
        "scope_note_en": "Automatically assigned; awaiting curation.",
        "fr_text": "Historical provisional wording",
        "status2": "survived",
    }
    assert policy.sanitize(value) == {
        "printed": "Index 1920",
        "nested": [
            {"certain": True, "layer": "recorded"},
            {"certain": False, "layer": "uncertain"},
            {"layer": "vote"},
        ],
        "fr_text": "Historical provisional wording",
        "status2": "survived",
    }
    assert value["status"] == "review"


def test_gate_fails_metadata_and_warns_transcriptions(tmp_path):
    (tmp_path / "entry.json").write_text(
        json.dumps({"fr_text": "provisional", "label_fr": "Terra", "nested": [{"description": "OCR"}]})
    )
    (tmp_path / "bad.js").write_text('const x = "Luna session";')
    result = policy.gate(tmp_path)
    assert not result["passed"]
    assert result["warning_count"] == 2
    assert {r["path"] for r in result["failures"]} == {"$", "$.nested[0].description"}
    (tmp_path / "entry.json").write_text('{"fr_text":"provisional"}')
    (tmp_path / "bad.js").unlink()
    assert policy.gate(tmp_path)["passed"]


def test_copy_policy_keeps_urls_and_removes_rank_dependencies():
    body = "// Terra integration\nconst url = 'https://example.org/';\n" + (
        "const lexical = hit.ranks.fts_fr || hit.ranks.fts_en;\n"
        "const badge = lexical && dense ? 'both' : lexical ? 'lexical' : 'semantic';\n"
        "image.src = `/api/pages/${pdf}.jpg`;\n"
        "const text = 'Interim OCR reading edition · uncorrected text';"
    )
    output = policy.static_text(body, ".js")
    assert "https://example.org/" in output
    assert "Terra" not in output and "OCR" not in output and "hit.ranks" not in output
    assert "window.PVStatic.mapApi" in output


def test_neighbours_pool_windows_and_languages():
    index = [
        {"seg_id": "a", "lang": "fr"},
        {"seg_id": "a", "lang": "en"},
        {"seg_id": "b", "lang": "fr"},
        {"seg_id": "b", "lang": "en"},
        {"seg_id": "c", "lang": "fr"},
        {"seg_id": "d", "lang": "en"},
    ]
    vectors = np.array([[1, 0], [0, 1], [0.99, 0.01], [-1, 0], [0, 1], [0, 1]], dtype=np.float32)
    result = stage.top_neighbours(vectors, index, ["a", "b", "c", "d", "empty"], k=2)
    assert result["a"]["fr"][0]["seg_id"] == "b"
    assert result["a"]["en"][0]["seg_id"] == "d"
    assert result["a"]["both"][0]["seg_id"] == "c"
    assert all(row["seg_id"] != "a" for rows in result["a"].values() for row in rows)
    assert result["empty"] == {"both": [], "fr": [], "en": []}
    assert all(row["score"] == round(row["score"], 2) for rows in result["a"].values() for row in rows)


@pytest.fixture
def tiny_build(tmp_path, monkeypatch):
    from pv1920 import paths

    database = tmp_path / "source.sqlite"
    with sqlite3.connect(database) as db:
        db.executescript("""CREATE TABLE segment(id TEXT,meeting INTEGER,doc TEXT,pdf_from INTEGER,
                           pdf_to INTEGER,page_markers TEXT,ord INTEGER);
                           CREATE TABLE segment_alias(old_id TEXT);
                           CREATE TABLE search_text(id TEXT,fr_text TEXT,en_text TEXT);
                           CREATE TABLE meeting(n INTEGER,title_fr TEXT);
                           CREATE TABLE document(id TEXT,data TEXT);
                           CREATE TABLE concept(id TEXT,data TEXT);
                           INSERT INTO segment VALUES('s0015.01',15,'minutes',1,1,'[]',1);
                           INSERT INTO search_text VALUES('s0015.01','La Cour','The Court');
                           INSERT INTO meeting VALUES(15,'Quinzième séance');
                           INSERT INTO concept VALUES('court','{"id":"court","pref_fr":"Cour"}');""")
    web = tmp_path / "web"
    (web / "js").mkdir(parents=True)
    (web / "css").mkdir()
    (web / "index.html").write_text(
        '<title>Old title</title><link href="/static/css/app.css">'
        '<script type="module" src="/static/js/app.js"></script><nav></nav>'
    )
    (web / "js/app.js").write_text("const text = 'Interim OCR reading edition · uncorrected text';")
    (web / "css/app.css").write_text("body {color: black}")
    build = tmp_path / "build"
    folder = build / "embed/BAAI--bge-m3"
    folder.mkdir(parents=True)
    (folder / "index.json").write_text('[{"seg_id":"s0015.01","lang":"fr"}]')
    np.save(folder / "vectors.f16.npy", np.array([[1, 0]], dtype=np.float16))
    pdf = tmp_path / "source.pdf"
    with pymupdf.open() as document:
        document.new_page(width=280, height=400)
        document.save(pdf)
    for name, value in {"DB": database, "WEB": web, "BUILD": build, "PV_PDF": pdf, "D01_PDF": pdf}.items():
        monkeypatch.setattr(paths, name, value)
    app = FastAPI()
    router = APIRouter(prefix="/api")

    @router.get("/health")
    def health():
        return {"prov": "private"}

    @router.get("/meetings")
    def meetings():
        return [{"id": "15", "n": 15}, {"id": "front"}, {"id": "index"}]

    @router.get("/meetings/{number}")
    def meeting(number: str):
        return {"id": number, "prov": "private", "fr_text": "La Cour"}

    @router.get("/segments/{segment_id}")
    def segment(segment_id: str):
        return {"id": segment_id, "ranks": {"dense": 1}}

    @router.get("/documents")
    def documents(kind: str | None = None):
        return []

    @router.get("/debug")
    def debug():
        raise AssertionError("Never called")

    app.include_router(router)
    monkeypatch.setattr(stage, "application", lambda: app)
    return tmp_path


def test_full_export_http_cache_and_idempotence(tiny_build):
    site, assets = tiny_build / "site", tiny_build / "assets"
    base = "http://127.0.0.1:8930/proces-verbaux-data"
    result = stage.run(site, assets, base)
    assert result["gate"]["passed"] and result["site"]["under_2_mb"]
    assert json.loads((assets / "data/meetings/15.json").read_text()) == {"id": "15", "fr_text": "La Cour"}
    assert (assets / "data/meetings/front.json").is_file()
    assert (assets / "data/meetings/index.json").is_file()
    assert not (assets / "data/health.json").exists()
    assert not (assets / "data/_routes.json").exists()
    assert result["search"]["gzip_bytes"] < 8 * 1024 * 1024
    page = assets / "pages/p0001.webp"
    assert Image.open(page).width == 1400
    assert (assets / "pages/d01/p0001.webp").is_file()
    modified = page.stat().st_mtime_ns
    stale = assets / "data/removed-route.json"
    stale.write_text("{}")
    again = stage.run(site, assets, base)
    assert page.stat().st_mtime_ns == modified
    assert not stale.exists()
    assert again["site"]["bytes"] == result["site"]["bytes"]
    html = (site / "index.html").read_text()
    assert html.index("window.PV_STATIC") < html.index("static-shim.js") < html.index("static/js/app.js")
    assert stage.TITLE in html and "og:description" in html
    for file in (site / "index.html", assets / "data/meetings/15.json", page, assets / "data/search/fr.json"):
        with urlopen(file.as_uri()) as response:
            assert response.read()


def test_local_http_smoke(tiny_build):
    site, assets = tiny_build / "site", tiny_build / "assets"
    stage.run(site, assets, "http://127.0.0.1:8930/proces-verbaux-data")
    page = assets / "pages/p0001.webp"
    mount = tiny_build / "mount"
    mount.mkdir()
    (mount / "proces-verbaux").symlink_to(site, target_is_directory=True)
    (mount / "proces-verbaux-data").symlink_to(assets, target_is_directory=True)

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(mount)))
    except PermissionError:
        # Still read the publication artifacts through urllib in restricted runners.
        for file in (
            site / "index.html",
            assets / "data/meetings/15.json",
            page,
            assets / "data/search/fr.json",
        ):
            with urlopen(file.as_uri()) as response:
                assert response.read()
        pytest.skip("Sandbox prohibits localhost socket binding; urllib file smoke passed")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        prefix = f"http://127.0.0.1:{server.server_port}"
        for path in (
            "/proces-verbaux/index.html",
            "/proces-verbaux-data/data/meetings/15.json",
            "/proces-verbaux-data/pages/p0001.webp",
            "/proces-verbaux-data/data/search/fr.json",
        ):
            with urlopen(prefix + path) as response:
                assert response.status == 200 and response.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_bad_output_paths_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="separate"):
        stage.run(tmp_path, tmp_path / "assets", "https://example.org/data")
    with pytest.raises(ValueError, match="base URL"):
        stage.run(tmp_path / "site", tmp_path / "assets", "https://example.org/data?q=x")


def test_node_mapping_and_client_filters():
    if not shutil.which("node"):
        pytest.skip("Node is not installed")
    shim = stage.TEMPLATES / "static-shim.js"
    script = r"""
const assert = require('node:assert/strict');
require(process.argv[1]);
const {mapApi, filterRows, fold, highlight} = globalThis.PVStatic;
const cfg = {data: 'http://127.0.0.1:8930/proces-verbaux-data/data', pages: 'https://example.org/pages'};
assert.equal(mapApi('/api/meetings/15?unused=x', cfg), cfg.data + '/meetings/15.json');
assert.equal(mapApi('/api/search/similar/s0345.04?lang=en', cfg), cfg.data + '/similar/s0345.04.json');
assert.equal(mapApi('/api/pages/15.jpg', cfg), cfg.pages + '/p0015.webp');
assert.equal(mapApi('/api/pages/d01/3.jpg', cfg), cfg.pages + '/d01/p0003.webp');
assert.equal(mapApi('/api/not-present', cfg), null);
assert.equal(mapApi('/api/search?q=Cour', cfg), null);
assert.equal(fold('ÉTAT'), 'etat');
assert.equal(highlight('<b>État</b>', 'etat'), '&lt;b&gt;<mark>État</mark>&lt;/b&gt;');
const rows = [{meeting: 15, kind: 'proposal', authors: ['ridi'], phase: 'p1'}, {meeting: 2, kind: 'speech'}];
assert.equal(filterRows(rows, new URLSearchParams('m=14-16&kind=proposal&author=ridi&phase=p1')).length, 1);
assert.equal(filterRows(rows, new URLSearchParams('m=1-10&author=ridi')).length, 0);
"""
    subprocess.run(["node", "-e", script, str(shim.resolve())], check=True, text=True)


def test_optional_positions_domains_and_finite_queries(tmp_path):
    from typing import Literal

    app = FastAPI()

    @app.get("/api/positions/meetings/{n}/debate")
    def debate(n: int, layer: Literal["primary", "votes-only", "+disputed"] = "primary"):
        return {"meeting": n, "layer": layer, "issues": []}

    @app.get("/api/positions/propositions/{prop_id}")
    def proposition(prop_id: str, layer: str = "primary"):
        return {"id": prop_id, "layer": layer}

    @app.get("/api/positions/compare")
    def compare(a: str, b: str, layer: str = "primary"):
        return {"a": a, "b": b, "layer": layer}

    @app.get("/api/positions/coalitions")
    def coalitions(scope: str = "all", layer: str = "primary"):
        return {"scope": scope, "layer": layer, "order": ["a", "b"], "clusters": []}

    with sqlite3.connect(":memory:") as db:
        db.executescript("""CREATE TABLE meeting(n INTEGER); INSERT INTO meeting VALUES(15);
                           CREATE TABLE person(id TEXT, role TEXT);
                           INSERT INTO person VALUES('a','member'),('b','member');
                           CREATE TABLE kg_meta(key TEXT); INSERT INTO kg_meta VALUES('audit');
                           CREATE TABLE kg_node(id TEXT,type TEXT);
                           INSERT INTO kg_node VALUES('proposition:p1','proposition');
                           CREATE TABLE kg_scope(scope TEXT);
                           INSERT INTO kg_scope VALUES('all'),('phase.p1');""")
        routes = stage.materialize(app, db, tmp_path)
    assert not any(r.get("errors") for r in routes)
    assert [r["files"] for r in routes] == [3, 3, 6, 6]
    target = stage.destination(tmp_path, "/api/positions/meetings/15/debate", {"layer": "+disputed"})
    assert json.loads(target.read_text()) == {"meeting": 15, "layer": "+disputed", "issues": []}
    assert stage.destination(tmp_path, "/api/positions/propositions/p1", {"layer": "primary"}).is_file()
    script = r"""
require(process.argv[1]);
const mapped = globalThis.PVStatic.mapApi('/api/positions/meetings/15/debate?layer=%2Bdisputed',
  {data: 'https://example.org/data'});
console.log(decodeURIComponent(new URL(mapped).pathname));
"""
    if shutil.which("node"):
        result = subprocess.run(
            ["node", "-e", script, str((stage.TEMPLATES / "static-shim.js").resolve())],
            check=True,
            text=True,
            capture_output=True,
        )
        assert result.stdout.strip().removeprefix("/data/") == str(target.relative_to(tmp_path / "data"))


def test_thesaurus_counts_union_children_without_duplicates():
    concepts = [{"id": "parent", "broader": []}, {"id": "child", "broader": ["parent"]}]
    with sqlite3.connect(":memory:") as db:
        db.executescript("""CREATE TABLE posting(concept TEXT, seg_id TEXT, source TEXT);
                           INSERT INTO posting VALUES('parent','s1','rule'),('child','s1','llm'),
                           ('child','s2','printed'),('parent','s3','printed');""")
        counts = stage.thesaurus_counts(db, concepts)
    assert counts["edition"]["parent"] == {"direct_count": 1, "propagated_count": 1}
    assert counts["all"]["parent"] == {"direct_count": 2, "propagated_count": 3}
    assert counts["printed"]["parent"] == {"direct_count": 1, "propagated_count": 2}
