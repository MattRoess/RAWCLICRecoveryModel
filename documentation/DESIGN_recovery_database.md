# Design: Common Data-Driven Recovery Database (Processes, Materials, Metal Wheel, TCs, Translations & Studies)

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein  
**Date:** 2026-12-12

## 1. Purpose & Zero-Hardcoding Principle

Every product in the RAWCLIC portfolio shares ONE unified recovery engine
(`RAWCLICRecoveryModel`, Option A — no duplicated code copies), ONE standardized
`case.xlsx` layout, and ONE data-driven database under `data/database/`.

**Zero hardcoding in Python:** No product names, material/alloy names, metal lists,
synonym maps, flow labels, carrier-metal mappings, or study lists are hardcoded in
Python. All domain vocabularies live in editable CSV/Excel tables under
`data/database/` (automatically seeded/updated by code while preserving every manual
edit) and can be extended or overridden locally via a gitignored private overlay
(`data/raw/database_local/`) for unpublished datasets.

The unified engine supports **two data tiers** without code changes:
- **Simple tier (`input_mode = local`):** local `inputs.csv` + `composition.csv` +
  `case.xlsx` (supporting full `source` metadata, `TCs_improved` ramping, optional
  `Year`, `tc_type`, and Monte Carlo) for fast turnaround on simplified datasets.
- **Full tier (`input_mode = upstream`):** full 200,000-draw upstream `.npy`
  exports (e.g., `RAWCLICStockAndFlow`, `RAWCLICHeatPumpComposition`).

## 2. Database Tables (`data/database/` & Optional Private Overlay)

| Table (`*.csv` + sheet in `recovery_database.xlsx`) | Role |
|---|---|
| `material_rules.csv` | Data-driven metals-first priority rules (`priority_rank`, `material_group`, `is_metal`, `match_type`, `pattern`, `canonical_resource`, `display_name`). Edit here to classify any new alloy, component, or non-metal with zero Python edits. |
| `materials.csv` | Canonical materials, alloys, and elements — **metals and alloys strictly first**, assemblies next, non-metals and `rest` strictly last. Seeded read-only from `../RAWCLICMaterials/` + harvested public cases; carries `canonical_resource`, `display_name`, and `aliases` (manual edits preserved). |
| `processes.csv` | Canonical `(process_id, process, technology, display_name, carrier_system)` catalogue with allowed `keyed_at`, `default_input_layer` (including same-layer refining such as `material -> material`), output roles (`intermediate`, `recovered`, `loss`, `handoff`), and Metal Wheel `carrier_system` links. |
| `metal_wheel.csv` | **UNEP (2013) / Reuter et al. (2019) / Nakajima et al. (2010, 2011) Metal Wheel** metallurgical thermodynamics reference (`carrier_system`, `carrier_name`, `element_symbol`, `element_name`, `ring`, `ring_label`, `primary_fate`, `tc_type_default`, `typical_recovery_mode`, `typical_recovery_min`, `typical_recovery_max`, `tramp_risk`, `source`, `notes`). Maps elements across 10 carrier-metal systems into Rings 1–4 (`carrier`, `recovered_co_product`, `alloy_retention`, `slag_gas_loss`). |
| `transfer_coefficients.csv` | Canonical TCs across `current` (`TCs`) and `improved` (`TCs_improved`) periods, column order **`value, value_min, value_max`** in `[0, 1]`, explicit **`tc_type`** (`recovery`, `retention`, `routing`, `loss`), `is_residual`, compound `variant` tags (`tc_set=own\|REC`), provenance (`source`), and explicit `status`. |
| `translations.csv` | Auto-generated & user-editable plain-English display names (`scope`, `raw_name`, `display_name`, `canonical_key`, `origin=auto\|manual`). Manual edits are preserved across rebuilds. |
| `studies.csv` | Study presets (`study_id`, `data_folder`, `scenario`, `years`, `variants`, `resources`, `combine_title`, `description`, `harvest_public`) loaded dynamically by `src/params_schema.py` and `05_combine_cases.py`. |
| `recovery_database.xlsx` | Formatted Excel view synchronized with all 7 CSV tables (`read_me` + 7 sheets; placeholders in amber, non-metals in grey). |

### Confidentiality: Layered Public + Private Local Overlay
Because `RAWCLICRecoveryModel` is a **public** GitHub repository:
- `data/database/` holds **only** published / public cases (`tools/build_recovery_db.py` explicitly refuses private paths such as `data/raw/` or `data/heat_pump*`).
- Unpublished datasets keep their private material rules, translations, studies, and TCs in a gitignored local overlay folder (e.g., `data/raw/database_local/`) referenced via `--local-db=...` or `local_db` in the case's `source` sheet. At lookup time, local overlay rows override/extend public rows seamlessly.

## 3. Metal Wheel Integration & `tc_type` Accounting

Every transfer coefficient carries an optional **`tc_type`** tag (validated by `stages/01_check_inputs.py`, preserved through `src/recovery_model_optimized.py`, and reported in `recovery_results.xlsx`):
- **`recovery`** — element/metal recovered as a purified secondary product (Metal Wheel Rings 1–2, e.g., Cu in Cu smelting, Au/Ag/PGMs in Cu refinery anode slimes).
- **`retention`** — element dissolved/retained inside the host metal alloy without separation (Metal Wheel Ring 3, e.g., Cr/Ni/Mn retained in steel melt or Si/Mg retained in cast Al alloy — tracked separately from purified recovery so alloy-retained metals are never conflated with separated element recovery, and tramp risks such as Cu in Fe steel are flagged!).
- **`routing`** — physical sorting / dismantling / shredding transfer to an intermediate stream.
- **`loss`** — irreversible loss to slag, dross, flue dust, off-gas, or landfill (Metal Wheel Ring 4, e.g., Al/Mg/REE oxidized into Fe or Cu smelter slag).

