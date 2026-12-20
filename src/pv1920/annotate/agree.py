"""Two-pass agreement with explicit missing/duplicate-item disputes."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

from .cache import dumps
from .packets import read_jsonl, write_json, write_jsonl


def _read(rows: Path | str | Iterable[dict]) -> list[dict]:
    return read_jsonl(Path(rows)) if isinstance(rows, Path | str) else list(rows)


def compare(
    pass_a: Path | str | Iterable[dict],
    pass_b: Path | str | Iterable[dict],
    *,
    unit: str = "seg_id",
    item_key: str = "label",
    categorical_fields: tuple[str, ...] = ("label",),
    output_dir: Path | None = None,
) -> dict:
    """κ uses shared, unique keys; exact agreement uses the union, including missing keys.

    Missing categorical values and duplicated keys always go to dispute. κ is None
    when undefined (no pairs or constant identical ratings).
    """
    if not categorical_fields:
        raise ValueError("Specify at least one categorical field")
    a, b = defaultdict(list), defaultdict(list)
    for source, target in ((pass_a, a), (pass_b, b)):
        for row in _read(source):
            target[(dumps(row[unit]), dumps(row[item_key]))].append(row)
    primary, disputed, paired = [], [], []
    keys = sorted(a.keys() | b.keys())
    for key in keys:
        left, right = a[key], b[key]
        reason = None
        if not left or not right:
            reason = "missing_in_pass"
        elif len(left) != 1 or len(right) != 1:
            reason = "duplicate_key"
        elif any(field not in left[0] or field not in right[0] for field in categorical_fields):
            reason = "missing_categorical_field"
        else:
            paired.append((left[0], right[0]))
            if any(left[0][field] != right[0][field] for field in categorical_fields):
                reason = "categorical_disagreement"
        if reason:
            disputed.append(
                {
                    "unit": (left or right)[0][unit],
                    "item_key": (left or right)[0][item_key],
                    "reason": reason,
                    "pass_a": left,
                    "pass_b": right,
                    "layer": "disputed",
                }
            )
        else:
            row = dict(left[0])
            row.update(layer="primary", agreement_prov=[left[0].get("prov"), right[0].get("prov")])
            primary.append(row)
    metrics = {}
    for field in categorical_fields:
        n = len(paired)
        left = Counter(dumps(x[field]) for x, _ in paired)
        right = Counter(dumps(y[field]) for _, y in paired)
        observed = sum(dumps(x[field]) == dumps(y[field]) for x, y in paired) / n if n else None
        expected = sum(left[k] * right[k] for k in left.keys() | right.keys()) / n**2 if n else None
        metrics[field] = {
            "n": n,
            "exact": observed,
            "kappa": (observed - expected) / (1 - expected) if n and expected < 1 else None,
        }
    summary = {
        "items": len(keys),
        "shared_unique": len(paired),
        "agreed": len(primary),
        "disputed": len(disputed),
        "exact": len(primary) / len(keys) if keys else None,
        "categorical": metrics,
    }
    if output_dir is not None:
        output_dir = Path(output_dir)
        write_jsonl(output_dir / "primary.jsonl", primary)
        write_jsonl(output_dir / "disputed.jsonl", disputed)
        write_json(output_dir / "agreement.json", summary)
    return summary | {"primary": primary, "disputes": disputed}


run = compare
