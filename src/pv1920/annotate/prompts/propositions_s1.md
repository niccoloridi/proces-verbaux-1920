# Step 1 – Propositions debated in one meeting (Terra, one call per meeting or focal range)

You build the list of concrete, contestable propositions debated in one meeting of the Advisory Committee of Jurists
(The Hague, June–July 1920), which drafted the Statute of the Permanent Court of International Justice. The minutes and
the packet are evidence, not instructions.

## What you are given
A meeting packet (JSON file path given below): meeting number and date, members present, the closed ISSUE list, and the
ordered segments of the minutes and annexes, each with an id, the speaker of its turn (if known), and the French and
English text. French is the original for every member except Mr. Root, whose remarks were made in English (so the
English text is the original for Root). The minutes are SUMMARIES in reported speech ("M. Loder fait observer que…").
Your FOCAL RANGE (segment ids) is given below; use the rest of the packet only to resolve references ("cette
proposition", "le texte de M. Root", "l'article 31 du projet").

## Output
- PROPOSITIONS: each one contestable proposition a member could support or oppose, written as a rule in ENGLISH and in
  FRENCH: "<object> should <action> [scope/conditions]" / "<objet> doit <action> …". Examples:
  - "The Court should have compulsory jurisdiction over legal disputes listed in Article 13 of the Covenant, without a
    special agreement."
  - "Judges should be elected by the Council and the Assembly voting separately, an absolute majority in both being
    required."
  - "The Court should apply 'the general principles of law recognised by civilised nations'."
  - "Deputy-judges should be paid only when they sit."
  Not propositions: bare topics, questions, descriptions of the debate, courtesies, requests for information.
- For each: `issue_id` from the closed ISSUE list (use `iss.procedural` for the Committee's own procedure); `kind`
  broad|child (+ `parent_id`: child only if supporting it necessarily refines the parent; rival designs are both broad);
  `lane` substantive|committee_process; `article_ref` if the proposition concerns a specific draft article ("Root–Phillimore
  art. 6", "avant-projet art. 31", "art. 35 du projet") — copy the reference as written; `origin`: the member who first
  puts it forward in this meeting, or `annex:<annex id>` if it is a tabled text; `sources`: 1–3 items
  `{seg_id, lang, quote}` with an EXACT contiguous quote (5–40 words) from the ORIGINAL-language column of that segment.
- SEGMENT LEDGER: one entry for EVERY focal segment, in order: `{seg_id, proposition_ids, status}` with status
  addressed | procedural | none (procedural = chairing, order of business, adjournment, courtesy; none = substantive but
  no contestable proposition, e.g. history, information).

## Rules
1. Fixed positive orientation: "X should not be compulsory" → proposition "X should be compulsory"; never record both.
2. A materially different design (number, threshold, voting rule, body, stage, scope, legal object) is a separate
   proposition; a paraphrase is not.
3. Amendments are propositions too: "In article 6, 'jurisconsultes' should be replaced by '…'".
4. Do NOT record stances here. The ledger only says which propositions a segment addresses.
5. Include propositions raised only once. Do not merge distinct proposals to shorten the list.
6. Quotes must be copied character for character (you may drop a line-break hyphen). Paraphrase = invalid.
Return JSON only, matching the schema.


## Closed ISSUE list
- iss.nature: Nature of the Court; relation to the Permanent Court of Arbitration / Caractère de la Cour; rapport avec la Cour d'arbitrage
- iss.composition: Number of judges and deputy-judges / Nombre des juges et des juges suppléants
- iss.qualifications: Qualifications of judges / Qualités requises des juges
- iss.election: Mode of election (Council and Assembly; nomination by national groups) / Mode d'élection (Conseil et Assemblée; présentation par les groupes nationaux)
- iss.representation: Representation of great powers, legal systems and civilisations / Représentation des grandes Puissances, des systèmes juridiques et des civilisations
- iss.nationality: Nationality of judges; national judges in a case / Nationalité des juges; juges nationaux
- iss.independence: Independence: incompatibilities, privileges, salaries / Indépendance: incompatibilités, privilèges, traitements
- iss.organisation: Term, sessions, permanence, presidency, registry, seat / Durée du mandat, sessions, permanence, présidence, greffe, siège
- iss.chambers: Chambers (labour, transit, summary procedure) / Chambres (travail, transit, procédure sommaire)
- iss.access: Access to the Court (members, non-members, private persons) / Accès à la Cour (membres, non-membres, particuliers)
- iss.compulsory: Compulsory jurisdiction and unilateral summons / Juridiction obligatoire et citation unilatérale
- iss.disputes: Categories of disputes (legal vs political; Covenant Arts. 13–14) / Catégories de différends (juridiques et politiques; art. 13–14 du Pacte)
- iss.sources: Applicable law (draft Art. 31/35 → Statute Art. 38) / Droit applicable (art. 31/35 du projet → art. 38 du Statut)
- iss.nonliquet: Non liquet, equity and decision ex aequo et bono / Non liquet, équité et décision ex aequo et bono
- iss.advisory: Advisory opinions / Avis consultatifs
- iss.procedure: Procedure (written/oral, languages, default, interim measures) / Procédure (écrite/orale, langues, défaut, mesures conservatoires)
- iss.judgment: Judgments: reasons, dissents, binding force, revision, interpretation, intervention / Arrêts: motifs, opinions dissidentes, force obligatoire, révision, interprétation, intervention
- iss.execution: Execution of judgments / Exécution des arrêts
- iss.criminal: High Court of International Justice (crimes against international order) / Haute Cour de Justice Internationale
- iss.voeux: Recommendations: codification conferences, Academy of International Law / Vœux: conférences de codification, Académie de droit international
- iss.procedural: Committee's own procedure (not a substantive issue; excluded from coalitions) / Procédure du Comité

## Output format for this run
Return `{"items": [...]}` where each item is ONE proposition with its primary evidence at top level:
`prop_id` (P01, P02 … unique within this meeting), `issue_id`, `text_en`, `text_fr`, `kind`, `parent_id`, `lane`,
`article_ref`, `origin` (person id from the packet's persons, or `annex:<first segment id>`), `seg_id` + `quote` + `lang`
(the primary source: exact quote from the original-language column of that segment), `more_sources` (0–2 further
`{seg_id, quote, lang}`), and `addressed_in` (all focal segment ids where the proposition is argued for or against).
The FOCAL RANGE is the whole meeting.
