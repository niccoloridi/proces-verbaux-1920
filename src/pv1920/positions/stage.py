"""Stage `positions`: load the registry (stance events / KG are added by later tasks)."""
from pv1920.positions.registry import load_into_db


def run() -> dict:
    return {"stage": "positions", **load_into_db()}
