"""Collect and register an independent review of explicitly public synthetic summary data."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ri.contracts import canonical, digest, from_json  # noqa: E402
from ri.discovery import Discovery, IndependentReview  # noqa: E402
from ri.ledger import Ledger  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--mechanisms", type=Path)
    parser.add_argument("--attempt", type=int, default=1)
    args = parser.parse_args()
    work = args.work.resolve(strict=True)
    study = from_json((work / "study-result.json").read_bytes())
    if not study["claim"]:
        raise SystemExit("there is no proposed claim to review")
    claim = next(item for item in study["research_records"] if item["id"] == study["claim"])
    protocol = json.loads((ROOT / "outputs" / "RI-v0.3-flow-protocol.json").read_bytes())
    for phase in ("search", "validation", "final_holdout"):
        protocol[phase]["seed_count"] = len(protocol[phase].pop("seeds"))
    packet = {"statement": claim["statement"], "scope": claim["scope"], "protocol": protocol,
              "results": [{"phase": row["phase"], "proposal": row["proposal"], "verdict": row["verdict"],
                           "effects": row["feedback"]["signed_effect"]} for row in study["experiments"]],
              "prior_art": ["https://arxiv.org/abs/2210.02747v2", "https://arxiv.org/abs/2609.39488"]}
    name = "independent-review-mechanisms" if args.mechanisms else "independent-review"
    review = work / (name if args.attempt == 1 else f"{name}-{args.attempt}")
    if args.mechanisms:
        follow_up = json.loads(args.mechanisms.read_bytes())
        packet["exploratory_mechanisms"] = {"grid": follow_up["grid"], "summary": follow_up["summary"],
            "mesh": "t_j=tan(pi*j/(2*N))/(sigma+tan(pi*j/(2*N))) for j=1..N-1, plus exact endpoints",
            "scope": "fresh diagnostic grid, final holdout was not opened again"}
    review.mkdir()
    prompt = ("Independently review this public synthetic Gaussian flow matching claim. Use only the supplied "
              "packet, no tools. Review mathematical correctness, need for additional evidence, novelty versus "
              "prior art, significance and alternative explanations. Return JSON only with keys correctness, "
              "novelty, significance, alternatives, disposition. The last value must be ACCEPT, REVISE, or REJECT.\n"
              + canonical(packet))
    tool = shutil.which("codex")
    if tool is None:
        raise SystemExit("native Codex CLI not available")
    (review / "prompt.txt").write_text(prompt, encoding="utf-8")
    trace = review / "trace.jsonl"
    with trace.open("wb") as out, (review / "stderr.txt").open("wb") as err:
        subprocess.run([tool, "-a", "never", "exec", "-c", 'approval_policy="never"',
                        "--ignore-user-config", "--skip-git-repo-check", "--ephemeral", "--model", "gpt-6.2-astra",
                        "--sandbox", "read-only", "-C", str(review), "--json", "-"], cwd=review,
                       input=prompt.encode(), stdout=out, stderr=err, check=True, timeout=120)
    events = [json.loads(line) for line in trace.read_bytes().splitlines()]
    items = [event["item"] for event in events if event["type"] == "item.completed"]
    messages = [item["text"] for item in items if item["type"] == "agent_message"]
    if not messages or any(item["type"] not in {"agent_message", "reasoning"} for item in items):
        raise SystemExit("independent reviewer did not follow the input-only protocol")
    answer = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", messages[-1].strip()))
    if set(answer) != {"correctness", "novelty", "significance", "alternatives", "disposition"}:
        raise SystemExit("review returned invalid fields")
    proof = digest(trace.read_bytes())
    ledger = Discovery(Ledger(work / "research.db"))
    identifier = ledger.review(study["question"], study["claim"],
                               IndependentReview("Independent Codex GPT-6.2 Astra", proof, **answer))
    (review / "result.json").write_text(canonical({"id": identifier, "model": "gpt-6.2-astra", **answer}),
                                        encoding="utf-8")
    print(canonical({"id": identifier, "disposition": answer["disposition"]}))


if __name__ == "__main__":
    main()
