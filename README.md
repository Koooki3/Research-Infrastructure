# Research Infrastructure

RI (`0.5.1.dev0`) is a zero-dependency local research ledger and experimental runtime. It freezes evaluation contracts, metric definitions, and dataset split identities, measures candidate changes under a soft wall-time budget, and preserves tamper-evident evidence for promotions, rejections, counterexamples, and atomic replayable research packages.

## Quick start

Requires Python 3.11 or later. Run from a clean checkout:

```sh
python -m ri --help
python -m ri demo
python examples/ode_search.py --workspace work/ode --rounds 2
python examples/ode_search.py --workspace work/ode --rounds 4
python examples/multidim_flow_study.py --work work/v06-multidim
```

Key CLI command groups:
- `python -m ri campaign --help`: grants, `set-question-visibility` (default-closed), frozen splits (`register-split` with explicit `OPEN_REPLAY` vs `OPERATOR_DECLARED_SEALED` exposure modes), `MetricContract`-bound campaigns, one-shot final/confirmatory authorizations (`authorize-final`, `revoke-final`), Agent inbox review (`inbox`, `accept-proposal`, `reject-proposal`), execution, recovery, and public feedback publishing.
- `python -m ri discovery --help`: literature snapshots, formal integer-polynomial identities (`verify-identity`), metric-bound plans and assessments, structured empirical propositions (`propositions`), claim lifecycle states (`claims`), counterexamples, revisions, atomic replayable research package export (`export`), and offline verification (`verify-package`).
- `python -m ri agent --help`: least-privilege public interface (`brief`, `feedback`, `overview`, `propose-plan`, `propose-candidate`, `mcp`) writing only to `agent_inbox` and reading only explicitly `PUBLIC` non-holdout projections.
- `python -m ri engineering --help`: detached candidate worktree staging, pinned EI guard checks, and local capability resolution.

## Capability and permission matrix

| Boundary / Role | Allowed Actions | Explicitly Forbidden / Fail-Closed |
|---|---|---|
| **Operator (holds 32-byte key + ledger)** | `set-question-visibility`, `campaign create`, `register-split`, `authorize-final`, `revoke-final` (unused only), `accept-proposal` / `reject-proposal`, `run`, `recover`, `advance`, `publish-feedback`, `discovery assess/proposition/claim/export` | Cannot overwrite settled receipts, reopen consumed/failed holdouts, relabel previously public splits as sealed, bind mismatched `MetricContract`, or turn free-text prose into `PROTOCOL_SUPPORTED`. |
| **Least-Privilege Agent API (`ri agent` / MCP — `TRUSTED_LOCAL_API_ONLY`)** | `brief` (PUBLIC non-holdout), `feedback` (operator-published PUBLIC only), `overview` (single-snapshot public projection + inbox), `propose-plan` / `propose-candidate` (into bounded `agent_inbox` only) | Zero access to operator keys, unclassified/PRIVATE questions, holdout plans, private artifacts, or direct authoritative writes. **OS boundary note**: same-UID shell-capable Agents are NOT isolated by Python API boundaries alone; untrusted Agents require an external sandbox (e.g., Linux Bubblewrap verified by `evaluation/verify_agent_isolation.py`) denying DB/key/network access. |
| **External / Supplied Inputs** | Self-reported observations (`SELF_REPORTED`), operator-supplied snapshots (`OPERATOR_SUPPLIED_ONLY`), supplied review traces (`TRACE_STRUCTURE_ONLY`) | Never treated as authenticated execution, cryptographic URL proof, or human peer review (`peer_review_equivalent: false`). Interpretive scope tags are explicitly marked `scope_tags_verified: false`. |
| **Unsupported Capabilities** | Explicitly documented non-goals | Untrusted Windows code sandboxing (requires Linux/WSL Bubblewrap), hard CPU/GPU compute quotas (`SOFT_WALL_TIME_SAMPLE_BOUNDED`), general theorem proving beyond bounded integer polynomials, cross-database global holdout coordination, autonomous publication. |

## Branch and worktree workflow

Keep `main` linear, verified, and releasable:
1. Create an isolated feature worktree from `main`: `git worktree add -b <branch> work/worktrees/<name> main`
2. Develop, run `ruff`, `mypy`, `unittest`, mutation checks, and pinned EI gates inside the worktree.
3. Verify ancestry (`lifecycle.py compare`) and fast-forward `main` (`lifecycle.py fast-forward`).
4. Clean up immediately after merge: `git worktree remove <path>`, `git branch -d <branch>`, and `git worktree prune`.

## Validation and design records

[v0.5.1 / v0.6 closure & 4D adoption](outputs/RI-v0.5.1-v0.6-validation.md) · [v0.5 snapshot](outputs/RI-v0.5-validation.md) · [v0.3 study](outputs/RI-v0.3-validation.md) · [v0.2 architecture](outputs/RI-v0.2-design.md) · [v0.1 ablation](outputs/RI-ablation-report.md)
