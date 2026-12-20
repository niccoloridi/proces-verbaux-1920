"""Exercise the real corpus through the read API, including raster rendering."""

import tempfile
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from pv1920 import paths
from pv1920.db.load import load_db
from pv1920.ingest.segments import build_segments
from pv1920.server.app import create_app


@pytest.fixture(scope="module")
def server():
    paths.BUILD.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=paths.BUILD, prefix="server-tests-") as directory:
        root = Path(directory)
        build_segments(output_dir=root / "segments")
        load_db(segment_dir=root / "segments", db=root / "pv.sqlite")
        with TestClient(create_app(db=root / "pv.sqlite", page_cache=root / "pages")) as client:
            yield client, root


def test_health_meetings_and_pseudo_meetings(server):
    client, _ = server
    health = client.get("/api/health")
    assert health.status_code == 200 and health.json()["status"] == "ok"
    assert health.json()["n_segments"] > 6000
    meetings = client.get("/api/meetings").json()
    assert len(meetings) == 37
    assert [item["n"] for item in meetings[1:-1]] == list(range(1, 36))
    assert meetings[0]["id"] == "front" and meetings[-1]["id"] == "index"
    assert all(item["n_segments"] > 0 for item in meetings)
    for name in ("front", "index"):
        response = client.get(f"/api/meetings/{name}")
        assert response.status_code == 200
        assert all(s["doc"] == name for s in response.json()["segments"])


def test_meeting_segment_annexes_notes_and_pages(server):
    client, _ = server
    response = client.get("/api/meetings/15")
    assert response.status_code == 200
    meeting = response.json()
    assert any("PHILLIMORE" in s["fr_text"] for s in meeting["segments"])
    assert meeting["date"] == "1920-07-03" and meeting["public"] is False
    assert [s["ord"] for s in meeting["segments"]] == sorted(s["ord"] for s in meeting["segments"])
    segment = meeting["segments"][0]
    assert client.get(f"/api/segments/{segment['id']}").json() == segment
    assert any(s["note_details"] for s in meeting["segments"])
    for annex in meeting["annexes"]:
        assert client.get(f"/api/segments/{annex['seg_id']}").json()["annex_id"] == annex["id"]
    assert any(p["pdf"] == 345 and p["printed"] == 335 for p in meeting["pages"])
    assert client.get("/api/meetings/99").status_code == 404
    assert client.get("/api/meetings/nonsense").status_code == 404
    assert client.get("/api/segments/missing").status_code == 404


def test_jpeg_page_and_cache(server):
    client, root = server
    image = client.get("/api/pages/345.jpg")
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
    assert image.content[:2] == b"\xff\xd8" and image.content[-2:] == b"\xff\xd9"
    pixmap = pymupdf.Pixmap(image.content)
    assert pixmap.n == 1  # Greyscale, without alpha.
    with pymupdf.open(paths.PV_PDF) as document:
        rect = document[344].rect
    assert abs(pixmap.width - rect.width * 110 / 72) <= 1
    assert abs(pixmap.height - rect.height * 110 / 72) <= 1
    cached = root / "pages/0345.jpg"
    modified = cached.stat().st_mtime_ns
    assert client.get("/api/pages/345.jpg").content == image.content
    assert cached.stat().st_mtime_ns == modified
    assert client.get("/api/pages/0.jpg").status_code == 404
    assert client.get("/api/pages/9999.jpg").status_code == 404


def test_web_modules_and_missing_database(server):
    client, root = server
    home = client.get("/")
    assert home.status_code == 200 and "Procès-verbaux" in home.text
    for asset in ("css/app.css", "js/app.js", "js/state.js", "js/api.js", "js/views/chrono.js"):
        assert client.get(f"/static/{asset}").status_code == 200
    assert client.get("/static/../db/schema.sql").status_code == 404
    with TestClient(create_app(db=root / "missing.sqlite")) as absent:
        assert absent.get("/api/health").status_code == 503