### Automatic Metal Wheel Checks & Zero-Fill
1. **Validation (`01_check_inputs.py`):** Emits `WARNING [MW]` whenever a case claims >5% recovery for a Ring-4 thermodynamically lost element, labels a Ring-3 alloy-retained element as purified `recovery`, or routes a high-risk tramp element (e.g., Cu or Sn into `Fe_steel`, Fe into `Al_remelting`) into the melt.
2. **Optional Physics-Guided Fill (`--metal-wheel-zeros`):** `tools/fill_case_from_db.py --metal-wheel-zeros` automatically populates unambiguous Ring-4 non-recoverable elements (`value = 0.0` to metal, `1.0` to slag/loss) and assigns default `tc_type` labels (`recovery` / `retention` / `loss`) without overriding any literature or measured TC.
3. **Reporting (`src/report.py`):**
   - `Recovered` sheet separates **separately recovered** vs **retained in alloy** and reports MCSE (`mcse mean`, `mcse P2.5`, `mcse median`, `mcse P97.5`) plus split-half `W1 / IQR`.
   - `Material fate` sheet partitions every resource's terminal leaf mass into `separately recovered`, `retained in alloy`, `lost`, and `handed on`, closing to `< 1e-12` relative error.
   - `Sensitivity (GSA)` sheet reports the 6-metric given-data GSA suite (PRCC, SRRC, Gamboa Rank-Sobol `S1`, Chatterjee `ξ_n` + BH-FDR `q`, Borgonovo `W1`, Da Veiga `R²-HSIC`, and Shapley variance share summing to `R²`).

## 4. Evidence Status & Safety Guards

Every row in `transfer_coefficients.csv` carries an explicit `status`:
- `measured` — direct plant/teardown measurement.
- `literature` — published peer-reviewed or technical report coefficient.
- `estimated` — explicitly assumed/estimated value with realistic uncertainty bounds.
- `rule_fixed` — structural rule (e.g., `rest -> loss = 1.0`) or Metal Wheel Ring-4 thermodynamic zero.
- `placeholder` — temporary stand-in (**never auto-filled** unless `--include-placeholders` is explicitly passed).

## 5. Standardized Case Layout & Workflow Commands

Every product's `case.xlsx` uses one uniform column order:
`Input_FlowID, Input_layer, Input_layer_key, Output_FlowID, TC_target_layer, TC_target_key, value, value_min, value_max, process, technology, source[, tc_type][, variant][, is_residual]`

`tools/fill_case_from_db.py` uses a strict 3-level lookup cascade (preserving manual overrides, compound variant tags via `case_tables.parse_tag()`, header styling, and Excel `_lists` dropdowns, and refusing conflicting ambiguous rows):
1. **L1 (`exact`):** `(process_id, input_layer, input_key, target_layer, target_key, output_role, output_stream, period, variant)`
2. **L2 (`stream`):** `(process_id, target_layer, target_key, output_role, output_stream, period, variant)`
3. **L3 (`role`):** `(process_id, target_layer, target_key, output_role, period, variant)`

```bash
# 1. Build/sync the public common database from studies.csv + read-only ../RAWCLICMaterials/
./.venv/bin/python tools/build_recovery_db.py

# 2. Build a private gitignored local overlay for unpublished cases
./.venv/bin/python tools/build_recovery_db.py --local-out=data/raw/database_local data/raw/heat_pump_simplified

# 3. Generate/merge a standardized skeleton (with tc_type, Metal Wheel checks, reachability pruning, and DB fill)
./.venv/bin/python tools/make_skeleton.py --improved --reachable --with-tc-type --metal-wheel --fill-from-db data/<case>

# 4. Fill blank TCs in an existing case workbook from public DB (+ optional local overlay & Metal Wheel Ring-4 zeros)
./.venv/bin/python tools/fill_case_from_db.py --dry-run --metal-wheel-zeros data/<case>
./.venv/bin/python tools/fill_case_from_db.py --local-db=data/raw/database_local --metal-wheel-zeros data/<case>

# 5. Validate, solve, and run Monte Carlo + GSA + FigureTests-compliant plots on any case folder
./.venv/bin/python stages/01_check_inputs.py data/<case>
./.venv/bin/python stages/02_run_model.py data/<case>
./.venv/bin/python stages/03_run_monte_carlo.py data/<case>
```

## 6. Current Public Harvest Snapshot (`2026-12-12`)

Seeded from the 8 public cases listed in `data/database/studies.csv` plus read-only `../RAWCLICMaterials/`:
- `material_rules.csv`: **155 rules** (metals/alloys strictly first; non-metals and `rest` last)
- `materials.csv`: **3,344 rows** (3,340 metals/alloys/assemblies; 4 non-metals/rest)
- `processes.csv`: **31 canonical processes** (10 linked to Metal Wheel `carrier_system`)
- `metal_wheel.csv`: **191 rows** across **10 carrier-metal systems** (UNEP 2013 / Reuter et al. 2019 / Nakajima et al. 2010–2011)
- `transfer_coefficients.csv`: **1,060 rows** (`422` literature, `272` estimated, `84` rule_fixed, `282` placeholder; `tc_type`: `loss=524, routing=296, recovery=240`)
- `translations.csv`: **183 auto-generated display labels** (editable; manual edits preserved)
- `studies.csv`: **4 study definitions** (`electronics`, `tractionmotors`, `batteries`, `combined`)
