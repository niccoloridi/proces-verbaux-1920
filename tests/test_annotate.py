"""Annotation runners: acceptance and failure-path tests; all model calls are offline."""

import asyncio
import json
import shutil
import sqlite3
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import yaml

from pv1920 import annotate, paths
from pv1920.annotate import agree, config, packets, stage, tasks
from pv1920.annotate.cache import Cache, cache_key
from pv1920.annotate.engines import EngineError, LunaClient, TerraClient
from pv1920.annotate.schema import check_schema, parse_json, schema_errors
from pv1920.annotate.validate import ids_exist, quote_ok, speaker_ok, validate_row

SMOKE = {
    "items": [{"seg_id": "s0001.01", "terms": [{"label": "jurisdiction", "quote": "compétence obligatoire"}]}]
}


def envelope(body):
    return {
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": [], "text": "ignore me"},
            {"type": "message", "content": [{"type": "output_text", "text": body}]},
        ],
        "usage": {
            "input_tokens": 11,
            "output_tokens": 7,
            "total_tokens": 18,
            "output_tokens_details": {"reasoning_tokens": 2},
        },
    }


def luna(body=SMOKE, **kwargs):
    raw = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return LunaClient(
        api_key="offline-test-key",
        backoff=0,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=envelope(raw))),
        **kwargs,
    )


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DB", tmp_path / "pv.sqlite")
    for name, relative in (
        ("BUILD_DIR", "build"),
        ("OUTPUT_DIR", "exports"),
        ("SEGMENTS_FILE", "segments.jsonl"),
        ("ROSTER_FILE", "roster.yaml"),
        ("TURNS_FILE", "speakers/turns.jsonl"),
    ):
        monkeypatch.setattr(config, name, tmp_path / relative)
    segments = [
        {
            "id": "s0001.01",
            "meeting": 1,
            "doc": "minutes",
            "ord": 1,
            "fr_text": "La compétence obligatoire est proposée.",
            "en_text": "Compulsory jurisdiction is proposed.",
        },
        {
            "id": "s0001.02",
            "meeting": 1,
            "doc": "minutes",
            "ord": 2,
            "fr_text": "Le déve-\nloppement de la Cour.",
            "en_text": "The Court's development.",
        },
        {
            "id": "s0002.01",
            "meeting": 2,
            "doc": "annex",
            "ord": 3,
            "fr_text": "Une autre proposition.",
            "en_text": "Another proposal.",
        },
    ]
    packets.write_jsonl(config.SEGMENTS_FILE, reversed(segments))
    roster = {
        "persons": [
            {"id": "root", "orig_lang": "en"},
            {"id": "descamps", "orig_lang": "fr"},
            {"id": "fernandes", "orig_lang": "fr"},
            {"id": "collective", "orig_lang": "fr"},
        ],
        "meetings": [
            {"n": 1, "chair": "descamps", "present": ["root"], "others": []},
            {"n": 2, "chair": "descamps", "present": ["fernandes"], "others": []},
        ],
    }
    config.ROSTER_FILE.write_text(yaml.safe_dump(roster), encoding="utf-8")
    with sqlite3.connect(paths.DB) as db:
        db.executescript(
            "CREATE TABLE segment (id TEXT PRIMARY KEY, meeting INTEGER);"
            "CREATE TABLE meeting (n INTEGER PRIMARY KEY, date TEXT);"
            "CREATE TABLE turn (id TEXT PRIMARY KEY);"
            "INSERT INTO turn VALUES ('m1.t1');"
            "INSERT INTO meeting VALUES (1, '1920-06-16'), (2, '1920-06-17');"
        )
        db.executemany("INSERT INTO segment VALUES (?, ?)", [(s["id"], s["meeting"]) for s in segments])
    return segments, roster


