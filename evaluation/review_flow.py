"""Collect and register an independent review of explicitly public synthetic summary data."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ri.contracts import canonical, digest, from_json, identity  # noqa: E402
from ri.discovery import Discovery  # noqa: E402
from ri.ledger import Ledger  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--mechanisms", type=Path)
    parser.add_argument("--attempt", type=int, default=1)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-only", action="store_true", help="freeze the packet locally without a model call")
    mode.add_argument("--record-trace", type=Path, help="verify a trace for the previously frozen review packet")
    mode.add_argument("--send", action="store_true", help="send the public fixture summary to a separate Codex session")
    args = parser.parse_args()
    work = args.work.resolve(strict=True)
    study = from_json((work / "study-result.json").read_bytes())
    if not study["claim"]:
        raise SystemExit("there is no proposed claim to review")
    raw_protocol = (ROOT / "outputs" / "RI-v0.3-flow-protocol.json").read_bytes()
    if digest(raw_protocol) != study["protocol_sha256"]:
        raise SystemExit("review expects a replay of the public Gaussian protocol")
    protocol = json.loads(raw_protocol)
    for phase in ("search", "validation", "final_holdout"):
        protocol[phase]["seed_count"] = len(protocol[phase].pop("seeds"))
    material = {"protocol": protocol,
                "results": [{"phase": row["phase"], "proposal": row["proposal"], "verdict": row["verdict"],
                             "effects": row["feedback"]["signed_effect"]} for row in study["experiments"]],
                "prior_art": ["https://arxiv.org/abs/2210.02747v2", "https://arxiv.org/abs/2609.39488"]}
    name = "independent-review-mechanisms" if args.mechanisms else "independent-review"
    review = work / (name if args.attempt == 1 else f"{name}-{args.attempt}")
    ledger = Discovery(Ledger(work / "research.db"))
    ticket = review / "request.json"
    if args.record_trace:
        request = from_json(ticket.read_bytes())
        record(ledger, study["question"], request, args.record_trace, review,
               trace_origin="SUPPLIED_TRACE_FILE", trust_boundary="EXTERNAL_SUPPLIED_TRACE")
        return
    if args.mechanisms:
        follow_up = json.loads(args.mechanisms.read_bytes())
        material["exploratory_mechanisms"] = {"grid": follow_up["grid"], "summary": follow_up["summary"],
            "mesh": "t_j=tan(pi*j/(2*N))/(sigma+tan(pi*j/(2*N))) for j=1..N-1, plus exact endpoints",
            "scope": "fresh diagnostic grid, final holdout was not opened again"}
    if ticket.is_file():
        request = from_json(ticket.read_bytes())
        records = ledger.records(study["question"])
        pending = next((row for row in records
                        if row["kind"] == "review_packet" and row["id"] == request["id"]), None)
        if (pending is None or pending["claim"] != study["claim"]
                or pending["packet_sha256"] != identity(request["packet"])
                or request["packet"]["material"] != material):
            raise SystemExit("prepared review packet differs from the frozen public summary")
        if args.send and any(row["kind"] == "verified_review" and row["packet"] == request["id"] for row in records):
            raise SystemExit("prepared review packet has already been consumed")
    else:
        review.mkdir()
        identifier, packet = ledger.review_packet(study["question"], study["claim"], material)
        request = {"id": identifier, "packet": packet}
        ticket.write_text(canonical(request), encoding="utf-8")
    prompt = ("Independently review this public synthetic Gaussian flow matching claim. Use only the supplied "
              "packet, no tools. Return one plain JSON object with keys nonce, correctness, novelty, significance, "
              "reproducibility, publication_readiness, alternatives, disposition. Echo the exact packet nonce. "
              "Disposition must be ACCEPT, REVISE, or REJECT.\n"
              + canonical(request["packet"]))
    (review / "prompt.txt").write_text(prompt, encoding="utf-8")
    if not args.send:
        print(canonical({"request": request["id"], "state": "PREPARED"}))
        return
    tool = shutil.which("codex")
    if tool is None:
        raise SystemExit("native Codex CLI not available")
    trace = review / "trace.jsonl"
    with (tempfile.TemporaryDirectory(prefix="ri-standalone-review-") as fixture,
          trace.open("xb") as out, (review / "stderr.txt").open("xb") as err):
        subprocess.run([tool, "-a", "never", "exec", "-c", 'approval_policy="never"',
                        "--disable", "shell_tool", "--disable", "multi_agent_v2", "-c", 'web_search="disabled"',
                        "-c", "project_doc_max_bytes=0",
                        "--ignore-user-config", "--skip-git-repo-check", "--ephemeral", "--model", "gpt-6.2-astra",
                        "--sandbox", "read-only", "-C", fixture, "--json", "-"], cwd=fixture,
                       input=prompt.encode(), stdout=out, stderr=err, check=True, timeout=120)
    record(ledger, study["question"], request, trace, review,
           trace_origin="OPERATOR_CAPTURED_CLI", model="gpt-6.2-astra",
           trust_boundary="OPERATOR_LOCAL_CODEX_READONLY")


def record(ledger: Discovery, question: str, request: dict, trace: Path, review: Path, *,
           trace_origin: str = "SUPPLIED_TRACE_FILE", model: str | None = None,
           trust_boundary: str = "UNVERIFIED_EXTERNAL_TRACE") -> None:
    identifier = ledger.record_review_trace(
        question, request["id"], request["packet"], trace.read_bytes(),
        trace_origin=trace_origin, model=model, trust_boundary=trust_boundary,
    )
    result = next(row for row in ledger.records(question) if row["id"] == identifier)
    (review / "result.json").write_text(canonical(result), encoding="utf-8")
    print(canonical({"id": identifier, "disposition": result["disposition"], "qualification": result["qualification"]}))


if __name__ == "__main__":
    main()
