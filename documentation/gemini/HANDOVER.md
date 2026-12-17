# Gemini Handover — `RAWCLICRecoveryModel`

**Last updated:** 2026-12-17 17:04 CET  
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

### Non-Coder Excel Control Panel (`params.xlsx`), Colour-Coded Provenance & Performance (`2026-12-12`)
- **Non-coder `params.xlsx` control panel (`src/params_io.py`, `src/params_schema.py`, `00_parameters.py`):**
  - `params.xlsx` now has 3 sheets: `Quick_Start` (3-step plain-English guide + colour legend + live study table), `parameters` (light-blue `#E8F2FA` editable `value` cells + format hints + Excel DataValidation dropdowns for `run.study`, `run.working_unit`, `figures.theme`, `monte_carlo.sum_to_one`, etc.), and hidden `_lists`.
  - `current()` automatically reads user edits saved in `params.xlsx` via `load_overrides()` (coercing `bool`, `int`, `float`, `tuple`, `dict` with plain-English `ParameterError` messages); `RECOVERY_PUBLIC_ONLY=1` ensures public commits never leak local overlay study names into tracked `params.xlsx`.
  - **Non-coder residual UX (`src/case_tables.py`, `src/sampling.py`, `src/mass_balance.py`, `src/validate_inputs.py`, `src/recovery_db.py`, `src/plot_structure.py`):**
    - `is_residual = 1` rows in `case.xlsx` and `recovery_database.xlsx` are shaded soft grey (`#ECEFF1`) and display **`auto (1 - others)`** in `value_min` / `value_max` (with genuine floats on numeric cells and an Excel header tooltip on `is_residual`), eliminating confusing empty gaps; `structure_coefficients.png` displays `[auto (1 − others)]`.
    - Added `detect_mirror_residuals()` in `src/sampling.py`: if a user leaves `is_residual` blank on a 2-output split and types exact mirror bounds (e.g., `[0.85, 0.90, 0.95]` + `[0.05, 0.10, 0.15]`), the model automatically derives the complement row as `1 - recovery` (preserving exact un-squared triangular uncertainty), while explicit `is_residual = 0 / FALSE` continues to invoke exact rejection conditioning (`f(x)^2`).
  - Collapsed wildcard rule spam in `src/tc_precedence.py` into 8 sample lines + summary count; `src/figure_style.py` auto-discovers `data/raw/database_local/` translations for private cases.
- **Colour-coded TC provenance & estimation basis (`src/recovery_db.py`, `data/database/`):**
  - Added `source_origin` (6 categories: `measured` `#D9F2E6`, `peer_reviewed_literature` `#DCEBF7`, `internet_source` `#D6F0F2`, `pure_estimate` `#FFE8CC`, `physical_rule` `#ECEFF1`, `placeholder` `#FADBD8`) and `estimation_method` (explaining how estimates were derived), rendered with colourblind-safe pastel fills + AutoFilter + Visual Colour Legend on `read_me` in `recovery_database.xlsx`.
  - Added European EN metal nomenclature rules (`^s[2345]\d{2}`, `^p[234]\d{2}`, `^d[cx]0?\d`, `^1\.4\d{3}`, `en ac`, `en ab`, `rareearth`) in `data/database/material_rules.csv` (`163` rules total) so EN structural/galvanised/pressure steels, cast aluminium alloys, and camelCase rare earths always sort strictly metals-first.
  - Public `transfer_coefficients.csv` (`1,060` rows): `peer_reviewed_literature=422`, `placeholder=282`, `pure_estimate=260`, `physical_rule=96`.