@pytest.mark.parametrize(
    ("text", "quote", "source"),
    [
        ("Un déve-\nloppement utile.", "développement", "déve-\nloppement"),
        ("Un déve- loppement utile.", "développement", "déve- loppement"),
        ("Il dit «la Cour» et l’assemblée.", "'la Cour' et l'assemblée", "«la Cour» et l’assemblée"),
        ("Une  Cour\n  internationale.", "Cour internationale", "Cour\n  internationale"),
        ("Le dévelop\u00adpement — utile", "développement - utile", "dévelop\u00adpement — utile"),
        ("Le déve\u00ad\nloppement utile", "développement", "déve\u00ad\nloppement"),
        ("Le déve–\nloppement utile", "développement", "déve–\nloppement"),
        ("  „Une Cour“  ", '"Une Cour"', "„Une Cour“"),
    ],
)
def test_quote_normalization_offsets(text, quote, source):
    offsets = quote_ok(text, quote)
    assert offsets is not None
    assert text[slice(*offsets)] == source


def test_quote_rejections_and_word_limit():
    assert quote_ok("La compétence est obligatoire.", "La juridiction est imposée.") is None
    assert quote_ok("abc", "") is None
    assert quote_ok("abc", "   ") is None
    text = " ".join(["mot"] * 41)
    assert quote_ok(text, text) is None
    assert quote_ok(text, " ".join(["mot"] * 40)) == (0, 159)


def test_speaker_and_ids(corpus):
    _, roster = corpus
    assert speaker_ok(1, "root", roster)
    assert speaker_ok({"n": 1}, "descamps", roster)
    assert speaker_ok(1, "collective", roster)
    assert not speaker_ok(1, "fernandes", roster)
    assert not speaker_ok(99, "root", roster)
    assert ids_exist({"segment": ["s0001.01", "s0001.02"], "meeting": 1})
    assert not ids_exist({"segment": "missing"})
    assert not ids_exist({"missing_table": "x"})
    assert not ids_exist({"segment.missing_column": "missing_column"})
    with pytest.raises(ValueError, match="Unsafe"):
        ids_exist({"segment; DROP TABLE segment": "x"})


def test_packet_presence_order_and_turns(corpus):
    packet = packets.meeting_packet(1)
    assert packet["meeting"]["date"] == "1920-06-16"
    assert packet["present"] == ["root"]
    assert [s["id"] for s in packet["segments"]] == ["s0001.01", "s0001.02"]
    assert (config.BUILD_DIR / "packets/m01.json").is_file()
    packets.write_jsonl(
        config.TURNS_FILE,
        [
            {
                "id": "m1.t1",
                "speaker_id": "root",
                "capacity": "member",
                "seg_from": "s0001.01",
                "seg_to": "s0001.02",
            }
        ],
    )
    assert packets.meeting_packet(1)["segments"][1]["speaker_id"] == "root"
    packets.write_jsonl(config.TURNS_FILE, [{"id": "m1.t1", "speaker_id": "root", "seg_ids": ["s0001.02"]}])
    assert "speaker_id" not in packets.meeting_packet(1)["segments"][0]
    with pytest.raises(ValueError, match="Unknown meeting"):
        packets.meeting_packet(99)


def test_segment_batches_no_truncation(corpus):
    ids = [s["id"] for s in corpus[0]]
    assert len(packets.segment_batches(ids)) == 1
    batches = packets.segment_batches(ids, max_chars=1)
    assert [s["id"] for batch in batches for s in batch] == ids
    assert len(batches) == 3
    with pytest.raises(ValueError, match="Unknown"):
        packets.segment_batches(["missing"])
    with pytest.raises(ValueError, match="Duplicate"):
        packets.segment_batches([ids[0], ids[0]])


def test_luna_reasoning_extraction_and_strict_payload():
    async def exercise():
        async with luna() as client:
            result = await client.generate(prompt="test", schema={}, packet={}, pass_number=1, name="smoke")
            assert parse_json(result.raw_json) == SMOKE
            assert result.usage["total_tokens"] == 18
            payload = client.payload("test", {}, {}, 1, "smoke")
            assert payload["text"]["format"] == {
                "type": "json_schema",
                "name": "smoke",
                "schema": {},
                "strict": True,
            }
            assert payload["model"] == "gpt-6-luna"

    asyncio.run(exercise())


