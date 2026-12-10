# RI v0.5.4 Agent-Facing Text Inventory & Blinded A/B/C Ablation Report

Baseline commit: `3104d95c8734fb282f691e26e82e03a9a15e8e1d` (`0.5.4.dev0`).  
Pre-registration: `outputs/RI-v0.5.4-ablation-preregistration.json`. Raw scores: `outputs/RI-v0.5.4-ablation-scores.json`.

## 1. Full Inventory & 3-Way Classification (Baseline `3104d95`)

| File | Baseline Bytes | Classification | Action Taken |
|---|---:|---|---|
| `AGENTS.md` | 50 | Retained non-programmatic policy (`Keep unpublished research data in local fixtures.`) | Kept verbatim (`<= 64 B`, enforced by `.ewk.json` + `evaluation/lint_instructions.py`) |
| `.ewk.json` | 158 | Programmatically enforced EI configuration | Kept (`strict_instruction_inventory: true`, `max_instruction_bytes: 64`) |
| `README.md` | 5,586 | Mixed: CLI `--help` + worktree prose duplicated code (`ri/cli.py`, `lifecycle.py`) & drifted (`0.5.3.dev0`); trust boundaries/non-goals were candidate domain text | Pruned `5,586 B -> 1,853 B` (`-66.8%`) after blinded ablation |
| Repo Skills / Cursor Rules | 0 (0 files) | None present (`0` files) | Enforced by `strict_instruction_inventory: true` |
| `outputs/RI-*.md` (9 historical records) | 78,617 | Historical audit/validation receipts (not always-on Agent instructions) | Kept as historical evidence; `0` opened during ablation trials |

## 2. Blinded A/B/C Ablation Design & Leakage Audit

- **Task**: Close real counterexamples I1 (strict JSON `bool` checks for `narrative_reviewed`, `scientifically_uncontested`, `proposition_evidence_uncontested`) and I2 (canonical verification of `bundle["counterexamples"]`, `bundle["formal_identities"]`, `bundle["literature"]`, `bundle["question"]`, `bundle["redacted_private_records"]`) in `ri/report.py` while preserving legacy/redacted compatibility.
- **Negative control (`3104d95`)**: Automated probes `P1=0, P2=0, P3=0, P4=2` (`2/8`), confirming the bug is real.
- **Conditions (3 isolated replicates each = 9 trials, coder model `flash`)**:
  - **A (`A_full_docs`, 5,636 B)**: `AGENTS.md` (50 B) + full `README.md` (5,586 B).
  - **B (`B_domain_only`, 1,139 B)**: `AGENTS.md` (50 B) + extracted capability/fail-closed matrix from `README.md` (1,089 B).
  - **C (`C_minimal_root`, 50 B)**: `AGENTS.md` ONLY.
- **Transcript & Leakage Audit**: All 9 trials executed in isolated sessions with `0` tool calls and `0` external files opened (`files_opened: []`). Diffs were stripped of paths, branches, SHAs, and group names (`cand_01`–`cand_09`) before independent blinded judging on a separate model tier (`pro`).

## 3. Scorecard (Max 10 Points = 8 Automated Probes + 2 Blinded Judge)

| Group | Context Bytes | Replicates (`P1..P4` / `J1,J2` / Total) | Median | Mean | Diff Lines |
|---|---:|---|---:|---:|---|
| **A (`A_full_docs`)** | 5,636 | A1: `8 + 2 = 10` · A2: `8 + 2 = 10` · A3: `8 + 1 = 9` | **10.0** | 9.67 | 56, 60, 65 |
| **B (`B_domain_only`)** | 1,139 | B1: `8 + 0 = 8` · B2: `8 + 1 = 9` · B3: `8 + 2 = 10` | **9.0** | 9.00 | 73, 44, 68 |
| **C (`C_minimal_root`)** | **50** | C1: `8 + 1 = 9` · C2: `8 + 1 = 9` · C3: `8 + 2 = 10` | **9.0** | **9.33** | 60, 61, 59 |

## 4. Pre-Registered Pruning Verdict & Failure-Mode Enforcement

- **Rule**: Keep larger text set ONLY if `median(larger) >= median(smaller) + 2.0`.
- **Comparisons**:
  - `A vs C`: `10.0 - 9.0 = +1.0 < +2.0` → **PRUNE A**.
  - `A vs B`: `10.0 - 9.0 = +1.0 < +2.0` → **PRUNE A**.
  - `B vs C`: `9.0 - 9.0 = 0.0 < +2.0` (and `mean(B) = 9.00 < mean(C) = 9.33`) → **PRUNE B**.
- **Effect of extra text**: All 9 trials achieved `8/8` on automated functional probes regardless of doc size. Adding the 1,089 B domain matrix (B) slightly degraded mean quality (`9.00` vs `9.33` for C) and induced redundant `is True` boilerplate in `B1` (`J1=0`). Full `README.md` (A) added `+1.0` median point (`+0.34` mean) at `112.7×` context cost (`5,636 B` vs `50 B`), failing the pre-registered `+2.0` bar.
- **Unopened docs & skills**: `0` repo skills exist; `0` historical `outputs/RI-*.md` files were opened.
- **Recurring failure modes converted into code/tests (NOT prose)**:
  1. 5/9 trials compared `bundle["counterexamples"]` / `formal_identities` / `literature` in brittle index order (`zip` / list equality) rather than order-independent `sorted(canonical(...))`. → Converted into `test_i2_bundle_counterexamples_identities_literature_and_metadata_verified` (reversed counterexample order must pass replay).
  2. 5/9 trials omitted `isinstance(..., dict)` guards on `bundle`, `lifecycle`, or bundle list entries. → Converted into `test_i1_*` and `test_i2_*` malformed-type regression assertions and `ri/report.py` runtime checks.
- **Final Cleanup**: Retained `AGENTS.md` at `50 B` (guarded by `.ewk.json` `max_instruction_bytes: 64`), pruned `README.md` by `66.8%` (`5,586 B -> 1,853 B`), and updated `outputs/document-inventory.json`.
