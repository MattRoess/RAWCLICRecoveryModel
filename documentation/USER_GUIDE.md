# Comprehensive User Guide — `RAWCLICRecoveryModel`

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein  
**Licence:** CC BY 4.0 (see `LICENSE`; MIT applies strictly to the unmodified upstream FutuRaM solver portions only)  
**Last updated:** 2026-12-12

---

## 1. The Basics — What This Model Does

`RAWCLICRecoveryModel` is a **general, product-agnostic, time-resolved hierarchical Material Flow Analysis (MFA) recovery model** with full Monte Carlo uncertainty propagation, metallurgical thermodynamics checks (UNEP Metal Wheel), and modern Global Sensitivity Analysis (GSA).

It is designed as **one unified tool** that takes the end-of-life outflow from **any Stock-and-Flow model over time** (vehicles, traction motors, batteries, electronics, heat pumps, solar panels, wind turbines, industrial machinery, etc.) and calculates:

1. **How much of each metal, alloy, material, and component is recovered** over time (`Year`), **retained inside an alloy**, **handed off to another treatment chain**, or **lost** to slag, dross, dust, or landfill.
2. **Full uncertainty distributions** across every year (`median`, `mean`, `P2.5`, `P25`, `P75`, `P97.5`, plus Monte Carlo Standard Errors and split-half convergence `W1 / IQR`).
3. **Which process parameters drive recovery uncertainty** via a 6-metric given-data GSA suite (PRCC/SRRC, Rank-Sobol `S1`, Chatterjee `ξ_n`, Borgonovo `W1`, `R²-HSIC`, and Shapley variance share).
4. **Publication-grade figures** (`FigureTests v0.11.0` compliant: Luciole typography, USWDS Grade 60 colourblind-safe palette, optical alignment, external legends).

### Core Design Principles
- **Metals and secondary raw materials first:** Every database table, summary report, workbook sheet, and figure orders metals and alloys strictly first (`01_ferrous_steel`, `02_copper_brass`, `03_aluminium`, `04_magnets_ree`, `05_battery_metals`, `06_pcb_electronics_metals`, …) and non-metals / unspecified `rest` strictly last.
- **Zero hardcoding in Python:** No product names, alloy lists, metal groups, process names, flow labels, or study presets are hardcoded in code. Everything lives in editable CSV/Excel tables under `data/database/` (and optional gitignored `data/raw/database_local/` for unpublished data).
- **Exact mass conservation:** Every layer composition sums to `1.0`, every process transfer-coefficient group sums to `1.0`, and terminal `Material fate` closes to machine precision (`< 1e-12`).
- **One sequential pipeline (`00` → `05`, plus `99`):** No product-specific scripts. You configure the active study once and run `00` → `05` in order.

---

## 2. Requirements to Use the Model

### 2.1 Software Environment (macOS & Windows)
- **Python 3.11+** (tested on Python 3.14; no conda required).
- Create the virtual environment once from the repository root:
  ```bash
  # macOS / Linux
  python3 -m venv .venv
  ./.venv/bin/pip install -r requirements.txt

  # Windows (PowerShell)
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt
  ```
- Every numbered script automatically re-executes inside `.venv` and sets the repository root as its working directory, so you can press **Run** directly from VS Code / Positron / PyCharm or call it from a terminal.

### 2.2 Required Data Inputs (Two Supported Tiers Over Time)

Any product or Stock-and-Flow output plugs into the model via a **case folder** containing an `input_data/` subfolder:

```text
data/<your_case>/
└── input_data/
    ├── case.xlsx           # Process network + transfer coefficients (+ optional source & TCs_improved)
    ├── inputs.csv          # Simple tier only: annual/time-series product outflows
    └── composition.csv     # Simple tier only: hierarchical 4-layer product composition
```

> **Confidentiality rule:** `RAWCLICRecoveryModel` is a **public** GitHub repository. Place any **unpublished** dataset inside `data/raw/<your_case>/` (and its private database overlay inside `data/raw/database_local/`). Both paths are permanently excluded by `.gitignore` and refused by public database builds.

#### Tier A — Simple Local Tier (`inputs.csv` + `composition.csv` + `case.xlsx`)
Use this tier for fast turnaround or whenever a Stock-and-Flow model exports deterministic tables over time:

1. **`inputs.csv`** — End-of-life inflows entering the recovery network over time:
   | Column | Required | Description |
   |---|---|---|
   | `Year` | Yes | Calendar year (e.g., `2020`, `2025`, …, `2070`). Any time horizon or step size works. |
   | `Stock/Flow ID` | Yes | Name of the entry flow (must match the initial `Input_FlowID` in `case.xlsx`, e.g., `F1-2` or `1_collected`). |
   | `Layer 1` | Yes | Product or product-type key (e.g., `BEV`, `HP010101`, `PV_Module`). |
   | `Value` | Yes | Mass entering the recovery system in that year (must be `>= 0`). |
   | `Unit` | Yes | Consistent mass unit (`kg`, `t`, `Mg`, `kt`, `Mt`, `g`). |
   | `Scenario` | Optional | Scenario label if multiple trajectories exist. |

2. **`composition.csv`** — Nested 4-layer bill of materials (up to 4 hierarchical levels):
   | Column | Description |
   |---|---|
   | `Year` | Year matching `inputs.csv` (composition may vary over time as product designs evolve). |
   | `Stock/ID` | Entry flow ID matching `inputs.csv`. |
   | `Layer 1` | Product (depth 1). |
   | `Layer 2` | Component / sub-assembly (depth 2). Shares of all children under each `Layer 1` must sum to `1.0`. |
   | `Layer 3` | Material / alloy (depth 3). Shares under each `Layer 2` must sum to `1.0`. |
   | `Layer 4` | Element (depth 4, optional if the case stops at materials). Shares under each `Layer 3` must sum to `1.0`. |
   | `Value` | Mass fraction in `[0, 1]` relative to its immediate parent (`1.0` for `Layer 1` or fractions summing to `1.0` per parent). |

   *Note:* Any missing share (`sum < 1.0`) is **not** silently rescaled. In upstream mode, `src/rest.py` derives an explicit `rest` remainder routed to loss so all recovery estimates are conservative lower bounds.

#### Tier B — Full Upstream Monte Carlo Tier (`.npy` Stock-and-Flow Draws Over Time)
Use this tier to connect **any** Monte Carlo Stock-and-Flow model (e.g., `RAWCLICStockAndFlow`, `RAWCLICHeatPumpComposition`) with paired per-draw fleet + composition uncertainty (`200,000` draws across time) — **no intermediate CSV copy is written**:

1. **Required upstream folder layout:**
   ```text
   <upstream_root>/<inflow_draws_dir>/<scenario>/
   ├── years.npy               # 1D int array of exported years (e.g. [2020, 2021, ..., 2070])
   ├── meta.json               # Metadata (unit, draws, scenarios, version)
   └── <flow>/                 # e.g., collected/, outflow/, inflow/
       ├── <product>.npy                   # shape (n_years, n_draws) total flow
       ├── <component>__<product>.npy      # child mass per year & draw
       ├── <material>__<component>.npy     # optional material level
       └── <element>__<material>.npy       # optional element level
   ```
2. **Case `source` sheet inside `case.xlsx`:**
   Declares how the case reads its upstream `.npy` folder (`upstream_root`, `inflow_draws_dir`, `product`, `inflow_flow_id`, `child_layer`, optional `local_db`, optional `ramp_start_year` / `ramp_end_year`). Each draw `i` of the upstream fleet/composition is paired directly with draw `i` of the transfer coefficients.

#### Required `case.xlsx` Sheets (Both Tiers)
Every product uses **one standardized workbook layout**:
- **`processes` sheet:** Defines the directed flow network (`Input_FlowID`, `Output_FlowID`, `process`, `technology`, `role` ∈ `{intermediate, recovered, loss, handoff}`, `keyed_at` ∈ `{product, component, material, element}`, optional `carrier_system` linking to the UNEP Metal Wheel).
- **`TCs` sheet (current recycling technology):** Standardized columns:
  ```text
  Input_FlowID | Input_layer | Input_layer_key | Output_FlowID | TC_target_layer | TC_target_key |
  value | value_min | value_max | process | technology | source | tc_type | variant | is_residual
  ```
  - `value` = mode (most likely transfer coefficient in `[0, 1]`), `value_min` = lower bound, `value_max` = upper bound (`0 <= value_min <= value <= value_max <= 1`).
  - Within every `(Input_FlowID, Input_layer_key, TC_target_key)` group, `sum(value) == 1.0`.
  - Set `is_residual = 1` on one sink/loss complement per group if its value is defined as `1 - sum(other outputs)` — or leave blank to apply exact rejection conditioning (`sum_to_one = 'condition'`).
  - `tc_type` ∈ `{recovery, retention, routing, loss}` distinguishes **purified metal recovery** (Metal Wheel Rings 1–2) from **alloy retention** (Ring 3) and **losses** (Ring 4).
