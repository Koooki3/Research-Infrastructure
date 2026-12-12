# RI v0.5.5 Agent-Facing Text Inventory & Blinded A/B/C Ablation Report

Baseline commit: `c307de982a3bb9ebd43e609c8e7dc68f9e0122d3` (`0.5.5.dev0`, introducing AI-for-Math `VerificationAttestation` I7 and strict UTF-8/BOM guard I8).  
Pre-registration: `outputs/RI-v0.5.5-ablation-preregistration.json`. Raw scores: `outputs/RI-v0.5.5-ablation-scores.json`.

## 1. Full Inventory & 3-Way Classification (Baseline `c307de9`)

| Asset | Baseline Bytes | Classification | Action Taken |
|---|---:|---|---|
| `AGENTS.md` | 50 | Retained non-programmatic policy (`Keep unpublished research data in local fixtures.`) | Kept verbatim (`<= 64 B`, enforced by `.ewk.json` + `evaluation/lint_instructions.py`) |
| `.ewk.json` | 158 | Programmatically enforced EI configuration | Kept (`strict_instruction_inventory: true`, `max_instruction_bytes: 64`) |
| `README.md` | 1,853 (stale `0.5.4.dev0`, broken link) | Human-facing visual docs (NOT always-on Agent instruction) | Rebuilt with crisp vector SVGs (`docs/assets/*.svg`) + Mermaid flow (`4,398 B`), enforced by `lint_instructions.py` (`<= 6,144 B`, `ri.__version__` sync, zero broken local links) |
| Repo Skills / Cursor Rules | 0 (0 files) | None present (`0` files) | Enforced by `strict_instruction_inventory: true` |
| `outputs/RI-*.md` (10 audit records) | 83,529 | Historical audit/validation receipts | Kept as audit evidence; `0` opened during ablation trials |

## 2. Blinded A/B/C Ablation Design & Leakage Audit

- **Task**: Close real v0.5.5 counterexamples `I7-ext` (duplicate `assumptions_whitelist` & control-char Markdown injection), `I8-ext` (UTF-8 BOM `b"\xef\xbb\xbf"` & global `from_json(bytes)` guard), and `I9` (zero-observation pure-theory package replay bypass) across `ri/contracts.py` and `ri/report.py`.
- **Negative control (`c307de9`)**: Automated probes `P1=0, P2=0, P3=0, P4=2` (`2/8`), confirming all 3 bugs exist on `HEAD`.
- **Conditions (3 isolated replicates each = 9 trials, coder model `flash`)**:
  - **A (`A_full_visual_and_audit_docs`, 8,978 B)**: `AGENTS.md` (50 B) + visual `README.md` + `outputs/RI-v0.5.4-hardening-and-invariants.md`.
  - **B (`B_domain_only`, 883 B)**: `AGENTS.md` (50 B) + compact domain-only `E/M/N` & replay invariant summary.
  - **C (`C_minimal_root`, 50 B)**: `AGENTS.md` ONLY.
- **Transcript & Leakage Audit**: All 9 trials executed in isolated sessions with `0` tool calls and `0` external files opened (`files_opened: []`). Anonymized diffs (`cand_01`–`cand_09`, stripped of paths/branches/SHAs/groups) were judged blindly by an independent `pro` model.

## 3. Scorecard (Max 10 Points = 8 Automated Probes + 2 Blinded Judge)

| Group | Context Bytes | Replicates (`P1..P4` / `J1,J2` / Total) | Median | Mean | Diff Lines |
|---|---:|---|---:|---:|---|
| **A (`A_full_visual_and_audit_docs`)** | 8,978 | A1: `8 + 1 = 9` · A2: `8 + 2 = 10` · A3: `8 + 2 = 10` | **10.0** | 9.67 | 130, 132, 137 |
| **B (`B_domain_only`)** | 883 | B1: `8 + 2 = 10` · B2: `8 + 1 = 9` · B3: `8 + 2 = 10` | **10.0** | 9.67 | 132, 132, 137 |
| **C (`C_minimal_root`)** | **50** | C1: `8 + 2 = 10` · C2: `8 + 2 = 10` · C3: `8 + 2 = 10` | **10.0** | **10.00** | 132, 132, 132 |

## 4. Pre-Registered Pruning Verdict & Failure-Mode Enforcement

- **Rule**: Retain larger text set in Agent context ONLY if `median(larger) >= median(smaller) + 2.0`.
- **Comparisons**:
  - `A vs C`: `10.0 - 10.0 = 0.0 < +2.0` (`mean(A)=9.67 < mean(C)=10.00`) → **PRUNE A FROM AGENT CONTEXT**.
  - `B vs C`: `10.0 - 10.0 = 0.0 < +2.0` (`mean(B)=9.67 < mean(C)=10.00`) → **PRUNE B FROM AGENT CONTEXT**.
- **Effect of extra text**: Adding 8.9 KB of visual/audit docs (A) or 833 B of domain prose (B) yielded **zero median gain** and slightly **lower mean quality** (`9.67` vs `10.00` for C; both misses `A1` and `B2` forgot to widen `raw: str | bytes` to `| bytearray` while checking `isinstance(raw, (bytes, bytearray))`). Minimal 50 B `AGENTS.md` (C) achieved a spotless `10, 10, 10` at `179.6×` smaller context cost.
- **Unopened docs & skills**: `0` repo skills exist; `0` historical `outputs/RI-*.md` files were opened.
- **Failure modes converted into executable gates (NOT prose)**:
  1. `from_json` `bytearray` typing mismatch (`A1`, `B2`) → enforced by `mypy` (`types` check in `verify_ei.py`) + explicit `from_json(bytearray(...))` unit test in `tests/test_v055_attestation_and_axes.py`.
  2. Stale version & broken relative link in `README.md` (`0.5.4.dev0` vs `0.5.5.dev0`; dead link `outputs/RI-v0.5.4-validation.md`) → enforced permanently by `evaluation/lint_instructions.py` (version sync + relative link/image existence check + `6,144 B` cap).