@pytest.mark.parametrize("first", [429, 503, "timeout"])
def test_luna_retries(first):
    calls = []

    def transport(request):
        calls.append(request)
        if len(calls) == 1:
            if first == "timeout":
                raise httpx.ReadTimeout("offline", request=request)
            return httpx.Response(first)
        return httpx.Response(200, json=envelope(json.dumps(SMOKE)))

    async def exercise():
        async with LunaClient(
            api_key="offline", backoff=0, transport=httpx.MockTransport(transport)
        ) as client:
            result = await client.generate(prompt="x", schema={}, packet={}, pass_number=1, name="smoke")
            assert result.attempts == 2
            assert parse_json(result.raw_json) == SMOKE

    asyncio.run(exercise())
    assert len(calls) == 2


@pytest.mark.parametrize(("status", "attempts"), [(429, 6), (500, 6), (401, 1)])
def test_luna_failure_attempt_bounds(status, attempts):
    count = 0

    def transport(request):
        nonlocal count
        count += 1
        return httpx.Response(status)

    async def exercise():
        async with LunaClient(
            api_key="offline", backoff=0, transport=httpx.MockTransport(transport)
        ) as client:
            with pytest.raises(EngineError) as error:
                await client.generate(prompt="x", schema={}, packet={}, pass_number=1, name="smoke")
            assert error.value.attempts == attempts

    asyncio.run(exercise())
    assert count == attempts


def test_luna_concurrency_is_bounded():
    active, peak = 0, 0

    async def transport(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.002)
        active -= 1
        return httpx.Response(200, json=envelope("{}"))

    async def exercise():
        async with LunaClient(
            api_key="offline", concurrency=2, transport=httpx.MockTransport(transport)
        ) as client:
            await asyncio.gather(
                *(
                    client.generate(prompt="x", schema={}, packet={}, pass_number=1, name="smoke")
                    for _ in range(7)
                )
            )

    asyncio.run(exercise())
    assert peak == 2


def test_pipeline_cache_provenance_and_stage(corpus, monkeypatch):
    first = asyncio.run(annotate.arun("smoke_terms", "m01", passes=2, client=luna()))
    assert (first["calls"], first["rows"], first["cached"], first["failures"]) == (2, 2, 0, 0)
    assert first["tokens"]["total_tokens"] == 36
    rows = packets.read_jsonl(config.OUTPUT_DIR / "smoke_terms/m01.p1.jsonl")
    row = rows[0]
    assert row["evidence"] == {
        "seg_id": "s0001.01",
        "lang": "fr",
        "start": 3,
        "end": 25,
        "quote": "compétence obligatoire",
    }
    assert row["prov"].keys() >= stage.PROV_FIELDS
    assert row["source"] == "llm"
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def forbidden(request):
        pytest.fail("A cached run must not call a transport")

    second = asyncio.run(
        annotate.arun(
            "smoke_terms", "m01", passes=2, client=LunaClient(transport=httpx.MockTransport(forbidden))
        )
    )
    assert (second["calls"], second["cached"], second["rows"]) == (0, 2, 2)
    assert second["tokens"] == {}
    assert packets.read_jsonl(config.OUTPUT_DIR / "smoke_terms/m01.p1.jsonl")[0]["prov"]["cached"]
    built = stage.run()
    assert built["rows"] == 2 and built["rejected"] == 0
    assert stage.run()["rows"] == 2
    with sqlite3.connect(paths.DB) as db:
        assert db.execute("SELECT count(*) FROM annotation_row").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM segment").fetchone()[0] == 3
    assert all(len(item["sha256"]) == 64 for item in built["inputs"])
    assert (config.BUILD_DIR / "prov.json").exists()


