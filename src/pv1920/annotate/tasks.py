"""Extensible task registry; real codebooks can be registered without runner edits."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .engines import MODELS
from .schema import check_schema, parse_json

PACKAGE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Task:
    id: str
    engine: str
    prompt_file: Path
    schema_file: Path
    unit: str = "segment"
    passes: int = 1
    # A nested list such as smoke_terms.items[].terms[] becomes one evidenced row per term.
    flatten_field: str | None = None
    references: dict[str, str] = field(default_factory=dict)
    # Optional per-unit packet enrichment (e.g. the registry slice a meeting is coded against).
    augment: Callable[[dict], dict] | None = None

    def load(self) -> tuple[str, dict]:
        if self.engine not in MODELS or self.unit not in {"segment", "meeting"} or self.passes < 1:
            raise ValueError(f"Invalid task definition: {self.id}")
        prompt = self.prompt_file.read_text(encoding="utf-8")
        schema = parse_json(self.schema_file.read_text(encoding="utf-8"))
        check_schema(schema)
        return prompt, schema


REGISTRY: dict[str, Task] = {}


def register(task: Task) -> None:
    import re

    if not re.fullmatch(r"[A-Za-z0-9_-]+", task.id):
        raise ValueError("Task ID must contain only letters, digits, underscores and hyphens")
    if task.id in REGISTRY:
        raise ValueError(f"Task already registered: {task.id}")
    task.load()
    REGISTRY[task.id] = task


def get(task_id: str) -> Task:
    try:
        return REGISTRY[task_id]
    except KeyError as exc:
        raise ValueError(f"Unknown annotation task: {task_id}") from exc


register(
    Task(
        "smoke_terms",
        "luna",
        PACKAGE / "prompts/smoke_terms.md",
        PACKAGE / "schemas/smoke_terms.json",
        flatten_field="terms",
    )
)
