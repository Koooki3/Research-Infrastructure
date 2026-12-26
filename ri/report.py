"""Export, verify, and replay atomic, audience-checked research packages from an RI ledger."""
from __future__ import annotations

import os
import secrets
import shutil
import statistics
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import __version__
from .campaign import Campaigns
from .contracts import (Decision, Protocol, RIError, VerificationAttestation, canonical,
                        decode_utf8_strict, digest, from_json, identity)
from .discovery import Discovery, _scientific_verdict
from .execution_contract import environment
from .ledger import Ledger
from .receipts import verified_decision

PACKAGE_MODES = ("SUMMARY_ONLY", "CHECKSUM_VERIFIED_PACKAGE")
_DEPRECATED_MODE_ALIASES = {"REPLAYABLE_PACKAGE": "CHECKSUM_VERIFIED_PACKAGE"}
INTEGRITY_SCOPE = "INTERNAL_MANIFEST_CHECKSUM_ONLY_NOT_HMAC_ROOT"
PUBLISH_SEMANTICS = "SAME_FILESYSTEM_ATOMIC_RENAME_NOT_FSYNC_CRASH_DURABLE"


def _git_revision(root: Path | None) -> str | None:
    if root is None:
        return None
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                             text=True, check=True, timeout=5)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _package_files(root: Path) -> set[str]:
    if root.is_symlink() or getattr(root.lstat(), "st_reparse_tag", False):
        raise RIError("research package root must not be a symlink")
    files = set()
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for item in entries:
                if item.is_symlink() or (os.name == "nt" and getattr(item.stat(follow_symlinks=False), "st_reparse_tag", False)):
                    raise RIError(f"research package must not contain symlinks: {item.name}")
                path = Path(item.path)
                if item.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif item.is_file(follow_symlinks=False):
                    files.add(path.relative_to(root).as_posix())
                else:
                    raise RIError("expected regular package files")
    return files


