"""Build two independent, read-only publication trees from the current API."""

import csv
import errno
import gzip
import hashlib
import importlib
import itertools
import json
import logging
import re
import shutil
import sqlite3
import time
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from urllib.parse import quote, urlsplit

import numpy as np
import pymupdf
from fastapi.testclient import TestClient
from PIL import Image

from pv1920 import paths
from pv1920.export.policy import PUBLIC_IDS, gate, sanitize, static_text
from pv1920.export.report import markdown

TEMPLATES = Path(__file__).parent / "templates"
TITLE = "Procès-verbaux du Comité consultatif de juristes, 1920"
DESCRIPTION = (
    "The proceedings, annexes, and Statute of the Advisory Committee of Jurists, 1920. "
    "Edited by Niccolò Ridi."
)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sanitize(value), ensure_ascii=False, separators=(",", ":"), allow_nan=False))


def application():
    """Discover current routers, including independently delivered optional positions."""
    from pv1920.server.app import create_app

    app = create_app()
    known = app.openapi()["paths"]
    module = paths.ROOT / "src/pv1920/server/routes_positions.py"
    if module.is_file() and not any(p.startswith("/api/positions") for p in known):
        app.include_router(importlib.import_module("pv1920.server.routes_positions").router)
        app.openapi_schema = None
    return app


def rows(db, table, column="id", where=""):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return []
    return [str(r[0]) for r in db.execute(f'SELECT DISTINCT "{column}" FROM "{table}" {where} ORDER BY 1')]


def domain(db, name, route):
    if name in ("number", "n"):
        return rows(db, "meeting", "n") + (["front", "index"] if route == "/api/meetings/{number}" else [])
    lookup = {
        "person_id": ("person", "id"),
        "segment_id": ("segment", "id"),
        "seg_id": ("segment", "id"),
        "lineage_id": ("lineage", "id"),
        "version_id": ("provision_version", "id"),
        "text_id": ("provision_text", "id"),
        "document_id": ("document", "id"),
        "concept_id": ("concept", "id"),
    }
    if name in lookup:
        values = rows(db, *lookup[name])
        if name == "segment_id":
            values += rows(db, "segment_alias", "old_id")
        return values
    if name == "node_id":
        return [n["id"] for n in json.loads((paths.BUILD / "index/tree.json").read_text())]
    if name in ("prop_id", "proposition_id"):
        return [
            r[0].removeprefix("proposition:")
            for r in db.execute("SELECT id FROM kg_node WHERE type='proposition' ORDER BY id")
        ]
    raise ValueError(f"No finite parameter domain for {route}: {name}")


def query_key(params):
    return "&".join(
        f"{quote(str(k), safe='')}={quote(str(v).lower() if isinstance(v, bool) else str(v), safe='')}"
        for k, v in sorted(params.items())
    )


def destination(assets, url, params=None):
    relative = url.removeprefix("/api/").strip("/")
    for old, new in PUBLIC_IDS.items():
        relative = relative.replace(old, new)
    if params:
        relative += "/_q/" + query_key(params)
    result = assets / "data" / (relative + ".json")
    if not result.resolve().is_relative_to((assets / "data").resolve()):
        raise ValueError(f"Unsafe API path: {url}")
    return result


