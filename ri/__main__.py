import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .contracts import Protocol, RIError, from_json, read_artifact
from .ledger import PROFILES, Ledger
from .runner import demo, run


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ri")
    root.add_argument("--db", type=Path, default=Path(".ri/ledger.sqlite3"))
    root.add_argument("--version", action="version", version="%(prog)s 0.1.0")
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
            return {"decision": run(ledger, args.trial, args.worker, args.trusted_evaluator_sha256)}
        case "evidence":
            return ledger.evidence(args.trial)
        case "status":
            return ledger.status()
        case "demo":
            return demo(ledger)
        case _:
            raise RIError("unknown command")


def main() -> int:
    try:
        print(json.dumps(dispatch(parser().parse_args()), ensure_ascii=True, sort_keys=True))
    except (ValueError, OSError, sqlite3.Error, RecursionError) as error:
        print(f"ri: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
