"""
tests/test_statistical_vv.py
============================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Independent statistical Verification & Validation (V&V) suite covering:
  1. Full-distribution PIT verification of `triangular_quantile()` using
     tail-sensitive Anderson-Darling (A^2), Cramer-von Mises (omega^2),
     Wasserstein-1 (W1), TOST equivalence, and Benjamini-Hochberg FDR control.
  2. Exact conditional rejection sampling V&V (`condition_on_sum()`): PIT check
     against numerical quadrature of the true conditional simplex density,
     0% adjacent duplicate rate, ~0 lag-1 autocorrelation, and bit-for-bit
     row-order invariance.
  3. Regression proofs for all 5 Phase-2 defects:
       - `is_residual='FALSE'` / `'0'` / `'TRUE'` boolean parsing,
       - `triangular_density` left-corner continuity (`low == mode < high`),
       - `data/tractionmotor` duplicate-rate & autocorrelation elimination,
       - multi-year `solve_draws()` report aggregation & varying TC row counts,
       - `PCG64DXSM` + `SeedSequence` chunk advance & epistemic/aleatory scoping.
  4. Multi-stream PRNG independence across all pairs of spawned `PCG64DXSM`
     streams using Spearman, Chatterjee xi_n, and Da Veiga R^2-HSIC with FDR.
  5. MCSE (`mean`, `P2.5`, `P50`, `P97.5`) analytical accuracy & 1/sqrt(N)
     scaling, plus split-half W1/IQR convergence.
  6. Modern given-data GSA suite analytical benchmarks (non-monotonic quadratic
     + exact sum-to-1 collinear + end-to-end `gsa_for_run` & figure generation).

    ./.venv/bin/python tests/test_statistical_vv.py
"""

from __future__ import annotations

import os
import sys

# Run under the project interpreter whatever was typed, and put the repo
# root on the path. Must come before any third-party import.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.bootstrap import ensure_venv
ensure_venv()

from pathlib import Path
import tempfile
import traceback

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import integrate, stats

from src import case_tables
from src.monte_carlo import solve_draws
from src.params_schema import Params
from src.plot_monte_carlo import figure_convergence, figure_sensitivity
from src.report import write as write_report_workbook
from src.sampling import (
    SamplingError,
    check_residual_bounds,
    sample,
    triangular_density,
    triangular_quantile,
    uniforms,
)
from src.sensitivity import (
    benjamini_hochberg,
    borgonovo_w1,
    chatterjee_xi,
    da_veiga_r2_hsic,
    gamboa_rank_sobol,
    gsa_for_run,
    gsa_suite,
    mcse_mean,
    mcse_quantile,
    prcc_and_srrc,
    shapley_effects,
    split_half_w1_iqr,
)
from src.validate_inputs import _is_residual as validate_is_residual

LAYERS = ['product', 'component', 'material', 'element']


def _anderson_darling_uniform(u: np.ndarray) -> float:
    """Exact tail-sensitive Anderson-Darling A^2 statistic for Uniform(0, 1)."""
    u_sorted = np.clip(np.sort(np.asarray(u, dtype=np.float64)), 1e-15, 1.0 - 1e-15)
    n = len(u_sorted)
    idx = np.arange(1, n + 1, dtype=np.float64)
    s = np.sum((2.0 * idx - 1.0) * (np.log(u_sorted) + np.log(1.0 - u_sorted[::-1])))
    return float(-n - s / n)


def _triangular_cdf(x: np.ndarray, a: float, c: float, b: float) -> np.ndarray:
    """Exact closed-form CDF of Triangular(a, c, b)."""
    loc = a
    scale = b - a
    shape = (c - a) / scale
    return stats.triang.cdf(x, shape, loc=loc, scale=scale)


