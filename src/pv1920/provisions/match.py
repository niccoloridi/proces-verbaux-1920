"""Bilingual paragraph scoring and optional Hungarian article assignment."""

import re

import numpy as np
from rapidfuzz.fuzz import token_sort_ratio
from scipy.optimize import linear_sum_assignment


def relation(score: float) -> str | None:
    return "continues" if score >= .8 else "revised" if score >= .4 else None


def assign(scores: np.ndarray, threshold: float = .4) -> list[tuple[int, int]]:
    """Dummy columns permit an article to remain unmatched at the threshold."""
    if not scores.size:
        return []
    padded = np.concatenate((scores, np.full((len(scores), len(scores)), threshold)), axis=1)
    rows, cols = linear_sum_assignment(-padded)
    return [(int(i), int(j)) for i, j in zip(rows, cols, strict=True)
            if j < scores.shape[1] and scores[i, j] >= threshold]


class Scorer:
    def __init__(self, versions: list[dict], engine):
        self.versions = {v["id"]: v for v in versions}
        self.positions = {}
        for text_id in dict.fromkeys(v["text_id"] for v in versions):
            group = [v for v in versions if v["text_id"] == text_id]
            for i, version in enumerate(group):
                self.positions[version["id"]] = i / max(1, len(group) - 1)
        texts = list(dict.fromkeys(p[lang] for v in versions for p in v["paras"]
                                  for lang in ("fr", "en") if p[lang].strip()))
        values = np.asarray(engine.embed(texts), dtype=float)
        if values.ndim != 2 or len(values) != len(texts) or not np.isfinite(values).all():
            raise ValueError("Invalid paragraph embeddings")
        norms = np.linalg.norm(values, axis=1, keepdims=True)
        if np.any(norms == 0):
            raise ValueError("Zero paragraph embedding")
        self.vectors = dict(zip(texts, values / norms, strict=True))
        self.cache = {}

    def paragraphs(self, version, lang):
        return [p[lang] for p in version["paras"] if p[lang].strip()]

    def paragraph(self, a: str, b: str, order: float = 1.) -> dict:
        cos = float(np.clip(self.vectors[a] @ self.vectors[b], -1, 1))
        tok = token_sort_ratio(a.casefold(), b.casefold()) / 100
        return {"cos": cos, "tok": tok, "order": order,
                "score": .5 * cos + .4 * tok + .1 * order}

    def score(self, older: dict, newer: dict, lang: str = "fr") -> dict | None:
        key = (older["id"], newer["id"], lang)
        if key in self.cache:
            return self.cache[key]
        a, b = self.paragraphs(older, lang), self.paragraphs(newer, lang)
        if not a or not b:
            return None
        order = 1 - abs(self.positions[older["id"]] - self.positions[newer["id"]])
        parts = [[self.paragraph(x, y, order) for y in b] for x in a]
        matrix = np.array([[p["score"] for p in row] for row in parts])
        # Bidirectional best-paragraph coverage handles changed paragraph boundaries.
        # Weight by words so headings cannot outweigh a substantive paragraph.
        weighted = []
        for i, text in enumerate(a):
            weighted.append((parts[i][int(matrix[i].argmax())], len(re.findall(r"\w+", text)) or 1))
        left = {k: sum(p[k] * w for p, w in weighted) / sum(w for _, w in weighted)
                for k in ("cos", "tok", "score")}
        weighted = [(parts[int(matrix[:, j].argmax())][j], len(re.findall(r"\w+", text)) or 1)
                    for j, text in enumerate(b)]
        result = {k: (left[k] + sum(p[k] * w for p, w in weighted) /
                      sum(w for _, w in weighted)) / 2 for k in left}
        result["order"] = order
        self.cache[key] = result
        return result
