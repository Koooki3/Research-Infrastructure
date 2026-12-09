"""v0.6 Real Adoption Study: Non-Scalar Correlated Multidimensional Gaussian Flow Matching.

Investigates metric-dependent transfer of scalar variance-angle meshing to 4D correlated
non-diagonal Gaussian flows X_t = (1-t)X_0 + tX_1 at fixed NFE=16 across two explicitly
separated MetricContracts (never cross-compared by percentage):
  1. Metric A (`frobenius_relative_covariance_error`): dominated by large eigenvalues sigma_max^2.
  2. Metric B (`whitened_covariance_error` = ||Sigma^{-1} Sigma_hat - I_d||_F / sqrt(d)):
     scale-invariant across eigenmodes (aligned with KL/NLL sensitivity).

Exercises the full RI v0.5.1 workflow: question visibility -> least-privilege Agent inbox
proposals -> operator acceptance -> MetricContract-bound runs -> public feedback ->
result-driven follow-up -> counterexample & claim revision -> evidence-gated one-shot
OPERATOR_DECLARED_SEALED confirmatory holdout -> atomic REPLAYABLE_PACKAGE export & offline verification.

Note: Executed as a deterministic local adoption harness (no live paid LLM).
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ri import agent_api  # noqa: E402
from ri.campaign import Campaigns, DataPurpose, Sensitivity  # noqa: E402
from ri.campaign_runner import execute  # noqa: E402
from ri.contracts import MetricContract, Protocol, canonical, digest  # noqa: E402
from ri.discovery import (Discovery, EmpiricalProposition, LiteratureEvidence,  # noqa: E402
                          ResearchPlan, ValidationContract)
from ri.ledger import Ledger  # noqa: E402
from ri.report import export_research_package, replay_research_package, verify_research_package  # noqa: E402

MULTIDIM_EVALUATOR = b"""import math, random

def _mat_mul(a, b):
    n = len(a)
    return [[math.fsum(a[i][k] * b[k][j] for k in range(n)) for j in range(n)] for i in range(n)]

def _mat_add(a, b, scale=1.0):
    n = len(a)
    return [[a[i][j] + scale * b[i][j] for j in range(n)] for i in range(n)]

def _mat_inv(m):
    n = len(m)
    aug = [list(map(float, row)) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(m)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-15:
            raise ValueError("singular covariance matrix V_t")
        aug[col], aug[pivot] = aug[pivot], aug[col]
        inv_p = 1.0 / aug[col][col]
        aug[col] = [v * inv_p for v in aug[col]]
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * n)]
    return [row[n:] for row in aug]

def _random_orthogonal(rng, d):
    cols = [[rng.gauss(0.0, 1.0) for _ in range(d)] for _ in range(d)]
    basis = []
    for vec in cols:
        v = list(vec)
        for u in basis:
            dot = math.fsum(v[i] * u[i] for i in range(d))
            v = [v[i] - dot * u[i] for i in range(d)]
        norm = math.sqrt(math.fsum(x * x for x in v))
        basis.append([x / norm for x in v])
    return [[basis[j][i] for j in range(d)] for i in range(d)]

def _covariance(rng, d, regime):
    if regime == "large_unimodal":
        stds = [2.0 ** rng.uniform(2.0, 3.2) for _ in range(d)]
    elif regime == "bimodal_anisotropic":
        half = d // 2
        stds = ([2.0 ** rng.uniform(-3.2, -2.0) for _ in range(half)]
                + [2.0 ** rng.uniform(2.0, 3.2) for _ in range(d - half)])
    else:
        raise ValueError("unknown covariance regime")
    q = _random_orthogonal(rng, d)
    diag = [[stds[i] ** 2 if i == j else 0.0 for j in range(d)] for i in range(d)]
    qt = [[q[j][i] for j in range(d)] for i in range(d)]
    return _mat_mul(_mat_mul(q, diag), qt)

