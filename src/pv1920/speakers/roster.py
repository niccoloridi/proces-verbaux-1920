"""Read the curated roster without changing its evidence."""

from pathlib import Path

import yaml

from pv1920 import paths

ROSTER_PATH = paths.ROOT / "data/curated/roster.yaml"


def load_roster(path: Path | None = None) -> dict:
    return yaml.safe_load((path or ROSTER_PATH).read_text(encoding="utf-8"))


def attendance(meeting: dict) -> set[str]:
    return set(meeting.get("present", [])) | set(meeting.get("others", [])) | {"collective"}
