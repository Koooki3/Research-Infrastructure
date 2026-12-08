# Research Infrastructure

RI is a local research ledger and experimental runtime. It freezes evaluation rules, measures candidate changes under a shared budget, and preserves the evidence for each promotion, rejection, and reproduction.

## Quick start

Requires Python 3.11 or later. Run from the checkout:

```sh
python -m ri --help
python -m ri demo
python examples/ode_search.py --workspace work/ode --rounds 2
python examples/ode_search.py --workspace work/ode --rounds 4
```

The first demo checks the original v0.1 ledger. The numerical search resumes the same campaign on its second invocation and compares fixed-step methods on damped oscillators. The objective combines terminal error and derivative evaluation cost.

`python -m ri campaign --help` covers the campaign life cycle. `python -m ri engineering --help` covers a detached candidate worktree, the installed EI guard, and local capability resolution. After installation, PowerShell users can invoke `ri.exe`; `python -m ri` works across shells.

## Evidence and trust

The operator owns the evaluator, the execution key, and the ledger. Candidate proposals supply JSON configurations. Public Agent briefs are opt-in per campaign. Evaluation receipts authenticate runs at this local trust boundary, and promotions advance a campaign's incumbent under its frozen rule. Statistical inference, unrestricted code execution, and autonomous publication have separate acceptance requirements.

[v0.2 architecture and review notes](outputs/RI-v0.2-design.md) · [v0.1 ablation report](outputs/RI-ablation-report.md)
