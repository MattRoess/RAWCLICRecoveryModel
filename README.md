# `RAWCLICRecoveryModel` — General Time-Resolved Material Recovery Model

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein  

A unified, product-agnostic, time-resolved hierarchical Material Flow Analysis (MFA) recovery model with full Monte Carlo uncertainty propagation (`PCG64DXSM`, exact rejection conditioning), UNEP (2013) Metal Wheel thermodynamics validation, 6-metric Global Sensitivity Analysis (GSA), and `FigureTests v0.11.0`-compliant figures.

Start here (Zero Command Line — Local Web App): double-click **`Launch_Recovery_Model.command`** (macOS) or **`Launch_Recovery_Model.bat`** (Windows), or open **`app.py`** in Positron.  
- **Illustrated Web App Guide (PDF / MD):** **[documentation/WEBAPP_USER_GUIDE.pdf](documentation/WEBAPP_USER_GUIDE.pdf)** / **[documentation/WEBAPP_USER_GUIDE.md](documentation/WEBAPP_USER_GUIDE.md)**  
- **Full Model & Pipeline User Guide (PDF / MD):** **[documentation/USER_GUIDE.pdf](documentation/USER_GUIDE.pdf)** / **[documentation/USER_GUIDE.md](documentation/USER_GUIDE.md)**  
- **Database & Metal Wheel Architecture:** **[documentation/DESIGN_recovery_database.md](documentation/DESIGN_recovery_database.md)**

---

## Sequential Pipeline (`00` → `05`, plus `99`)

There are **no product-specific scripts** and **no Python edits needed to run a study**. Every study is defined as a row in `data/database/studies.csv` (or gitignored `data/raw/database_local/studies.csv` for unpublished datasets), with plain-English display labels in `translations.csv`. Open **`params.xlsx`** in Excel, edit only the light-blue `value` cells (using the dropdowns for `run.study`, units, and theme), save, and press Run in order:

| Stage | Script | Purpose |
|---|---|---|
| **00** | `00_parameters.py` | Read & validate your settings from `params.xlsx`, list studies from `studies.csv`, check upstream draw paths, refresh `params.xlsx` & `documentation/PARAMETER_REFERENCE.md`. |
| **01** | `01_database_and_translations.py` | Sync the 7-table colour-coded common database (`data/database/` + optional gitignored `data/raw/database_local/`) and inspect/fill blank TCs in active `case.xlsx` workbooks (`--fill`, `--metal-wheel-zeros`). |
| **02** | `02_check_inputs.py` | Validate composition closure, TC sum-to-one, layer structure, duplicates, `tc_type`, and UNEP Metal Wheel rules (`WARNING [MW]`). |
| **03** | `03_run_model.py` | Run deterministic solve and generate flowsheet schema (`structure.png`, `structure_coefficients.png`) plus detailed process-mode, component-split, and alloy-banded Sankey diagrams (`deterministic/total.png`, optional `total_by_<level>.png`, configured via `figures.sankey_*`). |
| **04** | `04_run_monte_carlo.py` | Run Monte Carlo (`200,000` draws by default; pass `--draws=10000` for fast checks), compute MCSE, split-half `W1 / IQR`, and 6-metric GSA; write 10-sheet `recovery_results.xlsx` (including `Material fate` and `Sensitivity (GSA)`) and all publication figures. |
| **05** | `05_combine_cases.py` | *(Optional)* Combine multi-stream studies per draw across canonical metal groups defined in `materials.csv` and `studies.csv`. |
| **99** | `99_check_all.py` | Run the full verification suite (`--code`: 10 suites, 197 checks; or omit `--code` to also verify the active case end-to-end). |

```bash
./.venv/bin/python 99_check_all.py --code   # verify code, Web App & statistical V&V suites (10/10)
./.venv/bin/python 99_check_all.py          # verify code AND run active case pipeline
```

---

## Two Supported Input Tiers (Any Stock-and-Flow Output Over Time)

