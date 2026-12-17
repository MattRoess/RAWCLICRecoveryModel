"""
src/params_schema.py
====================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

**This is the file you edit to change a setting.**

Every value the model uses is written below, with a plain-language comment
above it saying what it does and whether it is safe to change. Change a value,
save the file, and the next run uses it.

Then run:

    ./.venv/bin/python 00_parameters.py

which validates and refreshes `params.xlsx` and `documentation/PARAMETER_REFERENCE.md`
so that the written record matches what is actually set. Non-coders can edit the
light-blue `value` cells directly in `params.xlsx` (`current()` loads overrides
from `params.xlsx` automatically) or change defaults here.

Same arrangement as the stock-flow model -- parameters in code, Excel generated.

WHY THIS IS A MODULE AND NOT PART OF 00_parameters.py
-----------------------------------------------------
A file that is run directly is module `__main__`, so a class defined in it is
recorded as `__main__.Params` and cannot be resolved from any other script.
Defining these here, in a module that is only ever imported, keeps them
addressable as `src.params_schema.Params` from every stage.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields

FORMATS = ('svg', 'png', 'pdf')
THEMES = ('light', 'dark')
ENGINES = ('optimized', 'LA')


FORMAT_VERSION = 2


def _local_db_if_present():
    """Optional gitignored private overlay database, if created locally."""
    if os.environ.get('RECOVERY_PUBLIC_ONLY', '').strip().lower() in ('1', 'true', 'yes'):
        return None
    candidate = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             'data', 'raw', 'database_local')
    return candidate if os.path.isdir(candidate) else None


def _load_studies() -> dict[str, dict]:
    """Load study presets from `data/database/studies.csv` (+ optional local overlay)."""
    from src.recovery_db import DEFAULT_DB_DIR, load_studies_dict
    return load_studies_dict(db_dir=DEFAULT_DB_DIR, local_db=_local_db_if_present())


def _default_data_folder() -> str:
    """First configured study's folder from `studies.csv`, or template fallback."""
    studies = _load_studies()
    for name, cfg in studies.items():
        if name != 'combined' and cfg.get('run.data_folder'):
            return str(cfg['run.data_folder'])
    return 'data/reference/template'


def _default_variants() -> str:
    """Default variant selection from `studies.csv` (never hardcoded in Python)."""
    studies = _load_studies()
    combined = studies.get('combined', {})
    if combined.get('run.variants'):
        return str(combined['run.variants'])
    for cfg in studies.values():
        if cfg.get('run.variants'):
            return str(cfg['run.variants'])
    return ''


def _default_combine_cases() -> tuple[str, ...]:
    """Default combined cases from `studies.csv` (`combined` row), if present."""
    combined = _load_studies().get('combined', {})
    raw = str(combined.get('run.data_folder', '')).strip()
    return tuple(part.strip() for part in raw.split(';') if part.strip())


def _default_combine_whole() -> str:
    """Default combined title from `studies.csv` (`combined` row), if present."""
    from src.recovery_db import DEFAULT_DB_DIR, read_studies
    df = read_studies(db_dir=DEFAULT_DB_DIR, local_db=_local_db_if_present())
    if not df.empty:
        row = df[df['study_id'] == 'combined']
        if not row.empty and str(row.iloc[0]['combine_title']).strip():
            return str(row.iloc[0]['combine_title']).strip()
    return 'Combined recovery streams'


class ParameterError(ValueError):
    """Raised when the values below do not make sense together."""


# ======================================================================
#  THE SETTINGS.  Everything you would want to change is in this block.
#  Edit the value to the right of the '=' sign. Nothing else.
# ======================================================================

