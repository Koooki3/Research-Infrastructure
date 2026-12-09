# RI v0.5.2 / v0.7 Validation & Transactional Integrity Closure Report

- **Date**: 2026-12-09
- **Baseline**: `e64eea950d2e479b3c8cc922db762b43e8cced4d` (`0.5.1.dev0`, remote CI run `48272319182` 5/5 PASS)
- **Target Version**: `0.5.2.dev0` (Schema v5 additive migration; v1–v4 preserved; unknown v99 rejected)
- **Pinned Project EI**: `Koooki3/Engineering-Infrastructure@5552f0bf112d2c542ddc496628716363c0182a00` (`ewk.py` `eea81538...` with `strict_instruction_inventory: true`, `lifecycle.py` `c7a3502e...`)
- **Historical Snapshots Preserved Untouched**: [RI-v0.5.1-v0.6-validation.md](RI-v0.5.1-v0.6-validation.md), [RI-v0.5-validation.md](RI-v0.5-validation.md)

## 1. Pre-Fix Negative Reproduction & F71–F79 Closure Table

Baseline `e64eea9` was dynamically probed before edits (`repro_f71_f79.py`):

| Finding | Priority | Pre-Fix Status on `e64eea9` | Resolution in `0.5.2.dev0` | Verification Evidence |
|---|---|---|---|---|
| **F71** | P0 | `REPRODUCED` (interleaved reject left orphan trial after `accept_agent_proposal` threw) | Single `BEGIN IMMEDIATE` write transaction in `accept_agent_proposal` / `reject_agent_proposal` combining authority check, decision check, `_propose_in_tx` / `Discovery._plan_in_tx`, `agent_inbox_decisions`, and optional `agent_inbox_public_notes`. Deduplicated retries return actual terminal state (`ACCEPTED`/`REJECTED`/`PENDING_OPERATOR_APPROVAL`). | `test_v052_closure.py::test_f71...` (barrier race, double accept, crash rollback, stale incumbent, wrong key) + mutant `f71-atomic-inbox` KILLED |
| **F72** | P0 | `REPRODUCED` (`_require_public` bypassed `question_visibility`; wrong key classified question with existing grant) | Unified audience/authority contract: `_require_public` enforces `_is_question_public` across `public_brief`, `public_feedback`, `publish_public_feedback`, `submit_agent_candidate`, `list_agent_inbox(public_only=True)`. `set_question_visibility` checks existing visibility/grant/campaign authority, validates key on idempotent calls, supports append-only revocation (`question_visibility_events`, `PUBLIC -> PRIVATE`). Separated internal `decision_reason` from explicit `public_note`. Single read-transaction `research_overview()`. | `test_v052_closure.py::test_f72...` (all CLI/API/MCP endpoints + revocation + canary leak check) + mutant `f72-unified-question-visibility` KILLED |
| **F73** | P1 | `REPRODUCED` (concurrent barrier `revise_claim` created 2 successor rows for same `original`) | Single-transaction check+write in `revise_claim`, `ON CONFLICT(id) DO NOTHING` in `_write_record`, storage-level partial unique index `discovery_claim_revision_once`, plus non-destructive historical fork detection (`has_historical_fork: true`) on legacy DBs. | `test_v052_closure.py::test_f73...` (dual-thread barrier + legacy fork DB open) + mutant `f73-atomic-claim-revision` KILLED |
| **F74** | P1 | `REPRODUCED` (cross-metric opposition under same hypothesis marked narrow proposition `CONTESTED`; `ACTIVE` lacked dynamic evidence axis) | 3-axis status (`creation_qualification`, `lifecycle`, `current_evidence_status`, `scientifically_uncontested`) read from same snapshot across API/overview/`report.md`. Scoped opposition matching (`_classify_oppositions`) separates direct `(hypothesis, metric, baseline, candidate)` oppositions from `related_hypothesis_oppositions` (`DIFFERENT_METRIC` / `DIFFERENT_CANDIDATE_OR_BASELINE`); unbound prose claims stay conservatively `CONTESTED`. | `test_v052_closure.py::test_f74...` + mutant `f74-scoped-opposition-matching` KILLED |
| **F75** | P1 | `REPRODUCED` (`REPLAYABLE_PACKAGE` only verified checksums; `code_revision` unapproved in public export; symlinks unchecked) | Honest package tiers: `SUMMARY_ONLY`, `CHECKSUM_VERIFIED_PACKAGE`, and standalone DB-free `replay_research_package()` -> `SCORE_REPLAY_VERIFIED` (verifies frozen protocols/inputs, recomputes raw stdout per-seed scores, `signed_effect`, and verdicts without executing untrusted code or exporting HMAC keys). Explicit `integrity_scope` (`INTERNAL_MANIFEST_CHECKSUM_ONLY_NOT_HMAC_ROOT`), symlink/traversal rejection, `expected_manifest_sha256` pinning, `code_revision` gated by `approve_public_metadata`. | `test_v052_closure.py::test_f75...` + CLI `ri discovery replay-package` + mutant `f75-trusted-manifest-pin` KILLED |
| **F76** | P1 | `REPRODUCED` (v0.6 report wording `"35% whitened error blowup"` & cross-seed contrast) | Erratum recorded below (Section 2); v0.7 bridge (`examples/noncommuting_flow_study.py`) computes symmetric whitened error $\|\Sigma_1^{-1/2}\hat\Sigma_1\Sigma_1^{-1/2}-I_d\|_F/\sqrt{d}$ and Frobenius error on the exact same samples & trajectories with baseline/candidate absolute errors, paired diff, relative diff, stdev, and fixed `NFE=16`. | `examples/noncommuting_flow_study.py` |
| **F77** | P1 | `REPRODUCED` (`multidim_flow_study.py` labeled public confirmatory branch `OPERATOR_DECLARED_SEALED` with comment-mutated evaluator) | Public CI fixtures use `OPEN_REPLAY` honestly, remove comment-mutated evaluator trick, and record explicit `confirmatory_branch_status`. | `examples/multidim_flow_study.py` |
| **F78** | P1 | `REPRODUCED` (synthetic string passed as `source_snapshot` cited as `Sec. 3`) | Added `content_kind` (`VERBATIM_EXCERPT`, `RESEARCHER_PARAPHRASE`, `ANALYTIC_DERIVATION`, `SYNTHETIC_FIXTURE`, `OPERATOR_SUPPLIED_EXCERPT`) with explicit `url_authenticity` guards; updated example scripts to `ANALYTIC_DERIVATION` with local derivation locator. | `test_v052_closure.py::test_f78...` + examples |
| **F79** | P1 | `REPRODUCED` (examples lacked explicit CI assertions; only 40-plan latency measured) | Added explicit assertions to `multidim_flow_study.py` and `noncommuting_flow_study.py`; added `noncommuting_flow_study.py` to CI; measured 40 / 400 / 4000 scale latencies & DB size (Section 4); updated project-level EI to `5552f0bf` with `strict_instruction_inventory: true`. | Section 4 scale table + CI workflow |

