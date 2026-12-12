# Gemini Handover — `RAWCLICRecoveryModel`

**Last updated:** 2026-12-12 07:22 CET  
**Repository:** `MattRoess/RAWCLICRecoveryModel` (`main`, **PUBLIC** on GitHub)  
**Decision locked by Matthias (`2026-12-12`):** **Option A — ONE unified recovery model (`RAWCLICRecoveryModel`)** for all products. Do **not** maintain duplicated copies of `src/` or `stages/` inside product-specific repositories such as `RAWCLICHeatPumps`.

> **CRITICAL DATA CONFIDENTIALITY RULE (Matthias, 2026-12-12):**  
> All heat pump data under `/Users/rm/Documents/GitHub/RAWCLICHeatPumpData/` is **UNPUBLISHED**. `MattRoess/RAWCLICRecoveryModel` is a **PUBLIC** GitHub repository — **by all means NEVER commit or push any unpublished heat pump data (composition, inflows, TCs, or outputs) to GitHub.** `.gitignore` now explicitly ignores `data/raw/` and `data/heat_pump*/`. Also never add unpublished heat-pump TCs into a tracked `data/database/` file on a public repo without explicit approval / separating private vs. public DB overlays.

---

## 1. What Was Investigated & Completed (`2026-12-12`)

