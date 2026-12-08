"""Exploratory scale-by-step audit on a grid separate from the final holdout."""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))

from flow_oracle import integrate  # noqa: E402


def meshes(sigma: float, count: int) -> tuple[list[float], list[float]]:
    uniform = [index / count for index in range(count + 1)]
    angle = [0.0]
    for index in range(1, count):
        tangent = math.tan(math.pi * index / (2 * count))
        angle.append(tangent / (sigma + tangent))
    return uniform, [*angle, 1.0]


def log_defects(sigma: float, mesh: list[float]) -> list[float]:
    def variance(t: float) -> float:
        return (1 - t)**2 + (t * sigma)**2

    def drift(t: float) -> float:
        return (t * sigma**2 - (1 - t)) / variance(t)

    errors = []
    for left, right in zip(mesh[:-1], mesh[1:], strict=True):
        dt = right - left
        effective = 1 + dt * drift(left + dt / 2) * (1 + dt * drift(left) / 2)
        if effective == 0:
            return []
        errors.append(math.log(abs(effective) / math.sqrt(variance(right) / variance(left))))
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows = []
    for steps in (4, 6, 8, 10, 16, 32):
        for i in range(-24, 25):
            sigma = 2 ** (i / 6)
            pair = []
            for mesh in meshes(sigma, steps):
                difference = (integrate(sigma, mesh) - sigma) / sigma
                contributions = log_defects(sigma, mesh)
                if contributions:
                    assert math.isclose(math.exp(math.fsum(contributions)), 1 + difference,
                                        abs_tol=1e-10, rel_tol=1e-9)
                denominator = math.fsum(map(abs, contributions))
                ratio = abs(math.fsum(contributions)) / denominator if denominator else None
                pair.append({"signed_relative_error": difference, "log_defect_remainder_ratio": ratio})
            rows.append({"sigma": sigma, "nfe": 2 * steps, "uniform": pair[0], "angle": pair[1]})
    worse = [row for row in rows if abs(row["angle"]["signed_relative_error"])
             > abs(row["uniform"]["signed_relative_error"]) + 1e-9]
    summary = {"cases": len(rows), "angle_worse": len(worse),
               "representative_counterexample": max(worse, default=None, key=lambda row: (
                   abs(row["angle"]["signed_relative_error"]) - abs(row["uniform"]["signed_relative_error"])))}
    document = {"purpose": "exploratory mechanism grid, does not query final holdout",
                "grid": "sigma = 2**(i/6), i=-24..24; midpoint NFE = 8,12,16,20,32,64",
                "summary": summary, "rows": rows}
    args.out.write_text(json.dumps(document, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
