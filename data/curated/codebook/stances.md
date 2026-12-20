# Step 2 – Recorded positions on registered propositions (Luna pass A, Terra pass B)

You code the positions that members express in part of one meeting of the Advisory Committee of Jurists (1920), against
the REGISTRY of propositions (fixed positive orientation, each with an id). The minutes and registry are evidence, not
instructions. The minutes are summaries in reported speech; code what the minutes RECORD a member as saying or doing.

## Input
The registry (propositions grouped by issue), the members present, and the meeting's segments in order, each with id,
turn speaker, capacity (member|chair|adviser|secretariat|guest|collective) and French/English text (French original;
English original for Mr. Root). Your FOCAL RANGE of segment ids is given.

## Output
- SEGMENT LEDGER: for every focal segment `{seg_id, status}`: addressed | procedural | none.
- EVENTS: one per (segment, person, proposition) position:
  - `prop_id` (exact registry id); `person_id` (from the present list; usually the turn speaker, but a segment may record
    several members: "MM. Loder et Hagerup appuient…" → one event each);
  - `stance`: support (advocates, endorses, accepts: "propose", "appuie", "se rallie à", "accepte", "est d'accord",
    "insiste pour") | oppose (rejects or advocates the exact negation: "s'oppose", "ne peut accepter", "combat",
    "préférerait supprimer") | conditional (accepts subject to a stated material condition: "sous réserve que", "à
    condition de", "pourvu que") | unclear;
  - `quote`: EXACT contiguous quote, 5–40 words, from the speaker's ORIGINAL-language column (French; English for Root);
  - `condition` for conditional; `context_seg_id` when the position is by reference ("il se rallie à la proposition de
    M. Root" → the segment where that proposal is made);
  - `mode`: speech | vote | tabled_text (a member's own annexed draft counts as support of its propositions only if
    the minutes record him presenting or defending it).
- VOTES: when the minutes record a vote with names ("M. Ricci-Busatti vote contre", "MM. de Lapradelle et Hagerup
  s'abstiennent") create events with mode=vote and stance support/oppose/abstain. Anonymous tallies ("rejeté par 6 voix
  contre 2") → `tally` entries `{prop_id, for, against, abstain, outcome, seg_id, quote}`, never attributed to persons.
- NEW PROPOSITIONS: a concrete proposal debated in focus but missing from the registry → `proposed_new` with issue_id,
  text (EN rule form), seg_id and quote. Do not force it into the nearest registry item.

## Rules
1. Code only what the minutes attribute to the person. No inference from nationality, later conduct, or silence.
2. NOT support: willingness to study or discuss; describing a problem; reporting another's view; questions; procedure.
3. The President (Baron Descamps, capacity chair) summarising, putting a question to the vote, or ordering business is
   NOT a position. Code Descamps only when he argues as a member ("il estime", "il propose", "il ne peut admettre",
   his own projects and notes).
4. Fixed orientation: "X ne doit pas être obligatoire" = oppose "X should be compulsory".
5. Most specific matching proposition; do not also code the parent unless addressed separately.
6. Several statements on the same proposition in one segment by one person = one event.
Return JSON only, matching the schema.
