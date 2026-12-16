# Documentation index

Written 2026-08-14, after a review of the inherited code. The point of these
documents is that the next working session starts from something written down
rather than from anyone's recollection.

| Document | What is in it |
|---|---|
| **[USER_GUIDE.md](USER_GUIDE.md)** / **[USER_GUIDE.pdf](USER_GUIDE.pdf)** | **Start here (full model guide).** End-to-end `00` → `05` pipeline, simple CSV & upstream `.npy` input tiers, 7-table common database + Metal Wheel, output interpretation, and troubleshooting. |
| **[WEBAPP_USER_GUIDE.md](WEBAPP_USER_GUIDE.md)** / **[WEBAPP_USER_GUIDE.pdf](WEBAPP_USER_GUIDE.pdf)** | **Zero-command-line Web App guide.** Launching `app.py`, 4-step New Study Wizard, TC editor, database CRUD, version history, and results browser. |
| **[gemini/HANDOVER.md](gemini/HANDOVER.md)** | **Current session handover.** Latest repository status, verification results, and active next steps. |
| **[RUNNING.md](RUNNING.md)** | Quick reference for running the numbered pipeline stages and setting active parameters. |
| [SETUP.md](SETUP.md) | Getting running on a new machine: Python 3.14 without conda, the venv, and Positron. Start here on a fresh Mac. |
| [MODEL_MECHANICS.md](MODEL_MECHANICS.md) | How the model actually computes a result. The nesting rule, how composition and TCs are applied, what the two engines do differently by design. Read this first. |
| [DEFECTS.md](DEFECTS.md) | Every defect and engine divergence found, each with a measurement and a one-command reproduction. |
| [BATTERY_COEFFICIENTS.md](BATTERY_COEFFICIENTS.md) | The battery study's 2,746 transfer coefficients, by process family and element, with provenance — and what they cannot do. |
| **[BATTERY_ROUTES.md](BATTERY_ROUTES.md)** | **The five battery cases** — LFP, LMFP, NMC_high, sodium, solid-state — each with its own roads, three sets of coefficients (`own`, `BAU`, `REC`) chosen by one setting, where every number comes from and which are placeholders, the paper's anomalies, the findings about `data/battery`, and the upstream export they read. |
| [SPEC_04_03_sample_the_count.md](SPEC_04_03_sample_the_count.md) | For RAWCLICStockAndFlow: `04_03` does not sample the vehicle count, so every traction interval is 3-7x too narrow. The change, and everything else still a scalar. |
| [DIALOG.md](DIALOG.md) | The whole conversation, both sessions merged in time order, 2026-08-17 to 2026-09-30. What was said; what was run is in `git log`. |
| [FAILURES.md](FAILURES.md) | What Claude got wrong, when, who caught it and what now stops it. Six recurring patterns at the end. |
| [DESIGN_tc_table.md](DESIGN_tc_table.md) | How to build the TC table so that sum-to-1 holds by construction. Proposal, with a worked example in `data/reference/template`. **Both cases now have tables built this way** — what they lack is measured numbers, not structure. See CASES.md for the rules as implemented. |
| **[DESIGN_recovery_database.md](DESIGN_recovery_database.md)** | **Common Process, Material & TC Database (`data/database/`):** schema, metals-first ordering, placeholder/ambiguity guards, and how `tools/build_recovery_db.py` + `tools/fill_case_from_db.py` populate any product's `case.xlsx` uniformly. |
| [DESIGN_04_01_carcomposition.md](DESIGN_04_01_carcomposition.md) | What it would take to read stage 04_01 (car composition) as well as 04_02. Effort estimate, layer mapping, and a made-up TC table on the real component and material names. **Built 2026-08-21** — see `data/carcomposition_mockup`, and the document's own record of what building it proved the estimate had wrong. |
| [DESIGN_monte_carlo.md](DESIGN_monte_carlo.md) | The design problem for the Monte Carlo version: architecture, the compute budget, sampling asymmetric triangulars, and how to sample under the sum-to-1 constraint. **Built 2026-08-20** — see `src/monte_carlo.py`. |
| [HANDOVER.md](HANDOVER.md) | Picking the work back up: where both pipelines stand, what is real and what is a placeholder, what changed upstream and what did not, what to do next, what will bite you, and how to work with this user. |
| **[FILLING_IN.md](FILLING_IN.md)** | **How to open the case workbook and put real numbers in it.** Short. Which rows matter first, what the three value columns mean, and the one column not to touch. |
| [CASES.md](CASES.md) | One model, one case per upstream stage. The three tables a case carries, what `source` says (including `chemistries`), how to fill the coefficients in, how a case holds several versions of its coefficients (`variant`), and how to add 04_03 or 04_04 without touching the settings. |
| [PARAMETER_REFERENCE.md](PARAMETER_REFERENCE.md) | Every setting, its current value, and what changing it does. Generated from `src/params_schema.py` — do not edit by hand; edit the settings file. |

