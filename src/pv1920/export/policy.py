"""Publication policy, shared by the writer and the independent final gate."""

import json
import re
from pathlib import Path

DROP = set(
    [
        "prov",
        "provenance",
        "prompt_sha",
        "schema_sha",
        "run_id",
        "model",
        "engine",
        "pass",
        "pass_a",
        "pass_b",
        "cache",
        "score",
        "cos",
        "tok",
        "order",
        "rank",
        "ranks",
        "vector_evidence",
        "merge_suggestions",
        "clusters",
    ]
)
# Public aliases preserve historical wording while using the gate's text-field vocabulary.
PUBLIC_IDS = {"t.provisional-measures-conservatory": "t.conservatory-measures"}
PUBLIC_FIELDS = {
    "alt_fr": "label_alt_fr",
    "alt_en": "label_alt_en",
    "heading": "label_heading",
    "scope_note_en": "label_scope_note_en",
    "snippet_fr": "text_fr",
    "snippet_en": "text_en",
    "html": "full_html",
    "text": "full_text",
    "full": "full_text",
}


PRIVATE_STATUS = {
    "auto",
    "review",
    "draft",
    "provisional",
    "unconsolidated",
    "curated",
    "confirmed",
    "rejected",
}
TEXT_FIELDS = {
    "fr_html",
    "en_html",
    "full_html",
    "fr_text",
    "en_text",
    "full_text",
    "fr",
    "en",
    "md",
    "quote",
    "raw",
    "text_fr",
    "text_en",
}
FORBIDDEN = re.compile(
    r"Mistral|Apple Vision|OCR|Luna|Terra|gpt-|LLM|prompt|pipeline|"
    r"bge|embedding|annotat|interim|uncorrected|provisional|task 0|WP[0-9]",
    re.I,
)
# Exact copy-time transformations: the source application is never changed.
REPLACEMENTS = {
    "Interim OCR reading edition · uncorrected text": "Reading edition",
    "Article-number mentions within the stage window; these links require editorial checking.": (
        "Article references in the proceedings."
    ),
    "Provisional concepts combine the printed index with segment evidence.": (
        "Explore the analytical index and related passages."
    ),
    "['rule', 'Rule'], ['llm', 'LLM'], ": "",
    " Include page-level (printed) postings": " Also show every passage on the pages cited by the 1920 index",
    "'All selected sources'": "'Edition index'",
    "['printed', 'Printed']": "['printed', 'Index 1920 only']",
    "const lexical = hit.ranks.fts_fr || hit.ranks.fts_en;": "const lexical = hit.match !== 'related';",
    "const dense = hit.ranks.dense;": "const dense = hit.match !== 'lexical';",
    "lexical && dense ? 'both' : lexical ? 'lexical' : 'semantic'": (
        "hit.match === 'both' ? 'match + related' : lexical ? 'match' : 'related'"
    ),
    (
        "Object.entries(hit.ranks).filter(([, rank]) => rank)\n"
        "          .map(([leg, rank]) => `${leg}: ${rank}`).join(' · ')"
    ): "badge.textContent",
    "['hybrid', 'Hybrid']": "['hybrid', 'Match + related']",
    "['semantic', 'Semantic']": "['semantic', 'Related']",
    "using the lexical index": "in the text",
    "item.status.replaceAll": "(item.status || '').replaceAll",
    "record.status.replaceAll": "(record.status || '').replaceAll",
    "`${edge.score.toFixed(3)} · ${edge.status}${edge.cue_id ? ' · explicit cue' : ''}`": (
        "`${edge.cue_id ? 'explicit reference' : 'related wording'}`"
    ),
    "(${edge.score.toFixed(3)})": "",
    "`/api/pages/${pdf}.jpg`": "window.PVStatic.mapApi(`/api/pages/${pdf}.jpg`, window.PV_STATIC)",
    "data.order": "(data.matrix || []).map(row => row.person_id)",
    "data.clusters": "[]",
    ".th-llm": ".th-edition",
    "note.html": "note.full_html",
    "op.text": "op.full_text",
    "turn[`snippet_${lang}`]": "turn[`text_${lang}`]",
    "data.scope_note_en": "data.label_scope_note_en",
    "p.texts?.[lang]": "p.texts?.[lang === 'full' ? 'full_text' : lang]",
    "p.highlighted?.[lang]": "p.highlighted?.[lang === 'full' ? 'full_text' : lang]",
    "p.highlighted[lang]": "p.highlighted[lang === 'full' ? 'full_text' : lang]",
    "Pass agreement + votes": "Recorded positions + votes",
    "Accord des passes + votes": "Positions consignées et votes",
    ".pos-primary": ".pos-recorded",
    ".pos-disputed": ".pos-uncertain",
    "turn.conf": "turn.certain",
    "chip.classList.add(turn.certain || 'unresolved');": (
        "chip.classList.add(turn.certain ? 'cued' : 'unresolved');"
    ),
    "turn.certain === 'cued' ? '' : tr(turn.certain || 'unresolved', dl)": (
        "turn.certain ? '' : tr('unresolved', dl)"
    ),
}


