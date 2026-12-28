# From a discrepancy to a research decision

Use this before a costly study, when a method ties a simpler baseline, or when the original mechanism fails. The agent should do the derivation and the cheap checks itself within its authorized scope. Preserve the initial question and predictions before inspecting new outcomes. Work only with permitted exploratory inputs. Never use a reserved evaluation to choose a mechanism.

## Choose the question

Start from a reproducible discrepancy, an unresolved bound or a documented open problem. Recover the smallest witness, units, version and source. Separate observed facts from interpretation. Ask what decision would change if it were resolved, for whom, how often and by how much. Compare it with the best other use of the same budget. Prefer a question that changes a real decision across a class of cases and admits a cheap way to be wrong. Defer questions whose only benefit is a better proxy or a new name. If a negative result would change nothing, reconsider the question.

Derive a candidate from the discrepancy before copying a published solution. Then search primary papers, code and adjacent terminology, including negative results. Record date, exact locator, assumptions, information, budget, conclusion and the closest equivalent after a change of variables. Try to recover your proposal from that work. If it follows, narrow the contribution to a genuine remaining separation, a useful counterexample or a replication. Recheck before scaling and submission. Never infer priority from a failed search.

## Construct competing explanations and interventions

- Decompose the path from intent through target, estimation, optimization, execution and evaluation. Replace one interface with an exact small oracle. Loss recovered there locates a possible bottleneck only under that intervention. Leave the other interfaces fixed.
- Derive the null case, a positive response and a reversal or symmetry test. Include a cheap explanation such as a frozen update, changed information, shared supervision or a smaller step. Give each mechanism a prediction that could fail. Merge decisions with the same practical consequence under one action identifier.
- Construct alternatives by removing a term, centering a difference, enforcing an invariant by parameterization, or exhibiting two indistinguishable inputs with incompatible outputs. Write the minimal rule, its assumptions and the case where the proof fails. Include a direct solver that bypasses the proposed machinery.
- For noisy measurements specify units, tolerances, minimum useful effect and precision before running. Include overlap or an inconclusive outcome wherever it is possible. If the grid cannot attain the tolerance, refine it or report the comparison unresolved. Compare equal useful progress and equal cost separately. Check whether dropping one task reverses the conclusion.

## Select a diagnostic

Copy [the synthetic design](../examples/design.json) locally. Use distinct identifiers for hypotheses, probes, actions, outcomes and study controls. Controls name **competitive alternatives** beyond the baseline. Keep inactive controls and diagnostic oracles separate from the study's required opponents.

```sh
python -m ri design examples/design.json
python examples/paired_shift.py
```

For each declared outcome collect compatible hypotheses and count distinct actions. Minimize the largest count among affordable probes, breaking ties by cost then identifier. Only recommend a strict worst-case reduction. This is a conservative one-step decision under the supplied predictions. It assumes neither probabilities nor independent outcomes. Cost is an estimate in milliseconds. Scientific value, completeness of rivals and calibration of predictions require independent review.

With the fixture, repeating leaves three actions, the null test leaves at most two, and the paired test leaves one. With budget 1 only the null test can guarantee progress. If all actions agree, act on the common decision without claiming a mechanism. If all probes exceed budget, reduce the witness. If an affordable probe has an outcome compatible with every action, try an orthogonal intervention. A null recommendation is not a rejection of the question.

Retain the original bytes, output, version and time in the project's evidence system. Run the chosen test separately. Look up the observation in its branches. An unlisted outcome invalidates the model set or measurement protocol. Preserve it, audit the measurement, and propose a new design. With multiple actions left, update the remaining budget and retain unresolved rivals in the next design. A single action does not identify a unique cause. Never relabel an observation after seeing it.

For a sequence of attempts, use the [exploratory history review](judgment.md)
to retain discarded runs, compare declared conditions and distinguish selection
from a declared fresh confirmation.

## Derive a result and try to destroy it

In the [exact example](../examples/paired_shift.py), refitting to y+s at s=0 changes reference r by y-r. Freezing passes the null test but fails the unit response. Subtract paired targets to get d=(y+s)-y. A linear reward d(u-r) is unbounded above for nonzero d on the real line. Maximize d(u-r)-(u-r)^2/2 instead. Completing the square gives the unique optimum u=r+d. This preserves the reference at zero and has unit response. Direct addition gives the identical rule, so discard the claim of algorithmic advantage. A different observation model would require a new argument. Enumerating 125 cases tests implementation only.

For a theorem, derive a matching obstruction. Suppose only z=y+s and r are visible. Worlds (y,s)=(0,1) and (1,0) share z=1 but require outputs r+1 and r. The triangle inequality forces worst absolute error at least 1/2 for any deterministic estimator. The midpoint attains it on these two worlds. Revealing y removes this ambiguity. Run the example to recover the worst pair automatically. Its obstruction function groups finite worlds by visible input and returns both extreme witnesses and the midpoint estimator for every group. Adapt the observation and integer target maps to test other finite scalar problems with absolute loss. This suggests a sharper question about the value of paired information. Keep the domain explicit. Seek a counterexample to each extension before generalizing. Record proof dependencies, boundary instances and independently checkable certificates. Do not force a theorem into a seed-based study.

## Hand off or stop

For a paired comparison, put the returned design_sha256 string in the optional study plan field `design`, include its required `controls`, and pass the original JSON as another `--asset`. Record the selected probe, actual outcome, receipt and derivation in the study rationale. Replay checks the digest, existence of a recommended probe and retention of controls. It cannot verify execution or chronological precedence. Changing the design changes the plan identity. Existing studies without this field remain valid.

Use EI for execution and artifact provenance. Compare the simplest matched alternative, replacement of the proposed component and interactions where relevant. Stop the advantage claim on equivalence. Preserve a negative result, the witness and the smallest condition that could reopen it. Keep engineering reproducibility, mathematical validity and novelty separate. Only the project's authorized review process can promote evidence.

## Evaluate the workflow itself

Before claiming improved discovery, compare agents with and without the workflow on fresh, publicly usable problems. Freeze problem prefixes, model, tools, search access, tokens, time, failure policy and scoring. Exclude solved suffixes and compare independent sessions in randomized order. For known historical examples label the exercise retrospective and check for memorization. Blind reviewers to condition and count independently verified useful decisions per budget, false novelty claims, missed viable directions and cost to the first discriminating witness. Retain failed runs. Report paired uncertainty by problem, not by individual responses. More proposals, complete forms and successful tool exits do not establish improvement.
