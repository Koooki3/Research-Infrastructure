"""Export and verify atomic, audience-checked reproducible research packages from an RI ledger."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import __version__
from .campaign import Campaigns
from .contracts import RIError, canonical, digest, from_json
from .discovery import Discovery
from .execution_contract import environment
from .ledger import Ledger

PACKAGE_MODES = ("SUMMARY_ONLY", "REPLAYABLE_PACKAGE")


def _git_revision(root: Path | None) -> str | None:
    if root is None:
        return None
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                             text=True, check=True, timeout=5)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def export_research_package(
    ledger: Ledger,
    question: str,
    destination: Path,
    *,
    audience: str = "operator",
    public_only: bool = False,
    package_mode: str = "REPLAYABLE_PACKAGE",
    replay_command: str | None = None,
    formulas: tuple[str, ...] = (),
    repo_root: Path | None = None,
    approve_public_metadata: bool = False,
) -> dict[str, Any]:
    """Atomically write an immutable, checksum-verified research package from one read transaction."""
    if audience not in {"operator", "public"}:
        raise RIError("audience must be operator or public")
    if package_mode not in PACKAGE_MODES:
        raise RIError("package_mode must be SUMMARY_ONLY or REPLAYABLE_PACKAGE")
    destination = destination.resolve()
    if destination.exists():
        raise RIError("export destination already exists; specify a fresh path or revision directory")

    discovery = Discovery(ledger)
    exported_assets: dict[str, bytes] = {}
    omitted_assets: list[dict[str, str]] = []
    frozen_executions: list[dict[str, Any]] = []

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
                "literature": [r for r in records if r["kind"] == "literature"],
                "plans": discovery._plan_states_in_tx(db, records),
            }
        question_text = str(qrow["statement"])

        if package_mode == "REPLAYABLE_PACKAGE":
            asset_ids: set[str] = set()
            run_ids: set[str] = set()
            for rec in records:
                if rec["kind"] == "trial_binding":
                    inputs = rec.get("inputs") or {}
                    for field in ("evaluator", "dataset", "baseline", "candidate"):
                        if isinstance(inputs.get(field), str):
                            asset_ids.add(inputs[field])
                elif rec["kind"] == "observation" and rec.get("qualification") == "RECEIPT_VERIFIED":
                    if isinstance(rec.get("locator"), str):
                        asset_ids.add(rec["locator"])
                    if isinstance(rec.get("run"), str):
                        run_ids.add(rec["run"])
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
    export_env = environment() if audience == "operator" else {"export_policy": "MINIMIZED_PUBLIC"}

    lines = [
        f"# Research Package: {question_text}",
        "",
        f"- **Question ID**: `{question}`",
        f"- **RI Version**: `{__version__}`",
        f"- **Package Mode**: `{package_mode}`",
        f"- **Audience**: `{audience}` (redacted private records: `{bundle['redacted_private_records']}`)",
        f"- **Code Revision**: `{_git_revision(repo_root) or 'UNRECORDED'}`",
        f"- **Replay Entrypoint**: `{effective_replay or 'NONE_SPECIFIED'}`",
        "",
        "## 1. Mechanically Verified Empirical Propositions",
        "",
    ]
    if bundle["propositions"]:
        lines.append("| Proposition | Metric | Unit | Aggregation | Threshold | Initial | Current | Holdout Attestation |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for prop in bundle["propositions"]:
            cur = prop.get("current_state", {})
            lines.append(
                f"| `{prop['id'][:12]}` | `{prop['metric']}` | `{prop['unit']}` | `{prop['aggregation']}` | "
                f"`{prop['threshold']}` | `{prop['qualification']}` | `{cur.get('current_status', prop['qualification'])}` | "
                f"`{prop.get('holdout_attestation', 'NONE')}` |"
            )
    else:
        lines.append("_No verified empirical propositions recorded._")
    lines.extend(["", "## 2. Active & Contested Scientific Claims (Narrative Interpretations)", ""])
    if bundle["active_claims"]:
        for claim in bundle["active_claims"]:
            lines.append(
                f"- **[ACTIVE / {claim['qualification']}]** `{claim['id'][:12]}`: {claim['statement']} "
                f"(Scope: {claim['scope']}; Narrative: `{claim['narrative_qualification']}`)"
            )
    else:
        lines.append("_No active uncontested claims._")
    if bundle["contested_claims"]:
        lines.append("")
        lines.append("### Contested Claims (Unresolved Counterexamples or Oppositions)")
        for claim in bundle["contested_claims"]:
            lc = claim["lifecycle"]
            lines.append(
                f"- **[CONTESTED]** `{claim['id'][:12]}`: {claim['statement']} "
                f"(Unresolved counterexamples: `{len(lc['unresolved_counterexamples'])}`, "
                f"Unaddressed oppositions: `{len(lc['unaddressed_oppositions'])}`, "
                f"Redacted contestation: `{lc.get('has_redacted_contestation', False)}`)"
            )
    if bundle["superseded_claims"]:
        lines.extend(["", "## 3. Superseded Claims (Historical Only, Not Active Conclusions)", ""])
        for claim in bundle["superseded_claims"]:
            sup = claim["lifecycle"].get("superseded_by")
            sup_label = sup[:12] if isinstance(sup, str) else "REDACTED"
            lines.append(
                f"- **[SUPERSEDED by `{sup_label}`]** `{claim['id'][:12]}`: {claim['statement']}"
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
    if not effective_formulas and not bundle["formal_identities"]:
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
        if package_mode == "REPLAYABLE_PACKAGE":
            records_bytes = json.dumps(records, indent=2, sort_keys=True).encode("utf-8")
            (staging / "records.json").write_bytes(records_bytes)
            files["records.json"] = digest(records_bytes)
            if exported_assets:
                assets_dir = staging / "assets"
                assets_dir.mkdir()
                for asset_id, raw in sorted(exported_assets.items()):
                    (assets_dir / asset_id).write_bytes(raw)
                    files[f"assets/{asset_id}"] = digest(raw)
        bundle_sha = digest(canonical(bundle).encode())
        manifest: dict[str, Any] = {
            "schema": 2,
            "ri_version": __version__,
            "package_mode": package_mode,
            "audience": audience,
            "question_id": question,
            "question": question_text,
            "code_revision": _git_revision(repo_root),
            "export_environment": export_env,
            "frozen_executions": frozen_executions,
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
                "literature": len(bundle["literature"]),
                "plans": len(bundle["plans"]),
            },
            "bundle": bundle,
        }
        manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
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
        "package_mode": package_mode,
        "manifest_sha256": digest(manifest_bytes),
        "report_sha256": digest(report_bytes),
        "counts": manifest["counts"],
        "audience": audience,
        "redacted_private_records": bundle["redacted_private_records"],
        "exported_assets": len(exported_assets),
        "omitted_assets": len(omitted_assets),
        "bundle_sha256": bundle_sha,
    }


def verify_research_package(package_dir: Path) -> dict[str, Any]:
    """Independently verify an exported research package without touching the original ledger DB."""
    root = package_dir.resolve(strict=True)
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise RIError("research package is missing manifest.json")
    manifest = from_json(manifest_path.read_bytes())
    if not isinstance(manifest, dict) or manifest.get("schema") != 2:
        raise RIError("unsupported research package manifest schema")
    files = manifest.get("files")
    if not isinstance(files, dict) or "report.md" not in files:
        raise RIError("research package manifest is missing file checksums")
    if digest(canonical(manifest["bundle"]).encode()) != manifest.get("bundle_sha256"):
        raise RIError("research package bundle digest mismatch")
    checked = 0
    for rel, expected_sha in files.items():
        if not isinstance(rel, str) or ".." in Path(rel).parts or Path(rel).is_absolute():
            raise RIError("invalid relative file path in research package manifest")
        target = root / rel
        if not target.is_file():
            raise RIError(f"missing research package file: {rel}")
        actual = digest(target.read_bytes())
        if actual != expected_sha:
            raise RIError(f"tampered research package file: {rel}")
        if rel.startswith("assets/") and actual != Path(rel).name:
            raise RIError(f"asset digest does not match content address: {rel}")
        checked += 1
    actual_rel = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    expected_rel = {"manifest.json", *files.keys()}
    if actual_rel != expected_rel:
        raise RIError("unexpected or untracked files in research package")
    return {
        "verified": True,
        "package_mode": manifest["package_mode"],
        "audience": manifest["audience"],
        "files_checked": checked,
        "bundle_sha256": manifest["bundle_sha256"],
    }