@dataclass
class RunParams:
    """What gets solved, and with which engine."""

    # ******************************************************************
    #  WHICH PIPELINE RUNS.  Set it here, then press Run on the stages in
    #  order: 00, 01, 02, 03 -- or 99 to run the checks and the pipeline.
    #
    #    'data/bev_electronics_wiring'  04_02  the wiring and the
    #                                                motors, as MATERIALS:
    #                                                copper, alalloy, fealloy
    #    'data/bev_electronics_boards'  04_02  the boards and the
    #                                                sensors, as ELEMENTS:
    #                                                Au, Ag, Pd, Cu, Nd
    #    'data/carcomposition_mockup'   04_01  whole cars, five
    #                                                drivetrains, as MATERIALS
    #    'data/battery'                 04_04  the pack, as ELEMENTS
    #                                                within COMPONENTS
    #    'data/tractionmotor'           04_03  the fleet: motors
    #                                                removed and disassembled,
    #                                                the rest shredded in the
    #                                                hulk, split at the
    #                                                review's step 2
    #
    #  SEVERAL AT ONCE, SEPARATED BY SEMICOLONS. Naming more than one runs
    #  every one of them, in the order written, exactly as a case set up with
    #  scenarios runs all of its scenarios:
    #
    #      data_folder = 'data/bev_electronics_wiring; '
    #                    'data/bev_electronics_boards'
    #
    #  STILL ONE STUDY PER CASE. They are different networks with different
    #  coefficients and different layers, so each one is solved, written and
    #  reported on its own. Several in one run saves the four edits and four
    #  presses it used to take -- it does not combine them into one answer.
    #
    #  THIS IS THE ONLY PLACE THAT SAYS WHICH. Every stage falls back to it,
    #  and the folder argument the numbered scripts take is an override for a
    #  one-off run, not a second place to keep the answer. Leaving it pointing
    #  at a case that is not the one being worked on is how a run of the boards
    #  gets mistaken for a run of the battery -- pressing Run passes no
    #  argument, so the setting is what decides.
    #
    #  Nothing else changes when you switch: each case carries its own data
    #  and its own coefficients in its own folder.
    # ******************************************************************
    # Named study from `data/database/studies.csv` (or gitignored
    # `data/raw/database_local/studies.csv`), e.g. 'electronics',
    # 'tractionmotors', 'batteries', or any custom study row added there.
    # Leave blank to run `data_folder` directly. Adding a new product or
    # Stock-and-Flow model requires only a row in `studies.csv` and display
    # labels in `translations.csv` -- never a new Python script.
    # SAFE TO CHANGE: yes.
    study: str = ''

    # One case folder holding an `input_data/`, written from the project root,
    # or several separated by semicolons. Default comes from `data/database/studies.csv`.
    # SAFE TO CHANGE: yes -- or pass case folder(s) directly to 02-04.
    data_folder: str = field(default_factory=_default_data_folder)

    # WHICH SCENARIO TO RUN.  Blank runs every scenario the case declares.
    #
    # LEFT BLANK ON PURPOSE. A scenario is a property of the CASE, not of the
    # settings: the reference cases carry no Scenario column at all, so naming
    # one here makes `chosen_scenario` refuse them -- 26 tests, tried. Blank
    # lets each case answer for itself, which is why `run.data_folder` alone
    # does not decide a run.
    #
    # BLANK MEANS ALL OF THEM, one pass each, in the order the case lists them:
    # the battery as S1, S2 and S3, the traction motor cases as EH, SH, UH and
    # mix. Naming one here narrows the run to that one.
    # See `src/upstream.scenarios_to_run`.
    #
    # 2026-09-25, CORRECTED. This used to say the battery was run with
    # `--scenario S1` on the command line, and that a blank setting stopped the
    # run and listed what it found rather than guessing. Neither is true any
    # more: the numbered stages take no arguments at all, and blank has meant
    # "all of them" since `scenarios_to_run` arrived.
    #
    # ONE PASS IS STILL ONE SCENARIO, across all its years. Scenarios are
    # independent here -- this model is pure flow-through, with no stock carried
    # between runs -- and solving several in one pass would cost: the memory
    # budget is already the binding constraint (DESIGN_monte_carlo.md
    # section 2). All of them from one press is a LOOP over passes, not one
    # larger solve.
    #
    # THE CASE LOOP PUTS THIS BACK between cases. The scenario loop writes the
    # current scenario into this field, so a run naming several cases restores
    # whatever is set here before each one. Without that, every case after the
    # first inherited the last scenario that ran and silently did only that one.
    #
    # Comparing scenarios is ANALYSIS, done afterwards on the output files. The
    # model produces each scenario's numbers and stops there.
    # SAFE TO CHANGE: yes -- it must name a scenario the case's own data has.
    scenario: str = ''

    # WHICH YEARS TO RUN.  Blank means every year the data holds.
    #
    #     ''               every year in inputs.csv
    #     '2030'           that one year
    #     '2030-2050'      that range, both ends included, every year in it
    #     '2030-2050,10'   that range, every 10th year: 2030, 2040, 2050
    #     ',10'            every 10th year of the whole data
    #
    # Real inflow data is annual -- the upstream arrays run 1975 to 2070 -- so
    # a step is usually what you want rather than the full trajectory. It keeps
    # the shape of the curve while cutting its size. The step counts by year
    # value, not by row, so a gap in the data does not shift everything after
    # it.
    #
    # Several years in one run is normal, unlike scenarios which are one per
    # run. Years are independent here too, but a result usually wants the
    # trajectory rather than a point.
    #
    # It matters for the Monte Carlo: 200,000 draws x 96 years is the memory
    # problem in DESIGN_monte_carlo.md section 2, and the year axis is the most
    # direct lever on it.
    # SAFE TO CHANGE: yes -- it must match at least one year present in the data.
    #
    # 2026-09-17: STEP 5, NOT 1, AND THE BATTERY IS WHY. Its upstream export
    # (`battery_recovery_draws`) holds 11 years, 2020-2070 step 5, while the
    # electronics export holds all 51. `05_combine_cases.py` refuses cases
    # whose spans differ -- they are added year by year -- so every case that
    # is combined has to run on the grid the battery has. Step 1 is still
    # correct for a case run on its own; it cannot be combined with the
    # battery until upstream exports the battery at every year.
    years: str = '2020-2070, 5'

    # WHICH OF THE TWO ENGINES SOLVES THE SYSTEM: 'optimized' or 'LA'.
    # SAFE TO CHANGE: yes, but read this first. The two engines disagree beyond
    # the basic_test case -- seven documented differences, several of which
    # change results silently (documentation/DEFECTS.md section 2). 'optimized'
    # is the default because it is what this project has always run, NOT
    # because it is the more correct of the two.
    engine: str = 'optimized'

    # WHICH VERSION OF THE COEFFICIENTS TO USE, where a case offers more than one.
    # Format: `<name>=<choice>` separated by semicolons. Default comes from
    # `data/database/studies.csv`; cases offering no variants ignore it.
    # SAFE TO CHANGE: yes -- it must name a choice the case offers.
    variants: str = field(default_factory=_default_variants)

    # THE MASS UNIT THIS PROJECT WORKS IN.
    # Every inflow is converted into this on load, from whatever its own file
    # declares in the 'Unit' column, and every number the model writes is in it.
    #
    # This used to be a check rather than a conversion: a file in another unit
    # was reported and left alone, and converting it was a manual step. That is
    # a poor arrangement when three units are genuinely in play -- the data
    # folders here are written in Mg, the upstream pipeline delivers kt, and
    # results are wanted in kg -- because the manual step can be forgotten and
    # forgetting it is invisible. The model multiplies fractions, so a factor
    # of 1000 leaves every ratio in the output looking perfectly reasonable.
    #
    # Data files are NOT edited to match this. They keep saying what they are;
    # this says what the answer should be in.
    #
    # Worth knowing: no single unit suits both ends of this model. A year's
    # collected fleet is around 500 kt and the gold in it is a few tonnes --
    # 500,000,000 kg against 3,000 kg. Figures therefore choose their own
    # display unit per panel (src/units.py, scale_for); this setting governs
    # the arithmetic and the output files.
    # SAFE TO CHANGE: yes. Any unit in MASS_UNITS in src/units.py.
    working_unit: str = 'kg'

    # ALSO DRAW THE STRUCTURE DIAGRAM WHEN THE MODEL RUNS.
    # The structure diagram shows how the flows connect and the transfer
    # coefficients behind each arrow. It is not a picture of a result -- it
    # only changes when the TC table changes -- so it is a switch rather than
    # something that always happens.
    # The Sankey figures are not a switch: they are drawn on every run,
    # because they ARE the result and should never be out of step with it.
    # SAFE TO CHANGE: yes. Set to False to skip the structure diagram; you can
    # still draw it any time with:  ./.venv/bin/python tools/plot_structure.py
    draw_structure: bool = True


