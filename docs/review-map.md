# Replay a claim review

`review-map` checks the declared mapping between a frozen manuscript, evidence,
first-round reviews and author dispositions. It does not establish scientific
validity, reviewer independence or publication readiness. Keep unpublished
files local. The command does not open a ledger or run experiments.

## Try the example

From the checkout, choose two new local directories. The example writes synthetic
files and refuses to overwrite an existing directory.

~~~sh
python -m examples.review_map work/review-clean
python -m ri review-map work/review-clean/manifest.json
python -m examples.review_map work/review-opposed --opposed
python -m ri review-map work/review-opposed/manifest.json
~~~

Exit 0 means `MAPPED`, exit 1 means `ISSUES`, and exit 2 indicates invalid input
or stale bytes. The opposed example retains the objection and disagreement even
when the author accepts the review. No score averages away individual objections.

## Prepare a package

Place `manifest.json` beside the local inputs. Each file reference has `path`
and `sha256` fields. Paths must resolve within the package directory. Hash the
original bytes, including line endings. Text inputs use UTF-8 without BOM.

| File | Fields |
|---|---|
| Manifest | `manuscript` and `claims` references, `evidence` list, `reviews` references, `decisions` reference |
| Claim index | `manuscript_sha256`, `claims` list with `id` and `quote` |
| Evidence entry | `id`, `claim`, `stance` (`support` or `refute`), `asset` reference |
| Review transcription | `reviewer`, `independent` (true), `manuscript_sha256`, `context_sha256`, `source` reference, `findings` list |
| Finding | `claim`, `verdict` (`support`, `oppose`, `uncertain`), `evidence` IDs, `quote` from the review source, `reason` |
| Author decisions | `manuscript_sha256`, `review_sha256` list in manifest order, `decisions` list with `reviewer`, `claim`, `disposition` (`accept`, `contest`, `defer`), `reason` |

The claim index is external and the manuscript remains unchanged. Each quote
must occur exactly once in the original manuscript or review source. Provide
at least two distinct first-round review sources and reviewer IDs. The same
review text with different line endings is rejected. Record each review before
author disposition and retain the original source. Independence and chronology
remain declarations that must be checked against external records.

Compute the review context with `ri.contracts.identity` on
`["ri-review-map-v1", manifest["manuscript"], manifest["claims"], manifest["evidence"]]`.
The example generator shows the exact construction. Changing any indexed claim,
evidence reference, order or bytes requires a new context and new review records.
For a source used by several claims, repeat the same asset reference under a
distinct evidence ID per claim. Each reviewer must link every declared evidence
ID for that claim. An empty evidence file is rejected.

The output retains each finding and author decision. Missing reviews, unreviewed
evidence, missing support, counterevidence, objections, disagreements and
unresolved dispositions produce issues. `MAPPED` covers the supplied index only.
The tool cannot discover omitted scientific claims, assess whether a quotation
supports a claim, establish reviewer independence or authenticate a source.
Check those questions and preserve the original first-round records separately.
