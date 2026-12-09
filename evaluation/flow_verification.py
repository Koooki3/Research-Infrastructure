"""Preregister and evaluate fresh, paired Gaussian midpoint mechanism samples.

Supports both standalone diagnostic runs and RI-ledger-bound sealed confirmatory
studies (F58), separating public deterministic replay from one-shot sealed holdout.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import math
from pathlib import Path
import random
import secrets
from statistics import fmean, median, pstdev
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BANDS = {"small": [-4, -2], "middle": [-0.5, 0.5], "large": [2, 4]}
STEPS = [4, 6, 10, 16]
REPLICATES = 8
DRAWS = 8
EPSILON = 1e-10
METRIC_NAME = "terminal_log_scale_error"
METRIC_UNIT = "absolute_log_ratio"
RULES = {
    "H1": "Support if local absolute defect is reduced on more than half of cases in every band; "
          "oppose if at most half in every band; otherwise heterogeneous.",
    "H2": "Among angle wins, support if increased cancellation contributes more than local "
          "improvement on over half of cases; otherwise oppose. No angle wins means inconclusive.",
    "H3": "Support if the overall mean absolute log-error gain is positive, both extreme bands "
          "have positive mean gain, and the middle band has no positive mean gain; otherwise oppose.",
}

MECHANISM_EVALUATOR = b"""import math, random

def _mesh(sigma, steps, angle):
    if not angle:
        return [i / steps for i in range(steps + 1)]
    times = [math.tan(i * math.pi / (2 * steps)) for i in range(1, steps)]
    return [0.0, *(v / (sigma + v) for v in times), 1.0]

def _terminal_log_error(sigma, nodes):
    def var(t):
        return (1.0 - t) ** 2 + (sigma * t) ** 2
    def coeff(t):
        return ((sigma * sigma + 1.0) * t - 1.0) / var(t)
    total = 0.0
    for a, b in zip(nodes, nodes[1:]):
        h = b - a
        factor = 1.0 + h * coeff(a + h / 2.0) * (1.0 + h * coeff(a) / 2.0)
        if factor == 0.0 or var(a) <= 0.0 or var(b) <= 0.0:
            raise ValueError("degenerate propagation factor or non-positive variance")
        total += math.log(abs(factor)) - 0.5 * (math.log(var(b)) - math.log(var(a)))
    return abs(total)

def score(config, dataset, seed):
    angle = bool(config["angle"])
    rng = random.Random(seed)
    errors = []
    for band in sorted(dataset["bands"]):
        lo, hi = dataset["bands"][band]
        for _ in range(dataset["draws"]):
            sigma = 2.0 ** rng.uniform(lo, hi)
            for steps in dataset["steps"]:
                errors.append(_terminal_log_error(sigma, _mesh(sigma, steps, angle)))
    return math.fsum(errors) / len(errors)
