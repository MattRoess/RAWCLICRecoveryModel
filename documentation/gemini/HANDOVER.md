# Gemini Handover — `RAWCLICRecoveryModel`

**Last updated:** 2026-12-12 12:30 CET  
**Repository:** `MattRoess/RAWCLICRecoveryModel` (`main`, **PUBLIC** on GitHub)  
**Decision locked by Matthias (`2026-12-12`):** **Option A — ONE unified, zero-hardcoding recovery model (`RAWCLICRecoveryModel`)** for all products, backed by ONE common database (`data/database/`) with UNEP (2013) Metal Wheel integration and a strictly local gitignored overlay (`data/raw/database_local/`) for unpublished datasets.

> **CRITICAL DATA CONFIDENTIALITY RULE (Matthias, 2026-12-12):**  
> All heat pump data under `/Users/rm/Documents/GitHub/RAWCLICHeatPumpData/` is **UNPUBLISHED**. `MattRoess/RAWCLICRecoveryModel` is a **PUBLIC** GitHub repository — **by all means NEVER commit or push any unpublished heat pump data (composition, inflows, TCs, local DB overlays, or outputs) to GitHub.** `.gitignore` explicitly ignores `data/raw/`, `data/heat_pump*/`, and `figures/`, and `tools/build_recovery_db.py` explicitly refuses private paths for public builds.

---

## 1. Completed Work — Phases 1 through 4 (`2026-12-12`)

### Phase 1 + Metal Wheel & `tc_type` Architecture
- **Zero-hardcoding unified engine:** Removed hardcoded domain vocabularies across `src/params_schema.py`, `src/recovery_db.py`, `src/plot_*.py`, `tools/*.py`, and `05_combine_cases.py`. All materials, rules, processes, translations, Metal Wheel physics, and study presets are loaded from editable tables in `data/database/` (+ optional gitignored `--local-db=...` overlay).
- **7-table common database (`data/database/` + synchronized `recovery_database.xlsx`, stray iCloud duplicate `recovery_database 2.xlsx` deleted):**
  - `material_rules.csv` (155 rules, metals/alloys strictly first; regex/word guards prevent `nonferrous`/`sorting`/`environment` collisions)
  - `materials.csv` (3,344 rows: 3,340 metals/alloys/assemblies first, 4 non-metals/rest last; seeded read-only from `../RAWCLICMaterials/` + public cases)
  - `processes.csv` (31 canonical processes; 10 linked to Metal Wheel `carrier_system`)
  - **`metal_wheel.csv`** (**191 rows across 10 carrier-metal systems**: `Fe_steel`, `Cu_smelting`, `Al_remelting`, `Zn_smelting`, `Pb_smelting`, `Ni_Co_smelting`, `Sn_smelting`, `Mg_remelting`, `REE_magnet`, `Battery_hydromet`; strictly peer-reviewed citations: UNEP 2013, Reuter et al. 2019, Nakajima et al. 2010/2011)
  - `transfer_coefficients.csv` (1,060 rows; standardized column order **`value, value_min, value_max`**; **`tc_type`**: `loss=524, routing=296, recovery=240`)
  - `translations.csv` (183 editable display labels; manual edits preserved)
  - `studies.csv` (4 study presets)
- **End-to-end `tc_type` & Metal Wheel integration:**
  - `src/recovery_model_optimized.py` preserves `tc_type` through the solver; `src/validate_inputs.py` validates `tc_type` (`recovery`, `retention`, `routing`, `loss`) and emits `WARNING [MW]` for Ring-4 violations, alloy-retention mismatches, and high-risk tramp elements (e.g., Cu/Sn into Fe steel, Fe into Al remelting).
  - `tools/fill_case_from_db.py --metal-wheel-zeros` and `tools/make_skeleton.py --with-tc-type --metal-wheel` automatically tag `tc_type` and populate unambiguous Ring-4 thermodynamic zeros without overriding literature/measured values.
  - `src/report.py` separates `separately recovered` vs `retained in alloy` on `Recovered`, adds `tc type` to `Contributions`, and writes the new **`Material fate`** sheet with exact leaf-row mass closure (`< 1e-12`).
- **Licence boundary preserved:** MIT attribution strictly restricted to unmodified upstream FutuRaM solver portions (`src/recovery_model_LA.py`, `src/recovery_model_optimized.py`, `data/reference/basic_test/`); all Empa modules carry `Copyright © 2026 Empa, Matthias Roesslein` (CC BY 4.0).

