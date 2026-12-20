"""Mountable search router."""

import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from pv1920.search.hybrid import more_like_this, search

router = APIRouter(prefix="/api/search", tags=["search"])


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, "Segment not found") from exc
    except (FileNotFoundError, sqlite3.OperationalError) as exc:
        raise HTTPException(503, "Search unavailable; run embed and search stages") from exc


@router.get("")
def query(
    q: str = Query("", max_length=2000),
    mode: Literal["hybrid", "exact", "semantic"] = "hybrid",
    lang: Literal["both", "fr", "en"] = "both",
    m: str | None = None,
    doc: str | None = None,
    k: int = Query(50, ge=1, le=200),
):
    return _call(search, q, mode, lang, {"m": m, "doc": doc}, k)


@router.get("/similar/{seg_id}")
def similar(
    seg_id: str,
    k: int = Query(20, ge=1, le=200),
    lang: Literal["both", "fr", "en"] = "both",
    m: str | None = None,
    doc: str | None = None,
):
    return _call(more_like_this, seg_id, k, lang, {"m": m, "doc": doc})
