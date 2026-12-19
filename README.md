# Research Infrastructure

**RI 0.5.5.dev0** · Python 3.11+ · SQLite · No runtime dependencies

Plan a falsifiable study, record failed attempts, and trace a published claim back to its protocol and evidence. Start with a disposable demo or inspect a local study without opening a ledger.

![Explore locally, submit a public proposal, verify as operator, then replay offline](docs/assets/ri-architecture.svg)

~~~sh
python -m ri --db demo.sqlite3 demo
python -m ri study --help
python -m ri agent --help
python -m ri discovery --help
~~~

## From a question to a result

| Research decision | Record before proceeding |
|---|---|
| What would change the conclusion? | Objective, constraints, assumptions, derivation, observable, alternative and falsifier |
| What does the method add? | Closest work, baseline, one editable module, contribution and limits |
| How will it be tested? | Primary metric and unit, useful effect, power rationale, paired seeds, hardware and cost ceiling |
| What could go wrong? | Risk, mitigation, stopping rule, failed attempts and reason for revision |

### Replay an exploratory study

Use a local directory for unpublished files. Replace the four input paths with your code snapshot, data manifest, evaluator and EI evidence. The [synthetic plan](examples/study.py) illustrates the schema. Edit the assumptions and design before keeping the first checkpoint.

~~~sh
python examples/study.py code.py data.json score.py ei.json > round.json
python -m ri study round.json --asset code.py --asset data.json --asset score.py --asset ei.json
~~~

1. Save the returned round **head** independently. Supply it as `--checkpoint HASH` on resume. RI checks membership in the supplied history. An unpinned history can be rewritten.
2. For each attempt, save a UTF-8 JSON record like the one below. Set `parent` to the preceding head and `candidate` to the candidate file's SHA-256. Append the **raw record file SHA-256** to the round's `attempts` array. Include both files with additional `--asset` arguments on every replay.

~~~json
{"id":"a1","parent":"HEAD","candidate":"SHA256","phase":"primary","cost_ms":650,
 "exit_code":0,"failure":null,"pairs":[[1,2,1],[2,2,1]]}
~~~

3. Each row is `[seed, baseline, candidate]`. RI takes the smallest direction-adjusted improvement across the planned seeds. A primary candidate must meet the threshold and strictly improve the incumbent. Only that incumbent can enter **confirm**, once, on fresh seeds. Confirmation ends selection.
4. Charge failures with a nonzero exit code and empty pairs. Contamination stops immediately. Two failures of the same class (`execution` or `environment`) stop the round. Time and attempt limits include crashes. An overrun cannot win.
5. Set `review` to an object with `parent`, `decision`, `reason` and `next_step`. RETAIN requires successful confirmation. Both RETAIN and STOP end the study. Only REVISE permits a new plan with fresh seeds and the review head as parent. Pass round files oldest first.

For competing explanations, add `"controls":["shortcut","direct"]` to the plan **before** recording its head. Use unique identifiers and append outcomes in that order, e.g. `[1,2,1,2,1]`. The candidate ties the direct method here, so a positive threshold fails even though it beats baseline for a minimized metric. Freeze reference outcomes per seed across candidates. Both selection and confirmation use the worst signed improvement over every seed and reference. Inspect `by_reference` and `below_threshold` for the limiting comparisons.

Choose a shortcut that preserves a suspected nuisance signal and a simpler method with the same available information. Record realized budgets, censoring and pairing in the evaluator assets. Use this rule only for a shared metric and common minimum gain. Failure to clear it cannot establish equivalence. A pass alone cannot identify a causal mechanism or verify matched resources.

**Scope** · Offline replay checks supplied bytes and arithmetic. The operator must check provenance, actual resource use, independence, statistical power and the scope of changes. The EI file is hash-bound only. Run EI checks separately. Exploratory decisions confer no approval.

## Formal verification

![Engineering reproducibility, mathematical validity and novelty each require separate evidence](docs/assets/ri-emn-axes.svg)

| Role | Entry point and boundary |
|---|---|
| Agent | `agent overview QUESTION` reads a single PUBLIC non-holdout snapshot. Use `agent propose-plan` or `agent propose-candidate` for inbox review. |
| Operator | Freeze the protocol, metric and splits. Control keys, PRIVATE records, approvals and one-shot holdout grants. Only report PROTOCOL_SUPPORTED from adjudicated records. |
| Reviewer | `discovery replay-package` verifies the exported bundle and recomputes available scores without a database. Check proof scope and prior work separately. |

The agent API assumes trusted local callers. Untrusted shells require OS isolation. The tested provider uses Linux Bubblewrap. Wall-time budgets are soft. See [attestation rules](ri/contracts.py) and [replay checks](ri/report.py).

## Reproduce and audit

~~~sh
python -m unittest discover -s tests
python examples/multidim_flow_study.py --work work/v06-multidim
python examples/noncommuting_flow_study.py --work work/v07-noncommuting
~~~

[CI matrix](.github/workflows/verify.yml) · [Study counterexamples](tests/test_study.py) · [Discovery checks](tests/test_discovery.py) · [Historical invariants I1–I9](outputs/RI-v0.5.5-hardening-and-invariants.md) · [Blinded ablation](outputs/RI-v0.5.5-ablation-report.md)
