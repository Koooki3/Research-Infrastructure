"""v0.7 Theoretical Bridge Study: Generalized Spectral Bridge (Non-Commuting Endpoints, Commuting Drift).

Scientific Classification Correction (F80):
  - For independent SPD endpoints X_0 ~ N(0, Sigma_0), X_1 ~ N(0, Sigma_1), even when endpoint
    covariances do not commute (||Sigma_0 Sigma_1 - Sigma_1 Sigma_0||_F > 0), writing
    S = Sigma_0^{1/2}, M = S^{-1} Sigma_1 S^{-1}, D(t) = (1-t)^2 I + t^2 M gives
    A(t) = 0.5 V'(t) V(t)^{-1} = S [(t M - (1-t) I) D(t)^{-1}] S^{-1},
    so [A(s), A(t)] = 0 identically for all s, t, with exact closed-form propagator
    Phi_exact(t) = S D(t)^{1/2} S^{-1} (still distinct from V(t)^{1/2} Sigma_0^{-1/2}).
  - Accordingly, this study is classified as
    NONCOMMUTING_ENDPOINT_COVARIANCES_COMMUTING_DRIFT_GENERALIZED_SPECTRAL_BRIDGE,
    NOT truly non-commuting drift dynamics and NOT learned neural / VLA adoption.
  - Primary correctness oracle is the exact analytic generalized-spectral propagator
    Phi_exact(1) = S M^{1/2} S^{-1}, cross-checked independently against 256-step RK4.
  - Also includes a compact 2D correlated-coupling diagnostic check (C = E[X_0 X_1^T] != 0)
    verifying Schur complement > 0 and non-zero drift commutator [A(0), A(1)] = diag(3/16, -3/16).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import secrets
import statistics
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

NONCOMMUTING_EVALUATOR = b"""import math, random

def _mat_mul(a, b):
    n = len(a)
    return [[math.fsum(a[i][k] * b[k][j] for k in range(n)) for j in range(n)] for i in range(n)]

def _mat_t(a):
    n = len(a)
    return [[a[j][i] for j in range(n)] for i in range(n)]

def _mat_add(a, b, scale=1.0):
    n = len(a)
    return [[a[i][j] + scale * b[i][j] for j in range(n)] for i in range(n)]

def _mat_inv(m):
    n = len(m)
    aug = [list(map(float, row)) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(m)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-15:
            raise ValueError("singular matrix")
        aug[col], aug[pivot] = aug[pivot], aug[col]
        inv_p = 1.0 / aug[col][col]
        aug[col] = [v * inv_p for v in aug[col]]
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * n)]
    return [row[n:] for row in aug]

def _sym_eigh(m):
    n = len(m)
    a = [[0.5 * (m[i][j] + m[j][i]) for j in range(n)] for i in range(n)]
    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for _ in range(80):
        p, q, best = 0, 1, 0.0
        for i in range(n):
            for j in range(i + 1, n):
                if abs(a[i][j]) > best:
                    best, p, q = abs(a[i][j]), i, j
        if best < 1e-14:
            break
        diff = a[q][q] - a[p][p]
        tau = diff / (2.0 * a[p][q])
        t = (1.0 / (tau + math.sqrt(1.0 + tau * tau))) if tau >= 0.0 else (-1.0 / (-tau + math.sqrt(1.0 + tau * tau)))
        c = 1.0 / math.sqrt(1.0 + t * t)
        s = t * c
        app, aqq, apq = a[p][p], a[q][q], a[p][q]
        a[p][p] = app - t * apq
        a[q][q] = aqq + t * apq
        a[p][q] = a[q][p] = 0.0
        for k in range(n):
            if k != p and k != q:
                akp, akq = a[k][p], a[k][q]
                a[k][p] = a[p][k] = c * akp - s * akq
                a[k][q] = a[q][k] = s * akp + c * akq
        for k in range(n):
            vkp, vkq = v[k][p], v[k][q]
            v[k][p] = c * vkp - s * vkq
            v[k][q] = s * vkp + c * vkq
    return [a[i][i] for i in range(n)], v

def _spd_inv_sqrt(m):
    evals, evecs = _sym_eigh(m)
    n = len(m)
    inv_sqrt = [[(1.0 / math.sqrt(evals[i])) if i == j else 0.0 for j in range(n)] for i in range(n)]
    return _mat_mul(_mat_mul(evecs, inv_sqrt), _mat_t(evecs))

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

