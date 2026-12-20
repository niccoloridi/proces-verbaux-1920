"""Small-N recorded alignment with proposition bootstrap and a refitted permutation null.

UNCITRAL's cells/consensus patterns inform this implementation. Conditional,
unclear and abstaining cells contribute engagement but no signed agreement.
No issue-level clustering; no inferred/propagated stances.
"""

from itertools import combinations

import networkx as nx
import numpy as np
from scipy.cluster.hierarchy import fcluster, leaves_list, linkage
from scipy.spatial.distance import squareform

from .cells import relation

SEED = 1920
BOOTSTRAPS = 2000
PERMUTATIONS = 1000
MIN_SHARED = 5


def _metrics(matrix):
    present = np.isfinite(matrix).astype(int)
    signed = np.nan_to_num(matrix)
    support, oppose = (signed == 1).astype(int), (signed == -1).astype(int)
    shared = present @ present.T
    agree = support @ support.T + oppose @ oppose.T
    conflict = support @ oppose.T + oppose @ support.T
    sim = np.divide(agree - conflict, shared, out=np.zeros_like(shared, dtype=float), where=shared > 0)
    return shared, agree, conflict, sim


def _partition(matrix, eligible=None):
    shared, _agree, _conflict, sim = _metrics(matrix)
    if len(matrix) < 2:
        return [], None, list(range(len(matrix)))
    eligible = shared >= MIN_SHARED if eligible is None else eligible & (shared >= MIN_SHARED)
    distance = np.where(eligible, 1 - sim, 2.0)
    np.fill_diagonal(distance, 0)
    tree = linkage(squareform(distance, checks=False), method="average", optimal_ordering=True)
    labels = fcluster(tree, t=1 - 1e-9, criterion="distance")
    groups = [[i for i, label in enumerate(labels) if label == k] for k in sorted(set(labels))]
    # Never cluster an ineligible pair, even if average linkage bridges it.
    groups = [g for g in groups if len(g) > 1 and all(eligible[i, j] for i, j in combinations(g, 2))]
    return groups, tree, leaves_list(tree).tolist()


def _score(group, metrics):
    shared, agree, conflict, _ = metrics
    pairs = list(combinations(group, 2))
    denominator = sum(shared[i, j] for i, j in pairs)
    return float(sum(agree[i, j] - conflict[i, j] for i, j in pairs) / denominator) if denominator else 0.0


