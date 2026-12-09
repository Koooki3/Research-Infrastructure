"""Preregister and evaluate fresh, paired Gaussian midpoint mechanism samples."""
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
from statistics import fmean

BANDS = {"small": [-4, -2], "middle": [-0.5, 0.5], "large": [2, 4]}
STEPS = [4, 6, 10, 16]
REPLICATES = 8
DRAWS = 8
EPSILON = 1e-10
RULES = {
    "H1": "Support if local absolute defect is reduced on more than half of cases in every band; "
          "oppose if at most half in every band; otherwise heterogeneous.",
    "H2": "Among angle wins, support if increased cancellation contributes more than local "
          "improvement on over half of cases; otherwise oppose. No angle wins means inconclusive.",
    "H3": "Support if the overall mean absolute log-error gain is positive, both extreme bands "
          "have positive mean gain, and the middle band has no positive mean gain; otherwise oppose.",
}


def fingerprint() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def freeze() -> dict:
    public = json.loads((Path(__file__).resolve().parents[1] / "outputs" / "RI-v0.3-flow-protocol.json").read_bytes())
    seen = {seed for phase in ("search", "validation", "final_holdout") for seed in public[phase]["seeds"]}
    splits: dict[str, list[int]] = {"validation": [], "final": []}
    for seeds in splits.values():
        while len(seeds) < REPLICATES:
            seed = secrets.randbits(32)
            if seed not in seen:
                seeds.append(seed)
                seen.add(seed)
    return {"frozen_at": datetime.now(timezone.utc).isoformat(), "implementation_sha256": fingerprint(),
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
        factor = 1 + h * coefficient(start + h / 2) * (1 + h * coefficient(start) / 2)
        terms.append(math.log(abs(factor)) - (math.log(variance(end)) - math.log(variance(start))) / 2)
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


def summarize(rows: list[dict]) -> dict:
    groups = {band: [row for row in rows if row["band"] == band] for band in BANDS}
    band_statistics = {}
    for band, group in groups.items():
        means = [fmean(row["gain"] for row in group if row["replicate"] == replicate)
                 for replicate in range(REPLICATES)]
        band_statistics[band] = {"mean_gain": fmean(means), "seed_group_min_max": [min(means), max(means)],
                                 "local_win_rate": fmean(row["local_gain"] > EPSILON for row in group),
                                 "angle_win_rate": fmean(row["gain"] > EPSILON for row in group)}
    rates = [group["local_win_rate"] for group in band_statistics.values()]
    gains = {band: group["mean_gain"] for band, group in band_statistics.items()}
    wins = [row for row in rows if row["gain"] > EPSILON]
    cancellation_rate = (fmean(row["cancellation_gain"] > row["local_gain"] + EPSILON for row in wins)
                         if wins else None)
    return {"paired_cases": len(rows), "seed_groups": REPLICATES, "bands": band_statistics,
            "cancellation_dominant_rate_in_wins": cancellation_rate,
            "H1": "SUPPORTS" if min(rates) > .5 else "OPPOSES" if max(rates) <= .5 else "HETEROGENEOUS",
            "H2": "INCONCLUSIVE" if cancellation_rate is None else
                  "SUPPORTS" if cancellation_rate > .5 else "OPPOSES",
            "H3": "SUPPORTS" if fmean(gains.values()) > EPSILON and gains["middle"] <= EPSILON
                  and min(gains["small"], gains["large"]) > EPSILON else "OPPOSES",
            "counterexample": min(rows, key=lambda row: row["gain"])}


def run(protocol_path: Path, split: str, out: Path) -> None:
    raw = protocol_path.read_bytes()
    protocol = json.loads(raw)
    expected = (fingerprint(), STEPS, BANDS, DRAWS, EPSILON, RULES)
    keys = ("implementation_sha256", "steps", "bands_log2_sigma", "draws_per_seed_band", "epsilon", "plans")
    if tuple(protocol[key] for key in keys) != expected:
        raise ValueError("execution does not match the preregistered implementation or rules")
    with out.open("x", encoding="utf-8") as stream:
        rows = []
        for replicate, seed in enumerate(protocol["splits"][split]):
            generator = random.Random(seed)
            for band, (lo, hi) in BANDS.items():
                for _ in range(DRAWS):
                    sigma = 2 ** generator.uniform(lo, hi)
                    rows.extend({"replicate": replicate, "band": band, **measure(sigma, steps)} for steps in STEPS)
        json.dump({"protocol_sha256": hashlib.sha256(raw).hexdigest(), "split": split,
                   "summary": summarize(rows), "rows": rows}, stream, indent=2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("protocol", type=Path)
    parser.add_argument("--split", choices=("validation", "final"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if bool(args.split) != bool(args.out):
        parser.error("execution requires both --split and --out")
    if args.split:
        run(args.protocol, args.split, args.out)
    else:
        with args.protocol.open("x", encoding="utf-8") as stream:
            json.dump(freeze(), stream, indent=2)


if __name__ == "__main__":
    main()
