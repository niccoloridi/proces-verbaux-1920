"""Registry-driven task runs shared by CLI callers and offline tests."""

import asyncio
import re
import time
import uuid
from collections import Counter

from . import config, packets
from .cache import Cache, cache_key, dumps, sha, timestamp
from .engines import MODELS, EngineError, LunaClient, TerraClient
from .schema import parse_json, schema_errors
from .tasks import get
from .validate import ids_exist, validate_row


def _select(scope: str, segments: list[dict]) -> list[dict]:
    if scope == "all":
        return segments
    if not re.fullmatch(r"[A-Za-z0-9.,_-]+", scope) or ".." in scope:
        raise ValueError("Scope must be all, mNN, mNN-mNN, comma-separated meetings or segment IDs")
    meetings, ids = set(), set()
    for token in scope.split(","):
        if match := re.fullmatch(r"m(\d+)(?:-m?(\d+))?", token):
            start, end = int(match[1]), int(match[2] or match[1])
            if start < 1 or end < start:
                raise ValueError(f"Invalid meeting range: {token}")
            meetings.update(range(start, end + 1))
        elif token in {segment["id"] for segment in segments}:
            ids.add(token)
        else:
            raise ValueError(f"Unknown scope: {token}")
    if missing := meetings - {s["meeting"] for s in segments}:
        raise ValueError(f"Unknown meetings: {sorted(missing)}")
    return [s for s in segments if s["meeting"] in meetings or s["id"] in ids]


def _rows(body: dict, flatten_field: str | None):
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        raise ValueError("Task response must be an object with an items array")
    for item in body["items"]:
        if not isinstance(item, dict):
            raise ValueError("Each item must be an object")
        if flatten_field:
            if not isinstance(item.get(flatten_field), list):
                raise ValueError(f"Missing array: {flatten_field}")
            for child in item[flatten_field]:
                if not isinstance(child, dict):
                    raise ValueError(f"Each {flatten_field} entry must be an object")
                yield {k: v for k, v in item.items() if k != flatten_field} | child
        else:
            yield item


def _input_hashes(task) -> list[dict]:
    files = [task.prompt_file, task.schema_file, config.SEGMENTS_FILE, config.ROSTER_FILE]
    if config.TURNS_FILE.exists():
        files.append(config.TURNS_FILE)
    return [{"path": str(path), "sha256": sha(path.read_bytes())} for path in files]