@dataclass
class DataParams:
    """
    Where the upstream Monte Carlo draws are read from.

    MOST OF THIS IS A DEFAULT, NOT THE ANSWER.
    ------------------------------------------
    There is one recovery case per upstream stage -- 04_01 car composition,
    04_02 electronics, 04_03 and 04_04 to come -- and each reads a different
    export with a different shape. So every setting below marked BY CASE is
    really the case's business, and a case states it in its own file:

        data/<case>/input_data/source.csv

    Running the other one is then naming it, with nothing here touched:

        ./.venv/bin/python 03_run_model.py data/carcomposition_mockup
        ./.venv/bin/python 04_run_monte_carlo.py data/bev_electronics_wiring

    The values here are what a case gets if it says nothing. Keeping them is
    what lets an older case with no source.csv keep working; relying on them
    for a new one is how one stage's draws end up read with another stage's
    coefficients, which is exactly the mistake nothing else would catch.
    See src/source.py.

    `upstream_root` and `draws` are NOT by case: where the sibling repository
    is checked out, and how much of it to read, are properties of this machine
    and this run, not of the study.
    """

    # WHERE THE UPSTREAM PROJECT IS, as a path from this project's root.
    # The two repositories sit side by side, so the default works on any machine
    # that has both checked out, without hard-coding a home directory. Written
    # relative rather than absolute deliberately: the absolute path differs
    # between the two Macs this project is worked on, and did so again when the
    # folder moved into iCloud.
    # SAFE TO CHANGE: yes -- it must point at the RAWCLICStockAndFlow checkout.
    upstream_root: str = '../RAWCLICStockAndFlow'

    # BY CASE (`upstream_dir` in the case's `source` sheet).
    # Relative path under `upstream_root` holding per-child `.npy` inflow draws.
    # Leave blank here and declare per case in `source` (or omit for local CSV cases).
    # SAFE TO CHANGE: yes -- prefer declaring it in the case's own `source` sheet.
    inflow_draws_dir: str = ''

    # HOW MANY OF THE DRAWS TO USE.  The upstream arrays hold 200,000.
    # Lower this while developing: the memory arithmetic in
    # DESIGN_monte_carlo.md section 2 is unforgiving at full width, and a few
    # thousand draws is enough to see whether the machinery is correct. Raise it
    # for a result that will be reported.
    # Draws are taken from the front of the array, never sampled at random, so
    # that a run at 5,000 is a strict prefix of a run at 200,000 and the two can
    # be compared directly.
    # SAFE TO CHANGE: yes. A whole number above zero, at most what the arrays hold.
    draws: int = 200_000

    # BY CASE (`flow` in source.csv).
    # WHICH UPSTREAM FLOW IS THE INFLOW TO RECOVERY.
    # Upstream reports three: what entered the fleet, what left it, and what was
    # collected for recycling. Recovery starts from what was collected -- the
    # other two are the fleet's own story and are not handed to a recycler.
    # SAFE TO CHANGE: yes. One of 'collected', 'outflow', 'inflow'.
    upstream_flow: str = 'collected'

    # BY CASE (`product` in the case's `source` sheet, or `Substance_main_parent`
    # in local `inputs.csv`). Leave blank here so no product name is hardcoded.
    # SAFE TO CHANGE: yes -- prefer declaring it in the case's own `source` sheet.
    product: str = ''

    # BY CASE (`inflow_flow_id` in the case's `source` sheet, or `Stock/Flow ID`
    # in local `inputs.csv`). Leave blank here so no flow name is hardcoded.
    # SAFE TO CHANGE: yes -- prefer declaring it in the case's own `source` sheet.
    inflow_flow_id: str = ''

    # BY CASE (`material_suffix` in source.csv). Used only where the upstream
    # child is an ELEMENT; a case whose children are already materials leaves
    # it blank and gets no placeholder. See `child_layer` in src/source.py.
    # WHAT THE PLACEHOLDER MATERIAL LAYER IS CALLED, appended to the group name.
    # It holds what the upstream file names do NOT resolve into a material. A
    # file named <element>__<material>__<group> puts its material at Layer 3 in
    # its own right; where there is no such file the element's material is
    # unknown, and the placeholder is where it sits. An export with none of them
    # gives one placeholder per group holding the whole of it, which is what
    # every case read before 2026-08-31. See CASES.md, `child_layer`.
    # SAFE TO CHANGE: yes -- it is a label.
    material_suffix: str = '_mixed'

    # BY CASE (`group_marker` in source.csv).
    # HOW THE UPSTREAM FILES NAME A GROUP'S OWN MASS.
    # Files are `<child>__<parent>.npy`, and the group's own mass is written as
    # `<group_marker>__<group>.npy`. Only change it if the upstream export
    # changes its naming.
    # SAFE TO CHANGE: yes, together with the upstream export.
    group_marker: str = '__domain__'

    # BY CASE (`groups` in the case's `source` sheet, semicolon-separated).
    # Empty means all groups present in the data.
    # SAFE TO CHANGE: yes -- prefer declaring it in the case's own `source` sheet.
    groups: tuple[str, ...] = ()