def materialize(app, db, assets):
    """Use OpenAPI's flattened route graph (also works with lazy included routers)."""
    decisions = []
    # No lifespan: the application's optional search warm-up would load a query model.
    client = TestClient(app, raise_server_exceptions=False)
    try:
        for path, methods in app.openapi()["paths"].items():
            if "get" not in methods or not path.startswith("/api/"):
                continue
            operation = methods["get"]
            parameters = operation.get("parameters", [])
            query_names = {p["name"] for p in parameters if p["in"] == "query"}
            decision = {"route": path, "decision": "materialised", "files": 0}
            decisions.append(decision)
            if re.search(r"health|review|debug|clusters|audit", path, re.I):
                decision.update(decision="skipped", reason="Not part of the reading edition")
                continue
            if path.startswith("/api/pages/"):
                decision.update(decision="client-side", reason="Facsimile WebP mapping")
                continue
            if path == "/api/search" or path == "/api/thesaurus/search":
                decision.update(decision="client-side", reason="Local text and label search")
                continue
            if path.startswith("/api/search/similar/"):
                decision.update(
                    decision="client-side", reason="Precomputed neighbours, language and scope filtering"
                )
                continue
            if any(p["required"] and p["in"] == "query" and p["name"] not in ("a", "b") for p in parameters):
                decision.update(decision="skipped", reason="Requires unconstrained query input")
                continue
            if path.startswith("/api/positions") and not rows(db, "kg_meta", "key"):
                decision.update(decision="skipped", reason="Positions tables not present at export time")
                continue
            names = re.findall(r"{(\w+)}", path)
            try:
                domains = [domain(db, n, path) for n in names]
            except (ValueError, sqlite3.Error) as exc:
                decision.update(decision="skipped", reason=str(exc))
                continue
            variants = [{}]
            if path.startswith("/api/positions"):
                variants = [{"layer": layer} for layer in ("primary", "votes-only", "+disputed")]
                if path.endswith("/compare"):
                    members = rows(db, "person", where="WHERE role='member'")
                    variants = [
                        v | {"a": a, "b": b} for v in variants for a, b in itertools.permutations(members, 2)
                    ]
                elif path.endswith("/coalitions"):
                    variants = [
                        v | {"scope": scope} for v in variants for scope in rows(db, "kg_scope", "scope")
                    ]
            for combination in itertools.product(*domains):
                url = path
                for name, value in zip(names, combination, strict=True):
                    url = url.replace("{" + name + "}", quote(value, safe=""))
                for variant in variants:
                    # Store the unfiltered concept and filter/aggregate locally; keeps the archive compact.
                    response = client.get(url, params=variant)
                    if response.status_code != 200:
                        decision.setdefault("errors", []).append(
                            {"url": url, "params": variant, "status": response.status_code}
                        )
                        continue
                    write_json(destination(assets, url, variant), response.json())
                    decision["files"] += 1
                    if "/thesaurus/" in path and (path.endswith("/tree") or "/concepts/" in path):
                        full = client.get(url, params={"include_printed": "true"})
                        if full.status_code == 200:
                            write_json(destination(assets, url + "/all"), full.json())
                            decision["files"] += 1
            if decision.get("errors"):
                decision["reason"] = "Some current API responses unavailable; see errors"
            if query_names:
                decision["query"] = (
                    "Finite variants" if path.startswith("/api/positions") else "Client-side filtering"
                )
        return decisions
    finally:
        client.close()


def thesaurus_counts(db, concepts):
    if not rows(db, "posting", "concept"):
        return {}
    children = {c["id"]: [] for c in concepts}
    for c in concepts:
        for parent in c.get("broader", []):
            children[parent].append(c["id"])
    result = {}
    for selection, sources in (
        ("edition", {"rule", "llm"}),
        ("all", {"rule", "llm", "printed"}),
        ("printed", {"printed"}),
    ):
        direct = {c["id"]: set() for c in concepts}
        for cid, sid, source in db.execute("SELECT concept,seg_id,source FROM posting"):
            if source in sources:
                direct[cid].add(sid)

        @cache
        def propagated(cid, direct=direct):
            return frozenset(direct[cid]).union(*(propagated(child) for child in children[cid]))

        result[selection] = {
            cid: {"direct_count": len(ids), "propagated_count": len(propagated(cid))}
            for cid, ids in direct.items()
        }
    return result


