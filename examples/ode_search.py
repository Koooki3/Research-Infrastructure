"""A resumable bounded search over an ODE integrator's method and resolution."""
from __future__ import annotations

import argparse
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ri.campaign import Campaigns, Sensitivity  # noqa: E402
from ri.campaign_runner import execute  # noqa: E402
from ri.contracts import Protocol, RIError, canonical, digest, from_json  # noqa: E402
from ri.ledger import Ledger  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="an ignored local experiment directory")
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    root = args.workspace.resolve()
    root.mkdir(parents=True, exist_ok=True)
    keyfile = root / "execution.key"
    if not keyfile.exists():
        import os

        with os.fdopen(os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(secrets.token_bytes(32))
    key = keyfile.read_bytes()
    ledger = Ledger(root / "research.db")
    ledger.init("algorithm")
    campaigns = Campaigns(ledger)
    campaigns.initialize()
    spec = Protocol((119, 307, 601), "min", 0.0005, -0.025, 2, 16, 8)
    evaluator = Path(__file__).with_name("ode_evaluator.py").read_bytes()
    marker = root / "campaign.json"
    if marker.exists():
        campaign = from_json(marker.read_bytes())["id"]
    else:
        question = ledger.question("Can a fixed-step integrator reduce error per compute cost on damped oscillators?")
        h = ledger.hypothesis(question, "Alternative method and step count improve the paired search objective",
                              "The tested candidate is worse on every seed", "Gain comes from extra function calls")
        campaign = campaigns.create(h, spec, evaluator=evaluator,
                                    dataset=b'{"max_nfe":72,"stage_cost":0.00018,"systems_per_seed":48}',
                                    initial=b'{"method":"euler","steps":32}', key=key,
                                    budget_ms=25_000, deadline=int(time.time()) + 3_600,
                                    sensitivity=Sensitivity.PUBLIC)
        marker.write_text(canonical({"id": campaign}), encoding="utf-8")
    discovered = []
    for _ in range(args.rounds):
        state = campaigns.status(campaign)
        if state["state"] != "OPEN":
            break
        baseline, config = campaigns.current_configuration(campaign)
        already = {record["candidate"]: record for record in state["history"] if record["baseline"] == baseline}
        methods = ["euler", "heun", "rk4"]
        resolutions = [config["steps"], max(4, config["steps"] // 2), min(128, config["steps"] * 2)]
        for settings in ({"method": method, "steps": steps} for steps in dict.fromkeys(resolutions)
                         for method in methods):
            proposal = canonical(settings).encode()
            candidate = digest(proposal)
            if candidate == baseline:
                continue
            last = already.get(candidate)
            if last and last["disposition"] not in {"PENDING", "EXPIRED", "RETRYABLE"}:
                continue
            trial = campaigns.propose(campaign, proposal, "Evaluate a neighboring method or step count",
                                      expected=baseline, expected_revision=state["sequence"])
            try:
                result = execute(campaigns, trial, "numerical-search", key, digest(evaluator))
            except RIError as error:
                if "trial is terminal or out of attempt budget" in str(error):
                    continue
                if "has a live attempt" in str(error):
                    print(canonical({"campaign": campaign, "waiting_for_attempt": trial}))
                    return
                raise
            discovered.append({"config": settings, **result})
            break
        else:
            break
    _, final = campaigns.current_configuration(campaign)
    latest = campaigns.status(campaign)
    print(canonical({"campaign": campaign, "final_config": final,
                     "evaluated_this_invocation": discovered, "sequence": latest["sequence"],
                     "state": latest["state"], "remaining_ms": latest["remaining_ms"],
                     "evaluated_total": sum(item["receipt"] is not None for item in latest["history"])}))


if __name__ == "__main__":
    main()
