"""Stage-aware lineage inference; no article-number concordance is hard-coded."""

from collections import defaultdict

import numpy as np

from .match import assign, relation

ACCEPTED = {"auto", "confirmed"}
STAGES = {f"S{i}": i for i in range(6)}


def edge(older, newer, parts, *, cue=None, kind=None, review=False):
    return {"from_ver": older["id"], "to_ver": newer["id"],
            "relation": kind or relation(parts["score"]),
            **{k: round(parts[k], 6) for k in ("score", "cos", "tok", "order")},
            "cue_id": cue, "status": "review" if review else "auto"}


def infer(versions, cues, scorer, decisions=()):
    """Match successive available revisions, retaining uncovered earlier articles."""
    by_id = {v["id"]: v for v in versions}
    edges, cue_audit = {}, []
    batches = {t: [v for v in versions if v["text_id"] == t]
               for t in ("S1", "S2a", "S2b", "S2c", "S3", "S4", "S5")}
    sources = [v for v in versions if v["stage"] == "S0"]

    def save(record):
        key = record["from_ver"], record["to_ver"]
        old = edges.get(key)
        if old and old["cue_id"] and old["relation"] in {"merged", "split"}:
            # Preserve the typed cue over a later heading shorthand.
            return
        edges[key] = record

    # Parallel member proposals have no exclusivity constraint.
    for child in batches["S1"]:
        ranked = sorted(((scorer.score(parent, child), parent) for parent in sources),
                        key=lambda x: (-x[0]["score"], x[1]["id"]))
        for parts, parent in ranked[:3]:
            if parts["score"] >= .55:
                save(edge(parent, child, parts, kind="source_of"))

    active = list(batches["S1"])
    for batch in ("S2a", "S2b", "S2c", "S3", "S4", "S5"):
        children = batches[batch]
        if not children:
            continue
        parents = active
        hard = []
        for cue in cues:
            page = cue.get("pdf_from", 0)
            applies = ((batch == "S2b" and 623 <= page <= 644) or
                       (batch == "S3" and 655 <= page <= 661))
            if not applies or not cue["from"].get("num"):
                continue
            targets = [v for v in children if v["num"] == cue["to"]["num"]]
            if batch == "S2b":
                targets = [v for v in targets if v["chapter"] == "1"]
            if not targets:
                cue_audit.append({"cue_id": cue["id"], "status": "unresolved", "reason": "no target"})
                continue
            child = targets[0]
            # Ledger numbers above 46 refer to an intermediate consecutive numbering
            # absent from the chapter-local S2 units. Resolve those sources by content.
            intermediate = batch == "S3" and page >= 659
            pool = [v for v in parents if v["num"] == cue["from"]["num"] and
                    (v["chapter"] == "1" if batch == "S2b" or page < 659 else True)]
            if intermediate or not pool:
                pool = parents
            parent = max(pool, key=lambda v: scorer.score(v, child)["score"])
            parts = dict(scorer.score(parent, child), score=1.)
            kind = {"merge": "merged", "split": "split", "renumber": "moved",
                    "derived_from": "revised"}.get(cue["kind"], "revised")
            record = edge(parent, child, parts, cue=cue["id"], kind=kind)
            hard.append(record)
            save(record)
            cue_audit.append({"cue_id": cue["id"], "status": "honoured",
                              "from_ver": parent["id"], "to_ver": child["id"],
                              "source_resolution": "content (intermediate ledger numbering)" if intermediate
                              else "number within organisation chapter"})
        pinned_parents = {e["from_ver"] for e in hard}
        pinned_children = {e["to_ver"] for e in hard}
        remaining_parents = [v for v in parents if v["id"] not in pinned_parents]
        remaining_children = [v for v in children if v["id"] not in pinned_children]
        matrix = np.array([[scorer.score(p, c)["score"] for p in remaining_parents]
                           for c in remaining_children])
        assigned = []
        for i, j in assign(matrix):
            parent, child = remaining_parents[j], remaining_children[i]
            parts = scorer.score(parent, child)
            # Independently rank EN where translations exist. FR remains the score.
            en_pool = [(scorer.score(p, child, "en"), p) for p in parents]
            en_pool = [(s, p) for s, p in en_pool if s is not None]
            disagreement = False
            if en_pool and parent["en"]:
                best, choice = max(en_pool, key=lambda x: x[0]["score"])
                own = scorer.score(parent, child, "en")
                disagreement = choice["id"] != parent["id"] and best["score"] - own["score"] > .05
            record = edge(parent, child, parts, review=parts["score"] < .55 or disagreement)
            save(record)
            assigned.append(record)

        # Detect substantive paragraph contributions outside the 1:1 assignment.
        # A secondary contribution must beat the primary by .08 for that paragraph.
        for record in assigned:
            if record["status"] not in ACCEPTED:
                continue
            child, primary = by_id[record["to_ver"]], by_id[record["from_ver"]]
            paras = scorer.paragraphs(child, "fr")
            total = sum(len(p.split()) for p in paras) or 1
            contributions = defaultdict(int)
            for paragraph in paras:
                if len(paragraph.split()) < 8:
                    continue
                own = max(scorer.paragraph(p, paragraph)["score"]
                          for p in scorer.paragraphs(primary, "fr"))
                candidates = [(max(scorer.paragraph(p, paragraph)["score"]
                                   for p in scorer.paragraphs(parent, "fr")), parent)
                              for parent in parents if parent["id"] != primary["id"]]
                if not candidates:
                    continue
                score, parent = max(candidates, key=lambda x: x[0])
                if score >= .80 and score > own + .08:
                    contributions[parent["id"]] += len(paragraph.split())
            for parent_id, words in contributions.items():
                parent = by_id[parent_id]
                parts = scorer.score(parent, child)
                if words / total >= .18 and parts["score"] >= .55:
                    record["relation"] = "merged"
                    save(edge(parent, child, parts, kind="merged"))
        # A split can leave a child unassigned by the 1:1 solver. Recover it
        # only when a distinct substantive source paragraph supports that child.
        linked_children = {e["to_ver"] for e in edges.values()
                           if e["to_ver"] in {v["id"] for v in children}}
        for child in children:
            if child["id"] in linked_children or not parents:
                continue
            parent = max(parents, key=lambda p: scorer.score(p, child)["score"])
            parts = scorer.score(parent, child)
            siblings = [by_id[e["to_ver"]] for e in edges.values()
                        if e["from_ver"] == parent["id"] and e["status"] in ACCEPTED and
                        e["to_ver"] in {v["id"] for v in children}]
            if parts["score"] < .55 or not siblings:
                continue
            for paragraph in scorer.paragraphs(parent, "fr"):
                if len(paragraph.split()) < 8:
                    continue
                own = max(scorer.paragraph(paragraph, p)["score"]
                          for p in scorer.paragraphs(child, "fr"))
                other = max(scorer.paragraph(paragraph, p)["score"]
                            for sibling in siblings for p in scorer.paragraphs(sibling, "fr"))
                if own >= .8 and own > other + .08:
                    save(edge(parent, child, parts, kind="split"))
                    break
        outgoing = defaultdict(list)
        for record in edges.values():
            if record["to_ver"] in {v["id"] for v in children} and record["status"] in ACCEPTED:
                outgoing[record["from_ver"]].append(record)
        for records in outgoing.values():
            if len({e["to_ver"] for e in records}) > 1:
                for record in records:
                    if record["relation"] != "merged":
                        record["relation"] = "split"
        # A partial S2 revision replaces just its matched ancestors. Uncovered S1
        # units survive to S3, rather than being declared deleted by a partial batch.
        covered = {e["from_ver"] for e in edges.values() if e["to_ver"] in
                   {v["id"] for v in children} and e["status"] in ACCEPTED}
        active = children + ([p for p in parents if p["id"] not in covered] if batch.startswith("S2") else [])

    for cue in cues:
        if not any(a["cue_id"] == cue["id"] for a in cue_audit):
            cue_audit.append({"cue_id": cue["id"], "status": "source_annotation",
                              "reason": "new-article cue without an identified ancestor"})
    # Decisions are replayed last, including confirmations of a previously absent pair.
    for decision in decisions:
        a, b = decision["from_ver"], decision["to_ver"]
        if a not in by_id or b not in by_id:
            raise ValueError(f"Unknown version in lineage decision: {a} -> {b}")
        if STAGES[by_id[a]["stage"]] > STAGES[by_id[b]["stage"]] or (
            by_id[a]["stage"] == by_id[b]["stage"] and by_id[a]["pdf_from"] >= by_id[b]["pdf_from"]
        ):
            raise ValueError("Lineage decision would violate temporal order")
        status = {"accept": "confirmed", "confirm": "confirmed", "confirmed": "confirmed",
                  "reject": "rejected", "rejected": "rejected", "review": "review"}.get(decision["decision"])
        if not status:
            raise ValueError("Unknown lineage decision")
        record = edges.get((a, b)) or edge(by_id[a], by_id[b], scorer.score(by_id[a], by_id[b]),
                                          kind="revised")
        record["status"] = status
        edges[a, b] = record
    for audit in cue_audit:
        pair = audit.get("from_ver"), audit.get("to_ver")
        if pair in edges and edges[pair]["status"] in {"confirmed", "rejected", "review"}:
            audit["decision_status"] = edges[pair]["status"]
    return sorted(edges.values(), key=lambda e: (e["to_ver"], e["from_ver"])), cue_audit