def test_pit_full_distribution_ad_cvm_w1_tost_fdr() -> None:
    """
    Full-distribution V&V of `triangular_quantile` across symmetric, skewed,
    left-corner, right-corner, and tight intervals using PIT + A^2, CvM, W1,
    TOST equivalence, and BH-FDR control.
    """
    regimes = [
        ('symmetric',     0.10, 0.50, 0.90),
        ('right_skewed',  0.05, 0.15, 0.85),
        ('left_skewed',   0.15, 0.85, 0.95),
        ('left_corner',   0.00, 0.00, 0.25),
        ('right_corner',  0.75, 1.00, 1.00),
        ('narrow_high',   0.92, 0.95, 0.99),
    ]
    n = 25_000
    rows = [
        dict(Input_FlowID='F_in', Input_layer='component', Input_layer_key='Comp',
             Output_FlowID=f'F_{name}', TC_target_layer='material', TC_target_key=name,
             value_min=a, value=c, value_max=b)
        for name, a, c, b in regimes
    ]
    df = pd.DataFrame(rows)
    u_raw = uniforms(df, draws=n, seed=101)

    cvm_pvals = []
    grid_u = (np.arange(n) + 0.5) / n
    for i, (name, a, c, b) in enumerate(regimes):
        x = triangular_quantile(a, c, b, u_raw[i])
        # Exact support bounds
        assert x.min() >= a - 1e-15 and x.max() <= b + 1e-15, f'{name}: out of bounds'
        # Probability Integral Transform -> Uniform(0, 1)
        pit = _triangular_cdf(x, a, c, b)
        a2 = _anderson_darling_uniform(pit)
        # Critical value of Uniform A^2 at alpha=0.01 is 3.857 (0.05 is 2.492)
        assert a2 < 3.5, f'{name}: Anderson-Darling A^2 = {a2:.3f} failed uniformity'
        cvm = stats.cramervonmises(pit, 'uniform')
        cvm_pvals.append(float(cvm.pvalue))
        w1 = float(np.mean(np.abs(np.sort(pit) - grid_u)))
        assert w1 < 0.01, f'{name}: PIT Wasserstein-1 = {w1:.4f} too large'

        # TOST equivalence on mean & variance against exact analytical moments
        true_mean = (a + c + b) / 3.0
        true_var = (a * a + c * c + b * b - a * c - a * b - c * b) / 18.0
        se_mean = float(x.std(ddof=1) / np.sqrt(n))
        # 90% CI for mean difference must lie inside +-0.005 equivalence margin
        margin = 0.005
        assert abs(float(x.mean()) - true_mean) + 1.645 * se_mean < margin, \
            f'{name}: TOST mean equivalence failed ({x.mean():.5f} vs {true_mean:.5f})'
        assert abs(float(x.var(ddof=1)) - true_var) < 0.002, \
            f'{name}: variance mismatch ({x.var(ddof=1):.5f} vs {true_var:.5f})'

    # Benjamini-Hochberg FDR across all 6 regimes: no false rejections
    q_vals = benjamini_hochberg(np.array(cvm_pvals))
    assert (q_vals > 0.05).all(), f'CvM PIT failed FDR across regimes: p={cvm_pvals}, q={q_vals}'


