"""Read-only documents API; the application mounts this router separately."""

import json
import re
import sqlite3
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Query

from pv1920 import paths

router = APIRouter(prefix='/api/documents', tags=['documents'])


@contextmanager
def database():
    try:
        connection = sqlite3.connect(f'{paths.DB.as_uri()}?mode=ro', uri=True)
    except sqlite3.OperationalError as exc:
        raise HTTPException(503, 'Database unavailable; run pv build and the documents stage') from exc
    try:
        yield connection
    except sqlite3.OperationalError as exc:
        raise HTTPException(503, 'Documents unavailable; run the documents stage') from exc
    finally:
        connection.close()


@router.get('')
def documents(kind: str | None = None, author: str | None = None,
              m: str | None = Query(default=None, description='Meeting number or inclusive range, e.g. 9-14'),
              phase: str | None = None):
    lower = upper = None
    if m:
        match = re.fullmatch(r'(\d+)(?:-(\d+))?', m)
        if not match:
            raise HTTPException(422, 'm must be a meeting number or inclusive range (e.g. 9-14)')
        lower, upper = int(match[1]), int(match[2] or match[1])
        if lower < 1 or upper > 35 or lower > upper:
            raise HTTPException(422, 'm must be within 1-35, in ascending order')
    with database() as connection:
        rows = connection.execute(
            'SELECT d.data FROM document d WHERE (? IS NULL OR d.kind=?) '
            'AND (? IS NULL OR EXISTS (SELECT 1 FROM document_author a '
            'WHERE a.document_id=d.id AND a.author_id=?)) '
            'AND (? IS NULL OR d.meeting BETWEEN ? AND ?) AND (? IS NULL OR d.phase=?) '
            'ORDER BY d.meeting,d.pdf_from,d.seg_id,d.id',
            (kind or None, kind, author or None, author, lower, lower, upper, phase or None, phase))
        return [json.loads(row[0]) for row in rows]


@router.get('/{document_id}')
def document(document_id: str):
    with database() as connection:
        # Frozen annex IDs are m1.a1; task/curation examples sometimes use m01.a1.
        alias = re.sub(r'^m0+(\d+)\.', r'm\1.', document_id)
        row = connection.execute('SELECT data FROM document WHERE id=? OR id=? ORDER BY id=? DESC LIMIT 1',
                                 (document_id, alias, document_id)).fetchone()
        if not row:
            raise HTTPException(404, 'Document not found')
        return json.loads(row[0])
