"""Bilingual label/page evidence vectors and average-linkage cosine clustering."""

from collections import defaultdict
from itertools import combinations

import numpy as np
from rapidfuzz.fuzz import ratio
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import pdist

from .candidates import fold, labels


def unit(vector):
    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or not norm:
        raise ValueError("Invalid thesaurus evidence vector")
    return vector / norm


def sample_by_meeting(ids, segments, limit=120):
    groups = defaultdict(list)
    for sid in sorted(ids, key=lambda sid: segments[sid]["ord"]):
        groups[segments[sid].get("meeting")].append(sid)
    selected = []
    # Round robin over meetings, evenly spaced within each meeting rather than a page prefix.
    groups = [group for _, group in sorted(groups.items(), key=lambda item: item[0] or 0)]
    for step in range(max((len(g) for g in groups), default=0)):
        for group in groups:
            if step < len(group):
                selected.append(group[(step * 37) % len(group)] if len(group) % 37 else group[step])
                if len(selected) == limit:
                    return selected
    return selected


def evidence_vectors(candidates, segments, page_segments, engine, segment_matrix, index):
    texts = list(dict.fromkeys(t for c in candidates for t in c.get("seeds", labels(c))))
    encoded = engine.embed(texts)
    label_vectors = dict(zip(texts, encoded, strict=True))
    windows = defaultdict(list)
    for i, entry in enumerate(index):
        windows[entry["seg_id"]].append(i)
    segment_vectors = {sid: unit(segment_matrix[rows].mean(axis=0)) for sid, rows in windows.items()}
    result = []
    for c in candidates:
        label = np.mean([label_vectors[t] for t in c.get("seeds", labels(c))], axis=0)
        ids = {sid for p in c.get("pages", []) for sid in page_segments.get(p, []) if sid in segment_vectors}
        sampled = sample_by_meeting(ids, segments)
        c["vector_evidence"] = {"available_segments": len(ids), "sampled_segments": sampled}
        if sampled:
            label = 0.5 * label + 0.5 * np.mean([segment_vectors[sid] for sid in sampled], axis=0)
        result.append(unit(label))
    return np.asarray(result, dtype=np.float32)


def cluster(candidates, vectors):
    if len(candidates) < 2:
        return {"fine": [], "coarse": []}, []
    distances = np.maximum(0, pdist(vectors, metric="cosine"))
    hierarchy = linkage(distances, method="average")
    output = {}
    for name, threshold in (("fine", 0.12), ("coarse", 0.45)):
        groups = defaultdict(list)
        for i, group in enumerate(fcluster(hierarchy, threshold, criterion="distance")):
            groups[int(group)].append(i)
        rows = []
        for group, members in sorted(groups.items()):
            centre = vectors[members].mean(axis=0)
            medoid = max(members, key=lambda i: float(vectors[i] @ centre))
            rows.append(
                {
                    "id": f"{name}.{group}",
                    "members": [candidates[i]["id"] for i in members],
                    "medoid": candidates[medoid]["id"],
                    "top_labels": labels(candidates[medoid])[:5],
                }
            )
        output[name] = rows
    suggestions = []
    for c in candidates:
        fr, en = c.get("pref_fr"), c.get("pref_en")
        if fr and en and fold(fr) != fold(en):
            suggestions.append({"members": [c["id"]], "labels": labels(c), "reason": "FR/EN alignment"})
    for a, b in combinations(range(len(candidates)), 2):
        score = float(vectors[a] @ vectors[b])
        lexical = max(ratio(fold(x), fold(y)) for x in labels(candidates[a]) for y in labels(candidates[b]))
        if score > 0.88 or lexical >= 94:
            suggestions.append(
                {
                    "members": [candidates[a]["id"], candidates[b]["id"]],
                    "labels": list(dict.fromkeys(labels(candidates[a]) + labels(candidates[b]))),
                    "distance": round(1 - score, 6),
                    "reason": "cosine" if score > 0.88 else "label",
                }
            )
    return output, suggestions
