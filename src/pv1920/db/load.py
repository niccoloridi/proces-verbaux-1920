"""Build and validate a replaceable SQLite snapshot."""

import hashlib
import json
import re
import sqlite3
import tempfile
import warnings
from collections import Counter
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path

from pv1920 import paths
from pv1920.ingest.markdown import md_to_html, md_to_text
from pv1920.ingest.meetings import build_meetings
from pv1920.ingest.segments import eligible_pages, text_sha

JSON_COLUMNS = {"bbox_fr", "bbox_en", "bbox_full", "notes", "merged_ids", "page_markers", "parts"}
MANIFEST = paths.ROOT / "data/curated/segment_manifest.tsv"


def decode(row: sqlite3.Row) -> dict:
    result = dict(row)
    for key in JSON_COLUMNS & result.keys():
        result[key] = json.loads(result[key])
    if "public" in result:
        result["public"] = bool(result["public"])
    return result


def connect(db: Path | None = None) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{(db or paths.DB).resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _insert(connection: sqlite3.Connection, table: str, record: dict):
    columns = ",".join(record)
    values = [json.dumps(value, ensure_ascii=False) if key in JSON_COLUMNS else value
              for key, value in record.items()]
    connection.execute(f"INSERT INTO {table} ({columns}) VALUES ({','.join('?' for _ in values)})", values)


def load_db(input_path: Path | None = None, segment_dir: Path | None = None, db: Path | None = None):
    input_path, segment_dir, db = input_path or paths.INTERIM, segment_dir or paths.SEGMENTS, db or paths.DB
    data = json.loads(input_path.read_text())
    segments = [json.loads(line) for line in (segment_dir / "segments.jsonl").read_text().splitlines()]
    provenance = json.loads((segment_dir / "prov.json").read_text())
    if provenance["input_sha256"] != hashlib.sha256(input_path.read_bytes()).hexdigest():
        raise ValueError("Interim changed: rebuild from segments")
    meetings, annexes = build_meetings(data, segments)
    owners = {nid: s["id"] for s in segments for nid in s["notes"]}
    db.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
            dir=db.parent, prefix=f".{db.name}.", suffix=".tmp", delete=False) as snapshot:
        temporary = Path(snapshot.name)
    try:
        with closing(sqlite3.connect(temporary)) as connection, connection:
            connection.executescript(paths.SCHEMA.read_text())
            for key in ("build_utc", "version"):
                _insert(connection, "meta", {"key": key, "value": provenance[key]})
            _insert(connection, "meta", {"key": "n_segments", "value": str(len(segments))})
            for meeting in meetings:
                _insert(connection, "meeting", meeting)
            for page in data["pages"]:
                _insert(connection, "page", {
                    key: page.get(key) for key in ("pdf", "printed", "folio", "layout", "meeting")})
            for segment in segments:
                _insert(connection, "segment", segment)
            for annex in annexes:
                _insert(connection, "annex", annex)
            for segment in segments:
                for old_id in segment["merged_ids"]:
                    _insert(connection, "segment_alias", {"old_id": old_id, "new_id": segment["id"],
                            "reason": "merged", "since_version": provenance["version"]})
            for page in data["pages"]:
                for note in page["notes"]:
                    _insert(connection, "note", {"id": note["id"], "page_pdf": page["pdf"],
                                                "seg_id": owners[note["id"]], "col": note["col"],
                                                "n": note["n"], "html": md_to_html(note["md"]),
                                                "text": md_to_text(note["md"])})
        temporary.replace(db)
    finally:
        temporary.unlink(missing_ok=True)


def check_manifest(connection: sqlite3.Connection, manifest: Path) -> list[str]:
    errors = []
    if not manifest.exists():
        return errors
    current = dict(connection.execute("SELECT id,text_sha FROM segment"))
    aliases = dict(connection.execute("SELECT old_id,new_id FROM segment_alias"))
    lines = manifest.read_text().splitlines()
    if not lines or lines[0] != "id\ttext_sha":
        return ["Invalid segment manifest header"]
    for line in lines[1:]:
        sid, sha = line.split("\t")
        if sid not in current:
            if aliases.get(sid) not in current:
                errors.append(f"Frozen segment disappeared without an alias: {sid}")
        elif sha != current[sid]:
            warnings.warn(f"Frozen segment text_sha changed: {sid}", UserWarning, stacklevel=2)
    return errors


def freeze_manifest(db: Path | None = None, manifest: Path | None = None):
    """Explicitly freeze surviving IDs, preserving the previous contract on re-freeze."""
    manifest = manifest if manifest is not None else MANIFEST
    with closing(connect(db)) as connection:
        errors = check_manifest(connection, manifest)
        if errors:
            raise ValueError("\n".join(errors))
        rows = connection.execute("SELECT id,text_sha FROM segment ORDER BY ord").fetchall()
    # A re-freeze must retain old public IDs which now resolve through aliases.
    frozen = {}
    if manifest.exists():
        frozen = dict(line.split("\t") for line in manifest.read_text().splitlines()[1:])
    frozen.update(rows)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=manifest.parent, prefix=f".{manifest.name}.",
                                     mode="w", encoding="utf-8", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write("id\ttext_sha\n" + "".join(f"{sid}\t{sha}\n" for sid, sha in frozen.items()))
            output.close()
            temporary.replace(manifest)
        finally:
            temporary.unlink(missing_ok=True)


