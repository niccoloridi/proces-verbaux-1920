"""Apple Vision pass over the sources (primary geometry witness).

Stage 1  full-page pass, every page                          -> data/raw/vision/{src}/full/p0001.json
Stage 2  per-page gutter from the full-pass line boxes (pv)  -> data/raw/vision/{src}/gutter.jsonl
Stage 3  column-crop passes with language priority (pv)      -> data/raw/vision/{src}/{fr,en}/p0001.json

Rendering at the scan's native text resolution (pv: 300 ppi foreground layer -> scale 4.1667; d01: 200 ppi -> 2.7778).
Boxes are PDF points, origin top-left. Resumable: existing page files are skipped. Provenance in vision/{src}/prov.json.

  uv run python scripts/vision/run_vision.py --src pv [--pages 11-20] [--workers 6]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "bin/vision_ocr"
SWIFT = ROOT / "scripts/vision/vision_ocr.swift"
SRC = {
    "pv": (ROOT / "Resources/procsverbauxof00leaguoft.pdf", 4.1667, 796),
    "d01": (ROOT / "Resources/D_01_1e_edition.pdf", 2.7778, 163),
}
OUT = ROOT / "data/raw/vision"
CHUNK = 20


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def ensure_bin() -> None:
    if not BIN.exists() or BIN.stat().st_mtime < SWIFT.stat().st_mtime:
        BIN.parent.mkdir(exist_ok=True)
        subprocess.run(["swiftc", "-O", str(SWIFT), "-o", str(BIN)], check=True)


def run(pdf: Path, scale: float, first: int, last: int, langs: str, crop: tuple[float, float] | None) -> list[dict]:
    cmd = [str(BIN), str(pdf), str(scale), str(first), str(last), langs]
    if crop:
        cmd += [f"{crop[0]:.4f}", f"{crop[1]:.4f}"]
    r = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return [json.loads(x) for x in r.stdout.splitlines() if x.strip()]


def save(d: Path, rec: dict) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / f"p{rec['page']:04d}.json").write_text(json.dumps(rec, ensure_ascii=False))


def gutter(rec: dict) -> dict:
    """Gutter between FR and EN columns from full-page line boxes; None if not a two-column page."""
    W = rec["w"]
    ls = [ln["b"] for ln in rec["lines"] if (ln["b"][2] - ln["b"][0]) < 0.6 * W and len(ln["t"]) > 3]
    left = sorted(b[2] for b in ls if (b[0] + b[2]) / 2 < 0.5 * W)
    right = sorted(b[0] for b in ls if (b[0] + b[2]) / 2 > 0.5 * W)
    out = {"page": rec["page"], "gutter": None, "n_left": len(left), "n_right": len(right)}
    if len(left) >= 5 and len(right) >= 5:
        gl = left[int(0.9 * (len(left) - 1))]  # right edge of the FR column (robust high quantile)
        gr = right[int(0.1 * (len(right) - 1))]  # left edge of the EN column (robust low quantile)
        if gl < gr:
            out.update(gutter=round(((gl + gr) / 2) / W, 4), fr_edge=round(gl / W, 4), en_edge=round(gr / W, 4))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", choices=SRC, default="pv")
    ap.add_argument("--pages", help="1-based range, e.g. 11-20")
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()
    ensure_bin()
    pdf, scale, n = SRC[a.src]
    lo, hi = (map(int, a.pages.split("-"))) if a.pages else (1, n)
    base = OUT / a.src

    # Stage 1: full-page pass in chunks
    todo = [p for p in range(lo, hi + 1) if not (base / "full" / f"p{p:04d}.json").exists()]
    ranges = []  # contiguous ranges of at most CHUNK pages
    for p in todo:
        if ranges and p == ranges[-1][1] + 1 and ranges[-1][1] - ranges[-1][0] < CHUNK - 1:
            ranges[-1][1] = p
        else:
            ranges.append([p, p])
    print(f"[{a.src}] full pass: {len(todo)} pages in {len(ranges)} chunks", flush=True)
    with ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(run, pdf, scale, s, e, "fr-FR,en-US", None): (s, e) for s, e in ranges}
        for k, f in enumerate(as_completed(futs), 1):
            for rec in f.result():
                save(base / "full", rec)
            if k % 5 == 0 or k == len(futs):
                print(f"   full {k}/{len(futs)} chunks", flush=True)

    if a.src == "pv":
        # Stage 2: gutters
        gut = {}
        for p in range(lo, hi + 1):
            rec = json.loads((base / "full" / f"p{p:04d}.json").read_text())
            gut[p] = gutter(rec)
        gpath = base / "gutter.jsonl"
        old = {}
        if gpath.exists():
            old = {json.loads(x)["page"]: json.loads(x) for x in gpath.read_text().splitlines() if x.strip()}
        old.update(gut)
        gpath.write_text("".join(json.dumps(old[k]) + "\n" for k in sorted(old)))
        # fallback: gutter from Mistral block edges where the Vision full pass merged FR+EN lines (fix_footnotes.py)
        for p, g in gut.items():
            if not g["gutter"]:
                dp = ROOT / "data/derived/mistral/pv" / f"p{p:04d}.json"
                if dp.exists():
                    mg = json.loads(dp.read_text()).get("gutter")
                    if mg:
                        g.update(gutter=mg, fr_edge=round(mg - 0.008, 4), en_edge=round(mg + 0.008, 4), source="mistral")
        two = [p for p, g in gut.items() if g["gutter"]]
        print(f"[pv] two-column pages: {len(two)}/{len(gut)}", flush=True)

        # Stage 3: column crops, one page per call (gutter differs per page)
        jobs = []
        for p in two:
            g = gut[p]
            if not (base / "fr" / f"p{p:04d}.json").exists():
                jobs.append(("fr", p, "fr-FR,en-US", (0.0, min(g["gutter"] + 0.004, g["en_edge"] - 0.001))))
            if not (base / "en" / f"p{p:04d}.json").exists():
                jobs.append(("en", p, "en-US,fr-FR", (max(g["gutter"] - 0.004, g["fr_edge"] + 0.001), 1.0)))
        print(f"[pv] crop passes: {len(jobs)}", flush=True)
        with ThreadPoolExecutor(a.workers) as ex:
            futs = {ex.submit(run, pdf, scale, p, p, langs, crop): (col, p) for col, p, langs, crop in jobs}
            for k, f in enumerate(as_completed(futs), 1):
                col, p = futs[f]
                for rec in f.result():
                    save(base / col, rec)
                if k % 100 == 0 or k == len(futs):
                    print(f"   crops {k}/{len(futs)}", flush=True)

    prov = {
        "engine": "apple-vision VNRecognizeTextRequest", "level": "accurate", "language_correction": True,
        "macos": platform.mac_ver()[0], "swift_sha256": sha(SWIFT), "bin_sha256": sha(BIN),
        "source_pdf": str(pdf.relative_to(ROOT)), "source_sha256": sha(pdf), "scale": scale,
        "passes": {"full": "fr-FR,en-US", "fr": "fr-FR,en-US crop [0, gutter]", "en": "en-US,fr-FR crop [gutter, 1]"},
        "utc": datetime.now(UTC).isoformat(timespec="seconds"), "argv": sys.argv,
    }
    (base / "prov.json").write_text(json.dumps(prov, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