## 2. F76 Erratum & Third-Party Independent Spectral Cross-Check (v0.6 Historical Data)

Historical v0.6 validation record (`RI-v0.5.1-v0.6-validation.md`) is preserved untouched as an immutable snapshot. This erratum clarifies its wording:
- **Exact metric wording**: The bimodal RMS-angle whitened covariance difference on seeds `401–403` is an **absolute paired error difference of `-0.3504095`** (not a "35% relative blowup" and not a pre-registered statistical significance test). `NFE=16` is a fixed RHS stage evaluation budget, not wall-clock GPU latency or FLOPs.
- **Same-sample post-hoc cross-check (independently confirmed)**:
  - Seeds `401–403`: whitened `-0.350409545563` vs same-sample Frobenius `+0.013678247361`.
  - Seeds `411–413`: Frobenius `+0.008315642609` vs same-sample whitened `-0.306345797517`.
  - Both same-sample pairs confirm the metric-direction conflict on published exploratory seeds (post-hoc diagnostic, not a new blind confirmatory test).

## 3. v0.7 Non-Commuting 4D Gaussian Theoretical Bridge Study

- **Study Status**: `SYNTHETIC_NONCOMMUTING_BRIDGE_STUDY_NO_LIVE_LLM` (`examples/noncommuting_flow_study.py`).
- **Learned Neural / VLA Adoption Status**: `BLOCKED` in this repo verification pass (zero local `.pt/.pth/.ckpt/.safetensors` checkpoints under `D:\codex\projects`; remote MLDA/ROSE cluster SSH currently unreachable without VPN). Autonomous VLA/control-sensitive research is launched separately under `D:\codex\projects\research\control-sensitive-flow-sampling`.
- **Mathematical Reference Checks**:
  - Commutator norm $\|\Sigma_0\Sigma_1 - \Sigma_1\Sigma_0\|_F = 35.335187$ (strictly non-commuting SPD pair).
  - Exact Lyapunov residual $\|V'_t - (A_t V_t + V_t A_t^\top)\|_F \le 2.94 \times 10^{-13}$.
  - Independent 256-step RK4 reference accuracy: symmetric whitened error `2.38e-9`, Frobenius error `3.86e-9`.
