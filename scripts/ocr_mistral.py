"""Mistral OCR for the Procès-verbaux (second witness to Apple Vision).

Requests everything the API can give us for an edition:
  - include_blocks=True                 typed blocks (text, title, header, footer, references, aside_text,
                                        caption, table, signature, image) with pixel bounding boxes
  - confidence_scores_granularity       "word" (per-word scores, char offsets into markdown) or "block"
  - extract_header / extract_footer     running heads and folios split out of the markdown
  - table_format="markdown"             synopsis tables (PDF ~63-110) come back as tables
  - include_image_base64=False          scans: we keep our own page images; image boxes are still returned

Pattern follows ICJeocities_Platinum/pipeline/ops/ocr4_reconvert.py: upload -> signed URL -> /v1/ocr, raw JSON kept
immutable with a provenance sidecar; direct serial loop; 402 stops immediately, 429/5xx back off.

Usage:
  uv run python scripts/ocr_mistral.py --dry-run                 # print request payloads, no API call
  uv run python scripts/ocr_mistral.py --probe 11                 # one PDF page, both granularities, report fields
  uv run python scripts/ocr_mistral.py --src pv                   # full run, 2 parts (PDF 1-392, 393-796)
  uv run python scripts/ocr_mistral.py --src d01                  # Series D No. 1 (163 pp.)
  uv run python scripts/ocr_mistral.py --src pv --pages 11-20     # subset (1-based PDF pages)
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pymupdf
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.mistral.ai/v1"
MODEL = "mistral-ocr-4-1"  # 4-0 now returns 400 invalid_model (2026-11-11); bake off vs mistral-ocr-2512 on gold
SOURCES = {
    "pv": ROOT / "Resources/procsverbauxof00leaguoft.pdf",
    "d01": ROOT / "Resources/D_01_1e_edition.pdf",
}
# Split at a meeting boundary: PDF 393 = first page of meeting 17 (6 July 1920).
PARTS = {"pv": [(1, 392), (393, 796)], "d01": [(1, 163)]}
OUT = ROOT / "data/raw/mistral"
SPLIT = ROOT / "data/split"


class OutOfCredits(RuntimeError):
    pass


def api_key() -> str:
    load_dotenv(ROOT / "secrets/.env")
    for k in ("MISTRAL_API_KEY", "MISTRAL_API_KEY_ALT"):
        if os.environ.get(k):
            return os.environ[k]
    f = ROOT / "Resources/mistral_api_key.txt"
    if f.exists():
        m = re.search(r"[A-Za-z0-9_\-]{24,}", f.read_text())  # newer keys are longer and contain "_"
        if m:
            return m.group(0)
    sys.exit("No Mistral key: set MISTRAL_API_KEY in secrets/.env or Resources/mistral_api_key.txt")


def payload(document_url: str, granularity: str = "word", pages: list[int] | None = None) -> dict:
    p = {
        "model": MODEL,
        "document": {"type": "document_url", "document_url": document_url},
        "include_blocks": True,
        "confidence_scores_granularity": granularity,
        "extract_header": True,
        "extract_footer": True,
        "table_format": "markdown",
        "include_image_base64": False,
    }
    if pages is not None:
        p["pages"] = pages  # 0-based within the uploaded document
    return p


def request(sess: httpx.Client, method: str, url: str, **kw) -> httpx.Response:
    for attempt in range(7):
        try:
            r = sess.request(method, url, **kw)
        except httpx.HTTPError as e:
            wait = min(2**attempt * 5, 300)
            print(f"   network error {e!r}; retry in {wait}s", flush=True)
            time.sleep(wait)
            continue
        if r.status_code == 402:
            raise OutOfCredits(r.text[:200])
        if r.status_code == 429 or r.status_code >= 500:
            lim = r.headers.get("x-ratelimit-limit-req-minute")
            if lim == "0":
                raise OutOfCredits(f"workspace request limit is 0/min: {r.text[:120]}")
            wait = min(2**attempt * 5, 300)
            print(f"   {r.status_code}; retry in {wait}s", flush=True)
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r
    raise RuntimeError(f"retries exhausted for {url}")


def upload_and_sign(sess: httpx.Client, pdf: Path) -> str:
    r = request(sess, "POST", f"{API}/files", files={"file": (pdf.name, pdf.read_bytes(), "application/pdf")},
                data={"purpose": "ocr"}, timeout=600)
    fid = r.json()["id"]
    r = request(sess, "GET", f"{API}/files/{fid}/url", params={"expiry": 24}, timeout=60)
    return r.json()["url"]


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_sha() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:
        return None


def split_part(src: str, start: int, end: int) -> Path:
    SPLIT.mkdir(parents=True, exist_ok=True)
    out = SPLIT / f"{src}_p{start:04d}-{end:04d}.pdf"
    if not out.exists():
        doc = pymupdf.open(SOURCES[src])
        sub = pymupdf.open()
        sub.insert_pdf(doc, from_page=start - 1, to_page=end - 1)
        sub.save(out, garbage=3, deflate=True)
    return out


def write_pages(src: str, resp: dict, first_pdf_page: int, granularity: str) -> int:
    d = OUT / src / "pages"
    d.mkdir(parents=True, exist_ok=True)
    n = 0
    for pg in resp.get("pages", []):
        pdf_no = first_pdf_page + pg["index"]
        rec = {"src": src, "pdf_page": pdf_no, "model": resp.get("model"), "granularity": granularity, **pg}
        (d / f"p{pdf_no:04d}.json").write_text(json.dumps(rec, ensure_ascii=False))
        n += 1
    return n


BATCH = 10  # pages per /v1/ocr call (~4.5 s/page): a whole 392-page part hits the gateway 504 timeout


def run_part(sess: httpx.Client, src: str, start: int, end: int, granularity: str,
             pages: list[int] | None, argv: list[str]) -> None:
    """Upload the part once, then OCR it in BATCH-page calls (0-based `pages` within the part).
    Each batch's raw response is immutable on disk with its own provenance; existing batches are skipped."""
    sel = pages if pages is not None else list(range(end - start + 1))
    batches = [sel[i:i + BATCH] for i in range(0, len(sel), BATCH)]
    raw_dir = OUT / src / "batches"
    raw_dir.mkdir(parents=True, exist_ok=True)

    def raw_path(b: list[int]) -> Path:
        return raw_dir / f"{src}_p{start + b[0]:04d}-{start + b[-1]:04d}.{MODEL}.{granularity}.json"

    todo = [b for b in batches if not raw_path(b).exists()]
    print(f"{src} PDF {start}-{end}: {len(batches)} batches, {len(todo)} to do", flush=True)
    if not todo:
        return
    pdf = split_part(src, start, end)
    part_sha = sha256(pdf)
    print(f"   upload {pdf.name} ({pdf.stat().st_size / 1e6:.1f} MB)", flush=True)
    url, url_t = upload_and_sign(sess, pdf), time.time()
    for b in todo:
        if time.time() - url_t > 20 * 3600:  # signed URL valid 24 h
            url, url_t = upload_and_sign(sess, pdf), time.time()
        t0 = time.time()
        try:
            resp = request(sess, "POST", f"{API}/ocr", json=payload(url, granularity, b), timeout=900).json()
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (400, 404) and "not found" in e.response.text.lower():
                url, url_t = upload_and_sign(sess, pdf), time.time()  # file GC'd: re-upload once
                resp = request(sess, "POST", f"{API}/ocr", json=payload(url, granularity, b), timeout=900).json()
            else:
                raise
        got = [p["index"] for p in resp["pages"]]
        if sorted(got) != sorted(b):
            if len(got) != len(b):
                raise RuntimeError(f"batch {b[0]}-{b[-1]}: asked {len(b)} pages, got {len(got)}")
            resp = {**resp, "pages": [{**p, "index": b[i]} for i, p in enumerate(resp["pages"])]}
        raw = raw_path(b)
        raw.write_text(json.dumps(resp, ensure_ascii=False))
        prov = {
            "engine": "mistral-ocr", "model_requested": MODEL, "model_returned": resp.get("model"),
            "request": payload("<signed-url>", granularity, b),
            "source_pdf": str(SOURCES[src].relative_to(ROOT)), "source_sha256": sha256(SOURCES[src]),
            "part_pdf": pdf.name, "part_sha256": part_sha, "part_pdf_page_range": [start, end],
            "pdf_pages": [start + i for i in b], "usage": resp.get("usage_info"), "git": git_sha(), "argv": argv,
            "utc": datetime.now(UTC).isoformat(timespec="seconds"), "wall_s": round(time.time() - t0, 1),
        }
        raw.with_suffix(".prov.json").write_text(json.dumps(prov, indent=1))
        n = write_pages(src, resp, start, granularity)
        print(f"   PDF {start + b[0]}-{start + b[-1]}: {n} pages, {prov['wall_s']}s, "
              f"usage {resp.get('usage_info', {}).get('pages_processed')}", flush=True)


