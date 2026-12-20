"""Stage the dataset package on Zenodo as an unpublished draft (publishing is a separate, explicit step).

  uv run python scripts/zenodo_deposit.py [--sandbox] [--version 0.9.0] [--dry-run]
  uv run python scripts/zenodo_deposit.py --publish <deposition_id> [--sandbox]

The token is read from the environment or secrets/.env (gitignored): ZENODO_ACCESS_TOKEN (or ZENODO_TOKEN)
for zenodo.org,
ZENODO_SANDBOX_TOKEN for sandbox.zenodo.org (separate accounts). Drafts need the `deposit:write` scope;
`--publish` also needs `deposit:actions`. The token travels only in the Authorization header; it is never
printed or written. Publishing mints a DOI and cannot be undone: the metadata stays public for good.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

import httpx
from dotenv import dotenv_values

from pv1920 import paths

ROOT = paths.ROOT
HOSTS = {False: "https://zenodo.org", True: "https://sandbox.zenodo.org"}


def token(sandbox: bool) -> str:
    names = ("ZENODO_SANDBOX_TOKEN",) if sandbox else ("ZENODO_ACCESS_TOKEN", "ZENODO_TOKEN")
    env = dotenv_values(ROOT / "secrets/.env")
    for name in names:
        value = (os.environ.get(name) or env.get(name) or "").strip().strip("'\"")
        if value:
            return value
    sys.exit(f"None of {', '.join(names)} is set (environment or secrets/.env).")


def md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stage(version: str, sandbox: bool, dry_run: bool) -> None:
    pkg = ROOT / f"exports/zenodo/pv1920-dataset-{version}"
    zpath = pkg.parent / f"{pkg.name}.zip"
    files = [zpath, pkg / "README.md"]
    meta = json.loads((pkg / "zenodo_metadata.json").read_text(encoding="utf-8"))
    for f in files:
        if not f.exists():
            sys.exit(f"missing {f.relative_to(ROOT)}: run scripts/build_dataset.py --version {version}")
    host = HOSTS[sandbox]
    print(f"target {host}; files: " + ", ".join(f"{f.name} ({f.stat().st_size / 1e6:.1f} MB)" for f in files))
    if dry_run:
        print(json.dumps(meta, ensure_ascii=False, indent=1)[:1500])
        return
    headers = {"Authorization": f"Bearer {token(sandbox)}"}
    with httpx.Client(timeout=300, headers=headers) as client:
        r = client.post(f"{host}/api/deposit/depositions", json={})
        if r.is_error:
            sys.exit(f"create failed: HTTP {r.status_code}")
        dep = r.json()
        bucket = dep["links"]["bucket"]
        for f in files:
            with f.open("rb") as fh:
                up = client.put(f"{bucket}/{f.name}", content=fh)
            if up.is_error:
                sys.exit(f"upload of {f.name} failed: HTTP {up.status_code}")
            got = up.json().get("checksum", "").removeprefix("md5:")
            if got != md5(f):
                sys.exit(f"checksum mismatch for {f.name}")
            print(f"uploaded {f.name}, checksum verified")
        r = client.put(f"{host}/api/deposit/depositions/{dep['id']}", json=meta)
        if r.is_error:
            sys.exit(f"metadata update failed: HTTP {r.status_code} {r.text[:300]}")
        dep = r.json()
    reserved = dep.get("metadata", {}).get("prereserve_doi", {}).get("doi", "")
    review = dep["links"].get("html", f"{host}/deposit/{dep['id']}")
    print(f"DRAFT {dep['id']} (unpublished). Review: {review}")
    if reserved:
        print(f"reserved DOI (becomes live only when published): {reserved}")


def replace_files(dep_id: int, version: str, sandbox: bool) -> None:
    """Replace the files of an unpublished draft with the current package (metadata untouched)."""
    pkg = ROOT / f"exports/zenodo/pv1920-dataset-{version}"
    files = [pkg.parent / f"{pkg.name}.zip", pkg / "README.md"]
    host = HOSTS[sandbox]
    api = f"{host}/api/deposit/depositions/{dep_id}"
    with httpx.Client(timeout=300, headers={"Authorization": f"Bearer {token(sandbox)}"}) as client:
        dep = client.get(api).json()
        if dep.get("submitted"):
            sys.exit("deposition is published: create a new version instead of replacing files")
        for old in dep.get("files", []):
            r = client.delete(f"{api}/files/{old['id']}")
            if r.is_error:
                sys.exit(f"could not delete {old['filename']}: HTTP {r.status_code}")
        bucket = dep["links"]["bucket"]
        for f in files:
            with f.open("rb") as fh:
                up = client.put(f"{bucket}/{f.name}", content=fh)
            if up.is_error or up.json().get("checksum", "").removeprefix("md5:") != md5(f):
                sys.exit(f"upload of {f.name} failed or checksum mismatch")
            print(f"replaced {f.name}, checksum verified")
        names = sorted(x["filename"] for x in client.get(api).json().get("files", []))
    print(f"draft {dep_id} now holds: {', '.join(names)}")


def publish(dep_id: int, sandbox: bool) -> None:
    host = HOSTS[sandbox]
    with httpx.Client(timeout=120, headers={"Authorization": f"Bearer {token(sandbox)}"}) as client:
        r = client.post(f"{host}/api/deposit/depositions/{dep_id}/actions/publish")
        if r.is_error:
            sys.exit(f"publish failed: HTTP {r.status_code} {r.text[:300]}")
        rec = r.json()
    print(f"PUBLISHED: DOI {rec.get('doi')} {rec.get('links', {}).get('record_html', '')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="0.9.0")
    ap.add_argument("--sandbox", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--publish", type=int, metavar="DEPOSITION_ID")
    ap.add_argument("--replace-files", type=int, metavar="DEPOSITION_ID")
    a = ap.parse_args()
    if a.replace_files:
        replace_files(a.replace_files, a.version, a.sandbox)
    elif a.publish:
        publish(a.publish, a.sandbox)
    else:
        stage(a.version, a.sandbox, a.dry_run)