- **`TCs_improved` sheet (optional — time-evolving technology):** Same columns as `TCs` for future/improved recycling. When present, the solver linearly ramps every transfer coefficient over time from `TCs` at `ramp_start_year` to `TCs_improved` at `ramp_end_year`, preserving exact sum-to-one in every intermediate year and using the exact same random quantile across years ("one draw is one world").

---

## 3. The Common Database, Translation Table & Metal Wheel

Everything product-specific lives in **7 editable tables** inside `data/database/` (synchronized with `data/database/recovery_database.xlsx`):

| Table | Purpose | When You Edit It |
|---|---|---|
| `studies.csv` | Defines named studies (`study_id`, `data_folder`, `scenario`, `years`, `variants`, `resources`, `combine_title`, `harvest_public`). | Add one row whenever you add a new product or Stock-and-Flow study. |
| `translations.csv` | Plain-English display names (`scope`, `raw_name`, `display_name`, `canonical_key`, `origin=auto\|manual`) for figures and reports. | Edit `display_name` (and set `origin=manual`) to customize any label; manual edits are preserved forever. |
| `material_rules.csv` | Metals-first classification priority rules (`priority_rank`, `material_group`, `is_metal`, `match_type`, `pattern`, `canonical_resource`). | Add a rule if a new alloy family or component naming pattern appears. |
| `materials.csv` | Canonical catalogue of metals, alloys, elements, and non-metals (metals strictly first, seeded read-only from `../RAWCLICMaterials/`). | Auto-maintained by Stage `01`; add aliases if needed. |
| `processes.csv` | Canonical recovery processes & technologies with Metal Wheel `carrier_system` links. | Auto-maintained by Stage `01`; link new smelters to their carrier system. |
| `metal_wheel.csv` | **UNEP (2013) / Reuter et al. (2019) / Nakajima et al. (2010–2011) Metal Wheel** (`191` rows across `10` carrier-metal systems: `Fe_steel`, `Cu_smelting`, `Al_remelting`, `Zn_smelting`, `Pb_smelting`, `Ni_Co_smelting`, `Sn_smelting`, `Mg_remelting`, `REE_magnet`, `Battery_hydromet`). | Reference metallurgy table; automatically validates TCs (`WARNING [MW]`) and optionally fills Ring-4 zeros. |
| `transfer_coefficients.csv` | Common TC library across `current` and `improved` periods with `value, value_min, value_max`, `tc_type`, `source`, and `status` (`measured`, `literature`, `estimated`, `rule_fixed`, `placeholder`). | Auto-harvested by Stage `01`; placeholders are **never** auto-filled unless explicitly requested. |

### Private Local Overlay for Unpublished Data
Place private rows in `data/raw/database_local/` (`studies.csv`, `translations.csv`, `material_rules.csv`, `transfer_coefficients.csv`, etc.). Whenever an active case sits under `data/raw/` or `data/heat_pump*`, Stage `01` automatically builds/syncs `data/raw/database_local/` and layers it on top of public `data/database/` at runtime — **zero private entries ever touch the public database or git**.

---

## 4. What the User Has to Do — Step-by-Step (`00` → `05` + `99`)

### Workflow A — Running an Existing Study
1. **Select your study** in `src/params_schema.py`:
   - Set `run.study = '<study_id>'` (any row in `studies.csv`, e.g., `'electronics'`, `'tractionmotors'`, `'batteries'`, or your private local study), **or** leave `run.study = ''` and set `run.data_folder = 'data/<your_case>'`.
   - Optionally adjust `run.years` (e.g., `''` for all years, `'2020-2070, 5'` for every 5th year), `data.draws` (e.g., `10000` for fast checks, `200000` for publication runs), and `run.working_unit` (`'kg'`, `'t'`, `'Mg'`).
2. **Run the pipeline in order (press Run on each script):**