def analyze(
    cells,
    members,
    *,
    scope="all",
    layer="primary",
    seed=SEED,
    bootstraps=BOOTSTRAPS,
    permutations=PERMUTATIONS,
):
    """Seeded, JSON-safe result. Null refits clustering on each permuted dataset.

    Group p-values use the best refitted null group (conservative search correction),
    plus-one Monte Carlo p-values, and a strict p < .05 reporting gate.
    """
    if bootstraps < 1 or permutations < 1:
        raise ValueError("Positive resample counts required")
    members = sorted(members)
    props = sorted({c["prop_id"] for c in cells})
    member_index, prop_index = {p: i for i, p in enumerate(members)}, {p: i for i, p in enumerate(props)}
    matrix = np.full((len(members), len(props)), np.nan)
    lookup = {}
    for cell in cells:
        if cell["person_id"] not in member_index:
            continue
        i, j = member_index[cell["person_id"]], prop_index[cell["prop_id"]]
        matrix[i, j] = {"support": 1, "oppose": -1}.get(cell["stance"], 0)
        lookup[cell["person_id"], cell["prop_id"]] = cell
    metrics = _metrics(matrix)
    shared, agree, conflict, sim = metrics
    clustering = not scope.startswith("iss.") and bool(props)
    groups, tree, order = _partition(matrix) if clustering else ([], None, list(range(len(members))))
    rng = np.random.default_rng(seed)
    samples = np.zeros((bootstraps, len(members), len(members)))
    co = np.zeros((len(members), len(members)))
    if props:
        for draw in range(bootstraps):
            resampled = matrix[:, rng.integers(0, len(props), len(props))]
            sampled_metrics = _metrics(resampled)
            samples[draw] = np.where(sampled_metrics[0] > 0, sampled_metrics[3], np.nan)
            if clustering and groups:
                for group in _partition(resampled, shared >= MIN_SHARED)[0]:
                    co[np.ix_(group, group)] += 1
    stability = co / bootstraps
    null_scores = []
    if groups:
        for _ in range(permutations):
            permuted = matrix.copy()
            for j in range(len(props)):
                indices = np.flatnonzero(np.isfinite(matrix[:, j]) & (matrix[:, j] != 0))
                permuted[indices, j] = rng.permutation(matrix[indices, j])
            null_groups = _partition(permuted)[0]
            null_metrics = _metrics(permuted)
            null_scores.append(max((_score(g, null_metrics) for g in null_groups), default=0.0))
    clusters = []
    p_values = []
    for group in groups:
        score = _score(group, metrics)
        p = (1 + sum(x >= score - 1e-12 for x in null_scores)) / (permutations + 1)
        p_values.append(p)
        if p < 0.05:
            clusters.append(
                {
                    "members": [members[i] for i in group],
                    "agreement": score,
                    "null_p": p,
                    "stability": float(np.mean([stability[i, j] for i, j in combinations(group, 2)])),
                }
            )
    pairs = []
    for i, j in combinations(range(len(members)), 2):
        scores = samples[:, i, j]
        scores = scores[np.isfinite(scores)]
        ci = [float(x) for x in np.quantile(scores, [0.05, 0.95])] if shared[i, j] and len(scores) else None
        pairs.append(
            {
                "a": members[i],
                "b": members[j],
                "shared": int(shared[i, j]),
                "agree": int(agree[i, j]),
                "conflict": int(conflict[i, j]),
                "sim": float(sim[i, j]) if shared[i, j] else None,
                "ci": ci,
                "eligible": bool(shared[i, j] >= MIN_SHARED),
                "stability": float(stability[i, j]) if clustering else None,
            }
        )
    dendrogram = []
    if tree is not None:
        children = {i: [i] for i in range(len(members))}
        for k, row in enumerate(tree):
            left, right = int(row[0]), int(row[1])
            group = children[left] + children[right]
            children[len(members) + k] = group
            dendrogram.append(
                {
                    "left": left,
                    "right": right,
                    "distance": float(row[2]),
                    "stability": float(np.mean([stability[i, j] for i, j in combinations(group, 2)])),
                }
            )
    graph = nx.Graph()
    graph.add_nodes_from(members)
    for pair in pairs:
        if pair["eligible"] and pair["sim"] > 0:
            graph.add_edge(pair["a"], pair["b"], weight=pair["sim"])
    robustness = (
        [sorted(g) for g in nx.community.louvain_communities(graph, seed=seed)]
        if clustering and graph.number_of_edges()
        else []
    )
    return {
        "scope": scope,
        "layer": layer,
        "seed": seed,
        "bootstraps": bootstraps,
        "permutations": permutations,
        "min_shared": MIN_SHARED,
        "members": members,
        "propositions": props,
        "pairs": pairs,
        "clusters": clusters,
        "dendrogram": dendrogram,
        "null_p": min(p_values) if p_values else None,
        "verdict": "above_null"
        if clusters
        else "issue_descriptive"
        if scope.startswith("iss.")
        else "insufficient_evidence"
        if not groups
        else "not_above_null",
        "louvain": {"method": "positive_edges_robustness_only", "groups": robustness},
        "order": [members[i] for i in order],
        "matrix": [
            {"person_id": members[i], "cells": [lookup.get((members[i], p)) for p in props]} for i in order
        ],
    }


def compare_cells(cells, a, b):
    left = {c["prop_id"]: c for c in cells if c["person_id"] == a}
    right = {c["prop_id"]: c for c in cells if c["person_id"] == b}
    result = {"agree": [], "conflict": [], "qualified": []}
    for prop in sorted(left.keys() & right.keys()):
        item = {"prop_id": prop, "a": left[prop], "b": right[prop]}
        result[relation(left[prop]["stance"], right[prop]["stance"])].append(item)
    return result