@dataclass
class MonteCarloParams:
    """How the Monte Carlo is run."""

    # RUN THE MONTE CARLO AT ALL.
    # On, because both cases carry value_min and value_max and the spread is
    # the point of running them. A case whose TC table has neither column has
    # nothing to sample -- every draw would return the same number -- and
    # stage 03 says so plainly rather than producing a flat histogram, so
    # leaving this on costs nothing even then.
    #
    # (This comment used to read "off by default" while the value was True.
    # Found by the documentation sweep on 2026-08-26.)
    # SAFE TO CHANGE: yes.
    enabled: bool = True

    # THE SEED.  Shifts every coefficient's stream together.
    # Draw i of a given coefficient is fixed by its identity and this seed, not
    # by a running generator, so it is the same number however the run is
    # chunked and whatever order the table is in. That is what lets two
    # scenarios be compared: the same draw index means the same underlying
    # randomness in both, so the difference between them is the scenario rather
    # than noise. Change it only for a genuinely independent repeat.
    # SAFE TO CHANGE: yes, but a different seed means results that cannot be
    # compared draw by draw with earlier ones.
    seed: int = 0

    # HOW MANY DRAWS TO HOLD IN MEMORY AT ONCE.
    # The whole result is rows x draws x 8 bytes; at full width that is larger
    # than any machine here has. Draws are therefore processed in blocks and
    # reduced as they go. Lower this if a run runs out of memory; raise it for
    # a little more speed on a small case.
    # SAFE TO CHANGE: yes. It changes nothing about the answer -- a chunked run
    # reproduces an unchunked one exactly, which test_monte_carlo.py checks.
    chunk: int = 0

    # HOW MUCH MEMORY THE RUN MAY USE, in gigabytes.
    #
    # The result is rows x draws x 8 bytes and cannot be avoided if exact
    # percentiles are wanted, so this is what decides whether a run is possible
    # at all. Everything else -- the sampled coefficients, the working values,
    # the sorting scratch -- is transient and is bounded by the chunk, which is
    # sized from this budget rather than guessed.
    #
    # A run whose result alone exceeds the budget stops BEFORE allocating
    # anything, and says which lever to pull: fewer draws, fewer years, fewer
    # domains. That is the point -- the alternative is the machine swapping for
    # ten minutes and then the process being killed with no explanation.
    #
    # Raise it if the machine has the memory. 4 GB suits a 16 GB laptop with
    # something else open; 8 suits the 32 GB machine this is developed on, and
    # is what the boards case needs -- 1,661 rows x 200,000 draws is 2.7 GB of
    # result and about 4.5 GB in all, which 4 refused.
    # SAFE TO CHANGE: yes. A number above zero.
    memory_budget_gb: float = 8.0

    # HOW A GROUP WITH NO `is_residual` ROW IS MADE TO SUM TO 1.
    #
    #     'normalise'   divide the group by its own sum. Always works, needs
    #                   nothing added to the table, and shifts every marginal
    #                   off the triangular it was drawn from.
    #     'condition'   keep every row's own measurement: draw them all, take
    #                   the widest as determined by the rest, weight each draw
    #                   by that row's own density at the value it was forced to,
    #                   and resample. This is what "sum to 1" means
    #                   probabilistically -- the product of the measured
    #                   densities, restricted to the draws that do sum to 1.
    #
    # Use 'condition' when every row carries a measured range and you want all
    # of them used. It also makes a contradiction visible: ranges that cannot
    # all be true collapse the effective sample size, which stage 03 reports,
    # instead of being silently absorbed.
    #
    # Groups that DO name a residual row are unaffected. That row has no
    # measurement of its own -- its bounds must be blank -- so there is nothing
    # to condition on, and for a two-row group the residual rule is exact.
    #
    # SAFE TO CHANGE: yes, but it changes the numbers for any group where every
    # row has a range. It is not a tuning knob; it is a modelling choice.
    #
    # 'normalise' is kept for two reasons and no others: reproducing a result
    # computed before conditioning existed, and getting a number out of a group
    # whose ranges contradict each other, which conditioning refuses. Note what
    # the second one means -- normalising a contradictory group does not
    # resolve the contradiction, it hides it.
    sum_to_one: str = 'condition'


