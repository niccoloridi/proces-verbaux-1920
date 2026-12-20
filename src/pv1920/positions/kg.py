"""Typed evidence graph and research exports; deliberately no network UI."""

import json
import re
from collections import Counter, defaultdict

import networkx as nx

from .events import article_refs, unpack


def matching_versions(prop, versions, texts):
    """Resolve in the attested draft window, preferring a full chapter-qualified ID.

    Window boundaries come from provision_text metadata, not an invented article
    concordance. A missing date leaves an explicit reference usable. Bare article
    numbers are deliberately unresolved.
    """
    reference = prop.get("article_ref") or ""
    text = reference if isinstance(reference, str) else json.dumps(reference)
    explicit = [v for v in versions if re.search(r"(?<![\w.])" + re.escape(v["id"]) + r"(?![\w.])", text)]
    refs = article_refs(reference)
    candidates = explicit or [v for v in versions if (v.get("stage"), str(v.get("num"))) in refs]
    metadata = {r["id"]: unpack(r.get("data"), {}) for r in texts}
    stage_starts = defaultdict(list)
    for row in texts:
        meeting = metadata[row["id"]].get("meeting")
        if meeting is not None:
            stage_starts[row["stage"]].append(meeting)
    matched = []
    for version in candidates:
        start = metadata.get(version.get("text_id"), {}).get("meeting")
        later = [
            min(values)
            for stage, values in stage_starts.items()
            if stage > version.get("stage", "") and stage.startswith("S")
        ]
        end = min(later) if later else None
        if start is not None and prop.get("last_meeting") is not None and start > prop["last_meeting"]:
            continue
        if end is not None and prop.get("first_meeting") is not None and end < prop["first_meeting"]:
            continue
        matched.append(version)
    return matched


def read_table(connection, name):
    if not connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone():
        return []
    # Names are internal constants, never request parameters.
    return [dict(row) for row in connection.execute(f'SELECT * FROM "{name}"')]


