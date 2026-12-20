"""The fifteen DESIGN §1 facets, with bilingual embedding seeds."""

FACETS = [
    (
        "nature",
        "Nature et établissement de la Cour",
        "Nature & establishment of the Court",
        ["Caractère de la Cour", "Cour permanente de justice internationale", "Establishment of the Court"],
    ),
    (
        "composition",
        "Composition et élection",
        "Composition & election",
        ["Nombre des juges", "Élection des juges suppléants", "Composition and election of judges"],
    ),
    (
        "judges",
        "Statut des juges",
        "Status of judges",
        [
            "Indépendance et nationalité des juges",
            "Traitements et incompatibilités",
            "Status and privileges of judges",
        ],
    ),
    (
        "organisation",
        "Organisation et fonctionnement",
        "Organisation & functioning",
        ["Siège greffe présidence sessions", "Organisation de la Cour", "Registry seat presidency sessions"],
    ),
    (
        "jurisdiction",
        "Accès et compétence",
        "Access & jurisdiction",
        [
            "Juridiction obligatoire",
            "Compétence de la Cour",
            "Compulsory jurisdiction and access to the Court",
        ],
    ),
    (
        "law",
        "Droit applicable",
        "Applicable law",
        [
            "Principes généraux du droit",
            "Coutume équité non liquet",
            "Applicable law custom and general principles",
        ],
    ),
    (
        "procedure",
        "Procédure",
        "Procedure",
        [
            "Procédure écrite et orale",
            "Citation unilatérale preuves langues",
            "Procedure evidence and interim measures",
        ],
    ),
    (
        "judgments",
        "Arrêts et leurs effets",
        "Judgments & their effects",
        [
            "Arrêts motivation révision exécution",
            "Opinions dissidentes",
            "Judgments binding force and revision",
        ],
    ),
    (
        "advisory",
        "Avis consultatifs",
        "Advisory opinions",
        [
            "Avis consultatifs de la Cour",
            "Questions consultatives",
            "Advisory opinions and advisory jurisdiction",
        ],
    ),
    (
        "league",
        "Relations avec la Société des Nations",
        "Relations with the League",
        ["Conseil Assemblée Pacte", "Société des Nations", "League of Nations Council Assembly Covenant"],
    ),
    (
        "precedents",
        "Précédents et projets antérieurs",
        "Precedents & earlier plans",
        [
            "Conventions de La Haye de 1899 et 1907",
            "Projets Root Phillimore scandinave cinq puissances",
            "Earlier plans Hague Conventions and Court of Arbitral Justice",
        ],
    ),
    (
        "international",
        "Organisation internationale de la justice",
        "International organisation of justice",
        [
            "Haute Cour Académie de droit international codification",
            "Organisation internationale de la justice",
            "High Court Academy of International Law and codification",
        ],
    ),
    (
        "persons",
        "Personnes",
        "Persons",
        ["Membres du Comité consultatif de juristes", "Persons and Committee members"],
    ),
    ("states", "États", "States", ["États et nationalités", "States countries and nationalities"]),
    (
        "committee",
        "Travaux du Comité",
        "The Committee's own work",
        [
            "Ordre du jour procès-verbaux Comité",
            "Règles de procédure du Comité",
            "Committee agenda minutes and work",
        ],
    ),
]


def concepts():
    return [
        {
            "id": f"facet.{key}",
            "type": "theme",
            "pref_fr": fr,
            "pref_en": en,
            "seeds": [fr, en, *seeds],
            "is_facet": True,
        }
        for key, fr, en, seeds in FACETS
    ]
