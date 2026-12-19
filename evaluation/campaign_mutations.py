"""Check that release tests reject deliberately broken invariants."""
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTATIONS = {
    "study-selection": ("ri/study.py", "min(values_)", "max(values_)",
                        "test_study.py", "test_bounded_selection"),
    "study-controls": ("ri/study.py", "min(minima.values())", 'minima["baseline"]',
                       "test_study.py", "test_competing_explanations"),
    "study-budget": ("ri/study.py", "if spent > budget:", "if False:",
                     "test_study.py", "test_failures_and_limits"),
    "study-confirmation": ("ri/study.py", "candidate != best", "False",
                           "test_study.py", "test_confirmation"),
    "study-retention": ("ri/study.py", 'if review["decision"] == "RETAIN" and', "if False and",
                        "test_study.py", "test_receipt_and_retention"),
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
                      "seeds_overlap = not set(first[1]).isdisjoint(second[1])",
                      "seeds_overlap = first[1] == second[1]",
                      "test_campaign.py", "test_final_holdout_blocks_partial_seed_reuse"),
    "recovery-generation": ("ri/campaign.py", "if latest != expected_search_generation:", "if False:",
                            "test_campaign.py", "test_stale_recovery_cannot_spend_an_attempt"),
    "terminal-science": ("ri/discovery.py", 'latest["disposition"] in {None, "EXPIRED", "RETRYABLE"}',
                         'latest["disposition"] is None', "test_campaign.py", "test_late_receipt_remains_visible"),
    "hypothesis-binding": ("ri/discovery.py", 'if campaign["hypothesis"] != entry["hypothesis"]:',
                           "if False:", "test_campaign.py",
                           "test_scientific_assessment_requires_preregistered_trial_and_effect"),
    "f48-prose-qualification": ("ri/discovery.py",
                                'qualification = "CONTESTED_INTERPRETATION" if (unaddressed or opposes) else "PROSE_UNBOUND"',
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
                            "if first[2] == second[2] and not distinct_proven_generators:\n            return True",
                            "if False:\n            return True",
                            "test_v05_integrity.py",
                            "test_f50_and_f53_split_identity_metadata_bypass_blocked_and_confirmatory_lifecycle"),
    "f52-review-completeness": ("ri/discovery.py",
                                'if require_complete and missing:\n            raise RIError("review packet omits recorded counterexamples or unaddressed oppositions")',
                                'if False:\n            raise RIError("review packet omits recorded counterexamples or unaddressed oppositions")',
                                "test_v05_integrity.py",
                                "test_f51_f52_f55_counterexample_lifecycle_review_completeness_and_export"),
    "f60-question-visibility": ("ri/discovery.py",
                                'if not Campaigns._is_question_public(db, question):\n            raise RIError("question is not approved for public export")',
                                'if False:\n            raise RIError("question is not approved for public export")',
                                "test_v051_closure.py",
                                "test_f60_private_and_holdout_canaries_never_leak_into_public_api_mcp_or_export"),
    "f64-generator-overlap": ("ri/campaign.py",
                              'if parsed_generator is not None and row["generator"] == parsed_generator and seed_overlap:\n                    raise RIError("split overlaps an already registered split with the same generator")',
                              'if False:\n                    raise RIError("split overlaps an already registered split with the same generator")',
                              "test_v051_closure.py",
                              "test_f64_renamed_family_same_generator_blocked_and_open_replay_not_blind_sealed"),
    "f66-structured-counterexamples": ("ri/discovery.py",
                                       'if isinstance(raw_ces, list):',
                                       'if True:\n            declared_ce_ids.update(ce["id"] for ce in counterexamples)\n        if False:',
                                       "test_v051_closure.py",
                                       "test_f66_structured_review_dossier_rejects_substring_and_tracks_freshness"),
    "f67-package-tamper-check": ("ri/report.py",
                                 'if actual != expected_sha:\n            raise RIError(f"tampered research package file: {rel}")',
                                 'if False:\n            raise RIError(f"tampered research package file: {rel}")',
                                 "test_v051_closure.py",
                                 "test_f67_atomic_non_overwriting_replayable_package_and_offline_tamper_detection"),
    "f71-atomic-inbox": ("ri/campaign.py",
                         '            now = self.ledger.clock()\n'
                         '            db.execute("INSERT INTO agent_inbox_decisions VALUES (?, \'ACCEPTED\', ?, ?, ?)",',
                         '            db.commit()\n'
                         '            now = self.ledger.clock()\n'
                         '            db.execute("INSERT INTO agent_inbox_decisions VALUES (?, \'ACCEPTED\', ?, ?, ?)",',
                         "test_v052_closure.py",
                         "test_f71_transactional_inbox_accept_reject_race_crash_and_terminal_dedup"),
    "f72-unified-question-visibility": ("ri/campaign.py",
                                        'if (qrow is None or not self._is_question_public(db, str(qrow["question"]))\n'
                                        '                or self._data_purpose(db, campaign["id"]) == DataPurpose.FINAL_HOLDOUT',
                                        'if (self._data_purpose(db, campaign["id"]) == DataPurpose.FINAL_HOLDOUT',
                                        "test_v052_closure.py",
                                        "test_f72_unified_question_visibility_authority_revocation_and_public_notes"),
    "f73-atomic-claim-revision": ("ri/discovery.py",
                                  'CREATE UNIQUE INDEX IF NOT EXISTS discovery_claim_revision_once',
                                  'CREATE INDEX IF NOT EXISTS discovery_claim_revision_once',
                                  "test_v052_closure.py",
                                  "test_f73_concurrent_revise_claim_prevents_fork_and_detects_legacy_fork"),
    "f74-scoped-opposition-matching": ("ri/discovery.py",
                                       'if opp_name != metric_contract.get("name"):\n'
                                       '                        related.append({"id": rec["id"], "reason": "DIFFERENT_METRIC", "metric": opp_name})\n'
                                       '                        continue',
                                       'if False:\n'
                                       '                        related.append({"id": rec["id"], "reason": "DIFFERENT_METRIC", "metric": opp_name})\n'
                                       '                        continue',
                                       "test_v052_closure.py",
                                       "test_f74_scoped_opposition_matching_and_three_axis_claim_status"),
    "f75-trusted-manifest-pin": ("ri/report.py",
                                 'if expected_manifest_sha256 is not None and manifest_sha != expected_manifest_sha256:\n'
                                 '        raise RIError("research package manifest digest does not match expected trusted digest")',
                                 'if False:\n'
                                 '        raise RIError("research package manifest digest does not match expected trusted digest")',
                                 "test_v052_closure.py",
                                 "test_f75_package_tiers_symlink_rejection_and_db_free_score_replay"),
    "f81-question-authority-on-create": ("ri/campaign.py",
                                         'self._verify_question_authority(db, str(qrow["question"]), authority)',
                                         'pass',
                                         "test_v053_closure.py",
                                         "test_f81_single_question_authority_blocks_second_key_campaign_hijack"),
    "f82-unbound-prose-no-escalate": ("ri/discovery.py",
                                      'evidence_status = "UNBOUND_PROSE_OBSERVED"',
                                      'evidence_status = "PROTOCOL_SUPPORTED"',
                                      "test_v053_closure.py",
                                      "test_f82_unbound_prose_never_escalates_and_metric_contract_unit_distinguished"),
    "f83-empty-replay-guard": ("ri/report.py",
                               'if replayed_obs == 0:\n'
                               '        return {\n'
                               '            **verified,\n'
                               '            "replay_available": False,\n'
                               '            "capability": "CHECKSUM_VERIFIED_PACKAGE_NO_OBSERVATIONS",',
                               'if False:\n'
                               '        return {\n'
                               '            **verified,\n'
                               '            "replay_available": False,\n'
                               '            "capability": "CHECKSUM_VERIFIED_PACKAGE_NO_OBSERVATIONS",',
                               "test_v053_closure.py",
                               "test_f83_replay_rejects_empty_package_mismatched_binding_and_decision_drift"),
    "f84-nested-private-ref-filter": ("ri/discovery.py",
                                      'for field in ("evidence", "supports", "opposes", "unaddressed_oppositions",',
                                      'for field in ("evidence", "supports", "opposes",',
                                      "test_v053_closure.py",
                                      "test_f84_public_projection_excludes_claim_embedding_private_unaddressed_opposition"),
    "f86-prose-never-uncontested": ("ri/discovery.py",
                                    '# Free-text claim prose is never mechanically reviewed as scientifically uncontested (F86).\n'
                                    '                "scientifically_uncontested": False,',
                                    '# Free-text claim prose is never mechanically reviewed as scientifically uncontested (F86).\n'
                                    '                "scientifically_uncontested": proposition_evidence_uncontested,',
                                    "test_v054_f86_f87.py",
                                    "test_f86_bound_proposition_does_not_certify_free_prose"),
    "f87-replay-bundle-completeness": ("ri/report.py",
                                       'if set(bundle_claims) != set(derived_claims):\n'
                                       '        raise RIError("manifest bundle claim set disagrees with records.json")',
                                       'if False:\n'
                                       '        raise RIError("manifest bundle claim set disagrees with records.json")',
                                       "test_v054_f86_f87.py",
                                       "test_f87_replay_bidirectional_completeness_redaction_and_coverage"),
    "f88-replay-canonical-fields-and-dups": ("ri/report.py",
                                             'if canonical(claim_raw) != canonical(by_id[cid]):\n'
                                             '            raise RIError(f"manifest bundle claim fields disagree with records.json: {cid}")',
                                             'if False:\n'
                                             '            raise RIError(f"manifest bundle claim fields disagree with records.json: {cid}")',
                                             "test_v054_f86_f87.py",
                                             "test_f88_replay_canonical_fields_duplicate_props_and_narrative_bounds"),
    "i1-strict-bool-narrative": ("ri/report.py",
                                 'if type(nr) is not bool or nr is not False:\n'
                                 '                raise RIError(f"manifest bundle claim falsely marks unreviewed prose as reviewed: {cid}")',
                                 'if nr is True:\n'
                                 '                raise RIError(f"manifest bundle claim falsely marks unreviewed prose as reviewed: {cid}")',
                                 "test_invariants_and_perf.py",
                                 "test_i1_strict_bool_narrative_fields_reject_truthy_int_and_str"),
    "i2-bundle-counterexamples-integrity": ("ri/report.py",
                                            'if sorted(canonical(item) for item in b_items) != sorted(canonical(r) for r in expected_items):\n'
                                            '            raise RIError(f"manifest bundle {bkey} disagrees with records.json")',
                                            'if False:\n'
                                            '            raise RIError(f"manifest bundle {bkey} disagrees with records.json")',
                                            "test_invariants_and_perf.py",
                                            "test_i2_bundle_counterexamples_identities_literature_and_metadata_verified"),
    "i7-semantic-bridge-cap": ("ri/contracts.py",
                               'if not self.semantic_bridge_complete and self.validity in (\n'
                               '            ValidityTier.M3_COMPLETE_PROOF,\n'
                               '            ValidityTier.M4_KERNEL_VERIFIED,\n'
                               '        ):\n'
                               '            raise RIError("incomplete semantic bridge caps validity at M2_EXACT_CERTIFIED")',
                               'if False:\n'
                               '            raise RIError("incomplete semantic bridge caps validity at M2_EXACT_CERTIFIED")',
                               "test_v055_attestation_and_axes.py",
                               "test_i7_semantic_bridge_cap_and_anti_conflation"),
    "i8-utf16-bom-guard": ("ri/contracts.py",
                           'if raw.startswith((b"\\xff\\xfe\\x00\\x00", b"\\x00\\x00\\xfe\\xff", b"\\xff\\xfe", b"\\xfe\\xff")):\n'
                           '        raise RIError(f"{label} contains UTF-16/UTF-32 BOM; strict UTF-8 required")',
                           'if False:\n'
                           '        raise RIError(f"{label} contains UTF-16/UTF-32 BOM; strict UTF-8 required")',
                           "test_v055_attestation_and_axes.py",
                           "test_i8_utf16_bom_and_nul_rejected_on_package_verify"),
    "i9-no-obs-replay-bundle-gate": ("ri/report.py",
                                     'if bkey == "attestations":\n'
                                     '            for att_item in b_items:\n'
                                     '                VerificationAttestation.parse({k: v for k, v in att_item.items() if k not in {"id", "kind"}})',
                                     'if False:\n'
                                     '            for att_item in b_items:\n'
                                     '                VerificationAttestation.parse({k: v for k, v in att_item.items() if k not in {"id", "kind"}})',
                                     "test_v055_attestation_and_axes.py",
                                     "test_i9_zero_observation_theory_package_replay_verifies_attestations_and_bundle"),
}


