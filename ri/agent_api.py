"""Least-privilege general RI interface and stdio MCP server for native Agents.

This boundary never accepts or reads operator execution keys, cannot acquire leases,
cannot bind trials, cannot authorize final holdouts, and cannot read private or
restricted artifacts.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .campaign import Campaigns
from .contracts import RIError, canonical, from_json
from .discovery import Discovery, ResearchPlan, ValidationContract
from .ledger import Ledger

PROTOCOL = "2025-06-18"
SERVER = "ri_agent"


def public_brief(ledger: Ledger, campaign: str) -> dict[str, Any]:
    return Campaigns(ledger).public_brief(campaign)


def public_feedback(ledger: Ledger, run: str) -> dict[str, Any]:
    return Campaigns(ledger).public_feedback(run)


def research_overview(ledger: Ledger, question: str, *, remaining_ms: int | None = None) -> dict[str, Any]:
    discovery = Discovery(ledger)
    bundle = discovery.export_bundle(question, audience="public", public_only=True)
    next_pending = (discovery.next_plan(question, remaining_ms, bound=False)
                    if remaining_ms is not None else None)
    return {
        "question": question,
        "authority_boundary": "LEAST_PRIVILEGE_AGENT_PUBLIC_ONLY",
        "redacted_private_records": bundle["redacted_private_records"],
        "plans": bundle["plans"],
        "next_affordable_pending_plan": next_pending,
        "propositions": bundle["propositions"],
        "active_claims": bundle["active_claims"],
        "contested_claims": bundle["contested_claims"],
        "superseded_claim_ids": [item["id"] for item in bundle["superseded_claims"]],
        "counterexamples": bundle["counterexamples"],
        "formal_identities": bundle["formal_identities"],
    }


def propose_plan(ledger: Ledger, question: str, plan: ResearchPlan, *,
                 validation: ValidationContract | None = None) -> dict[str, Any]:
    if plan.fidelity == "holdout":
        raise RIError("least-privilege Agent cannot create holdout plans directly; request operator review")
    plan_id = Discovery(ledger).plan(question, plan, validation=validation)
    return {"id": plan_id, "state": "PENDING_OPERATOR_APPROVAL"}


def propose_candidate(ledger: Ledger, campaign: str, candidate: bytes, rationale: str, *,
                      expected: str, expected_revision: int | None = None) -> dict[str, Any]:
    campaigns = Campaigns(ledger)
    campaigns.public_brief(campaign)
    trial_id = campaigns.propose(campaign, candidate, rationale, expected=expected,
                                 expected_revision=expected_revision)
    return {"id": trial_id, "state": "PENDING_OPERATOR_EXECUTION"}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "ri_brief",
        "description": "Read the minimized public brief for a PUBLIC non-holdout campaign.",
        "inputSchema": {"type": "object", "properties": {"campaign": {"type": "string"}},
                        "required": ["campaign"], "additionalProperties": False},
    },
    {
        "name": "ri_feedback",
        "description": "Read operator-published public feedback for a settled PUBLIC non-holdout run.",
        "inputSchema": {"type": "object", "properties": {"run": {"type": "string"}},
                        "required": ["run"], "additionalProperties": False},
    },
    {
        "name": "ri_overview",
        "description": "Inspect public-safe plans, propositions, active/contested claims and counterexamples.",
        "inputSchema": {"type": "object", "properties": {
            "question": {"type": "string"}, "remaining_ms": {"type": "integer"}},
            "required": ["question"], "additionalProperties": False},
    },
    {
        "name": "ri_propose_plan",
        "description": "Submit a candidate non-holdout research plan for operator approval.",
        "inputSchema": {"type": "object", "properties": {
            "question": {"type": "string"}, "hypothesis": {"type": "string"},
            "task": {"type": "string"}, "discriminator": {"type": "string"},
            "fidelity": {"type": "string", "enum": ["theory", "counterexample", "pilot", "validation"]},
            "expected_information": {"type": "number"}, "research_value": {"type": "number"},
            "cost_ms": {"type": "integer"}, "validation": {"type": "object"},
        }, "required": ["question", "hypothesis", "task", "discriminator", "fidelity",
                        "expected_information", "research_value", "cost_ms"], "additionalProperties": False},
    },
    {
        "name": "ri_propose_candidate",
        "description": "Submit a JSON candidate configuration against a PUBLIC non-holdout campaign.",
        "inputSchema": {"type": "object", "properties": {
            "campaign": {"type": "string"}, "candidate": {"type": "object"},
            "rationale": {"type": "string"}, "expected": {"type": "string"},
            "expected_revision": {"type": "integer"},
        }, "required": ["campaign", "candidate", "rationale", "expected"], "additionalProperties": False},
    },
]


def _call_tool(ledger: Ledger, params: object) -> dict[str, Any]:
    if not isinstance(params, dict):
        return {"content": [{"type": "text", "text": "invalid tool params"}], "isError": True}
    name = params.get("name")
    args = params.get("arguments")
    if not isinstance(args, dict):
        return {"content": [{"type": "text", "text": "tool arguments must be an object"}], "isError": True}
    try:
        if name == "ri_brief":
            result: Any = public_brief(ledger, str(args["campaign"]))
        elif name == "ri_feedback":
            result = public_feedback(ledger, str(args["run"]))
        elif name == "ri_overview":
            rem = args.get("remaining_ms")
            result = research_overview(ledger, str(args["question"]),
                                       remaining_ms=rem if isinstance(rem, int) else None)
        elif name == "ri_propose_plan":
            raw_val = args.get("validation")
            val = None
            if isinstance(raw_val, dict):
                val = ValidationContract(
                    str(raw_val["metric"]), float(raw_val["support_at_least"]), float(raw_val["oppose_at_most"]),
                    unit=raw_val.get("unit"), direction=raw_val.get("direction"),
                    aggregation=str(raw_val.get("aggregation", "min_paired_signed_effect")),
                )
            plan = ResearchPlan(
                str(args["hypothesis"]), str(args["task"]), str(args["discriminator"]),
                str(args["fidelity"]), float(args["expected_information"]),
                float(args["research_value"]), int(args["cost_ms"]),
            )
            result = propose_plan(ledger, str(args["question"]), plan, validation=val)
        elif name == "ri_propose_candidate":
            cand = args.get("candidate")
            if not isinstance(cand, dict):
                raise RIError("candidate must be a JSON object")
            rev = args.get("expected_revision")
            result = propose_candidate(
                ledger, str(args["campaign"]), canonical(cand).encode(), str(args["rationale"]),
                expected=str(args["expected"]), expected_revision=rev if isinstance(rev, int) else None,
            )
        else:
            raise RIError("unknown tool")
    except (RIError, KeyError, TypeError, ValueError) as error:
        return {"content": [{"type": "text", "text": str(error)}], "isError": True}
    return {"content": [{"type": "text", "text": canonical(result)}], "structuredContent": result}


def serve_mcp(ledger_path: Path) -> None:
    ledger = Ledger(ledger_path)
    negotiated = False
    ready = False
    for line in sys.stdin:
        try:
            request = from_json(line)
        except ValueError:
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "Malformed JSON"}}), flush=True)
            continue
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32600, "message": "Invalid request"}}), flush=True)
            continue
        method = request.get("method")
        if "id" not in request:
            ready = ready or (negotiated and method == "notifications/initialized")
            continue
        response: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            negotiated = True
            response["result"] = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                                  "serverInfo": {"name": SERVER, "version": "0.5"}}
        elif method == "ping":
            response["result"] = {}
        elif ready and method == "tools/list":
            response["result"] = {"tools": TOOLS}
        elif ready and method == "tools/call":
            response["result"] = _call_tool(ledger, request.get("params"))
        else:
            response["error"] = {"code": -32601, "message": "Method unavailable"}
        print(json.dumps(response, allow_nan=False), flush=True)