def export_research_package(
    ledger: Ledger,
    question: str,
    destination: Path,
    *,
    audience: str = "operator",
    public_only: bool = False,
    package_mode: str = "CHECKSUM_VERIFIED_PACKAGE",
    replay_command: str | None = None,
    formulas: tuple[str, ...] = (),
    repo_root: Path | None = None,
    approve_public_metadata: bool = False,
) -> dict[str, Any]:
    """Atomically publish an immutable, checksum-verified research package from one read transaction."""
    if audience not in {"operator", "public"}:
        raise RIError("audience must be operator or public")
    canonical_mode = _DEPRECATED_MODE_ALIASES.get(package_mode, package_mode)
    if canonical_mode not in PACKAGE_MODES:
        raise RIError("package_mode must be SUMMARY_ONLY or CHECKSUM_VERIFIED_PACKAGE")
    destination = destination.resolve()
    if destination.exists():
        raise RIError("export destination already exists; specify a fresh path or revision directory")

    discovery = Discovery(ledger)
    exported_assets: dict[str, bytes] = {}
    omitted_assets: list[dict[str, str]] = []
    frozen_executions: list[dict[str, Any]] = []
    frozen_protocols: dict[str, dict[str, Any]] = {}

    with ledger.transaction(write=False) as db:
        qrow = db.execute("SELECT statement FROM questions WHERE id=?", (question,)).fetchone()
        if qrow is None:
            raise RIError("unknown research question")
        if audience == "public":
            proj = discovery._public_projection_in_tx(db, question, public_only=public_only)
            records = proj.pop("records")
            bundle = proj
        else:
            records = discovery._records_in_tx(db, question)
            states = discovery._claim_states_from_records(records)
            prop_states = discovery._proposition_states_from_records(records)
            claims_by_id = {r["id"]: r for r in records if r["kind"] == "claim"}
            active, contested, superseded = [], [], []
            for cid, st in states.items():
                item = {**claims_by_id[cid], "lifecycle": st}
                if st["status"] == "ACTIVE":
                    active.append(item)
                elif st["status"] == "CONTESTED":
                    contested.append(item)
                else:
                    superseded.append(item)
            propositions = [{**r, "current_state": prop_states[r["id"]]}
                            for r in records if r["kind"] == "proposition"]
            bundle = {
                "question": question, "audience": "operator",
                "redacted_private_records": 0,
                "propositions": propositions,
                "active_claims": active, "contested_claims": contested, "superseded_claims": superseded,
                "counterexamples": [r for r in records if r["kind"] == "counterexample"],
                "formal_identities": [r for r in records if r["kind"] == "formal_identity"],
                "attestations": [r for r in records if r["kind"] == "verification_attestation"],
                "literature": [r for r in records if r["kind"] == "literature"],
                "plans": discovery._plan_states_in_tx(db, records),
            }
        question_text = str(qrow["statement"])

        if canonical_mode == "CHECKSUM_VERIFIED_PACKAGE":
            asset_ids: set[str] = set()
            run_ids: set[str] = set()
            campaign_ids: set[str] = set()
            for rec in records:
                if rec["kind"] == "trial_binding":
                    inputs = rec.get("inputs") or {}
                    for field in ("evaluator", "dataset", "baseline", "candidate"):
                        if isinstance(inputs.get(field), str):
                            asset_ids.add(inputs[field])
                    if isinstance(rec.get("campaign"), str):
                        campaign_ids.add(rec["campaign"])
                elif rec["kind"] == "observation" and rec.get("qualification") == "RECEIPT_VERIFIED":
                    if isinstance(rec.get("locator"), str):
                        asset_ids.add(rec["locator"])
                    if isinstance(rec.get("run"), str):
                        run_ids.add(rec["run"])
            for camp_id in sorted(campaign_ids):
                crow = db.execute(
                    "SELECT protocol_id, protocol, evaluator, dataset, execution_contract FROM campaigns WHERE id=?",
                    (camp_id,),
                ).fetchone()
                if crow is not None:
                    frozen_protocols[str(crow["protocol_id"])] = {
                        "protocol": from_json(crow["protocol"]),
                        "evaluator": str(crow["evaluator"]),
                        "dataset": str(crow["dataset"]),
                        "contract": str(crow["execution_contract"]),
                    }
            for run_id in sorted(run_ids):
                rrow = db.execute("SELECT id, trial, generation, mode, execution FROM campaign_runs WHERE id=?",
                                  (run_id,)).fetchone()
                if rrow is not None:
                    frozen_executions.append({
                        "run": rrow["id"], "trial": rrow["trial"],
                        "generation": rrow["generation"], "mode": rrow["mode"],
                        "execution": from_json(rrow["execution"]),
                    })
            for asset_id in sorted(asset_ids):
                rank = Campaigns._artifact_rank(db, asset_id)
                if audience == "public" and rank is not None and rank > 0:
                    omitted_assets.append({"asset": asset_id, "reason": "NON_PUBLIC_OR_HOLDOUT"})
                    continue
                exported_assets[asset_id] = ledger._read(db, asset_id)

    include_extra_meta = (audience == "operator") or approve_public_metadata
    effective_replay = replay_command if include_extra_meta else None
    effective_formulas = list(formulas) if include_extra_meta else []
    effective_code_rev = _git_revision(repo_root) if include_extra_meta else None
    export_env = environment() if audience == "operator" else {"export_policy": "MINIMIZED_PUBLIC"}

    lines = [
        f"# Research Package: {question_text}",
        "",
        f"- **Question ID**: `{question}`",
        f"- **RI Version**: `{__version__}`",
        f"- **Package Mode**: `{canonical_mode}`",
        f"- **Integrity Scope**: `{INTEGRITY_SCOPE}`",
        f"- **Publish Semantics**: `{PUBLISH_SEMANTICS}`",
        f"- **Audience**: `{audience}` (redacted private records: `{bundle['redacted_private_records']}`)",
        f"- **Code Revision**: `{effective_code_rev or 'UNRECORDED'}`",
        f"- **Replay Entrypoint**: `{effective_replay or 'NONE_SPECIFIED'}`",
        "",
        "## 1. Mechanically Verified Empirical Propositions",
        "",
    ]
    if bundle["propositions"]:
        lines.append("| Proposition | Metric | Unit | Aggregation | Threshold | Created | Evidence Status | Related Opps | Holdout Attestation |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for prop in bundle["propositions"]:
            cur = prop.get("current_state", {})
            rel_count = len(cur.get("related_hypothesis_oppositions", []))
            lines.append(
                f"| `{prop['id'][:12]}` | `{prop['metric']}` | `{prop['unit']}` | `{prop['aggregation']}` | "
                f"`{prop['threshold']}` | `{prop['qualification']}` | "
                f"`{cur.get('current_evidence_status', cur.get('current_status', prop['qualification']))}` | "
                f"`{rel_count}` | `{prop.get('holdout_attestation', 'NONE')}` |"
            )
    else:
        lines.append("_No verified empirical propositions recorded._")
    lines.extend(["", "## 2. Active & Contested Scientific Claims (3-Axis Status: Lifecycle / Evidence / Created)", ""])
    if bundle["active_claims"]:
        for claim in bundle["active_claims"]:
            lc = claim["lifecycle"]
            lines.append(
                f"- **[lifecycle=ACTIVE | evidence={lc.get('current_evidence_status', 'UNKNOWN')} | "
                f"created={claim['qualification']}]** `{claim['id'][:12]}`: {claim['statement']} "
                f"(Scope: {claim['scope']}; Proposition evidence uncontested: "
                f"`{lc.get('proposition_evidence_uncontested', False)}`; "
                f"Narrative: `{claim['narrative_qualification']}` [prose unreviewed])"
            )
    else:
        lines.append("_No active claims._")
    if bundle["contested_claims"]:
        lines.append("")
        lines.append("### Contested Claims (Unresolved Counterexamples or Unaddressed Direct Oppositions)")
        for claim in bundle["contested_claims"]:
            lc = claim["lifecycle"]
            lines.append(
                f"- **[lifecycle=CONTESTED | evidence={lc.get('current_evidence_status', 'CONTESTED')} | "
                f"created={claim['qualification']}]** `{claim['id'][:12]}`: {claim['statement']} "
                f"(Unresolved counterexamples: `{len(lc['unresolved_counterexamples'])}`, "
                f"Unaddressed oppositions: `{len(lc['unaddressed_oppositions'])}`, "
                f"Redacted contestation: `{lc.get('has_redacted_contestation', False)}`)"
            )
    if bundle["superseded_claims"]:
        lines.extend(["", "## 3. Superseded Claims (Historical Only, Not Active Conclusions)", ""])
        for claim in bundle["superseded_claims"]:
            sup = claim["lifecycle"].get("superseded_by")
            sup_label = sup[:12] if isinstance(sup, str) else "REDACTED"
            fork_flag = " [HISTORICAL_FORK]" if claim["lifecycle"].get("has_historical_fork") else ""
            lines.append(
                f"- **[SUPERSEDED by `{sup_label}`{fork_flag}]** `{claim['id'][:12]}`: {claim['statement']}"
            )
    lines.extend(["", "## 4. Counterexamples", ""])
    if bundle["counterexamples"]:
        for ce in bundle["counterexamples"]:
            lines.append(f"- `{ce['id'][:12]}` against `{ce['claim'][:12]}`: `{ce['scope']}` "
                         f"(assessment `{ce['assessment'][:12]}`)")
    else:
        lines.append("_No counterexamples recorded._")
    lines.extend(["", "## 5. Formal Identities & Formulas", ""])
    for formula in effective_formulas:
        lines.append(f"- Formula: `{formula}`")
    for fid in bundle["formal_identities"]:
        lines.append(f"- Formal Identity `{fid['id'][:12]}` (`{fid['checker']}`, `{fid['qualification']}`): "
                     f"variables `{fid['variables']}`, certificate `{fid['certificate_sha256'][:12]}`")
    for att in bundle.get("attestations", []):
        lines.append(
            f"- Attestation `{att['id'][:12]}` (`{att['subject']}`): "
            f"E=`{att['engineering']}`, M=`{att['validity']}`, N=`{att['novelty']}`, "
            f"verifier=`{att['verifier_kind']}` {att['independent_verifiers']}, "
            f"semantic_bridge_complete=`{att['semantic_bridge_complete']}`"
        )
    if not effective_formulas and not bundle["formal_identities"] and not bundle.get("attestations"):
        lines.append("_None recorded._")
    lines.extend(["", "## 6. Literature Citations", ""])
    if bundle["literature"]:
        for lit in bundle["literature"]:
            lines.append(f"- {lit['citation']} ({lit['source']}): {lit['finding']} — Applicability: {lit['applicability']}")
    else:
        lines.append("_None recorded._")
    lines.extend(["", "## 7. Open Questions", ""])
    open_qs = sorted({q for c in (*bundle["active_claims"], *bundle["contested_claims"])
                      for q in c.get("open_questions", [])})
    if open_qs:
        for item in open_qs:
            lines.append(f"- {item}")
    else:
        lines.append("_None recorded._")
    report_bytes = ("\n".join(lines) + "\n").encode("utf-8")

    # Build atomically in a sibling staging directory and publish via os.rename (never overwrite!)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = destination.parent / f".ri-export-{secrets.token_hex(8)}"
    staging.mkdir()
    try:
        files: dict[str, str] = {}
        (staging / "report.md").write_bytes(report_bytes)
        files["report.md"] = digest(report_bytes)
        if canonical_mode == "CHECKSUM_VERIFIED_PACKAGE":
            records_bytes = canonical(records).encode()
            (staging / "records.json").write_bytes(records_bytes)
            files["records.json"] = digest(records_bytes)
            if exported_assets:
                assets_dir = staging / "assets"
                assets_dir.mkdir()
                for asset_id, raw in sorted(exported_assets.items()):
                    (assets_dir / asset_id).write_bytes(raw)
                    files[f"assets/{asset_id}"] = digest(raw)
        bundle_sha = digest(canonical(bundle).encode())
        replay_available = (canonical_mode == "CHECKSUM_VERIFIED_PACKAGE" and not omitted_assets)
        manifest: dict[str, Any] = {
            "schema": 2,
            "ri_version": __version__,
            "package_mode": canonical_mode,
            "capability": canonical_mode,
            "integrity_scope": INTEGRITY_SCOPE,
            "publish_semantics": PUBLISH_SEMANTICS,
            "replay_available": replay_available,
            "audience": audience,
            "question_id": question,
            "question": question_text,
            "code_revision": effective_code_rev,
            "export_environment": export_env,
            "frozen_executions": frozen_executions,
            "frozen_protocols": frozen_protocols,
            "replay_command": effective_replay,
            "formulas": effective_formulas,
            "redacted_private_records": bundle["redacted_private_records"],
            "omitted_assets": omitted_assets,
            "bundle_sha256": bundle_sha,
            "files": files,
            "counts": {
                "propositions": len(bundle["propositions"]),
                "active_claims": len(bundle["active_claims"]),
                "contested_claims": len(bundle["contested_claims"]),
                "superseded_claims": len(bundle["superseded_claims"]),
                "counterexamples": len(bundle["counterexamples"]),
                "formal_identities": len(bundle["formal_identities"]),
                "attestations": len(bundle.get("attestations", [])),
                "literature": len(bundle["literature"]),
                "plans": len(bundle["plans"]),
            },
            "bundle": bundle,
        }
        manifest_bytes = canonical(manifest).encode()
        (staging / "manifest.json").write_bytes(manifest_bytes)
        try:
            os.rename(staging, destination)
        except OSError as error:
            raise RIError("export destination already exists or cannot be published atomically") from error
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return {
        "destination": str(destination),
        "package_mode": canonical_mode,
        "capability": canonical_mode,
        "integrity_scope": INTEGRITY_SCOPE,
        "publish_semantics": PUBLISH_SEMANTICS,
        "replay_available": replay_available,
        "manifest_sha256": digest(manifest_bytes),
        "report_sha256": digest(report_bytes),
        "counts": manifest["counts"],
        "audience": audience,
        "redacted_private_records": bundle["redacted_private_records"],
        "exported_assets": len(exported_assets),
        "omitted_assets": len(omitted_assets),
        "bundle_sha256": bundle_sha,
    }


def _verify_package_and_manifest(
    package_dir: Path, *, expected_manifest_sha256: str | None = None
) -> tuple[dict[str, Any], dict[str, Any], bytes]:
    root = package_dir.resolve(strict=True)
    if not root.is_dir():
        raise RIError("research package path must be a directory")
    actual_rel = _package_files(package_dir)
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise RIError("research package is missing manifest.json")
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha = digest(manifest_bytes)
    if expected_manifest_sha256 is not None and manifest_sha != expected_manifest_sha256:
        raise RIError("research package manifest digest does not match expected trusted digest")
    manifest = from_json(decode_utf8_strict(manifest_bytes, label="manifest.json"))
    if not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or manifest["schema"] != 2:
        raise RIError("unsupported research package manifest schema")
    raw_mode = str(manifest.get("package_mode", ""))
    canonical_mode = _DEPRECATED_MODE_ALIASES.get(raw_mode, raw_mode)
    if canonical_mode not in PACKAGE_MODES:
        raise RIError("unsupported research package mode")
    files = manifest.get("files")
    if not isinstance(files, dict) or "report.md" not in files:
        raise RIError("research package manifest is missing file checksums")
    if canonical_mode == "CHECKSUM_VERIFIED_PACKAGE" and "records.json" not in files:
        raise RIError("checksum-verified research package is missing records.json")
    if not isinstance(manifest.get("bundle"), dict) or identity(manifest["bundle"]) != manifest.get("bundle_sha256"):
        raise RIError("research package bundle digest mismatch")
    if actual_rel != {"manifest.json", *files}:
        raise RIError("unexpected or untracked files in research package")
    record_bytes = b""
    for rel, expected_sha in files.items():
        if not isinstance(rel, str) or ".." in Path(rel).parts or Path(rel).is_absolute():
            raise RIError("invalid relative file path in research package manifest")
        target = root / rel
        if target.is_symlink() or not target.is_file():
            raise RIError(f"missing or invalid research package file: {rel}")
        resolved_target = target.resolve(strict=True)
        try:
            resolved_target.relative_to(root)
        except ValueError as error:
            raise RIError(f"path escapes research package root: {rel}") from error
        raw = resolved_target.read_bytes()
        actual = digest(raw)
        if actual != expected_sha:
            raise RIError(f"tampered research package file: {rel}")
        if rel.startswith("assets/") and actual != Path(rel).name:
            raise RIError(f"asset digest does not match content address: {rel}")
        if rel == "records.json":
            record_bytes = raw
    verified = {
        "verified": True,
        "package_mode": canonical_mode,
        "capability": canonical_mode,
        "integrity_scope": INTEGRITY_SCOPE,
        "trusted_manifest_pinned": expected_manifest_sha256 is not None,
        "audience": manifest["audience"],
        "files_checked": len(files),
        "manifest_sha256": manifest_sha,
        "bundle_sha256": manifest["bundle_sha256"],
    }
    return verified, manifest, record_bytes


def verify_research_package(package_dir: Path, *, expected_manifest_sha256: str | None = None) -> dict[str, Any]:
    """Independently verify package file checksums and structure without touching the original ledger DB.

    Without an external operator-held expected_manifest_sha256, this checks internal consistency
    only (INTERNAL_MANIFEST_CHECKSUM_ONLY_NOT_HMAC_ROOT), not HMAC root authenticity.
    """
    verified, _, _ = _verify_package_and_manifest(
        package_dir, expected_manifest_sha256=expected_manifest_sha256,
    )
    return verified


def replay_research_package(package_dir: Path, *, expected_manifest_sha256: str | None = None) -> dict[str, Any]:
    """Independently verify frozen inputs, raw receipt scores, signed effects, and verdicts without the DB (F75).

    Does not execute untrusted evaluator code and does not require the operator HMAC key; reports
    SCORE_REPLAY_VERIFIED only when every exported observation and bound assessment passes full
    raw-stream recomputation with zero omitted assets.
    """
    verified, manifest, record_bytes = _verify_package_and_manifest(
        package_dir, expected_manifest_sha256=expected_manifest_sha256,
    )
    omitted = manifest.get("omitted_assets", [])
    if not isinstance(omitted, list):
        raise RIError("invalid omitted assets")
    if verified["package_mode"] != "CHECKSUM_VERIFIED_PACKAGE":
        return {
            **verified,
            "replay_available": False,
            "capability": "SUMMARY_ONLY",
            "reason": "SUMMARY_ONLY package does not include records or frozen execution receipts",
        }
    if omitted:
        return {
            **verified,
            "replay_available": False,
            "capability": "CHECKSUM_VERIFIED_PACKAGE",
            "reason": "sensitive or non-public assets were omitted; full score replay unavailable",
            "omitted_assets": omitted,
        }
    question_id = str(manifest["question_id"])
    records = from_json(decode_utf8_strict(record_bytes, label="records.json"))
    if not isinstance(records, list):
        raise RIError("records.json must be a list of discovery records")
    for rec in records:
        if not isinstance(rec, dict) or not isinstance(rec.get("id"), str) or not isinstance(rec.get("kind"), str):
            raise RIError("malformed record in records.json")
        payload = {k: v for k, v in rec.items() if k not in {"id", "kind"}}
        if identity(["discovery-v1", question_id, rec["kind"], payload]) != rec["id"]:
            raise RIError(f"discovery record identity mismatch in records.json: {rec['id']}")
    by_id, oppositions = Discovery._index_verified_oppositions(records)
    if len(by_id) != len(records):
        raise RIError("duplicate discovery record")

    frozen_protocols = manifest.get("frozen_protocols", {})
    if not isinstance(frozen_protocols, dict):
        raise RIError("invalid frozen protocols")
    parsed_protocols: dict[str, tuple[Protocol, dict[str, Any]]] = {}
    for pid, pdoc in frozen_protocols.items():
        if not isinstance(pdoc, dict) or not {"protocol", "evaluator", "dataset", "contract"}.issubset(pdoc):
            raise RIError(f"malformed frozen protocol entry: {pid}")
        spec = Protocol.parse(pdoc["protocol"])
        expected_pid = identity(["local-campaign-protocol-v1", canonical(asdict(spec)),
                                 pdoc["evaluator"], pdoc["dataset"], pdoc["contract"]])
        if expected_pid != pid:
            raise RIError(f"frozen protocol digest mismatch: {pid}")
        parsed_protocols[pid] = (spec, pdoc)

    files = manifest["files"]
    replayed_obs = 0
    for rec in records:
        if rec["kind"] != "observation" or rec.get("qualification") != "RECEIPT_VERIFIED":
            continue
        locator = rec.get("locator")
        if not isinstance(locator, str) or files.get(f"assets/{locator}") != locator:
            raise RIError("missing execution receipt asset required for score replay")
        raw = (package_dir / "assets" / locator).read_bytes()
        if digest(raw) != locator:
            raise RIError("receipt changed during replay")
        envelope = from_json(raw)
        if (not isinstance(envelope, dict) or set(envelope) != {"payload", "tag", "version"}
                or type(envelope["version"]) is not int or envelope["version"] != 1
                or not isinstance(envelope["payload"], str)):
            raise RIError("invalid execution receipt envelope in research package")
        receipt = from_json(envelope["payload"])
        if receipt["trial"] != rec["trial"] or receipt["run"] != rec["run"]:
            raise RIError("receipt trial/run disagrees with recorded observation")
        if receipt["inputs"] != rec.get("inputs"):
            raise RIError("receipt input hashes disagree with recorded observation")
        for field in ("evaluator", "dataset", "baseline", "candidate"):
            asset_sha = receipt["inputs"][field]
            if not isinstance(asset_sha, str) or files.get(f"assets/{asset_sha}") != asset_sha:
                raise RIError(f"missing frozen input asset {field}: {asset_sha}")
        proto_id = receipt["inputs"]["protocol"]
        if proto_id not in parsed_protocols:
            raise RIError(f"missing frozen protocol for score replay: {proto_id}")
        spec, pdoc = parsed_protocols[proto_id]
        if pdoc["evaluator"] != receipt["inputs"]["evaluator"] or pdoc["dataset"] != receipt["inputs"]["dataset"]:
            raise RIError("frozen protocol inputs disagree with receipt inputs")
        obs_payload = receipt["observation"]
        recomputed_decision = verified_decision(spec, obs_payload)
        disp = rec.get("disposition")
        if disp in {"PROMOTED", "EVALUATED_ONLY"} and recomputed_decision != Decision.PROMOTE:
            raise RIError("recomputed receipt decision disagrees with PROMOTED/EVALUATED_ONLY disposition")
        if disp == "INVALID" and recomputed_decision != Decision.INVALID:
            raise RIError("recomputed receipt decision disagrees with INVALID disposition")
        if disp == "RECORDED" and recomputed_decision not in {Decision.REJECT, Decision.INCONCLUSIVE, Decision.FALSIFIED}:
            raise RIError("recomputed receipt decision disagrees with RECORDED disposition")
        direction = 1 if spec.direction == "max" else -1
        effects = ([direction * (after - before) for _, before, after in obs_payload["scores"]]
                   if obs_payload["outcome"] == "ok" else [])
        expected_summary = (
            {"n": len(effects), "min": min(effects), "mean": statistics.fmean(effects),
             "median": statistics.median(effects), "max": max(effects),
             "gap_to_promotion": max(0, spec.promote_delta - min(effects))}
            if effects else None
        )
        if expected_summary != rec.get("signed_effect"):
            raise RIError("recomputed signed_effect from raw receipt stdout disagrees with observation")
        replayed_obs += 1

    reverified_assessments = 0
    for rec in records:
        if rec["kind"] != "assessment" or not rec.get("binding"):
            continue
        binding = by_id.get(str(rec["binding"]))
        if binding is None or binding["kind"] != "trial_binding":
            raise RIError("assessment references missing trial_binding in records.json")
        if binding.get("plan") != rec.get("plan") or binding.get("hypothesis") != rec.get("hypothesis"):
            raise RIError("assessment plan or hypothesis disagrees with frozen trial_binding")
        obs_refs = [by_id[oid] for oid in rec["evidence"] if oid in by_id
                    and by_id[oid].get("qualification") == "RECEIPT_VERIFIED"]
        if len(obs_refs) != 1:
            raise RIError("bound assessment missing single verified observation in records.json")
        obs_ref = obs_refs[0]
        if obs_ref.get("trial") != binding.get("trial"):
            raise RIError("bound assessment observation trial disagrees with trial_binding")
        if obs_ref.get("inputs") != binding.get("inputs"):
            raise RIError("bound assessment observation inputs disagree with trial_binding")
        if (binding.get("metric_contract") is not None
                and obs_ref.get("metric_contract") != binding["metric_contract"]):
            raise RIError("bound assessment observation metric_contract disagrees with trial_binding")
        expected_verdict = _scientific_verdict(binding["validation"], obs_ref)
        if rec["verdict"] != expected_verdict:
            raise RIError("recomputed scientific verdict disagrees with recorded assessment")
        reverified_assessments += 1

    # Cross-check derived proposition, claim, and attestation states against manifest bundle (F83/F87/I9):
    # - Always verify BEFORE replayed_obs == 0 return so pure-theory / AI-for-Math packages cannot bypass checks.
    # - Always verify bidirectional ID completeness against visible records.json and valid status enums.
    # - When unredacted, require exact match on derived states & opposition sets.
    # - When redacted, verify visible-subset monotonic consistency (authoritative ledger may only be more contested/superseded).
    redacted_count = manifest.get("redacted_private_records")
    if type(redacted_count) is not int or redacted_count < 0:
        raise RIError("invalid redacted record count")
    derived_props = Discovery._proposition_states_from_records(records, by_id=by_id, opps_by_hyp=oppositions)
    derived_claims = Discovery._claim_states_from_records(
        records, prop_states=derived_props, by_id=by_id, opps_by_hyp=oppositions)
    bundle = manifest["bundle"]
    for key in ("propositions", "active_claims", "contested_claims", "superseded_claims"):
        rows = bundle.get(key, [])
        if not isinstance(rows, list) or any(
                not isinstance(r, dict) or not isinstance(r.get("id"), str) for r in rows):
            raise RIError(f"invalid bundle {key}")
    if bundle.get("question") != manifest.get("question_id"):
        raise RIError("manifest bundle question disagrees with manifest question_id")
    b_redacted = bundle.get("redacted_private_records", 0)
    if type(b_redacted) is not int or b_redacted != redacted_count:
        raise RIError("manifest bundle redacted_private_records disagrees with manifest")
    for bkey, rkind in (
        ("counterexamples", "counterexample"),
        ("formal_identities", "formal_identity"),
        ("attestations", "verification_attestation"),
        ("literature", "literature"),
    ):
        b_items = bundle.get(bkey, [])
        if not isinstance(b_items, list) or any(not isinstance(item, dict) for item in b_items):
            raise RIError(f"manifest bundle {bkey} must be a list of record mappings")
        expected_items = [r for r in records if r.get("kind") == rkind]
        if sorted(canonical(item) for item in b_items) != sorted(canonical(r) for r in expected_items):
            raise RIError(f"manifest bundle {bkey} disagrees with records.json")
        if bkey == "attestations":
            for att_item in b_items:
                VerificationAttestation.parse({k: v for k, v in att_item.items() if k not in {"id", "kind"}})
    valid_prop_statuses = {"PROTOCOL_SUPPORTED", "CONTESTED"}
    valid_claim_lifecycles = {"ACTIVE", "CONTESTED", "SUPERSEDED"}
    valid_claim_ev = {"PROTOCOL_SUPPORTED", "CONTESTED", "UNBOUND_PROSE_OBSERVED", "PROVISIONAL"}

    bundle_props: dict[str, dict[str, Any]] = {}
    for prop in bundle.get("propositions", []):
        pid = prop["id"]
        if pid in bundle_props:
            raise RIError(f"duplicate proposition in manifest bundle: {pid}")
        bundle_props[pid] = prop
    if set(bundle_props) != set(derived_props):
        raise RIError("manifest bundle proposition set disagrees with records.json")
    for pid, prop in bundle_props.items():
        prop_raw = {k: v for k, v in prop.items() if k != "current_state"}
        if canonical(prop_raw) != canonical(by_id[pid]):
            raise RIError(f"manifest bundle proposition fields disagree with records.json: {pid}")
        cur_st = prop.get("current_state", {})
        if not isinstance(cur_st, dict) or type(cur_st.get("stale_due_to_new_oppositions")) is not bool:
            raise RIError(f"invalid proposition state: {pid}")
        b_ev = cur_st.get("current_evidence_status")
        if b_ev not in valid_prop_statuses:
            raise RIError(f"manifest bundle proposition has invalid evidence status: {pid}")
        d_st = derived_props[pid]
        if redacted_count == 0:
            if (b_ev != d_st["current_evidence_status"]
                    or sorted(cur_st.get("new_oppositions_since_creation", [])) != sorted(d_st["new_oppositions_since_creation"])
                    or cur_st["stale_due_to_new_oppositions"] != d_st["stale_due_to_new_oppositions"]):
                raise RIError(f"manifest bundle proposition state disagrees with records.json: {pid}")
        elif d_st["current_evidence_status"] == "CONTESTED" and b_ev != "CONTESTED":
            raise RIError(f"manifest bundle proposition understates visible contestation: {pid}")

    bundle_claims: dict[str, tuple[str, dict[str, Any]]] = {}
    for bucket in ("active_claims", "contested_claims", "superseded_claims"):
        for claim in bundle.get(bucket, []):
            cid = claim["id"]
            if cid in bundle_claims:
                raise RIError(f"duplicate claim in manifest bundle: {cid}")
            bundle_claims[cid] = (bucket, claim)
    if set(bundle_claims) != set(derived_claims):
        raise RIError("manifest bundle claim set disagrees with records.json")
    expected_bucket = {"ACTIVE": "active_claims", "CONTESTED": "contested_claims", "SUPERSEDED": "superseded_claims"}
    for cid, (bucket, claim) in bundle_claims.items():
        claim_raw = {k: v for k, v in claim.items() if k != "lifecycle"}
        if canonical(claim_raw) != canonical(by_id[cid]):
            raise RIError(f"manifest bundle claim fields disagree with records.json: {cid}")
        lc = claim.get("lifecycle", {})
        if not isinstance(lc, dict):
            raise RIError(f"manifest bundle claim lifecycle must be a mapping: {cid}")
        b_status = lc.get("status")
        b_ev = lc.get("current_evidence_status")
        if b_status not in valid_claim_lifecycles or b_ev not in valid_claim_ev:
            raise RIError(f"manifest bundle claim has invalid lifecycle or evidence status: {cid}")
        if expected_bucket[str(b_status)] != bucket:
            raise RIError(f"manifest bundle claim bucket disagrees with lifecycle status: {cid}")
        # F86/F88/I1: unreviewed free-text prose cannot be marked reviewed or scientifically uncontested in bundle.
        if "narrative_reviewed" in lc:
            nr = lc["narrative_reviewed"]
            if type(nr) is not bool or nr is not False:
                raise RIError(f"manifest bundle claim falsely marks unreviewed prose as reviewed: {cid}")
        if "scientifically_uncontested" in lc:
            su = lc["scientifically_uncontested"]
            if type(su) is not bool or su is not False:
                raise RIError(f"manifest bundle claim falsely marks unreviewed prose as scientifically_uncontested: {cid}")
        if ("narrative_qualification" in lc
                and lc["narrative_qualification"] != by_id[cid].get("narrative_qualification", "UNREVIEWED_PROSE")):
            raise RIError(f"manifest bundle claim narrative_qualification disagrees with records.json: {cid}")
        if "proposition_evidence_uncontested" in lc and type(lc["proposition_evidence_uncontested"]) is not bool:
            raise RIError(f"manifest bundle claim proposition_evidence_uncontested must be bool: {cid}")
        d_st = derived_claims[cid]
        if redacted_count == 0:
            if (b_status != d_st["status"]
                    or b_ev != d_st["current_evidence_status"]
                    or sorted(lc.get("unresolved_counterexamples", [])) != sorted(d_st["unresolved_counterexamples"])
                    or sorted(lc.get("unaddressed_oppositions", [])) != sorted(d_st["unaddressed_oppositions"])):
                raise RIError(f"manifest bundle claim state disagrees with records.json: {cid}")
            if ("proposition_evidence_uncontested" in lc
                    and lc["proposition_evidence_uncontested"] != d_st["proposition_evidence_uncontested"]):
                raise RIError(f"manifest bundle claim proposition_evidence_uncontested disagrees with records.json: {cid}")
            if "qualification_scope" in lc and lc["qualification_scope"] != d_st["qualification_scope"]:
                raise RIError(f"manifest bundle claim qualification_scope disagrees with records.json: {cid}")
        else:
            if d_st["status"] == "SUPERSEDED" and b_status != "SUPERSEDED":
                raise RIError(f"manifest bundle claim understates visible supersession: {cid}")
            if d_st["status"] == "CONTESTED" and b_status == "ACTIVE":
                raise RIError(f"manifest bundle claim understates visible contestation: {cid}")
            if d_st["current_evidence_status"] == "CONTESTED" and b_ev == "PROTOCOL_SUPPORTED":
                raise RIError(f"manifest bundle claim understates visible evidence contestation: {cid}")
            if ("proposition_evidence_uncontested" in lc
                    and not d_st["proposition_evidence_uncontested"]
                    and lc["proposition_evidence_uncontested"]):
                raise RIError(f"manifest bundle claim overstates visible proposition_evidence_uncontested: {cid}")

    coverage = "partial" if redacted_count else "verified"
    verified.update(
        records_verified=len(records), observations_replayed=replayed_obs,
        assessments_reverified=reverified_assessments, attestations_verified=len(bundle.get("attestations", [])),
        verification_coverage={
            "score_replay": "verified" if replayed_obs else "not_checked",
            "bound_assessments": "verified" if reverified_assessments else "not_checked",
            "proposition_qualifications": coverage, "state_projection": coverage, "redacted_or_omitted": coverage,
            "evaluator_execution": "not_checked", "hmac_root": "not_checked",
        },
    )
    if replayed_obs == 0:
        return {
            **verified,
            "replay_available": False,
            "capability": "CHECKSUM_VERIFIED_PACKAGE_NO_OBSERVATIONS",
            "reason": "package contains zero RECEIPT_VERIFIED observations to replay",
        }

    return {
        **verified,
        "replay_available": True,
        "capability": "SCORE_REPLAY_VERIFIED",
        "hmac_verified": False,
        "trust_root": "OPERATOR_KEY_NOT_EXPORTED_INTERNAL_CONSISTENCY_AND_RAW_SCORE_REPLAY_ONLY",
    }