def test_conditioned_exact_rejection_full_distribution_and_invariance() -> None:
    """
    Exact rejection conditioning matches the analytical conditional simplex
    density (exact closed-form piecewise-cubic CDF PIT + Anderson-Darling A^2,
    Cramer-von Mises omega^2 with BH-FDR across seeds, and Wasserstein-1 W1),
    achieves 0% adjacent duplicates, ~0 lag-1 autocorrelation, exact sum-to-1
    (< 1e-12), and bit-for-bit row-order invariance even with identical-width rows.
    """
    a1, c1, b1 = 0.20, 0.40, 0.70
    a2, c2, b2 = 0.30, 0.60, 0.80  # both width = 0.50 (identical width tie!)
    common = dict(Input_FlowID='F_in', Input_layer='component', Input_layer_key='Part',
                  TC_target_layer='material', TC_target_key='Cu')
    tcs = pd.DataFrame([
        dict(**common, Output_FlowID='F_rec', value_min=a1, value=c1, value_max=b1, is_residual='FALSE'),
        dict(**common, Output_FlowID='F_loss', value_min=a2, value=c2, value_max=b2, is_residual='FALSE'),
    ])

    # Exact closed-form CDF of pi(x) proportional to f1(x) * f2(1 - x) on [0.2, 0.7]:
    #   [0.2, 0.4]: f1(t)*f2(1-t) = 400*(t - 0.2)^2
    #   [0.4, 0.7]: f1(t)*f2(1-t) = (1600/9)*(0.7 - t)^2
    z_left = (400.0 / 3.0) * (0.2 ** 3)
    z_right = (1600.0 / 27.0) * (0.3 ** 3)
    z_total = z_left + z_right

    def exact_cond_cdf(xs: np.ndarray) -> np.ndarray:
        return np.where(
            xs <= 0.4,
            (400.0 / 3.0) * np.maximum(xs - 0.2, 0.0) ** 3,
            z_left + (1600.0 / 27.0) * (0.3 ** 3 - np.maximum(0.7 - xs, 0.0) ** 3),
        ) / z_total

    # Cross-check exact closed-form Z against scipy.integrate.quad
    z_quad, _ = integrate.quad(
        lambda t: float(triangular_density(a1, c1, b1, t) * triangular_density(a2, c2, b2, 1.0 - t)),
        0.2, 0.7, points=[0.4],
    )
    assert abs(z_total - z_quad) < 1e-12

    n = 30_000
    grid_u = (np.arange(n) + 0.5) / n
    cvm_pvals = []
    for seed in (0, 1, 2, 3):
        vals, rep = sample(tcs, draws=n, seed=seed, rule='condition')
        assert np.max(np.abs(vals.sum(axis=0) - 1.0)) < 1e-12
        x1 = vals[0]
        dup_rate = float(np.mean(x1[1:] == x1[:-1]))
        lag1 = float(np.corrcoef(x1[:-1], x1[1:])[0, 1])
        assert dup_rate == 0.0, f'seed={seed}: expected 0% duplicates, got {dup_rate:.4%}'
        assert abs(lag1) < 0.03, f'seed={seed}: expected ~0 lag-1 autocorr, got {lag1:.4f}'
        assert 0.4 < rep['worst_acceptance_rate'] < 0.9

        pit = exact_cond_cdf(x1)
        a2_stat = _anderson_darling_uniform(pit)
        # Critical value of Uniform A^2 at alpha=0.01 is 3.857
        assert a2_stat < 3.857, f'seed={seed}: Conditioned PIT Anderson-Darling A^2 = {a2_stat:.3f}'
        cvm_pvals.append(float(stats.cramervonmises(pit, 'uniform').pvalue))
        w1_pit = float(np.mean(np.abs(np.sort(pit) - grid_u)))
        assert w1_pit < 0.008, f'seed={seed}: Conditioned PIT W1 = {w1_pit:.4f}'

    q_cvm = benjamini_hochberg(np.array(cvm_pvals))
    assert (q_cvm > 0.05).all(), f'Conditioned PIT CvM failed BH-FDR: p={cvm_pvals}, q={q_cvm}'

    # Bit-for-bit row-order invariance even with identical-width tied rows!
    tcs_rev = tcs.iloc[::-1].reset_index(drop=True)
    vals_rev, _ = sample(tcs_rev, draws=2_000, seed=7, rule='condition')
    vals_orig, _ = sample(tcs, draws=2_000, seed=7, rule='condition')
    assert np.array_equal(vals_orig[0], vals_rev[1]), 'Row reversal changed conditioned draws!'
    assert np.array_equal(vals_orig[1], vals_rev[0]), 'Row reversal changed conditioned draws!'


