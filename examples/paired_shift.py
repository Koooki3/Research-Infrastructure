"""Exact synthetic construction and counterexample. No training or external inputs."""
import json
from fractions import Fraction
from itertools import product


def compare(r: int, y: int, s: int) -> dict[str, int]:
    delta = (y + s) - y
    # The residual loss (u-r-delta)^2 has its unique minimum here.
    return {"refit": y + s, "sign": r - s, "frozen": r,
            "residual": r + delta, "direct": r + s}


def obstruction(worlds, observe, target):
    """Find a sharp worst-case absolute error and a matching rule on a finite domain."""
    groups = {}
    for world in worlds:
        groups.setdefault(observe(world), []).append(world)
    rule = {}
    radius = Fraction(-1)
    witness = None
    for view, group in groups.items():
        low, high = min(group, key=target), max(group, key=target)
        rule[view] = Fraction(target(high) + target(low), 2)
        error = target(high) - rule[view]
        if error > radius:
            radius, witness = error, (low, high)
    if witness is None:
        raise ValueError("empty domain")
    return radius, witness, rule


def check() -> dict[str, object]:
    cases = 0
    for r, y, s in product(range(-2, 3), repeat=3):
        outputs = compare(r, y, s)
        if outputs["residual"] != outputs["direct"] or outputs["residual"] - r != s:
            raise ValueError("counterexample to paired construction")
        cases += 1
    worlds = list(product(range(2), repeat=2))
    hidden, witness, _ = obstruction(worlds, sum, lambda w: w[1])
    paired, _, _ = obstruction(worlds, lambda w: (sum(w), w[0]), lambda w: w[1])
    return {"hidden_radius": str(hidden), "witness": witness, "paired_radius": str(paired),
            "cases": cases, "null": compare(3, 1, 0), "shift": compare(3, 1, 1)}


if __name__ == "__main__":
    print(json.dumps(check()))
