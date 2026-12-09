"""Check the published synthetic replay through the ledger and raw sample APIs."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ri.campaign import Campaigns  # noqa: E402
from ri.contracts import from_json  # noqa: E402
from ri.discovery import Discovery  # noqa: E402
from ri.ledger import Ledger  # noqa: E402


def main(work: Path) -> None:
    report = from_json((work / "study-result.json").read_bytes())
    ledger = Ledger(work / "research.db")
    key = (work / "operator.key").read_bytes()
    with ledger.transaction(write=False) as db:
        if db.execute("SELECT COUNT(*) FROM final_evaluation_access").fetchone()[0] != 1:
            raise SystemExit("public replay did not consume exactly one final authorization")
    discovery = Discovery(ledger)
    records = {row["id"]: row for row in discovery.records(report["question"])}
    if records.get(report["claim"], {}).get("qualification") != "PROTOCOL_SUPPORTED":
        raise SystemExit("public replay did not establish its bounded empirical claim")
    if len(records[report["claim"]].get("reproduction", [])) < 2:
        raise SystemExit("claim does not link its validation and holdout receipts")
    if not any(item["verdict"] == "INVALID" for item in report["experiments"]):
        raise SystemExit("invalid mesh negative control did not fail")
    heldout = next(item for item in report["experiments"] if item["phase"] == "final_holdout")
    campaigns = Campaigns(ledger)
    trial, run = (heldout["feedback"][field] for field in ("trial", "run"))
    sample = campaigns.inputs(trial).protocol.seeds[0]
    reference, candidate = [from_json(campaigns.candidate_response(trial, run, key, sample, arm))
                            for arm in ("baseline", "candidate")]
    if reference == candidate:
        raise SystemExit("replay did not preserve the two distinct raw responses")
    print("Public replay verified the one-shot authorization, negative control, raw responses and claim binding")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
