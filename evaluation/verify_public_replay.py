"""Check the published synthetic replay through the ledger, two independent oracles, and raw sample APIs."""
from __future__ import annotations

from decimal import Decimal, localcontext
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "examples"))
sys.path.insert(0, str(ROOT / "evaluation"))

from flow_oracle import request as oracle_request, score_response  # noqa: E402
from flow_verification import measure  # noqa: E402
from ri.campaign import Campaigns  # noqa: E402
from ri.contracts import from_json  # noqa: E402
from ri.discovery import Discovery  # noqa: E402
from ri.ledger import Ledger  # noqa: E402
from ri.receipts import open_receipt  # noqa: E402

PUBLIC_PROBES = {
    "a": ((0.249, 4), -0.005329696),
    "b": ((0.125, 10), 0.003042077),
    "c": ((1.0, 6), -0.000295285),
    "d": ((8.0, 16), 0.000776583),
    "e": ((0.249, 10), -0.000311376),
}


def independent_decimal_score(response: list[list[float]], dataset: dict, seed: int) -> float:
    """Second independent high-precision Decimal midpoint oracle distinct from float flow_oracle.py."""
    task = oracle_request(dataset, seed)
    with localcontext() as ctx:
        ctx.prec = 40
        errors = []
        for scale, mesh in zip(task["scales"], response, strict=True):
            sigma = Decimal.from_float(scale)
            state = Decimal(1)
            nodes = [Decimal.from_float(float(v)) for v in mesh]
            for left, right in zip(nodes[:-1], nodes[1:], strict=True):
                dt = right - left

                def drift(t: Decimal) -> Decimal:
                    w = Decimal(1) - t
                    return (t * sigma * sigma - w) / (w * w + (t * sigma) ** 2)

                mid = state + (dt / 2) * drift(left) * state
                state = state + dt * drift(left + dt / 2) * mid
            rel = (abs(state) - sigma) / sigma
            errors.append(float(rel * rel))
        return math.fsum(errors) / len(errors)


def verify_public_probes() -> dict[str, float]:
    checked: dict[str, float] = {}
    for case, ((sigma, steps), expected) in PUBLIC_PROBES.items():
        actual = measure(sigma, steps)["gain"]
        if not math.isclose(actual, expected, abs_tol=1e-7, rel_tol=1e-5):
            raise SystemExit(f"public probe {case} drifted: actual={actual} expected={expected}")
        checked[case] = actual
    return checked


def main(work: Path) -> None:
    probes = verify_public_probes()
    report = from_json((work / "study-result.json").read_bytes())
    ledger = Ledger(work / "research.db")
    key = (work / "operator.key").read_bytes()
    with ledger.transaction(write=False) as db:
        if db.execute("SELECT COUNT(*) FROM final_evaluation_access").fetchone()[0] != 1:
            raise SystemExit("public replay did not consume exactly one final authorization")
    discovery = Discovery(ledger)
    records = {row["id"]: row for row in discovery.records(report["question"])}
    prop_id = report.get("proposition")
    if not prop_id or records.get(prop_id, {}).get("qualification") != "PROTOCOL_SUPPORTED":
        raise SystemExit("public replay did not establish its structured empirical proposition")
    # F64: public replay MUST be marked OPEN_REPLAY_CONSUMED, NOT blind sealed holdout!
    if (records[prop_id].get("holdout_attestation") != "OPEN_REPLAY_CONSUMED"
            or records[prop_id].get("sealed_holdout_verified") is not False):
        raise SystemExit("public open replay was mislabeled as blind sealed holdout")
    claim_record = records.get(report["claim"], {})
    if (claim_record.get("qualification") != "BOUND_INTERPRETATION"
            or claim_record.get("proposition") != prop_id
            or claim_record.get("narrative_qualification") != "UNREVIEWED_PROSE"):
        raise SystemExit("public replay claim did not preserve proposition/prose separation")
    if len(claim_record.get("reproduction", [])) < 2:
        raise SystemExit("claim does not link its validation and holdout receipts")
    if not any(item["verdict"] == "INVALID" for item in report["experiments"]):
        raise SystemExit("invalid mesh negative control did not fail")
    campaigns = Campaigns(ledger)
    verified_runs = 0
    for phase in ("validation", "final_holdout"):
        entry = next(item for item in report["experiments"] if item["phase"] == phase)
        trial, run = (entry["feedback"][field] for field in ("trial", "run"))
        inputs = campaigns.inputs(trial)
        dataset = from_json(inputs.artifacts["dataset"])
        ev = campaigns.evidence(trial, run, key)
        with ledger.transaction(write=False) as db:
            campaign_row = campaigns._get_campaign(db, inputs.campaign)
            receipt = open_receipt(ledger._read(db, ev["receipt"]), key, campaign_row["authority"])
        scores = receipt["observation"]["scores"]
        for seed, baseline_score, candidate_score in scores:
            reference = from_json(campaigns.candidate_response(trial, run, key, seed, "baseline"))
            candidate = from_json(campaigns.candidate_response(trial, run, key, seed, "candidate"))
            if reference == candidate:
                raise SystemExit(f"replay {phase} seed {seed} did not preserve two distinct raw responses")
            for recompute in (score_response, independent_decimal_score):
                recomputed_base = recompute(reference, dataset, seed)
                recomputed_cand = recompute(candidate, dataset, seed)
                if (not math.isclose(recomputed_base, baseline_score, abs_tol=1e-11, rel_tol=1e-11)
                        or not math.isclose(recomputed_cand, candidate_score, abs_tol=1e-11, rel_tol=1e-11)):
                    raise SystemExit(f"independent oracle score mismatch on {phase} seed {seed}")
        verified_runs += 1
    print(json.dumps({
        "public_replay": "PASS",
        "independently_recomputed_phases": verified_runs,
        "oracles_cross_checked": ["float_flow_oracle", "decimal_40_digit_midpoint_oracle"],
        "probes_verified": sorted(probes),
        "holdout_attestation": records[prop_id]["holdout_attestation"],
        "proposition_qualification": records[prop_id]["qualification"],
        "claim_qualification": claim_record["qualification"],
    }, sort_keys=True))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
