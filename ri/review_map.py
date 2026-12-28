"""Replay a local, source-bound map of claims and first-round reviews."""

import re
from pathlib import Path
from typing import Any

from .contracts import RIError, decode_utf8_strict, digest, from_json, identity, read_artifact
from .design import fields


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise RIError("expected a list")
    return value


def _id(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", value):
        raise RIError("invalid identifier")
    return value


def _unique(value: Any, seen: set[str]) -> str:
    name = _id(value)
    if name in seen:
        raise RIError(f"duplicate identifier: {name}")
    seen.add(name)
    return name


def _quote(quote: str, source: str, label: str) -> None:
    if not isinstance(quote, str) or not quote.strip() or source.count(quote) != 1:
        raise RIError(f"{label} must occur exactly once in its source")


def review_map(manifest: Path) -> dict[str, Any]:
    """Check declared coverage and provenance; no scientific judgment is inferred."""
    raw = read_artifact(manifest)
    row = from_json(raw)
    fields(row, "manuscript claims evidence reviews decisions")
    root = manifest.resolve().parent
    paths = {manifest.resolve()}
    evidence_paths: set[Path] = set()

    def asset(ref: Any, *, evidence: bool = False) -> bytes:
        fields(ref, "", "path sha256")
        relative = Path(ref["path"])
        path = (root / relative).resolve()
        if (relative.is_absolute() or not path.is_relative_to(root)
                or (path in paths and not (evidence and path in evidence_paths))):
            raise RIError("asset path must be distinct and inside the manifest directory")
        paths.add(path)
        if evidence:
            evidence_paths.add(path)
        content = read_artifact(path)
        if digest(content) != ref["sha256"]:
            raise RIError(f"stale asset: {ref['path']}")
        return content

    manuscript_raw = asset(row["manuscript"])
    manuscript_hash = digest(manuscript_raw)
    manuscript = decode_utf8_strict(manuscript_raw, label="manuscript")
    index = from_json(asset(row["claims"]))
    fields(index, "manuscript_sha256 claims")
    if index["manuscript_sha256"] != manuscript_hash:
        raise RIError("claim index refers to a stale manuscript")
    claims: dict[str, dict[str, Any]] = {}
    claim_ids: set[str] = set()
    quotes: set[str] = set()
    for claim in _list(index["claims"]):
        fields(claim, "id quote")
        name = _unique(claim["id"], claim_ids)
        _quote(claim["quote"], manuscript, name)
        if claim["quote"] in quotes:
            raise RIError("duplicate claim quote")
        quotes.add(claim["quote"])
        claims[name] = {"quote": claim["quote"], "evidence": {}, "reviews": {}}
    if not claims:
        raise RIError("empty claim index")

    evidence_ids: set[str] = set()
    for item in _list(row["evidence"]):
        fields(item, "id claim stance asset")
        name = _unique(item["id"], evidence_ids)
        claim_id = _id(item["claim"])
        if claim_id not in claims or item["stance"] not in ("support", "refute"):
            raise RIError("unknown evidence claim or stance")
        content = asset(item["asset"], evidence=True)
        if not content.strip():
            raise RIError("empty evidence")
        claims[claim_id]["evidence"][name] = {"stance": item["stance"], "sha256": digest(content)}

    context = identity(["ri-review-map-v1", row["manuscript"], row["claims"], row["evidence"]])

    reviewers: set[str] = set()
    review_sources: set[str] = set()
    review_hashes: list[str] = []
    findings: set[tuple[str, str]] = set()
    for ref in _list(row["reviews"]):
        review_raw = asset(ref)
        review_hashes.append(digest(review_raw))
        review = from_json(review_raw)
        fields(review, "reviewer independent manuscript_sha256 context_sha256 source findings")
        reviewer = _unique(review["reviewer"], reviewers)
        if (review["independent"] is not True or review["manuscript_sha256"] != manuscript_hash
                or review["context_sha256"] != context):
            raise RIError("review must declare independence and match the manuscript and evidence context")
        source = decode_utf8_strict(asset(review["source"]), label="review source")
        normalized = source.replace("\r\n", "\n").replace("\r", "\n")
        if normalized in review_sources:
            raise RIError("duplicate first-round review source")
        review_sources.add(normalized)
        for finding in _list(review["findings"]):
            fields(finding, "claim verdict evidence quote", "reason")
            claim_id = _id(finding["claim"])
            pair = (reviewer, claim_id)
            if claim_id not in claims or pair in findings:
                raise RIError("unknown or duplicate review finding")
            if finding["verdict"] not in ("support", "oppose", "uncertain"):
                raise RIError("invalid review verdict")
            _quote(finding["quote"], source, "review quote")
            linked: set[str] = set()
            for evidence in _list(finding["evidence"]):
                _unique(evidence, linked)
                if evidence not in claims[claim_id]["evidence"]:
                    raise RIError("review links unknown or other-claim evidence")
            claims[claim_id]["reviews"][reviewer] = {**finding, "evidence": sorted(linked)}
            findings.add(pair)
    if len(reviewers) < 2:
        raise RIError("at least two distinct first-round reviewers are required")

    decisions = from_json(asset(row["decisions"]))
    fields(decisions, "manuscript_sha256 review_sha256 decisions")
    if (decisions["manuscript_sha256"] != manuscript_hash
            or decisions["review_sha256"] != review_hashes):
        raise RIError("author decisions refer to stale manuscript or first-round reviews")
    handled: set[tuple[str, str]] = set()
    for decision in _list(decisions["decisions"]):
        fields(decision, "reviewer claim disposition", "reason")
        pair = (_id(decision["reviewer"]), _id(decision["claim"]))
        if pair not in findings or pair in handled:
            raise RIError("unknown or duplicate author decision")
        if decision["disposition"] not in ("accept", "contest", "defer"):
            raise RIError("invalid author disposition")
        claims[pair[1]]["reviews"][pair[0]]["author_decision"] = decision
        handled.add(pair)

    issues: list[dict[str, str]] = []
    for claim_id, claim in claims.items():
        evidence = claim["evidence"]
        if not any(e["stance"] == "support" for e in evidence.values()):
            issues.append({"claim": claim_id, "issue": "NO_SUPPORT"})
        if any(e["stance"] == "refute" for e in evidence.values()):
            issues.append({"claim": claim_id, "issue": "COUNTEREVIDENCE"})
        verdicts = set()
        for reviewer in sorted(reviewers):
            finding = claim["reviews"].get(reviewer)
            if finding is None:
                issues.append({"claim": claim_id, "reviewer": reviewer, "issue": "MISSING_REVIEW"})
                continue
            verdicts.add(finding["verdict"])
            if set(finding["evidence"]) != set(evidence):
                issues.append({"claim": claim_id, "reviewer": reviewer, "issue": "UNREVIEWED_EVIDENCE"})
            if finding["verdict"] != "support":
                issues.append({"claim": claim_id, "reviewer": reviewer, "issue": "OBJECTION"})
            if finding["verdict"] == "support" and not any(
                evidence[e]["stance"] == "support" for e in finding["evidence"]
            ):
                issues.append({"claim": claim_id, "reviewer": reviewer, "issue": "UNSUPPORTED_REVIEW"})
            decision = finding.get("author_decision")
            if decision is None or decision["disposition"] != "accept":
                issues.append({"claim": claim_id, "reviewer": reviewer, "issue": "UNRESOLVED"})
        if len(verdicts) > 1:
            issues.append({"claim": claim_id, "issue": "DISAGREEMENT"})
    return {"scope": "CLAIM_REVIEW_ONLY", "manifest_sha256": digest(raw), "context_sha256": context,
            "manuscript_sha256": manuscript_hash, "review_sha256": review_hashes,
            "claims": claims, "issues": issues, "status": "ISSUES" if issues else "MAPPED"}