### Phase 2 — Monte Carlo Defect Fixes, MCSE, Modern GSA & Statistical V&V
- **Fixed all 5 sampling/MC defects in `src/sampling.py` and `src/monte_carlo.py`:**
  1. `is_residual_mask()` replaces `.astype(bool)` (which previously treated `'0'`/`'False'` strings as truthy).
  2. `triangular_density()` left-corner branch fixed (`falling = (x >= mode) & (x <= high) & (high > mode)`).
  3. `condition_on_sum()` replaced SIR systematic resampling with **per-group vectorized exact rejection sampling** (`PCG64DXSM`, canonical row ordering → bit-for-bit row-order invariant). Verified live on `data/tractionmotor` (`N = 10,000`, 37 conditioned groups):
     - Max adjacent duplicate rate: **`33.2% → 0.000%`** (median `14.9% → 0.000%`)
     - Max `|lag-1 autocorrelation|`: **`0.338 → 0.0222`**
     - Worst acceptance rate: **`51.09%`**
  4. `solve_draws()` aggregates `negative_residuals`, `clamped`, and `min(worst_ess)` across all years, handles varying TC row counts per year, stores `tc_year` + memory-bounded `tc_values_by_year`, and fixes `Structure._initial_structure` contiguous depth check.
  5. `uniforms()` upgraded to `numpy.random.SeedSequence` + **`PCG64DXSM`** with O(1) `advance(start)` and epistemic/aleatory `scope`.
- **Created `src/sensitivity.py`:**
  - `mcse_mean`, `mcse_quantile` (Bahadur / Hall–Sheather order-statistic SE on `P2.5`, `P50`, `P97.5`), and `split_half_w1_iqr` convergence diagnostic (wired into `03_run_monte_carlo.py`, `Recovered` & `Overview` sheets, and `convergence.png`).
  - 6-metric given-data Global Sensitivity Analysis (GSA) suite: **PRCC / SRRC**, **Gamboa et al. (2022) Rank-Sobol `S1`**, **Chatterjee (2021) `ξ_n`** (+ exact asymptotic `p`-value & BH-FDR `q`), **Borgonovo et al. (2024) GMD-normalized `W1`** (1,024-point quantile integral for `N > 4,000`), **Da Veiga (2021) rank-space Laplacian `R²-HSIC`**, and **Owen / Song / Iooss–Prieur Shapley variance allocation** summing to `R²` (wired into `Sensitivity (GSA)` sheet and `sensitivity.png`).
- **Created `tests/test_statistical_vv.py` (6/6 tests):** Full-distribution PIT + Anderson–Darling (`A²`), Cramér–von Mises (`ω²`), Wasserstein-1 (`W1`), TOST equivalence, BH-FDR control, exact piecewise-cubic CDF rejection verification across 4 seeds, row-order invariance, PRNG multi-stream independence (Spearman + Chatterjee `ξ_n` + FDR), MCSE/split-half `1/√N` scaling, and analytic GSA benchmark recovery.

### Phase 3 — Live End-to-End Verification
1. **`data/reference/template` (`200,000` draws):**
   - `01_check_inputs.py → 02_run_model.py → 03_run_monte_carlo.py` completed cleanly in 29 s.
   - 10-sheet `recovery_results.xlsx`: max `|rel residual| = 1.16e-16`; split-half `W1 / IQR` median `0.0034`, max `0.0083`.
   - Fixed pre-existing `np.atleast_2d` reshape bug in `figure_pdf_grid` for single-year multi-resource cases.
2. **Strictly Local, Gitignored Heat-Pump Simplified Run (`data/raw/` local copy + `data/raw/database_local/`):**
   - Staged read-only from the unpublished local heat-pump data directory (**raw source untouched**; strictly excluded by `.gitignore` and never committed).
   - Verified end-to-end across `01 → 02 → 03` (`10,000` draws, multi-decade horizon, 10-sheet workbook, Metal Wheel carrier-system links and `tc_type` accounting): max `|rel residual| = 1.71e-10`, split-half `W1 / IQR` median `0.0122`, max `0.0343`.
   - Validation also surfaced **6 structural source-data defects** in the read-only local simplified workbook (missing outgoing steel rows at the shredding step, non-closing smelter groups summing to `< 1.0`, a blank improved-TC cell, an inert refrigerant key mismatch against composition rows, a literal product-key mismatch in `TCs_improved`, and single-free-row constrained groups lacking `is_residual=1`). Exact row/sheet locations were reported privately to Matthias without modifying the raw source workbook.

