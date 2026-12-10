# Research Infrastructure

RI (`0.5.4.dev0`) is a zero-dependency local research governance ledger and experimental runtime (Python 3.11+). It freezes evaluation protocols, metric contracts, and dataset split identities, enforces fail-closed visibility and transactional operator approvals, and exports DB-free score-replayable research packages.

## Quick start

```sh
python -m ri --help            # CLI groups: campaign | discovery | agent | engineering | demo
python -m ri demo
python examples/multidim_flow_study.py --work work/v06-multidim
python examples/noncommuting_flow_study.py --work work/v07-noncommuting
```

## Trust boundaries & non-goals

- **Operator (32-byte key + ledger)**: owns visibility (`PUBLIC`/`PRIVATE`), frozen splits, final/confirmatory authorizations, inbox approvals, execution, and package export. Cannot overwrite settled receipts, reopen consumed holdouts, or turn unreviewed prose into `PROTOCOL_SUPPORTED`.
- **Agent API / MCP (`TRUSTED_LOCAL_API_ONLY`)**: least-privilege read of explicit `PUBLIC` non-holdout projections + bounded `agent_inbox` proposals. Untrusted shell-capable agents require an OS sandbox (e.g. Linux Bubblewrap via `evaluation/verify_agent_isolation.py`).
- **Non-goals**: Windows untrusted code sandboxing, hard GPU/CPU quotas (`SOFT_WALL_TIME_SAMPLE_BOUNDED`), general theorem proving beyond bounded integer polynomials, cross-DB holdout coordination, or autonomous publication.

## Validation & audit records

[v0.5.4 hardening, invariants & perf](outputs/RI-v0.5.4-hardening-and-invariants.md) · [v0.5.4 blinded text ablation](outputs/RI-v0.5.4-ablation-report.md) · [v0.5.4 validation](outputs/RI-v0.5.4-validation.md) · [v0.5.3 validation](outputs/RI-v0.5.3-validation.md) · [v0.5.2/v0.7](outputs/RI-v0.5.2-v0.7-validation.md) · [v0.5.1/v0.6](outputs/RI-v0.5.1-v0.6-validation.md)