### A. External GitHub & Upstream Investigations
1. **Upstream `FutuRaM-Project/FutuRaM-Recovery-Model` (`main_recovery_model`, commits `2026-10-09`–`2026-10-13`, latest `24716be` by Harmjan de Vries):**
   - Added **MIT License** (`Copyright (c) 2026 FutuRaM Project`, commit `3a8e730`) — resolves the open licensing question for `src/recovery_model_LA.py`, `src/recovery_model_optimized.py`, and `data/reference/basic_test/`.
   - Published 4-page Zenodo technical report (`2026-10-13`, CC BY 4.0): de Vries et al. (2026), *The FutuRaM Recovery Model: A Hierarchical Material Flow Analysis Framework for Estimating Secondary Raw Material Recovery*, https://doi.org/10.5281/zenodo.23342083 (version `10.5281/zenodo.23342084`). Equations match our local model 100%.
   - Converted `doc/User guide.docx` → `doc/User guide.md` (same `21-11-2024` CSV spec).
   - Upstream code still retains all major defects fixed in our `documentation/DEFECTS.md` (§1.2, §1.3, §2.1, §2.2, §2.5, §2.6) — **never overwrite local engines with upstream**. Only the duplicate-row guard idea was adopted (implemented loudly as an `ERROR` rather than upstream's silent `.drop_duplicates()`).
2. **`MattRoess/RAWCLICHeatPumps` (`main` at `06cbdd0`, `2026-12-11` by Biborka Boga):**
   - Verified that Biborka copied a mismatched, pre-`2026-10-08` snapshot of `RAWCLICRecoveryModel/src/` alongside `2026-10-09` `stages/` into `RAWCLICHeatPumps` on `2026-12-07`, then added heat-pump workflow changes (`2026-12-09`, `2026-12-11`) plus two genuinely useful engine/platform fixes (`_key_depth` in `src/validate_inputs.py`, Windows/`os.chdir(root)` in `src/bootstrap.py`).
   - Matthias deleted the local `RAWCLICHeatPumps` folder and chose **Option A** (single engine in `RAWCLICRecoveryModel`).

### B. Code, Database & Documentation Changes Implemented in `RAWCLICRecoveryModel`
1. **Engine & Validation Consolidation (Phase 1):**
   - `src/validate_inputs.py`: ported `_key_depth()` (fixes `_what_reaches()` and `_check_nothing_strands()` for `product -> material` and same-layer `component -> component` / `material -> material` refining TCs, matching `src/process_join.py`); added `_check_no_duplicates()` refusing duplicate key rows in `inputs.csv`, `composition.csv`, and `TCs`.
   - `src/bootstrap.py` & `99_check_all.py`: added Windows `.venv\Scripts\python.exe` + `subprocess.call` support and `os.chdir(root)` so scripts work reliably from any IDE working directory on macOS and Windows.
   - `src/recovery_model_LA.py`, `src/recovery_model_optimized.py`, `README.md`, `documentation/README.md`: added FutuRaM Project MIT License attribution (`Copyright (c) 2026 FutuRaM Project`) **strictly restricted to the original upstream recovery-model solver portions** of `src/recovery_model_LA.py`, `src/recovery_model_optimized.py`, and `data/reference/basic_test/` only — explicitly stating that all other code, stages, Monte Carlo modules, database, tools, tests, and Empa modifications are exclusively `Copyright © 2026 Empa, Matthias Roesslein` (CC BY 4.0); also cited Zenodo DOI `10.5281/zenodo.23342083`.
   - Matthias confirmed (`2026-12-12`): (1) he has the simplified composition dataset, (2) no modifications in `../RAWCLICMaterials/` unless an error is found (report first), and (3) MIT license strictly restricted to the pure upstream recovery model solver code only.
2. **Common Process, Material & TC Database (Phase 2):**
   - `src/recovery_db.py`: canonical schema, metals-first classifier (`classify_material`), transparent status classifier (`classify_status`), case harvester (`harvest_cases`, reading `../RAWCLICMaterials/` strictly read-only), CSV + Excel writer/reader (`write_database`, `read_database`), and safe 3-level auto-fill (`fill_case_from_db` — preserves manual overrides, never auto-fills placeholders, refuses ambiguous conflicts, standardizes `case.xlsx` column order).
   - `tools/build_recovery_db.py`: builds/refreshes `data/database/{materials.csv, processes.csv, transfer_coefficients.csv, recovery_database.xlsx}`.
   - `tools/fill_case_from_db.py`: populates blank TCs in any product's `case.xlsx` from `data/database/` (`--dry-run`, `--overwrite`, `--variant=...`).
   - Generated initial seeded database under `data/database/` from all 8 active cases + `../RAWCLICMaterials/`:
     - `materials.csv`: **3,344 rows** (3,340 metals/alloys/assemblies strictly first; 4 non-metals/rest last)
     - `processes.csv`: **31 canonical processes**
     - `transfer_coefficients.csv`: **1,060 rows** (`422` literature, `272` estimated, `84` rule_fixed, `282` placeholder)
   - `documentation/DESIGN_recovery_database.md`: full architecture & usage guide.
3. **Verification (`tests/test_recovery_db.py` + `99_check_all.py --code`):**
   - Added 5 tests in `tests/test_recovery_db.py` covering `_key_depth` (end-to-end simplified heat-pump multi-stage `product -> component -> material -> material` refining in both `RecoveryModelOptimized` and `RecoveryModelLA` with `< 1e-12` mass balance), duplicate-row rejection, Windows/POSIX bootstrap, metals-first DB ordering & physical `[0, 1]` bounds, and end-to-end `fill_case_from_db` (L1/L3 matching, manual override preservation, placeholder exclusion, ambiguity refusal).
   - Full `99_check_all.py --code`: **8 of 8 test suites passed (173 tests, 0 failures)**.

---

## 2. Immediate Next Steps (Pick Up Here Next Session)

### Step A — Plug In & Run the Simplified Heat Pump Dataset Locally (Phase 3, Immediate Priority)
1. **Verified local source of unpublished heat-pump data (NEVER push to GitHub):**
   - `/Users/rm/Documents/GitHub/RAWCLICHeatPumpData/RAWCLICHeatPumps/data/raw/scenario_1_simplified/input_data/`:
     - `inputs.csv` (`1,188` rows, `2005`–`2070`, `18` products `HP010101`–`HP020205`, `Unit = kg`)
     - `composition.csv` (`20,731` rows, `Stock/ID`, `Layer 1`–`Layer 4`, `Value`, `Year`)
     - `case.xlsx` (`13` processes, `127` TC rows — all filled, `0` blanks)
   - Supporting files in the same tree: `data/settings/process_levels.xlsx`, `data/composition/RAWCLIC_HP_consolidated_data_V2_corrected.xlsx`, `data/raw/heat_pump_composition/RAWCLIC_HP_consolidated_data_V2.xlsx`, plus `scenario_1_extensive` and `scenario_2` `case.xlsx`.
2. **Immediate read-only validation result under consolidated `RAWCLICRecoveryModel` (`src/validate_inputs.py`):**
   - `0` duplicate errors, `0` composition errors.
   - **Only 1 blocking `ERROR`:** `2 resource(s) reach F2-3 and no coefficient moves them on: hpHousingMountingsAndInsulations/carbonSteel, hpHousingMountingsAndInsulations/steelAndSteelAlloys` — add those 2 outgoing material TC splits from `F2-3`.
   - `2 WARNING`s: `Refrigerant` appears in `TCs` (6 input-key / 10 target-key rows) but not in `composition.csv` (inert rows).
3. Copy `scenario_1_simplified` locally into gitignored `data/heat_pump_scenario_1_simplified/input_data/` (confirming `git status` shows **zero** untracked heat-pump files!), fix the 2 stranded steel TC entries at `F2-3`, run `stages/01_check_inputs.py → 02_run_model.py → 03_run_monte_carlo.py`, and verify mass balance to `< 1e-12`.
4. Keep unpublished heat-pump TCs strictly in a local/gitignored overlay (or switch repo visibility / separate private DB) — never push unpublished TCs to public `data/database/`.
5. Upgrade `tools/make_skeleton.py` (or add a clean companion generator) to absorb the product-agnostic conveniences from `RAWCLICHeatPumps`:
   - `inputs_allowed` (allowing `Input_layer == keyed_at` for same-layer refining),
   - `left_by_a_level_change` stale-row detector,
   - clean support for simple-tier local CSV/Excel inflow + composition alongside full 200k-draw upstream `.npy` exports via the same `case.xlsx` `source` sheet.

### Step B — Full Verification & Statistical / Figure Audit (Phase 4, Before Production/Manuscript Results)
Before trusting results from the full ("much better") 200,000-draw models (e.g., `RAWCLICHeatPumpComposition` / `RAWCLICStockAndFlow`), run a complete **Monte Carlo & statistical audit** and connect `../StatisticalTests` + `../FigureTests`:
1. Full-distribution sampler verification (`src/sampling.py`: PIT + Anderson–Darling $A^2$, Cramér–von Mises $\omega^2$, $W_1$, TOST, FDR control) and `sum_to_one = 'condition'` simplex conditioning audit.
2. PRNG upgrade/audit (`SeedSequence` + `PCG64DXSM`, multi-stream independence across the 5 battery cases where shared coefficient names currently correlate at `1.000`).
3. MCSE on reported quantiles (`P2.5`, `P50`, `P97.5`), split-half convergence (`W1 / IQR`), and copula/tail-dependence robustness.
4. Modern Global Sensitivity Analysis suite (PRCC/SRRC, Rank-Sobol $S_1$, Chatterjee $\xi_n$, Borgonovo $W_1$, $R^2$-HSIC, Shapley effects) beyond legacy `sensitivity.png`.
5. `../FigureTests` compliance (Luciole font, USWDS Grade 60 palette, A4 layout, plain English, regular-weight titles) + visual inspection of every saved PNG.

### Step C — Open Housekeeping Items (Confirm With Matthias Before Changing)
- Decide fate of `MattRoess/RAWCLICHeatPumps` on GitHub (archive or strip duplicated stale `src/`/`stages/` so only heat-pump data/notes remain, preventing future divergence).
- Replace/fill the `282` placeholder TC rows flagged in `data/database/transfer_coefficients.csv` (from `bev_electronics_*` and battery `own` 2030).
- Decide whether to retire legacy `data/battery` and pre-Oct-12 `figures/combined/S1..S3/*.png`.
- Remember: **never modify raw data (`../RAWCLICMaterials/`, `data/raw/`) or commit/push without Matthias's explicit approval.**
