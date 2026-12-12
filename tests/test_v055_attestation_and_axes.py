"""v0.5.5 invariant tests: Orthogonal 3-axis VerificationAttestation (I7) & strict UTF-8 / UTF-16 BOM guard (I8)."""
from __future__ import annotations

import json
import secrets
import tempfile
import unittest
from pathlib import Path

from ri.contracts import (
    EngineeringTier,
    NoveltyTier,
    RIError,
    ValidityTier,
    VerificationAttestation,
    canonical,
    decode_utf8_strict,
    digest,
)
from ri.discovery import Discovery
from ri.ledger import Ledger
from ri.report import export_research_package, replay_research_package, verify_research_package


class TestV055AttestationAndUtf8(unittest.TestCase):
    def test_i7_semantic_bridge_cap_and_anti_conflation(self) -> None:
        sha = "a" * 64
        # Valid M4 requires FORMAL_KERNEL + semantic_bridge_complete=True
        ok_m4 = VerificationAttestation(
            subject="Theorem 1",
            artifact_sha256=sha,
            verifier_kind="FORMAL_KERNEL",
            independent_verifiers=("lean4", "nanoda", "con-ron"),
            assumptions_whitelist=("propext", "Classical.choice", "Quot.sound"),
            semantic_bridge_complete=True,
            engineering=EngineeringTier.E3_SCORE_REPLAY_VERIFIED,
            validity=ValidityTier.M4_KERNEL_VERIFIED,
            novelty=NoveltyTier.N3_CANDIDATE_ORIGINAL,
        )
        self.assertEqual(ok_m4.validity, ValidityTier.M4_KERNEL_VERIFIED)

        # Incomplete semantic bridge (e.g. VeriPB without Lean semantic bridge) caps at M2
        ok_m2 = VerificationAttestation(
            subject="PB Certificate",
            artifact_sha256=sha,
            verifier_kind="PROOF_CHECKER",
            independent_verifiers=("veripb-3.0.2",),
            assumptions_whitelist=(),
            semantic_bridge_complete=False,
            engineering=EngineeringTier.E3_SCORE_REPLAY_VERIFIED,
            validity=ValidityTier.M2_EXACT_CERTIFIED,
            novelty=NoveltyTier.N3_CANDIDATE_ORIGINAL,
        )
        self.assertEqual(ok_m2.validity, ValidityTier.M2_EXACT_CERTIFIED)

        # Reject M4 with semantic_bridge_complete=False
        with self.assertRaises(RIError):
            VerificationAttestation(
                subject="Overclaimed PB",
                artifact_sha256=sha,
                verifier_kind="FORMAL_KERNEL",
                independent_verifiers=("veripb-3.0.2",),
                assumptions_whitelist=(),
                semantic_bridge_complete=False,
                engineering=EngineeringTier.E3_SCORE_REPLAY_VERIFIED,
                validity=ValidityTier.M4_KERNEL_VERIFIED,
                novelty=NoveltyTier.N0_UNREVIEWED,
            )

        # Reject M3 with semantic_bridge_complete=False
        with self.assertRaises(RIError):
            VerificationAttestation(
                subject="Overclaimed M3",
                artifact_sha256=sha,
                verifier_kind="PROOF_CHECKER",
                independent_verifiers=("veripb-3.0.2",),
                assumptions_whitelist=(),
                semantic_bridge_complete=False,
                engineering=EngineeringTier.E2_ENV_REPRODUCIBLE,
                validity=ValidityTier.M3_COMPLETE_PROOF,
                novelty=NoveltyTier.N0_UNREVIEWED,
            )

        # Reject M4 with non-FORMAL_KERNEL
        with self.assertRaises(RIError):
            VerificationAttestation(
                subject="Non-kernel M4",
                artifact_sha256=sha,
                verifier_kind="EXACT_ARITHMETIC",
                independent_verifiers=("python-fractions",),
                assumptions_whitelist=(),
                semantic_bridge_complete=True,
                engineering=EngineeringTier.E3_SCORE_REPLAY_VERIFIED,
                validity=ValidityTier.M4_KERNEL_VERIFIED,
                novelty=NoveltyTier.N0_UNREVIEWED,
            )

        # Reject M2+ with EMPIRICAL_PROTOCOL (E3 never upgrades M)
        with self.assertRaises(RIError):
            VerificationAttestation(
                subject="Conflated E3->M2",
                artifact_sha256=sha,
                verifier_kind="EMPIRICAL_PROTOCOL",
                independent_verifiers=("ri-replay",),
                assumptions_whitelist=(),
                semantic_bridge_complete=True,
                engineering=EngineeringTier.E3_SCORE_REPLAY_VERIFIED,
                validity=ValidityTier.M2_EXACT_CERTIFIED,
                novelty=NoveltyTier.N0_UNREVIEWED,
            )

        # Reject non-bool truthy semantic_bridge_complete (e.g., 1 or "true")
        with self.assertRaises(RIError):
            VerificationAttestation.parse({**ok_m4.as_dict(), "semantic_bridge_complete": 1})

    def test_i8_utf16_bom_and_nul_rejected_on_package_verify(self) -> None:
        # Direct decode_utf8_strict checks
        self.assertEqual(decode_utf8_strict(b'{"ok":true}'), '{"ok":true}')
        for bad in (
            b"\xff\xfe" + '{"ok":true}'.encode("utf-16-le"),
            b"\xfe\xff" + '{"ok":true}'.encode("utf-16-be"),
            b'{"ok":\x00true}',
            b"\x80\x81",
        ):
            with self.assertRaises(RIError):
                decode_utf8_strict(bad, label="test")

        # Package verify_research_package must fail closed on a valid-JSON UTF-16LE BOM manifest.json
        # (Python stdlib json.loads() silently decodes UTF-16 BOMs without decode_utf8_strict!)
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "pkg"
            pkg.mkdir()
            rep = b"# empty\n"
            (pkg / "report.md").write_bytes(rep)
            bundle = {"question": "q1"}
            manifest_obj = {
                "schema": 2,
                "package_mode": "SUMMARY_ONLY",
                "audience": "operator",
                "bundle": bundle,
                "bundle_sha256": digest(canonical(bundle).encode()),
                "files": {"report.md": digest(rep)},
            }
            utf16_manifest = b"\xff\xfe" + json.dumps(manifest_obj).encode("utf-16-le")
            (pkg / "manifest.json").write_bytes(utf16_manifest)
            with self.assertRaises(RIError) as ctx:
                verify_research_package(pkg)
            self.assertIn("UTF-16", str(ctx.exception))

    def test_attestation_ledger_export_and_offline_replay_binding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ledger = Ledger(tmp / "ledger.db")
            ledger.init("theory")
            q = ledger.question("Verify theorem attestation")
            disc = Discovery(ledger)
            sha = "b" * 64
            att = VerificationAttestation(
                subject="Forced Antipode Theorem",
                artifact_sha256=sha,
                verifier_kind="FORMAL_KERNEL",
                independent_verifiers=("lean4", "nanoda", "con-ron"),
                assumptions_whitelist=("Classical.choice", "Quot.sound", "propext"),
                semantic_bridge_complete=True,
                engineering=EngineeringTier.E3_SCORE_REPLAY_VERIFIED,
                validity=ValidityTier.M4_KERNEL_VERIFIED,
                novelty=NoveltyTier.N3_CANDIDATE_ORIGINAL,
            )
            att_id = disc.record_attestation(q, att)
            self.assertEqual(len(att_id), 64)
            bundle = disc.export_bundle(q)
            self.assertEqual(len(bundle["attestations"]), 1)
            self.assertEqual(bundle["attestations"][0]["subject"], "Forced Antipode Theorem")

            pkg = tmp / "export"
            summary = export_research_package(ledger, q, pkg)
            self.assertEqual(summary["counts"]["attestations"], 1)
            rep_md = (pkg / "report.md").read_text(encoding="utf-8")
            self.assertIn("Forced Antipode Theorem", rep_md)
            self.assertIn("M4_KERNEL_VERIFIED", rep_md)
            ver = verify_research_package(pkg, expected_manifest_sha256=summary["manifest_sha256"])
            self.assertTrue(ver["verified"])

            # Tamper bundle attestation in manifest.json and verify checksum/replay rejects
            m_data = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
            m_data["bundle"]["attestations"][0]["semantic_bridge_complete"] = False
            m_data["bundle_sha256"] = digest(canonical(m_data["bundle"]).encode())
            (pkg / "manifest.json").write_text(json.dumps(m_data, indent=2, sort_keys=True), encoding="utf-8")
            # Direct VerificationAttestation.parse rejects the tampered state
            with self.assertRaises(RIError):
                VerificationAttestation.parse(
                    {k: v for k, v in m_data["bundle"]["attestations"][0].items() if k not in {"id", "kind"}}
                )
            # And replay/verify with pinned manifest hash rejects
            with self.assertRaises(RIError):
                replay_research_package(pkg, expected_manifest_sha256=summary["manifest_sha256"])


if __name__ == "__main__":
    unittest.main()
