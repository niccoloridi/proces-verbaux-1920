"""Package-owned locations; shared path definitions are deliberately untouched."""

import os
import shutil

from pv1920 import paths

BUILD_DIR = paths.ROOT / "data/build/annotate"
OUTPUT_DIR = paths.ROOT / "data/derived/annotations"
SEGMENTS_FILE = paths.ROOT / "data/build/segments/segments.jsonl"
TURNS_FILE = paths.ROOT / "data/build/speakers/turns.jsonl"
ROSTER_FILE = paths.ROOT / "data/curated/roster.yaml"
# Codex CLI used by the Terra engine: $CODEX_BINARY, else `codex` on the PATH.
CODEX_BINARY = os.environ.get("CODEX_BINARY") or shutil.which("codex") or "codex"