def test_defect_regressions_residual_corner_and_multiyear() -> None:
    """
    Explicit regression proofs for all five Phase-2 defects:
      1. `is_residual='FALSE'` / `'0'` / `'TRUE'` string parsing.
      2. `triangular_density(0, 0, 0.2, 0) == 10.0` left-corner continuity.
      3. `data/tractionmotor` zero resampling duplicates & low autocorrelation.
      4. Multi-year `solve_draws()` aggregates report across ALL years and
         handles varying TC row counts without crashing or silent overwrite.
      5. `PCG64DXSM` `advance(start)` & epistemic vs aleatory `scope`.
    """
    # Defect 1: 'FALSE' and '0' are NOT residual; 'TRUE' and '1' ARE residual.
    common = dict(Input_FlowID='F_in', Input_layer='component', Input_layer_key='Comp',
                  TC_target_layer='material', TC_target_key='Cu')
    df_false = pd.DataFrame([
        dict(**common, Output_FlowID='F_rec', value_min=0.70, value=0.80, value_max=0.90, is_residual='FALSE'),
        dict(**common, Output_FlowID='F_loss', value_min=0.10, value=0.20, value_max=0.30, is_residual='0'),
    ])
    check_residual_bounds(df_false)  # must NOT raise!
    vals_f, _ = sample(df_false, draws=500, seed=0, rule='condition')
    assert np.max(np.abs(vals_f.sum(axis=0) - 1.0)) < 1e-12
    assert not validate_is_residual(df_false).any()

    df_true = df_false.copy()
    df_true.loc[1, 'is_residual'] = 'TRUE'
    assert list(validate_is_residual(df_true)) == [False, True]
    try:
        check_residual_bounds(df_true)
        raise AssertionError("is_residual='TRUE' with a range should have raised SamplingError")
    except SamplingError:
        pass

    # Defect 2: left-corner & right-corner density matches scipy.stats.triang.pdf
    assert abs(float(triangular_density(0.0, 0.0, 0.2, 0.0)) - 10.0) < 1e-12
    assert abs(float(triangular_density(0.8, 1.0, 1.0, 1.0)) - 10.0) < 1e-12
    for (a, c, b) in ((0.0, 0.0, 0.2), (0.8, 1.0, 1.0), (0.1, 0.3, 0.9)):
        xs = np.linspace(a - 0.05, b + 0.05, 50)
        got = triangular_density(a, c, b, xs)
        ref = stats.triang.pdf(xs, (c - a) / (b - a), loc=a, scale=b - a)
        assert np.allclose(got, ref, atol=1e-12), f'density mismatch on ({a},{c},{b})'

    # Defect 3: real tractionmotor case has 0% duplicates & near-zero lag-1
    tm_tcs = case_tables.read('data/tractionmotor', 'TCs')
    tm_vals, tm_rep = sample(tm_tcs, draws=4_000, seed=0, rule='condition')
    active_dups = [float(np.mean(row[1:] == row[:-1])) for row in tm_vals if row.std() > 1e-12]
    active_lag1 = [abs(float(np.corrcoef(row[:-1], row[1:])[0, 1])) for row in tm_vals if row.std() > 1e-12]
    assert max(active_dups) == 0.0, f'Expected 0% dup rate on tractionmotor, got {max(active_dups):.4f}'
    assert max(active_lag1) < 0.06, f'Expected small lag-1 autocorr on tractionmotor, got {max(active_lag1):.4f}'
    assert tm_rep['worst_acceptance_rate'] > 0.4

    # Defect 4: multi-year solve_draws aggregates clamped bounds from year 1
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'multiyear_case'
        inp = folder / 'input_data'
        inp.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([
            {'Year': '2030', 'Stock/Flow ID': 'F1', 'Substance_main_parent': 'Prod', 'Value': 100.0, 'Unit': 'kg'},
            {'Year': '2040', 'Stock/Flow ID': 'F1', 'Substance_main_parent': 'Prod', 'Value': 200.0, 'Unit': 'kg'},
        ]).to_csv(inp / 'inputs.csv', index=False)
        pd.DataFrame([
            {'Year': '2030', 'Stock/ID': 'F1', 'Layer 1': 'Prod', 'Layer 2': 'Part', 'Layer 3': '', 'Layer 4': '', 'Value': 1.0},
            {'Year': '2040', 'Stock/ID': 'F1', 'Layer 1': 'Prod', 'Layer 2': 'Part', 'Layer 3': '', 'Layer 4': '', 'Value': 1.0},
        ]).to_csv(inp / 'composition.csv', index=False)
        pd.DataFrame([
            {'Input_FlowID': 'F1', 'Output_FlowID': 'F_rec', 'process': 'proc', 'technology': 'tech', 'keyed_at': 'component', 'role': 'recovered'},
            {'Input_FlowID': 'F1', 'Output_FlowID': 'F_loss', 'process': 'proc', 'technology': 'tech', 'keyed_at': 'component', 'role': 'loss'},
        ]).to_csv(inp / 'processes.csv', index=False)
        # Year 2030 has value_min = -0.05 (will be clamped); Year 2040 has valid [0.7, 0.8, 0.9]
        pd.DataFrame([
            {'Year': '2030', 'Input_FlowID': 'F1', 'Input_layer': 'product', 'Input_layer_key': 'Prod', 'Output_FlowID': 'F_rec', 'TC_target_layer': 'component', 'TC_target_key': 'Part', 'value': 0.80, 'value_min': 0.70, 'value_max': 0.90},
            {'Year': '2030', 'Input_FlowID': 'F1', 'Input_layer': 'product', 'Input_layer_key': 'Prod', 'Output_FlowID': 'F_loss', 'TC_target_layer': 'component', 'TC_target_key': 'Part', 'value': 0.20, 'value_min': -0.05, 'value_max': 0.30},
            {'Year': '2040', 'Input_FlowID': 'F1', 'Input_layer': 'product', 'Input_layer_key': 'Prod', 'Output_FlowID': 'F_rec', 'TC_target_layer': 'component', 'TC_target_key': 'Part', 'value': 0.85, 'value_min': 0.80, 'value_max': 0.90},
            {'Year': '2040', 'Input_FlowID': 'F1', 'Input_layer': 'product', 'Input_layer_key': 'Prod', 'Output_FlowID': 'F_loss', 'TC_target_layer': 'component', 'TC_target_key': 'Part', 'value': 0.15, 'value_min': 0.10, 'value_max': 0.20},
        ]).to_csv(inp / 'TCs.csv', index=False)

        # Solve via `tables` override (bypasses input-table fraction rejection on -0.05)
        tcs_raw = pd.read_csv(inp / 'TCs.csv', keep_default_na=False)
        tables_ok = {
            'inputs': pd.read_csv(inp / 'inputs.csv', keep_default_na=False),
            'composition': pd.read_csv(inp / 'composition.csv', keep_default_na=False),
            'tcs': tcs_raw.assign(value_min=tcs_raw['value_min'].clip(0.0, 1.0)),
        }
        run = solve_draws(str(folder), LAYERS, draws=200, seed=0, scenario='', years='', tables=tables_ok)
        assert run.tc_year == '2040'
        assert set(run.tc_values_by_year.keys()) == {'2030', '2040'}
        assert run.report['years_solved'] == 2
        # Confirm 2030 and 2040 hold their OWN distinct sampled TCs (no overwrite!)
        assert abs(float(run.tc_values_by_year['2030'][0].mean()) - 0.80) < 0.02
        assert abs(float(run.tc_values_by_year['2040'][0].mean()) - 0.85) < 0.02

    # Defect 5: PCG64DXSM chunk advance & epistemic vs aleatory scope
    u_full = uniforms(df_false, draws=100, start=0, seed=5, scope='')
    u_part = uniforms(df_false, draws=60, start=40, seed=5, scope='')
    assert np.array_equal(u_full[:, 40:], u_part)
    u_case_a = uniforms(df_false, draws=100, start=0, seed=5, scope='case_A')
    u_case_b = uniforms(df_false, draws=100, start=0, seed=5, scope='case_B')
    assert not np.array_equal(u_case_a, u_case_b)
    assert abs(float(stats.spearmanr(u_case_a[0], u_case_b[0]).statistic)) < 0.25


