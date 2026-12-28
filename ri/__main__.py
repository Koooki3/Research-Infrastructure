import argparse
import json
import secrets
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .campaign import EXPOSURE_MODES, Campaigns, DataPurpose, Sensitivity
from .campaign_runner import execute, recover
from .contracts import (AGGREGATIONS, VERIFIER_KINDS, EngineeringTier, MetricContract, NoveltyTier,
                        Protocol, RIError, ValidityTier, VerificationAttestation, from_json, read_artifact)
from .engineering import check_candidate, create_workspace, resolve_capability
from .ledger import PROFILES, Ledger
from .runner import demo, run


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ri")
    root.add_argument("--db", type=Path, default=Path(".ri/ledger.sqlite3"))
    root.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = root.add_subparsers(dest="command", required=True)
    design = sub.add_parser("design", help="compare rival explanations and select a diagnostic probe")
    design.add_argument("spec", type=Path)
    judgment = sub.add_parser("judgment", help="review exploratory outcomes against a diagnostic design")
    judgment.add_argument("history", type=Path)
    judgment.add_argument("--design", type=Path, required=True)
    review_map = sub.add_parser("review-map", help="replay a source-bound claim review map")
    review_map.add_argument("manifest", type=Path)
    study = sub.add_parser("study", help="check local exploratory rounds without a ledger")
    study.add_argument("rounds", type=Path, nargs="+")
    study.add_argument("--asset", type=Path, action="append", required=True)
    study.add_argument("--checkpoint", help="require a previously retained history digest")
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
    create.add_argument("--metric-name", help="frozen metric name")
    create.add_argument("--metric-unit", help="frozen metric unit")
    create.add_argument("--metric-aggregation", choices=AGGREGATIONS, default="min_paired_signed_effect")
    create.add_argument("--split-id", help="operator-registered frozen split identity")
    split = campaign_commands.add_parser("register-split", help="freeze an operator-owned dataset split identity")
    split.add_argument("--key", type=Path, required=True)
    split.add_argument("--family", required=True)
    split.add_argument("--split-name", required=True)
    split.add_argument("--dataset", type=Path, required=True)
    split.add_argument("--seeds", type=int, nargs="+", required=True)
    split.add_argument("--sample-ids", nargs="+")
    split.add_argument("--generator")
    split.add_argument("--unsealed", action="store_true")
    split.add_argument("--exposure-mode", choices=EXPOSURE_MODES)
    qvis = campaign_commands.add_parser("set-question-visibility",
                                        help="explicitly classify or revoke a question's PUBLIC/PRIVATE visibility")
    qvis.add_argument("question")
    qvis.add_argument("--visibility", choices=("PUBLIC", "PRIVATE"), required=True)
    qvis.add_argument("--key", type=Path, required=True)
    qvis.add_argument("--reason", default="operator visibility decision")
    inbox = campaign_commands.add_parser("inbox", help="list pending and decided Agent proposals")
    inbox.add_argument("--target")
    accept = campaign_commands.add_parser("accept-proposal", help="approve an Agent inbox proposal")
    accept.add_argument("proposal")
    accept.add_argument("--key", type=Path, required=True)
    accept.add_argument("--reason", default="operator approved")
    accept.add_argument("--public-note")
    reject = campaign_commands.add_parser("reject-proposal", help="reject an Agent inbox proposal with feedback")
    reject.add_argument("proposal")
    reject.add_argument("--key", type=Path, required=True)
    reject.add_argument("--reason", required=True)
    reject.add_argument("--public-note")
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
    final.add_argument("--rationale", default="initial final evaluation")
    final.add_argument("--require-sealed-split", action="store_true")
    revoke = campaign_commands.add_parser("revoke-final", help="revoke an unused final evaluation authorization")
    revoke.add_argument("authorization")
    revoke.add_argument("--key", type=Path, required=True)
    revoke.add_argument("--reason", required=True)
    pub_fb = campaign_commands.add_parser("publish-feedback", help="publish bounded public feedback for Agent reads")
    pub_fb.add_argument("trial")
    pub_fb.add_argument("run")
    pub_fb.add_argument("--key", type=Path, required=True)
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
    plan.add_argument("--unit")
    plan.add_argument("--direction", choices=("min", "max"))
    plan.add_argument("--aggregation", choices=AGGREGATIONS, default="min_paired_signed_effect")
    claims = research.add_parser("claims", help="show lifecycle status of claims and unresolved counterexamples")
    claims.add_argument("question")
    props = research.add_parser("propositions", help="show dynamic validity status of empirical propositions")
    props.add_argument("question")
    export = research.add_parser("export", help="export an atomic reproducible research package")
    export.add_argument("question")
    export.add_argument("--out", type=Path, required=True)
    export.add_argument("--audience", choices=("operator", "public"), default="operator")
    export.add_argument("--public-only", action="store_true")
    export.add_argument("--package-mode", choices=("SUMMARY_ONLY", "CHECKSUM_VERIFIED_PACKAGE", "REPLAYABLE_PACKAGE"),
                        default="CHECKSUM_VERIFIED_PACKAGE")
    export.add_argument("--approve-public-metadata", action="store_true")
    export.add_argument("--replay-command")
    vpkg = research.add_parser("verify-package", help="independently verify an exported research package")
    vpkg.add_argument("package", type=Path)
    vpkg.add_argument("--expected-manifest-sha256")
    rpkg = research.add_parser("replay-package", help="verify and replay raw receipt scores without the ledger DB")
    rpkg.add_argument("package", type=Path)
    rpkg.add_argument("--expected-manifest-sha256")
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
    attest = research.add_parser("attest", help="record a 3-axis (E, M, N) verification attestation")
    attest.add_argument("question")
    attest.add_argument("--subject", required=True)
    attest.add_argument("--artifact-sha256", required=True)
    attest.add_argument("--verifier-kind", choices=VERIFIER_KINDS, required=True)
    attest.add_argument("--verifiers", nargs="+", required=True)
    attest.add_argument("--assumptions", nargs="*", default=[])
    attest.add_argument("--semantic-bridge-complete", action="store_true")
    attest.add_argument("--engineering", choices=tuple(t.value for t in EngineeringTier), required=True)
    attest.add_argument("--validity", choices=tuple(t.value for t in ValidityTier), required=True)
    attest.add_argument("--novelty", choices=tuple(t.value for t in NoveltyTier), required=True)
    attest.add_argument("--note", default="")
    agent = sub.add_parser("agent", help="least-privilege public interface for native Agents (no operator keys)")
    agent_ops = agent.add_subparsers(dest="operation", required=True)
    ag_brief = agent_ops.add_parser("brief", help="read public minimized brief for a PUBLIC non-holdout campaign")
    ag_brief.add_argument("campaign")
    ag_fb = agent_ops.add_parser("feedback", help="read operator-published public feedback for a run")
    ag_fb.add_argument("run")
    ag_over = agent_ops.add_parser("overview", help="inspect public-safe plans, propositions and claim states")
    ag_over.add_argument("question")
    ag_over.add_argument("--remaining-ms", type=int)
    ag_plan = agent_ops.add_parser("propose-plan", help="submit a non-holdout plan for operator approval")
    ag_plan.add_argument("question")
    for field in ("hypothesis", "task", "discriminator"):
        ag_plan.add_argument(f"--{field}", required=True)
    ag_plan.add_argument("--fidelity", choices=("theory", "counterexample", "pilot", "validation"), required=True)
    ag_plan.add_argument("--expected-information", type=float, required=True)
    ag_plan.add_argument("--research-value", type=float, required=True)
    ag_plan.add_argument("--cost-ms", type=int, required=True)
    ag_cand = agent_ops.add_parser("propose-candidate", help="submit a candidate JSON for a PUBLIC campaign")
    ag_cand.add_argument("campaign")
    ag_cand.add_argument("--candidate", type=Path, required=True)
    ag_cand.add_argument("--rationale", required=True)
    ag_cand.add_argument("--expected", required=True)
    ag_cand.add_argument("--expected-revision", type=int)
    agent_ops.add_parser("mcp", help="run least-privilege general RI MCP server over stdio")
    return root