@dataclass
class FigureParams:
    """How the figures are written. Applies to both kinds of figure."""

    # WRITE PNG FILES.  On.
    # The picture format -- use it for slides, email, and anything that will
    # not accept a vector file.
    # SAFE TO CHANGE: yes.
    png: bool = True

    # WRITE SVG FILES.  Off -- set to True to also get them.
    # A vector format: it stays sharp at any size, and can be opened and edited
    # afterwards in Illustrator or Inkscape. Also the format for web pages.
    # SAFE TO CHANGE: yes.
    svg: bool = False

    # WRITE PDF FILES.  Off -- set to True to also get them.
    # A vector format with the text kept as real, searchable text. This is the
    # one for reports, papers and printing.
    # SAFE TO CHANGE: yes.
    pdf: bool = False

    # WHERE THE FIGURES ARE WRITTEN, as a folder name from the project root.
    # The folder is created if it does not exist.
    # SAFE TO CHANGE: yes.
    out_dir: str = 'figures'

    # RESOLUTION OF THE PNG FILES, in dots per inch.
    # Ignored by SVG and PDF, which are vector formats and have no resolution.
    # 200 is roughly print quality at the figure's natural size; 96 gives a
    # smaller file for screen use; 300 is heavier than most documents need.
    # SAFE TO CHANGE: yes. Must be a whole number above zero.
    dpi: int = 200

    # COLOUR SCHEME: 'light' or 'dark'.
    # The figures used to follow the reader's system setting automatically. A
    # PNG or PDF cannot do that, so the choice is made when they are drawn.
    # SAFE TO CHANGE: yes.
    theme: str = 'light'

    # DRAW ONE SANKEY PER ELEMENT, in addition to the total.
    # SAFE TO CHANGE: yes. With many elements this is one file per element per
    # format, which multiplies quickly -- set to False for the total only.
    element_figures: bool = True

    # DRAW THE RADIAL UNEP METAL WHEEL FIGURE (`metal_wheel.png`) in Stage 04
    # whenever the case contains metallurgical carrier-system processes.
    # SAFE TO CHANGE: yes.
    metal_wheel: bool = True

    # WHICH RESOURCES THE FIGURES COVER. Empty means use the case's own
    # `resources` setting in its `source` sheet (or study definition in
    # `data/database/studies.csv`), or every resource the case resolves ordered
    # metals-first via `data/database/materials.csv`.
    # SAFE TO CHANGE: yes -- leave empty to avoid hardcoding resource names.
    resources: tuple[str, ...] = ()

    # HOW SANKEY BARS ARE ORGANISED: 'process' (default) or 'flow'.
    # 'process' draws one bar per process, per-component bars after dismantling,
    # and output bars on the right whenever flow IDs follow `F<a>-<b>[_<what>]`,
    # falling back automatically to 'flow' (one bar per flow) otherwise.
    # SAFE TO CHANGE: yes.
    sankey_nodes: str = 'process'

    # WHAT DETERMINISTIC `total.png` SANKEY RIBBONS ARE BANDED BY:
    # 'component_material' (default), 'material', 'component', 'element', or 'none'.
    # SAFE TO CHANGE: yes.
    sankey_split: str = 'component_material'

    # EXTRA DETERMINISTIC SANKEY BANDINGS written beside `total.png` as
    # `total_by_<level>.png` (e.g. ('material',) or ('component', 'material')).
    # Empty by default.
    # SAFE TO CHANGE: yes.
    sankey_detail: tuple[str, ...] = ()

    # PROCESS NUMBER WHOSE OUTPUTS GET PER-COMPONENT BARS in process-mode Sankeys.
    # Blank auto-detects the first process where whole products enter and
    # components leave; set a process number (e.g. '2') or 'none' to disable.
    # SAFE TO CHANGE: yes.
    sankey_components_after: str = ''

    # PROCESS NUMBERS DRAWN ONCE PER COMPONENT in process-mode Sankeys so
    # downstream outputs keep showing which component they came from. Blank
    # auto-detects processes fed directly by `sankey_components_after`; set
    # numbers like '3' or '3, 4', or 'none' to disable.
    # SAFE TO CHANGE: yes.
    sankey_by_component: str = ''

    # PRINT COLLISION-CHECKED STREAM NAMES ON MAJOR SANKEY RIBBONS
    # (e.g. 'Ferrous', 'Copper', 'Aluminium', 'Sorting loss'). Automatically
    # skips thin or crowded ribbons so labels never overlap.
    # SAFE TO CHANGE: yes.
    sankey_flow_labels: bool = True

    def enabled(self) -> list[str]:
        """The formats switched on above, in a fixed order. Not a setting."""
        return [name for name in FORMATS if getattr(self, name)]