def _make_spd(rng, stds):
    d = len(stds)
    q = _random_orthogonal(rng, d)
    diag = [[stds[i] ** 2 if i == j else 0.0 for j in range(d)] for i in range(d)]
    return _mat_mul(_mat_mul(q, diag), _mat_t(q))

def _pair_covariances(rng, d, regime):
    stds0 = [2.0 ** rng.uniform(-1.0, 1.0) for _ in range(d)]
    if regime == "noncommuting_unimodal":
        stds1 = [2.0 ** rng.uniform(2.0, 3.0) for _ in range(d)]
    elif regime == "noncommuting_bimodal":
        half = d // 2
        stds1 = ([2.0 ** rng.uniform(-3.0, -2.0) for _ in range(half)]
                 + [2.0 ** rng.uniform(2.0, 3.0) for _ in range(d - half)])
    else:
        raise ValueError("unknown regime")
    return _make_spd(rng, stds0), _make_spd(rng, stds1)

def _drift_matrix(t, sigma0, sigma1):
    d = len(sigma0)
    a0, a1 = (1.0 - t) ** 2, t ** 2
    b0, b1 = -(1.0 - t), t
    vt = [[a0 * sigma0[i][j] + a1 * sigma1[i][j] for j in range(d)] for i in range(d)]
    v_half_dot = [[b0 * sigma0[i][j] + b1 * sigma1[i][j] for j in range(d)] for i in range(d)]
    return _mat_mul(v_half_dot, _mat_inv(vt))

def _mesh(kind, steps, sigma0, sigma1):
    if kind == "uniform":
        return [i / steps for i in range(steps + 1)]
    if kind == "rms_ratio_angle":
        d = len(sigma0)
        tr0 = math.fsum(sigma0[i][i] for i in range(d))
        tr1 = math.fsum(sigma1[i][i] for i in range(d))
        ratio = math.sqrt(tr1 / tr0)
        vals = [math.tan(i * math.pi / (2 * steps)) for i in range(1, steps)]
        return [0.0, *(v / (ratio + v) for v in vals), 1.0]
    if kind == "cosine":
        return [0.5 * (1.0 - math.cos(math.pi * i / steps)) for i in range(steps + 1)]
    raise ValueError("unknown mesh")

