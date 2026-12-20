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