def search_documents(db, assets):
    db.row_factory = sqlite3.Row
    records = [
        dict(r)
        for r in db.execute(
            "SELECT s.id,s.meeting,s.doc,s.pdf_from,s.pdf_to,s.page_markers,t.fr_text,t.en_text "
            "FROM segment s JOIN search_text t ON s.id=t.id ORDER BY s.ord"
        )
    ]
    total = 0
    for lang in ("fr", "en"):
        docs = []
        for r in records:
            docs.append(
                {k: r[k] for k in ("id", "meeting", "doc", "pdf_from", "pdf_to")}
                | {
                    "page_markers": json.loads(r["page_markers"]),
                    "lang": lang,
                    f"text_{lang}": r[f"{lang}_text"][:2000],
                }
            )
        write_json(assets / f"data/search/{lang}.json", {"docs": docs})
        # Search documents' text/snippet are transcriptions; warn rather than rewriting their contents.
        total += len(gzip.compress((assets / f"data/search/{lang}.json").read_bytes()))
    if total > 8 * 1024 * 1024:
        raise ValueError(f"Search documents exceed the 8 MiB compressed budget: {total}")
    concepts = [json.loads(r[0]) for r in db.execute("SELECT data FROM concept ORDER BY id")]
    write_json(
        assets / "data/thesaurus/labels.json",
        [
            {
                k: c.get(k)
                for k in ("id", "type", "pref_fr", "pref_en", "alt_fr", "alt_en", "is_facet", "broader")
            }
            for c in concepts
        ],
    )
    write_json(assets / "data/thesaurus/counts.json", thesaurus_counts(db, concepts))
    return {"segments": len(records), "documents_per_language": len(records), "gzip_bytes": total}


def top_neighbours(vectors, index, segment_ids, k=10):
    """Exact max-window cosine, pooling both source and target languages, without any query model."""
    vectors = np.asarray(vectors, dtype=np.float32)
    vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
    eligible = set(segment_ids)
    output = {sid: {"both": [], "fr": [], "en": []} for sid in segment_ids}
    for lang in ("both", "fr", "en"):
        selected = [
            i
            for i, r in enumerate(index)
            if r["seg_id"] in eligible and (lang == "both" or r["lang"] == lang)
        ]
        if not selected:
            continue
        subset = vectors[selected]
        ids = [index[i]["seg_id"] for i in selected]
        unique = list(dict.fromkeys(ids))
        groups = {sid: [] for sid in unique}
        for i, sid in enumerate(ids):
            groups[sid].append(i)
        # All windows of a segment are contiguous in this separately sorted view.
        permutation = [i for sid in unique for i in groups[sid]]
        subset = subset[permutation]
        starts = np.cumsum([0] + [len(groups[sid]) for sid in unique])[:-1]
        for offset in range(0, len(unique), 64):
            batch = unique[offset : offset + 64]
            source = np.concatenate(
                [
                    np.arange(starts[offset + j], starts[offset + j] + len(groups[sid]))
                    for j, sid in enumerate(batch)
                ]
            )
            similarities = subset[source] @ subset.T
            target_max = np.maximum.reduceat(similarities, starts, axis=1)
            cursor = 0
            for sid in batch:
                scores = target_max[cursor : cursor + len(groups[sid])].max(axis=0)
                cursor += len(groups[sid])
                scores[unique.index(sid)] = -np.inf
                # Stable tie-breaking follows corpus order.
                best = sorted(np.argsort(-scores, kind="stable")[:k], key=lambda i: (-float(scores[i]), i))
                output[sid][lang] = [
                    {"seg_id": unique[i], "score": round(float(scores[i]), 2), "match": "related"}
                    for i in best
                    if np.isfinite(scores[i])
                ]
    return output


def neighbours(db, assets):
    folder = paths.BUILD / "embed/BAAI--bge-m3"
    index = json.loads((folder / "index.json").read_text())
    vectors = np.load(folder / "vectors.f16.npy")
    output = top_neighbours(vectors, index, rows(db, "segment"))
    for sid, result in output.items():
        write_json(assets / f"data/similar/{sid}.json", result)
    return {"segments": len(output), "per_language": 10, "languages": ["both", "fr", "en"]}


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def page_images(assets, cache, include_pages):
    manifest = json.loads(cache.read_text()) if cache.is_file() else {}
    counts = {}
    for source, prefix in ((paths.PV_PDF, ""), (paths.D01_PDF, "d01/")):
        signature = sha256(source) + ":1400:60"
        key = source.name
        with pymupdf.open(source) as document:
            counts[key] = len(document) if include_pages else 0
            if include_pages:
                for i, page in enumerate(document):
                    out = assets / f"pages/{prefix}p{i + 1:04d}.webp"
                    if manifest.get(key) == signature and out.is_file():
                        continue
                    out.parent.mkdir(parents=True, exist_ok=True)
                    pix = page.get_pixmap(
                        matrix=pymupdf.Matrix(1400 / page.rect.width, 1400 / page.rect.width),
                        colorspace=pymupdf.csRGB,
                        alpha=False,
                    )
                    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    if image.width != 1400:
                        image = image.resize((1400, round(image.height * 1400 / image.width)))
                    image.save(out, "WEBP", quality=60)
                manifest[key] = signature
        name = "proces-verbaux-1920.pdf" if not prefix else "pcij-series-d-no-1.pdf"
        target = assets / "pdf" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.is_file() or sha256(target) != sha256(source):
            shutil.copyfile(source, target)
    cache.write_text(json.dumps(manifest))
    return counts