def dispatch(args: argparse.Namespace) -> object:
    if args.command == "design":
        from .design import design

        return design(args.spec)
    if args.command == "review-map":
        from .review_map import review_map

        return review_map(args.manifest)
    if args.command == "judgment":
        from .judgment import judgment

        return judgment(args.history, args.design)
    if args.command == "study":
        from .study import replay

        return replay(args.rounds, args.asset, args.checkpoint)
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
        case "agent":
            return dispatch_agent(ledger, args)
        case _:
            raise RIError("unknown command")


def dispatch_agent(ledger: Ledger, args: argparse.Namespace) -> object:
    from . import agent_api
    from .discovery import ResearchPlan

    match args.operation:
        case "brief":
            return agent_api.public_brief(ledger, args.campaign)
        case "feedback":
            return agent_api.public_feedback(ledger, args.run)
        case "overview":
            return agent_api.research_overview(ledger, args.question, remaining_ms=args.remaining_ms)
        case "propose-plan":
            plan = ResearchPlan(args.hypothesis, args.task, args.discriminator, args.fidelity,
                                args.expected_information, args.research_value, args.cost_ms)
            return agent_api.propose_plan(ledger, args.question, plan)
        case "propose-candidate":
            return agent_api.propose_candidate(ledger, args.campaign, read_artifact(args.candidate),
                                               args.rationale, expected=args.expected,
                                               expected_revision=args.expected_revision)
        case "mcp":
            agent_api.serve_mcp(ledger.path)
            return {"closed": True}
        case _:
            raise RIError("unknown agent operation")