@dataclass
class CombineParams:
    """
    Several cases added together, for 05_combine_cases.py.

    ONE METAL ACROSS SEVERAL STREAMS. Each case stays its own case -- separate
    folder, separate coefficients, separate run, and nothing here merges them
    (DECISIONS 20). This is reporting: the copper the wiring case recovers plus
    the copper the boards case recovers is the copper the electronics recover,
    added the way DECISIONS 11 adds the two roads.

    Adding is done PER DRAW, not by adding percentiles. Every case reads the
    same upstream draws with the same seed, so draw i is one world across all
    of them, and the interval of the sum is the interval of a sum rather than
    the sum of two intervals -- which would be wider than any world.
    """

    # WHICH CASES ARE ADDED. Default comes from `data/database/studies.csv`
    # (`combined` row) so no case paths are hardcoded in Python.
    # SAFE TO CHANGE: yes -- edit `studies.csv` or set here.
    cases: tuple[str, ...] = field(default_factory=_default_combine_cases)

    # WHICH RESOURCES ARE DRAWN ACROSS CASES (`{canonical_name: (spellings, ...)}`).
    # Empty by default: `05_combine_cases.py` automatically resolves canonical
    # metal groups and all synonymous spellings from `data/database/materials.csv`
    # (filtered to `studies.csv` `combined.resources` when listed).
    # SAFE TO CHANGE: yes -- leave empty to drive purely from the database.
    resources: dict[str, tuple[str, ...]] = field(default_factory=dict)

    # Plain-English title for the combined streams. Default comes from
    # `data/database/studies.csv` (`combined` row).
    # SAFE TO CHANGE: yes.
    whole: str = field(default_factory=_default_combine_whole)

    # WHERE THE COMBINED FIGURE GOES. Not any one case's folder: it belongs to
    # none of them.
    # SAFE TO CHANGE: yes.
    out_dir: str = 'figures/combined'


# ======================================================================
#  Below here is machinery. Nothing to edit.
# ======================================================================

@dataclass
class Params:
    """The whole parameter set."""

    run: RunParams = field(default_factory=RunParams)
    data: DataParams = field(default_factory=DataParams)
    monte_carlo: MonteCarloParams = field(default_factory=MonteCarloParams)
    figures: FigureParams = field(default_factory=FigureParams)
    combine: CombineParams = field(default_factory=CombineParams)

    SECTIONS = ('run', 'data', 'monte_carlo', 'figures', 'combine')

    def validate(self) -> list[str]:
        """Return a list of plain-language problems. Empty means all is well."""
        issues: list[str] = []

        if self.run.engine not in ENGINES:
            issues.append(f"engine is {self.run.engine!r}, but must be one of "
                          f"{', '.join(repr(e) for e in ENGINES)}")

        from src.sampling import SUM_RULES
        if self.monte_carlo.sum_to_one not in SUM_RULES:
            issues.append(f"sum_to_one is {self.monte_carlo.sum_to_one!r}, but must "
                          f"be one of {', '.join(repr(r) for r in SUM_RULES)}")

        if not self.figures.enabled():
            issues.append('png, svg and pdf are all False, so no figure would be '
                          'written. Set at least one of them to True.')

        if self.figures.theme not in THEMES:
            issues.append(f"theme is {self.figures.theme!r}, but must be one of "
                          f"{', '.join(repr(t) for t in THEMES)}")

        if not isinstance(self.figures.dpi, int) or isinstance(self.figures.dpi, bool) \
                or self.figures.dpi <= 0:
            issues.append(f'dpi is {self.figures.dpi!r}, but must be a whole number '
                          f'above zero, such as 200')

        valid_sankey_nodes = ('process', 'flow')
        if str(self.figures.sankey_nodes).strip().lower() not in valid_sankey_nodes:
            issues.append(f"sankey_nodes is {self.figures.sankey_nodes!r}, but must be "
                          f"one of {', '.join(repr(m) for m in valid_sankey_nodes)}")

        valid_sankey_splits = ('component_material', 'material', 'component', 'element', 'metal_wheel', 'none')
        if str(self.figures.sankey_split).strip().lower() not in valid_sankey_splits:
            issues.append(f"sankey_split is {self.figures.sankey_split!r}, but must be "
                          f"one of {', '.join(repr(s) for s in valid_sankey_splits)}")

        valid_detail = tuple(s for s in valid_sankey_splits if s != 'none')
        bad_detail = [
            lvl for lvl in self.figures.sankey_detail
            if str(lvl).strip().lower() not in valid_detail
        ]
        if bad_detail:
            issues.append(f"sankey_detail contains invalid level(s) {bad_detail!r}; "
                          f"allowed: {', '.join(repr(s) for s in valid_detail)}")

        # SEVERAL FOLDERS SEPARATED BY SEMICOLONS IS ONE VALID VALUE. Split
        # it the same way `src/upstream.cases_to_run` does, and say which of
        # them is wrong rather than quoting the whole line back.
        folders = [part.strip() for part in self.run.data_folder.split(';')
                   if part.strip()]
        if not folders:
            issues.append('data is empty -- it needs the name of a case folder')

        # Whether the choices read as <name>=<choice>. WHICH choices a case
        # offers is the case's business and is checked against the case.
        from src.case_tables import VariantError, parse_selection
        try:
            parse_selection(self.run.variants)
        except VariantError as error:
            issues.append(str(error))

        from src.units import AMBIGUOUS_UNITS, MASS_UNITS
        if self.run.working_unit not in MASS_UNITS:
            known = ', '.join(sorted(MASS_UNITS))
            extra = (' It names more than one quantity depending on where it is written.'
                     if self.run.working_unit in AMBIGUOUS_UNITS else '')
            issues.append(f'working_unit is {self.run.working_unit!r}, which is not a '
                          f'mass unit this project recognises.{extra} Known: {known}')

        if not isinstance(self.data.draws, int) or isinstance(self.data.draws, bool) \
                or self.data.draws <= 0:
            issues.append(f'draws is {self.data.draws!r}, but must be a whole number '
                          f'above zero, such as 200000')

        if not isinstance(self.monte_carlo.chunk, int) or self.monte_carlo.chunk < 0:
            issues.append(f'chunk is {self.monte_carlo.chunk!r}, but must be a whole '
                          f'number -- 0 to size it from the memory budget')

        if not isinstance(self.monte_carlo.memory_budget_gb, (int, float)) \
                or self.monte_carlo.memory_budget_gb <= 0:
            issues.append(f'memory_budget_gb is {self.monte_carlo.memory_budget_gb!r}, '
                          f'but must be a number above zero, such as 4.0')

        # Deliberately NOT checked here: whether the draw directories exist.
        # current() runs at the start of every stage, including the ones that
        # never touch the upstream draws, and a missing folder must not stop a
        # deterministic run. `00_parameters.py --check` reports it instead.

        return issues


