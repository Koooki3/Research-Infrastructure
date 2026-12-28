# Research Infrastructure

**RI 0.5.5.dev0** · Python 3.11+ · SQLite · Standard library · [Apache-2.0](LICENSE)

Trace a research claim from its falsifier to a replayable result. Start with a local demo, or check a study without opening a ledger.

![Local exploration, public proposals, operator approval and offline replay](docs/assets/ri-architecture.svg)

~~~sh
python -m ri --db demo.sqlite3 demo
python -m ri study --help
python -m ri agent --help
python -m ri discovery --help
~~~

## Choose a question and a diagnostic

Use the [discovery workflow](docs/discovery.md) to derive a minimal algorithm or theorem, test competing explanations and stop on equivalence. Compare predicted decisions before collecting outcomes.

~~~sh
python -m ri design examples/design.json
python examples/paired_shift.py
~~~

The offline recommendation is advisory. To preserve required competitors in a study, set the plan's optional `design` to the reported `design_sha256`, include its controls and supply the design file as an additional `--asset`.
Use the [exploratory history review](docs/judgment.md) to inspect discarded attempts, overlapping or unpredicted outcomes, and the cost of the next decision.
Use the [claim review map](docs/review-map.md) to replay source-bound first-round reviews and author dispositions.

## Design a study

| Question | Record before running |
|---|---|
| Which observation would change your mind? | Objective, constraints, assumptions, derivation, alternative and falsifier |
| What does the method add? | Closest work, baseline, one editable module, contribution and limits |
| How much improvement matters? | Metric, unit, minimum gain, power rationale and independent seed batches |
| When will you stop? | Hardware, cost and attempt limits, risks, mitigations and revision criteria |

Keep unpublished inputs local. Supply the code snapshot, data manifest, evaluator and EI evidence. Edit the [synthetic plan](examples/study.py) before saving its first checkpoint.

~~~sh
python examples/study.py code.py data.json score.py ei.json > round.json
python -m ri study round.json --asset code.py --asset data.json --asset score.py --asset ei.json
~~~

### Why a better score can still fail

Minimize error with a required gain of 1. Declare `"controls":["direct"]` before the first run. A simpler direct method uses the same information.

| Seed | Baseline | Candidate | Direct | Gain vs baseline | Gain vs direct |
|---:|---:|---:|---:|---:|---:|
| 1 | 3 | 1 | 2 | +2 | +1 |
| 2 | 2 | 1 | 1 | +1 | **0** |

**DISCARD** · The worst gain is 0. Check `below_threshold` and `by_reference` for the limiting comparison. A tie on one seed establishes neither equivalence nor causality.

## Replay a round

1. Keep each returned `head` independently. Resume with `--checkpoint HASH` to require that ancestor. Unpinned history can be rewritten.
2. Save each attempt as UTF-8 JSON. Replace the placeholders with the preceding head and candidate SHA-256. Append the raw file SHA-256 to `attempts`. Pass both files via additional `--asset` arguments.

~~~json
{"id":"a1","parent":"HEAD","candidate":"SHA256","phase":"primary","cost_ms":650,
 "exit_code":0,"failure":null,"pairs":[[1,3,1,2],[2,2,1,1]]}
~~~

Rows contain seed, baseline, candidate and any controls in declared order. Freeze all reference values per seed across candidates. Earlier baseline-only plans keep three columns.

| Event | Decision |
|---|---|
| Primary | KEEP only if every signed gain meets the threshold and the worst gain strictly improves the incumbent. |
| Confirm | Test that incumbent once on fresh seeds. Success allows review. Every confirmation ends selection. |
| Crash | Log nonzero exit, empty pairs and failure class. Stop on contamination or two failures of the same class (`execution` or `environment`). |
| Limit | Count all attempts and costs. Overruns cannot win. |

Close with `review` containing `parent`, `decision`, `reason` and `next_step`. RETAIN requires successful confirmation. RETAIN and STOP end the study. Only REVISE permits another plan. Use fresh seeds, link the review head and pass rounds oldest first.

## Check research projects

Run `python evaluation/audit_projects.py PROJECT [PROJECT ...]` from this checkout.
Each JSON line reports one project. Any finding exits nonzero. The check reads
the owning Git repository’s instruction inventory and combined byte budget,
checks protocol entry points and effective ignore rules, and flags Python
`assert` statements in `src/` that disappear under `-O`. Review protocol contents
and scientific evidence separately.

## Verify a claim

![Independent evidence for reproducibility, validity and novelty](docs/assets/ri-emn-axes.svg)

- **Agent** · Read PUBLIC non-holdout data with `agent overview QUESTION`. Submit plans and candidates through the inbox. Untrusted shells require OS isolation. RI tests Linux Bubblewrap.
- **Operator** · Check provenance, power, pairing, costs and EI separately. Study replay binds supplied bytes and checks arithmetic only. Freeze protocol, metric and splits. Control keys, PRIVATE data, approvals and one-shot holdouts. Reserve PROTOCOL_SUPPORTED for adjudicated records.
- **Reviewer** · Obtain the manifest digest independently. Without it, replay checks internal consistency only. Theory packages can verify attestations without scores.

~~~sh
python -m ri discovery replay-package PACKAGE --expected-manifest-sha256 HASH
python -m unittest discover -s tests
python examples/multidim_flow_study.py --work work/v06-multidim
python examples/noncommuting_flow_study.py --work work/v07-noncommuting
~~~

[CI](.github/workflows/verify.yml) · [Study tests](tests/test_study.py) · [Invariants](tests/test_invariants_and_perf.py) · [Replay](ri/report.py) · [Attestations](ri/contracts.py) · [Historical audit](outputs/RI-v0.5.5-hardening-and-invariants.md) · [Ablation](outputs/RI-v0.5.5-ablation-report.md)
