"""End-to-end Practical Research Production drill: wheel install -> ri agent -> operator -> export -> uninstall.

Note: This is a deterministic CLI/MCP harness exercising real packaging, least-privilege Agent
discovery, operator execution, counterexample revision, sealed confirmatory evaluation,
research package export, and clean uninstall. It does not invoke a live paid LLM.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "evaluation") not in sys.path:
    sys.path.insert(0, str(ROOT / "evaluation"))

from flow_verification import MECHANISM_EVALUATOR, METRIC_NAME, METRIC_UNIT, freeze, run_ri_confirmatory  # noqa: E402
from ri.campaign import Campaigns, DataPurpose, Sensitivity  # noqa: E402
from ri.campaign_runner import execute  # noqa: E402
from ri.contracts import MetricContract, Protocol, canonical, digest, from_json  # noqa: E402
from ri.discovery import (Discovery, EmpiricalProposition, LiteratureEvidence,  # noqa: E402
                          ResearchPlan, ValidationContract)
from ri.ledger import Ledger  # noqa: E402


def _venv_bin(env: Path, name: str) -> Path:
    folder = env / ("Scripts" if os.name == "nt" else "bin")
    suffix = ".exe" if os.name == "nt" else ""
    return folder / f"{name}{suffix}"


def _run_json(cmd: list[str], *, cwd: Path, env: dict[str, str] | None = None,
              input_text: str | None = None) -> dict:
    proc = subprocess.run(cmd, cwd=cwd, env=env, input=input_text, capture_output=True, text=True, check=True,
                          timeout=60)
    return json.loads(proc.stdout)


def main() -> None:
    work = ROOT / "work"
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ri-v05-prod-drill-", dir=work) as directory:
        root = Path(directory)
        env = dict(os.environ, TMP=str(root), TEMP=str(root), TMPDIR=str(root),
                   PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INDEX="1", PIP_NO_CACHE_DIR="1")
        env.pop("PYTHONPATH", None)
        wheel_dir = root / "wheels"
        wheel_dir.mkdir()
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
                        "--wheel-dir", str(wheel_dir), str(ROOT)], cwd=root, env=env,
                       check=True, capture_output=True, timeout=60)
        wheels = list(wheel_dir.glob("research_infrastructure-*.whl"))
        if len(wheels) != 1:
            raise SystemExit("expected exactly one built RI wheel")
        env_dir = root / "venv"
        subprocess.run([sys.executable, "-m", "venv", str(env_dir)], cwd=root, env=env, check=True, timeout=60)
        py = _venv_bin(env_dir, "python")
        ri_exe = _venv_bin(env_dir, "ri")
        subprocess.run([str(py), "-m", "pip", "install", "--no-deps", str(wheels[0])], cwd=root, env=env,
                       check=True, capture_output=True, timeout=60)
        version_out = subprocess.run([str(ri_exe), "--version"], cwd=root, env=env, check=True, capture_output=True,
                                     text=True, timeout=15).stdout.strip()

        # 1. Operator initializes ledger, records literature + formal identity + PUBLIC search campaign
        db_path = root / "study.sqlite3"
        key_path = root / "operator.key"
        _run_json([str(ri_exe), "--db", str(db_path), "init", "--profile", "algorithm"], cwd=root, env=env)
        _run_json([str(ri_exe), "--db", str(db_path), "campaign", "create-key", str(key_path)], cwd=root, env=env)
        key = key_path.read_bytes()
        ledger = Ledger(db_path)
        campaigns = Campaigns(ledger)
        discovery = Discovery(ledger)
        question = ledger.question(
            "In exact scalar Gaussian flow matching at fixed midpoint NFE, when does variance-angle meshing fail?"
        )
        campaigns.set_question_visibility(question, key, Sensitivity.PUBLIC)
        hypothesis = ledger.hypothesis(
            question,
            "Variance-angle meshing reduces terminal log-scale error across scale bands.",
            "A coarse middle-scale regime produces negative gain (angle worse than uniform).",
            "Gains depend on scale regime and step budget.",
        )
        lit = discovery.literature(question, LiteratureEvidence(
            "https://arxiv.org/abs/2210.02747v2", "Lipman et al. (ICLR 2023)",
            "Exact Gaussian conditional flow paths admit closed-form drift.",
            "Provides scalar linear ODE baseline; does not claim midpoint mesh optimality.",
        ))
        snap = discovery.source_snapshot(question, lit, b"Gaussian probability path with closed-form vector field.")
        discovery.compare_source(question, snap, "closed-form vector field", "Sec. 3", "Baseline ODE only")
        cert = from_json((ROOT / "evaluation" / "fixtures" / "gaussian-drift-identity.json").read_bytes())
        formal_id = discovery.verify_identity(question, cert)

        deadline = int(time.time()) + 3600
        metric = MetricContract(METRIC_NAME, METRIC_UNIT, "min", "min_paired_signed_effect")
        # Extreme-scale search dataset (angle wins) vs coarse middle-scale counterexample dataset (angle loses)
        ds_extreme = canonical({"bands": {"large": [2.5, 3.5]}, "steps": [10], "draws": 3}).encode()
        ds_coarse = canonical({"bands": {"middle": [-0.2, 0.2]}, "steps": [4], "draws": 3}).encode()
        sp_ext = campaigns.register_split(key, family="prod-drill", split_name="extreme-search",
                                          dataset=ds_extreme, seeds=(101, 102), sealed=False)
        sp_crs = campaigns.register_split(key, family="prod-drill", split_name="coarse-ce",
                                          dataset=ds_coarse, seeds=(201, 202), sealed=False)
        initial = canonical({"angle": False}).encode()
        camp_ext = campaigns.create(
            hypothesis, Protocol((101, 102), "min", 1e-6, -1e-6, 1, 10, 10),
            evaluator=MECHANISM_EVALUATOR, dataset=ds_extreme, initial=initial, key=key,
            budget_ms=30_000, deadline=deadline, sensitivity=Sensitivity.PUBLIC,
            data_purpose=DataPurpose.SEARCH, metric=metric, split_id=sp_ext, reason="extreme scale search",
        )
        camp_crs = campaigns.create(
            hypothesis, Protocol((201, 202), "min", 1e-6, -1e-6, 1, 10, 10),
            evaluator=MECHANISM_EVALUATOR, dataset=ds_coarse, initial=initial, key=key,
            budget_ms=30_000, deadline=deadline, sensitivity=Sensitivity.PUBLIC,
            data_purpose=DataPurpose.SEARCH, metric=metric, split_id=sp_crs, reason="coarse counterexample probe",
        )

        # 2. Least-privilege Agent (CLI, zero operator key!) inspects brief & submits candidate + plan
        brief = _run_json([str(ri_exe), "--db", str(db_path), "agent", "brief", camp_ext], cwd=root, env=env)
        cand_file = root / "angle_candidate.json"
        cand_file.write_text(canonical({"angle": True}), encoding="utf-8")
        agent_prop = _run_json([
            str(ri_exe), "--db", str(db_path), "agent", "propose-candidate", camp_ext,
            "--candidate", str(cand_file), "--rationale", "Test variance-angle mesh on extreme scales",
            "--expected", brief["incumbent"], "--expected-revision", str(brief["incumbent_revision"]),
        ], cwd=root, env=env)
        agent_plan = _run_json([
            str(ri_exe), "--db", str(db_path), "agent", "propose-plan", question,
            "--hypothesis", hypothesis, "--task", "Agent proposed coarse counterexample check",
            "--discriminator", "Check whether angle mesh loses at NFE=8 near sigma=1",
            "--fidelity", "counterexample", "--expected-information", "0.9",
            "--research-value", "0.9", "--cost-ms", "10000",
        ], cwd=root, env=env)

        # 3. Operator approves Agent candidate from inbox, executes extreme-scale trial -> SUPPORTS
        approved_cand = _run_json([
            str(ri_exe), "--db", str(db_path), "campaign", "accept-proposal", agent_prop["id"],
            "--key", str(key_path), "--reason", "operator approved extreme-scale candidate",
        ], cwd=root, env=env)
        trial_ext = approved_cand["accepted_id"]
        plan_ext = discovery.plan(
            question, ResearchPlan(hypothesis, "extreme scale test", "paired log error", "pilot", 0.8, 0.9, 10_000),
            validation=ValidationContract(METRIC_NAME, 1e-6, -1e-6, unit=METRIC_UNIT, direction="min"),
        )
        discovery.bind_trial(question, plan_ext, trial_ext)
        res_ext = execute(campaigns, trial_ext, "prod-operator", key, digest(MECHANISM_EVALUATOR))
        obs_ext = discovery.observe_run(question, trial_ext, res_ext["run"], key, "Extreme scale run")
        ass_ext = discovery.assess(question, plan_ext, "SUPPORTS", "Angle improved extreme scales", [obs_ext])
        _run_json([str(ri_exe), "--db", str(db_path), "campaign", "publish-feedback",
                   trial_ext, res_ext["run"], "--key", str(key_path)], cwd=root, env=env)
        agent_fb = _run_json([str(ri_exe), "--db", str(db_path), "agent", "feedback", res_ext["run"]],
                             cwd=root, env=env)
        if agent_fb["metric_contract"]["name"] != METRIC_NAME:
            raise SystemExit("agent feedback did not preserve frozen metric contract")

        prop_initial = discovery.proposition(
            question,
            EmpiricalProposition(
                hypothesis, METRIC_NAME, METRIC_UNIT, "min", "min_paired_signed_effect",
                "all_tested_paired_seeds", digest(initial), digest(cand_file.read_bytes()),
                (sp_ext,), 1e-6, ("exact_scalar_gaussian", "explicit_midpoint", "fixed_nfe", "extreme_scales"),
            ),
            [ass_ext], [],
        )
        claim_initial = discovery.claim(
            question, "operator", "Variance-angle mesh improved tested extreme-scale seeds",
            "All tested scales", [ass_ext], [], proposition=prop_initial, author_session="prod-author",
        )

        # 4. Operator runs coarse middle-scale counterexample -> OPPOSES -> revises proposition & claim
        trial_crs = campaigns.propose(camp_crs, cand_file.read_bytes(), "Coarse counterexample",
                                      expected=digest(initial), expected_revision=0)
        plan_crs = discovery.plan(
            question, ResearchPlan(hypothesis, "coarse middle counterexample", "paired log error", "counterexample",
                                   0.9, 0.9, 10_000),
            validation=ValidationContract(METRIC_NAME, 1e-6, -1e-6, unit=METRIC_UNIT, direction="min"),
        )
        discovery.bind_trial(question, plan_crs, trial_crs)
        res_crs = execute(campaigns, trial_crs, "prod-operator", key, digest(MECHANISM_EVALUATOR))
        obs_crs = discovery.observe_run(question, trial_crs, res_crs["run"], key, "Coarse middle run")
        ass_crs = discovery.assess(question, plan_crs, "OPPOSES", "Angle degraded coarse middle scales", [obs_crs])
        ce = discovery.counterexample(question, claim_initial, ass_crs, "coarse middle-scale NFE=8 regime")

        prop_revised = discovery.proposition(
            question,
            EmpiricalProposition(
                hypothesis, METRIC_NAME, METRIC_UNIT, "min", "min_paired_signed_effect",
                "all_tested_paired_seeds", digest(initial), digest(cand_file.read_bytes()),
                (sp_ext,), 1e-6, ("exact_scalar_gaussian", "explicit_midpoint", "fixed_nfe", "extreme_scales"),
                excluded_conditions=("coarse_middle_scale_nfe_8",),
            ),
            [ass_ext], [ass_crs],
        )
        claim_revised = discovery.claim(
            question, "operator",
            "Variance-angle mesh improved tested extreme-scale seeds but failed on coarse middle-scale NFE=8.",
            "Extreme scales only; excludes coarse middle-scale NFE=8",
            [ass_ext], [ass_crs], proposition=prop_revised,
            excluded_conditions=("coarse_middle_scale_nfe_8",),
            open_questions=("Transfer to multidimensional or learned velocity fields remains untested",),
            author_session="prod-author",
        )
        discovery.revise_claim(question, claim_initial, claim_revised, ce,
                               "Excluded coarse middle-scale NFE=8 regime after opposing receipt")

        # 5. Sealed confirmatory study bound to RI one-shot holdout
        proto_path = root / "confirmatory-proto.json"
        doc = freeze()
        doc["splits"]["final"] = [9101, 9102]
        proto_path.write_text(json.dumps(doc), encoding="utf-8")
        conf = run_ri_confirmatory(root / "confirmatory.sqlite3", key, proto_path, "final",
                                   root / "confirmatory-out.json", mode="sealed-confirmatory")

        # 6. Export atomic reproducible research package and independently verify without DB
        pkg_dir = root / "research-package"
        exported = _run_json([
            str(ri_exe), "--db", str(db_path), "discovery", "export", question,
            "--out", str(pkg_dir), "--audience", "public", "--public-only",
            "--approve-public-metadata",
            "--replay-command", "python evaluation/verify_production_workflow.py",
        ], cwd=root, env=env)
        verified_pkg = _run_json([
            str(ri_exe), "--db", str(db_path), "discovery", "verify-package", str(pkg_dir),
        ], cwd=root, env=env)
        if not verified_pkg.get("verified"):
            raise SystemExit("independent package verification failed")
        manifest = json.loads((pkg_dir / "manifest.json").read_bytes())
        if len(manifest["bundle"]["active_claims"]) != 1 or len(manifest["bundle"]["superseded_claims"]) != 1:
            raise SystemExit("research package did not separate active and superseded claims")

        # 7. Clean uninstall & verification
        subprocess.run([str(py), "-m", "pip", "uninstall", "-y", "research-infrastructure"],
                       cwd=root, env=env, check=True, capture_output=True, timeout=60)
        if ri_exe.exists():
            raise SystemExit("ri executable still present after uninstall")

        print(json.dumps({
            "production_drill": "PASS",
            "harness_type": "DETERMINISTIC_CLI_MCP_HARNESS_NO_LIVE_LLM",
            "installed_version": version_out,
            "formal_identity": formal_id[:12],
            "agent_plan_submitted": agent_plan["state"],
            "package_verified_offline": verified_pkg["verified"],
            "counterexample_verdict": "OPPOSES",
            "claim_lifecycle": {"initial": "SUPERSEDED", "revised": "ACTIVE"},
            "sealed_confirmatory_verdict": conf["ri_binding"]["verdict"],
            "exported_package_counts": exported["counts"],
            "redacted_private_records": exported["redacted_private_records"],
            "uninstalled_cleanly": True,
        }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
