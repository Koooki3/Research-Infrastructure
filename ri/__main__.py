import argparse
import json
import secrets
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .campaign import Campaigns, DataPurpose, Sensitivity
from .campaign_runner import execute, recover
from .contracts import Protocol, RIError, from_json, read_artifact
from .engineering import check_candidate, create_workspace, resolve_capability
from .ledger import PROFILES, Ledger
from .runner import demo, run


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ri")
    root.add_argument("--db", type=Path, default=Path(".ri/ledger.sqlite3"))
    root.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = root.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="initialize a local research ledger")
    init.add_argument("--profile", choices=PROFILES, default="algorithm")
    question = sub.add_parser("question", help="register a research question")
    question.add_argument("statement")
    hypothesis = sub.add_parser("hypothesis", help="register a testable prediction")
    for field in ("question", "prediction", "falsifier", "alternative"):
        hypothesis.add_argument(field)
    hypothesis.add_argument("--parent")
    freeze = sub.add_parser("freeze", help="snapshot a protocol and all evaluation inputs")
    freeze.add_argument("hypothesis")
    for name in ("protocol", "evaluator", "dataset", "baseline", "candidate"):
        freeze.add_argument(f"--{name}", type=Path, required=True)
    execute = sub.add_parser("run", help="run a frozen paired experiment using trusted local code")
    execute.add_argument("trial")
    execute.add_argument("--worker", required=True)
    execute.add_argument("--trusted-evaluator-sha256", required=True)
    inspect = sub.add_parser("evidence", help="verify and inspect a trial's frozen evidence")
    inspect.add_argument("trial")
    sub.add_parser("status", help="list questions, hypotheses and trial states")
    sub.add_parser("demo", help="run a built-in deterministic example")
    campaign = sub.add_parser("campaign", help="manage frozen, budgeted experiments")
    campaign_commands = campaign.add_subparsers(dest="operation", required=True)
    key = campaign_commands.add_parser("create-key", help="create an operator execution key")
    key.add_argument("path", type=Path)
    grant = campaign_commands.add_parser("authorize", help="create a shared operator-owned research budget")
    grant.add_argument("--key", type=Path, required=True)
    grant.add_argument("--budget-ms", type=int, required=True)
    grant.add_argument("--deadline", type=int, required=True)
    grant.add_argument("--purpose", required=True)
    extend = campaign_commands.add_parser("extend-grant", help="append an operator-authorized budget amendment")
    extend.add_argument("grant")
    extend.add_argument("--key", type=Path, required=True)
    extend.add_argument("--budget-ms", type=int, required=True)
    extend.add_argument("--deadline", type=int, required=True)
    extend.add_argument("--reason", required=True)
    create = campaign_commands.add_parser("create", help="freeze a campaign evaluation contract")
    create.add_argument("hypothesis")
    for name in ("protocol", "evaluator", "dataset", "key"):
        create.add_argument(f"--{name}", type=Path, required=True)
    create.add_argument("--initial", type=Path)
    create.add_argument("--budget-ms", type=int, required=True)
    create.add_argument("--deadline", type=int, required=True, help="Unix UTC deadline in seconds")
    create.add_argument("--parent")
    create.add_argument("--grant", help="share a research grant across hypotheses")
    create.add_argument("--data-purpose", choices=list(DataPurpose), default=DataPurpose.SEARCH)
    create.add_argument("--git-repository", type=Path)
    create.add_argument("--git-base", help="exact operator-approved Git base")
    create.add_argument("--git-path", help="single approved Python blob in the Git base")
    create.add_argument("--reason", default="initial campaign")
    create.add_argument("--sensitivity", choices=list(Sensitivity), default=Sensitivity.PRIVATE)
    propose = campaign_commands.add_parser("propose", help="register an edit to the incumbent JSON configuration")
    propose.add_argument("campaign")
    propose.add_argument("--expected", required=True, help="incumbent digest returned by status")
    propose.add_argument("--expected-revision", type=int, help="incumbent sequence returned by status")
    propose.add_argument("--sensitivity", choices=list(Sensitivity))
    propose.add_argument("--candidate", type=Path, required=True)
    propose.add_argument("--rationale", required=True)
    status = campaign_commands.add_parser("status", help="show remaining budget and run history")
    status.add_argument("campaign")
    brief = campaign_commands.add_parser("brief", help="emit a minimized proposal context for a public campaign")
    brief.add_argument("campaign")
    stop = campaign_commands.add_parser("stop", help="close the campaign to new executions and promotions")
    stop.add_argument("campaign")
    stop.add_argument("--reason", required=True)
    stop.add_argument("--key", type=Path, required=True)
    final = campaign_commands.add_parser("authorize-final", help="freeze the exact trial for one final evaluation")
    final.add_argument("trial")
    final.add_argument("--key", type=Path, required=True)
    advance = campaign_commands.add_parser("run", help="measure and settle a frozen proposal")
    advance.add_argument("trial")
    advance.add_argument("--worker", required=True)
    advance.add_argument("--key", type=Path, required=True)
    advance.add_argument("--trusted-evaluator-sha256", required=True)
    advance.add_argument("--reproduce", help="link to a prior valid search run without updating the incumbent")
    retry = campaign_commands.add_parser("recover", help="settle a durable execution journal")
    retry.add_argument("run")
    retry.add_argument("--key", type=Path, required=True)
    receipt = campaign_commands.add_parser("evidence", help="verify an execution receipt")
    receipt.add_argument("trial")
    receipt.add_argument("run")
    receipt.add_argument("--key", type=Path, required=True)
    feedback = campaign_commands.add_parser("feedback", help="derive a bounded summary from verified observations")
    feedback.add_argument("trial")
    feedback.add_argument("run")
    feedback.add_argument("--key", type=Path, required=True)
    feedback.add_argument("--public", action="store_true")
    engineering = sub.add_parser("engineering", help="run native EI checks for a candidate")
    operations = engineering.add_subparsers(dest="operation", required=True)
    stage = operations.add_parser("worktree", help="create a detached configuration worktree")
    stage.add_argument("repository", type=Path)
    stage.add_argument("workspace", type=Path)
    stage.add_argument("--base", required=True)
    bind = operations.add_parser("submit", help="check the workspace and register its candidate")
    bind.add_argument("campaign")
    bind.add_argument("workspace", type=Path)
    bind.add_argument("--base", required=True)
    bind.add_argument("--ewk", type=Path, required=True)
    bind.add_argument("--evidence", type=Path, required=True)
    bind.add_argument("--expected", required=True)
    bind.add_argument("--expected-revision", type=int)
    bind.add_argument("--rationale", required=True)
    bind.add_argument("--reuse-evidence", action="store_true")
    git_bind = operations.add_parser("git-submit", help="validate a clean candidate Git worktree using pinned EI")
    git_bind.add_argument("campaign")
    git_bind.add_argument("workspace", type=Path)
    for field in ("base", "revision", "path", "expected", "rationale"):
        git_bind.add_argument(f"--{field}", required=True)
    for field in ("ewk", "evidence", "key"):
        git_bind.add_argument(f"--{field}", type=Path, required=True)
    git_bind.add_argument("--expected-revision", type=int, required=True)
    resolve = operations.add_parser("resolve", help="ask the installed EI local capability resolver")
    resolve.add_argument("--setup", type=Path, required=True)
    resolve.add_argument("--state", type=Path, required=True)
    resolve.add_argument("--agent", choices=("codex", "claude", "opencode", "antigravity"), required=True)
    resolve.add_argument("--need", required=True)
    discovery = sub.add_parser("discovery", help="manage research plans and their scientific evidence")
    research = discovery.add_subparsers(dest="operation", required=True)
    records = research.add_parser("records", help="show evidence-linked records for a research question")
    records.add_argument("question")
    next_step = research.add_parser("next", help="rank affordable pending experiments")
    next_step.add_argument("question")
    next_step.add_argument("--remaining-ms", type=int, required=True)
    next_step.add_argument("--bound", action="store_true", help="rank existing trials ready for execution")
    plans = research.add_parser("plans", help="show research plans with their bound trial and recovery status")
    plans.add_argument("question")
    plan = research.add_parser("plan", help="preregister a research plan and signed-effect thresholds")
    plan.add_argument("question")
    for field in ("hypothesis", "task", "discriminator", "metric"):
        plan.add_argument(f"--{field}", required=True)
    plan.add_argument("--fidelity", choices=("counterexample", "pilot", "validation", "holdout"), required=True)
    for field in ("expected-information", "research-value", "support-at-least", "oppose-at-most"):
        plan.add_argument(f"--{field}", type=float, required=True)
    plan.add_argument("--cost-ms", type=int, required=True)
    bind_plan = research.add_parser("bind-trial", help="freeze the exact trial before acquiring its lease")
    bind_plan.add_argument("question")
    bind_plan.add_argument("plan")
    bind_plan.add_argument("trial")
    advance_plan = research.add_parser("advance", help="execute or recover the exact bound trial")
    advance_plan.add_argument("question")
    advance_plan.add_argument("plan")
    advance_plan.add_argument("--worker", required=True)
    advance_plan.add_argument("--key", type=Path, required=True)
    advance_plan.add_argument("--trusted-evaluator-sha256", required=True)
    advance_plan.add_argument("--retry-expired", action="store_true", help="start a permitted replacement attempt")
    retire_plan = research.add_parser("retire", help="retire a plan after qualified counterevidence")
    retire_plan.add_argument("question")
    retire_plan.add_argument("plan")
    retire_plan.add_argument("--assessment", required=True)
    retire_plan.add_argument("--reason", required=True)
    observe_run = research.add_parser("observe-run", help="register an authenticated run receipt")
    observe_run.add_argument("question")
    observe_run.add_argument("trial")
    observe_run.add_argument("run")
    observe_run.add_argument("--description", required=True)
    observe_run.add_argument("--key", type=Path, required=True)
    assess = research.add_parser("assess", help="record a scientific verdict checked against the plan")
    assess.add_argument("question")
    assess.add_argument("plan")
    assess.add_argument("--verdict", choices=("SUPPORTS", "OPPOSES", "INCONCLUSIVE", "INVALID"), required=True)
    assess.add_argument("--analysis", required=True)
    assess.add_argument("--evidence", required=True, nargs="+")
    verify_identity = research.add_parser("verify-identity", help="check and record an integer polynomial identity")
    verify_identity.add_argument("question")
    verify_identity.add_argument("--certificate", type=Path, required=True)
    return root