1. **Simple Local Tier (`inputs.csv` + `composition.csv` + `case.xlsx`):** Drop time-series outflows and 4-layer nested composition CSVs alongside a standardized `case.xlsx` (`processes`, `TCs`, optional `TCs_improved` for time ramping).
2. **Full Upstream Tier (`.npy` Stock-and-Flow Draws):** Read paired `(n_years, n_draws)` NumPy arrays directly in memory from any upstream Stock-and-Flow export (`RAWCLICStockAndFlow`, `RAWCLICHeatPumpComposition`, etc.) configured via the `source` sheet in `case.xlsx` — no intermediate CSV export needed.

> **Confidentiality:** Keep unpublished datasets strictly inside gitignored `data/raw/<case>/` and private overlays inside `data/raw/database_local/`. Public database builds explicitly refuse private paths.

---

## Setup

No conda required. See [documentation/SETUP.md](documentation/SETUP.md) and [documentation/USER_GUIDE.md](documentation/USER_GUIDE.md).

```bash
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
```

Any interpreter works — each numbered script automatically re-executes inside `.venv` with the repository root as its working directory (macOS and Windows).

---

## Layout

```text
app.py          One-click Local Web App (New Study Wizard, TC Editor, DB, Run Pipeline, Gallery)
Launch_Recovery_Model.{command,bat}  Double-click macOS / Windows launchers (zero command line)
00..05, 99      Sequential generic pipeline stages (press Run in order)
data/database/  7-table common database + Metal Wheel + translations + studies (CSV + Excel)
data/           Public case folders & reference fixtures (data/raw/ is gitignored)
src/            Core engines, Monte Carlo, sensitivity (GSA), Metal Wheel DB, Web App & plotting
tools/          Case skeleton generator, DB builder/filler, and diagnostic utilities
tests/          10 automated test suites (197 checks, incl. statistical V&V & Web App tests)
fonts/Luciole/  Bundled CC BY 4.0 Luciole fonts for FigureTests v0.11.0 compliance
documentation/  WEBAPP_USER_GUIDE.pdf, USER_GUIDE.pdf, and DESIGN_recovery_database.md
```

---

## Licence

All code, pipeline stages (`00`–`05`, `99`), Monte Carlo, sampling, and GSA modules,
validation and mass-balance modules, common process/material/Metal-Wheel/TC database and tools (`src/recovery_db.py`,
`src/sensitivity.py`, `data/database/`, `tools/`), test suites (`tests/`), case workbooks, and documentation written for
this repository are the original work of **Empa, Matthias Roesslein** (`Copyright © 2026 Empa,
Matthias Roesslein`) and are licensed under
[Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/)
(CC BY 4.0): you may share and adapt them, commercially too, as long as you give credit,
link to the licence and say if you changed anything. The full text is in [LICENSE](LICENSE).

**Strictly restricted third-party licences (not applied to any other code in this repository):**
- **MIT License — strictly limited to the pure upstream recovery-model solver code only:**
  Only the unmodified upstream portions of the two received solver engines
  (`src/recovery_model_LA.py` and `src/recovery_model_optimized.py`) and the received test fixture
  `data/reference/basic_test/` originate from
  [FutuRaM-Project/FutuRaM-Recovery-Model](https://github.com/FutuRaM-Project/FutuRaM-Recovery-Model)
  under the **MIT License** (`Copyright (c) 2026 FutuRaM Project`). The MIT License does **not**
  apply to any other file, stage, Monte Carlo module, database, tool, or documentation in this
  repository; subsequent Empa modifications to those two solver files remain
  `Copyright © 2026 Empa, Matthias Roesslein` (CC BY 4.0) and are documented in
  `documentation/DEFECTS.md`. Upstream methodology paper: de Vries, H., Perello-y-Bestard, A.,
  Yamamoto, T., Istrate, R., Barbarossa, V., & Mogollón, J. M. (2026),
  https://doi.org/10.5281/zenodo.23342083 (CC BY 4.0).
- `fonts/Luciole/` carries the **CC BY 4.0** licence (see `fonts/Luciole/LICENSE.txt`).
- `doc/User guide.docx` (Harmjan de Vries) and the journal article in `documentation/BatteryStudy/`
  stay under the terms of their respective rights holders.
