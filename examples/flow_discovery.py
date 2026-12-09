"""Run the literature-to-holdout study through real isolated Git candidates."""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flow_candidates import ANGLE, HALF_BLEND, INVALID, UNIFORM  # noqa: E402
from ri.campaign import Campaigns, DataPurpose, Sensitivity  # noqa: E402
from ri.campaign_runner import execute  # noqa: E402
from ri.contracts import Protocol, canonical, digest, from_json  # noqa: E402
from ri.discovery import Discovery, LiteratureEvidence, ResearchPlan, ValidationContract  # noqa: E402
from ri.engineering import git  # noqa: E402
from ri.git_candidate import engineering_check, snapshot  # noqa: E402
from ri.ledger import Ledger  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FORMULA = "v(t)=((1-t)^2+t^2*sigma^2); dx/dt=(v'(t)/(2v(t)))*x; x(1)=sigma*x(0)"


def commit(repository: Path, message: str) -> str:
    git(repository, "add", "mesh.py")
    git(repository, "-c", "user.name=RI Study Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", message)
    return git(repository, "rev-parse", "HEAD").decode().strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--ewk", type=Path, required=True)
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, mode=0o700)
    study = (ROOT / "outputs" / "RI-v0.3-flow-protocol.json").read_bytes()
    plan = from_json(study)
    repo = work / "source"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "mesh.py").write_text(UNIFORM, encoding="utf-8", newline="\n")
    base = commit(repo, "Uniform midpoint mesh")
    key = secrets.token_bytes(32)
    with os.fdopen(os.open(work / "operator.key", os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(key)
    ledger = Ledger(work / "research.db")
    ledger.init("algorithm")
    campaign = Campaigns(ledger)
    discovery = Discovery(ledger)
    question = ledger.question(plan["question"])
    hypotheses = [ledger.hypothesis(question, prediction, "A paired stratum or validation shift contradicts the predicted ordering",
                                    plan["hypotheses"][1 - index]) for index, prediction in enumerate(plan["hypotheses"])]
    sources = [discovery.literature(question, LiteratureEvidence(
        "https://arxiv.org/abs/2210.02747v2", "Lipman et al. (ICLR 2023), Flow Matching for Generative Modeling",
        "Gaussian probability paths support exact field analyses in tractable special cases.",
        "This study tests a fixed scalar field, without training a neural estimator.")),
        discovery.literature(question, LiteratureEvidence(
        "https://arxiv.org/abs/2609.39488", "Levy and Elad (2026), Correcting CondOT preprint",
        "Explicit midpoint finite-step error for Gaussian flow matching depends on the noise schedule.",
        "Our experiment changes the time mesh while keeping the Gaussian path fixed. The preprint is prior art."))]
    theory = discovery.observe(question, "ANALYTIC_DERIVATION", digest(FORMULA.encode()), FORMULA)
    deadline = int(time.time()) + 3600
    grant = campaign.authorize(key, budget_ms=plan["budget"]["grant_ms"], deadline=deadline,
                               purpose="one fixed Gaussian flow study")
    evaluator = Path(__file__).with_name("flow_oracle.py").read_bytes()
    initial = snapshot(repo, base, base, "mesh.py")
    stages = {}
    for phase, purpose in (("search", DataPurpose.SEARCH), ("validation", DataPurpose.VALIDATION),
                           ("final_holdout", DataPurpose.FINAL_HOLDOUT)):
        data = {k: v for k, v in plan[phase].items() if k != "seeds"}
        protocol = Protocol(tuple(plan[phase]["seeds"]), "min", 1e-6, -1e-6, 1, 6, 6)
        stages[phase] = campaign.create(hypotheses[0], protocol, evaluator=evaluator,
                                       dataset=canonical(data).encode(), initial=initial,
                                       key=key, budget_ms=plan["budget"]["campaign_ms"], deadline=deadline,
                                       sensitivity=Sensitivity.PRIVATE, data_purpose=purpose, git_candidate=True,
                                       grant=grant, reason=f"frozen {phase} data")
    aggregate = []

    def evaluate(phase: str, label: str, source: str, information: float) -> dict:
        item = ResearchPlan(hypotheses[0], label, "Paired improvement against the current reference at fixed NFE",
                            {"search": "pilot", "validation": "validation", "final_holdout": "holdout"}[phase],
                            information, 0.9, 6000)
        experiment = discovery.plan(question, item,
                                    validation=ValidationContract("relative standard deviation error", 1e-6, -1e-6))
        selected = discovery.next_plan(question, campaign.status(stages[phase])["remaining_ms"])
        if selected is None or selected["id"] != experiment:
            raise RuntimeError("requested experiment is not the highest-ranked affordable plan")
        # A separate candidate commit is located in a clean detached EI worktree. The approved
        # snapshot and receipt are persisted by RI, while public Agent code sees neither operator asset.
        (repo / "mesh.py").write_text(source, encoding="utf-8", newline="\n")
        if not git(repo, "status", "--porcelain"):
            revision = git(repo, "rev-parse", "HEAD").decode().strip()
        else:
            revision = commit(repo, label)
        candidate_tree = work / f"candidate-{len(aggregate)}"
        git(repo, "worktree", "add", "--detach", str(candidate_tree), revision)
        try:
            candidate, receipt = engineering_check(candidate_tree, base, revision, "mesh.py", args.ewk,
                                                   work / f"ei-{len(aggregate)}.json")
            before = campaign.status(stages[phase])
            trial = campaign.propose(stages[phase], candidate, label, expected=before["incumbent"],
                                     expected_revision=before["sequence"], engineering=receipt, operator_key=key)
            discovery.bind_trial(question, experiment, trial)
            if phase == "final_holdout":
                campaign.authorize_final(trial, key)
            result = execute(campaign, trial, "gaussian-study-operator", key, digest(evaluator))
            feedback = campaign.research_feedback(trial, result["run"], key)
        finally:
            if not git(candidate_tree, "status", "--porcelain"):
                git(repo, "worktree", "remove", str(candidate_tree))
        observation = discovery.observe_run(question, trial, result["run"], key,
                                            f"{phase}/{label}: {feedback['outcome']} {result['decision']}")
        verdict = {"PROMOTE": "SUPPORTS", "FALSIFIED": "OPPOSES",
                   "INVALID": "INVALID"}.get(result["decision"], "INCONCLUSIVE")
        assessment = discovery.assess(question, experiment, verdict,
                                      f"{label}, {phase}: {feedback['signed_effect']}", [theory, observation])
        report = {"phase": phase, "proposal": label, "candidate_commit": revision, "assessment": assessment,
                  "verdict": verdict, "result": result, "feedback": feedback,
                  "engineering_receipt_sha256": digest(receipt)}
        aggregate.append(report)
        return report

    first = evaluate("search", "Angle-balanced mesh", ANGLE, .9)
    follow_up = ("Blend as a mechanism contrast" if first["verdict"] == "SUPPORTS" else "Blend as an alternative")
    second = evaluate("search", follow_up, HALF_BLEND, .75)
    evaluate("search", "Invalid mesh negative control", INVALID, .6)
    promoted = next((row for row in reversed((first, second)) if row["result"]["disposition"] == "PROMOTED"), None)
    claim = None
    if promoted is not None:
        chosen = ANGLE if promoted is first else HALF_BLEND
        validated = evaluate("validation", "Frozen winner on independent validation", chosen, .9)
        if validated["verdict"] == "SUPPORTS":
            heldout = evaluate("final_holdout", "Frozen winner on one-shot final holdout", chosen, .95)
            if heldout["verdict"] == "SUPPORTS":
                supports = [validated["assessment"], heldout["assessment"]]
                oppositions = [row["assessment"] for row in aggregate if row["verdict"] == "OPPOSES"]
                claim = discovery.claim(question, "RI experiment operator",
                    f"{promoted['proposal']} improved all observed paired final-holdout seeds over uniform time.",
                    plan["interpretation"], supports, oppositions,
                    assumptions=("Exact scalar Gaussian velocity", "Fixed explicit midpoint budget"),
                    open_questions=("Transfer to learned velocity fields and multidimensional paths",))
    report = {"protocol_sha256": hashlib.sha256(study).hexdigest(), "question": question, "hypotheses": hypotheses,
              "literature": sources, "claim": claim, "grant": grant, "experiments": aggregate,
              "research_records": discovery.records(question), "next_plan": discovery.next_plan(question, 6000)}
    (work / "study-result.json").write_text(canonical(report), encoding="utf-8")
    print(canonical({"claim": claim, "phases": [(row["phase"], row["proposal"], row["verdict"]) for row in aggregate]}))


if __name__ == "__main__":
    main()
