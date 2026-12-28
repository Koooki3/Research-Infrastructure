"""Review declared exploratory observations against a frozen diagnostic design."""
from pathlib import Path
from typing import Any

from .contracts import RIError, digest, from_json, integer, read_artifact
from .design import design, fields


def judgment(history: Path, design_path: Path) -> dict[str, Any]:
    """Compare recorded outcomes with predictions without promoting scientific claims."""
    diagnostic = design(design_path)
    raw = read_artifact(history)
    row = from_json(raw)
    fields(row, "design_sha256 trials review")
    if row["design_sha256"] != diagnostic["design_sha256"]:
        raise RIError("judgment design mismatch")
    if not isinstance(row["trials"], list):
        raise RIError("expected trial history")
    seen_ids: set[str] = set()
    seen_samples: set[str] = set()
    selection_contexts: set[tuple[str, str, str, int, str, str]] = set()
    trials = []
    groups: dict[tuple[str, str, str, int, str], list[str]] = {}
    for trial in row["trials"]:
        fields(trial, "parent budget_ms outcome",
               "id probe variant task evaluator baseline sample phase status disposition reason record")
        name, probe = trial["id"], trial["probe"]
        if name in seen_ids or probe not in diagnostic["probes"]:
            raise RIError("duplicate trial or unknown probe")
        if trial["parent"] is not None and (
            not isinstance(trial["parent"], str) or trial["parent"] not in seen_ids
        ):
            raise RIError("parent must refer to an earlier trial")
        if trial["phase"] not in ("selection", "confirmation"):
            raise RIError("unknown trial phase")
        if trial["status"] not in ("completed", "method_failure", "infrastructure_failure", "incomplete"):
            raise RIError("unknown trial status")
        if trial["disposition"] not in ("kept", "discarded", "unresolved"):
            raise RIError("unknown trial disposition")
        budget = integer(trial["budget_ms"], 1, 2**63 - 1)
        sample, variant = trial["sample"], trial["variant"]
        context = (trial["task"], trial["evaluator"], trial["baseline"], budget, probe)
        selection_context = (*context, variant)
        phase = "SELECTION_ONLY"
        if trial["phase"] == "confirmation":
            phase = ("NO_CONFIRMATION_RESULT" if trial["status"] != "completed" else
                     "FRESH_DECLARED" if sample not in seen_samples and trial["parent"] is None
                     and selection_context in selection_contexts else "UNVERIFIED_OR_REUSED")
        outcome = trial["outcome"]
        if trial["status"] == "completed":
            if not isinstance(outcome, str) or not outcome.isidentifier():
                raise RIError("completed trial requires an outcome identifier")
            branch = diagnostic["probes"][probe]["branches"].get(outcome)
            compatible = [] if branch is None else branch["hypotheses"]
            match = ("UNPREDICTED" if not compatible else
                     "OVERLAP" if len(compatible) > 1 else "SINGLE_COMPATIBLE")
        else:
            if outcome is not None:
                raise RIError("unfinished or failed trial cannot have an outcome")
            compatible, match = [], "NO_RESULT"
        if trial["phase"] == "selection":
            if trial["status"] == "completed" and trial["disposition"] == "kept":
                selection_contexts.add(selection_context)
            elif trial["disposition"] == "discarded":
                selection_contexts.discard(selection_context)
        groups.setdefault(context, []).append(name)
        trials.append(dict(id=name, variant=variant, probe=probe, parent=trial["parent"], sample=sample,
                           status=trial["status"], declared_phase=trial["phase"], phase=phase,
                           outcome=outcome, match=match, compatible=compatible, record=trial["record"],
                           disposition=trial["disposition"], reason=trial["reason"]))
        seen_ids.add(name)
        seen_samples.add(sample)
    review = row["review"]
    fields(review, "remaining_ms next_cost_ms changes_decision",
           "simple_alternative if_supported if_undermined alternative_use checkpoint exit_rule")
    remaining = integer(review["remaining_ms"], 0, 2**63 - 1)
    cost = integer(review["next_cost_ms"], 1, 2**63 - 1)
    if type(review["changes_decision"]) is not bool:
        raise RIError("changes_decision must be boolean")
    recommendation = ("STOP" if not review["changes_decision"] else
                      "PAUSE" if cost > remaining else "CONTINUE_TO_CHECKPOINT")
    return dict(scope="EXPLORATORY_ONLY", judgment_sha256=digest(raw),
                design_sha256=diagnostic["design_sha256"], controls=diagnostic["controls"],
                trials=trials, groups=[dict(task=t, evaluator=e, baseline=b, budget_ms=m, probe=p,
                                           trials=ids) for (t, e, b, m, p), ids in groups.items()],
                recommendation=recommendation, review=review)