def site_files(site, assets_base, positions_available=True):
    for folder in ("js", "css"):
        for source in sorted((paths.WEB / folder).rglob("*")):
            if source.is_file():
                target = site / "static" / source.relative_to(paths.WEB)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(static_text(source.read_text(), source.suffix))
    cfg = {key: assets_base.rstrip("/") + "/" + key for key in ("data", "pages", "pdf")}
    body = static_text((paths.WEB / "index.html").read_text(), ".html")
    body = re.sub(r"<title>.*?</title>", f"<title>{TITLE}</title>", body)
    metadata = (
        f'<meta name="description" content="{DESCRIPTION}">\n'
        f'<meta property="og:title" content="{TITLE}">\n'
        f'<meta property="og:description" content="{DESCRIPTION}">\n'
        '<meta property="og:type" content="website">\n'
        '<meta property="og:url" content="https://niccoloridi.com/proces-verbaux/">\n'
    )
    body = body.replace("</title>", "</title>\n" + metadata)
    body = body.replace('"/static/', '"static/')
    script = (
        "<script>window.PV_STATIC = " + json.dumps(cfg).replace("<", "\\u003c") + ";</script>\n"
        '<script src="static-shim.js"></script>\n  '
    )
    body = body.replace('<script type="module"', script + '<script type="module"', 1)
    # 'About this edition' is an in-app view (#/about); the source nav already links it
    # The shared app may advertise a future route without a delivered view.
    if not positions_available or not (paths.WEB / "js/views/coalitions.js").is_file():
        body = re.sub(r'\s*<a data-view="coal"[^>]*>.*?</a>', "", body)
    (site / "index.html").write_text(body)
    shutil.copyfile(TEMPLATES / "static-shim.js", site / "static-shim.js")
    about = (TEMPLATES / "about.html").read_text()
    about = about.replace("{{BASE}}", assets_base.rstrip("/")).replace("{{TITLE}}", TITLE)
    about = about.replace("{{DATE}}", datetime.now(UTC).date().isoformat()).replace("{{VERSION}}", "0.1.0")
    (site / "about.html").write_text(about)
    cache_bust(site)


def cache_bust(site):
    """Append a content-derived version to every static reference so a new release never mixes a fresh index.html
    with stale cached scripts/styles (GitHub Pages serves them with max-age=14400)."""
    import hashlib

    digest = hashlib.sha256()
    for f in sorted((site / "static").rglob("*")) + [site / "static-shim.js"]:
        if f.is_file():
            digest.update(f.read_bytes())
    v = digest.hexdigest()[:10]
    mod = re.compile(r"""((?:from|import)\s*\(?\s*['"])(\.{1,2}/[^'"?]+\.js)(['"])""")
    for f in (site / "static").rglob("*.js"):
        f.write_text(mod.sub(lambda m: f"{m.group(1)}{m.group(2)}?v={v}{m.group(3)}", f.read_text()))
    index = site / "index.html"
    html = re.sub(r'((?:src|href)="(?:static/[^"?]+|static-shim\.js))"', lambda m: f'{m.group(1)}?v={v}"',
                  index.read_text())
    index.write_text(html)
    return v


