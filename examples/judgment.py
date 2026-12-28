"""Print a synthetic history for the existing diagnostic design."""
import hashlib
import json
from pathlib import Path


def example() -> dict:
    design = Path(__file__).with_name("design.json")
    common = dict(probe="null_only", task="shift", evaluator="v1", baseline="direct",
                  budget_ms=10, phase="selection", status="completed", parent=None,
                  disposition="unresolved", reason="Inspect the matched prediction", record="synthetic")
    trials = [
        dict(common, id="a", variant="refit", sample="s1", outcome="drift", disposition="discarded",
             reason="Null request changes the reference"),
        dict(common, id="b", variant="frozen", sample="s2", outcome="still", disposition="kept",
             reason="Retained for the paired comparison"),
        dict(common, id="c", variant="sign", sample="s3", outcome="unexpected"),
        dict(common, id="d", variant="frozen", sample="s4", outcome="still", phase="confirmation"),
        dict(common, id="e", variant="refit", sample="s5", outcome=None, status="method_failure",
             disposition="discarded", reason="Method failed under the specified conditions"),
    ]
    return dict(design_sha256=hashlib.sha256(design.read_bytes()).hexdigest(), trials=trials,
                review=dict(simple_alternative="Compare direct addition before fitting a residual",
                            if_supported="A paired probe may separate the update mechanisms",
                            if_undermined="Keep the direct rule and inspect the unexpected outcome",
                            alternative_use="Spend the remaining time checking the direct rule",
                            remaining_ms=10, next_cost_ms=3, changes_decision=True,
                            checkpoint="Inspect the paired probe on fresh inputs",
                            exit_rule="Stop if the direct rule gives the same decision"))


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