- **Zero-paging in-RAM streaming Monte Carlo (`src/monte_carlo.py`, `04_run_monte_carlo.py`, `src/report.py`):**
  - Removed silent multi-GB disk `np.memmap` paging completely; auto-detects physical RAM (`physical_ram_gb()`) and enforces a hard `0.65 * RAM` zero-paging ceiling (`MemoryBudgetExceeded` raised before allocating if a run cannot fit strictly in RAM).
  - Added single-sort row-batched `summarise_block()` (`<= 32 MB` peak RAM, replacing 28 full-array passes in `04_run_monte_carlo.py`).
  - Added automatic **in-RAM streaming product-collapsed mode**: multi-product cases whose full `(total_rows, draws)` array would exceed RAM automatically evaluate one year and small product batch (`<= 0.6 GB`) at a time strictly in RAM, stream exact per-product summary rows into `run.summary_frame`, and collapse `Layer 1` into a compact in-RAM `run.values` (e.g., `18×` smaller on 18-product models — fitting `200,000` draws cleanly in RAM with zero paging!).
  - Updated `src/report.py` (`recovered`, `by_flow`, `overview`) to index `run.values` directly via `run.keys` (immune to row reordering or product-collapsed `run`), and pruned guaranteed-zero TC branches inside `Structure._process_structure()`.
  - Added `--draws=N` CLI flag to `04_run_monte_carlo.py`. **Agent draw cap (Matthias's directive):** agent verification runs stay `<= 10,000` draws; `200,000`-draw production runs are run by Matthias.
- **Comprehensive PDF + Markdown User Guide (`documentation/USER_GUIDE.md` + `documentation/USER_GUIDE.pdf`):**
  - Generated 10-page Luciole A4 publication PDF (`XeLaTeX`, USWDS Grade 60 styling, TikZ pipeline diagram, exact colour-coded TC provenance table matching `recovery_database.xlsx`, 0 errors / 0 warnings / 0 overfull hboxes) alongside `documentation/USER_GUIDE.md`.
- **Figure & plotting upgrades (`src/plot_monte_carlo.py`, `src/plot_structure.py`, `src/plot_flows.py`, `src/figure_style.py`, `src/recovery_db.py`):**
  - **Separate deterministic vs. MC Sankeys (`src/plot_flows.py::draw()`):** Stage `03_run_model.py` now writes deterministic Sankeys into `figures/<case>/deterministic/total.png` and `deterministic/<resource>.png` so Stage `04_run_monte_carlo.py` never overwrites them.
  - **Uncertainty-Halo MC Sankeys (`src/plot_flows.py::figure_for_draws()` & `render()`):** Lupton & Allwood style — inner ribbon shows the 95% lower bound (`P2.5`) and outer halo shows the 95% upper bound (`P97.5`) computed per draw (including exact per-draw mass-conservation closure on multi-parent nodes), while deterministic flows remain crisp with zero halo.
  - **Metals-first `material_fate.png` (`src/plot_monte_carlo.py::figure_material_fate()`, top-level `ESSENTIAL`):** Horizontal 100%-stacked fate partition per resource (metals strictly first, non-metals last) showing `Separately recovered`, `Retained in alloy`, `Handed off`, and `Lost` shares with exact per-draw 95% circular-recovery uncertainty whiskers and total entering mass at right.
  - Preserved alphanumeric grade/refrigerant codes (`R410A`, `S235JR`, `CW024A`) verbatim in `humanize_name()`; fixed multi-depth leaf accounting on `recovery_rate.png`, uncertain-flow selection on `convergence.png`, proportional offsets + `readable()` on `mode_vs_mean.png`, 2-line deduplicated labels on `sensitivity.png`, 2-column wrapped table on `structure_coefficients.png`, plain-number log ticks, and descender-aware optical centering on Sankeys.
  - **`../FigureTests` v0.11.0 full verification:** **0 faults across 103 audited figures** (`25` `template`, `27` `multiyear`, `51` local simplified heat-pump case), plus visual inspection of saved PNGs (`material_fate.png`, `total.png`, `detail/<metal>.png`, `deterministic/total.png`).

- **Zero-Command-Line Local Web App — Phases A, B, C, Usability Polish & 10-Page PDF Guide (`2026-12-13`):**
  - Built zero-extra-dependency local Web App (`app.py`, `src/webapp.py`, `src/webapp_backend.py`, `src/version_history.py`, `src/db_editor.py`, `src/wizard_intelligence.py`, `src/webapp_static/{index.html,styles.css,app.js}`, `Launch_Recovery_Model.command`, `Launch_Recovery_Model.bat`) running strictly on `127.0.0.1:8765` (loopback only, Luciole font + USWDS Grade 60 Empa styling).
  - **Phase A — Safe Sync, Conflict Guard & Version History (`src/version_history.py`, `.gitignore`):**
    - Automatic compact `.history/*.zip` backups before every `case.xlsx`/`TCs.csv` or database save (up to `30` newest kept; iCloud-safe, never named `*.tmp`, excluded via `**/.history/` in `.gitignore`).
    - Nanosecond external-edit detection (`HTTP 409 Conflict` + **External File Change Detected** modal: **Reload Latest from Disk** vs. **Overwrite with My Draft**, which still snapshots disk first).
    - Tab 3 **Unsaved Draft Banner** + amber `.row-dirty` highlights + Discard Draft + unsaved-change tab/switch guard; shared slide-over **Version History & Safe Restore** drawer on Tabs 3 & 4 with named checkpoints, inline row-level **Preview Diff**, and 1-click undoable **Restore** (regenerating `recovery_database.xlsx` on DB restores).
  - **Phase B — Validated Edit & Append Across All 7 Common Database Tables (`src/db_editor.py`):**
    - Schema-driven slide-over Add / Edit / Delete drawer on Tab 4 (`POST /api/database/row`, `POST /api/database/row/delete`) with automatic Phase A snapshots, conflict guard, atomic CSV writes, and synchronized `recovery_database.xlsx` regeneration.
    - Guardrails: auto `TC_XXXX`, `0 <= Min <= Mode <= Max <= 1`, required `estimation_method` for `pure_estimate`, live UNEP Metal Wheel alerts on `transfer_coefficients`; referential-integrity delete protection on `processes`; `RAWCLICMaterials` canonical-field protection (`Aliases`/notes editable only, delete blocked) on `materials`; Read-Only default + confirmation-gated **Unlock Expert Editing** on `metal_wheel`; private-path block (`data/raw/`, `data/heat_pump*`) on public `studies.csv`; regex validation on `material_rules`.
  - **Phase C — Smart Stock-and-Flow Prefill & Interactive Node-Click Process Builder (`src/wizard_intelligence.py`):**
    - Data-driven (zero hardcoded names) **Metals-First Material-Mix & Common DB Coverage** analyzer on Step 2 for both Tier A CSVs and Tier B `.npy` folders, surfacing competing technologies from `processes.csv` and a 1-click **`Apply Recommended Flowsheet & Go to Step 3`** prefill.
    - Step 3 **Interactive Node Inspector** (click any SVG flow box or `Highlight flow:` pill): (1) **Attach Predefined Process** from `processes.csv` with TC counts & editable output arrows, (2) **Switch or Branch Alternative Route** (**Replace Existing Route** or **+ Add Parallel Alternative Route**), and (3) **Create New Custom Process** with optional validated save straight into `processes.csv`.
  - **6 High-Impact Usability Improvements:**
    1. Multi-case **`Case / Sub-stream`** selector on Tab 3 & Tab 5 (`batteries`, `electronics`, `combined`; hidden for single-case studies).
    2. Tab 3 instant **Residual auto-balance** (`value = 1 - sum(others)` on check and live sibling re-balancing) + 1-click **`↑ DB`** promote to pre-filled Tab 4 Add TC drawer.
    3. Tab 2 **`05 Combine`** stage card + amber **`Unsaved settings`** guard + post-run **`View Results & Figures →`** shortcut.
    4. Step 3 **20-step `↶ Undo`** + **Live Graph Sanity Strip** (cycles, disconnected flows, Step 2 entry alignment, dead-end intermediates).
    5. Step 2 **direct Excel tab-separated (`\t`) copy-paste**, downloadable blank CSV templates, and Step 4 **Pre-Flight Readiness Checklist** with 1-click `Fix in Step X` links.
    6. Tab 4 expandable row limit (`Show 250 / 500 / 1,000`) + click-to-dismiss notification toasts.
  - **Updated 10-page illustrated Luciole A4 `documentation/WEBAPP_USER_GUIDE.pdf`** (+ `documentation/WEBAPP_USER_GUIDE.md`) embedding 8 live public screenshots (`RECOVERY_PUBLIC_ONLY=1`, 0 XeLaTeX warnings/overfull boxes, every page visually inspected).

- **Detailed Process-Mode & Banded Sankeys (`2026-12-16`, integrating `rebekaanspach/RAWCLICRecoveryModel@a349dae`):**
  - Integrated Rebeka's `src/plot_flows.py` upgrade onto `main`: process-as-bars Sankeys (`sankey_nodes='process'`, auto-falling back to `'flow'` when flow IDs do not match `F<a>-<b>[_<what>]`), auto-detected dismantling component bars (`C<stage>:<component>`), per-component downstream process bars (`S<n>:<component>`), stacked component×alloy / material / component banded ribbons (`sankey_split='component_material'` default), optional extra deterministic `total_by_<level>.png` figures (`sankey_detail`), bottom entering-mass legends, and exact per-component Monte Carlo uncertainty-halo Sankeys (`_monte_carlo_pieces`).
  - Declared and validated all 5 new `figures.sankey_*` settings (`sankey_nodes`, `sankey_split`, `sankey_detail`, `sankey_components_after`, `sankey_by_component`) across `src/params_schema.py`, `src/params_io.py` (Excel dropdowns + format hints), and `src/webapp_backend.py`, and forwarded `params` cleanly through `draw()` → `figure_for()` → `process_sankey()` and `figure_for_draws()`.
  - Hardened integration before landing on public `main`:
    - Generalized all docstrings/comments (zero private heat-pump identifiers on public `main`).
    - Fixed `_untranslated()` flow-prefix bug where `humanize_name('F13-0_loss', scope='flow') -> 'Loss'` prevented `flow_name()` from generating process-aware labels (`Loss at Shredding and sorting`, `Slag from Steelmaking`).
    - Fixed `readable()` to space PascalCase IDs cleanly (eliminating `FigureTests` `words` faults) and normalized `&`/`and` in `_names_from_flow_rows()` so translated process names never repeat their technology.
    - Fixed tall-column layout scaling (`busiest >= 14` bars) so `scale` never turns negative and stacked labels never collide with the bottom legend; matched `8.0 pt` box-to-label spacing, `9.5 pt` Luciole legend text, pure-grey `NEUTRAL = '#808080'`, and optical cap-height alignment.
    - Verified with `../FigureTests` v0.12.0 (**0 faults** across all 11 audited `template` + multi-stage process figures) and visual PNG inspection.
  - Added `test_detailed_process_and_banded_sankeys()` in `tests/test_recovery_db.py`; realigned this Mac's stale local git ref (`722431c` → `origin/main`), updated `README.md`, `documentation/USER_GUIDE.md`, and `documentation/README.md`.

- **Quantitative UNEP Metal Wheel Engine, Radial Figure, Compact Sankey Units & Metal Wheel Sankeys (`2026-12-16`):**
  - **Quantitative Rings 1–4 defaults in `data/database/metal_wheel.csv` (+ synchronized `recovery_database.xlsx`):** Extended all 191 element–carrier rows (10 carrier systems) with literature-backed `typical_recovery_min`, `typical_recovery_mode`, `typical_recovery_max` bounds (UNEP 2013; Nakajima et al. 2010/2011; Reuter et al. 2019; Ring 4 fixed at `0.00`). Updated `METAL_WHEEL_COLUMNS`, `src/db_editor.py` schema & bounds validation, and hardened `read_metal_wheel()` so legacy 10-column local overlays inherit public ranges, plus hardened `harvest_cases()` to preserve committed `RAWCLICMaterials` rows whenever `../RAWCLICMaterials/` is not present locally.
  - **Group-level Metal Wheel TC partitioning (`src/recovery_db.py`, Stage 01, CLI & Web App):** Added `metal_wheel_typical_range()` and `metal_wheel_group_partition()` guaranteeing exact sum-to-1 closure across Rings 1–4 (with automatic `is_residual = 1` / `auto (1 - others)` slag/dross complements, Ring-3 byproduct routing when a dedicated byproduct outlet exists, and Ring-4 zeros). Wired `--metal-wheel` / `--metal-wheel-tcs` across `01_database_and_translations.py`, `tools/fill_case_from_db.py`, `tools/make_skeleton.py`, and the Web App (`src/webapp.py`, `src/webapp_backend.py`, `src/webapp_static/{index.html,app.js}`).
  - **`Metal Wheel` workbook sheet & radial UNEP figure (`src/report.py`, `src/plot_monte_carlo.py`, `src/figure_style.py`, `src/params_schema.py`, `src/params_io.py`):**
    - Added `metal_wheel_report()` writing the **`Metal Wheel`** sheet in `recovery_results.xlsx` (exact per-draw `p2.5`/`p97.5`, effective TC %, literature typical %, tramp risk, and alignment status) and exposed it as a clickable table subtab in Web App Tab 5.
    - Added `figure_metal_wheel()` generating top-level essential `metal_wheel.png` (concentric R1–R4 wheels per active carrier system, simulated carrier yields/masses, boxed R2–R4 element badges, `*` high-tramp markers, and UNEP reference context), controlled via `figures.metal_wheel` in `params.xlsx` and Web App Tab 2.
  - **Compact auto-scaled Sankey units & Metal Wheel Sankeys (`src/plot_flows.py`, Stage 03, Stage 04 & Web App):**
    - Replaced verbose raw working-unit decimals on all Sankey bars, intervals, and legends with clean rounded auto-scaled SI units (`mg`, `g`, `kg`, `t`, `kt`, `Mt`, e.g., `150 kt`, `77 kt [75–79]`, `8.2 kt [7.9–8.5]`, `1.5 Mt`).
    - Added automatic Metal Wheel carrier annotations on smelter bars (`· Fe wheel`, `· Cu wheel`, `· Al wheel`) and outcome tags on terminal metallurgical outputs (`(R1 Carrier)`, `(R2 Alloy)`, `(R2 Tramp*)`, `(R3 Byproduct)`, `(R4 Lost)`).
    - Added `sankey_split = 'metal_wheel'` and top-level essential **`metal_wheel_sankey.png`** (in Stage 03 `deterministic/` and Stage 04 top-level + Web App Tab 5), backward-propagating exact terminal UNEP Metal Wheel fate shares (`R1 Carrier metal`, `R2 Refinable`, `R2 Retained in alloy`, `R2 High-tramp in alloy`, `R3 Separable byproduct`, `R4 Smelter slag / dross`, `Sorting / mechanical loss`, `Handed off`) across every ribbon.
  - **Verification:**
    - `../FigureTests` v0.12.0 audit: **0 faults** across all 4 `metal_wheel.png` variants (3-wheel light/dark, Layer-4 multi-ring light/dark) and **0 faults** on deterministic & Layer-4 multi-ring `metal_wheel_sankey.png`; all figures visually verified.
    - Added `test_quantitative_metal_wheel_tcs_report_and_figure()` in `tests/test_recovery_db.py`; updated `documentation/DESIGN_recovery_database.md` and `documentation/USER_GUIDE.md`.
    - Live local Web App verified on `http://127.0.0.1:8765/` (`0` JS console errors; Tab 2 Metal Wheel toggles + Tab 5 `Metal Wheel` sheet tab confirmed).

- **Element-Level UNEP Metal Wheel, Element Metal Wheel Sankeys & Steel / Cu / Al Main-vs-Side TC Splits (`2026-12-16`):**
  - **Public EN/ISO/AA alloy elemental composition library (`data/database/alloy_compositions.csv`, `src/alloy_elements.py`, `01_database_and_translations.py`):**
    - Harvested `26,255` elemental rows across `3,180` standard alloy grades & alloy families read-only from `../RAWCLICMaterials/MaterialElement*.xlsx` (`FeAlloys`, `AlAlloys`, `CuAlloys`, `MgAlloys`, `PermanentMagnets`, `PCBElectronics`) with exact sum-to-1 stoichiometry (`<= 2.2e-16` error); `01_database_and_translations.py` automatically refreshes `alloy_compositions.csv` whenever `../RAWCLICMaterials/` is present and preserves it otherwise.
    - Added `src/alloy_elements.py` (`harvest_alloy_compositions`, `read_alloy_compositions`, `lookup_alloy_elements`, `evaluate_metal_wheel_elements`) using deterministic `zlib.crc32` + `PCG64DXSM` streams: Layer-3 alloy grades entering any carrier smelter/remelter are expanded into constituent chemical elements and partitioned per Monte Carlo draw across Main/Side/Loss splits with exact mass closure (`in == circ + lost`), while Layer-4 elemental studies use direct simulated draws.
  - **Integrated literature-sourced Steel / Cu / Al Main-vs-Side TC splits (`data/database/metal_wheel.csv`, `recovery_database.xlsx`, `src/recovery_db.py`, `src/db_editor.py`):**
    - Extended `METAL_WHEEL_COLUMNS` (19 columns) with `main_tc_min`, `main_tc_max`, `side_tc_min`, `side_tc_max`, `side_stream`, and `loss_sink`, plus `metal_wheel_split_ranges()` and legacy 10/13-column local overlay backfill in `read_metal_wheel()`.
    - Integrated all 28 literature-referenced elements across **Steel BOF/EAF (`Fe_steel`)** (`Mn 0.20–0.80`, `Co/Ni/Cu 0.95–0.99`, `C 0.00–0.10`, `Sn 0.90–0.99`, `Ta 0.00–0.50`, `Al 0.00`, `Zn` Waelz side `0.30–0.85`), **Copper secondary smelt–refine (`Cu_smelting`)** (`Cu 0.95–0.99`, `Ag` anode slimes `0.88–0.98`, `Ni` electrolyte bleed `0.35–0.80`, `Zn` KRS oxide `0.30–0.80`, `Sn` converter slag/dust `0.05–0.65`, `In 0.00–0.40`, `Ge 0.00–0.30`, `Co 0.00–0.10`, `Ga 0.00–0.05`, `Mn/Al 0.00`), and **Aluminium remelting (`Al_remelting`)** (`Al/Ni/Cu/Ga/Ag/Sn 0.95–0.99`, `Mn 0.93–0.99`, `Zn 0.88–0.98`) with full DOI citations (`Boin & Bertram 2005`, `Hiraki et al. 2014`, `Matsubae et al. 2014`, `Ohno et al. 2014`, `Daehn et al. 2017/2019`, `Buse et al. 2014`, `Aurubis KRS`, `Avarmaa et al. 2018–2020`, `Nicol et al. 2023`, `Sineva et al. 2023`, `Raabe et al. 2022`).
  - **New element-level Excel sheet, figures & Web App Tab 5 integration (`src/report.py`, `src/plot_monte_carlo.py`, `src/plot_flows.py`, `src/figure_style.py`, `src/webapp_backend.py`, `src/webapp_static/index.html`):**
    - Added `metal_wheel_elements_report()` writing **`Metal Wheel (Elements)`** to `recovery_results.xlsx` (incl. `side stream` and `loss sink`) and exposed it as a clickable subtab in Web App Tab 5.
    - Added top-level `ESSENTIAL` figures: **`metal_wheel_elements.png`** (element-level radial UNEP Metal Wheel with boxed element yields across R1–R4 + `*` high-tramp markers), **`metal_wheel_sankey_elements.png`** (3-column `Carrier wheel → Chemical element → R1–R4 outcome` Sankey with full mass balance), and **`metal_wheel_sankey_alloying.png`** (zoomed Sankey excluding Ring-1 bulk carriers so alloying, high-tramp `*`, byproduct, and Ring-4 slag-loss flows stay clear).
    - Upgraded `src/plot_flows.py::render()` with optional per-column `label_sides` (left margin for source wheels, left of middle elements, right margin for terminal outcomes) and **exact font-metric vertical cap-height centering** (`ft2font` `horiBearingY / units_per_EM`), plus clean suppression of identical rounded brackets in `_format_interval()`.
  - **Verification:**
    - `../FigureTests` v0.12.0 audit: **0 faults** across all 9 audited Metal Wheel figures (element & alloy radial wheels in light/dark, full & alloying-zoom element Sankeys, and alloy-level Metal Wheel Sankeys on both L3 and L4 cases); all PNGs visually verified.
    - Added `test_element_level_metal_wheel_and_tc_splits()` in `tests/test_recovery_db.py`.

- **Publication-Grade Sankey Redesign & Alloy/Element Enrichments (`2026-12-17`):**
  - **Consistent shared figure unit (`>= 1.0` rule) + 2–3 significant digits (`src/plot_flows.py`):** Added `_choose_shared_unit()`, `_scale_value()`, `_sig_num()`/`_compact_num()`, and `_secondary_units_used()`. Every Sankey chooses one primary unit from its largest flow (e.g. `kt`) and keeps every bar, Monte Carlo `[P2.5–P97.5]` interval, and legend value `>= 1.0` in that shared unit (2–3 significant digits), stepping down to a smaller SI unit (`t`, `kg`, `g`) only below `1.0`. Subtitles report the exact active units (e.g. `masses in kt (flows < 1 kt in t)`).
  - **Neutral grey bars + top column headers + zero ribbon-crossing text boxes (`src/plot_flows.py`):**
    - Switched all process bars (`PROCESS_BAR = '#4a4a4a'`) and component/per-component bars (`COMPONENT_BAR = '#808080'`) to pure achromatic neutral grey (`is_ink == True` in `FigureTests`), eliminating all bar-vs-ribbon colour collisions, while terminal bars remain strictly role-coded (`RECOVERED_BAR = '#146947'`, `LOSS_BAR = '#a72f10'`, outlined `HANDOFF_BAR = '#d4d4d4'`).
    - Replaced multi-hex HLS shading (which previously triggered 44 `FigureTests` CVD/normal colour faults) with one verified `FigureTests`-safe base colour per component/family (`RIBBON_SAFE_PALETTE`: `#005ea2`, `#e69f00`, `#56b4e9`, `#cc79a7`, `#785ef0`, `#222255`) shaded cleanly via per-alloy opacity steps (`band_alphas`) with crisp white seams.
    - Placed column stage headers (`Components`, `Mechanical & pre-treatment`, `Metallurgical recovery`, `Final outputs`) cleanly above the Sankey, placed single-bar labels (`Inflow`, `Dismantling`) on top of their bars, tucked multi-bar intermediate labels into dynamically sized vertical whitespace gaps above each bar, and kept rich terminal output labels in the dedicated right margin with thin grey `PathPatch` leader lines on shifted thin bars.
  - **Explicit Bar Colour Key, Component-Grouped Legend & Alloy/Element Metadata (`src/plot_flows.py`, `src/alloy_elements.py`, `src/recovery_db.py`):**
    - Added a balanced single-grid **Bar colour key** above the component-grouped ribbon legend; every legend & bar-key swatch shares identical geometry, gap, row balancing, and `ft2font` cap-height centering.
    - Added `top_alloy_elements()` and `aggregate_bar_elements()` plus data-driven family fallbacks in `src/alloy_elements.py::lookup_alloy_elements()`, and improved `humanize_name()` in `src/recovery_db.py` to preserve hyphenated EN/ISO alloy grades (`EN AW-5754`) and chemical element capitalization inside camelCase (`highCuAlloys2` → `High Cu alloys 2`).
    - Terminal recovered metal bars automatically display entering alloy grades + mass-weighted constituent elements (`>= 0.1%`, from `alloy_compositions.csv`); legend alloy entries append constituent elements in brackets; handoff terminal bars never print bare `"Handoff"` and automatically describe destination + contents; redundant technology suffixes and `Steel from Steelmaking` repetitions are cleaned (`Recovered steel`, `Recovered aluminium`, `Recovered copper`); `R1`/`R4` codes are reserved strictly for dedicated `metal_wheel_sankey` views.
  - **Collision-checked mid-ribbon flow names (`src/params_schema.py`, `src/params_io.py`, `src/plot_flows.py`):** Added `figures.sankey_flow_labels: bool = True` (with `params.xlsx` dropdown & hint), printing deduplicated stream names (`Ferrous`, `Aluminium`, `Copper`, `Steel`, `Sorting loss`, etc.) at cubic-Bezier midpoints only when ribbon thickness and 2D collision checks against all bars, headers, and labels pass cleanly.
  - **Strictly local gitignored case update (not committed):** Backed up the local gitignored simplified heat-pump case under `data/raw/` to `.history/` and added a single general **Electronics & circuit board treatment** stage routing dismantled electrics & control boards/PCBs in one step into the smelters (including control boards into `Cu_smelting` using exact mass-weighted UNEP Metal Wheel TCs from `RAWCLICMaterials × metal_wheel.csv`) plus plain-English local translations in `data/raw/database_local/translations.csv`. Verified with `02_check_inputs.py` (100% sum-to-1 closure across all groups), `03_run_model.py`, and a 2,000-draw Monte Carlo Sankey run (visual inspection confirmed PCB byproducts resolving automatically in `metal_wheel_sankey_alloying.png`).
  - **Verification (`2026-12-17`):**
    - `../FigureTests` v0.12.0 (`font='Luciole'`): **0 faults** across all 5 audited Sankeys (deterministic `total`, deterministic `metal_wheel_sankey`, MC `total`, MC `metal_wheel_sankey`, and public `template` `total` — down from 45 baseline faults).
    - `99_check_all.py --code`: **10 of 10 suites passed (199/199 tests)**, including new assertions in `tests/test_recovery_db.py` (`17/17`).

### Full Code Test Verification
- `99_check_all.py --code`: **10 of 10 test suites passed (199/199 tests, 0 failures)** — `test_generality` (40/40), `test_monte_carlo` (11/11), `test_recovery_db` (17/17), `test_regression` (48/48), `test_rest` (11/11), `test_sampling` (40/40), `test_stages` (6/6), `test_statistical_vv` (6/6), `test_units` (12/12), `test_webapp` (8/8).
- Live browser verification confirmed **0 JS console errors** across Phases A, B, C, Metal Wheel UI controls, and all 6 usability improvements.

### Current Local State & Switching Macs Note (`2026-12-17`)
- Local git ref on this Mac was aligned cleanly with `origin/main` before implementing the `2026-12-17` Sankey upgrades; all public code, tests (`199/199`), and `documentation/gemini/HANDOVER.md` are committed and pushed on `origin/main`.
- Strictly local/gitignored items kept on disk (never committed): updated local case workbook under `data/raw/` (with `.history/` backup), updated `data/raw/database_local/translations.csv`, today's refreshed Sankeys + structure figures under `figures/`, local `params.xlsx`, `documentation/PARAMETER_REFERENCE.md`, and untracked `data/Archiv.zip`.
- Note for next session: companion Monte Carlo charts (`over_time.png`, `recovery_rate.png`, `material_fate.png`, `pdf_all.png`, `metal_wheel.png`, `metal_wheel_elements.png`) in the local figure folder are still from `2026-12-16` (before adding the Electronics & PCB stage); run `04_run_monte_carlo.py` locally whenever Matthias wants those refreshed too.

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