# ----------------------------------------------------------------------
#  Studies: three recycling questions, each run by pressing Run on its own file
# ----------------------------------------------------------------------
#
# ⚠️ THE SETTINGS ABOVE ARE THE DEFAULT, NOT THE ONLY ANSWER. Three studies run
# through this model -- electronics, traction motors, batteries -- and each
# wants a different `data_folder` and a different set of resources on its
# figures. Switching between them meant editing this file, every time, which is
# four edits to answer one question and the wrong edit to make in a hurry.
#
# A study is defined once as a row in `data/database/studies.csv` (or in the
# gitignored private overlay `data/raw/database_local/studies.csv`) and selected
# either via `run.study` above or via the `RECOVERY_STUDY` environment variable.
# Every stage (00 -> 01 -> 02 -> 03 -> 04 -> 05) honours it identically, with
# zero product-specific Python scripts.
STUDY_VARIABLE = 'RECOVERY_STUDY'

# Loaded dynamically from `data/database/studies.csv` (and optional gitignored
# `data/raw/database_local/studies.csv`), so adding or editing a study requires
# zero edits to Python code.
STUDIES: dict[str, dict] = _load_studies()


class StudyError(ValueError):
    """Raised when a study is named that `studies.csv` does not define."""


def apply_study(params: Params, name: str) -> Params:
    """
    Put one study's settings onto `params`. Named so it can be tested.

    Every key must already exist. A study that sets a name nothing reads is a
    study that silently does not take effect, which is the failure this whole
    mechanism exists to remove.
    """
    available = dict(STUDIES)
    if name not in available:
        available.update(_load_studies())
    if name not in available:
        raise StudyError(
            f'{name!r} is not a study. studies.csv defines '
            f'{", ".join(sorted(available))}.')
    for key, value in available[name].items():
        section_name, _, field_name = key.partition('.')
        section = getattr(params, section_name, None)
        if section is None or not hasattr(section, field_name):
            raise StudyError(
                f"study {name!r} sets {key!r}, which is not a setting. "
                f"Nothing would read it.")
        setattr(section, field_name, value)
    params.run.study = name
    return params


def current() -> Params:
    """
    The active settings, checked:
      1. Defaults from `Params()`
      2. User-edited overrides from `params.xlsx` (`parameters` tab, unless
         `RECOVERY_IGNORE_PARAMS_XLSX=1` is set)
      3. Study preset from `RECOVERY_STUDY` env var or `run.study` (looked up
         in `data/database/studies.csv` + optional `data/raw/database_local/studies.csv`)

    Every stage calls this so non-coders can configure any run purely via
    `params.xlsx` and `studies.csv`, with plain-English validation before any
    computation begins.
    """
    params = Params()
    if os.environ.get('RECOVERY_IGNORE_PARAMS_XLSX', '').strip() not in ('1', 'true', 'yes'):
        from src.params_io import load_overrides
        params = load_overrides(params)
    chosen = os.environ.get(STUDY_VARIABLE, '').strip() or params.run.study.strip()
    if chosen:
        params = apply_study(params, chosen)
    issues = params.validate()
    if issues:
        raise ParameterError(
            'There is a problem with your settings (in params.xlsx or src/params_schema.py):\n\n'
            + '\n'.join(f'  - {issue}' for issue in issues)
            + '\n\nOpen params.xlsx (parameters tab), fix the highlighted value, save, and run again.')
    return params


