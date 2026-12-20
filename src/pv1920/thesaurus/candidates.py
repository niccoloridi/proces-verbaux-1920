"""Deterministic bilingual candidate harvest; printed node identifiers remain stable."""

import re
import unicodedata

STATES = [
    ("Allemagne", "Germany"),
    ("Autriche", "Austria"),
    ("Belgique", "Belgium"),
    ("Brésil", "Brazil"),
    ("Chine", "China"),
    ("Danemark", "Denmark"),
    ("Espagne", "Spain"),
    ("États-Unis", "United States"),
    ("France", "France"),
    ("Grande-Bretagne", "Great Britain"),
    ("Grèce", "Greece"),
    ("Italie", "Italy"),
    ("Japon", "Japan"),
    ("Norvège", "Norway"),
    ("Pays-Bas", "Netherlands"),
    ("Portugal", "Portugal"),
    ("Russie", "Russia"),
    ("Suède", "Sweden"),
    ("Suisse", "Switzerland"),
    ("Finlande", "Finland"),
    ("Serbie", "Serbia"),
    ("Pologne", "Poland"),
    ("Roumanie", "Romania"),
    ("Argentine", "Argentina"),
    ("Chili", "Chile"),
    ("Perse", "Persia"),
    ("Turquie", "Turkey"),
    ("Canada", "Canada"),
    ("Australie", "Australia"),
    ("Afrique du Sud", "South Africa"),
]


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")


def labels(c):
    return list(
        dict.fromkeys(
            x for x in [c.get("pref_fr"), c.get("pref_en"), *c.get("alt_fr", []), *c.get("alt_en", [])] if x
        )
    )


def harvest(tree, issues, persons):
    by_id = {n["id"]: n for n in tree}
    candidates = []
    for node in tree:
        fr, en = node.get("label_fr") or "", node.get("label_en") or ""
        parent = by_id.get(node.get("parent"))
        c = {
            "id": node["id"],
            "type": "person"
            if not parent
            and (
                re.search(r"(?:,?\s)(?:M\.?|Mr\.?|Sir|Lord|Baron|Chancellor)\b", fr + " " + en)
                or fr in ("Bryan", "Ihering", "Schuurman")
            )
            else "concept",
            "pref_fr": fr,
            "pref_en": en,
            "alt_fr": [],
            "alt_en": [],
            "printed": [node["id"]],
            "pages": node.get("pages", []),
            "printed_parent": node.get("parent"),
            "related": node.get("see", []),
        }
        if parent:
            for lang in ("fr", "en"):
                short = c[f"pref_{lang}"]
                heading = parent.get(f"label_{lang}") or ""
                if short and heading:
                    c[f"alt_{lang}"].append(short)
                    c[f"pref_{lang}"] = f"{heading} : {short}"
        if node["id"] == "t.competence-de-la-cour.obligatoire":
            c.update(pref_fr="Juridiction obligatoire", pref_en="Compulsory jurisdiction")
            c["alt_fr"] += ["Compétence obligatoire", "Compétence de la Cour : obligatoire"]
        if node["id"] == "t.suppleants":
            c["alt_fr"].append("Juges suppléants")
            c["alt_en"] += ["Deputy judges", "Deputy-judges"]
        candidates.append(c)
    for person in persons:
        forms = [person["name"], *person.get("cue_keys", [])]
        printed = [
            n
            for n in tree
            if not n.get("parent")
            and any(
                fold(f) in fold(n.get("label_fr") or n.get("label_en") or "")
                for f in forms
                if len(f) > 3 and f not in ("PRESIDENT", "COMMITTEE")
            )
        ]
        for n in printed:
            by_candidate = next(c for c in candidates if c["id"] == n["id"])
            by_candidate["type"] = "person"
        candidates.append(
            {
                "id": f"person.{person['id']}",
                "type": "person",
                "pref_fr": person["name"],
                "pref_en": person["name"],
                "alt_fr": person.get("forms_fr", []),
                "alt_en": person.get("forms_en", []),
                "person_id": person["id"],
                "printed": [n["id"] for n in printed],
                "pages": sorted({p for n in printed for p in n["pages"]}),
            }
        )
    for fr, en in STATES:
        nodes = [
            n
            for n in tree
            if not n.get("parent")
            and any(fold(x) == fold(n.get(f"label_{lang}") or "") for lang, x in (("fr", fr), ("en", en)))
        ]
        for c in candidates:
            if c["id"] in {n["id"] for n in nodes}:
                c["type"] = "state"
        candidates.append(
            {
                "id": f"state.{slug(en)}",
                "type": "state",
                "pref_fr": fr,
                "pref_en": en,
                "printed": [n["id"] for n in nodes],
                "pages": sorted({p for n in nodes for p in n["pages"]}),
            }
        )
    for issue in issues:
        hints = {fold(h.split(":")[0]) for h in issue.get("index_hint", [])}
        nodes = [n for n in tree if fold(n.get("label_fr") or "") in hints]
        candidates.append(
            {
                "id": issue["id"],
                "type": "concept",
                "pref_fr": issue["label_fr"],
                "pref_en": issue["label_en"],
                "issues": [issue["id"]],
                "printed": [n["id"] for n in nodes],
                "pages": sorted({p for n in nodes for p in n["pages"]}),
            }
        )
    instruments = [
        (f"covenant-{i}", f"Article {i} du Pacte", f"Article {i} of the Covenant") for i in range(1, 27)
    ]
    instruments += [
        ("hague-1899", "Conventions de La Haye de 1899", "Hague Conventions 1899"),
        ("hague-1907", "Conventions de La Haye de 1907", "Hague Conventions 1907"),
        (
            "arbitral-justice-1907",
            "Projet de Cour de justice arbitrale de 1907",
            "1907 Court of Arbitral Justice project",
        ),
        ("five-power", "Projet des cinq Puissances", "Five-Power plan"),
        ("scandinavian", "Projet scandinave", "Scandinavian scheme"),
        ("root-phillimore", "Projet Root–Phillimore", "Root–Phillimore plan"),
    ]
    instrument_nodes = {
        "hague-1899": ["t.convention-de-la-haye-1899"],
        "hague-1907": ["t.convention-de-la-haye-1907"],
        "arbitral-justice-1907": ["t.projet-de-1907-cour-de-justice-arbitrale"],
        "five-power": ["t.neutres-projet-des-projet-des-cinq-puissances"],
        "scandinavian": ["t.scandinave-projet"],
        "root-phillimore": ["t.projet-rootphillimore", "t.rootphillimore-projet"],
    }
    for key, fr, en in instruments:
        linked = instrument_nodes.get(key, [n["id"] for n in tree if n.get("label_fr") == fr])
        linked = [nid for nid in linked if nid in by_id]
        for c in candidates:
            if c["id"] in linked:
                c["type"] = "instrument"
        candidates.append(
            {
                "id": f"instrument.{key}",
                "type": "instrument",
                "printed": linked,
                "pages": sorted({p for nid in linked for p in by_id[nid]["pages"]}),
                "pref_fr": fr,
                "pref_en": en,
                "alt_fr": [fr.replace("–", "—")],
                "alt_en": [en.replace("–", "—")],
            }
        )
    for c in candidates:
        c["labels"] = {lang: [c.get(f"pref_{lang}", ""), *c.get(f"alt_{lang}", [])] for lang in ("fr", "en")}
        c.setdefault("pages", [])
        c.setdefault("printed", [])
    return candidates