def dispatch(args: argparse.Namespace) -> object:
    ledger = Ledger(args.db)
    match args.command:
        case "init":
            ledger.init(args.profile)
            return {"profile": args.profile}
        case "question":
            return {"id": ledger.question(args.statement)}
        case "hypothesis":
            return {"id": ledger.hypothesis(args.question, args.prediction, args.falsifier,
                                            args.alternative, args.parent)}
        case "freeze":
            spec = Protocol.parse(from_json(read_artifact(args.protocol)))
            data = {name: read_artifact(getattr(args, name)) for name in
                    ("evaluator", "dataset", "baseline", "candidate")}
            for name in ("dataset", "baseline", "candidate"):
                from_json(data[name])
            return {"id": ledger.freeze(args.hypothesis, spec, **data)}
        case "run":
            return {"decision": run(ledger, args.trial, args.worker, args.trusted_evaluator_sha256),
                    "provenance": "UNATTESTED"}
        case "evidence":
            return ledger.evidence(args.trial)
        case "status":
            return ledger.status()
        case "demo":
            return demo(ledger)
        case "campaign":
            campaigns = Campaigns(ledger)
            if args.operation in {"propose", "stop", "run", "recover"}:
                campaigns.initialize()
            return dispatch_campaign(campaigns, args)
        case "engineering":
            return dispatch_engineering(Campaigns(ledger), args)
        case "discovery":
            return dispatch_discovery(ledger, args)
        case _:
            raise RIError("unknown command")


