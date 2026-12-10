# RI v0.5.4 Performance, Footprint, Mutation Checks & Formal Invariants

## 1. Performance Optimization (`ri/discovery.py`, `ri/report.py`)

Eliminated `O(N^2)` state derivation scans, repeated per-hypothesis sorting, per-assessment SQLite lookups in `claim()`, redundant double `prop_states` evaluation in `_public_projection_in_tx` / `export_bundle` / `replay_research_package`, and `O(D * N)` Kleene transitive closure loops (replaced by `O(N + E)` reverse-edge BFS).

- **Synthetic stress benchmark** (`3,400` ledger records: `20` hypotheses × `30` propositions + `1,000` observations):
  - Baseline `3104d95`: `823.92 ms` (`prop 223.71 ms + claim 600.21 ms`)
  - Optimized: **`60.19 ms`** (`prop 18.93 ms + claim 41.26 ms`) → **`13.7×` speedup** (and `~20×` in export/projection/replay paths where `prop_states` is now passed directly instead of recomputed).

## 2. Footprint Reduction Without Functional Regression

- Pruned `README.md` from `5,586 B` to `1,853 B` (`-66.8%`), removing code-duplicating CLI `--help` text, outdated `0.5.3.dev0` metadata, and duplicated git worktree prose.
- Kept always-on instruction root `AGENTS.md` at `50 B` (enforced by `.ewk.json` `max_instruction_bytes: 64` + `strict_instruction_inventory: true`).
- Cleaned stale untracked local `work/` debris (`work/scratch`, duplicate root helper scripts, old temporary SQLite ledgers) while preserving EI evidence receipts and pinned EI tooling.

## 3. Formal Invariants & Counterexamples (I1–I6)

| ID | Implicit Invariant | Result | Proof / Counterexample & Enforcement |
|---|---|---|---|
| **I1** | Unreviewed prose flags (`narrative_reviewed`, `scientifically_uncontested`) must never be truthy; `proposition_evidence_uncontested` must be a strict boolean. | **Counterexample found & fixed** | On `3104d95`, `lc.get(...) is True` accepted JSON `1` or `"true"` (`bool(1) == True` while `1 is True == False`). Fixed in `ri/report.py` with `type(x) is bool`; locked by `test_i1_*` + mutant `i1-strict-bool-narrative`. |
| **I2** | `replay_research_package` (`SCORE_REPLAY_VERIFIED`) must cryptographically bind all exported bundle sections to `records.json` and `manifest`. | **Counterexample found & fixed** | On `3104d95`, deleting/tampering `bundle["counterexamples"]`, `bundle["formal_identities"]`, `bundle["literature"]`, `bundle["question"]`, or `bundle["redacted_private_records"]` and recomputing `bundle_sha256` bypassed replay verification. Fixed with order-independent `sorted(canonical(...))` + strict type checks in `ri/report.py`; locked by `test_i2_*` + mutant `i2-bundle-counterexamples-integrity`. |
| **I3** | Redacting private oppositions/counterexamples/revisions is monotone on the lifecycle & evidence status lattices (`ACTIVE <= CONTESTED <= SUPERSEDED`; visible `CONTESTED` implies authoritative `CONTESTED`). | **Proven & fuzz-verified** | Every opposition/counterexample/revision adds non-decreasing elements to `oppositions`, `unresolved_counterexamples`, and `superseded_by`; verified across 25 randomized ledger redaction trials in `test_i3_monotonicity_under_random_redaction`. |
| **I4** | Reverse-edge BFS in `_public_projection_in_tx` computes the exact least fixed point of the transitive private-reference exclusion operator `T(S) = S ∪ {u | ∃v ∈ S, (u,v) ∈ E}`. | **Proven & fuzz-verified** | Standard Kleene/Knaster–Tarski least fixed point equivalence on finite directed graphs (including cycles); verified across 20 randomized directed cyclic graphs in `test_i4_i5_*`. |
| **I5** | Indexed `O(N)` opposition classification (`_index_verified_oppositions`) partitions verified oppositions per hypothesis into disjoint `direct ⊔ related` identically to the `O(N^2)` reference scan, with `unresolved ⊆ direct`. | **Proven & fuzz-verified** | Exact equivalence and disjointness/coverage assertions verified in `test_i4_i5_*`. |
| **I6** | Canonical JSON serialization and scalar validators reject non-finite floats (`NaN`, `±Inf`), duplicate JSON object keys, and Python `bool`-as-`int` subclass coercion (`isinstance(True, int)`). | **Proven & verified** | `allow_nan=False`, duplicate-key `object_pairs_hook`, and `type(v) is bool` guards verified in `test_i6_canonical_and_scalar_contracts`. |

## 4. Executable Correctness & Mutation Gate

All historical defect closures (`F48`–`F88`) plus newly discovered counterexamples (`I1`, `I2`) and recurring ablation failure modes are enforced by unit tests and **`30/30` killed mutants** in `evaluation/campaign_mutations.py`.
