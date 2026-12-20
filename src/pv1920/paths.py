"""Canonical paths. Every module imports locations from here; nothing hard-codes them."""
import os
from pathlib import Path

# PV_ROOT points the whole pipeline at another project root (the test suite runs on a throwaway clone,
# so that tests never write into the live data/build). Unset, the root is the repository itself.
_override = os.environ.get("PV_ROOT")
ROOT = Path(_override).resolve() if _override else Path(__file__).resolve().parents[2]
RESOURCES = ROOT / "Resources"
PV_PDF = RESOURCES / "procsverbauxof00leaguoft.pdf"
D01_PDF = RESOURCES / "D_01_1e_edition.pdf"

DATA = ROOT / "data"
RAW = DATA / "raw"
RAW_VISION = RAW / "vision"
RAW_MISTRAL = RAW / "mistral"
DERIVED = DATA / "derived"
# Per-page Mistral blocks + roles/cols/footnotes (scripts/fix_footnotes.py).
DERIVED_MISTRAL = DERIVED / "mistral"
INTERIM = DERIVED / "interim" / "pv_interim.json"  # paired FR/EN rows per page (scripts/build_interim.py)
ANNOTATIONS = DERIVED / "annotations"
CURATED = DATA / "curated"  # git-tracked editorial decisions
BUILD = DATA / "build"  # regenerable build products
DB = BUILD / "pv.sqlite"
SEGMENTS = BUILD / "segments"
PAGES = BUILD / "pages"
WEB = ROOT / "src" / "pv1920" / "web"
SCHEMA = ROOT / "src" / "pv1920" / "db" / "schema.sql"

PDF_PRINTED_OFFSET = 10  # printed page = PDF page - 10 (procès-verbaux volume)