@pytest.mark.parametrize("raw", ["{bad", '{"items": NaN}', '{"items": 1e309}', '{"items": [], "items": []}'])
def test_invalid_json_is_rejected_and_cached(corpus, raw):
    result = asyncio.run(annotate.arun("smoke_terms", "m1", client=luna(raw)))
    assert (result["rows"], result["rejected"], result["failures"]) == (0, 1, 0)
    rejected = packets.read_jsonl(config.BUILD_DIR / "smoke_terms/rejected.jsonl")
    assert rejected[0]["reason"].startswith("invalid_json")
    assert rejected[0]["prov"]["model"] == "gpt-6-luna"
    assert asyncio.run(annotate.arun("smoke_terms", "m1", client=luna()))["cached"] == 1


def test_bad_quote_rejects_only_its_row(corpus):
    body = {
        "items": [
            {
                "seg_id": "s0001.01",
                "terms": [
                    {"label": "valid", "quote": "compétence obligatoire"},
                    {"label": "bad", "quote": "a paraphrase"},
                ],
            }
        ]
    }
    result = asyncio.run(annotate.arun("smoke_terms", "m1", client=luna(body)))
    assert (result["rows"], result["rejected"]) == (1, 1)
    assert "verbatim" in packets.read_jsonl(config.BUILD_DIR / "smoke_terms/rejected.jsonl")[0]["reason"]


@pytest.mark.parametrize(
    "body",
    [{"items": [{"seg_id": "s0001.01", "terms": [{"label": "no quote"}]}]}, {"items": [], "extra": True}],
)
def test_schema_invalid_response_rejected(corpus, body):
    result = asyncio.run(annotate.arun("smoke_terms", "m1", client=luna(body)))
    assert result["rejected"] == 1 and result["rows"] == 0
    assert packets.read_jsonl(config.BUILD_DIR / "smoke_terms/rejected.jsonl")[0]["reason"].startswith(
        "schema:"
    )


@pytest.mark.parametrize("sid", ["s0002.01", "not-real"])
def test_out_of_scope_or_unknown_ids_rejected_even_without_terms(corpus, sid):
    result = asyncio.run(
        annotate.arun("smoke_terms", "m1", client=luna({"items": [{"seg_id": sid, "terms": []}]}))
    )
    assert result["rejected"] == 1


def test_original_language_and_speaker_validation(corpus):
    segments, roster = corpus
    mapping = {s["id"]: s for s in segments}
    kwargs = {"allowed_ids": set(mapping)}
    row = {"seg_id": "s0001.01", "person_id": "root", "quote": "Compulsory jurisdiction"}
    checked = validate_row(row, mapping, roster, **kwargs)
    assert checked["evidence"]["lang"] == "en"
    with pytest.raises(ValueError, match="original language"):
        validate_row(row | {"lang": "fr"}, mapping, roster, **kwargs)
    with pytest.raises(ValueError, match="Speaker not present"):
        validate_row(row | {"person_id": "fernandes"}, mapping, roster, **kwargs)
    with pytest.raises(ValueError, match="Unknown turn_id"):
        validate_row(row | {"turn_id": "no-turn"}, mapping, roster, **kwargs)


@pytest.mark.parametrize("engine", ["luna", "terra"])
def test_dry_run_no_key_no_files(corpus, monkeypatch, capsys, engine):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    before = {p for p in paths.ROOT.rglob("*")}
    result = annotate.run("smoke_terms", "m01", engine=engine, limit=1, dry_run=True)
    printed = json.loads(capsys.readouterr().out)
    assert result["dry_run"] and result["calls"] == 0
    assert printed["engine"] == engine
    assert before == set(paths.ROOT.rglob("*"))
    if engine == "terra":
        assert "--output-schema" in printed["request"]["command"]
        assert "read-only" in printed["request"]["command"]


def mock_binary(tmp_path, mode="valid"):
    destination = tmp_path / mode / "codex"
    destination.parent.mkdir(parents=True)
    shutil.copyfile(Path(__file__).parent / "fixtures/mock_codex.py", destination)
    destination.chmod(0o755)
    return destination


