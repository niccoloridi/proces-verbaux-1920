"""Local edition build, validation and server commands."""

import sqlite3
from time import perf_counter
from typing import Annotated

import typer
import uvicorn

from pv1920.db.load import freeze_manifest, load_db
from pv1920.db.load import validate as validate_database
from pv1920.ingest.segments import build_segments

app = typer.Typer(no_args_is_help=True)


def _segments():
    provenance = build_segments()
    for merge in provenance["merges"]:
        typer.echo(f"merge {merge['id']} ← {merge['merged_id']}: {merge['before']} | {merge['after']}")
    typer.echo(str(provenance["counts"]))


# Ordered and extensible: later work packages can register additional stages here.
def _speakers():
    from pv1920.speakers.stage import run
    print(run())


def _provisions():
    from pv1920.provisions.stage import run
    print(run())


def _embed():
    from pv1920.embed.stage import run
    print(run())


def _search():
    from pv1920.search.stage import run
    print(run())


def _documents():
    from pv1920.documents.stage import run
    print(run())


def _thesaurus():
    from pv1920.thesaurus.stage import run
    print(run())


def _lineage():
    from pv1920.provisions.lineage_stage import run
    print(run())


def _positions():
    from pv1920.positions.stage import run
    print(run())


STAGES = {"segments": _segments, "db": load_db, "speakers": _speakers, "provisions": _provisions, "lineage": _lineage,
          "embed": _embed, "search": _search, "documents": _documents, "thesaurus": _thesaurus, "positions": _positions}


@app.command()
def build(from_stage: Annotated[str, typer.Option("--from", help="First stage to rebuild")] = "segments",
          freeze_ids: Annotated[bool, typer.Option("--freeze-ids", help="Write the ID manifest")] = False):
    """Build deterministic segments and the SQLite snapshot."""
    if from_stage not in STAGES:
        raise typer.BadParameter(f"Choose one of: {', '.join(STAGES)}", param_hint="--from")
    started = perf_counter()
    names = list(STAGES)
    for name in names[names.index(from_stage):]:
        typer.echo(f"Building {name}…")
        STAGES[name]()
    if freeze_ids:
        freeze_manifest()
        typer.echo("Frozen segment ID manifest written")
    typer.echo(f"Build completed in {perf_counter() - started:.3f}s")


@app.command()
def validate():
    """Check source coverage, notes, HTML, annexes and database integrity."""
    try:
        errors = validate_database()
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error) as exc:
        errors = [str(exc)]
    if errors:
        for error in errors:
            typer.echo(error, err=True)
        raise typer.Exit(1)
    typer.echo("Validation passed: row coverage, 35 meetings, notes, HTML, annexes and database integrity")


@app.command()
def serve(port: Annotated[int, typer.Option(min=1, max=65535)] = 8920):
    """Serve the edition on localhost."""
    uvicorn.run("pv1920.server.app:app", host="127.0.0.1", port=port)