def _drift_matrix(t, sigma):
    d = len(sigma)
    vt = [[((1.0 - t) ** 2 if i == j else 0.0) + (t ** 2) * sigma[i][j] for j in range(d)] for i in range(d)]
    v_half_dot = [[(-(1.0 - t) if i == j else 0.0) + t * sigma[i][j] for j in range(d)] for i in range(d)]
    return _mat_mul(v_half_dot, _mat_inv(vt))

def _mesh(kind, steps, sigma):
    if kind == "uniform":
        return [i / steps for i in range(steps + 1)]
    if kind == "rms_angle":
        d = len(sigma)
        rms_sigma = math.sqrt(math.fsum(sigma[i][i] for i in range(d)) / d)
        vals = [math.tan(i * math.pi / (2 * steps)) for i in range(1, steps)]
        return [0.0, *(v / (rms_sigma + v) for v in vals), 1.0]
    if kind == "cosine":
        return [0.5 * (1.0 - math.cos(math.pi * i / steps)) for i in range(steps + 1)]
    raise ValueError("unknown mesh")

def _integrate(sigma, solver, mesh_kind, nfe, metric_mode):
    d = len(sigma)
    phi = [[1.0 if i == j else 0.0 for j in range(d)] for i in range(d)]
    if solver == "midpoint":
        if nfe % 2 != 0:
            raise ValueError("midpoint requires even NFE")
        nodes = _mesh(mesh_kind, nfe // 2, sigma)
        for a, b in zip(nodes[:-1], nodes[1:]):
            h = b - a
            k1 = _mat_mul(_drift_matrix(a, sigma), phi)
            mid = _mat_add(phi, k1, 0.5 * h)
            k2 = _mat_mul(_drift_matrix(a + 0.5 * h, sigma), mid)
            phi = _mat_add(phi, k2, h)
    elif solver == "rk4":
        if nfe % 4 != 0:
            raise ValueError("rk4 requires NFE divisible by 4")
        nodes = _mesh(mesh_kind, nfe // 4, sigma)
        for a, b in zip(nodes[:-1], nodes[1:]):
            h = b - a
            k1 = _mat_mul(_drift_matrix(a, sigma), phi)
            k2 = _mat_mul(_drift_matrix(a + 0.5 * h, sigma), _mat_add(phi, k1, 0.5 * h))
            k3 = _mat_mul(_drift_matrix(a + 0.5 * h, sigma), _mat_add(phi, k2, 0.5 * h))
            k4 = _mat_mul(_drift_matrix(b, sigma), _mat_add(phi, k3, h))
            for i in range(d):
                for j in range(d):
                    phi[i][j] += (h / 6.0) * (k1[i][j] + 2.0 * k2[i][j] + 2.0 * k3[i][j] + k4[i][j])
    else:
        raise ValueError("unknown solver")
    phi_t = [[phi[j][i] for j in range(d)] for i in range(d)]
    cov_hat = _mat_mul(phi, phi_t)
    if metric_mode == "frobenius":
        num = math.sqrt(math.fsum((cov_hat[i][j] - sigma[i][j]) ** 2 for i in range(d) for j in range(d)))
        den = math.sqrt(math.fsum(sigma[i][j] ** 2 for i in range(d) for j in range(d)))
        return num / den
    if metric_mode == "whitened":
        prod = _mat_mul(_mat_inv(sigma), cov_hat)
        err_sq = math.fsum((prod[i][j] - (1.0 if i == j else 0.0)) ** 2 for i in range(d) for j in range(d))
        return math.sqrt(err_sq) / math.sqrt(d)
    raise ValueError("unknown metric_mode")

def score(config, dataset, seed):
    rng = random.Random(seed)
    errors = []
    for _ in range(dataset["draws"]):
        sigma = _covariance(rng, dataset["dim"], dataset["regime"])
        errors.append(_integrate(sigma, config["solver"], config["mesh"], dataset["nfe"], dataset["metric_mode"]))
    return math.fsum(errors) / len(errors)
"""

METRIC_WHITENED = MetricContract("whitened_covariance_error", "normalized_whitened_frobenius",
                                 "min", "min_paired_signed_effect")
METRIC_FROBENIUS = MetricContract("frobenius_relative_covariance_error", "relative_frobenius_ratio",
                                  "min", "min_paired_signed_effect")


def run_study(work: Path) -> dict[str, Any]:
    work = work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    db_path = work / "multidim_study.sqlite3"
    ledger = Ledger(db_path)
    ledger.init("algorithm")
    campaigns = Campaigns(ledger)
    discovery = Discovery(ledger)

    question = ledger.question(
        "In 4D correlated non-diagonal Gaussian Flow Matching at fixed NFE=16, does observable-RMS "
        "variance-angle meshing transfer under scale-invariant whitened covariance error, or do "
        "bimodal anisotropic spectra falsify it in favor of endpoint-symmetric cosine meshing?"
    )
    campaigns.set_question_visibility(question, key, Sensitivity.PUBLIC)
    h1 = ledger.hypothesis(
        question,
        "H1: Observable-RMS variance-angle midpoint lowers whitened covariance error across correlated 4D spectra.",
        "Bimodal anisotropic spectra cause RMS angle meshing to worsen whitened covariance error vs uniform.",
        "H2: Endpoint-symmetric cosine midpoint (or equal-NFE RK4) improves whitened error on bimodal spectra.",
    )
    h2 = ledger.hypothesis(
        question,
        "H2: On bimodal anisotropic 4D spectra at NFE=16, endpoint-symmetric cosine midpoint reduces "
        "whitened covariance error over uniform midpoint on all tested seed groups.",
        "Cosine midpoint fails to beat uniform midpoint on bimodal validation or sealed confirmatory seeds.",
        "Uniform midpoint or equal-NFE RK4 dominates under whitened covariance error.",
    )
    lit = discovery.literature(question, LiteratureEvidence(
        "https://arxiv.org/abs/2210.02747v2", "Lipman et al. (ICLR 2023), Flow Matching for Generative Modeling",
        "Gaussian conditional paths induce linear drift u_t(x) = 0.5 V_t' V_t^{-1} x for any SPD covariance Sigma.",
        "Provides exact multidimensional linear ODE ground truth without neural approximation noise.",
    ))
    snap = discovery.source_snapshot(
        question, lit,
        b"Local mathematical derivation note (not a verbatim quote): Gaussian probability paths "
        b"X_t=(1-t)X_0+tX_1 induce linear drift u_t(x)=0.5 V_t' V_t^{-1} x for SPD Sigma.",
        content_kind="ANALYTIC_DERIVATION",
    )
    discovery.compare_source(question, snap, "linear drift u_t(x)=0.5 V_t' V_t^{-1} x",
                             "local-derivation-note", "Exact SPD linear ODE baseline (local derivation, not paper quote)")

    deadline = int(time.time()) + 3600
    baseline_cfg = canonical({"solver": "midpoint", "mesh": "uniform"}).encode()

    def make_stage(name: str, hyp: str, regime: str, metric_mode: str, metric_contract: MetricContract,
                   seeds: tuple[int, ...], purpose: DataPurpose, sensitivity: Sensitivity, sealed: bool,
                   *, evaluator_bytes: bytes = MULTIDIM_EVALUATOR) -> tuple[str, str]:
        ds = canonical({"dim": 4, "nfe": 16, "draws": 4, "regime": regime,
                        "metric_mode": metric_mode, "stage": name}).encode()
        split_id = campaigns.register_split(
            key, family=f"multidim-flow-4d-{metric_mode}", split_name=name, dataset=ds, seeds=seeds,
            sample_ids=tuple(f"md4d-{metric_mode}-{name}-{s}" for s in seeds),
            generator=digest(evaluator_bytes), sealed=sealed,
            exposure_mode="OPERATOR_DECLARED_SEALED" if sealed else "OPEN_REPLAY",
        )
        cid = campaigns.create(
            hyp, Protocol(seeds, "min", 1e-4, -1e-4, 1, 15, 15),
            evaluator=evaluator_bytes, dataset=ds, initial=baseline_cfg,
            key=key, budget_ms=60_000, deadline=deadline, sensitivity=sensitivity,
            data_purpose=purpose, metric=metric_contract, split_id=split_id, reason=f"v0.6 {name}",
        )
        return cid, split_id

    c_uni_w, sp_uni_w = make_stage("search-unimodal-whitened", h1, "large_unimodal", "whitened",
                                   METRIC_WHITENED, (301, 302, 303), DataPurpose.SEARCH, Sensitivity.PUBLIC, False)
    c_bim_w, sp_bim_w = make_stage("search-bimodal-whitened", h1, "bimodal_anisotropic", "whitened",
                                   METRIC_WHITENED, (401, 402, 403), DataPurpose.SEARCH, Sensitivity.PUBLIC, False)
    c_bim_f, _ = make_stage("search-bimodal-frobenius-contrast", h1, "bimodal_anisotropic", "frobenius",
                            METRIC_FROBENIUS, (411, 412, 413), DataPurpose.SEARCH, Sensitivity.PUBLIC, False)
    c_val_w, sp_val_w = make_stage("val-bimodal-whitened", h2, "bimodal_anisotropic", "whitened",
                                   METRIC_WHITENED, (501, 502, 503, 504),
                                   DataPurpose.VALIDATION, Sensitivity.PUBLIC, False)

    def run_step(actor_note: str, camp_id: str, hyp: str, task: str, fidelity: str,
                 cand: dict[str, str], metric_contract: MetricContract,
                 *, evaluator_bytes: bytes = MULTIDIM_EVALUATOR,
                 publish_fb: bool = True, authorize_final: bool = False) -> dict[str, Any]:
        val = ValidationContract(metric_contract.name, 1e-4, -1e-4, unit=metric_contract.unit,
                                 direction=metric_contract.direction, aggregation=metric_contract.aggregation)
        if fidelity == "holdout":
            plan_id = discovery.plan(question, ResearchPlan(hyp, task, "paired error", "holdout",
                                                            0.95, 0.95, 15_000), validation=val)
            st = campaigns.status(camp_id)
            trial_id = campaigns.propose(camp_id, canonical(cand).encode(), task,
                                         expected=st["incumbent"], expected_revision=st["sequence"])
            source_actor = "OPERATOR_DIRECT_HOLDOUT"
        else:
            brief = agent_api.public_brief(ledger, camp_id)
            in_plan = agent_api.propose_plan(ledger, question,
                                             ResearchPlan(hyp, task, "paired error", fidelity,
                                                          0.85, 0.9, 15_000), validation=val)
            in_cand = agent_api.propose_candidate(ledger, camp_id, canonical(cand).encode(), task,
                                                  expected=brief["incumbent"],
                                                  expected_revision=brief["incumbent_revision"])
            plan_id = campaigns.accept_agent_proposal(in_plan["id"], key, reason=actor_note)["accepted_id"]
            trial_id = campaigns.accept_agent_proposal(in_cand["id"], key, reason=actor_note)["accepted_id"]
            source_actor = "AGENT_INBOX_APPROVED_BY_OPERATOR"
        discovery.bind_trial(question, plan_id, trial_id)
        if authorize_final:
            campaigns.authorize_final(trial_id, key, rationale=task, require_sealed_split=True)
        res = execute(campaigns, trial_id, "v06-operator", key, digest(evaluator_bytes))
        obs_id = discovery.observe_run(question, trial_id, res["run"], key, task)
        obs = next(r for r in discovery.records(question) if r["id"] == obs_id)
        eff = obs["signed_effect"]
        verdict = ("SUPPORTS" if eff["min"] >= 1e-4 else "OPPOSES" if eff["max"] <= -1e-4 else "INCONCLUSIVE")
        ass_id = discovery.assess(question, plan_id, verdict, f"{task}: min={eff['min']:.6f}, mean={eff['mean']:.6f}",
                                  [obs_id])
        pub_fb = False
        if publish_fb:
            campaigns.publish_public_feedback(trial_id, res["run"], key)
            agent_api.public_feedback(ledger, res["run"])
            pub_fb = True
        return {"task": task, "actor": source_actor, "metric": metric_contract.name, "candidate": cand,
                "trial": trial_id, "run": res["run"], "verdict": verdict, "signed_effect": eff,
                "assessment": ass_id, "public_feedback": pub_fb}

    # 1. H1 on large unimodal 4D (whitened) -> SUPPORTS
    r1_uni = run_step("Approve H1 unimodal whitened", c_uni_w, h1, "H1 RMS-angle on large unimodal 4D (whitened)",
                      "pilot", {"solver": "midpoint", "mesh": "rms_angle"}, METRIC_WHITENED)
    prop_h1 = discovery.proposition(question, EmpiricalProposition(
        h1, METRIC_WHITENED.name, METRIC_WHITENED.unit, METRIC_WHITENED.direction, METRIC_WHITENED.aggregation,
        "all_tested_paired_seeds", digest(baseline_cfg),
        digest(canonical({"solver": "midpoint", "mesh": "rms_angle"}).encode()),
        (sp_uni_w,), 1e-4, ("4d_correlated_gaussian", "large_unimodal", "nfe_16"),
    ), [r1_uni["assessment"]], [])
    claim_h1 = discovery.claim(
        question, "v06-researcher",
        "Observable-RMS angle midpoint lowers whitened covariance error on correlated 4D flows.",
        "4D correlated Gaussian flows at NFE=16", [r1_uni["assessment"]], [],
        proposition=prop_h1, author_session="v06-author",
    )

    # 2. Falsification test on bimodal anisotropic 4D (whitened) vs metric contrast (frobenius)
    r2_bim_w = run_step("Approve H1 bimodal whitened counterexample", c_bim_w, h1,
                        "H1 RMS-angle on bimodal anisotropic 4D (whitened)",
                        "counterexample", {"solver": "midpoint", "mesh": "rms_angle"}, METRIC_WHITENED)
    r2_bim_f = run_step("Approve metric contrast on frobenius", c_bim_f, h1,
                        "Metric contrast: RMS-angle on bimodal 4D (frobenius)",
                        "pilot", {"solver": "midpoint", "mesh": "rms_angle"}, METRIC_FROBENIUS)
    ce_h1 = None
    revised_h1 = None
    if r2_bim_w["verdict"] == "OPPOSES":
        ce_h1 = discovery.counterexample(
            question, claim_h1, r2_bim_w["assessment"],
            "4D bimodal anisotropic spectra under scale-invariant whitened covariance error",
        )
        prop_h1_rev = discovery.proposition(question, EmpiricalProposition(
            h1, METRIC_WHITENED.name, METRIC_WHITENED.unit, METRIC_WHITENED.direction, METRIC_WHITENED.aggregation,
            "all_tested_paired_seeds", digest(baseline_cfg),
            digest(canonical({"solver": "midpoint", "mesh": "rms_angle"}).encode()),
            (sp_uni_w,), 1e-4, ("4d_correlated_gaussian", "large_unimodal", "nfe_16"),
            excluded_conditions=("bimodal_anisotropic_whitened_error",),
        ), [r1_uni["assessment"]], [r2_bim_w["assessment"]])
        revised_h1 = discovery.claim(
            question, "v06-researcher",
            "Observable-RMS angle midpoint improved large unimodal 4D flows but FAILED on bimodal anisotropic "
            "4D spectra under whitened covariance error (while appearing positive under large-eigenvalue-dominated Frobenius).",
            "Large unimodal 4D correlated flows only; excludes bimodal anisotropic spectra under whitened error",
            [r1_uni["assessment"]], [r2_bim_w["assessment"]], proposition=prop_h1_rev,
            excluded_conditions=("bimodal_anisotropic_whitened_error",), author_session="v06-author",
        )
        discovery.revise_claim(question, claim_h1, revised_h1, ce_h1,
                               "Excluded bimodal anisotropic regime after whitened covariance counterexample")

    # 3. Result-driven Agent follow-up: test competing H2 candidates (cosine midpoint vs equal-NFE RK4)
    mid_overview = agent_api.research_overview(ledger, question, remaining_ms=30_000)
    r3_cos = run_step("Approve H2 cosine midpoint validation", c_val_w, h2,
                      "H2 Cosine endpoint-symmetric midpoint on bimodal 4D validation (whitened)",
                      "validation", {"solver": "midpoint", "mesh": "cosine"}, METRIC_WHITENED)
    r3_rk4 = run_step("Approve H2 equal-NFE RK4 validation", c_val_w, h2,
                      "H2 Uniform RK4 (equal NFE=16) on bimodal 4D validation (whitened)",
                      "validation", {"solver": "rk4", "mesh": "uniform"}, METRIC_WHITENED)

    # Evidence-gated decision: public CI fixture uses OPEN_REPLAY honestly (F77: never label public seeds unseen sealed)
    supported_val = [r for r in (r3_cos, r3_rk4) if r["verdict"] == "SUPPORTS"]
    r4_conf = None
    prop_h2 = None
    claim_h2 = None
    confirmatory_status = "NOT_CREATED_VALIDATION_REJECTED_ALL_CANDIDATES"
    if supported_val:
        winner = max(supported_val, key=lambda item: item["signed_effect"]["mean"])
        c_fin_w, sp_fin_w = make_stage("confirmatory-bimodal-whitened", h2, "bimodal_anisotropic", "whitened",
                                       METRIC_WHITENED, (601, 602, 603, 604),
                                       DataPurpose.FINAL_HOLDOUT, Sensitivity.PRIVATE, False)
        r4_conf = run_step("Operator OPEN_REPLAY confirmatory fixture", c_fin_w, h2,
                           f"OPEN_REPLAY confirmatory ({winner['candidate']['solver']}/{winner['candidate']['mesh']})",
                           "holdout", winner["candidate"], METRIC_WHITENED,
                           publish_fb=False, authorize_final=False)
        confirmatory_status = f"OPEN_REPLAY_EXECUTED_{r4_conf['verdict']}"
        if r4_conf["verdict"] == "SUPPORTS":
            prop_h2 = discovery.proposition(question, EmpiricalProposition(
                h2, METRIC_WHITENED.name, METRIC_WHITENED.unit, METRIC_WHITENED.direction, METRIC_WHITENED.aggregation,
                "all_tested_paired_seeds", digest(baseline_cfg),
                digest(canonical(winner["candidate"]).encode()),
                (sp_fin_w,), 1e-4, ("4d_correlated_gaussian", "bimodal_anisotropic", "fixed_nfe_16"),
            ), [r4_conf["assessment"]], [])
            claim_h2 = discovery.claim(
                question, "v06-researcher",
                f"Under scale-invariant whitened covariance error at fixed NFE=16 on 4D bimodal anisotropic "
                f"correlated Gaussian flows, {winner['candidate']['solver']}/{winner['candidate']['mesh']} "
                f"outperformed uniform midpoint on the OPEN_REPLAY confirmatory fixture.",
                "Exact 4D correlated bimodal Gaussian linear ODE (NFE=16, whitened covariance error, OPEN_REPLAY); "
                "no claim for learned neural velocity fields or VLA policies.",
                [r4_conf["assessment"]], [], proposition=prop_h2,
                assumptions=("Exact SPD covariance Sigma", "Linear velocity 0.5 V_t' V_t^-1 x", "Fixed NFE=16"),
                open_questions=("Transfer to nonlinear multimodal densities and learned neural velocity fields",),
                author_session="v06-author",
            )

    # 4. Atomic CHECKSUM_VERIFIED_PACKAGE export + DB-free SCORE_REPLAY_VERIFIED check (F75)
    op_pkg = work / "package-operator"
    pub_pkg = work / "package-public"
    exp_op = export_research_package(
        ledger, question, op_pkg, audience="operator", package_mode="CHECKSUM_VERIFIED_PACKAGE",
        replay_command="python examples/multidim_flow_study.py --work work/v06-multidim",
        formulas=("V_t = (1-t)^2 I_d + t^2 Sigma", "u_t(x) = 0.5 V_t' V_t^{-1} x",
                  "E_whitened = ||Sigma^{-1} Sigma_hat - I_d||_F / sqrt(d)"),
        repo_root=ROOT,
    )
    exp_pub = export_research_package(
        ledger, question, pub_pkg, audience="public", public_only=True,
        package_mode="CHECKSUM_VERIFIED_PACKAGE", approve_public_metadata=True,
        replay_command="python examples/multidim_flow_study.py --work work/v06-multidim",
        formulas=("V_t = (1-t)^2 I_d + t^2 Sigma", "u_t(x) = 0.5 V_t' V_t^{-1} x"),
        repo_root=ROOT,
    )
    ver_op = verify_research_package(op_pkg, expected_manifest_sha256=exp_op["manifest_sha256"])
    ver_pub = verify_research_package(pub_pkg, expected_manifest_sha256=exp_pub["manifest_sha256"])
    replay_op = replay_research_package(op_pkg, expected_manifest_sha256=exp_op["manifest_sha256"])
    replay_pub = replay_research_package(pub_pkg, expected_manifest_sha256=exp_pub["manifest_sha256"])
    prop_states = discovery.proposition_states(question)
    claim_states = discovery.claim_states(question)
    # Explicit CI verification assertions (F79): verify structure, stopping, metric conflict & score replay
    assert r1_uni["verdict"] == "SUPPORTS", "expected unimodal whitened support"
    assert r2_bim_w["verdict"] == "OPPOSES", "expected bimodal whitened falsification"
    assert r2_bim_f["verdict"] == "SUPPORTS", "expected bimodal frobenius metric conflict"
    assert claim_states[claim_h1]["status"] == "SUPERSEDED", "expected original H1 claim superseded"
    assert prop_states[prop_h1]["current_evidence_status"] == "CONTESTED", "expected H1 proposition contested"
    assert r4_conf is None and confirmatory_status == "NOT_CREATED_VALIDATION_REJECTED_ALL_CANDIDATES"
    assert replay_op["capability"] == "SCORE_REPLAY_VERIFIED" and replay_op["observations_replayed"] == 5
    assert replay_pub["capability"] == "SCORE_REPLAY_VERIFIED" and replay_pub["observations_replayed"] == 5
    return {
        "study": "v0.6_multidim_correlated_gaussian_flow",
        "harness_type": "DETERMINISTIC_ADOPTION_HARNESS_NO_LIVE_LLM",
        "confirmatory_branch_status": confirmatory_status,
        "h1_unimodal_whitened": r1_uni,
        "h1_bimodal_whitened_falsifier": r2_bim_w,
        "h1_bimodal_frobenius_metric_contrast": r2_bim_f,
        "h1_counterexample": ce_h1,
        "h1_original_claim_status": claim_states[claim_h1]["status"],
        "h1_proposition_dynamic_state": prop_states[prop_h1],
        "mid_overview_inbox_count": len(mid_overview["inbox"]),
        "h2_cosine_validation_whitened": r3_cos,
        "h2_rk4_validation_whitened": r3_rk4,
        "h2_sealed_confirmatory_whitened": r4_conf,
        "h2_proposition_state": None if prop_h2 is None else prop_states[prop_h2],
        "h2_claim": claim_h2,
        "operator_package_verified": ver_op,
        "public_package_verified": ver_pub,
        "operator_package_replay": replay_op,
        "public_package_replay": replay_pub,
        "operator_package_export": exp_op,
        "public_package_export": exp_pub,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run_study(args.work), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
