"""Export a minimal, audience-checked reproducible research package from an RI ledger."""
from __future__ import annotations

import json
import platform
import subprocess
from pathlib import Path
from typing import Any

from . import __version__
from .contracts import RIError, canonical, digest
from .discovery import Discovery
from .execution_contract import environment
from .ledger import Ledger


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
    replay_command: str | None = None,
    formulas: tuple[str, ...] = (),
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Write report.md and manifest.json for a research question without leaking restricted assets."""
    discovery = Discovery(ledger)
    bundle = discovery.export_bundle(question, audience=audience, public_only=public_only)
    with ledger.transaction(write=False) as db:
        qrow = db.execute("SELECT statement FROM questions WHERE id=?", (question,)).fetchone()
        if qrow is None:
            raise RIError("unknown research question")
        question_text = str(qrow["statement"])
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "ri_version": __version__,
        "audience": audience,
        "question_id": question,
        "question": question_text,
        "code_revision": _git_revision(repo_root),
        "environment": {**environment(), "platform_detail": platform.platform()},
        "replay_command": replay_command,
        "formulas": list(formulas),
        "redacted_private_records": bundle["redacted_private_records"],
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
    (destination / "manifest.json").write_bytes(manifest_bytes)
    lines = [
        f"# Research Package: {question_text}",
        "",
        f"- **Question ID**: `{question}`",
        f"- **RI Version**: `{__version__}`",
        f"- **Audience**: `{audience}` (redacted private records: `{bundle['redacted_private_records']}`)",
        f"- **Code Revision**: `{manifest['code_revision'] or 'UNRECORDED'}`",
        f"- **Replay Entrypoint**: `{replay_command or 'NONE_SPECIFIED'}`",
        "",
        "## 1. Mechanically Verified Empirical Propositions",
        "",
    ]
    if bundle["propositions"]:
        lines.append("| Proposition | Metric | Unit | Aggregation | Threshold | Qualification | Sealed Holdout |")
        lines.append("|---|---|---|---|---|---|---|")
        for prop in bundle["propositions"]:
            lines.append(
                f"| `{prop['id'][:12]}` | `{prop['metric']}` | `{prop['unit']}` | `{prop['aggregation']}` | "
                f"`{prop['threshold']}` | `{prop['qualification']}` | `{prop['sealed_holdout_verified']}` |"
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
                f"Unaddressed oppositions: `{len(lc['unaddressed_oppositions'])}`)"
            )
    if bundle["superseded_claims"]:
        lines.extend(["", "## 3. Superseded Claims (Historical Only, Not Active Conclusions)", ""])
        for claim in bundle["superseded_claims"]:
            lines.append(
                f"- **[SUPERSEDED by `{claim['lifecycle']['superseded_by'][:12]}`]** `{claim['id'][:12]}`: "
                f"{claim['statement']}"
            )
    lines.extend(["", "## 4. Counterexamples", ""])
    if bundle["counterexamples"]:
        for ce in bundle["counterexamples"]:
            lines.append(f"- `{ce['id'][:12]}` against `{ce['claim'][:12]}`: `{ce['scope']}` "
                         f"(assessment `{ce['assessment'][:12]}`)")
    else:
        lines.append("_No counterexamples recorded._")
    lines.extend(["", "## 5. Formal Identities & Formulas", ""])
    for formula in formulas:
        lines.append(f"- Formula: `{formula}`")
    for fid in bundle["formal_identities"]:
        lines.append(f"- Formal Identity `{fid['id'][:12]}` (`{fid['checker']}`, `{fid['qualification']}`): "
                     f"variables `{fid['variables']}`, certificate `{fid['certificate_sha256'][:12]}`")
    if not formulas and not bundle["formal_identities"]:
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
    (destination / "report.md").write_bytes(report_bytes)
    return {
        "destination": str(destination),
        "manifest_sha256": digest(manifest_bytes),
        "report_sha256": digest(report_bytes),
        "counts": manifest["counts"],
        "audience": audience,
        "redacted_private_records": bundle["redacted_private_records"],
        "bundle_sha256": digest(canonical(bundle).encode()),
    }
