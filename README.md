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

The v0.3 Gaussian flow-matching study uses an independent midpoint oracle, immutable Git candidates and a one-shot final holdout. Run `python examples/flow_discovery.py --help` on Linux or WSL with an installed Bubblewrap provider and pinned EI scripts. `python -m ri discovery --help` inspects the evidence, plans and reviews.

The v0.4 development build requires `ri campaign authorize-final TRIAL --key KEY` before acquiring a final holdout lease. The authorization binds the question, split, policy and exact trial. Research plans with a validation contract can bind a trial before execution. `ri discovery next QUESTION --bound --remaining-ms MS` ranks affordable bound plans. The operator can use `ri discovery advance` to execute or recover the bound trial and `ri discovery plans QUESTION` to inspect its state. Discovery records, operator keys and raw responses belong in the operator workspace.

`ri discovery verify-identity QUESTION --certificate PATH` checks exact integer polynomial identities and records the expression, normal form and checker hash. The public Gaussian fixture checks the drift numerator identity that is used in the scalar derivation.

## Evidence and trust

The operator owns the evaluator, the execution key, and the ledger. Candidate proposals supply JSON configurations. Public Agent briefs are opt-in per campaign. Evaluation receipts authenticate runs at this local trust boundary, and promotions advance a campaign's incumbent under its frozen rule. Statistical inference, unrestricted code execution, and autonomous publication have separate acceptance requirements.

[v0.3 study and validation](outputs/RI-v0.3-validation.md) · [v0.2 architecture](outputs/RI-v0.2-design.md) · [v0.1 ablation](outputs/RI-ablation-report.md)