The input file format is specified in `../doc/User guide.docx` (Harmjan de
Vries, 21-11-2024) and the upstream FutuRaM methodology technical report
(de Vries et al., 2026, https://doi.org/10.5281/zenodo.23342083). Those documents
define the hierarchical MFA equations and input schema; MODEL_MECHANICS.md covers
the exact implementation behaviour and Empa extensions.

## Everything is a file you press Run on

Nothing in this project needs a terminal, and nothing takes an argument.
`00_parameters.py`, `01_database_and_translations.py`, `02_check_inputs.py`,
`03_run_model.py`, `04_run_monte_carlo.py`, `05_combine_cases.py`,
`99_check_all.py`, `app.py`, and the utilities in `tools/` each do one step,
reading active settings from `params.xlsx` (falling back to defaults in
`src/params_schema.py`). See [USER_GUIDE.md](USER_GUIDE.md) and
[WEBAPP_USER_GUIDE.md](WEBAPP_USER_GUIDE.md).

Read MODEL_MECHANICS.md section 4 before reading a coefficient total -- the
grouping it uses is not the obvious one, and the obvious one produces numbers
that are not quantities.

## Seeing the flows

**How the model is wired** -- every flow, every process, and the transfer
coefficients behind each arrow, nothing scaled by mass -- is
`tools/plot_structure.py`, and `run.draw_structure` decides whether an ordinary
run draws it too.

**How much mass goes where** is the Sankeys, and they are drawn by every run, so
there is nothing separate to press. That is deliberate: a Sankey is a picture of
a RESULT, so a run that produced numbers without the matching picture is exactly
how the two drift apart. The structure diagram is different -- it describes the
TC table rather than a result, and changes only when that table changes.

Both render through matplotlib, so every requested format comes from one drawing
and they cannot disagree. Which formats, which resolution, which palette are
settings in `src/params_schema.py` (`figures.*`), not flags.

Figures land in `figures/<case>/`, one folder per case, with the same names in
each so the two pipelines compare directly.

## Years and scenarios

**Years**: `years` in `src/params_schema.py`.

| setting | runs |
|---|---|
| `''` | every year in the data |
| `'2040'` | that one year |
| `'2030-2050'` | that range, every year in it |
| `'2030-2050,10'` | that range, every 10th year |
| `',10'` | every 10th year of the whole data |

Real inflow data is annual — the upstream arrays run 1975 to 2070 — so a step
is usually what you want: it keeps the shape of the trajectory while cutting
its size. The step counts by year value rather than by row, so a gap in the
data does not shift everything after it.

Several years in one run is normal, unlike scenarios which are one per run.
It matters under the Monte Carlo: 200,000 draws × 96 years is the memory
problem in DESIGN_monte_carlo.md §2, and the year axis is the most direct lever
on it.

## Scenarios

**One run is one scenario, across all its years.** Set `scenario` in
`src/params_schema.py` and run; run the others separately. Each writes to its
own folder, `output_data/<scenario>/`, so results accumulate rather than
overwrite.

Scenarios are declared by the data, not by a list: the distinct values in
`inputs.csv`'s optional `Scenario` column are the scenarios that exist. If that
column is absent — as it is in every case folder here today — there is no
scenario dimension and the setting stays blank. If it is present and the
setting is blank, the run stops and lists what it found rather than guessing.

**Comparing scenarios is analysis, not modelling.** The model produces one
scenario's numbers and stops. Reading several `output_data/<scenario>/` folders
and putting them side by side is a separate step, deliberately kept outside the
model so it does not grow a reporting layer.

Why not solve them together: they are independent — this model is pure
flow-through with no stock carried between runs — so nothing is shared but the
time spent reading three CSVs. Under the Monte Carlo it actively costs, since
memory is already the binding constraint (DESIGN_monte_carlo.md §2). Separate
runs also means several scenarios on several cores, and a failure that loses
one rather than all of them.

## Verifying the model still works

Both engines reproduce the committed reference result exactly:

```bash
./.venv/bin/python tools/compare_engines.py data/reference/basic_test
```

Expected: 180 rows, largest engine difference on the order of 1e-15.

That last figure varies slightly between runs. This is expected and understood:
the LA engine's encoding order depends on Python's hash randomisation, which
changes the floating-point accumulation order in its sparse solve. See
DEFECTS.md §3.5. The optimized engine is bit-identical across runs.