"""


def fingerprint() -> str:
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def freeze() -> dict[str, Any]:
    public = json.loads((ROOT / "outputs" / "RI-v0.3-flow-protocol.json").read_bytes())
    seen = {seed for phase in ("search", "validation", "final_holdout") for seed in public[phase]["seeds"]}
    splits: dict[str, list[int]] = {"validation": [], "final": []}
    for seeds in splits.values():
        while len(seeds) < REPLICATES:
            seed = secrets.randbits(32)
            if seed not in seen:
                seeds.append(seed)
                seen.add(seed)
    return {"frozen_at": datetime.now(timezone.utc).isoformat(), "implementation_sha256": fingerprint(),
            "metric": {"name": METRIC_NAME, "unit": METRIC_UNIT, "direction": "min",
                       "distinct_from_v03_metric": "mean_squared_relative_std_error"},
            "units": "independent seed groups; NFE and band measurements are repeated within each group",
            "steps": STEPS, "bands_log2_sigma": BANDS, "draws_per_seed_band": DRAWS, "epsilon": EPSILON,
            "plans": RULES, "splits": splits}


def mesh(sigma: float, steps: int, angle: bool) -> list[float]:
    if not angle:
        return [index / steps for index in range(steps + 1)]
    times = [math.tan(index * math.pi / (2 * steps)) for index in range(1, steps)]
    return [0.0, *(value / (sigma + value) for value in times), 1.0]


def defects(sigma: float, nodes: list[float]) -> tuple[float, float]:
    def variance(t: float) -> float:
        return (1 - t) ** 2 + (sigma * t) ** 2

    def coefficient(t: float) -> float:
        return ((sigma * sigma + 1) * t - 1) / variance(t)

    terms = []
    for start, end in zip(nodes, nodes[1:]):
        h = end - start
        v_start, v_end = variance(start), variance(end)
        factor = 1 + h * coefficient(start + h / 2) * (1 + h * coefficient(start) / 2)
        if v_start <= 0 or v_end <= 0 or factor == 0:
            raise ValueError("scalar variance positivity or non-zero propagation condition violated")
        terms.append(math.log(abs(factor)) - (math.log(v_end) - math.log(v_start)) / 2)
    return math.fsum(terms), math.fsum(map(abs, terms))


def decimal_endpoint(sigma: float, nodes: list[float]) -> float:
    with localcontext() as context:
        context.prec = 45
        target = Decimal.from_float(sigma)

        def derivative(t: Decimal, value: Decimal) -> Decimal:
            source_weight, target_weight = 1 - t, t * target
            return value * (target * target_weight - source_weight) / (source_weight**2 + target_weight**2)

        state = Decimal(1)
        times = [Decimal.from_float(node) for node in nodes]
        for start, end in zip(times, times[1:]):
            half = (end - start) / 2
            predicted = state + half * derivative(start, state)
            state += 2 * half * derivative(start + half, predicted)
        return float((abs(state) / target).ln())


def measure(sigma: float, steps: int) -> dict[str, float]:
    summaries = []
    for angle in (False, True):
        nodes = mesh(sigma, steps, angle)
        terminal, local = defects(sigma, nodes)
        independent = decimal_endpoint(sigma, nodes)
        if not math.isclose(terminal, independent, abs_tol=EPSILON, rel_tol=EPSILON):
            raise ValueError("local product and independent Decimal endpoint disagree")
        summaries.append((abs(terminal), local))
    (uniform, local_u), (angle, local_a) = summaries
    local_gain = local_u - local_a
    cancellation_gain = (local_a - angle) - (local_u - uniform)
    gain = uniform - angle
    if not math.isclose(gain, local_gain + cancellation_gain, abs_tol=EPSILON):
        raise ValueError("error attribution identity failed")
    return {"sigma": sigma, "nfe": 2 * steps, "gain": gain, "local_gain": local_gain,
            "cancellation_gain": cancellation_gain, "uniform_error": uniform, "angle_error": angle}


def _dispersion(values: list[float]) -> dict[str, float]:
    return {
        "n_seed_groups": len(values),
        "mean": fmean(values),
        "median": median(values),
        "std": pstdev(values) if len(values) > 1 else 0.0,
        "min": min(values),
        "max": max(values),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    replicates = sorted({int(row["replicate"]) for row in rows})
    overall_by_seed = [fmean(row["gain"] for row in rows if row["replicate"] == rep) for rep in replicates]
    groups = {band: [row for row in rows if row["band"] == band] for band in BANDS}
    band_statistics = {}
    for band, group in groups.items():
        means = [fmean(row["gain"] for row in group if row["replicate"] == rep) for rep in replicates]
        band_statistics[band] = {
            "mean_gain": fmean(means),
            "seed_group_min_max": [min(means), max(means)],
            "seed_group_dispersion": _dispersion(means),
            "local_win_rate": fmean(row["local_gain"] > EPSILON for row in group),
            "angle_win_rate": fmean(row["gain"] > EPSILON for row in group),
        }
    nfe_levels = sorted({int(row["nfe"]) for row in rows})
    by_nfe = {}
    for nfe in nfe_levels:
        subset = [row for row in rows if int(row["nfe"]) == nfe]
        nfe_seed_means = [fmean(row["gain"] for row in subset if row["replicate"] == rep) for rep in replicates]
        by_nfe[str(nfe)] = {
            "seed_group_dispersion": _dispersion(nfe_seed_means),
            "angle_win_rate": fmean(row["gain"] > EPSILON for row in subset),
        }
    rates = [group["local_win_rate"] for group in band_statistics.values()]
    gains = {band: group["mean_gain"] for band, group in band_statistics.items()}
    wins = [row for row in rows if row["gain"] > EPSILON]
    cancellation_rate = (fmean(row["cancellation_gain"] > row["local_gain"] + EPSILON for row in wins)
                         if wins else None)
    return {
        "metric": {"name": METRIC_NAME, "unit": METRIC_UNIT,
                   "not_comparable_by_percentage_to": "mean_squared_relative_std_error"},
        "decomposition_kind": "EXACT_ALGEBRAIC_IDENTITY_NOT_CAUSAL_PROOF",
        "assumptions": ["exact_scalar_gaussian_velocity", "positive_variance",
                        "nonzero_propagation_factor", "explicit_midpoint_fixed_nfe"],
        "failure_boundaries": ["does_not_prove_learned_velocity_field_or_vla_gains",
                               "does_not_prove_multidimensional_generalization"],
        "paired_cases": len(rows), "seed_groups": len(replicates),
        "overall_seed_group_dispersion": _dispersion(overall_by_seed),
        "bands": band_statistics,
        "by_nfe": by_nfe,
        "cancellation_dominant_rate_in_wins": cancellation_rate,
        "H1": "SUPPORTS" if min(rates) > .5 else "OPPOSES" if max(rates) <= .5 else "HETEROGENEOUS",
        "H2": "INCONCLUSIVE" if cancellation_rate is None else
              "SUPPORTS" if cancellation_rate > .5 else "OPPOSES",
        "H3": "SUPPORTS" if fmean(gains.values()) > EPSILON and gains["middle"] <= EPSILON
              and min(gains["small"], gains["large"]) > EPSILON else "OPPOSES",
        "counterexample": min(rows, key=lambda row: row["gain"]),
    }


def evaluate_seeds(seeds: list[int], *, bands: dict[str, list[float]] = BANDS,
                   steps: list[int] = STEPS, draws: int = DRAWS) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for replicate, seed in enumerate(seeds):
        generator = random.Random(seed)
        for band in sorted(bands):
            lo, hi = bands[band]
            for _ in range(draws):
                sigma = 2 ** generator.uniform(lo, hi)
                rows.extend({"replicate": replicate, "band": band, **measure(sigma, n)} for n in steps)
    return rows


def build_confirmatory_report(ledger_path: Path, key: bytes, protocol_path: Path, split: str,
                              trial: str, run_id: str, out: Path, *, mode: str) -> dict[str, Any]:
    """Idempotently build & cross-verify a confirmatory report from an already-settled RI receipt (F65)."""
    from ri.campaign import Campaigns
    from ri.discovery import Discovery
    from ri.ledger import Ledger
    from ri.receipts import open_receipt

    raw = protocol_path.read_bytes()
    protocol_doc = json.loads(raw)
    seeds = tuple(sorted(int(s) for s in protocol_doc["splits"][split]))
    ledger = Ledger(ledger_path)
    campaigns = Campaigns(ledger)
    discovery = Discovery(ledger)
    ev = campaigns.evidence(trial, run_id, key)
    inputs = campaigns.inputs(trial)
    with ledger.transaction(write=False) as db:
        camp_row = campaigns._get_campaign(db, inputs.campaign)
        receipt = open_receipt(ledger._read(db, ev["receipt"]), key, camp_row["authority"])
    if receipt["observation"]["outcome"] != "ok":
        raise ValueError(f"cannot build confirmatory summary from non-ok receipt: {receipt['observation']['outcome']}")
    # Cross-verify every diagnostic per-seed mean directly against the authenticated receipt's raw scores!
    rows = evaluate_seeds(list(seeds))
    receipt_scores = {int(seed): (float(b_score), float(c_score))
                      for seed, b_score, c_score in receipt["observation"]["scores"]}
    for replicate, seed in enumerate(seeds):
        rep_rows = [r for r in rows if r["replicate"] == replicate]
        diag_u = fmean(r["uniform_error"] for r in rep_rows)
        diag_a = fmean(r["angle_error"] for r in rep_rows)
        rec_u, rec_a = receipt_scores[seed]
        if (not math.isclose(diag_u, rec_u, abs_tol=1e-11, rel_tol=1e-11)
                or not math.isclose(diag_a, rec_a, abs_tol=1e-11, rel_tol=1e-11)):
            raise ValueError(f"diagnostic breakdown disagrees with authenticated receipt on seed {seed}")
    question = ledger.question(
        "Does variance-angle time meshing reduce mean terminal log-scale error across Gaussian scale bands?"
    )
    records = discovery.records(question)
    obs = next((r for r in records if r["kind"] == "observation" and r.get("run") == run_id), None)
    report = {
        "mode": mode,
        "protocol_sha256": hashlib.sha256(raw).hexdigest(),
        "split": split,
        "primary_metric_authenticated_by_receipt": True,
        "diagnostic_breakdown_replay": "INDEPENDENT_NON_FEEDBACK_REPLAY_MATCHED_TO_RECEIPT",
        "receipt_sha256": ev["receipt"],
        "receipt_scores_by_seed": {str(k): list(v) for k, v in sorted(receipt_scores.items())},
        "ri_binding": {
            "question": question, "campaign": inputs.campaign,
            "trial": trial, "run": run_id, "split_id": ev["split_id"],
            "observation": None if obs is None else obs["id"],
            "signed_effect": None if obs is None else obs["signed_effect"],
        },
        "summary": summarize(rows),
        "rows": rows,
    }
    tmp = out.with_suffix(out.suffix + f".tmp-{secrets.token_hex(6)}")
    try:
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
        if out.exists():
            raise FileExistsError(f"refusing to overwrite existing report: {out}")
        tmp.rename(out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return report


def run_ri_confirmatory(ledger_path: Path, key: bytes, protocol_path: Path, split: str, out: Path,
                        *, mode: str = "sealed-confirmatory", family: str = "flow-mechanism-v05") -> dict[str, Any]:
    """Bind confirmatory mechanism evaluation to RI's frozen split, metric contract and one-shot authorization."""
    from ri.campaign import Campaigns, DataPurpose, Sensitivity
    from ri.campaign_runner import execute
    from ri.contracts import MetricContract, Protocol, canonical, digest
    from ri.discovery import Discovery, EmpiricalProposition, ResearchPlan, ValidationContract
    from ri.ledger import Ledger

    if mode not in {"public-replay", "sealed-confirmatory"}:
        raise ValueError("mode must be public-replay or sealed-confirmatory")
    if out.exists():
        raise FileExistsError(f"refusing to overwrite existing output: {out}")
    raw = protocol_path.read_bytes()
    protocol_doc = json.loads(raw)
    expected = (fingerprint(), STEPS, BANDS, DRAWS, EPSILON, RULES)
    keys = ("implementation_sha256", "steps", "bands_log2_sigma", "draws_per_seed_band", "epsilon", "plans")
    if tuple(protocol_doc[k] for k in keys) != expected:
        raise ValueError("execution does not match the preregistered implementation or rules")
    seeds = tuple(sorted(int(s) for s in protocol_doc["splits"][split]))
    ledger = Ledger(ledger_path)
    if not ledger_path.exists():
        ledger.init("algorithm")
    campaigns = Campaigns(ledger)
    discovery = Discovery(ledger)
    question = ledger.question(
        "Does variance-angle time meshing reduce mean terminal log-scale error across Gaussian scale bands?"
    )
    hypothesis = ledger.hypothesis(
        question,
        "Variance-angle mesh lowers mean terminal log-scale error across tested seed groups.",
        "Mean terminal log-scale error increases or fails to beat threshold across tested seed groups.",
        "Gains are regime-dependent and fail in coarse middle-scale regimes.",
    )
    dataset = canonical({"bands": BANDS, "steps": STEPS, "draws": DRAWS,
                         "protocol_sha256": hashlib.sha256(raw).hexdigest()}).encode()
    metric = MetricContract(METRIC_NAME, METRIC_UNIT, "min", "mean_paired_signed_effect")
    purpose = DataPurpose.FINAL_HOLDOUT if mode == "sealed-confirmatory" else DataPurpose.VALIDATION
    split_id = campaigns.register_split(
        key, family=family, split_name=f"{mode}-{split}-{hashlib.sha256(raw).hexdigest()[:8]}",
        dataset=dataset, seeds=seeds,
        sample_ids=tuple(f"{family}-{split}-{seed}" for seed in seeds),
        generator=digest(MECHANISM_EVALUATOR), sealed=(mode == "sealed-confirmatory"),
        exposure_mode="OPERATOR_DECLARED_SEALED" if mode == "sealed-confirmatory" else "OPEN_REPLAY",
    )
    deadline = int(time.time()) + 3600
    spec = Protocol(seeds, "min", 1e-6, -1e-6, 1, 15, 15)
    initial = canonical({"angle": False}).encode()
    candidate = canonical({"angle": True}).encode()
    camp_id = campaigns.create(
        hypothesis, spec, evaluator=MECHANISM_EVALUATOR, dataset=dataset, initial=initial,
        key=key, budget_ms=60_000, deadline=deadline,
        sensitivity=Sensitivity.PRIVATE if mode == "sealed-confirmatory" else Sensitivity.PUBLIC,
        data_purpose=purpose, metric=metric, split_id=split_id,
        reason=f"RI-bound {mode} flow mechanism study ({split})",
    )
    trial = campaigns.propose(camp_id, candidate, "Variance-angle mesh vs uniform time",
                              expected=digest(initial), expected_revision=0)
    plan = discovery.plan(
        question,
        ResearchPlan(hypothesis, f"{mode}:{split}", "Mean paired terminal log-scale error across seed groups",
                     "holdout" if mode == "sealed-confirmatory" else "validation", 0.9, 0.9, 15_000),
        validation=ValidationContract(METRIC_NAME, 1e-6, -1e-6, unit=METRIC_UNIT,
                                      direction="min", aggregation="mean_paired_signed_effect"),
    )
    discovery.bind_trial(question, plan, trial)
    auth_id = None
    if mode == "sealed-confirmatory":
        auth_id = campaigns.authorize_final(
            trial, key, rationale=f"One-shot sealed confirmatory study ({split})", require_sealed_split=True
        )
    # Consumes the ledger one-shot lease BEFORE writing any output path (changing --out cannot rerun!)
    exec_result = execute(campaigns, trial, f"flow-verification-{mode}", key, digest(MECHANISM_EVALUATOR))
    obs_id = discovery.observe_run(question, trial, exec_result["run"], key, f"Authenticated {mode} run ({split})")
    obs = next(r for r in discovery.records(question) if r["id"] == obs_id)
    effects = obs["signed_effect"]
    verdict = ("SUPPORTS" if effects["mean"] >= 1e-6 else "OPPOSES" if effects["mean"] <= -1e-6 else "INCONCLUSIVE")
    assess_id = discovery.assess(question, plan, verdict, f"Mean paired signed effect = {effects['mean']}", [obs_id])
    prop_id = None
    if verdict == "SUPPORTS":
        prop_id = discovery.proposition(
            question,
            EmpiricalProposition(
                hypothesis=hypothesis, metric=METRIC_NAME, unit=METRIC_UNIT, direction="min",
                aggregation="mean_paired_signed_effect", quantifier="tested_split_mean",
                baseline=digest(initial), candidate=digest(candidate),
                population=(split_id,), threshold=1e-6,
                scope_bounds=("exact_scalar_gaussian", "explicit_midpoint", "fixed_nfe", "tested_seed_groups"),
            ),
            [assess_id], [],
        )
    report = build_confirmatory_report(ledger_path, key, protocol_path, split, trial, exec_result["run"], out, mode=mode)
    report["ri_binding"].update(hypothesis=hypothesis, authorization=auth_id, assessment=assess_id,
                                proposition=prop_id, verdict=verdict)
    return report