def dispatch_discovery(ledger: Ledger, args: argparse.Namespace) -> object:
    from .discovery import Discovery, ResearchPlan, ValidationContract

    research = Discovery(ledger)
    question = args.question
    match args.operation:
        case "records":
            return research.records(question)
        case "plans":
            return research.plan_states(question)
        case "next":
            return research.next_plan(question, args.remaining_ms, bound=args.bound)
        case "plan":
            plan = ResearchPlan(args.hypothesis, args.task, args.discriminator, args.fidelity,
                                args.expected_information, args.research_value, args.cost_ms)
            validation = ValidationContract(args.metric, args.support_at_least, args.oppose_at_most)
            return {"id": research.plan(question, plan, validation=validation)}
        case "bind-trial":
            return {"id": research.bind_trial(question, args.plan, args.trial)}
        case "advance":
            return research.advance(question, args.plan, args.worker, read_artifact(args.key),
                                    args.trusted_evaluator_sha256, retry_expired=args.retry_expired)
        case "retire":
            return {"id": research.retire_plan(question, args.plan, args.assessment, args.reason)}
        case "observe-run":
            return {"id": research.observe_run(question, args.trial, args.run, read_artifact(args.key),
                                               args.description)}
        case "assess":
            return {"id": research.assess(question, args.plan, args.verdict, args.analysis, args.evidence)}
        case "verify-identity":
            return {"id": research.verify_identity(question, from_json(read_artifact(args.certificate)))}
        case _:
            raise RIError("unknown discovery operation")


