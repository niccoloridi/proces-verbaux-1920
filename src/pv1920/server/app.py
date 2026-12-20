"""Read-only edition API. All locations come from the canonical paths module."""

import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from threading import Lock

import pymupdf
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from pv1920 import paths
from pv1920.db.load import connect, decode
from pv1920.ingest.markdown import md_to_text


def create_app(db: Path | None = None, page_cache: Path | None = None,
               pdf_path: Path | None = None) -> FastAPI:
    app = FastAPI(title="Procès-verbaux 1920")
    db, page_cache, pdf_path = db or paths.DB, page_cache or paths.PAGES, pdf_path or paths.PV_PDF
    image_lock = Lock()
    app.mount("/static", StaticFiles(directory=paths.WEB), name="static")

    def database():
        try:
            return closing(connect(db))
        except sqlite3.OperationalError as exc:
            raise HTTPException(503, "Database unavailable; run pv build") from exc

    def part_end(md: str, size: int = 48) -> str:
        text = md_to_text(md)
        if len(text) <= size:
            return text
        tail = text[-size:]
        return tail[tail.find(" ") + 1:] if " " in tail else tail

    def annexes(connection, meeting):
        return [dict(r) for r in connection.execute("SELECT * FROM annex WHERE meeting=? ORDER BY pdf,rowid",
                                                   (meeting,))]

    @app.get("/")
    def home():
        return FileResponse(paths.WEB / "index.html")

    @app.get("/api/health")
    def health():
        with database() as connection:
            meta = dict(connection.execute("SELECT key,value FROM meta"))
        return {"status": "ok", "n_segments": int(meta["n_segments"]), "build_utc": meta["build_utc"],
                "version": meta["version"]}

    @app.get("/api/meetings")
    def meetings():
        with database() as connection:
            result = []
            for row in connection.execute("SELECT * FROM meeting ORDER BY n"):
                item = decode(row)
                item["id"] = str(item["n"])
                item["annexes"] = annexes(connection, item["n"])
                item["n_segments"] = connection.execute("SELECT COUNT(*) FROM segment WHERE meeting=?",
                                                         (item["n"],)).fetchone()[0]
                result.append(item)
            for name, start, end in (("front", 2, 10), ("index", 775, None)):
                item = {"id": name, "n": None, "date": None, "public": None, "pdf_start": start,
                        "pdf_end": end or connection.execute("SELECT MAX(pdf) FROM page").fetchone()[0],
                        "title_fr": "Préliminaires" if name == "front" else "Index analytique",
                        "title_en": "Front matter" if name == "front" else "Analytical index", "annexes": [],
                        "n_segments": connection.execute("SELECT COUNT(*) FROM segment WHERE doc=?",
                                                          (name,)).fetchone()[0]}
                result.insert(0, item) if name == "front" else result.append(item)
        return result

    def notes_for(connection, sid):
        return [dict(r) for r in connection.execute(
            "SELECT * FROM note WHERE seg_id=? ORDER BY page_pdf,id", (sid,))]

    @app.get("/api/meetings/{number}")
    def meeting(number: str):
        item = next((m for m in meetings() if m["id"] == number), None)
        if item is None:
            raise HTTPException(404, "Meeting not found")
        with database() as connection:
            condition, value = ("doc", number) if number in ("front", "index") else ("meeting", int(number))
            item["segments"] = [decode(r) for r in connection.execute(
                f"SELECT * FROM segment WHERE {condition}=? ORDER BY ord", (value,))]
            for segment in item["segments"]:
                segment["note_details"] = notes_for(connection, segment["id"])
                # A paragraph rejoined across a page turn: each part but the last carries the closing words
                # of its text, so the reader can mark the exact page boundary inside the paragraph.
                parts = segment.get("parts") or []
                for part in parts[:-1]:
                    part["end"] = {key: part_end(part.get(f"{lang}_md") or "")
                                   for lang, key in (("fr", "fr"), ("en", "en"), ("full", "full_text"))}
            item["pages"] = [dict(r) for r in connection.execute(
                "SELECT * FROM page WHERE pdf BETWEEN ? AND ? ORDER BY pdf",
                (item["pdf_start"], item["pdf_end"]))]
        return item

    @app.get("/api/segments/{segment_id}")
    def segment(segment_id: str):
        with database() as connection:
            row = connection.execute("SELECT * FROM segment WHERE id=?", (segment_id,)).fetchone()
            if row is None:
                row = connection.execute(
                    "SELECT segment.* FROM segment_alias JOIN segment ON segment.id=segment_alias.new_id "
                    "WHERE segment_alias.old_id=?", (segment_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "Segment not found")
            item = decode(row)
            if item["id"] != segment_id:
                item["alias_of"] = segment_id
            item["note_details"] = notes_for(connection, item["id"])
        return item

    @app.get("/api/pages/{pdf}.jpg")
    def page_image(pdf: int):
        if pdf < 1:
            raise HTTPException(404, "Page not found")
        if not pdf_path.is_file():
            raise HTTPException(503, "Source PDF unavailable")
        # Validate even if a cached file exists; never serve an arbitrary cache name.
        with image_lock, pymupdf.open(pdf_path) as document:
            if pdf > len(document):
                raise HTTPException(404, "Page not found")
            destination = page_cache / f"{pdf:04d}.jpg"
            if not destination.exists():
                page_cache.mkdir(parents=True, exist_ok=True)
                pixmap = document[pdf - 1].get_pixmap(dpi=110, colorspace=pymupdf.csGRAY, alpha=False)
                descriptor, temporary = tempfile.mkstemp(dir=page_cache, suffix=".jpg")
                try:
                    with os.fdopen(descriptor, "wb") as output:
                        output.write(pixmap.tobytes("jpeg"))
                    Path(temporary).replace(destination)
                finally:
                    Path(temporary).unlink(missing_ok=True)
        return FileResponse(destination, media_type="image/jpeg")

    from pv1920.server.routes_topics import router as topics_router
    app.include_router(topics_router)
    from pv1920.server.routes_speakers import router as speakers_router
    app.include_router(speakers_router)
    from pv1920.server.routes_provisions import router as provisions_router
    app.include_router(provisions_router)
    from pv1920.server.routes_search import router as search_router
    app.include_router(search_router)
    from pv1920.server.routes_documents import router as documents_router
    app.include_router(documents_router)
    from pv1920.server.routes_thesaurus import router as thesaurus_router
    app.include_router(thesaurus_router)

    @app.on_event("startup")
    def _warm_search():  # load the embedding model and vector matrix in the background so the first query is fast
        import threading

        def warm():
            try:
                from pv1920.search.hybrid import matrix, search
                matrix()
                search("Cour", mode="semantic", k=1)
            except Exception as exc:
                print(f"search warm-up skipped: {exc}")
        threading.Thread(target=warm, daemon=True).start()
    return app


app = create_app()