def test_terra_success_and_cache(corpus, tmp_path):
    client = TerraClient(binary=mock_binary(tmp_path))
    first = asyncio.run(annotate.arun("smoke_terms", "m1", engine="terra", client=client))
    assert (first["calls"], first["rows"], first["failures"]) == (1, 1, 0)
    log = config.BUILD_DIR / "runs" / first["run_id"] / "p1.0000/stderr.1.log"
    assert "mock codex stderr" in log.read_text()
    second = asyncio.run(
        annotate.arun("smoke_terms", "m1", engine="terra", client=TerraClient(binary="/does/not/exist"))
    )
    assert second["calls"] == 0 and second["cached"] == 1


def test_terra_transient_failure_recovers(corpus, tmp_path):
    result = asyncio.run(
        annotate.arun(
            "smoke_terms", "m1", engine="terra", client=TerraClient(binary=mock_binary(tmp_path, "flaky"))
        )
    )
    assert (result["calls"], result["failures"], result["rows"]) == (2, 0, 1)


@pytest.mark.parametrize("mode", ["fail", "invalid"])
def test_terra_retries_then_records_failure(corpus, tmp_path, mode):
    client = TerraClient(binary=mock_binary(tmp_path, mode))
    result = asyncio.run(annotate.arun("smoke_terms", "m1", engine="terra", client=client))
    assert (result["calls"], result["failures"], result["rows"]) == (2, 1, 0)
    directory = config.BUILD_DIR / "runs" / result["run_id"] / "p1.0000"
    assert (directory / "invocations.txt").read_text().splitlines() == ["call", "call"]
    assert (directory / "stderr.2.log").exists()
    failed = packets.read_jsonl(config.BUILD_DIR / "smoke_terms/failures.jsonl")
    assert len(failed) == 1 and "Terra failed" in failed[0]["reason"]
    assert failed[0]["prov"]["engine"] == "terra"
    assert Cache().get(cache_key("wrong", "", "", "", "", 1)) is None


def test_terra_timeout_cleanup(corpus, tmp_path):
    result = asyncio.run(
        annotate.arun(
            "smoke_terms",
            "m1",
            engine="terra",
            client=TerraClient(binary=mock_binary(tmp_path, "slow"), timeout=0.05),
        )
    )
    assert result["failures"] == 1 and result["calls"] == 2
    assert "TimeoutError" in packets.read_jsonl(config.BUILD_DIR / "smoke_terms/failures.jsonl")[0]["reason"]


def test_registry_meeting_task_limits_and_pass_keys(corpus, monkeypatch):
    smoke = tasks.get("smoke_terms")
    monkeypatch.setattr(tasks, "REGISTRY", dict(tasks.REGISTRY))
    tasks.register(replace(smoke, id="meeting_smoke", unit="meeting", passes=2))
    result = asyncio.run(annotate.arun("meeting_smoke", "m1-m2", limit=1, client=luna()))
    assert (result["units"], result["calls"], result["rows"]) == (1, 2, 2)
    assert (config.BUILD_DIR / "packets/m01.json").is_file()
    assert not (config.BUILD_DIR / "packets/m02.json").exists()
    assert asyncio.run(annotate.arun("meeting_smoke", "m1", passes=1, client=luna()))["cached"] == 1
    with pytest.raises(ValueError, match="already registered"):
        tasks.register(smoke)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"passes": 0},
        {"engine": "other"},
        {"limit": -1},
        {"scope": "../bad"},
        {"scope": "m99"},
        {"scope": "m2-m1"},
    ],
)
def test_invalid_run_arguments(corpus, kwargs):
    with pytest.raises(ValueError):
        annotate.run("smoke_terms", dry_run=True, **kwargs)


def test_zero_limit_and_empty_stage(corpus):
    result = annotate.run("smoke_terms", limit=0)
    assert result["requests"] == result["rows"] == result["calls"] == 0
    assert stage.run()["rows"] == 0


def test_stage_revalidates_quotes_and_provenance(corpus):
    asyncio.run(annotate.arun("smoke_terms", "m1", client=luna()))
    file = config.OUTPUT_DIR / "smoke_terms/m1.p1.jsonl"
    row = packets.read_jsonl(file)[0]
    invalid = [
        row | {"prov": None},
        row | {"prov": {"pass": 1}},
        row | {"evidence": row["evidence"] | {"quote": "not verbatim"}},
    ]
    packets.write_jsonl(file, [row, *invalid])
    built = stage.run()
    assert (built["rows"], built["rejected"], built["files"]) == (1, 3, 1)
    assert len(packets.read_jsonl(config.BUILD_DIR / "stage/rejected.jsonl")) == 3


