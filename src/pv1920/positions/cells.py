"""Observed cells: latest chronological stance, preserving changes and alternatives."""

from collections import defaultdict

from .events import event_order

LAYERS = {
    "votes-only": {"vote"},
    "primary": {"primary", "vote"},
    "+disputed": {"primary", "disputed", "vote"},
}


def select_events(events, layer="primary"):
    if layer not in LAYERS:
        raise ValueError(f"Unknown layer: {layer}")
    return [r for r in events if r["layer"] in LAYERS[layer]]


def build_cells(events, members, *, layer="primary", meetings=None, prop_ids=None):
    groups = defaultdict(list)
    for row in select_events(events, layer):
        if row["person_id"] not in members:
            continue
        if meetings is not None and row["meeting"] not in meetings:
            continue
        if prop_ids is not None and row["prop_id"] not in prop_ids:
            continue
        groups[row["person_id"], row["prop_id"]].append(row)
    cells = []
    for (person, prop), rows in sorted(groups.items()):
        rows.sort(key=event_order)
        latest = rows[-1]
        alternatives = [
            r for r in rows if r["seg_id"] == latest["seg_id"] and r["meeting"] == latest["meeting"]
        ]
        # Equal-time contradictory codings are unresolved, never an arbitrary last-write win.
        stances = {r.get("stance") for r in alternatives}
        stance = latest.get("stance") if len(stances) == 1 else "unclear"
        cells.append(
            {
                "person_id": person,
                "prop_id": prop,
                "stance": stance,
                "mixed": len({r.get("stance") for r in rows}) > 1,
                "n_events": len(rows),
                "ambiguous": len(stances) > 1,
                "layer": latest["layer"],
                "quote": latest.get("quote"),
                "seg_id": latest["seg_id"],
                "meeting": latest["meeting"],
                "timeline": rows,
            }
        )
    return cells


def relation(a, b):
    """Only explicit support/opposition contributes signed agreement; qualifiers stay visible."""
    signed = {"support", "oppose"}
    if a in signed and b in signed:
        return "agree" if a == b else "conflict"
    return "qualified"