def downloads(db, assets):
    for name, table in (("meetings", "meeting"), ("documents", "document")):
        cursor = db.execute(f"SELECT * FROM {table}")
        columns = [d[0] for d in cursor.description if d[0] != "data"]
        with (assets / f"data/{name}.csv").open("w", newline="") as target:
            writer = csv.writer(target)
            writer.writerow(columns)
            for r in cursor:
                writer.writerow([r[c] for c in columns])
    write_json(
        assets / "data/thesaurus.json", [json.loads(r[0]) for r in db.execute("SELECT data FROM concept")]
    )
    (assets / "README.md").write_text(
        "# Procès-verbaux 1920\n\nProcès-verbaux of the Proceedings of the Committee, "
        "June 16th–July 24th 1920, "
        "with Annexes. The Hague: Van Langenhuysen, 1920. University of Toronto copy, Internet Archive.\n\n"
        "Permanent Court of International Justice, Series D No. 1, Statute and Rules, 1926.\n\n"
        "Edition: Niccolò Ridi. Cite: Procès-verbaux 1920, ed. N. Ridi, p. 335, §s0345.04, "
        "https://niccoloridi.com/proces-verbaux/.\n\nTexts: public domain. Edition data: CC BY 4.0.\n"
    )
    (assets / ".nojekyll").touch()


def tree_size(root):
    sizes = [p.stat().st_size for p in root.rglob("*") if p.is_file()]
    return {"files": len(sizes), "bytes": sum(sizes)}


def clear_generated(directory):
    def remove_finder_file(function, path, error):
        if error.errno == errno.ENOTEMPTY and Path(path).is_dir():
            entries = list(Path(path).iterdir())
            if all(p.name == ".DS_Store" for p in entries):
                for p in entries:
                    p.unlink(missing_ok=True)
                function(path)
                return
        raise error

    shutil.rmtree(directory, onexc=remove_finder_file)


def run(site_out, assets_out, assets_base, include_pages=True):
    """Export current data. The report and SHA cache are siblings, never published."""
    start = time.monotonic()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    site, assets = Path(site_out).resolve(), Path(assets_out).resolve()
    if site == assets or site.is_relative_to(assets) or assets.is_relative_to(site):
        raise ValueError("Site and assets trees must be separate and non-nested")
    parsed = urlsplit(assets_base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("assets_base must be an HTTP(S) base URL without query or fragment")
    # Only replace generated content, and retain the expensive facsimile cache.
    for directory in (site / "static", assets / "data"):
        if directory.exists():
            clear_generated(directory)
    site.mkdir(parents=True, exist_ok=True)
    assets.mkdir(parents=True, exist_ok=True)
    cache = assets.parent / f".{assets.name}-pages-cache.json"
    report_path = site.parent / "export-report.json"
    app = application()
    with sqlite3.connect(f"{paths.DB.resolve().as_uri()}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        print("Materialising API routes", flush=True)
        routes = materialize(app, db, assets)
        print("Building search documents", flush=True)
        search = search_documents(db, assets)
        print("Computing neighbours", flush=True)
        similar = neighbours(db, assets)
        downloads(db, assets)
    print("Rendering facsimiles", flush=True)
    pages = page_images(assets, cache, include_pages)
    site_files(site, assets_base, any(r["route"].startswith("/api/positions") and r["files"] for r in routes))
    for root in (site, assets):
        for finder_file in root.rglob(".DS_Store"):
            finder_file.unlink(missing_ok=True)
    result = {
        "outputs": {"site": str(site), "assets": str(assets), "assets_base": assets_base},
        "site": tree_size(site),
        "assets": tree_size(assets),
        "routes": routes,
        "search": search,
        "similar": similar,
        "pages": pages,
        "gate": gate(site, assets),
        "elapsed_seconds": round(time.monotonic() - start, 2),
    }
    result["site"]["under_2_mb"] = result["site"]["bytes"] < 2_000_000
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    report_path.with_suffix(".md").write_text(markdown(result))
    if not result["gate"]["passed"]:
        raise ValueError(
            f"Publication gate failed ({len(result['gate']['failures'])} findings); see {report_path}"
        )
    if not result["site"]["under_2_mb"]:
        raise ValueError(f"Site exceeds 2 MB; see {report_path}")
    return result
