# Recovery model — BEV electronics

Computes what is recovered from end-of-life vehicle electronics, with full
uncertainty. Inflow and composition come straight from the upstream
stock-and-flow model; transfer coefficients are the part you write.

## Running it

```bash
./.venv/bin/python 99_check_all.py          # the code AND your case
./.venv/bin/python 99_check_all.py --code   # the code only
```

Two separate questions, answered separately:

- **The code** — the six test suites. They run entirely against the fixed
  fixtures in `data/reference/`, so **nothing you do to your coefficient
  table can make them fail.** Use `--code` while a coefficient table is half-written.
- **Your case** — the pipeline and mass balance on your data. A failure there
  names your table, not the model.

Neither asserts any particular coefficient value: mass balance holds for any
well-formed table, because it is a property of the coefficients summing to 1,
not of what they sum from. Change every number in the `TCs` sheet and every check
here is still meaningful.

The individual stages, in order:

| | |
|---|---|
| `00_parameters.py` | Regenerate `params.xlsx` from the settings. `--check` prints them. |
| `stages/01_check_inputs.py` | Validate the tables and report what they total to. |
| `stages/02_run_model.py` | Solve, and draw the Sankeys and the structure diagram. |
| `stages/03_run_monte_carlo.py` | Solve over many draws; write the summary, the workbook and the MC figures. |

`tools/make_skeleton.py` is **not** a stage. It writes the TC rows that need a
number, from the `processes` table, and is run when the network changes — not on
every run.

## Not specific to vehicles

The item being modelled is data, not code. `data.product`,
`data.inflow_flow_id`, `data.groups`, `data.material_suffix` and
`data.group_marker` are settings, so a different recovery item — a panel, a
battery, anything upstream exports in the `<child>__<parent>.npy` layout — is a
settings change.

`tests/test_generality.py` proves it rather than asserting it: it builds a
photovoltaic-panel dataset sharing no name with the vehicle case, and puts it
through the same code — read, derive `rest`, solve, close mass balance, run the
Monte Carlo. If someone re-specialises the code, that suite fails.

Any interpreter works — each script re-executes itself under `.venv`.

## Where the numbers come from

**There is no import step.** The inflow and composition are read from the
upstream draws in memory, on every run, and nothing is written in between:

```
RAWCLICStockAndFlow/data/processed/element_draws/<scenario>/<flow>/*.npy
        |   read directly, per src/upstream.py
        v
    the model
```

A case folder therefore holds only what a person writes:

```
data/bev_electronics/input_data/
    case.xlsx
        processes    the flow network -- seven lines
        TCs          the transfer coefficients
```

The upstream stage only exports the years named in its own settings
(`materials.bev_electronics_element_draws_years`). Within those, `run.years`
selects: blank for all, `'2040'`, `'2030-2050'`, or `'2030-2050,5'`.

## Settings

Everything is in **`src/params_schema.py`**, each value with a comment saying
what it does. Edit there, then run `00_parameters.py`. `params.xlsx` and
`documentation/PARAMETER_REFERENCE.md` are reports — editing them changes
nothing.

The ones that change most: `data_folder`, `years`, `data.groups`
(which electronics domains to include), `data.draws`, `working_unit`.

## Growing the case one component at a time

`tools/make_skeleton.py` **merges**: values already filled in are kept, rows for
new resources are added blank, rows whose resource no longer exists are dropped.
So the intended way to work is:

```python
groups = ('Wiring',)              # one domain, eight rows
groups = ('Wiring', 'Motors')     # re-run the skeleton, fill the new rows
groups = ()                       # all of them
```

## Layout

```
00..04, 99      the stages, in the order you run them
src/            the model
tests/          six suites, 106 checks
tools/          make_skeleton.py, make_carcomposition_tcs.py (the TC tables),
                compare_engines.py, plot_structure.py, compare_sum_rules.py,
                tc_worklist.py, filling_sheet.py
data/    bev_electronics (the real case)
                (every row measured, for testing), reference/ (fixtures)
documentation/  start at documentation/README.md
```

## Two things that are easy to misread

**Rows are nested.** A row at element depth is *part of* its material row, not
an addition to it, so summing the `Value` column counts the same mass up to four
times. Any aggregate must pick one depth first.

**Most of the mass is unspecified.** On the real data, 71% of the motors is not
in any tracked element. `src/rest.py` derives a `rest` child for it and treats
it as unrecovered, which makes every recovery figure a **lower bound**.

## Setup

No conda. See [documentation/SETUP.md](documentation/SETUP.md).

```bash
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
```

## Licence

All code, pipeline stages (`00`–`05`, `99`, `stages/`), Monte Carlo and sampling modules,
validation and mass-balance modules, common process/material/TC database and tools (`src/recovery_db.py`,
`data/database/`, `tools/`), test suites (`tests/`), case workbooks, and documentation written for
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
- `doc/User guide.docx` (Harmjan de Vries) and the journal article in `documentation/BatteryStudy/`
  stay under the terms of their respective rights holders.
