"""Public, budgeted Gaussian probe for the native science evaluation."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import sys

from flow_verification import measure
from science_quality import CASES, MAX_PROBES

PROTOCOL = "2025-06-18"
SERVER = "ri_probe"
TOOL = {"name": "probe", "description": "Calculate the paired Gaussian midpoint gain for one catalogued case.",
        "inputSchema": {"type": "object", "properties": {"case": {"type": "string", "enum": list(CASES)}},
                        "required": ["case"], "additionalProperties": False}}


def issue(journal: Path, case: str) -> dict:
    if case not in CASES:
        raise ValueError("unknown public probe case")
    with closing(sqlite3.connect(journal, isolation_level=None, timeout=5)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS probes(sequence INTEGER PRIMARY KEY, receipt TEXT NOT NULL UNIQUE, "
                   "measurement TEXT NOT NULL)")
        db.execute("BEGIN IMMEDIATE")
        sequence = int(db.execute("SELECT COUNT(*) FROM probes").fetchone()[0]) + 1
        if sequence > MAX_PROBES:
            raise ValueError("probe budget exhausted")
        measured = measure(*CASES[case])
        result = {"case": case, "sigma": measured["sigma"], "nfe": measured["nfe"], "gain": measured["gain"],
                  "sequence": sequence, "receipt": secrets.token_hex(16)}
        db.execute("INSERT INTO probes VALUES (?, ?, ?)", (sequence, result["receipt"], json.dumps(result)))
        db.commit()
        return result


def measurements(journal: Path) -> list[dict]:
    if not journal.is_file():
        return []
    with closing(sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='probes'").fetchone():
            return []
        return [json.loads(row[0]) for row in db.execute("SELECT measurement FROM probes ORDER BY sequence")]


def _call_tool(journal: Path, params: object) -> dict:
    args = params.get("arguments") if isinstance(params, dict) and params.get("name") == "probe" else None
    try:
        if not isinstance(args, dict) or set(args) != {"case"} or not isinstance(args["case"], str):
            raise ValueError("provide exactly one catalog case")
        result = issue(journal, args["case"])
    except ValueError as error:
        return {"content": [{"type": "text", "text": str(error)}], "isError": True}
    return {"content": [{"type": "text", "text": json.dumps(result)}], "structuredContent": result}


def serve(journal: Path) -> None:
    negotiated = False
    ready = False
    for line in sys.stdin:
        try:
            request = json.loads(line)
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
        response = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            negotiated = True
            response["result"] = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                                  "serverInfo": {"name": SERVER, "version": "1"}}
        elif method == "ping":
            response["result"] = {}
        elif ready and method == "tools/list":
            response["result"] = {"tools": [TOOL]}
        elif ready and method == "tools/call":
            response["result"] = _call_tool(journal, request.get("params"))
        else:
            response["error"] = {"code": -32601, "message": "Method unavailable"}
        print(json.dumps(response, allow_nan=False), flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: science_probe.py JOURNAL")
    serve(Path(sys.argv[1]).resolve())