async def arun(
    task_id: str,
    scope: str = "all",
    engine: str | None = None,
    passes: int | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    *,
    client=None,
) -> dict:
    """Run N independent passes. limit caps segments (before batching) or meetings.

    client is an optional async-context-managed engine, enabling offline transports.
    dry_run is read-only, prints one request, and never reads API credentials.
    """
    started = time.monotonic()
    task = get(task_id)
    prompt, schema = task.load()
    engine = engine or task.engine
    passes = task.passes if passes is None else passes
    if engine not in MODELS or type(passes) is not int or passes < 1:
        raise ValueError("Expected engine luna|terra and positive integer passes")
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError("limit must be a nonnegative integer")
    client = client or (LunaClient() if engine == "luna" else TerraClient())
    if client.model != MODELS[engine]:
        raise ValueError("Client model does not match selected engine")
    source = packets.load_segments()
    selected = _select(scope, source)
    if task.unit == "meeting":
        meetings = sorted({s["meeting"] for s in selected if s["meeting"] is not None})
        if any(s["id"] in scope.split(",") for s in selected):
            raise ValueError("Meeting tasks require a meeting scope")
        units = [packets.meeting_packet(n, write=False) for n in meetings[:limit]]
        if task.augment:
            units = [task.augment(u) for u in units]
    else:
        units = [{"segments": batch} for batch in packets.segment_batches(s["id"] for s in selected[:limit])]
        if task.augment:
            units = [task.augment(u) for u in units]
    run_id = uuid.uuid4().hex
    work_root = config.BUILD_DIR / "runs" / run_id
    schema_path = work_root / "schema.json"
    summary = {
        "task": task_id,
        "scope": scope,
        "engine": engine,
        "model": client.model,
        "passes": passes,
        "run_id": run_id,
        "ts": timestamp(),
        "units": len(units),
        "requests": len(units) * passes,
        "calls": 0,
        "cached": 0,
        "failures": 0,
        "rejected": 0,
        "rows": 0,
        "tokens": {},
        "wall_time_s": 0.0,
    }
    if dry_run:
        preview = None
        if units:
            if engine == "luna":
                preview = client.payload(prompt, schema, units[0], 1, task_id)
            else:
                preview = {
                    "command": client.command(
                        prompt,
                        work_root / "packet.0000.json",
                        schema_path,
                        work_root / "p1.0000/response.1.json",
                        1,
                    ),
                    "packet": units[0],
                    "schema": schema,
                }
        print(dumps({"engine": engine, "request": preview}))
        return summary | {
            "dry_run": True,
            "first_request": preview,
            "wall_time_s": time.monotonic() - started,
        }
    roster = packets.load_roster()
    segment_map = {s["id"]: s for s in source}
    prompt_sha = sha(task.prompt_file.read_bytes())
    schema_sha = sha(task.schema_file.read_bytes())
    summary["inputs"] = _input_hashes(task)
    summary.update(prompt_sha=prompt_sha, schema_sha=schema_sha)
    packets.write_json(schema_path, schema)
    cache = Cache()
    for index, packet in enumerate(units):
        packets.write_json(work_root / f"packet.{index:04d}.json", packet)
        if task.unit == "meeting":
            packets.write_json(config.BUILD_DIR / "packets" / f"m{packet['meeting']['n']:02d}.json", packet)

    async def job(index: int, packet: dict, pass_number: int):
        input_sha = sha(dumps(packet))
        key = cache_key(engine, client.model, prompt_sha, input_sha, schema_sha, pass_number)
        prov = {
            "engine": engine,
            "model": client.model,
            "prompt_id": task_id,
            "prompt_sha": prompt_sha,
            "schema_sha": schema_sha,
            "pass": pass_number,
            "run_id": run_id,
            "ts": timestamp(),
            "input_sha": input_sha,
        }
        context = {"task": task_id, "scope": scope, "unit": index, "prov": prov}
        cached = cache.get(key)
        calls, usage = 0, {}
        if cached:
            raw = cached["raw_json"]
            prov.update(cached=True, response_ts=cached["created_at"])
        else:
            try:
                result = await client.generate(
                    prompt=prompt,
                    schema=schema,
                    packet=packet,
                    pass_number=pass_number,
                    name=task_id,
                    packet_path=work_root / f"packet.{index:04d}.json",
                    schema_path=schema_path,
                    work_dir=work_root / f"p{pass_number}.{index:04d}",
                )
            except EngineError as exc:
                return pass_number, [], [], [context | {"reason": str(exc)}], exc.attempts, False, {}
            raw, calls, usage = result.raw_json, result.attempts, result.usage
            cache.put(key, raw, usage)
        try:
            body = parse_json(raw)
        except (ValueError, TypeError) as exc:
            return (
                pass_number,
                [],
                [context | {"reason": f"invalid_json: {exc}", "raw_json": raw}],
                [],
                calls,
                bool(cached),
                usage,
            )
        errors = schema_errors(body, schema)
        if errors:
            return (
                pass_number,
                [],
                [context | {"reason": "schema: " + "; ".join(errors), "response": body}],
                [],
                calls,
                bool(cached),
                usage,
            )
        valid, rejected = [], []
        allowed = {s["id"] for s in packet["segments"]}
        try:
            rows = list(_rows(body, task.flatten_field))
        except ValueError as exc:
            return (
                pass_number,
                [],
                [context | {"reason": str(exc), "response": body}],
                [],
                calls,
                bool(cached),
                usage,
            )
        # Empty term lists still need valid, in-scope parent IDs.
        for item in body.get("items", []):
            if "seg_id" in item and (
                item["seg_id"] not in allowed or not ids_exist({"segment": item["seg_id"]})
            ):
                rejected.append(context | {"reason": "Unknown or out-of-scope seg_id", "row": item})
                rows = [row for row in rows if row.get("seg_id") != item["seg_id"]]
        for row in rows:
            try:
                checked = validate_row(
                    row, segment_map, roster, allowed_ids=allowed, references=task.references
                )
                valid.append(checked | {"prov": dict(prov)})
            except ValueError as exc:
                rejected.append(context | {"reason": str(exc), "row": row})
        return pass_number, valid, rejected, [], calls, bool(cached), usage

    async with client:
        results = await asyncio.gather(
            *(job(i, packet, p) for p in range(1, passes + 1) for i, packet in enumerate(units))
        )
    rows_by_pass = {p: [] for p in range(1, passes + 1)}
    rejected, failures, tokens = [], [], Counter()
    for p, valid, bad, failed, calls, cached, usage in results:
        rows_by_pass[p].extend(valid)
        rejected.extend(bad)
        failures.extend(failed)
        summary["calls"] += calls
        summary["cached"] += int(cached)
        tokens.update({key: value for key, value in usage.items() if type(value) is int})
    output_dir = config.OUTPUT_DIR / task_id
    for p, rows in rows_by_pass.items():
        packets.write_jsonl(output_dir / f"{scope}.p{p}.jsonl", rows)
    kind_dir = config.BUILD_DIR / task_id
    packets.write_jsonl(kind_dir / "rejected.jsonl", rejected)
    packets.write_jsonl(kind_dir / "failures.jsonl", failures)
    packets.write_jsonl(work_root / "rejected.jsonl", rejected)
    packets.write_jsonl(work_root / "failures.jsonl", failures)
    summary.update(
        rows=sum(map(len, rows_by_pass.values())),
        rejected=len(rejected),
        failures=len(failures),
        tokens=dict(tokens),
        wall_time_s=time.monotonic() - started,
    )
    packets.write_json(kind_dir / "run.json", summary)
    packets.write_json(output_dir / "run.json", summary)
    packets.write_json(output_dir / f"{scope}.run.json", summary)
    packets.write_json(work_root / "run.json", summary)
    return summary


def run(
    task_id: str,
    scope: str = "all",
    engine: str | None = None,
    passes: int | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> dict:
    """Synchronous CLI entry point; async applications should await arun instead."""
    return asyncio.run(arun(task_id, scope, engine, passes, limit, dry_run))