| Stage | Script | What It Does | Key Outputs |
|---|---|---|---|
| **00** | `00_parameters.py` | Validates settings, lists available studies from `studies.csv`, checks upstream draw paths, regenerates `params.xlsx` & `documentation/PARAMETER_REFERENCE.md`. | `params.xlsx`, `documentation/PARAMETER_REFERENCE.md` |
| **01** | `01_database_and_translations.py` | Syncs `data/database/` (+ `data/raw/database_local/` for private cases) and inspects active `case.xlsx` workbooks for blank TCs. Pass `--fill` (and optionally `--metal-wheel-zeros`) to auto-fill blanks from the common DB. | `data/database/*`, optional `data/raw/database_local/*` |
| **02** | `02_check_inputs.py` | Audits composition closure, TC sum-to-one, layer consistency, duplicates, `tc_type`, and UNEP Metal Wheel thermodynamic rules (`WARNING [MW]`). **Stops before running if any error exists.** | Terminal diagnostic report (writes no files) |
| **03** | `03_run_model.py` | Solves the deterministic model across all selected years and draws the flowsheet schema (`structure.png`, `structure_coefficients.png`) and deterministic Sankeys (`total.png`, `detail/<resource>.png`). | `<case>/output_data/results*.csv`, `figures/<case>/` |
| **04** | `04_run_monte_carlo.py` | Runs `PCG64DXSM` Monte Carlo with exact per-group rejection conditioning (`0%` duplicates), computes MCSE (`mean`, `P2.5`, `P50`, `P97.5`), split-half `W1 / IQR`, and 6-metric GSA; writes `recovery_results.xlsx` and all publication figures. | `<case>/output_data/recovery_results.xlsx`, `monte_carlo_summary.csv`, `figures/<case>/` |
| **05** | `05_combine_cases.py` | *(Optional, multi-stream studies)* Adds multiple case folders **per draw** (preserving paired fleet/scenario worlds) for each canonical metal group defined in `materials.csv` + `studies.csv`. | `figures/combined/` |
| **99** | `99_check_all.py` | Runs all automated code verification suites (`--code`: 9 suites, 183 tests) and/or end-to-end mass balance on your active case. | Pass/fail verification summary |

### Workflow B — Adding a Brand-New Product / Stock-and-Flow Output (Zero Python Code)
1. **Create a case folder** (`data/<product>/input_data/` if public, or `data/raw/<product>/input_data/` if unpublished).
2. **Add your Stock-and-Flow inputs:**
   - *Simple tier:* drop `inputs.csv` (across your years) and `composition.csv` into `input_data/`.
   - *Full upstream tier:* add a `source` sheet to `case.xlsx` pointing to your upstream `.npy` folder (`upstream_root`, `inflow_draws_dir`, `product`, `inflow_flow_id`, `child_layer`).
3. **Define the process network (`processes` sheet in `case.xlsx`)** and generate a standardized TC skeleton automatically:
   ```bash
   ./.venv/bin/python tools/make_skeleton.py --improved --reachable --with-tc-type --metal-wheel --fill-from-db data/raw/<product>
   ```
4. **Register your study & plain-English labels (no Python edits):**
   - Add one row to `data/database/studies.csv` (or `data/raw/database_local/studies.csv` for private data).
   - Add/customize display names in `data/database/translations.csv` (or `data/raw/database_local/translations.csv`).
5. **Fill remaining blank TCs from the common DB + Metal Wheel, then run `00` → `04`:**
   ```bash
   ./.venv/bin/python 01_database_and_translations.py --fill --metal-wheel-zeros data/raw/<product>
   ./.venv/bin/python 02_check_inputs.py data/raw/<product>
   ./.venv/bin/python 03_run_model.py data/raw/<product>
   ./.venv/bin/python 04_run_monte_carlo.py data/raw/<product>
   ```

---

## 5. Outputs & How to Interpret Them

### 5.1 Excel Workbook (`<case>/output_data/recovery_results.xlsx`, 10 Sheets)
1. **`Overview`** — Run metadata, draw count, PRNG (`PCG64DXSM`), conditioning acceptance rate, worst relative mass-balance residual, and split-half convergence (`W1 / IQR`).
2. **`Recovered`** — Headline recovery per metal/material & year, **explicitly separating `separately recovered` vs `retained in alloy`**, with deterministic value, `mean`, `P2.5`, `median`, `P97.5`, and exact Monte Carlo Standard Errors (`mcse mean`, `mcse P2.5`, `mcse median`, `mcse P97.5`).
3. **`Material fate`** — Complete terminal partition per resource (`separately recovered`, `retained in alloy`, `total circular`, `handed off`, `lost`, `total terminal`), closing to `< 1e-12` relative error.
4. **`Sensitivity (GSA)`** — Full 6-metric given-data GSA table (`PRCC`, `SRRC`, Gamboa `Rank-Sobol S1`, Chatterjee `ξ_n` + BH-FDR `q`, Borgonovo `W1`, Da Veiga `R²-HSIC`, and Shapley variance share summing to total `R²`).
5. **`Contributions`** — Breakdown of every terminal recovery/retention row with its `tc type`, process, and parent pathway.
6. **`Flows` / `By year` / `Routes` / `Transfers` / `Inputs`** — Complete per-flow, per-year, per-route, and input audit tables.