### Phase 4 — `../FigureTests` v0.11.0 Publication-Quality Figures
- Bundled CC BY 4.0 Luciole fonts in `fonts/Luciole/` (`Luciole-Regular.ttf`, `Luciole-Bold.ttf`, `LICENSE.txt`).
- Upgraded `src/figure_style.py`, `src/plot_structure.py`, `src/plot_flows.py`, `src/plot_monte_carlo.py`, and `05_combine_cases.py`:
  - Luciole regular-weight titles (`>= 11 pt`), labels (`>= 9.5 pt`), ticks (`>= 9 pt`), uniform line widths, neutral greyscale ink tokens, CVD-safe USWDS Grade 60 palette (`#005ea2`, `#e69f00`, `#146947`, `#a72f10`, `#56b4e9`, `#cc79a7`), external bottom legends, exact Luciole cap-height alignment (`0.763` ratio + `0.107 * fs` Sankey optical centering), aligned rightmost terminal sink column on Sankeys, and exact mass-conservation closure for multi-parent Monte Carlo Sankey ribbons (fixing previously disconnected `6 refined` node).
  - **`../FigureTests` v0.11.0 audit result:** dropped from **824 faults** (17 template figures) to **0 faults across 50 audited figures** (24 single-year `template` + 26 multi-year figures).
  - Visually inspected saved PNGs (`structure.png`, `structure_coefficients.png`, `total.png`, `pdf_all.png`, `sensitivity.png`, `convergence.png`, `spread.png`, `mode_vs_mean.png`, `over_time.png`, `recovery_rate.png`).

### Unified `00` → `05` (+ `99`) Root Pipeline & Comprehensive User Guide (`2026-12-12`)
- Removed product-specific root scripts (`02_electronics.py`, `03_tractionmotors.py`, `04_batteries.py`) and retired `stages/`.
- Promoted all generic stages to the repository root in strict sequential order:
  - `00_parameters.py` (with new `run.study` table selector in `src/params_schema.py` loaded from `studies.csv` + optional `data/raw/database_local/studies.csv`)
  - `01_database_and_translations.py` (syncs public 7-table DB + optional private overlay and reports/fills blank TCs)
  - `02_check_inputs.py`
  - `03_run_model.py`
  - `04_run_monte_carlo.py`
  - `05_combine_cases.py`
  - `99_check_all.py`
- Created comprehensive **`documentation/USER_GUIDE.md`** (covering basics, Simple & Full-Upstream time-series Stock-and-Flow input requirements, 7-table DB + Metal Wheel, step-by-step `00` → `05` workflow, output interpretation, and extension roadmap) and updated `README.md` & `documentation/DESIGN_recovery_database.md`.

### Full Code Test Verification
- `99_check_all.py --code`: **9 of 9 test suites passed (183/183 tests, 0 failures)** — `test_generality` (40/40), `test_monte_carlo` (11/11), `test_recovery_db` (9/9), `test_regression` (48/48), `test_rest` (11/11), `test_sampling` (40/40), `test_stages` (6/6), `test_statistical_vv` (6/6), `test_units` (12/12).

---

## 2. Recommended Next Steps (Confirm With Matthias Before Starting)

1. **Finalize Simplified Heat Pump Model (strictly local/gitignored):**
   - Review the **6 structural source-data issues** in the local read-only simplified heat-pump workbook with Matthias and confirm exact metallurgical TCs for missing steel shredding splits, non-closing smelter groups, individual refrigerant keys, and `is_residual=1` slag/loss complements in `TCs_improved`.
   - Apply Metal Wheel `tc_type` tagging (`recovery` vs `retention` vs `loss`) across all heat-pump smelter steps (distinguishing alloy-retained Cr/Ni/Mn/Si/Mg from purified Cu/Au/Ag recovery and flagging Cu/Sn tramp risk into `Fe_steel`), then run a full `200,000`-draw production run locally and inspect `Material fate` + `Sensitivity (GSA)` outputs.
2. **Scale to Extensive Heat Pump Scenarios & Full Upstream 200,000-Draw Tier:**
   - Validate and run `scenario_1_extensive` and `scenario_2` (from read-only `../RAWCLICHeatPumpData/`) in gitignored local folders using the shared local overlay DB (`data/raw/database_local/`).
   - Connect `RAWCLICHeatPumpComposition` 200,000-draw upstream `.npy` exports (`input_mode = upstream`) once verified, and compare simple-tier vs. full-tier medians, 95% intervals, and GSA top drivers side-by-side.
3. **Portfolio Housekeeping (on Matthias's Go-Ahead):**
   - Archive or strip duplicated stale `src/`/`stages/` from `MattRoess/RAWCLICHeatPumps` on GitHub so only one recovery engine exists.
   - Replace the `282` placeholder TC rows flagged in public `data/database/transfer_coefficients.csv` as literature/plant data become available.
   - Optionally pin `../FigureTests` and `../StatisticalTests` checks directly into `99_check_all.py` once Matthias approves cross-repo pinning.
