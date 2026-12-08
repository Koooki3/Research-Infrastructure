import argparse
import json
import secrets
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .campaign import Campaigns, Sensitivity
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
    create = campaign_commands.add_parser("create", help="freeze a campaign evaluation contract")
    create.add_argument("hypothesis")
    for name in ("protocol", "evaluator", "dataset", "initial", "key"):
        create.add_argument(f"--{name}", type=Path, required=True)
    create.add_argument("--budget-ms", type=int, required=True)
    create.add_argument("--deadline", type=int, required=True, help="Unix UTC deadline in seconds")
    create.add_argument("--parent")
    create.add_argument("--reason", default="initial campaign")
    create.add_argument("--sensitivity", choices=list(Sensitivity), default=Sensitivity.PRIVATE)
    propose = campaign_commands.add_parser("propose", help="register an edit to the incumbent JSON configuration")
    propose.add_argument("campaign")
    propose.add_argument("--expected", required=True, help="incumbent digest returned by status")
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
    bind.add_argument("--rationale", required=True)
    bind.add_argument("--reuse-evidence", action="store_true")
    resolve = operations.add_parser("resolve", help="ask the installed EI local capability resolver")
    resolve.add_argument("--setup", type=Path, required=True)
    resolve.add_argument("--state", type=Path, required=True)
    resolve.add_argument("--agent", choices=("codex", "claude", "opencode", "antigravity"), required=True)
    resolve.add_argument("--need", required=True)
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
        case _:
            raise RIError("unknown command")


def dispatch_campaign(campaigns: Campaigns, args: argparse.Namespace) -> object:
    match args.operation:
        case "create-key":
            import os

            with os.fdopen(os.open(args.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(secrets.token_bytes(32))
            return {"created": True}
        case "create":
            return {"id": campaigns.create(
                args.hypothesis, Protocol.parse(from_json(read_artifact(args.protocol))),
                evaluator=read_artifact(args.evaluator), dataset=read_artifact(args.dataset),
                initial=read_artifact(args.initial), key=read_artifact(args.key), budget_ms=args.budget_ms,
                deadline=args.deadline, sensitivity=args.sensitivity, parent=args.parent, reason=args.reason)}
        case "propose":
            return {"id": campaigns.propose(args.campaign, read_artifact(args.candidate), args.rationale,
                                             expected=args.expected)}
        case "status":
            return campaigns.status(args.campaign)
        case "brief":
            return campaigns.public_brief(args.campaign)
        case "stop":
            campaigns.stop(args.campaign, read_artifact(args.key), args.reason)
            return {"stopped": True}
        case "run":
            return execute(campaigns, args.trial, args.worker, read_artifact(args.key),
                           args.trusted_evaluator_sha256, reproduce=args.reproduce)
        case "recover":
            return recover(campaigns, args.run, read_artifact(args.key))
        case "evidence":
            return campaigns.evidence(args.trial, args.run, read_artifact(args.key))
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
                                      expected=args.expected, engineering=receipt)
            return {"id": trial, "engineering_receipt_sha256": digest(receipt)}
        case "resolve":
            return resolve_capability(args.setup, args.state, args.agent, args.need)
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
