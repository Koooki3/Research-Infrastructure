"""Check that release tests reject deliberately broken invariants."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTATIONS = {
    "receipt-authentication": ("ri/receipts.py", 'if not hmac.compare_digest(expected, envelope["tag"]):',
                               "if False:", "test_forged_and_tampered_results_cannot_promote"),
    "campaign-budget": ("ri/campaign.py", 'if reserve > row["budget_ms"] - reserved - charged:',
                        "if False:", "test_budget_applies_across_concurrent_distinct_trials"),
    "incumbent-cas": ("ri/campaign.py", 'if not self._matches_incumbent(db, row, proposal):\n            return "STALE_INCUMBENT"',
                      'if False:\n            return "STALE_INCUMBENT"', "test_lease_replay_and_compare_and_swap"),
    "final-authority": ("ri/campaign.py",
                        'if authorization is None or reproduce is not None:\n'
                        '                    raise RIError("final evaluation authorization is missing or already consumed")\n'
                        '                if self._reserved_final_overlap(',
                        'if reproduce is not None:\n'
                        '                    raise RIError("final evaluation authorization is missing or already consumed")\n'
                        '                if authorization is not None and self._reserved_final_overlap(',
                        "test_final_access_cannot_be_restored"),
    "final-overlap": ("ri/campaign.py", "return first[0] == second[0] and not set(first[1]).isdisjoint(second[1])",
                      "return first == second", "test_final_holdout_blocks_partial_seed_reuse"),
    "recovery-generation": ("ri/campaign.py", "if latest != expected_search_generation:", "if False:",
                            "test_stale_recovery_cannot_spend_an_attempt"),
    "terminal-science": ("ri/discovery.py", 'latest["disposition"] in {None, "EXPIRED", "RETRYABLE"}',
                         'latest["disposition"] is None', "test_late_receipt_remains_visible"),
    "hypothesis-binding": ("ri/discovery.py", 'if campaign["hypothesis"] != entry["hypothesis"]:',
                           "if False:", "test_scientific_assessment_requires_preregistered_trial_and_effect"),
}


def check(folder: Path, name: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "unittest", "discover", "-s", "tests", "-p",
                           "test_campaign.py", "-k", name, "-v"], cwd=folder, timeout=30,
                          capture_output=True, encoding="utf-8", check=False)


def main() -> None:
    base = ROOT / "work"
    base.mkdir(exist_ok=True)
    outcomes = {}
    with tempfile.TemporaryDirectory(prefix="ri-mutants-", dir=base) as path:
        for label, (relative, original, changed, test) in MUTATIONS.items():
            folder = Path(path) / label
            shutil.copytree(ROOT / "ri", folder / "ri", ignore=shutil.ignore_patterns("__pycache__"))
            (folder / "tests").mkdir()
            shutil.copyfile(ROOT / "tests" / "test_campaign.py", folder / "tests" / "test_campaign.py")
            control = check(folder, test)
            if control.returncode != 0 or "Ran 1 test" not in control.stderr:
                raise SystemExit(f"negative-control test did not work on the unchanged implementation: {test}\n"
                                 + control.stderr)
            target = folder / relative
            source = target.read_text(encoding="utf-8")
            if source.count(original) != 1:
                raise SystemExit(f"mutation selector has drifted: {label}")
            target.write_text(source.replace(original, changed), encoding="utf-8")
            mutant = check(folder, test)
            if mutant.returncode != 1 or "Ran 1 test" not in mutant.stderr or "AssertionError" not in mutant.stderr:
                raise SystemExit(f"mutant was not rejected by its intended assertion: {label}\n" + mutant.stderr)
            outcomes[label] = "KILLED"
    print(json.dumps(outcomes, sort_keys=True))


if __name__ == "__main__":
    main()