def _integrate_cov(sigma0, sigma1, solver, mesh_kind, nfe):
    d = len(sigma0)
    phi = [[1.0 if i == j else 0.0 for j in range(d)] for i in range(d)]
    if solver == "midpoint":
        nodes = _mesh(mesh_kind, nfe // 2, sigma0, sigma1)
        for a, b in zip(nodes[:-1], nodes[1:]):
            h = b - a
            k1 = _mat_mul(_drift_matrix(a, sigma0, sigma1), phi)
            k2 = _mat_mul(_drift_matrix(a + 0.5 * h, sigma0, sigma1), _mat_add(phi, k1, 0.5 * h))
            phi = _mat_add(phi, k2, h)
    elif solver == "rk4":
        nodes = _mesh(mesh_kind, nfe // 4, sigma0, sigma1)
        for a, b in zip(nodes[:-1], nodes[1:]):
            h = b - a
            k1 = _mat_mul(_drift_matrix(a, sigma0, sigma1), phi)
            k2 = _mat_mul(_drift_matrix(a + 0.5 * h, sigma0, sigma1), _mat_add(phi, k1, 0.5 * h))
            k3 = _mat_mul(_drift_matrix(a + 0.5 * h, sigma0, sigma1), _mat_add(phi, k2, 0.5 * h))
            k4 = _mat_mul(_drift_matrix(b, sigma0, sigma1), _mat_add(phi, k3, h))
            for i in range(d):
                for j in range(d):
                    phi[i][j] += (h / 6.0) * (k1[i][j] + 2.0 * k2[i][j] + 2.0 * k3[i][j] + k4[i][j])
    else:
        raise ValueError("unknown solver")
    return _mat_mul(_mat_mul(phi, sigma0), _mat_t(phi))

def _metrics(sigma1, cov_hat):
    d = len(sigma1)
    num = math.sqrt(math.fsum((cov_hat[i][j] - sigma1[i][j]) ** 2 for i in range(d) for j in range(d)))
    den = math.sqrt(math.fsum(sigma1[i][j] ** 2 for i in range(d) for j in range(d)))
    frob = num / den
    inv_sqrt = _spd_inv_sqrt(sigma1)
    whitened_mat = _mat_mul(_mat_mul(inv_sqrt, cov_hat), inv_sqrt)
    w_sq = math.fsum((whitened_mat[i][j] - (1.0 if i == j else 0.0)) ** 2 for i in range(d) for j in range(d))
    sym_whitened = math.sqrt(w_sq) / math.sqrt(d)
    return {"sym_whitened": sym_whitened, "frobenius": frob}

def score(config, dataset, seed):
    rng = random.Random(seed)
    vals = []
    for _ in range(dataset["draws"]):
        s0, s1 = _pair_covariances(rng, dataset["dim"], dataset["regime"])
        cov_hat = _integrate_cov(s0, s1, config["solver"], config["mesh"], dataset["nfe"])
        vals.append(_metrics(s1, cov_hat)[dataset["metric_mode"]])
    return math.fsum(vals) / len(vals)
"""

METRIC_SYM_WHITENED = MetricContract("sym_whitened_covariance_error", "normalized_sym_whitened_frobenius",
                                     "min", "min_paired_signed_effect")
METRIC_FROBENIUS = MetricContract("frobenius_relative_covariance_error", "relative_frobenius_ratio",
                                  "min", "min_paired_signed_effect")


def _load_math_ns() -> dict[str, Any]:
    ns: dict[str, Any] = {}
    exec(NONCOMMUTING_EVALUATOR, ns)  # noqa: S102
    return ns


def _spd_pow(ns: dict[str, Any], m: list[list[float]], p: float) -> list[list[float]]:
    evals, evecs = ns["_sym_eigh"](m)
    n = len(m)
    diag = [[(evals[i] ** p) if i == j else 0.0 for j in range(n)] for i in range(n)]
    return ns["_mat_mul"](ns["_mat_mul"](evecs, diag), ns["_mat_t"](evecs))


def verify_noncommuting_reference_checks() -> dict[str, Any]:
    """Verify F80 analytic generalized-spectral propagator, commuting drift [A(s),A(t)]=0, RK4 cross-check,
    and optional 2D correlated-coupling non-commuting drift diagnostic."""
    ns = _load_math_ns()
    max_norm_drift_comm = 0.0
    max_exact_vs_rk4_phi = 0.0
    max_lyapunov_residual = 0.0
    comm_norm_7001 = 0.0
    rk4_err_7001: dict[str, float] = {}

    for seed in (7001, 7002, 7003):
        rng = random.Random(seed)
        s0, s1 = ns["_pair_covariances"](rng, 4, "noncommuting_bimodal")
        comm = ns["_mat_add"](ns["_mat_mul"](s0, s1), ns["_mat_mul"](s1, s0), -1.0)
        c_norm = math.sqrt(math.fsum(comm[i][j] ** 2 for i in range(4) for j in range(4)))
        if seed == 7001:
            comm_norm_7001 = c_norm
        # Verify drift commutator [A(s), A(t)] == 0 (F80)
        for s_t, t_t in ((0.1, 0.8), (0.25, 0.7)):
            a_s = ns["_drift_matrix"](s_t, s0, s1)
            a_t = ns["_drift_matrix"](t_t, s0, s1)
            dc = ns["_mat_add"](ns["_mat_mul"](a_s, a_t), ns["_mat_mul"](a_t, a_s), -1.0)
            dc_norm = math.sqrt(math.fsum(dc[i][j] ** 2 for i in range(4) for j in range(4)))
            n_s = math.sqrt(math.fsum(a_s[i][j] ** 2 for i in range(4) for j in range(4)))
            n_t = math.sqrt(math.fsum(a_t[i][j] ** 2 for i in range(4) for j in range(4)))
            max_norm_drift_comm = max(max_norm_drift_comm, dc_norm / max(1e-18, n_s * n_t))
        # Exact closed-form generalized spectral propagator Phi_exact(1) = S M^{1/2} S^{-1}
        s_half = _spd_pow(ns, s0, 0.5)
        s_inv_half = _spd_pow(ns, s0, -0.5)
        m_mat = ns["_mat_mul"](ns["_mat_mul"](s_inv_half, s1), s_inv_half)
        phi_exact = ns["_mat_mul"](ns["_mat_mul"](s_half, _spd_pow(ns, m_mat, 0.5)), s_inv_half)
        cov_exact = ns["_mat_mul"](ns["_mat_mul"](phi_exact, s0), ns["_mat_t"](phi_exact))
        exact_err = ns["_metrics"](s1, cov_exact)
        assert exact_err["sym_whitened"] < 1e-11, f"analytic propagator failed: {exact_err}"
        # Independent 256-step RK4 cross-check
        cov_ref = ns["_integrate_cov"](s0, s1, "rk4", "uniform", 1024)
        ref_err = ns["_metrics"](s1, cov_ref)
        diff_cov = ns["_mat_add"](cov_exact, cov_ref, -1.0)
        s1_norm = math.sqrt(math.fsum(s1[i][j] ** 2 for i in range(4) for j in range(4)))
        rel_cov_diff = math.sqrt(math.fsum(diff_cov[i][j] ** 2 for i in range(4) for j in range(4))) / s1_norm
        max_exact_vs_rk4_phi = max(max_exact_vs_rk4_phi, rel_cov_diff)
        if seed == 7001:
            rk4_err_7001 = ref_err
        for t in (0.1, 0.35, 0.5, 0.8):
            vt = [[((1.0 - t) ** 2) * s0[i][j] + (t ** 2) * s1[i][j] for j in range(4)] for i in range(4)]
            vdot = [[-2.0 * (1.0 - t) * s0[i][j] + 2.0 * t * s1[i][j] for j in range(4)] for i in range(4)]
            at = ns["_drift_matrix"](t, s0, s1)
            rhs = ns["_mat_add"](ns["_mat_mul"](at, vt), ns["_mat_mul"](vt, ns["_mat_t"](at)), 1.0)
            res = math.sqrt(math.fsum((vdot[i][j] - rhs[i][j]) ** 2 for i in range(4) for j in range(4)))
            max_lyapunov_residual = max(max_lyapunov_residual, res)

    # Optional 2D correlated-coupling non-commuting drift diagnostic (C != 0; distinct from independent noise!)
    s0_c = [[1.0, 0.0], [0.0, 1.0]]
    s1_c = [[4.0, 0.0], [0.0, 1.0]]
    c_mat = [[0.0, 0.5], [-0.5, 0.0]]
    c_t = ns["_mat_t"](c_mat)
    schur = ns["_mat_add"](s1_c, ns["_mat_mul"](c_t, c_mat), -1.0)
    assert schur[0][0] > 0 and schur[1][1] > 0

    def _corr_drift(t: float) -> list[list[float]]:
        vt = [[((1.0 - t) ** 2) * s0_c[i][j] + (t ** 2) * s1_c[i][j]
               + t * (1.0 - t) * (c_mat[i][j] + c_t[i][j]) for j in range(2)] for i in range(2)]
        num = [[-(1.0 - t) * s0_c[i][j] + t * s1_c[i][j]
                + (1.0 - t) * c_t[i][j] - t * c_mat[i][j] for j in range(2)] for i in range(2)]
        return ns["_mat_mul"](num, ns["_mat_inv"](vt))

    a0_c, a1_c = _corr_drift(0.0), _corr_drift(1.0)
    comm_2d = ns["_mat_add"](ns["_mat_mul"](a0_c, a1_c), ns["_mat_mul"](a1_c, a0_c), -1.0)
    assert abs(comm_2d[0][0] - 3.0 / 16.0) < 1e-12 and abs(comm_2d[1][1] + 3.0 / 16.0) < 1e-12
    assert comm_norm_7001 > 1.0, "expected non-commuting endpoint covariances"
    assert max_norm_drift_comm < 1e-11, f"expected commuting drift for independent endpoints: {max_norm_drift_comm}"
    assert max_lyapunov_residual < 1e-11, f"Lyapunov identity failed: {max_lyapunov_residual}"
    assert rk4_err_7001["sym_whitened"] < 1e-6, f"256-step RK4 reference inaccurate: {rk4_err_7001}"
    return {
        "scientific_classification": "NONCOMMUTING_ENDPOINT_COVARIANCES_COMMUTING_DRIFT_GENERALIZED_SPECTRAL_BRIDGE",
        "commutator_frobenius_norm": round(comm_norm_7001, 6),
        "max_normalized_drift_commutator_3seeds": max_norm_drift_comm,
        "max_analytic_vs_rk4_256_cov_diff_3seeds": max_exact_vs_rk4_phi,
        "max_lyapunov_residual": max_lyapunov_residual,
        "rk4_256step_sym_whitened_error": rk4_err_7001["sym_whitened"],
        "rk4_256step_frobenius_error": rk4_err_7001["frobenius"],
        "correlated_2d_noncommuting_drift_diag": [round(comm_2d[0][0], 6), round(comm_2d[1][1], 6)],
    }


def same_sample_diagnostic(regime: str, seeds: tuple[int, ...], candidate: dict[str, str],
                           *, nfe: int = 16, draws: int = 4) -> dict[str, Any]:
    """Evaluate BOTH symmetric whitened & Frobenius errors on the EXACT SAME samples and trajectories (F76)."""
    ns = _load_math_ns()
    out: dict[str, Any] = {}
    per_seed_sw: list[tuple[float, float]] = []
    per_seed_fr: list[tuple[float, float]] = []
    for seed in seeds:
        rng = random.Random(seed)
        b_sw, c_sw, b_fr, c_fr = [], [], [], []
        for _ in range(draws):
            s0, s1 = ns["_pair_covariances"](rng, 4, regime)
            cov_b = ns["_integrate_cov"](s0, s1, "midpoint", "uniform", nfe)
            cov_c = ns["_integrate_cov"](s0, s1, candidate["solver"], candidate["mesh"], nfe)
            mb, mc = ns["_metrics"](s1, cov_b), ns["_metrics"](s1, cov_c)
            b_sw.append(mb["sym_whitened"])
            c_sw.append(mc["sym_whitened"])
            b_fr.append(mb["frobenius"])
            c_fr.append(mc["frobenius"])
        per_seed_sw.append((math.fsum(b_sw) / draws, math.fsum(c_sw) / draws))
        per_seed_fr.append((math.fsum(b_fr) / draws, math.fsum(c_fr) / draws))
    for name, pairs in (("sym_whitened", per_seed_sw), ("frobenius", per_seed_fr)):
        base_vals = [b for b, _ in pairs]
        cand_vals = [c for _, c in pairs]
        diffs = [b - c for b, c in pairs]  # positive means candidate lowers error
        mean_base = statistics.fmean(base_vals)
        mean_cand = statistics.fmean(cand_vals)
        mean_diff = statistics.fmean(diffs)
        rel_diff = mean_diff / mean_base if mean_base > 0 else None
        out[name] = {
            "n_seeds": len(seeds), "nfe": nfe,
            "baseline_mean_error": mean_base, "candidate_mean_error": mean_cand,
            "paired_abs_diff_mean": mean_diff, "paired_abs_diff_min": min(diffs),
            "paired_abs_diff_max": max(diffs),
            "paired_abs_diff_stdev": statistics.stdev(diffs) if len(diffs) > 1 else 0.0,
            "relative_reduction_vs_baseline": rel_diff,
            "per_seed": [{"seed": s, "baseline": b, "candidate": c, "signed_diff": b - c}
                         for s, (b, c) in zip(seeds, pairs, strict=True)],
        }
    return out


def run_study(work: Path) -> dict[str, Any]:
    work = work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    ref_checks = verify_noncommuting_reference_checks()
    key = secrets.token_bytes(32)
    ledger = Ledger(work / "noncommuting_study.sqlite3")
    ledger.init("algorithm")
    campaigns = Campaigns(ledger)
    discovery = Discovery(ledger)

    question = ledger.question(
        "In non-commuting coupled 4D Gaussian Flow Matching (Sigma_0 Sigma_1 != Sigma_1 Sigma_0) at fixed NFE=16, "
        "does scalar trace-RMS variance-angle meshing transfer under symmetric whitened covariance error, "
        "or do non-commuting bimodal spectra reproduce the whitened vs Frobenius metric conflict?"
    )
    campaigns.set_question_visibility(question, key, Sensitivity.PUBLIC, reason="v0.7 bridge public study")
    h1 = ledger.hypothesis(
        question,
        "H1: Trace-RMS ratio angle midpoint reduces symmetric whitened covariance error on non-commuting 4D flows.",
        "Non-commuting bimodal spectra cause trace-RMS angle midpoint to worsen symmetric whitened error vs uniform.",
        "H2: Uniform midpoint or cosine midpoint dominates under symmetric whitened error at NFE=16.",
    )
    lit = discovery.literature(question, LiteratureEvidence(
        "https://arxiv.org/abs/2611.18542", "Becker et al. (Nov 2026), Elliptic Sampling / Zoloflow",
        "Analyzes condition-number-dependent Gaussian sampling schedules; synthetic non-commuting bridge tests "
        "coupled SPD transport under symmetric whitened vs Frobenius metrics.",
        "Establishes theory baseline and confirms synthetic Gaussian schedules alone do not claim novel VLA gains.",
    ))
    snap = discovery.source_snapshot(
        question, lit,
        b"Local analytic derivation (not verbatim quote): V_t=(1-t)^2 Sigma_0 + t^2 Sigma_1, A_t=0.5 V_t' V_t^{-1}, "
        b"satisfying exact Lyapunov ODE V_t'=A_t V_t + V_t A_t^T for non-commuting SPD Sigma_0, Sigma_1.",
        content_kind="ANALYTIC_DERIVATION",
    )
    discovery.compare_source(question, snap, "Lyapunov ODE V_t'=A_t V_t + V_t A_t^T",
                             "local-derivation-note", "Verified numerically to <1e-11 residual")

    deadline = int(time.time()) + 3600
    baseline_cfg = canonical({"solver": "midpoint", "mesh": "uniform"}).encode()
    rms_cfg = {"solver": "midpoint", "mesh": "rms_ratio_angle"}
    cos_cfg = {"solver": "midpoint", "mesh": "cosine"}

    def make_stage(name: str, regime: str, metric_mode: str, mc: MetricContract,
                   seeds: tuple[int, ...], purpose: DataPurpose, *, register_new_split: bool = True) -> tuple[str, str | None]:
        ds = canonical({"dim": 4, "nfe": 16, "draws": 4, "regime": regime,
                        "metric_mode": metric_mode, "stage": name}).encode()
        split_id = (
            campaigns.register_split(
                key, family=f"noncommuting-4d-{metric_mode}", split_name=name, dataset=ds, seeds=seeds,
                sample_ids=tuple(f"nc4d-{metric_mode}-{name}-{s}" for s in seeds),
                generator=digest(NONCOMMUTING_EVALUATOR), sealed=False, exposure_mode="OPEN_REPLAY",
            )
            if register_new_split else None
        )
        cid = campaigns.create(
            h1, Protocol(seeds, "min", 1e-4, -1e-4, 1, 20, 20),
            evaluator=NONCOMMUTING_EVALUATOR, dataset=ds, initial=baseline_cfg,
            key=key, budget_ms=60_000, deadline=deadline, sensitivity=Sensitivity.PUBLIC,
            data_purpose=purpose, metric=mc, split_id=split_id, reason=f"v0.7 bridge {name}",
        )
        return cid, split_id

    c_uni_sw, sp_uni_sw = make_stage("search-nc-unimodal-sw", "noncommuting_unimodal", "sym_whitened",
                                     METRIC_SYM_WHITENED, (701, 702, 703), DataPurpose.SEARCH)
    assert sp_uni_sw is not None
    c_bim_sw, _ = make_stage("search-nc-bimodal-sw", "noncommuting_bimodal", "sym_whitened",
                             METRIC_SYM_WHITENED, (801, 802, 803), DataPurpose.SEARCH)
    # Same seeds (801-803) secondary metric contrast: intentionally do NOT register as an independent split (F64/F76)
    c_bim_fr, _ = make_stage("search-nc-bimodal-fr", "noncommuting_bimodal", "frobenius",
                             METRIC_FROBENIUS, (801, 802, 803), DataPurpose.SEARCH, register_new_split=False)
    c_val_sw, _ = make_stage("val-nc-bimodal-sw", "noncommuting_bimodal", "sym_whitened",
                             METRIC_SYM_WHITENED, (901, 902, 903, 904), DataPurpose.VALIDATION)

    def run_inbox_step(camp_id: str, task: str, fidelity: str, cand: dict[str, str],
                       mc: MetricContract) -> dict[str, Any]:
        brief = agent_api.public_brief(ledger, camp_id)
        val = ValidationContract(mc.name, 1e-4, -1e-4, unit=mc.unit, direction=mc.direction, aggregation=mc.aggregation)
        in_plan = agent_api.propose_plan(ledger, question,
                                         ResearchPlan(h1, task, "paired error", fidelity, 0.85, 0.9, 20_000),
                                         validation=val)
        in_cand = agent_api.propose_candidate(ledger, camp_id, canonical(cand).encode(), task,
                                              expected=brief["incumbent"],
                                              expected_revision=brief["incumbent_revision"])
        plan_id = campaigns.accept_agent_proposal(in_plan["id"], key, reason=f"approve {task}",
                                                  public_note="approved for bridge evaluation")["accepted_id"]
        trial_id = campaigns.accept_agent_proposal(in_cand["id"], key, reason=f"approve {task}",
                                                   public_note="approved for bridge evaluation")["accepted_id"]
        discovery.bind_trial(question, plan_id, trial_id)
        res = execute(campaigns, trial_id, "v07-bridge", key, digest(NONCOMMUTING_EVALUATOR))
        obs_id = discovery.observe_run(question, trial_id, res["run"], key, task)
        obs = next(r for r in discovery.records(question) if r["id"] == obs_id)
        eff = obs["signed_effect"]
        verdict = ("SUPPORTS" if eff["min"] >= 1e-4 else "OPPOSES" if eff["max"] <= -1e-4 else "INCONCLUSIVE")
        ass_id = discovery.assess(question, plan_id, verdict, f"{task}: mean={eff['mean']:.6f}", [obs_id])
        campaigns.publish_public_feedback(trial_id, res["run"], key)
        return {"task": task, "metric": mc.name, "candidate": cand, "trial": trial_id, "run": res["run"],
                "verdict": verdict, "signed_effect": eff, "assessment": ass_id}

    r_uni = run_inbox_step(c_uni_sw, "Non-commuting unimodal RMS-angle (sym_whitened)", "pilot",
                           rms_cfg, METRIC_SYM_WHITENED)
    prop_h1 = discovery.proposition(question, EmpiricalProposition(
        h1, METRIC_SYM_WHITENED.name, METRIC_SYM_WHITENED.unit, METRIC_SYM_WHITENED.direction,
        METRIC_SYM_WHITENED.aggregation, "all_tested_paired_seeds", digest(baseline_cfg),
        digest(canonical(rms_cfg).encode()), (sp_uni_sw,), 1e-4,
        ("4d_noncommuting_gaussian", "unimodal", "nfe_16"),
    ), [r_uni["assessment"]], [])
    claim_h1 = discovery.claim(
        question, "v07-bridge", "Trace-RMS angle midpoint lowers symmetric whitened error on non-commuting 4D flows.",
        "4D non-commuting Gaussian flows at NFE=16", [r_uni["assessment"]], [],
        proposition=prop_h1, author_session="v07-author",
    )

    # Same seeds (801-803) evaluated under BOTH symmetric whitened and Frobenius contracts!
    r_bim_sw = run_inbox_step(c_bim_sw, "Non-commuting bimodal RMS-angle (sym_whitened)", "counterexample",
                              rms_cfg, METRIC_SYM_WHITENED)
    r_bim_fr = run_inbox_step(c_bim_fr, "Non-commuting bimodal RMS-angle (frobenius same seeds)", "pilot",
                              rms_cfg, METRIC_FROBENIUS)
    same_sample_bimodal = same_sample_diagnostic("noncommuting_bimodal", (801, 802, 803), rms_cfg)

    ce_id = None
    revised_id = None
    if r_bim_sw["verdict"] == "OPPOSES":
        ce_id = discovery.counterexample(question, claim_h1, r_bim_sw["assessment"],
                                         "Non-commuting 4D bimodal spectra under symmetric whitened error")
        prop_rev = discovery.proposition(question, EmpiricalProposition(
            h1, METRIC_SYM_WHITENED.name, METRIC_SYM_WHITENED.unit, METRIC_SYM_WHITENED.direction,
            METRIC_SYM_WHITENED.aggregation, "all_tested_paired_seeds", digest(baseline_cfg),
            digest(canonical(rms_cfg).encode()), (sp_uni_sw,), 1e-4,
            ("4d_noncommuting_gaussian", "unimodal", "nfe_16"),
            excluded_conditions=("noncommuting_bimodal_sym_whitened",),
        ), [r_uni["assessment"]], [r_bim_sw["assessment"]])
        revised_id = discovery.claim(
            question, "v07-bridge",
            "Trace-RMS angle midpoint improved unimodal non-commuting 4D flows but FAILED on bimodal "
            "non-commuting 4D spectra under symmetric whitened error (even on identical seeds where Frobenius improved).",
            "Unimodal non-commuting 4D flows only; excludes bimodal non-commuting spectra",
            [r_uni["assessment"]], [r_bim_sw["assessment"]], proposition=prop_rev,
            excluded_conditions=("noncommuting_bimodal_sym_whitened",), author_session="v07-author",
        )
        discovery.revise_claim(question, claim_h1, revised_id, ce_id,
                               "Excluded non-commuting bimodal regime after symmetric whitened counterexample")

    # Result-driven validation follow-up: cosine midpoint on unseen bimodal validation seeds
    r_val_cos = run_inbox_step(c_val_sw, "Non-commuting bimodal cosine validation (sym_whitened)", "validation",
                               cos_cfg, METRIC_SYM_WHITENED)

    pub_pkg = work / "bridge-public-package"
    exp = export_research_package(
        ledger, question, pub_pkg, audience="public", public_only=True,
        package_mode="CHECKSUM_VERIFIED_PACKAGE", approve_public_metadata=True,
        replay_command="python examples/noncommuting_flow_study.py --work work/v07-bridge",
        formulas=("V_t = (1-t)^2 Sigma_0 + t^2 Sigma_1", "A_t = 0.5 V_t' V_t^{-1}",
                  "E_sym_whitened = ||Sigma_1^{-1/2} Sigma_hat Sigma_1^{-1/2} - I_d||_F / sqrt(d)"),
        repo_root=ROOT,
    )
    ver = verify_research_package(pub_pkg, expected_manifest_sha256=exp["manifest_sha256"])
    rep = replay_research_package(pub_pkg, expected_manifest_sha256=exp["manifest_sha256"])
    pstates = discovery.proposition_states(question)
    cstates = discovery.claim_states(question)

    # Explicit scientific & integrity assertions (F79)
    assert r_uni["verdict"] == "SUPPORTS", f"unexpected unimodal verdict: {r_uni}"
    assert r_bim_sw["verdict"] == "OPPOSES", f"unexpected bimodal sym_whitened verdict: {r_bim_sw}"
    assert r_bim_fr["verdict"] == "SUPPORTS", f"unexpected bimodal frobenius verdict: {r_bim_fr}"
    assert cstates[claim_h1]["status"] == "SUPERSEDED"
    assert pstates[prop_h1]["current_evidence_status"] == "CONTESTED"
    assert rep["capability"] == "SCORE_REPLAY_VERIFIED" and rep["observations_replayed"] == 4
    return {
        "study": "v0.7_generalized_spectral_4d_gaussian_bridge",
        "study_status": "NONCOMMUTING_ENDPOINT_COVARIANCES_COMMUTING_DRIFT_GENERALIZED_SPECTRAL_BRIDGE",
        "learned_vla_adoption_status": "BLOCKED_NO_LOCAL_LEARNED_CHECKPOINT_OR_CLUSTER_VPN",
        "reference_checks": ref_checks,
        "h1_unimodal_sym_whitened": r_uni,
        "h1_bimodal_sym_whitened": r_bim_sw,
        "h1_bimodal_frobenius_same_seeds": r_bim_fr,
        "same_sample_bimodal_801_803": same_sample_bimodal,
        "h1_counterexample": ce_id,
        "h1_original_claim_state": cstates[claim_h1],
        "h1_revised_claim_state": None if revised_id is None else cstates[revised_id],
        "h1_proposition_state": pstates[prop_h1],
        "val_cosine_sym_whitened": r_val_cos,
        "package_verified": ver,
        "package_replay": rep,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run_study(args.work), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