class HTMLAudit(HTMLParser):
    """Enforce the renderer's small tag/attribute allowlist."""

    def __init__(self):
        super().__init__()
        self.errors = []
        self.references = []

    def handle_starttag(self, tag, attrs):
        if tag not in {"p", "br", "strong", "em", "sup", "a", "table", "tr", "td", "th"}:
            self.errors.append(f"Unexpected HTML tag: {tag}")
        if tag == "a":
            attributes = dict(attrs)
            if (attributes.get("class") != "nref" or not attributes.get("href", "").startswith("#")
                    or set(attributes) != {"class", "id", "href"}):
                self.errors.append("Invalid note link")
            self.references.append(attributes.get("href", "")[1:])
        elif attrs:
            self.errors.append(f"Unexpected attributes on {tag}")


def validate(db: Path | None = None, input_path: Path | None = None,
             segment_dir: Path | None = None, manifest: Path | None = None) -> list[str]:
    errors = []
    data = json.loads((input_path or paths.INTERIM).read_text())
    expected = Counter(f"s{p['pdf']:04d}.{i:02d}" for p in eligible_pages(data)
                       for i, _ in enumerate(p["rows"], 1))
    with closing(connect(db)) as connection:
        errors.extend(check_manifest(connection, manifest if manifest is not None else MANIFEST))
        segments = [decode(row) for row in connection.execute("SELECT * FROM segment ORDER BY ord")]
        actual = Counter(sid for s in segments for sid in [s["id"], *s["merged_ids"]])
        if expected != actual:
            errors.append("Source rows must occur in exactly one segment")
        if [row[0] for row in connection.execute("SELECT n FROM meeting ORDER BY n")] != list(range(1, 36)):
            errors.append("Expected meetings 1–35")
        if not {"front", "index", "minutes", "annex"} <= {s["doc"] for s in segments}:
            errors.append("Missing document groups")
        notes = {row[0]: row[1] for row in connection.execute("SELECT id,seg_id FROM note")}
        refs = Counter(nid for s in segments for nid in s["notes"])
        if len(notes) != 21 or refs != Counter(dict.fromkeys(notes, 1)):
            errors.append("Expected 21 notes, each referenced by exactly one segment")
        for note in connection.execute("SELECT id,html FROM note"):
            audit = HTMLAudit()
            audit.feed(note["html"])
            if audit.errors or re.search(r"\*\*|\$\^|\\\*|(?m:^\s*#)", note["html"]):
                errors.append(f"Invalid note HTML: {note['id']}")
        for segment in segments:
            if segment["text_sha"] != text_sha(segment):
                errors.append(f"Incorrect text_sha: {segment['id']}")
            if any(not re.fullmatch(r"s\d{4}\.(?:0[1-9]|[1-9]\d)", sid)
                   for sid in [segment["id"], *segment["merged_ids"]]):
                errors.append(f"Source row exceeds frozen ID range: {segment['id']}")
            audit = HTMLAudit()
            for lang in ("fr", "en", "full"):
                value = segment[f"{lang}_html"]
                audit.feed(value)
                if re.search(r"\*\*|\$\^|\\\*|(?m:^\s*#)", value):
                    errors.append(f"Markdown remains in {segment['id']}")
            if audit.errors or Counter(audit.references) != Counter(segment["notes"]):
                errors.append(f"Invalid HTML/references in {segment['id']}: {audit.errors}")
            for nid in segment["notes"]:
                if notes.get(nid) != segment["id"]:
                    errors.append(f"Wrong owner for note {nid}")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            errors.append("Unresolved database references")
        expected_aliases = {(sid, s["id"]) for s in segments for sid in s["merged_ids"]}
        aliases = {tuple(r) for r in connection.execute("SELECT old_id,new_id FROM segment_alias")}
        if not expected_aliases <= aliases:
            errors.append("Missing merged segment aliases")
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            errors.append("Database integrity check failed")
        registry = {(a["id"], a["seg_id"]) for a in build_meetings(data, segments)[1]}
        if registry != {tuple(r) for r in connection.execute("SELECT id,seg_id FROM annex")}:
            errors.append("Annex registry differs from source")
        if connection.execute("SELECT id FROM segment WHERE annex_id IS NOT NULL "
                              "AND annex_id NOT IN (SELECT id FROM annex)").fetchone():
            errors.append("Segment references an unknown annex")
        n_segments = connection.execute("SELECT value FROM meta WHERE key='n_segments'").fetchone()[0]
        if int(n_segments) != len(segments):
            errors.append("Incorrect segment metadata")
    provenance = json.loads(((segment_dir or paths.SEGMENTS) / "prov.json").read_text())
    if provenance["input_sha256"] != hashlib.sha256((input_path or paths.INTERIM).read_bytes()).hexdigest():
        errors.append("Input hash differs from provenance")
    if len(segments) + len(provenance["merges"]) != sum(expected.values()):
        errors.append("Row/merge counts disagree")
    return errors
