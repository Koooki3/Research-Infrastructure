"""Print a synthetic study plan bound to four caller-supplied files."""
import hashlib
import json
import sys
from pathlib import Path


def example(code: Path, data: Path, evaluator: Path, ei: Path) -> dict:
    plan = dict(
        parent=None, objective="Reduce absolute error", constraint="Same evaluation budget",
        assumptions="Inputs are nonnegative integers", derivation="Clipping below zero cannot increase error",
        observable="Absolute distance to target", hypothesis="Clipping improves every paired seed",
        alternative="Predictions already nonnegative", falsifier="Any improvement below one",
        method="Clip predictions at zero", baseline="Unclipped predictor", closest_work="Projection onto an interval",
        contribution="Replication on the specified split", limits="No population inference",
        risk="Easy cases dominate", mitigation="Check the worst pair", power="Two cases for smoke testing only",
        stop_rule="Stop after confirmation or three attempts", module="predict", hardware="CPU",
        revision="Initial synthetic study", metric=dict(name="absolute error", unit="counts", direction="min"),
        min_effect=1, primary=[1, 2], confirm=[3, 4], budget_ms=3000, max_attempts=3,
    )
    for role, path in dict(code=code, data=data, evaluator=evaluator, ei=ei).items():
        with path.open("rb") as stream:
            plan[role] = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(plan=plan, attempts=[], review=None)


if __name__ == "__main__":
    print(json.dumps(example(*(Path(arg) for arg in sys.argv[1:])), indent=2))