def summarise(resp: dict) -> dict:
    pg = resp["pages"][0]
    blocks = pg.get("blocks") or []
    cs = pg.get("confidence_scores") or {}
    return {
        "model": resp.get("model"), "usage": resp.get("usage_info"), "page_fields": sorted(pg.keys()),
        "dimensions": pg.get("dimensions"), "n_blocks": len(blocks),
        "block_types": sorted({b.get("type") for b in blocks}),
        "block_fields": sorted(blocks[0].keys()) if blocks else [],
        "has_bbox": bool(blocks) and all("top_left_x" in b for b in blocks),
        "page_conf": {k: v for k, v in cs.items() if not isinstance(v, list)},
        "n_word_scores": len(cs.get("word_confidence_scores") or []),
        "header": pg.get("header"), "footer": pg.get("footer"),
    }


def probe(sess: httpx.Client, pdf_page: int) -> None:
    doc = pymupdf.open(SOURCES["pv"])
    sub = pymupdf.open()
    sub.insert_pdf(doc, from_page=pdf_page - 1, to_page=pdf_page - 1)
    url = "data:application/pdf;base64," + base64.b64encode(sub.tobytes(garbage=3, deflate=True)).decode()
    d = ROOT / "work/pilot"
    d.mkdir(parents=True, exist_ok=True)
    for gran in ("word", "block"):
        resp = request(sess, "POST", f"{API}/ocr", json=payload(url, gran), timeout=300).json()
        (d / f"p{pdf_page:04d}.{MODEL}.{gran}.json").write_text(json.dumps(resp, ensure_ascii=False, indent=1))
        print(f"== granularity={gran}")
        print(json.dumps(summarise(resp), ensure_ascii=False, indent=1))


def parse_range(s: str) -> list[int]:
    a, _, b = s.partition("-")
    return list(range(int(a), int(b or a) + 1))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", choices=SOURCES, default="pv")
    ap.add_argument("--granularity", choices=["word", "block", "page"], default="word")
    ap.add_argument("--pages", help="1-based PDF page range, e.g. 11-20 (subset run)")
    ap.add_argument("--probe", type=int, metavar="PDF_PAGE")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if a.dry_run:
        for start, end in PARTS[a.src]:
            print(f"{a.src} PDF {start}-{end}:", json.dumps(payload("<signed-url>", a.granularity), indent=1))
        return 0

    sess = httpx.Client(headers={"Authorization": f"Bearer {api_key()}"})
    try:
        if a.probe:
            probe(sess, a.probe)
            return 0
        sel = parse_range(a.pages) if a.pages else None
        for start, end in PARTS[a.src]:
            pages = None
            if sel:
                pages = [p - start for p in sel if start <= p <= end]
                if not pages:
                    continue
            run_part(sess, a.src, start, end, a.granularity, pages, sys.argv)
    except OutOfCredits as e:
        print(f"STOP: Mistral account cannot be billed ({e}). Top up or use a key with allowance.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