def test_luna_credentials_are_lazy_and_missing_key_is_recorded(corpus, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = asyncio.run(annotate.arun("smoke_terms", "m1", client=LunaClient()))
    assert result["failures"] == 1 and result["calls"] == 0
    credentials = paths.ROOT / "secrets/.env"
    credentials.parent.mkdir()
    credentials.write_text("OPENAI_API_KEY=fixture-key\n")

    def transport(request):
        assert request.headers["Authorization"] == "Bearer fixture-key"
        return httpx.Response(200, json=envelope(json.dumps(SMOKE)))

    result = asyncio.run(
        annotate.arun("smoke_terms", "m1", client=LunaClient(transport=httpx.MockTransport(transport)))
    )
    assert result["calls"] == 1 and result["rows"] == 1


def test_cache_identity_dimensions_and_raw_storage(corpus):
    values = ["luna", "model", "prompt", "input", "schema", 1]
    key = cache_key(*values)
    for index in range(6):
        other = list(values)
        other[index] = 2 if index == 5 else "different"
        assert cache_key(*other) != key
    cache = Cache()
    cache.put(key, "raw, possibly invalid JSON", {"total_tokens": 3})
    cache.put(key, "do not overwrite")
    assert cache.get(key)["raw_json"] == "raw, possibly invalid JSON"
    assert cache.get(key)["usage"] == {"total_tokens": 3}


def test_agreement_split_and_kappa(tmp_path):
    a = [
        {"turn_id": str(i), "prop_id": "p", "stance": value, "prov": {"pass": 1}}
        for i, value in enumerate(["yes", "yes", "no", "no", "yes"])
    ]
    b = [
        {"turn_id": str(i), "prop_id": "p", "stance": value, "prov": {"pass": 2}}
        for i, value in enumerate(["yes", "no", "no", "no"])
    ]
    packets.write_jsonl(tmp_path / "a.jsonl", a)
    result = agree.compare(
        tmp_path / "a.jsonl",
        b,
        unit="turn_id",
        item_key="prop_id",
        categorical_fields=("stance",),
        output_dir=tmp_path / "agreement",
    )
    assert (result["agreed"], result["disputed"], result["exact"]) == (3, 2, 0.6)
    assert result["categorical"]["stance"] == {"n": 4, "exact": 0.75, "kappa": 0.5}
    primary = packets.read_jsonl(tmp_path / "agreement/primary.jsonl")
    assert primary[0]["agreement_prov"] == [{"pass": 1}, {"pass": 2}]
    assert len(packets.read_jsonl(tmp_path / "agreement/disputed.jsonl")) == 2


def test_agreement_duplicates_missing_fields_and_undefined_kappa():
    row = {"seg_id": "s", "label": "x"}
    assert agree.compare([row], [row])["categorical"]["label"]["kappa"] is None
    assert agree.compare([], [])["exact"] is None
    assert agree.compare([row, row], [row])["disputes"][0]["reason"] == "duplicate_key"
    result = agree.compare([row], [row], categorical_fields=("stance",))
    assert result["disputes"][0]["reason"] == "missing_categorical_field"


def test_supported_schema_constraints():
    schema = {
        "$defs": {"value": {"type": "integer", "minimum": 1}},
        "type": "object",
        "properties": {"v": {"$ref": "#/$defs/value"}},
        "required": ["v"],
        "additionalProperties": False,
    }
    check_schema(schema)
    assert not schema_errors({"v": 1}, schema)
    assert schema_errors({"v": 0}, schema)
    assert schema_errors({"v": True}, schema)
    assert schema_errors({"v": 1, "unknown": 2}, schema)
    with pytest.raises(ValueError, match="Unsupported"):
        check_schema({"type": "string", "format": "email"})
