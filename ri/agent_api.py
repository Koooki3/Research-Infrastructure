"""Least-privilege general RI interface and stdio MCP server for native Agents.

Trust boundary (F61): this module enforces interface-level least privilege
(TRUSTED_LOCAL_API_ONLY). It never accepts or reads operator keys, writes only to
agent_inbox, and reads only explicitly PUBLIC non-holdout projections. True OS-level
isolation against a shell-capable Agent requires running the Agent under an external
sandbox or separate OS identity without file access to the SQLite ledger or key.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .campaign import Campaigns
from .contracts import RIError, canonical, from_json
from .discovery import Discovery, ResearchPlan, ValidationContract
from .ledger import Ledger

PROTOCOL = "2025-06-18"
SERVER = "ri_agent"


def _strict_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise RIError(f"{name} must be a string")
    return value


def _strict_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise RIError(f"{name} must be an integer")
    return value


def _strict_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RIError(f"{name} must be a number")
    return float(value)


def _check_keys(args: dict[str, Any], required_keys: set[str], optional_keys: set[str]) -> None:
    allowed = required_keys | optional_keys
    extra = set(args) - allowed
    missing = required_keys - set(args)
    if extra or missing:
        raise RIError("tool arguments do not match schema")


def public_brief(ledger: Ledger, campaign: str) -> dict[str, Any]:
    return Campaigns(ledger).public_brief(campaign)


def public_feedback(ledger: Ledger, run: str) -> dict[str, Any]:
    return Campaigns(ledger).public_feedback(run)


def research_overview(ledger: Ledger, question: str, *, remaining_ms: int | None = None) -> dict[str, Any]:
    discovery = Discovery(ledger)
    campaigns = Campaigns(ledger)
    with ledger.transaction(write=False) as db:
        bundle = discovery._public_projection_in_tx(db, question, public_only=True)
        bundle.pop("records", None)
        next_pending = (Discovery._select_next_plan(bundle["plans"], remaining_ms, bound=False)
                        if remaining_ms is not None else None)
        inbox = campaigns._list_agent_inbox_in_tx(db, question, public_only=True)
    return {
        "question": question,
        "authority_boundary": "TRUSTED_LOCAL_API_ONLY",
        "snapshot_consistency": "SINGLE_READ_TRANSACTION",
        "redacted_private_records": bundle["redacted_private_records"],
        "plans": bundle["plans"],
        "next_affordable_pending_plan": next_pending,
        "propositions": bundle["propositions"],
        "active_claims": bundle["active_claims"],
        "contested_claims": bundle["contested_claims"],
        "superseded_claim_ids": [item["id"] for item in bundle["superseded_claims"]],
        "counterexamples": bundle["counterexamples"],
        "formal_identities": bundle["formal_identities"],
        "attestations": bundle["attestations"],
        "inbox": inbox,
    }


def propose_plan(ledger: Ledger, question: str, plan: ResearchPlan, *,
                 validation: ValidationContract | None = None) -> dict[str, Any]:
    if plan.fidelity == "holdout":
        raise RIError("least-privilege Agent cannot create holdout plans directly; request operator review")
    val_payload = None
    if validation is not None:
        val_payload = {
            "metric": validation.metric, "support_at_least": validation.support_at_least,
            "oppose_at_most": validation.oppose_at_most, "unit": validation.unit,
            "direction": validation.direction, "aggregation": validation.aggregation,
        }
    return Campaigns(ledger).submit_agent_plan(question, {
        "hypothesis": plan.hypothesis, "task": plan.task, "discriminator": plan.discriminator,
        "fidelity": plan.fidelity, "expected_information": plan.expected_information,
        "research_value": plan.research_value, "cost_ms": plan.cost_ms, "validation": val_payload,
    })


def propose_candidate(ledger: Ledger, campaign: str, candidate: bytes, rationale: str, *,
                      expected: str, expected_revision: int | None = None) -> dict[str, Any]:
    return Campaigns(ledger).submit_agent_candidate(
        campaign, candidate, rationale, expected=expected, expected_revision=expected_revision,
    )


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
        "description": "Inspect public-safe plans, propositions, active/contested claims, counterexamples and inbox.",
        "inputSchema": {"type": "object", "properties": {
            "question": {"type": "string"}, "remaining_ms": {"type": "integer"}},
            "required": ["question"], "additionalProperties": False},
    },
    {
        "name": "ri_propose_plan",
        "description": "Submit a candidate non-holdout research plan into agent_inbox for operator approval.",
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
        "description": "Atomically submit a JSON candidate configuration into agent_inbox for a PUBLIC campaign.",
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
            _check_keys(args, {"campaign"}, set())
            result: Any = public_brief(ledger, _strict_str(args["campaign"], "campaign"))
        elif name == "ri_feedback":
            _check_keys(args, {"run"}, set())
            result = public_feedback(ledger, _strict_str(args["run"], "run"))
        elif name == "ri_overview":
            _check_keys(args, {"question"}, {"remaining_ms"})
            rem = _strict_int(args["remaining_ms"], "remaining_ms") if "remaining_ms" in args else None
            result = research_overview(ledger, _strict_str(args["question"], "question"), remaining_ms=rem)
        elif name == "ri_propose_plan":
            _check_keys(
                args,
                {"question", "hypothesis", "task", "discriminator", "fidelity",
                 "expected_information", "research_value", "cost_ms"},
                {"validation"},
            )
            raw_val = args.get("validation")
            val = None
            if raw_val is not None:
                if not isinstance(raw_val, dict):
                    raise RIError("validation must be an object")
                _check_keys(raw_val, {"metric", "support_at_least", "oppose_at_most"},
                            {"unit", "direction", "aggregation"})
                val = ValidationContract(
                    _strict_str(raw_val["metric"], "metric"),
                    _strict_number(raw_val["support_at_least"], "support_at_least"),
                    _strict_number(raw_val["oppose_at_most"], "oppose_at_most"),
                    unit=_strict_str(raw_val["unit"], "unit") if "unit" in raw_val else None,
                    direction=_strict_str(raw_val["direction"], "direction") if "direction" in raw_val else None,
                    aggregation=(_strict_str(raw_val["aggregation"], "aggregation")
                                 if "aggregation" in raw_val else "min_paired_signed_effect"),
                )
            plan = ResearchPlan(
                _strict_str(args["hypothesis"], "hypothesis"),
                _strict_str(args["task"], "task"),
                _strict_str(args["discriminator"], "discriminator"),
                _strict_str(args["fidelity"], "fidelity"),
                _strict_number(args["expected_information"], "expected_information"),
                _strict_number(args["research_value"], "research_value"),
                _strict_int(args["cost_ms"], "cost_ms"),
            )
            result = propose_plan(ledger, _strict_str(args["question"], "question"), plan, validation=val)
        elif name == "ri_propose_candidate":
            _check_keys(args, {"campaign", "candidate", "rationale", "expected"}, {"expected_revision"})
            cand = args["candidate"]
            if not isinstance(cand, dict):
                raise RIError("candidate must be a JSON object")
            rev = _strict_int(args["expected_revision"], "expected_revision") if "expected_revision" in args else None
            result = propose_candidate(
                ledger,
                _strict_str(args["campaign"], "campaign"),
                canonical(cand).encode(),
                _strict_str(args["rationale"], "rationale"),
                expected=_strict_str(args["expected"], "expected"),
                expected_revision=rev,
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
                                  "serverInfo": {"name": SERVER, "version": __version__}}
        elif method == "ping":
            response["result"] = {}
        elif ready and method == "tools/list":
            response["result"] = {"tools": TOOLS}
        elif ready and method == "tools/call":
            response["result"] = _call_tool(ledger, request.get("params"))
        else:
            response["error"] = {"code": -32601, "message": "Method unavailable"}
        print(json.dumps(response, allow_nan=False), flush=True)