def run(protocol_path: Path, split: str, out: Path, *, allow_open_exploratory: bool = False) -> None:
    if split == "final" and not allow_open_exploratory:
        raise ValueError("standalone unsealed run refuses final split; use --ri-ledger or --allow-open-exploratory")
    raw = protocol_path.read_bytes()
    protocol = json.loads(raw)
    expected = (fingerprint(), STEPS, BANDS, DRAWS, EPSILON, RULES)
    keys = ("implementation_sha256", "steps", "bands_log2_sigma", "draws_per_seed_band", "epsilon", "plans")
    if tuple(protocol[key] for key in keys) != expected:
        raise ValueError("execution does not match the preregistered implementation or rules")
    with out.open("x", encoding="utf-8") as stream:
        rows = evaluate_seeds(protocol["splits"][split])
        json.dump({"mode": "OPEN_EXPLORATORY_STANDALONE_UNSEALED",
                   "protocol_sha256": hashlib.sha256(raw).hexdigest(), "split": split,
                   "summary": summarize(rows), "rows": rows}, stream, indent=2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("protocol", type=Path)
    parser.add_argument("--split", choices=("validation", "final"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--ri-ledger", type=Path, help="bind execution to an authoritative RI ledger")
    parser.add_argument("--key", type=Path, help="operator execution key for RI-bound execution")
    parser.add_argument("--mode", choices=("public-replay", "sealed-confirmatory"), default="sealed-confirmatory")
    parser.add_argument("--recover-trial", help="recover report from an already-settled trial without new holdout")
    parser.add_argument("--recover-run", help="recover report from an already-settled run without new holdout")
    parser.add_argument("--allow-open-exploratory", action="store_true",
                        help="explicitly allow standalone unsealed evaluation on open exploratory splits")
    args = parser.parse_args()
    if bool(args.split) != bool(args.out):
        parser.error("execution requires both --split and --out")
    if args.ri_ledger and not (args.split and args.key):
        parser.error("--ri-ledger requires --split, --out, and --key")
    if args.split:
        if args.ri_ledger and args.recover_trial and args.recover_run:
            build_confirmatory_report(args.ri_ledger, args.key.read_bytes(), args.protocol, args.split,
                                      args.recover_trial, args.recover_run, args.out, mode=args.mode)
        elif args.ri_ledger:
            run_ri_confirmatory(args.ri_ledger, args.key.read_bytes(), args.protocol, args.split,
                                args.out, mode=args.mode)
        else:
            run(args.protocol, args.split, args.out, allow_open_exploratory=args.allow_open_exploratory)
    else:
        with args.protocol.open("x", encoding="utf-8") as stream:
            json.dump(freeze(), stream, indent=2)


if __name__ == "__main__":
    main()
