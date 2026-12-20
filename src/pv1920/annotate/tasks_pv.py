"""Edition annotation tasks (codebooks in data/curated/codebook; registered here)."""
from .tasks import PACKAGE, Task, register

register(Task("propositions_s1", "terra", PACKAGE / "prompts/propositions_s1.md",
              PACKAGE / "schemas/propositions_s1.json", unit="meeting", passes=1,
              references={"prop_id": "", "parent_id": "", "addressed_in": "segment"}))


def _with_registry(packet: dict) -> dict:
    from pv1920.positions.registry import meeting_slice
    return {**packet, "registry": meeting_slice(packet["meeting"]["n"])}


_STANCE_REFS = {"context_seg_id": "segment"}
register(Task("stances_a", "luna", PACKAGE / "prompts/stances.md", PACKAGE / "schemas/stances.json",
              unit="meeting", passes=1, references=_STANCE_REFS, augment=_with_registry))
register(Task("stances_b", "terra", PACKAGE / "prompts/stances.md", PACKAGE / "schemas/stances.json",
              unit="meeting", passes=1, references=_STANCE_REFS, augment=_with_registry))


def _with_vocabulary(packet: dict) -> dict:
    import yaml

    from pv1920 import paths
    th = yaml.safe_load((paths.CURATED / "thesaurus.yaml").read_text())["concepts"]
    vocab = [{"id": c["id"], "fr": c["pref_fr"], "en": c["pref_en"],
              "alt": (c.get("alt_fr") or [])[:4] + (c.get("alt_en") or [])[:4],
              "note": (c.get("scope_note_en") or "")[:160], "parents": c.get("broader", [])}
             for c in th if c["type"] != "theme"]
    # vocabulary first: identical request prefix across calls → provider prompt caching
    return {"vocabulary": vocab, **packet}


register(Task("concept_tags", "terra", PACKAGE / "prompts/concept_tags.md", PACKAGE / "schemas/concept_tags.json",
              unit="meeting", passes=1, flatten_field="concepts", references={"concept": "concept"},
              augment=_with_vocabulary))

register(Task("concept_tags_luna", "luna", PACKAGE / "prompts/concept_tags.md", PACKAGE / "schemas/concept_tags.json",
              unit="segment", passes=1, flatten_field="concepts", references={"concept": "concept"},
              augment=_with_vocabulary))