def dispatch_discovery(ledger: Ledger, args: argparse.Namespace) -> object:
    from .discovery import Discovery, ResearchPlan, ValidationContract

    if args.operation == "verify-package":
        from .report import verify_research_package

        return verify_research_package(args.package, expected_manifest_sha256=args.expected_manifest_sha256)
    if args.operation == "replay-package":
        from .report import replay_research_package

        return replay_research_package(args.package, expected_manifest_sha256=args.expected_manifest_sha256)
    research = Discovery(ledger)
    question = str(args.question)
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
            validation = ValidationContract(args.metric, args.support_at_least, args.oppose_at_most,
                                            unit=args.unit, direction=args.direction, aggregation=args.aggregation)
            return {"id": research.plan(question, plan, validation=validation)}
        case "claims":
            return research.claim_states(question)
        case "propositions":
            return research.proposition_states(question)
        case "export":
            from .report import export_research_package

            return export_research_package(
                ledger, question, args.out, audience=args.audience,
                public_only=args.public_only, package_mode=args.package_mode,
                replay_command=args.replay_command, approve_public_metadata=args.approve_public_metadata,
            )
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
        case "attest":
            return {"id": research.record_attestation(question, VerificationAttestation(
                subject=args.subject, artifact_sha256=args.artifact_sha256, verifier_kind=args.verifier_kind,
                independent_verifiers=tuple(args.verifiers), assumptions_whitelist=tuple(args.assumptions),
                semantic_bridge_complete=bool(args.semantic_bridge_complete),
                engineering=EngineeringTier(args.engineering), validity=ValidityTier(args.validity),
                novelty=NoveltyTier(args.novelty), note=args.note,
            ))}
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
            protocol = Protocol.parse(from_json(read_artifact(args.protocol)))
            metric = None
            if args.metric_name or args.metric_unit:
                if not (args.metric_name and args.metric_unit):
                    raise RIError("specify both --metric-name and --metric-unit")
                metric = MetricContract(args.metric_name, args.metric_unit, protocol.direction,
                                        args.metric_aggregation)
            return {"id": campaigns.create(
                args.hypothesis, protocol,
                evaluator=read_artifact(args.evaluator), dataset=read_artifact(args.dataset),
                initial=initial, key=read_artifact(args.key), budget_ms=args.budget_ms,
                deadline=args.deadline, sensitivity=args.sensitivity, parent=args.parent, reason=args.reason,
                grant=args.grant, data_purpose=args.data_purpose, git_candidate=all(flags),
                metric=metric, split_id=args.split_id)}
        case "register-split":
            return {"id": campaigns.register_split(
                read_artifact(args.key), family=args.family, split_name=args.split_name,
                dataset=read_artifact(args.dataset), seeds=tuple(args.seeds),
                sample_ids=None if args.sample_ids is None else tuple(args.sample_ids),
                generator=args.generator, sealed=not args.unsealed,
                exposure_mode=args.exposure_mode)}
        case "set-question-visibility":
            return campaigns.set_question_visibility(args.question, read_artifact(args.key),
                                                     Sensitivity(args.visibility), reason=args.reason)
        case "inbox":
            return campaigns.list_agent_inbox(args.target)
        case "accept-proposal":
            return campaigns.accept_agent_proposal(args.proposal, read_artifact(args.key),
                                                   reason=args.reason, public_note=args.public_note)
        case "reject-proposal":
            return campaigns.reject_agent_proposal(args.proposal, read_artifact(args.key),
                                                   args.reason, public_note=args.public_note)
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
            return {"id": campaigns.authorize_final(args.trial, read_artifact(args.key),
                                                    rationale=args.rationale,
                                                    require_sealed_split=args.require_sealed_split)}
        case "revoke-final":
            return campaigns.revoke_final_authorization(args.authorization, read_artifact(args.key), args.reason)
        case "publish-feedback":
            return {"artifact": campaigns.publish_public_feedback(args.trial, args.run, read_artifact(args.key))}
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
        args = parser().parse_args()
        if args.command == "agent" and args.operation == "mcp":
            from . import agent_api

            agent_api.serve_mcp(args.db)
            return 0
        result = dispatch(args)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        if args.command == "review-map" and isinstance(result, dict) and result["status"] == "ISSUES":
            return 1
    except (ValueError, OSError, sqlite3.Error, RecursionError) as error:
        print(f"ri: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
