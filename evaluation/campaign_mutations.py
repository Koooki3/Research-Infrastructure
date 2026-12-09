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
                               "if False:", "test_campaign.py", "test_forged_and_tampered_results_cannot_promote"),
    "campaign-budget": ("ri/campaign.py", 'if reserve > row["budget_ms"] - reserved - charged:',
                        "if False:", "test_campaign.py", "test_budget_applies_across_concurrent_distinct_trials"),
    "incumbent-cas": ("ri/campaign.py", 'if not self._matches_incumbent(db, row, proposal):\n            return "STALE_INCUMBENT"',
                      'if False:\n            return "STALE_INCUMBENT"', "test_campaign.py",
                      "test_lease_replay_and_compare_and_swap"),
    "final-authority": ("ri/campaign.py",
                        'if active_auth is None or reproduce is not None:\n'
                        '                    raise RIError("final evaluation authorization is missing or already consumed")\n'
                        '                ordinal = authorization["ordinal"] if authorization is not None else None\n'
                        '                if self._reserved_final_overlap(',
                        'if reproduce is not None:\n'
                        '                    raise RIError("final evaluation authorization is missing or already consumed")\n'
                        '                ordinal = authorization["ordinal"] if authorization is not None else None\n'
                        '                if active_auth is not None and self._reserved_final_overlap(',
                        "test_campaign.py", "test_final_access_cannot_be_restored"),
    "final-overlap": ("ri/campaign.py",
                      "if first[2] == second[2] and not set(first[1]).isdisjoint(second[1]):\n            return True\n        return first[0] == second[0] and not set(first[1]).isdisjoint(second[1])",
                      "return first[0] == second[0] and first[1] == second[1]",
                      "test_campaign.py", "test_final_holdout_blocks_partial_seed_reuse"),
    "recovery-generation": ("ri/campaign.py", "if latest != expected_search_generation:", "if False:",
                            "test_campaign.py", "test_stale_recovery_cannot_spend_an_attempt"),
    "terminal-science": ("ri/discovery.py", 'latest["disposition"] in {None, "EXPIRED", "RETRYABLE"}',
                         'latest["disposition"] is None', "test_campaign.py", "test_late_receipt_remains_visible"),
    "hypothesis-binding": ("ri/discovery.py", 'if campaign["hypothesis"] != entry["hypothesis"]:',
                           "if False:", "test_campaign.py",
                           "test_scientific_assessment_requires_preregistered_trial_and_effect"),
    "f48-prose-qualification": ("ri/discovery.py",
                                'qualification = "CONTESTED_INTERPRETATION" if unaddressed else "PROSE_UNBOUND"',
                                'qualification = "PROTOCOL_SUPPORTED"',
                                "test_v05_integrity.py",
                                "test_f48_prose_cannot_earn_protocol_supported_and_proposition_binds_exact_scope"),
    "f49-metric-binding": ("ri/discovery.py",
                           'if (validation["metric"] != metric_contract["name"]\n'
                           '                    or validation.get("unit") != metric_contract["unit"]\n'
                           '                    or validation.get("direction") != metric_contract["direction"]\n'
                           '                    or validation.get("aggregation", "min_paired_signed_effect") != metric_contract["aggregation"]):',
                           'if False:',
                           "test_v05_integrity.py",
                           "test_f49_metric_unit_direction_aggregation_mismatch_rejected"),
    "f50-metadata-bypass": ("ri/campaign.py",
                            "if first[2] == second[2] and not set(first[1]).isdisjoint(second[1]):\n            return True",
                            "if False:\n            return True",
                            "test_v05_integrity.py",
                            "test_f50_and_f53_split_identity_metadata_bypass_blocked_and_confirmatory_lifecycle"),
    "f52-review-completeness": ("ri/discovery.py",
                                'if require_complete and missing:\n            raise RIError("review packet omits recorded counterexamples or unaddressed oppositions")',
                                'if False:\n            raise RIError("review packet omits recorded counterexamples or unaddressed oppositions")',
                                "test_v05_integrity.py",
                                "test_f51_f52_f55_counterexample_lifecycle_review_completeness_and_export"),
}


def check(folder: Path, pattern: str, name: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "unittest", "discover", "-s", "tests", "-p",
                           pattern, "-k", name, "-v"], cwd=folder, timeout=30,
                          capture_output=True, encoding="utf-8", check=False)


def main() -> None:
    base = ROOT / "work"
    base.mkdir(exist_ok=True)
    outcomes = {}
    with tempfile.TemporaryDirectory(prefix="ri-mutants-", dir=base) as path:
        for label, (relative, original, changed, pattern, test) in MUTATIONS.items():
            folder = Path(path) / label
            shutil.copytree(ROOT / "ri", folder / "ri", ignore=shutil.ignore_patterns("__pycache__"))
            (folder / "tests").mkdir()
            shutil.copyfile(ROOT / "tests" / pattern, folder / "tests" / pattern)
            control = check(folder, pattern, test)
            if control.returncode != 0 or "Ran 1 test" not in control.stderr:
                raise SystemExit(f"negative-control test did not work on the unchanged implementation: {test}\n"
                                 + control.stderr)
            target = folder / relative
            source = target.read_text(encoding="utf-8")
            if source.count(original) != 1:
                raise SystemExit(f"mutation selector has drifted: {label}")
            target.write_text(source.replace(original, changed), encoding="utf-8")
            mutant = check(folder, pattern, test)
            if mutant.returncode != 1 or "Ran 1 test" not in mutant.stderr or "AssertionError" not in mutant.stderr:
                raise SystemExit(f"mutant was not rejected by its intended assertion: {label}\n" + mutant.stderr)
            outcomes[label] = "KILLED"
    print(json.dumps(outcomes, sort_keys=True))


if __name__ == "__main__":
    main()