- **Same-Sample Non-Commuting Bimodal Results (`seeds 801–803`, `NFE=16`, `draws=4/seed`)**:
  - `frobenius_relative_covariance_error`: baseline `0.020764` → RMS-angle `0.003382` (paired mean diff `+0.017382`, stdev `0.011900`, relative reduction `83.71%`, `SUPPORTS`).
  - `sym_whitened_covariance_error`: baseline `0.021312` → RMS-angle `0.271216` (paired mean diff `-0.249903`, stdev `0.013006`, `OPPOSES`).
  - Validation follow-up (`cosine` midpoint on `seeds 901–904`): `min=-0.002949`, `mean=+0.003671`, `INCONCLUSIVE`.
  - Package replay: `SCORE_REPLAY_VERIFIED` (`4` observations replayed, `4` assessments reverified, `23` records checked, DB-free).

## 4. Maintenance Cost & 40 / 400 / 4000 Scale Latency Benchmark (F79)

Measured on Windows Python 3.12.8 with SQLite WAL (`bench_scale_f79.py`):

| Scale (`plans`) | SQLite DB Size | Plan Write (p50 / p95) | Atomic Inbox Accept (p50 / p95) | Single-Tx Public Overview (p50 / p95) | Package Export (p50 / p95) |
|---:|---:|---:|---:|---:|---:|
| **40** | `484.0 KiB` | `10.32 ms / 12.18 ms` | `13.10 ms / 14.87 ms` | `6.61 ms / 7.14 ms` | `11.53 ms / 12.57 ms` |
| **400** | `880.0 KiB` | `11.59 ms / 15.14 ms` | `18.11 ms / 18.72 ms` | `35.08 ms / 41.35 ms` | `53.80 ms / 63.57 ms` |
| **4,000** | `4,764.0 KiB` | `11.35 ms / 15.72 ms` | `13.13 ms / 14.93 ms` | `251.94 ms / 304.35 ms` | `420.10 ms / 474.42 ms` |

## 5. Verification Summary & Unverified Boundaries

- **Windows**: `ruff` PASS, `mypy --strict` (18 modules) PASS, `unittest` 68/68 PASS, `campaign_mutations.py` 21/21 KILLED, `science_native.py --check` 6/6 PASS, `science_benchmark.py` 5/5 PASS, `multidim_flow_study.py` PASS (assertions + `SCORE_REPLAY_VERIFIED`), `noncommuting_flow_study.py` PASS (assertions + `SCORE_REPLAY_VERIFIED`), commit-bound `verify_ei.py` 11/11 PASS (pinned `5552f0bf`).
- **WSL Linux (Ubuntu 26.04 + Bubblewrap 0.11.1)**: `unittest` PASS, `verify_git_isolation.py` PASS, `verify_agent_isolation.py` PASS, `multidim_flow_study.py` PASS, `noncommuting_flow_study.py` PASS.
- **Not Run / Explicitly Out of Scope**:
  - Remote GitHub Actions CI: `NOT_RUN` (awaiting explicit push authorization).
  - Live multi-arm LLM benchmark (`Native` vs `Native+EI` vs `Native+EI+RI`) & live LLM blinded instruction ablation: `NOT_RUN` (no authorized paid LLM API quota).
  - Full shell-capable Agent OS sandbox + broker service: unsupported beyond the verified isolated Python provider (`verify_agent_isolation.py`).
