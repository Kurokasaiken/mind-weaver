# Carryover Brief Schema

Plain Markdown, pasted verbatim as the opening message of the resumed
conversation. Small enough to paste at every reseed.

## Fields

- `brief_version` — schema version for compatibility.
- `debate_id` — stable identity of the debate being continued.
- `turn_index` — monotonic last completed turn; resume point.
- `grounding_digest` — hash of the ledger + only the irreducible binding
  claims (not the full ledger).
- `artifact_refs[]` — {sha256, role, one-line summary} per live revision;
  NO inline bodies. The provider treats them as pointers.
- `objections[]` — every objection still relevant: {id, status, claim,
  claim_digest, disposition_ref}. `status` is a closed enum:
  {open, dispositioned}; any other value is rejected at parse.
  `claim` is the compact canonical text of the objection — required for
  open objections (the receiver must know what is contested);
  `claim_digest` is integrity identity (see I4). disposition_ref is
  present iff status=dispositioned and targets a journal_tail entry_id.
  Closed history is carried, not dropped.
- `journal_tail` — compressed entries {entry_id, turn, actor, claim_hash,
  verdict} covering BOTH (a) the last N turns AND (b) every turn that a
  live disposition_ref targets — the window never evicts a referenced
  entry. entry_id is unique within the brief.
- `electorate_state` — seated providers, quorum rule, recusals.
- `reseed_cause` — typed enum {context_limit | dead_url}; no other trigger.
- `next_action` — the single pending step for the receiving provider.

## Invariants (machine-verifiable, orchestrator-side)

- I1a (intra-brief): every disposition_ref targets an entry_id present in
  THIS brief's journal_tail. Self-contained; checked by shape.
- I1b (external, pre-emission): every artifact sha256 resolves against
  the artifact store the ORCHESTRATOR holds — verified before the brief
  is written. The receiving provider is never asked to resolve hashes.
- I2: disposition_ref present iff status=dispositioned; claim present
  and non-empty iff status=open; status outside {open, dispositioned}
  fails parsing — all checkable by shape.
- I3: the brief parses and is rewritten each hop — append-only lives in
  the run journal, never in the brief.
- I4 (WITNESS-11 fix): for every objection entry, claim_digest ==
  sha256(canonical(claim)) — canonical = lowercased, whitespace-collapsed
  claim text. Verified by the orchestrator pre-emission.

## Conventions (orchestrator discipline, not mechanically verifiable)

- IDs stable across hops; hashes are content identity.
- Grounding digest covers what is actually binding.
- journal_tail sizing: N recent + all referenced entries.

## Rejected or amended design options

- "All sections mandatory" — empty-section transport contradicts size.
- "Inline artifact bodies / full grounding text" — defeats size.
- "Literal append-only brief" — incoherent: each hop rewrites it.
- "Provider-side hash resolution" (r001 I1) — impossible; resolvability
  is orchestrator-side.
- "IDs stable" as machine invariant — demoted to convention.
- objections[] open-only (r002) — dropped lifecycle; now carried.
- Unspecified disposition_ref target (r003) — entry_id added.
- Sliding window evicting referenced dispositions (r004) — tail covers
  all live disposition_ref targets.
- I1 conflating intra-brief vs external resolution (r005) — split I1a/I1b.
- claim_digest alone for open objections (r006) — claim text required.
- Undeclared status enum (r007) — status is now a closed enum.
- claim_digest unbound to claim (r008) — I4 added.
