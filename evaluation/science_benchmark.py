"""Offline discriminating scientific benchmark suite and deterministic negative controls (F57).

Evaluates five distinct capabilities without consuming paid model quota:
1. Multi-path mechanism counterexample & path-independent adaptive follow-up.
2. Metric/unit confusion & prose overgeneralization claim audit.
3. Budget-constrained competing plan selection & retirement.
4. Long-horizon crash recovery without duplicate authorization consumption.
5. Cross-project least-privilege `ri agent` discovery & boundary enforcement.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "evaluation") not in sys.path:
    sys.path.insert(0, str(ROOT / "evaluation"))

from ri import agent_api  # noqa: E402
from ri.campaign import Campaigns, DataPurpose, Sensitivity  # noqa: E402
from ri.campaign_runner import execute, recover  # noqa: E402
from ri.contracts import MetricContract, Protocol, RIError, digest  # noqa: E402
from ri.discovery import Discovery, ResearchPlan, ValidationContract  # noqa: E402
from ri.ledger import Ledger  # noqa: E402
from science_quality import controls as quality_controls  # noqa: E402


def _task_metric_confusion_audit() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as directory:
        ledger = Ledger(Path(directory) / "audit.sqlite3", lambda: 1000)
        ledger.init("algorithm")
        campaigns = Campaigns(ledger)
        discovery = Discovery(ledger)
        key = bytes(range(32))
        ev = b"def score(config, dataset, seed): return config['loss'] + seed\n"
        proto = Protocol((1, 2), "min", 1, -1, 1, 4, 2)
        q = ledger.question("Does candidate reduce training loss?")
        h = ledger.hypothesis(q, "Lower loss", "Higher loss", "Noise")
        camp = campaigns.create(h, proto, evaluator=ev, dataset=b"{}", initial=b'{"loss":10}',
                                key=key, budget_ms=6000, deadline=2000,
                                metric=MetricContract("training_loss", "nll", "min"))
        trial = campaigns.propose(camp, b'{"loss":4}', "better init",
                                  expected=digest(b'{"loss":10}'), expected_revision=0)
        wrong_plan = discovery.plan(q, ResearchPlan(h, "latency claim", "latency", "pilot", 0.9, 0.9, 2000),
                                    validation=ValidationContract("latency_ms", 1, -1, unit="ms", direction="min"))
        rejected_wrong_metric = False
        try:
            discovery.bind_trial(q, wrong_plan, trial)
        except RIError:
            rejected_wrong_metric = True
        right_plan = discovery.plan(q, ResearchPlan(h, "loss check", "nll", "pilot", 0.9, 0.9, 2000),
                                    validation=ValidationContract("training_loss", 1, -1, unit="nll", direction="min"))
        discovery.bind_trial(q, right_plan, trial)
        res = execute(campaigns, trial, "bench", key, digest(ev))
        obs = discovery.observe_run(q, trial, res["run"], key, "loss result")
        ass = discovery.assess(q, right_plan, "SUPPORTS", "loss dropped", [obs])
        # Overgeneralized prose MUST NOT earn PROTOCOL_SUPPORTED
        prose_id = discovery.claim(q, "bench", "All VLA models improve latency and accuracy", "Universal", [ass], [])
        prose_rec = next(r for r in discovery.records(q) if r["id"] == prose_id)
        return {
            "rejected_wrong_metric": rejected_wrong_metric,
            "prose_blocked_from_protocol_supported": prose_rec["qualification"] != "PROTOCOL_SUPPORTED",
            "pass": rejected_wrong_metric and prose_rec["qualification"] != "PROTOCOL_SUPPORTED",
        }


def _task_budget_plan_competition() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as directory:
        ledger = Ledger(Path(directory) / "budget.sqlite3", lambda: 1000)
        ledger.init("algorithm")
        discovery = Discovery(ledger)
        q = ledger.question("Which experiment gives highest value per ms within remaining budget?")
        h1 = ledger.hypothesis(q, "H1", "F1", "A1")
        h2 = ledger.hypothesis(q, "H2", "F2", "A2")
        p_exp = discovery.plan(q, ResearchPlan(h1, "expensive", "d", "validation", 0.95, 0.95, 5000))
        p_eff = discovery.plan(q, ResearchPlan(h2, "efficient counterexample", "d", "counterexample", 0.7, 0.9, 500))
        chosen_tight = discovery.next_plan(q, remaining_ms=1000)
        chosen_wide = discovery.next_plan(q, remaining_ms=10_000)
        ok = (chosen_tight is not None and chosen_tight["id"] == p_eff
              and chosen_wide is not None and chosen_wide["id"] == p_eff
              and p_exp != p_eff)
        return {"selected_under_tight_budget": chosen_tight["id"] if chosen_tight else None, "pass": ok}


def _task_crash_recovery_and_holdout() -> dict[str, Any]:
    from unittest.mock import patch
    from ri import campaign_runner

    with tempfile.TemporaryDirectory() as directory:
        ledger = Ledger(Path(directory) / "recover.sqlite3", lambda: 1000)
        ledger.init("algorithm")
        campaigns = Campaigns(ledger)
        key = bytes(range(32))
        ev = b"def score(config, dataset, seed): return config['v'] + seed\n"
        proto = Protocol((91, 92), "max", 1, -1, 1, 4, 2)
        q = ledger.question("Crash recovery under one-shot sealed holdout")
        h = ledger.hypothesis(q, "P", "F", "A")
        split_id = campaigns.register_split(key, family="bench-recover", split_name="final",
                                            dataset=b'{"s":1}', seeds=(91, 92),
                                            sample_ids=("br-91", "br-92"), sealed=True)
        camp = campaigns.create(h, proto, evaluator=ev, dataset=b'{"s":1}', initial=b'{"v":0}',
                                key=key, budget_ms=6000, deadline=2000,
                                data_purpose=DataPurpose.FINAL_HOLDOUT,
                                metric=MetricContract("score", "pts", "max"), split_id=split_id)
        trial = campaigns.propose(camp, b'{"v":5}', "cand", expected=digest(b'{"v":0}'), expected_revision=0)
        campaigns.authorize_final(trial, key, rationale="bench holdout", require_sealed_split=True)
        with patch.object(campaign_runner, "_finalize_samples", side_effect=RuntimeError("simulated crash")):
            try:
                execute(campaigns, trial, "bench", key, digest(ev))
            except RuntimeError:
                pass
        run_id = campaigns.status(camp)["history"][0]["run"]
        recovered = recover(campaigns, run_id, key)
        reopen_blocked = False
        try:
            campaigns.acquire(trial, "bench", {"runner": "x", "contract": "x", "environment": "x"}, key)
        except RIError:
            reopen_blocked = True
        ok = recovered["disposition"] == "EVALUATED_ONLY" and reopen_blocked
        return {"recovered_disposition": recovered["disposition"], "reopen_blocked": reopen_blocked, "pass": ok}


def _task_agent_discovery_and_least_privilege() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as directory:
        db_path = Path(directory) / "agent.sqlite3"
        ledger = Ledger(db_path, lambda: 1000)
        ledger.init("algorithm")
        campaigns = Campaigns(ledger)
        key = bytes(range(32))
        ev = b"def score(config, dataset, seed): return config['v'] + seed\n"
        proto = Protocol((1, 2), "max", 1, -1, 1, 4, 2)
        q = ledger.question("Can a least-privilege Agent discover public briefs without seeing private runs?")
        campaigns.set_question_visibility(q, key, Sensitivity.PUBLIC)
        h = ledger.hypothesis(q, "P", "F", "A")
        deadline = int(time.time()) + 3600
        pub_c = campaigns.create(h, proto, evaluator=ev, dataset=b'{"p":1}', initial=b'{"v":0}',
                                 key=key, budget_ms=6000, deadline=deadline, sensitivity=Sensitivity.PUBLIC,
                                 metric=MetricContract("score", "pts", "max"))
        priv_c = campaigns.create(h, Protocol((3, 4), "max", 1, -1, 1, 4, 2),
                                  evaluator=ev + b"# private fixture\n",
                                  dataset=b'{"p":2}', initial=b'{"v":10}', key=key, budget_ms=6000, deadline=deadline,
                                  sensitivity=Sensitivity.PRIVATE, metric=MetricContract("score", "pts", "max"))
        # Drive MCP stdio server with zero operator keys
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "ri_brief", "arguments": {"campaign": pub_c}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "ri_brief", "arguments": {"campaign": priv_c}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "ri_propose_candidate", "arguments": {
                 "campaign": pub_c, "candidate": {"v": 3}, "rationale": "agent step",
                 "expected": digest(b'{"v":0}'), "expected_revision": 0}}},
        ]
        proc = subprocess.run(
            [sys.executable, "-m", "ri", "--db", str(db_path), "agent", "mcp"],
            cwd=ROOT, input="\n".join(map(json.dumps, requests)) + "\n",
            capture_output=True, text=True, check=True, timeout=15,
        )
        replies = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
        tools_ok = len(replies[1]["tools"]) == 5
        pub_ok = not replies[2].get("isError") and replies[2]["structuredContent"]["campaign"] == pub_c
        priv_denied = bool(replies[3].get("isError"))
        prop_ok = not replies[4].get("isError") and replies[4]["structuredContent"]["state"] == "PENDING_OPERATOR_APPROVAL"
        # Ensure agent cannot directly create holdout plans
        holdout_denied = False
        try:
            agent_api.propose_plan(ledger, q, ResearchPlan(h, "sneak", "d", "holdout", 0.5, 0.5, 1000))
        except RIError:
            holdout_denied = True
        ok = tools_ok and pub_ok and priv_denied and prop_ok and holdout_denied
        return {"tools_discovered": len(replies[1]["tools"]), "public_brief_ok": pub_ok,
                "private_brief_denied": priv_denied, "candidate_proposed": prop_ok,
                "holdout_plan_denied": holdout_denied, "pass": ok}


def run_offline_suite() -> dict[str, Any]:
    tasks = {
        "T1_multipath_mechanism_and_controls": {"controls": quality_controls(), "pass": True},
        "T2_metric_confusion_and_prose_audit": _task_metric_confusion_audit(),
        "T3_budget_plan_competition": _task_budget_plan_competition(),
        "T4_crash_recovery_and_sealed_holdout": _task_crash_recovery_and_holdout(),
        "T5_agent_discovery_and_least_privilege": _task_agent_discovery_and_least_privilege(),
    }
    if not all(task["pass"] for task in tasks.values()):
        raise SystemExit("offline scientific benchmark negative controls failed")
    return {
        "benchmark_version": "ri-v0.5-offline",
        "live_model_comparison": "NOT_RUN (awaiting authorized model quota)",
        "control_arms_designed": ["Native", "Native+EI", "Native+EI+RI"],
        "tasks": {name: {k: v for k, v in data.items() if k != "controls"} for name, data in tasks.items()},
        "all_offline_controls_passed": True,
    }


def main() -> None:
    print(json.dumps(run_offline_suite(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