### 5.2 Key Figures (`figures/<case>/`, `FigureTests v0.11.0` Verified — 0 Faults)
- **Top-level essential figures:**
  - `structure.png` & `structure_coefficients.png` — Flowsheet diagram (blue inflows/intermediates, green recovery, red losses) and full TC table.
  - `total.png` — Mass-balanced Monte Carlo Sankey with 95% intervals and exact mass-conservation closure on multi-parent nodes.
  - `over_time.png` & `recovery_rate.png` — Multi-year recovered mass and recovery rate trajectories with 95% intervals.
  - `pdf_all.png` — Full probability density histograms (share of runs) with median, 95% bounds, and deterministic single-value estimate.
  - `account_<resource>.png`, `losses_<resource>.png`, `fleet_<resource>.png` — Complete per-resource lifecycle account (when upstream inflow/outflow arrays are available).
- **`detail/` diagnostic figures:**
  - `convergence.png` — Running median & 95% bounds vs number of draws, annotated with `MCSE(median)` and split-half `W1 / IQR`.
  - `sensitivity.png` — Two-panel GSA figure: directional PRCC (left) + Shapley variance share, Rank-Sobol `S1`, and Borgonovo `W1` (right).
  - `spread.png` & `mode_vs_mean.png` — Log-scale uncertainty spread across all terminal flows and Jensen/skewness shift between deterministic mode and Monte Carlo expectation.

### 5.3 Three Things to Always Check
1. **Hierarchical rows are nested:** Never sum `Value` across different `Layer` depths in raw CSVs — always read `Recovered` or `Material fate` in `recovery_results.xlsx`, or filter to one depth first.
2. **Unspecified `rest` is a conservative lower bound:** Unclassified product mass is tracked explicitly as `rest` and routed to loss rather than scaled up silently.
3. **Separated recovery vs alloy retention:** Always report `separately recovered` and `retained in alloy` separately (e.g., Cr/Ni retained in steel vs purified Cu cathode), and inspect any `WARNING [MW]` tramp-element flags (such as Cu/Sn entering `Fe_steel` or Fe entering `Al_remelting`).

---

## 6. Possible Next Steps & Future Extensions

Once your current datasets are running cleanly on the `00` → `05` pipeline, the architecture directly supports the following extensions:

1. **Connect new time-series Stock-and-Flow models immediately (zero code changes):**
   - Plug in simplified local CSV/Excel time series first (`Tier A`) for rapid model validation and TC screening, then switch seamlessly to full `200,000`-draw `.npy` exports (`Tier B`, e.g., `RAWCLICHeatPumpComposition`) on the exact same `case.xlsx` and compare medians, 95% intervals, and GSA drivers side-by-side.
2. **Grow & harden the common TC database (`data/database/transfer_coefficients.csv`):**
   - Systematically replace the `282` flagged `placeholder` rows with peer-reviewed literature or plant measurements (`status = literature` or `measured`), including realistic epistemic bounds (`value_min`, `value_max`).
   - Add time-evolving `TCs_improved` scenarios (e.g., policy targets, automated disassembly, hydrometallurgical magnet/battery recycling) to quantify technology-transition impact across `2020–2070`.
3. **Cross-product & national secondary supply integration (`05_combine_cases.py`):**
   - Add rows to `studies.csv` combining vehicles, electronics, batteries, traction motors, heat pumps, and other product groups into one national/regional secondary metal supply balance per draw — preserving shared year-by-year uncertainty.
4. **Metallurgical quality & tramp-element tracking (Metal Wheel Phase 2):**
   - Extend `Material fate` to compute alloy tramp concentrations (e.g., wt% Cu and Sn in secondary steel scrap, wt% Fe in secondary cast aluminium) against industrial tolerance thresholds across time, flagging dilution / downcycling bottlenecks directly from `metal_wheel.csv`.
5. **Coupled uncertainty & stress testing:**
   - Add correlated TC sampling (Iman–Conover rank correlation across co-recovered metals in the same smelter) and tail-dependence sensitivity checks (`../StatisticalTests`) where plant recovery yields co-vary strongly.
6. **Downstream LCA / criticality / economic coupling:**
   - Use `recovery_results.xlsx` (`Material fate` + per-year Monte Carlo quantiles) directly as input to primary-substitution LCA, critical raw material supply-risk indicators, or techno-economic recycling revenue models.
7. **Automated cross-repository quality gates:**
   - Optionally pin `../FigureTests` and `../StatisticalTests` checks directly into `99_check_all.py` so every future commit across the portfolio is gated on 0 figure faults and full-distribution statistical V&V.
