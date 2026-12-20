# Annotation runners

Integration entry points (no shared CLI/router files are modified):

```python
from pv1920 import annotate

annotate.run("smoke_terms", "m01", "luna", passes=2, limit=10, dry_run=True)
annotate.run("smoke_terms", "m01", "terra", passes=1, limit=10)
from pv1920.annotate.stage import run

run()  # offline: revalidate existing exports and replace annotation_row in pv.sqlite
```

`arun` has the same arguments and accepts an injectable async engine client for tests.
Luna credentials are loaded lazily from `OPENAI_API_KEY`, then `secrets/.env`.
Defaults: Luna 12 concurrent requests, 180 seconds per attempt, at most 6 attempts
with exponential backoff; Terra 4 concurrent subprocesses, 900 seconds per attempt,
2 attempts. Both use the models named in engines.MODELS. Clients accept timeout,
concurrency and transport/binary overrides. No live call occurs on import or in stage.run.

Register a `tasks.Task(id, engine, prompt_file, schema_file, unit, passes)` using
`tasks.register`. Every response schema wraps rows in an `items` array. Every row
must have `evidence: {seg_id, quote, lang}` or top-level `seg_id, quote` (and optional
`lang`/`quote_lang`); verified offsets, source and provenance are added by the runner.
`flatten_field="terms"` flattens each nested term into an individual evidenced row.
Additional reference field-to-table mappings can be supplied through `Task.references`.
Use simple object/array/scalar schemas, local `$ref`/`$defs`, combinators and the
constraints supported by schema.py; unsupported assertion keywords fail at task load.
Malformed JSON (including duplicate keys and nonfinite numbers), schema violations,
unknown IDs, absent speakers, wrong original languages and unverifiable quotes are rejected.
People and presence come from the curated roster; other referenced IDs are checked
against SQLite. Schema validation precedes row validation; a schema violation rejects
the whole response, whereas invalid evidence rejects only its row.

Scopes: `all`, `m01`, `m01-m03`, comma-separated meeting scopes or segment IDs.
`limit` caps segments before batching for segment tasks and meetings for meeting tasks.
Segment batches keep oversized individual segments whole. Meetings are never truncated.
Packets preserve full-width text in addition to the bilingual text and use optional
speaker turn ranges/segment lists. `meeting_packet(n)` writes `packets/mNN.json`;
`write=False` constructs it without writes. Dry runs print the first Luna JSON request
or Terra argv plus packet and schema, without creating artifacts or reading keys.

Validated exports: `data/derived/annotations/<task>/<scope>.p<pass>.jsonl`.
The latest summary is `run.json` in both that task directory and
`data/build/annotate/<task>/`; `<scope>.run.json` also preserves per-scope summaries.
The latest task rejection and failure files are in the build task directory.
Each run's immutable packet/schema snapshots, Terra stderr/response files, rejection
and failure files and summary live under `data/build/annotate/runs/<run_id>/`.
Summary calls count actual attempts, cached counts reused requests, failures count
exhausted requests, rejected counts rejected rows/responses, and tokens include only
usage reported for fresh responses. Cache entries preserve raw text even if local
validation rejects it, ensuring a rerun never recalls a completed request. Transport
failures are not cached. Each row records the current materialization run; cache hits
also record the original response timestamp. Cache identity includes engine, model,
prompt/schema/input content hashes and pass number.

`agree.compare(a, b, unit="turn_id", item_key="prop_id",
categorical_fields=("stance",), output_dir=...)` accepts JSONL paths or iterables.
It writes primary.jsonl, disputed.jsonl and agreement.json. Exact agreement includes
missing keys as disputes. Cohen's kappa uses shared, unique, fully rated keys; undefined
kappa is null. Duplicate keys are disputed and both passes' provenance is retained.

The deterministic stage hashes its inputs, writes annotations.jsonl and prov.json,
and replaces only its own annotation_row table.