def check(folder: Path, pattern: str, name: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "unittest", "discover", "-s", "tests", "-p",
                           pattern, "-k", name, "-v"], cwd=folder, timeout=30,
                          capture_output=True, encoding="utf-8", check=False)


def _run_one(base_dir: Path, label: str, spec: tuple[str, str, str, str, str]) -> tuple[str, str]:
    relative, original, changed, pattern, test = spec
    folder = base_dir / label
    shutil.copytree(ROOT / "ri", folder / "ri", ignore=shutil.ignore_patterns("__pycache__"))
    (folder / "tests").mkdir()
    shutil.copyfile(ROOT / "tests" / pattern, folder / "tests" / pattern)
    if pattern == "test_study.py":
        (folder / "examples").mkdir()
        shutil.copyfile(ROOT / "examples/study.py", folder / "examples/study.py")
    control = check(folder, pattern, test)
    if control.returncode != 0 or "Ran 1 test" not in control.stderr:
        raise RuntimeError(f"negative-control test did not work on the unchanged implementation: {test}\n"
                           + control.stderr)
    target = folder / relative
    source = target.read_text(encoding="utf-8")
    if source.count(original) != 1:
        raise RuntimeError(f"mutation selector has drifted: {label}")
    target.write_text(source.replace(original, changed), encoding="utf-8")
    mutant = check(folder, pattern, test)
    if mutant.returncode != 1 or "Ran 1 test" not in mutant.stderr or "AssertionError" not in mutant.stderr:
        raise RuntimeError(f"mutant was not rejected by its intended assertion: {label}\n" + mutant.stderr)
    return label, "KILLED"


def main() -> None:
    base = ROOT / "work"
    base.mkdir(exist_ok=True)
    outcomes: dict[str, str] = {}
    workers = min(4, os.cpu_count() or 1)
    with tempfile.TemporaryDirectory(prefix="ri-mutants-", dir=base) as path:
        base_dir = Path(path)
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_run_one, base_dir, label, spec) for label, spec in MUTATIONS.items()]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    label, status = fut.result()
                except RuntimeError as exc:
                    raise SystemExit(str(exc)) from None
                outcomes[label] = status
    print(json.dumps(outcomes, sort_keys=True))


if __name__ == "__main__":
    main()
