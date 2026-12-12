# Research Infrastructure (RI)

![Version](https://img.shields.io/badge/version-0.5.5.dev0-0ea5e9) ![Python](https://img.shields.io/badge/python-3.11%2B-3b82f6) ![Dependencies](https://img.shields.io/badge/runtime_deps-zero-10b981) ![Mutants](https://img.shields.io/badge/mutants-33%2F33_killed-8b5cf6) ![Agent Context](https://img.shields.io/badge/AGENTS.md-50_bytes-f59e0b)

**RI (`0.5.5.dev0`)** is a zero-dependency local research governance ledger and experimental runtime. It freezes evaluation protocols, metric contracts, and dataset split identities, enforces fail-closed visibility and 3-axis `(E, M, N)` verification attestations, and exports DB-free score- and attestation-replayable research packages.

![Research Infrastructure Trust-Boundary Architecture](docs/assets/ri-architecture.svg)

## End-to-End Verification Flow

```mermaid
flowchart LR
    A["Agent / MCP<br/>(ri agent · read PUBLIC only)"] -->|propose plan/candidate| B["agent_inbox"]
    B -->|transactional approve| C["Operator + 32B HMAC Key<br/>(SQLite v5 Append-Only)"]
    C -->|sandboxed run / Lean kernel| D["Receipts · Claims · E/M/N Attestations"]
    D -->|export package| E["Offline Replay Package<br/>(Strict UTF-8 + SHA-256)"]
    E -->|replay-package · no DB| F["SCORE_REPLAY_VERIFIED<br/>&amp; Theory Bundle Gate"]
```

## Orthogonal 3-Axis Verification (`E / M / N`, Invariant I7)

![Orthogonal 3-Axis VerificationAttestation](docs/assets/ri-emn-axes.svg)

## Quick Start

```sh
python -m ri --help                          # campaign | discovery | agent | engineering | demo
python -m ri demo
python examples/multidim_flow_study.py --work work/v06-multidim
python examples/noncommuting_flow_study.py --work work/v07-noncommuting
```

## Trust Boundaries & Non-Goals

| Surface | Allowed | Fail-Closed Guarantees |
|---|---|---|
| **Operator (32B key + ledger)** | Visibility (`PUBLIC`/`PRIVATE`), frozen splits, 1-shot holdout grants, inbox approvals, `discovery attest/claim/export` | Cannot overwrite settled receipts, reopen consumed holdouts, conflate `E3` with `M2+`, or mark unreviewed prose `PROTOCOL_SUPPORTED`. |
| **Agent API / MCP (`TRUSTED_LOCAL_API_ONLY`)** | Single-snapshot `PUBLIC` non-holdout reads (`ri_brief`, `ri_feedback`, `ri_overview`) + bounded `agent_inbox` proposals | Zero access to keys, `PRIVATE`/holdout records, or direct DB writes. Untrusted shell agents require an OS sandbox (Linux Bubblewrap via `evaluation/verify_agent_isolation.py`). |
| **Offline Replay (`replay-package`)** | DB-free raw receipt score recomputation + full `manifest["bundle"]` ↔ `records.json` & `E/M/N` attestation checks (including zero-obs theory packages) | Strict UTF-8 (rejects UTF-8/16/32 BOMs & NULs), no symlink escapes, no untrusted evaluator execution. |
| **Explicit Non-Goals** | — | Windows untrusted sandboxing, hard GPU/CPU quotas (`SOFT_WALL_TIME_SAMPLE_BOUNDED`), general theorem proving beyond bounded integer polynomials / external kernels, autonomous publication. |

## Formal Invariants & Performance Highlights

- **Invariants `I1`–`I9` enforced by tests & 33/33 killed mutants**: strict JSON bools (`I1`), full bundle canonical binding (`I2`), redaction monotonicity (`I3`), BFS least-fixed-point public filtering (`I4`), `O(N)` opposition partition equivalence (`I5`), finite/unique canonical JSON (`I6`), 3-axis `(E, M, N)` anti-conflation & control-char guards (`I7`), global strict UTF-8 / BOM rejection (`I8`), and zero-observation theory package replay verification (`I9`).
- **Performance**: `13.7×` faster state derivation (`823.9 ms → 60.2 ms` on 3,400 records), indexed multi-question SQLite reads, batched `Ledger.status()`, single-parse replay manifests, and `3.4×` faster parallel mutation testing.
- **Minimal Agent Context**: Always-on `AGENTS.md` is enforced at `50 B` (`<= 64 B`, `strict_instruction_inventory: true`), backed by pre-registered blinded A/B/C ablations.

## Validation & Audit Records

[v0.5.5 hardening, invariants & perf](outputs/RI-v0.5.5-hardening-and-invariants.md) · [v0.5.5 blinded text ablation](outputs/RI-v0.5.5-ablation-report.md) · [v0.5.4 hardening](outputs/RI-v0.5.4-hardening-and-invariants.md) · [v0.5.4 ablation](outputs/RI-v0.5.4-ablation-report.md) · [v0.5.3](outputs/RI-v0.5.3-validation.md) · [v0.5.2/v0.7](outputs/RI-v0.5.2-v0.7-validation.md) · [v0.5.1/v0.6](outputs/RI-v0.5.1-v0.6-validation.md)
