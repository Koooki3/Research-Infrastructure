# Review exploratory results

Use this review after a search or diagnostic sequence, especially when a
discarded attempt or an unexpected outcome changes the next decision. It reads
local files without opening the ledger or running experiments. Keep unpublished
histories and raw logs local.

## Run the synthetic example

In a local scratch directory, save the output of the first command as
`history.json`. Run the second command from the checkout with the path to that
file.

~~~sh
python examples/judgment.py
python -m ri judgment history.json --design examples/design.json
~~~

The example includes a single compatible explanation, an overlap, an
unpredicted outcome, a declared fresh confirmation and a method failure.
Change the confirmation's `sample` to `s2` to see
`UNVERIFIED_OR_REUSED`. Change `review.changes_decision` to false for
`STOP`, or set `remaining_ms` below `next_cost_ms` for `PAUSE` when the
decision can still change. These edits are for the synthetic example.

## Record the history

The JSON object has `design_sha256`, `trials` and `review`. Use the SHA-256
of the exact design file reported by `ri design DESIGN`. Predictions come
from that design's probes. Keep the original design and its timestamped receipt
outside the tool when making a claim about what was predicted in advance.

Each trial has the following fields.

| Fields | Meaning |
|---|---|
| `id`, `variant`, `record` | Unique run ID, variant and locator for the local source record. The tool does not open the locator. |
| `parent`, `sample` | Earlier trial ID for a branch or resume, or null. Sample identity for the evaluation data used. |
| `probe`, `task`, `evaluator`, `baseline`, `budget_ms` | Probe name in the design and declared comparison conditions. Record the baseline and evaluator versions. |
| `phase`, `status`, `outcome` | `selection` or `confirmation`; `completed`, `method_failure`, `infrastructure_failure` or `incomplete`. Only completed trials have an outcome identifier. Others use null. |
| `disposition`, `reason` | `kept`, `discarded` or `unresolved` and the reason. Include failed and discarded attempts. |

Trials are in recorded order. Groups share task, evaluator, baseline, budget
and probe. Check the underlying records for differences in information,
tuning effort, stopping rules and shared samples before comparing variants.
If only winners survived, record that limitation in the review or source
records. An empty history provides no evidence.

`SINGLE_COMPATIBLE` means one listed hypothesis predicts the outcome.
`OVERLAP` retains all compatible hypotheses, even when their actions agree.
`UNPREDICTED` means none predicts it. Audit measurement and missing
explanations, retain the original outcome, and version any revised design.
`NO_RESULT` preserves failures and unfinished trials without treating them
as scores. Repeated method failures can limit feasibility in the recorded
conditions. Infrastructure failures leave the scientific question open.

`FRESH_DECLARED` requires a completed confirmation and a previously kept,
completed selection of the same
variant in the same declared comparison context, a new sample ID and no
parent. A later discard in that context removes the earlier selection.
Failed or unfinished confirmations receive `NO_CONFIRMATION_RESULT`.
It checks declarations only. Check actual data overlap, prior exposure,
selection policy and lineage independently. A repeated checkpoint evaluation
is not an independent training run. No match or freshness label establishes
a causal claim or scientific confirmation.

## Review the next investment

In `review`, record `simple_alternative`, `if_supported`, `if_undermined`,
`alternative_use`, `checkpoint` and `exit_rule` as text. Compare the
question's practical value with the strongest simple alternative. Draft the
conclusion if the proposed explanation holds and if the simple alternative
matches. If both conclusions lead to the same decision, reconsider the test.
Use the design's `stakes`, `closest_work` and `falsifier` to ground this
review.

Set `remaining_ms`, `next_cost_ms` and `changes_decision` explicitly.
Include analysis cost in the next estimate and name the best alternative use
of the remaining budget. The advice is `STOP` when the declared next test
cannot change the decision, `PAUSE` when it exceeds the remaining budget,
and `CONTINUE_TO_CHECKPOINT` otherwise. A budget stop does not refute a
hypothesis. The tool does not assess the truth of the declarations, allocate
resources, or authorize execution. Reopen or pivot only with a stated
trigger and a revised question or test.

For an optional study handoff, set the plan's `judgment` to the returned
`judgment_sha256`, retain the corresponding `design` and its controls,
and pass both files as `--asset` arguments. Study replay checks the
references and reports the advisory recommendation. Existing plans remain
valid without this field. A study still needs its own paired selection and
fresh confirmation. Use EI for execution provenance and separate review for
mathematical validity and novelty.

## Source

The review questions are adapted from
[WritingAIPaper](https://github.com/hzwer/WritingAIPaper/tree/2019d98440eca8b0776dbe5297fadcf7245c6d4a/skills)
at commit `2019d98440eca8b0776dbe5297fadcf7245c6d4a`.
[Research taste](https://github.com/hzwer/WritingAIPaper/blob/2019d98440eca8b0776dbe5297fadcf7245c6d4a/skills/research-taste.md)
and [research insight](https://github.com/hzwer/WritingAIPaper/blob/2019d98440eca8b0776dbe5297fadcf7245c6d4a/skills/research-insight.md)
inform question value and the simplest alternative.
[Research discovery](https://github.com/hzwer/WritingAIPaper/blob/2019d98440eca8b0776dbe5297fadcf7245c6d4a/skills/research-discovery.md)
informs the history review.
[Rough first draft](https://github.com/hzwer/WritingAIPaper/blob/2019d98440eca8b0776dbe5297fadcf7245c6d4a/skills/rough-first-draft.md)
informs the two possible conclusions.
[Early stopping](https://github.com/hzwer/WritingAIPaper/blob/2019d98440eca8b0776dbe5297fadcf7245c6d4a/skills/early-stopping.md)
informs the comparison of remaining costs. The local implementation reuses
RI's design and study contracts. No upstream skill is installed.
