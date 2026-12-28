"""Create a synthetic source-bound review package in a new local directory."""

import argparse
import json
from pathlib import Path

from ri.contracts import digest, identity


def example(root: Path, opposed: bool = False) -> Path:
    root.mkdir(parents=True, exist_ok=False)

    def put(name: str, content: str | dict) -> dict[str, str]:
        raw = (content if isinstance(content, str) else json.dumps(content, indent=2, ensure_ascii=False) + "\n").encode()
        (root / name).write_bytes(raw)
        return {"path": name, "sha256": digest(raw)}

    manuscript = put("paper.tex", "For every integer n, n + 0 = n.\n")
    paper_hash = manuscript["sha256"]
    claims = put("claims.json", {"manuscript_sha256": paper_hash,
                                "claims": [{"id": "C1", "quote": "For every integer n, n + 0 = n."}]})
    evidence = [{"id": "E1", "claim": "C1", "stance": "support",
                 "asset": put("proof.txt", "The additive identity is 0.\n")}]
    if opposed:
        evidence.append({"id": "E2", "claim": "C1", "stance": "refute",
                         "asset": put("objection.txt", "Reviewer requests clarification of the domain.\n")})
    context = identity(["ri-review-map-v1", manuscript, claims, evidence])
    reviews = []
    for reviewer in ("R1", "R2"):
        verdict = "oppose" if opposed and reviewer == "R2" else "support"
        quote = ("The domain needs clarification." if verdict == "oppose" else
                 "The identity follows." if reviewer == "R1" else "Zero is the additive identity.")
        source = put(reviewer + ".txt", quote + "\n")
        review = {"reviewer": reviewer, "independent": True, "manuscript_sha256": paper_hash,
                  "context_sha256": context,
                  "source": source, "findings": [{"claim": "C1", "verdict": verdict,
                  "evidence": [e["id"] for e in evidence], "quote": quote, "reason": quote}]}
        reviews.append(put(reviewer + ".json", review))
    decisions = put("decisions.json", {"manuscript_sha256": paper_hash,
                    "review_sha256": [r["sha256"] for r in reviews],
                    "decisions": [{"reviewer": r, "claim": "C1", "disposition": "accept",
                                   "reason": "Recorded for the next revision."} for r in ("R1", "R2")]})
    put("manifest.json", {"manuscript": manuscript, "claims": claims, "evidence": evidence,
                          "reviews": reviews, "decisions": decisions})
    return root / "manifest.json"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--opposed", action="store_true")
    args = parser.parse_args()
    print(example(args.directory, args.opposed))