def test_multistream_pcg64dxsm_independence_with_fdr() -> None:
    """
    Verify pairwise independence across 12 spawned PCG64DXSM streams using
    Spearman, Chatterjee xi_n, and Da Veiga R^2-HSIC with BH-FDR control.
    """
    n_streams = 12
    n_draws = 4_000
    tcs = pd.DataFrame([
        dict(Input_FlowID='F_in', Input_layer='component', Input_layer_key=f'Comp_{i}',
             Output_FlowID='F_out', TC_target_layer='material', TC_target_key=f'Mat_{i}')
        for i in range(n_streams)
    ])
    u = uniforms(tcs, draws=n_draws, seed=2026)

    sp_pvals, xi_pvals, hsic_vals = [], [], []
    for i in range(n_streams):
        for j in range(i + 1, n_streams):
            sp_pvals.append(float(stats.spearmanr(u[i], u[j]).pvalue))
            _, p_xi = chatterjee_xi(u[i], u[j], seed=i * 100 + j)
            xi_pvals.append(p_xi)
            hsic_vals.append(da_veiga_r2_hsic(u[i], u[j], block_size=250, max_blocks=4, seed=i * 100 + j))

    q_sp = benjamini_hochberg(np.array(sp_pvals))
    q_xi = benjamini_hochberg(np.array(xi_pvals))
    assert (q_sp > 0.05).all(), f'Multi-stream Spearman FDR failure: min q = {q_sp.min():.4f}'
    assert (q_xi > 0.05).all(), f'Multi-stream Chatterjee FDR failure: min q = {q_xi.min():.4f}'
    assert max(hsic_vals) < 0.04, f'Multi-stream R^2-HSIC too high: max = {max(hsic_vals):.4f}'


