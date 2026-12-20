"""Embedding engines with a persistent, normalised float32 text cache."""

import hashlib
import os
import sqlite3
import time
from pathlib import Path
from threading import RLock
from typing import Literal, Protocol

import httpx
import numpy as np
from dotenv import load_dotenv

from pv1920 import paths

BUILD = paths.ROOT / "data/build/embed"
DEFAULT_MODEL = "BAAI/bge-m3"
Kind = Literal["doc", "query"]


def model_slug(model: str) -> str:
    return model.replace("/", "--")


def normalise(values) -> np.ndarray:
    a = np.asarray(values, dtype=np.float32)
    if a.ndim != 2 or not np.isfinite(a).all():
        raise ValueError("Engine returned invalid embedding matrix")
    norms = np.linalg.norm(a, axis=1, keepdims=True)
    if np.any(norms == 0):
        raise ValueError("Engine returned zero embedding")
    return np.ascontiguousarray(a / norms, dtype=np.float32)


class Engine(Protocol):
    model_id: str

    def embed(self, texts: list[str], kind: Kind = "doc") -> np.ndarray: ...


class CachedEngine:
    batch_size = 32

    def __init__(self, model_id: str, cache_dir: Path | None = None):
        self.model_id = model_id
        self.cache_dir = cache_dir or BUILD / "cache"
        self.lock = RLock()

    def _encode(self, texts: list[str], kind: Kind) -> np.ndarray:
        raise NotImplementedError

    def embed(self, texts: list[str], kind: Kind = "doc") -> np.ndarray:
        if kind not in ("doc", "query"):
            raise ValueError("kind must be doc or query")
        if not texts:
            return np.empty((0, 0), dtype=np.float32)
        keys = [hashlib.sha256(f"{self.model_id}\0{kind}\0{t}".encode()).hexdigest() for t in texts]
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        with self.lock, sqlite3.connect(self.cache_dir / f"{model_slug(self.model_id)}.sqlite") as db:
            db.execute("CREATE TABLE IF NOT EXISTS embedding (key TEXT PRIMARY KEY, vector BLOB NOT NULL)")
            found = {}
            for key in set(keys):
                row = db.execute("SELECT vector FROM embedding WHERE key=?", (key,)).fetchone()
                if row:
                    found[key] = np.frombuffer(row[0], dtype=np.float32)
            missing = list(dict.fromkeys(key for key in keys if key not in found))
            text_by_key = dict(zip(keys, texts, strict=True))
            # Group similar lengths so local batches spend less CPU padding short
            # headings to the length of a long paragraph. Restore input order below.
            missing.sort(key=lambda key: len(text_by_key[key]))
            for start in range(0, len(missing), self.batch_size):
                batch = missing[start : start + self.batch_size]
                vectors = normalise(self._encode([text_by_key[key] for key in batch], kind))
                if len(vectors) != len(batch):
                    raise ValueError("Engine returned wrong batch size")
                for key, vector in zip(batch, vectors, strict=True):
                    found[key] = vector
                    db.execute("INSERT OR REPLACE INTO embedding VALUES (?,?)", (key, vector.tobytes()))
                db.commit()  # A stopped build can resume without recomputing completed batches.
            return np.stack([found[key] for key in keys]).astype(np.float32)


class LocalST(CachedEngine):
    def __init__(self, model_id: str = DEFAULT_MODEL, cache_dir: Path | None = None):
        super().__init__(model_id, cache_dir)
        self.model = None
        self.device = None
        self.local_path = model_id
        marker = BUILD / "MODEL_READY"
        if marker.exists():
            lines = marker.read_text().strip().splitlines()
            if len(lines) >= 2 and lines[0].strip() == model_id:
                self.local_path = lines[1].strip()

    def _load(self):
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        import torch
        from sentence_transformers import SentenceTransformer

        torch.set_num_threads(min(4, os.cpu_count() or 1))
        self.device = "mps" if torch.backends.mps.is_available() else "cpu"
        try:
            self.model = SentenceTransformer(self.local_path, device=self.device, local_files_only=True)
        except (RuntimeError, NotImplementedError):
            self.device = "cpu"
            self.model = SentenceTransformer(self.local_path, device="cpu", local_files_only=True)

    def _encode(self, texts: list[str], kind: Kind) -> np.ndarray:
        if self.model is None:
            self._load()
        try:
            return self.model.encode(
                texts,
                batch_size=32,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
        except (RuntimeError, NotImplementedError):
            if self.device != "mps":
                raise
            self.device = "cpu"
            self.model.to("cpu")
            return self.model.encode(
                texts,
                batch_size=32,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )


class APIEngine(CachedEngine):
    def _post(self, url, body, headers, attempts=3):
        for attempt in range(attempts):
            try:
                response = httpx.post(url, json=body, headers=headers, timeout=15)
                response.raise_for_status()
                return response.json()
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (
                    429,
                    500,
                    502,
                    503,
                ):
                    raise RuntimeError(f"Embedding API HTTP {exc.response.status_code}") from None
                if attempt == attempts - 1:
                    # Do not expose request URLs (Gemini keys) or response bodies in reports.
                    raise RuntimeError(
                        "Embedding API unavailable (no network or transient API failure)"
                    ) from None
                time.sleep(0.5 * 2**attempt)


class MistralEmbed(APIEngine):
    batch_size = 64

    def __init__(self, cache_dir: Path | None = None):
        super().__init__("mistral-embed", cache_dir)

    def _encode(self, texts: list[str], kind: Kind) -> np.ndarray:
        load_dotenv(paths.ROOT / "secrets/.env")
        key = os.environ.get("MISTRAL_API_KEY")
        if not key:
            raise RuntimeError("MISTRAL_API_KEY unavailable")
        data = self._post(
            "https://api.mistral.ai/v1/embeddings",
            {"model": self.model_id, "input": texts},
            {"Authorization": f"Bearer {key}"},
        )
        return np.asarray([d["embedding"] for d in sorted(data["data"], key=lambda x: x["index"])])


class GeminiEmbed(APIEngine):
    batch_size = 64

    def __init__(self, cache_dir: Path | None = None):
        super().__init__("gemini-embedding-001", cache_dir)

    def _encode(self, texts: list[str], kind: Kind) -> np.ndarray:
        load_dotenv(paths.ROOT / "secrets/.env")
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY unavailable")
        model = f"models/{self.model_id}"
        requests = [
            {
                "model": model,
                "content": {"parts": [{"text": text}]},
                "taskType": "RETRIEVAL_DOCUMENT" if kind == "doc" else "RETRIEVAL_QUERY",
            }
            for text in texts
        ]
        data = self._post(
            f"https://generativelanguage.googleapis.com/v1beta/{model}:batchEmbedContents",
            {"requests": requests},
            {"x-goog-api-key": key},
        )
        return np.asarray([e["values"] for e in data["embeddings"]])


_engines = {}


def get_engine(model_id: str = DEFAULT_MODEL) -> Engine:
    if model_id not in _engines:
        cls = {"mistral-embed": MistralEmbed, "gemini-embedding-001": GeminiEmbed}.get(model_id)
        _engines[model_id] = cls() if cls else LocalST(model_id)
    return _engines[model_id]