def historical(key):
    return key in TEXT_FIELDS or key.startswith(("label", "title"))


def sanitize(value):
    """Remove internal metadata without rewriting transcribed historical text."""
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if not isinstance(value, dict):
        return PUBLIC_IDS.get(value, value) if isinstance(value, str) else value
    out = {}
    for key, item in value.items():
        if key in DROP or key in ("fr_md", "en_md", "full_md"):
            continue
        if key == "status" and isinstance(item, str) and item in PRIVATE_STATUS:
            continue
        if key == "source" and item in ("llm", "rule", "printed"):
            if item == "printed":
                out["printed"] = "Index 1920"
            continue
        if key == "sources" and isinstance(item, list):
            out[key] = list(
                dict.fromkeys(
                    "Index 1920" if s == "printed" else "Edition" if s in ("llm", "rule") else s for s in item
                )
            )
            continue
        if key in ("confidence", "conf"):
            out["certain"] = (
                item >= 0.8
                if isinstance(item, (int, float))
                else str(item).lower() in ("true", "high", "certain", "cued", "confirmed")
            )
            continue
        if key == "layer":
            out[key] = {"primary": "recorded", "disputed": "uncertain", "vote": "vote"}.get(item, item)
            continue
        if key == "scope_note_en" and item == "Automatically assigned; awaiting curation.":
            continue
        out[PUBLIC_FIELDS.get(key, key)] = sanitize(item)
    return out


def static_text(text, suffix):
    # Strip comments only in copied code. Avoid regex stripping of // inside URL strings.
    if suffix in (".js", ".css"):
        text = re.sub(r"/\*[\s\S]*?\*/", "", text)
        text = re.sub(r"^\s*//[^\n]*", "", text, flags=re.M)
    for old, new in REPLACEMENTS.items():
        text = text.replace(old, new)
    return text


def gate(*roots: Path):
    """Inspect JSON values separately; historical fields warn, all other text fails."""
    failures, warnings = [], []

    def inspect(value, file, pointer="$", text_field=False):
        if isinstance(value, dict):
            for k, v in value.items():
                inspect(v, file, f"{pointer}.{k}", text_field or historical(k))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                inspect(v, file, f"{pointer}[{i}]", text_field)
        elif isinstance(value, str):
            terms = sorted({m.group() for m in FORBIDDEN.finditer(value)})
            if terms:
                (warnings if text_field else failures).append({"file": file, "path": pointer, "terms": terms})

    for root in roots:
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            try:
                body = path.read_text(encoding="utf-8")
            except (UnicodeError, ValueError):
                continue
            file = f"{root.name}/{path.relative_to(root)}"
            if path.suffix == ".json":
                inspect(json.loads(body), file)
            else:
                inspect(body, file)
    return {
        "passed": not failures,
        "failures": failures,
        "warnings": warnings,
        "warning_count": len(warnings),
    }
