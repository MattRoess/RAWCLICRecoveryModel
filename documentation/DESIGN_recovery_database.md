# Design: Common Recovery Database (Processes, Materials, Transfer Coefficients)

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein  
**Date:** 2026-12-12

## 1. Purpose

Every product in the RAWCLIC portfolio (BEV electronics, traction motors, traction
batteries, heat pumps, data centres, robots) shares the same underlying recovery
engine (`RAWCLICRecoveryModel`, Option A — single engine, no duplicated copies),
the same canonical secondary raw materials (aligned with read-only
`../RAWCLICMaterials/`), and overlapping metallurgical/mechanical recovery
processes.

The common database under `data/database/` lets every product case:
1. Share one identical `case.xlsx` layout (`source`, `processes`, `TCs`,
   `TCs_improved`, `_lists`) with standardized column order:
   `Input_FlowID, Input_layer, Input_layer_key, Output_FlowID, TC_target_layer, TC_target_key, value_min, value, value_max, process, technology, source[, variant]`.
2. Auto-fill transfer coefficients from one audited library rather than
   re-entering them case by case.
3. Run seamlessly on **two data tiers** without changing model code:
   - **Simple tier (immediate):** local `inputs.csv` + `composition.csv` (deterministic
     or lightweight MC) for fast turnaround on simplified datasets (e.g., heat pump
     `scenario_1_simplified`).
   - **Full tier (verified production):** full 200,000-draw upstream `.npy` exports
     (e.g., `RAWCLICStockAndFlow`, `RAWCLICHeatPumpComposition`), audited against
     `../StatisticalTests` and `../FigureTests`.

## 2. Database Files (`data/database/`)

| File | Role |
|---|---|
| `materials.csv` | Canonical materials, alloys, and elements — **metals and alloys strictly first** (`01_ferrous_steel`, `02_copper_brass`, `03_aluminium`, `04_magnets_ree`, `05_battery_metals`, `06_pcb_electronics_metals`), assemblies next, non-metals (`90_non_metals_other`) and `rest` (`99_unspecified_rest`) strictly last. Linked read-only to `../RAWCLICMaterials/`. |
| `processes.csv` | Canonical `(process_id, process, technology)` catalogue with allowed `keyed_at`, `Input_layer` (including same-layer refining such as `material -> material`), and output roles (`intermediate`, `recovered`, `loss`, `handoff`). |
| `transfer_coefficients.csv` | Canonical TCs across `current` (`TCs`) and `improved` (`TCs_improved`) periods, with `[value_min, value, value_max]` bounds in `[0, 1]`, provenance (`source`), and explicit `status`. |
| `recovery_database.xlsx` | Formatted Excel view synchronized with the CSVs (`read_me`, `materials`, `processes`, `transfer_coefficients`), with placeholders highlighted in amber and non-metals in grey. |

## 3. Evidence Status & Safety Guards

Every row in `transfer_coefficients.csv` carries an explicit `status`:
- `measured` — direct plant/teardown measurement.
- `literature` — published peer-reviewed or technical report coefficient.
- `estimated` — explicitly assumed/estimated value with realistic uncertainty bounds.
- `rule_fixed` — structural rule (e.g., `rest -> loss = 1.0`).
- `placeholder` — temporary stand-in (highlighted in amber; **never auto-filled**
  by `tools/fill_case_from_db.py` unless `--include-placeholders` is explicitly passed).

## 4. Lookup Cascade & Commands

`tools/fill_case_from_db.py` fills blank rows in any product's `case.xlsx` using a
strict 3-level lookup that never overwrites manual overrides and never guesses when
conflicting DB rows exist (ambiguous rows are left blank and listed):
1. **L1 (`exact`):** `(process_id, input_layer, input_key, target_layer, target_key, output_role, output_stream, period, variant)`
2. **L2 (`stream`):** `(process_id, target_layer, target_key, output_role, output_stream, period, variant)` (component-independent)
3. **L3 (`role`):** `(process_id, target_layer, target_key, output_role, period, variant)` (when flow names differ across products, e.g., `F4-0_steel` vs. `F_fe_recovered`)

```bash
# Harvest / rebuild database from active cases + read-only ../RAWCLICMaterials/
./.venv/bin/python tools/build_recovery_db.py

# Dry-run auto-fill on any product case
./.venv/bin/python tools/fill_case_from_db.py --dry-run data/<case_folder>

# Apply auto-fill (preserves existing manual values, skips placeholders)
./.venv/bin/python tools/fill_case_from_db.py data/<case_folder>
```

## 5. Initial Harvest Snapshot (`2026-12-12`)

Seeded from the 8 active cases (`bev_electronics_wiring`, `bev_electronics_boards`,
`tractionmotor`, `battery_lfp`, `battery_lmfp`, `battery_nmc_high`, `battery_sodium`,
`battery_solid_state`) plus read-only `../RAWCLICMaterials/`:
- `materials.csv`: **3,344 rows** (3,340 metals/alloys/assemblies; 4 non-metals/rest)
- `processes.csv`: **31 canonical processes**
- `transfer_coefficients.csv`: **1,060 rows** (`422` literature, `272` estimated, `84` rule_fixed, `282` placeholder)
