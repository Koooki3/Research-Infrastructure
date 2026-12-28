"""Compare diagnostic probes offline before investing in a candidate."""
from pathlib import Path
from typing import Any

from .contracts import RIError, digest, from_json, integer, read_artifact


def fields(row: Any, keys: str, prose: str = "") -> None:
    if not isinstance(row, dict) or set(row) != set((keys + " " + prose).split()):
        raise RIError(f"expected fields {keys} {prose}")
    for key in prose.split():
        value = row[key]
        if not isinstance(value, str) or not value.strip() or not value.isprintable():
            raise RIError(f"invalid {key}")


def _names(values: Any) -> None:
    if (not values or any(not isinstance(v, str) or not v.isidentifier() for v in values)
            or len(set(values)) != len(values)):
        raise RIError("expected distinct identifiers")


def check_controls(values: Any) -> None:
    if not isinstance(values, list):
        raise RIError("expected controls list")
    _names(values)
    if {"baseline", "candidate", "seed"}.intersection(values):
        raise RIError("reserved control name")


def design(path: Path) -> dict[str, Any]:
    raw = read_artifact(path)
    row = from_json(raw)
    fields(row, "budget_ms hypotheses probes controls",
           "question observation stakes closest_work difference invariant construction falsifier")
    check_controls(row["controls"])
    budget = integer(row["budget_ms"], 1, 2**63 - 1)
    hypotheses, probes = row["hypotheses"], row["probes"]
    for table in (hypotheses, probes):
        if not isinstance(table, dict):
            raise RIError("expected named entries")
        _names(table)
    if len(hypotheses) < 2:
        raise RIError("need competing explanations")
    actions = {}
    for name, h in hypotheses.items():
        fields(h, "", "mechanism action")
        _names([h["action"]])
        actions[name] = h["action"]

    # Predictions may overlap. Count distinct decisions, not stories or outcomes.
    initial = len(set(actions.values()))
    ranking = []
    reports = {}
    for name, probe in probes.items():
        fields(probe, "cost_ms predictions", "test")
        cost = integer(probe["cost_ms"], 1, 2**63 - 1)
        predictions = probe["predictions"]
        if not isinstance(predictions, dict) or predictions.keys() != hypotheses.keys():
            raise RIError("predict every hypothesis exactly once")
        possible: dict[str, list[str]] = {}
        for h, outcomes in predictions.items():
            if not isinstance(outcomes, list):
                raise RIError("expected outcome list")
            _names(outcomes)
            for outcome in outcomes:
                possible.setdefault(outcome, []).append(h)
        branches = {o: {"hypotheses": sorted(hs), "actions": sorted({actions[h] for h in hs})}
                    for o, hs in possible.items()}
        worst = max(len(b["actions"]) for b in branches.values())
        reports[name] = {"worst_actions": worst, "branches": branches, "cost_ms": cost,
                         "affordable": cost <= budget}
        if cost <= budget and worst < initial:
            ranking.append((worst, cost, name))
    selected = min(ranking)[2] if ranking else None
    reason = ("probe" if selected else "same_action" if initial == 1 else
              "over_budget" if all(p["cost_ms"] > budget for p in probes.values())
              else "no_guaranteed_split")
    return {"advisory_only": True, "design_sha256": digest(raw), "initial_actions": initial,
            "probe": selected, "reason": reason, "probes": reports, "controls": row["controls"]}
