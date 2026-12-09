# RI v0.5.3 Validation & Scientific Classification Correction (F80–F85)

- **Date**: 2026-12-09
- **Baseline**: `08f67ecb35d4ceb03de6f9d4d5772e968baff008` (`0.5.2.dev0`, remote GitHub Actions CI run [`48281409726`](https://github.com/Koooki3/Research-Infrastructure/actions/runs/48281409726) **5/5 jobs PASS**)
- **Target Version**: `0.5.3.dev0` (Schema v5 preserved; zero new dependencies; EI pinned at `Koooki3/Engineering-Infrastructure@5552f0bf`)
- **Historical Snapshots Preserved Untouched**: [RI-v0.5.2-v0.7-validation.md](RI-v0.5.2-v0.7-validation.md), [RI-v0.5.1-v0.6-validation.md](RI-v0.5.1-v0.6-validation.md), [RI-v0.5-validation.md](RI-v0.5-validation.md)

## 1. F80 Scientific Erratum: Non-Commuting Endpoints != Non-Commuting Drift

Historical v0.5.2 report (`RI-v0.5.2-v0.7-validation.md`) is preserved untouched. This erratum corrects its dynamical classification:

- For independent SPD endpoints $X_0 \sim \mathcal{N}(0, \Sigma_0)$, $X_1 \sim \mathcal{N}(0, \Sigma_1)$, even when endpoint covariances do not commute ($\|\Sigma_0\Sigma_1 - \Sigma_1\Sigma_0\|_F = 35.335187 > 0$ on seed `7001`), writing $S = \Sigma_0^{1/2}$, $M = S^{-1}\Sigma_1 S^{-1}$, $D(t) = (1-t)^2 I + t^2 M$, $V(t) = S D(t) S$ yields:
  $$A(t) = \frac{1}{2} V'(t) V(t)^{-1} = S\left[(t M - (1-t)I) D(t)^{-1}\right] S^{-1}$$
- Therefore **$[A(s), A(t)] = 0$ identically** for all $s, t$, with exact closed-form generalized-spectral propagator $\Phi_{\text{exact}}(t) = S D(t)^{1/2} S^{-1}$ (still distinct from $V(t)^{1/2}\Sigma_0^{-1/2}$).
- **Verified Numerically Across 3 SPD Pairs (`7001–7003`)**:
  - Normalized drift commutator $\|[A(s), A(t)]\|_F / (\|A(s)\|_F \|A(t)\|_F) < 10^{-11}$ (pre-fix repro on seed `7001`: `9.37e-13`).
  - Analytic propagator $\Phi_{\text{exact}}(1)$ vs 256-step RK4 covariance error `< 1e-6` (`2.38e-9` symmetric whitened error).
  - Optional 2D correlated-coupling diagnostic ($\Sigma_0 = I$, $\Sigma_1 = \mathrm{diag}(4, 1)$, $C = [[0, 1/2], [-1/2, 0]]$): Schur complement $> 0$ and $[A(0), A(1)] = \mathrm{diag}(0.1875, -0.1875) \ne 0$ (explicitly marked as correlated-endpoint coupling, NOT standard independent-noise VLA Flow Matching).
- **Corrected Classification**: `examples/noncommuting_flow_study.py` is now explicitly classified as `NONCOMMUTING_ENDPOINT_COVARIANCES_COMMUTING_DRIFT_GENERALIZED_SPECTRAL_BRIDGE` and uses exact $\Phi_{\text{exact}}(1)$ as primary correctness oracle with 256-step RK4 as independent cross-check.

## 2. F80–F85 Closure Matrix

| ID | Priority | Pre-Fix Status on `08f67ec` | Fix in `0.5.3.dev0` | Evidence |
|---|---|---|---|---|
| **F80** | Scientific Blocker | `REPRODUCED` (`[A(0.1), A(0.8)] = 9.37e-13`) | Reclassified `examples/noncommuting_flow_study.py` as `NONCOMMUTING_ENDPOINT_COVARIANCES_COMMUTING_DRIFT_GENERALIZED_SPECTRAL_BRIDGE`; added analytic propagator $\Phi_{\text{exact}}(1) = S M^{1/2} S^{-1}$ + normalized drift commutator check + 2D correlated-coupling diagnostic; appended erratum here without mutating historical snapshots. | `test_v053_closure.py::test_f80...` + `examples/noncommuting_flow_study.py` |
| **F81** | P1 | `REPRODUCED` (key B created campaign on H2 under key A's Q, locking key A out of revoke) | Enforced single question-level authority in `Campaigns.create()` (`self._verify_question_authority(db, question, authority)`) inside the same write transaction. | `test_v053_closure.py::test_f81...` + mutant `f81-question-authority-on-create` KILLED |
| **F82** | P1 | `REPRODUCED` (unbound prose claim got `current_evidence_status=PROTOCOL_SUPPORTED` & `scientifically_uncontested=True`) | Unbound prose claims now get `UNBOUND_PROSE_OBSERVED` and `scientifically_uncontested=False`. `_classify_oppositions` checks full `(name, unit, direction, aggregation)` contract (`DIFFERENT_METRIC_CONTRACT`) and reports 3-state applicability (`direct` / `related` / `unresolved_applicability`). | `test_v053_closure.py::test_f82...` + mutant `f82-unbound-prose-no-escalate` KILLED |
| **F83** | P1 | `REPRODUCED` (0-observation empty package got `SCORE_REPLAY_VERIFIED`) | `replay_research_package()` refuses empty replay (`CHECKSUM_VERIFIED_PACKAGE_NO_OBSERVATIONS`, `replay_available=False`), cross-checks `verified_decision()` against disposition, enforces full bound observation (`trial`, `inputs`, `metric_contract`, `plan`, `hypothesis`) match, and re-derives proposition/claim states against `manifest["bundle"]`. | `test_v053_closure.py::test_f83...` + mutant `f83-empty-replay-guard` KILLED |
| **F84** | P1 | `REPRODUCED` (raw claim created after private opposition embedded private ID in `unaddressed_oppositions`) | Expanded `_public_projection_in_tx` transitive closure to cover `unaddressed_oppositions`, `acknowledged_oppositions`, `resolved_counterexamples`, `remaining_counterexamples`, `unresolved_applicability_oppositions`, and `related_hypothesis_oppositions` so private IDs never leak into `records.json`, `manifest.json`, `overview`, or `report.md` without mutating raw record bytes. | `test_v053_closure.py::test_f84...` + mutant `f84-nested-private-ref-filter` KILLED |
| **F85** | Non-blocking | Observed (40/400/4000 developer benchmark acceptable) | Kept lightweight SQLite runtime without external DB or orchestration bloat; active real research adoption proceeds in `D:\codex\projects\research\control-sensitive-flow-sampling` (ConFlow). | Autonomous research workspace `e3a2e58`+ |

## 3. Verification Summary

- **Windows**: `ruff` PASS, `mypy --strict` (18 modules) PASS, `unittest` **73/73 PASS**, `campaign_mutations.py` **25/25 KILLED**, `science_native.py --check` 6/6 PASS, `science_benchmark.py` 5/5 PASS, `multidim_flow_study.py` PASS, `noncommuting_flow_study.py` PASS, commit-bound `verify_ei.py` **11/11 PASS** (`5552f0bf`).
- **WSL Linux (Ubuntu 26.04 + Bubblewrap 0.11.1)**: `unittest` 73 tests PASS (1 Windows-only skip), `verify_git_isolation.py` PASS, `verify_agent_isolation.py` PASS, `multidim_flow_study.py` PASS, `noncommuting_flow_study.py` PASS.
- **Not Run**: Remote GitHub Actions CI for this v0.5.3 commit (`NOT_RUN` until explicit push authorization); live multi-arm LLM benchmark (`NOT_RUN`, no paid model quota).