def build_graph(tables, propositions, events, tallies, issues):
    nodes, edges = {}, []

    def node(kind, identifier, row=None):
        identifier = f"{kind}:{identifier}"
        row = row or {}
        if identifier not in nodes or row:
            nodes[identifier] = {
                "id": identifier,
                "type": kind,
                "label_fr": row.get("label_fr")
                or row.get("pref_fr")
                or row.get("text_fr")
                or row.get("title_fr")
                or row.get("name")
                or identifier,
                "label_en": row.get("label_en")
                or row.get("pref_en")
                or row.get("text_en")
                or row.get("title_en")
                or row.get("name")
                or identifier,
                "attrs": row,
            }
        return identifier

    def edge(src_type, src, rel, dst_type, dst, attrs=None, layer="primary", seg=None, quote=None):
        if src is None or dst is None:
            return
        edges.append(
            {
                "src": node(src_type, src),
                "rel": rel,
                "dst": node(dst_type, dst),
                "attrs": attrs or {},
                "layer": layer,
                "evidence_seg": seg,
                "quote": quote or "",
            }
        )

    for kind, table in (
        ("person", "person"),
        ("meeting", "meeting"),
        ("segment", "segment"),
        ("concept", "concept"),
        ("lineage", "lineage"),
        ("version", "provision_version"),
        ("document", "document"),
    ):
        for row in tables.get(table, []):
            node(kind, row.get("id", row.get("n")), row)
    for issue in issues:
        node("issue", issue["id"], issue)
    segs = {s["id"]: s for s in tables.get("segment", [])}
    versions = {v["id"]: v for v in tables.get("provision_version", [])}
    lineages = defaultdict(list)
    for member in tables.get("lineage_member", []):
        lineages[member["version_id"]].append(member["lineage_id"])
    postings = defaultdict(list)
    for posting in tables.get("posting", []):
        if posting.get("source") in {"rule", "llm"}:
            postings[posting["seg_id"]].append(posting)
            edge(
                "segment",
                posting["seg_id"],
                "about",
                "concept",
                posting["concept"],
                posting,
                seg=posting["seg_id"],
            )
    event_props = defaultdict(list)
    for event in events:
        event_props[event["prop_id"]].append(event)
        rel = {
            "support": "supports",
            "oppose": "opposes",
            "conditional": "conditional",
            "abstain": "abstains",
        }.get(event.get("stance"))
        if rel:
            edge(
                "person",
                event["person_id"],
                rel,
                "proposition",
                event["prop_id"],
                event,
                event["layer"],
                event["seg_id"],
                event.get("quote"),
            )
    for prop in propositions:
        pid = prop["id"]
        node("proposition", pid, prop)
        edge("proposition", pid, "concerns", "issue", prop.get("issue_id"), {"source": "registry"})
        edge("proposition", pid, "refines", "proposition", prop.get("parent"), {"source": "registry"})
        for rival in unpack(prop.get("rivals")):
            edge("proposition", pid, "rival_of", "proposition", rival, {"source": "registry"})
        # Stage-qualified article references prevent cross-draft number collisions.
        matched = matching_versions(prop, list(versions.values()), tables.get("provision_text", []))
        for version in matched:
            for lineage in sorted(set(lineages[version["id"]])):
                edge(
                    "proposition",
                    pid,
                    "concerns",
                    "lineage",
                    lineage,
                    {
                        "article_ref": prop.get("article_ref"),
                        "version_id": version["id"],
                        "stage": version.get("stage"),
                        "num": version.get("num"),
                    },
                )
        addressed = unpack(prop.get("addressed_in"))
        segment_ids = {s if isinstance(s, str) else s.get("seg_id") for s in addressed}
        segment_ids |= {r["seg_id"] for r in event_props[pid]}
        meetings = {segs[s].get("meeting") for s in segment_ids if s in segs}
        meetings |= {r["meeting"] for r in event_props[pid]}
        for meeting in sorted(m for m in meetings if m is not None):
            evidence = next(
                (s for s in sorted(s for s in segment_ids if s) if segs.get(s, {}).get("meeting") == meeting),
                None,
            )
            edge(
                "proposition",
                pid,
                "debated_in",
                "meeting",
                meeting,
                {"source": "registry/events"},
                seg=evidence,
            )
        counts = Counter(concept for s in segment_ids for concept in {p["concept"] for p in postings[s]})
        for concept, count in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:3]:
            evidence = sorted(s for s in segment_ids if any(p["concept"] == concept for p in postings[s]))
            edge(
                "proposition",
                pid,
                "concerns",
                "concept",
                concept,
                {"shared_postings": count, "segments": evidence},
                seg=evidence[0],
            )
        sources = unpack(prop.get("sources"))
        first = sources[0] if sources and isinstance(sources[0], dict) else {}
        origin = first.get("origin") or {}
        origin = origin if isinstance(origin, dict) else {}
        authors = (
            first.get("person_id") or first.get("author") or first.get("authors") or origin.get("person_id")
        )
        if not authors and first.get("seg_id"):
            turn_ids = {
                r["turn_id"] for r in tables.get("turn_segment", []) if r["seg_id"] == first["seg_id"]
            }
            authors = [
                r["speaker_id"] for r in tables.get("turn", []) if r["id"] in turn_ids and r.get("speaker_id")
            ]
        authors = authors or []
        if isinstance(authors, str):
            authors = [authors]
        for author in authors:
            edge(
                "person",
                author,
                "proposes",
                "proposition",
                pid,
                {"source": first},
                seg=first.get("seg_id"),
                quote=first.get("quote"),
            )
    for tally in tallies:
        edge(
            "proposition",
            tally["prop_id"],
            "outcome",
            "meeting",
            tally["meeting"],
            tally,
            "vote",
            tally["seg_id"],
            tally.get("quote"),
        )
    documents = {d["id"]: d for d in tables.get("document", [])}
    for author in tables.get("document_author", []):
        document = documents.get(author["document_id"], {})
        edge(
            "person",
            author["author_id"],
            "authored",
            "document",
            author["document_id"],
            author,
            seg=document.get("seg_id"),
        )
    for row in tables.get("lineage_edge", []):
        if row.get("status") in {"auto", "confirmed"}:
            edge("version", row["from_ver"], "continues", "version", row["to_ver"], row)
    nodes = sorted(nodes.values(), key=lambda n: n["id"])
    edges.sort(key=lambda e: json.dumps(e, sort_keys=True, ensure_ascii=False))
    return nodes, edges


def export_graph(output, nodes, edges):
    graph = nx.MultiDiGraph()
    for row in nodes:
        graph.add_node(
            row["id"],
            **{
                k: json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v
                for k, v in row.items()
                if k != "id"
            },
        )
    for index, edge in enumerate(edges):
        graph.add_edge(
            edge["src"],
            edge["dst"],
            key=str(index),
            **{
                k: json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v or ""
                for k, v in edge.items()
                if k not in {"src", "dst"}
            },
        )
    nx.write_graphml(graph, output / "kg.graphml")
    nx.write_gexf(graph, output / "kg.gexf")
    context = {
        "schema": "https://schema.org/",
        "skos": "http://www.w3.org/2004/02/skos/core#",
        "pv": "https://pv1920.local/kg/",
        "id": "@id",
        "type": "@type",
        "label_en": {"@id": "skos:prefLabel", "@language": "en"},
        "label_fr": {"@id": "skos:prefLabel", "@language": "fr"},
        "src": {"@id": "schema:subject", "@type": "@id"},
        "dst": {"@id": "schema:object", "@type": "@id"},
        "@vocab": "https://pv1920.local/kg/",
    }
    data = {
        "@context": context,
        "@graph": nodes
        + [e | {"id": f"pv:edge/{i}", "type": "schema:Statement"} for i, e in enumerate(edges)],
    }
    (output / "kg.jsonld").write_text(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")