def dispatch_campaign(campaigns: Campaigns, args: argparse.Namespace) -> object:
    match args.operation:
        case "create-key":
            import os

            with os.fdopen(os.open(args.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(secrets.token_bytes(32))
            return {"created": True}
        case "create":
            from .git_candidate import snapshot

            flags = (args.git_repository, args.git_base, args.git_path)
            if any(flags) and not all(flags):
                raise RIError("Git campaign requires repository, base and allowed path")
            if bool(args.initial) == all(flags):
                raise RIError("supply one initial configuration or a complete Git base")
            initial = (snapshot(args.git_repository, args.git_base, args.git_base, args.git_path)
                       if all(flags) else read_artifact(args.initial))
            return {"id": campaigns.create(
                args.hypothesis, Protocol.parse(from_json(read_artifact(args.protocol))),
                evaluator=read_artifact(args.evaluator), dataset=read_artifact(args.dataset),
                initial=initial, key=read_artifact(args.key), budget_ms=args.budget_ms,
                deadline=args.deadline, sensitivity=args.sensitivity, parent=args.parent, reason=args.reason,
                grant=args.grant, data_purpose=args.data_purpose, git_candidate=all(flags))}
        case "authorize":
            return {"id": campaigns.authorize(read_artifact(args.key), budget_ms=args.budget_ms,
                                              deadline=args.deadline, purpose=args.purpose)}
        case "extend-grant":
            return {"id": campaigns.extend_grant(args.grant, read_artifact(args.key), budget_ms=args.budget_ms,
                                                 deadline=args.deadline, reason=args.reason)}
        case "propose":
            return {"id": campaigns.propose(args.campaign, read_artifact(args.candidate), args.rationale,
                                             expected=args.expected, expected_revision=args.expected_revision,
                                             sensitivity=args.sensitivity)}
        case "status":
            return campaigns.status(args.campaign)
        case "brief":
            return campaigns.public_brief(args.campaign)
        case "stop":
            campaigns.stop(args.campaign, read_artifact(args.key), args.reason)
            return {"stopped": True}
        case "authorize-final":
            return {"id": campaigns.authorize_final(args.trial, read_artifact(args.key))}
        case "run":
            return execute(campaigns, args.trial, args.worker, read_artifact(args.key),
                           args.trusted_evaluator_sha256, reproduce=args.reproduce)
        case "recover":
            return recover(campaigns, args.run, read_artifact(args.key))
        case "evidence":
            return campaigns.evidence(args.trial, args.run, read_artifact(args.key))
        case "feedback":
            return campaigns.research_feedback(args.trial, args.run, read_artifact(args.key), public=args.public)
        case _:
            raise RIError("unknown campaign operation")


def dispatch_engineering(campaigns: Campaigns, args: argparse.Namespace) -> object:
    match args.operation:
        case "worktree":
            return {"base": create_workspace(args.repository, args.workspace, args.base)}
        case "submit":
            from .contracts import digest

            campaigns.initialize()
            candidate = check_candidate(args.workspace, args.base, args.ewk, args.evidence,
                                        record=not args.reuse_evidence)
            receipt = read_artifact(args.evidence)
            trial = campaigns.propose(args.campaign, candidate, args.rationale,
                                      expected=args.expected, engineering=receipt,
                                      expected_revision=args.expected_revision)
            return {"id": trial, "engineering_receipt_sha256": digest(receipt)}
        case "resolve":
            return resolve_capability(args.setup, args.state, args.agent, args.need)
        case "git-submit":
            from .git_candidate import engineering_check

            campaigns.initialize()
            candidate, evidence = engineering_check(args.workspace, args.base, args.revision, args.path,
                                                    args.ewk, args.evidence)
            return {"id": campaigns.propose(args.campaign, candidate, args.rationale, expected=args.expected,
                                             expected_revision=args.expected_revision, engineering=evidence,
                                             operator_key=read_artifact(args.key))}
        case _:
            raise RIError("unknown engineering operation")


def main() -> int:
    try:
        print(json.dumps(dispatch(parser().parse_args()), ensure_ascii=True, sort_keys=True))
    except (ValueError, OSError, sqlite3.Error, RecursionError) as error:
        print(f"ri: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