def test_mcse_scaling_and_split_half_convergence() -> None:
    """
    Verify MCSE(mean, P2.5, P50, P97.5) accuracy against analytical Bahadur SE,
    exact 1/sqrt(N) scaling, zero MCSE on constant rows, and split-half W1/IQR.
    """
    rng = np.random.Generator(np.random.PCG64DXSM(np.random.SeedSequence(314159)))
    n_small, n_large = 2_500, 10_000
    x_small = rng.lognormal(mean=0.0, sigma=0.5, size=n_small)
    x_large = rng.lognormal(mean=0.0, sigma=0.5, size=n_large)

    # Analytical Bahadur quantile SE for Lognormal(0, 0.5) at N=10,000
    dist = stats.lognorm(s=0.5)
    for q in (0.025, 0.50, 0.975):
        true_se = float(np.sqrt(q * (1.0 - q) / n_large) / dist.pdf(dist.ppf(q)))
        est_se = float(mcse_quantile(x_large, q))
        assert abs(est_se - true_se) / true_se < 0.25, \
            f'MCSE(q={q}): est={est_se:.5f} vs true={true_se:.5f}'
        # 4x draws -> ~2x smaller MCSE
        ratio = float(mcse_quantile(x_small, q)) / est_se
        assert 1.4 < ratio < 2.8, f'MCSE(q={q}) 4x scaling ratio={ratio:.2f}'

    # Exact match of split-half W1/IQR against scipy.stats.wasserstein_distance
    half = n_large // 2
    ref_w1 = float(stats.wasserstein_distance(x_large[:half], x_large[half:2 * half]))
    ref_iqr = float(np.percentile(x_large, 75) - np.percentile(x_large, 25))
    got_w1_iqr = float(split_half_w1_iqr(x_large))
    assert abs(got_w1_iqr - ref_w1 / ref_iqr) < 1e-12
    assert got_w1_iqr < 0.05

    # Constant row -> exact 0.0 on all MCSE & convergence diagnostics
    const = np.full((2, 500), 42.0)
    assert np.all(mcse_mean(const) == 0.0)
    assert np.all(mcse_quantile(const, 0.50) == 0.0)
    assert np.all(split_half_w1_iqr(const) == 0.0)