def describe(section, name: str) -> str:
    """
    The comment block written above the setting, as one line.

    TAKES THE SECTION ITSELF, not its name. It used to look the class up in a
    dict written out by hand -- run, data, monte_carlo, figures -- and adding
    `combine` to SECTIONS without adding it there made `00_parameters.py` die
    on `KeyError: 'combine'`, after the section had been declared, defaulted,
    validated and used everywhere else. The list a person has to remember to
    add to twice is the list that gets added to once.
    """
    section_type = section if isinstance(section, type) else type(section)
    return _FIELD_COMMENTS.get((section_type.__name__, name), '') or \
        f'Setting in {section_type.__name__}.'


def draws_path(params: Params) -> str:
    """
    The folder the per-element inflow draws are read from, scenario included.

    Assembled in one place so that every stage resolves it identically, and so
    that `00_parameters.py --check` reports the same path a run would open.
    """
    import os
    # 'BAU' when no scenario is set, matching src/upstream.source_dir. Two
    # spellings of the same path is how a status report ends up describing a
    # folder the model never opens.
    return os.path.normpath(os.path.join(
        params.data.upstream_root, params.data.inflow_draws_dir,
        params.run.scenario or 'BAU'))


def data_status(params: Params) -> str:
    """One plain-language summary of where the active case's inflow data lives."""
    import glob
    from src import source as source_module

    folders = [p.strip() for p in params.run.data_folder.split(';') if p.strip()]
    first = folders[0] if folders else ''
    if first and os.path.isdir(first) and not source_module.is_upstream(first, params):
        inp = os.path.join(first, 'input_data', 'inputs.csv')
        comp = os.path.join(first, 'input_data', 'composition.csv')
        status = 'ready' if (os.path.isfile(inp) and os.path.isfile(comp)) else 'incomplete'
        return f'{first}/input_data (local CSV/Excel case: {status})'

    if first and os.path.isdir(first) and source_module.exists(first):
        from src import upstream
        try:
            path = upstream.source_dirs(params, first)[0]
        except Exception:
            path = draws_path(params)
    else:
        path = draws_path(params)

    if not os.path.isdir(path):
        return (f'{path}\n'
                f'      NOT FOUND. Check `upstream_dir` in the case\'s `source` sheet '
                f'(or set `input_mode = local` for a CSV/Excel case).')

    arrays = glob.glob(os.path.join(path, '*', '*.npy'))
    if not arrays:
        return f'{path}\n      found, but holds no .npy arrays.'

    import numpy as np
    years_path = os.path.join(path, 'years.npy')
    if not os.path.exists(years_path):
        nested = glob.glob(os.path.join(path, '*', 'years.npy'))
        years_path = nested[0] if nested else years_path
    years = np.load(years_path).tolist() if os.path.exists(years_path) else '?'
    flows = sorted(d for d in os.listdir(path) if os.path.isdir(os.path.join(path, d)))
    return (f'{path}\n      {len(arrays)} arrays, years {years}, '
            f'flows {", ".join(flows)}')


def flatten(params: Params) -> list[list]:
    """[name, description, key, value] per setting, in the order written above."""
    rows: list[list] = []
    for section_name in params.SECTIONS:
        section = getattr(params, section_name)
        for f in fields(section):
            value = getattr(section, f.name)
            rows.append([
                f.name,
                describe(section, f.name),
                f'{section_name}.{f.name}',
                json.dumps(value) if isinstance(value, (list, tuple)) else value,
            ])
    return rows


def _collect_field_comments() -> dict[tuple[str, str], str]:
    """
    Read the comment block sitting above each setting, out of this file's own
    source.

    Comments are discarded by Python at import time, so they have to be read
    back from the source to appear in params.xlsx. Doing it this way means the
    explanation a reader sees next to the value is the same text that reaches
    the spreadsheet -- there is no second copy to fall out of date.
    """
    import ast
    import inspect

    source = inspect.getsource(__import__(__name__, fromlist=['_']))
    lines = source.splitlines()
    comments: dict[tuple[str, str], str] = {}

    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ClassDef):
            continue
        for statement in node.body:
            if not (isinstance(statement, ast.AnnAssign)
                    and isinstance(statement.target, ast.Name)):
                continue
            block = []
            index = statement.lineno - 2          # the line above the setting
            while index >= 0 and lines[index].strip().startswith('#'):
                block.insert(0, lines[index].strip().lstrip('#').strip())
                index -= 1
            if block:
                comments[(node.name, statement.target.id)] = ' '.join(block)
    return comments


_FIELD_COMMENTS = _collect_field_comments()