def build_lineages(versions, edges):
    """Each draft has one canonical lineage; S0 sources may feed several lineages.

    Secondary split/merge edges remain explicit across canonical memberships, so a
    split never collapses two distinct Statute articles into a single component.
    """
    by_id = {v["id"]: v for v in versions}
    outgoing = defaultdict(list)
    for e in edges:
        if e["status"] in ACCEPTED:
            outgoing[e["from_ver"]].append(e)
    roots = {v["id"]: f"L{v['num']}" for v in versions if v["stage"] == "S5"}
    labels = {lid: by_id[vid] for vid, lid in roots.items()}
    reach = {}
    ordered = sorted(versions, key=lambda v: (STAGES[v["stage"]], v["pdf_from"]), reverse=True)
    for version in ordered:
        vid = version["id"]
        options = defaultdict(float)
        if vid in roots:
            options[roots[vid]] = 1.
        for e in outgoing[vid]:
            for lid, weight in reach.get(e["to_ver"], {}).items():
                options[lid] = max(options[lid], weight * e["score"])
        if not options:
            base = f"LX-{version['num']}"
            lid = base
            suffix = 2
            while lid in labels:
                lid = f"{base}-{suffix}"
                suffix += 1
            options[lid] = 1.
            labels[lid] = version
        reach[vid] = dict(options)
    members = []
    for v in versions:
        options = reach[v["id"]]
        lids = list(options) if v["stage"] == "S0" else [max(options, key=lambda k: (options[k], k))]
        members.extend({"lineage_id": lid, "version_id": v["id"], "stage": v["stage"]} for lid in lids)
    used = {m["lineage_id"] for m in members}
    lineages = []
    for lid, terminal in labels.items():
        if lid not in used:
            continue
        group = [m for m in members if m["lineage_id"] == lid]
        stages = {m["stage"] for m in group}
        uncertain = any(e["status"] == "review" and (
            (e["to_ver"] == terminal["id"] and by_id[e["from_ver"]]["stage"] == "S4") or
            (e["from_ver"] == terminal["id"] and by_id[e["to_ver"]]["stage"] == "S5")) for e in edges)
        has_s4 = "S4" in stages or any(
            e["status"] in ACCEPTED and e["to_ver"] == terminal["id"] and
            by_id[e["from_ver"]]["stage"] == "S4" for e in edges)
        status = ("review" if uncertain and not has_s4 else
                  "added_after_committee" if "S5" in stages and not has_s4 else
                  "survived" if "S5" in stages else
                  "dropped_by_assembly" if "S4" in stages else "dropped_in_committee")
        lineages.append({"id": lid, "label_fr": " ".join(terminal["fr"].split()[:12]),
                         "label_en": " ".join(terminal["en"].split()[:12]),
                         "statute_art": terminal["num"] if terminal["stage"] == "S5" else None,
                         "status": status})
    return sorted(lineages, key=lambda item: item["id"]), sorted(members, key=lambda m: (
        m["lineage_id"], m["version_id"]))
