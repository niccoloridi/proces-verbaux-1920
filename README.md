# Procès-verbaux 1920 — edition pipeline

Replication code for the digital edition of the *Procès-verbaux of the Proceedings of the Advisory Committee of
Jurists, June 16th – July 24th 1920, with Annexes* (The Hague: Van Langenhuysen Brothers, 1920), the record of the
drafting of the Statute of the Permanent Court of International Justice.

- **Edition (website):** https://niccoloridi.com/proces-verbaux/
- **Software (this repository, Zenodo):** https://doi.org/10.5281/zenodo.25459280 (version 0.9.0)
- **Dataset (Zenodo):** https://doi.org/10.5281/zenodo.24514021 (version 0.9.0, CC BY 4.0 for the editorial data)
- **Paper:** Ridi, N., *From Page to Proposition: Building a Digital Edition of the 1920 Procès-verbaux of the Advisory
  Committee of Jurists*, Journal of Open Humanities Data (forthcoming).

This repository holds the code that turns the scanned volume into the database behind the edition and the
dataset: recognition, layout and pairing, frozen segment identifiers, speaking turns, documents, provision
lineages, the analytical index (thesaurus), search, and the static export of the website. It also holds the
curated inputs (roster, registry of texts, thesaurus, identifier manifest), the prompts and output schemas used
for model-assisted annotation, and the test suite. It does **not** hold the source scans, the raw recognition
output, the build products or any credentials.

## Pipeline

```
scans (PDF) ──► recognition ──► layout & pairing ──► segments (frozen ids) ──► layers ──► database ──► static site
                Mistral OCR      columns, footnotes,    data/build/segments     turns, documents,   data/build/   pv1920.export
                Apple Vision     blank pages, FR/EN                             provisions,         pv.sqlite
                                                                                thesaurus, search
```

| Step | Command | Reads | Writes |
|---|---|---|---|
| Recognition (text) | `uv run python scripts/ocr_mistral.py` | `Resources/*.pdf` | `data/raw/mistral/` |
| Recognition (geometry) | `swiftc -O scripts/vision/vision_ocr.swift -o bin/vision_ocr` then `uv run python scripts/vision/run_vision.py --src pv` (and `--src d01`) | `Resources/*.pdf` | `data/raw/vision/` |
| Roles, columns, footnotes | `uv run python scripts/fix_footnotes.py` | `data/raw/` | `data/derived/mistral/` |
| FR/EN pairing | `uv run python scripts/build_interim.py` | `data/derived/`, `data/curated/meeting_starts_ia.json` | `data/derived/interim/` |
| Database and layers | `uv run pv build` (or `--from <stage>`) | `data/derived/`, `data/curated/` | `data/build/` |
| Invariants | `uv run pv validate` | `data/build/` | — |
| Local application | `uv run pv serve` (http://127.0.0.1:8920) | `data/build/` | — |
| Static website | `uv run python -c 'from pv1920.export.stage import run; run("work/site", "work/assets", "<base URL>")'` | `data/build/` | `work/` |
| Dataset package | `uv run python scripts/build_dataset.py --version 0.9.0` | `data/build/` | `exports/zenodo/` |

`pv build` runs these stages in order: `segments`, `db`, `speakers`, `provisions`, `lineage`, `embed`, `search`,
`documents`, `thesaurus`, `positions`. Each stage records the hashes of its inputs, and each can be re-run on its
own on a complete database. A full rebuild from the stored recognition output reproduces the published index
exactly.

### Model-assisted annotation

Concept tagging and the other annotation tasks (`src/pv1920/annotate/`) run language models under fixed output
schemas (`src/pv1920/annotate/schemas/`) with the prompts in `src/pv1920/annotate/prompts/`. Every output must
quote its segment verbatim; the quotation is checked (`src/pv1920/annotate/validate.py`) and failures are set aside
with their reason. `scripts/revalidate_concept_tags.py` and `scripts/retry_near_miss_tags.py` reproduce the audit
of rejected tags described in the paper (Section 4.2). Model outputs are cached by input hash, so a rerun with the
cached outputs is deterministic; a fresh run calls the models again and may differ.

## Requirements

- Python 3.12 and [uv](https://docs.astral.sh/uv/): `uv sync` installs the pinned dependencies (`uv.lock`).
- macOS for the Apple Vision step (Swift toolchain, Vision framework). Every later step runs on any platform.
- API keys only for the steps that call external services: copy `secrets/.env.example` to `secrets/.env`.
  Recognition needs `MISTRAL_API_KEY`; annotation needs `OPENAI_API_KEY`. Nothing else does.
- The Terra engine runs through the Codex command-line tool: set `CODEX_BINARY`, or have `codex` on the PATH.
- The embedding model (BAAI bge-m3) is downloaded on first use by `sentence-transformers` (about 2.3 GB); it is
  needed to compute embeddings and to embed new search queries.

## Sources

Place the two scans in `Resources/`:

- `procsverbauxof00leaguoft.pdf` — the University of Toronto copy digitised by the Internet Archive:
  https://archive.org/details/procsverbauxof00leaguoft
- `D_01_1e_edition.pdf` — PCIJ, Series D, No. 1, *Statute and Rules of Court* (Leyden: A. W. Sijthoff, 1926; first
  edition).

## Tests

`uv run pytest` runs the suite on a temporary copy of the project, never on the live data. Without the recognition
output and a built database, the unit tests run (about 200); the corpus tests need `data/build/` and fail at
setup until `pv build` has been run.

## Licence and citation

Code: MIT (see `LICENSE`). Curated inputs in `data/curated/`: CC BY 4.0. The 1920 text is treated as in the public
domain; the rights position is set out in the dataset's README.

Please cite the software as indicated in `CITATION.cff`, and the data as: Ridi, N. (2026). *Procès-verbaux du
Comité consultatif de juristes, 1920 – digital edition* (Version 0.9.0) [Data set]. Zenodo.
https://doi.org/10.5281/zenodo.24514021