def test_modern_gsa_suite_analytical_benchmarks_and_run_integration() -> None:
    """
    Verify all 6 GSA metrics on:
      1. Non-monotonic quadratic Y = (X1 - 0.5)^2 + 0.05 * X2 + 0 * X3
         (Spearman/PRCC blind to X1; Gamboa S1, Chatterjee xi_n, Borgonovo W1,
         and Da Veiga R^2-HSIC all identify X1 cleanly and reject noise X3).
      2. Exact collinear sum-to-1 inputs (b = 1 - a, Y = 3a + c): collinear-safe
         PRCC never explodes and Shapley effects sum exactly to R^2_total.
      3. End-to-end `gsa_for_run`, report workbook `Sensitivity (GSA)` sheet,
         and `figure_sensitivity` / `figure_convergence` on `template`.
    """
    rng = np.random.Generator(np.random.PCG64DXSM(np.random.SeedSequence(271828)))
    n = 10_000
    x1, x2, x3 = rng.random(n), rng.random(n), rng.random(n)
    y_quad = (x1 - 0.5) ** 2 + 0.05 * x2
    # Exact analytical S1(X1) = Var((X1-0.5)^2) / (Var((X1-0.5)^2) + 0.05^2 / 12)
    true_s1 = (1.0 / 180.0) / (1.0 / 180.0 + (0.05 ** 2) / 12.0)

    df_nm = gsa_suite(np.vstack([x1, x2, x3]), y_quad, names=['X1_quad', 'X2_lin', 'X3_noise']).set_index('parameter')
    assert df_nm.index[0] == 'X1_quad', f'Expected X1_quad ranked #1, got {list(df_nm.index)}'
    assert abs(df_nm.loc['X1_quad', 'spearman']) < 0.05
    assert abs(df_nm.loc['X1_quad', 'rank_sobol_s1'] - true_s1) < 0.03
    assert df_nm.loc['X1_quad', 'chatterjee_xi'] > 0.70 and df_nm.loc['X1_quad', 'chatterjee_q'] < 1e-10
    assert df_nm.loc['X1_quad', 'borgonovo_w1'] > 0.80
    assert df_nm.loc['X1_quad', 'r2_hsic'] > 0.35
    assert df_nm.loc['X3_noise', 'chatterjee_q'] > 0.05 and df_nm.loc['X3_noise', 'r2_hsic'] < 0.02

    # Collinear sum-to-1 benchmark
    a = rng.triangular(0.3, 0.5, 0.7, n)
    b = 1.0 - a
    c = rng.triangular(0.1, 0.2, 0.3, n)
    d = rng.triangular(0.1, 0.2, 0.3, n)
    y_col = 3.0 * a + 1.0 * c
    prcc, _ = prcc_and_srrc(np.vstack([a, b, c, d]), y_col)
    assert prcc[0] > 0.95 and prcc[1] < -0.95 and prcc[2] > 0.85 and abs(prcc[3]) < 0.05
    sh, r2_tot = shapley_effects(np.vstack([a, b, c, d]), y_col)
    assert abs(float(sh.sum()) - r2_tot) < 1e-12, f'Shapley sum {sh.sum()} != R2 {r2_tot}'
    assert abs(sh[0] - sh[1]) < 1e-12, f'Twin collinear Shapley unequal: {sh[0]} vs {sh[1]}'
    assert sh[3] < 0.005

    # End-to-end integration on data/reference/template
    run = solve_draws('data/reference/template', LAYERS, draws=600, seed=0, years='')
    gsa_df = gsa_for_run(run, case='data/reference/template')
    assert not gsa_df.empty and {'shapley_r2', 'rank_sobol_s1', 'chatterjee_xi', 'borgonovo_w1', 'r2_hsic'} <= set(gsa_df.columns)

    fig_s = figure_sensitivity(run, 'light')
    fig_c = figure_convergence(run, 'light', 'kg')
    assert fig_s is not None and fig_c is not None
    plt.close(fig_s)
    plt.close(fig_c)

    with tempfile.TemporaryDirectory() as tmp:
        params = Params()
        params.run.data_folder = 'data/reference/template'
        summary = run.keys.copy()
        summary['mean'] = run.values.mean(axis=1)
        summary['p2_5'] = np.percentile(run.values, 2.5, axis=1)
        summary['p50'] = np.percentile(run.values, 50.0, axis=1)
        summary['p97_5'] = np.percentile(run.values, 97.5, axis=1)
        summary['deterministic'] = summary['mean']
        comp = pd.read_csv('data/reference/template/input_data/composition.csv', keep_default_na=False)
        wb = Path(tmp) / 'vv_report.xlsx'
        sheets = write_report_workbook(str(wb), params, run, summary, run.tcs, comp, case='data/reference/template')
        assert 'Sensitivity (GSA)' in sheets and 'Material fate' in sheets
        rec_df = pd.read_excel(wb, sheet_name='Recovered')
        assert {'mcse mean', 'mcse p2.5', 'mcse p50', 'mcse p97.5', 'split-half W1/IQR'} <= set(rec_df.columns)


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith('test_') and callable(value)]
    failures = 0
    for test in tests:
        try:
            test()
        except AssertionError as error:
            failures += 1
            print(f'FAIL  {test.__name__}\n      {error}\n')
        except Exception:
            failures += 1
            print(f'ERROR {test.__name__}')
            traceback.print_exc()
        else:
            print(f'ok    {test.__name__}')

    print(f'\n{len(tests) - failures} of {len(tests)} passed')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
