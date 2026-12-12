"""
Pin the deterministic behaviour of the model, so that later work cannot move it
without saying so.

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

    ./.venv/bin/python test_regression.py

Plain asserts and no test framework, so it needs nothing that is not already in
requirements.txt. The functions are named `test_*` and take no arguments, so
`pytest test_regression.py` also collects them if pytest is ever added.

WHY THIS EXISTS
---------------
Defect 1.3 (documentation/DEFECTS.md) was a 300,000x intermediate blow-up that
went unnoticed for months **because the output stayed correct**. Nothing about
a wrong answer announced itself. The Monte Carlo restructuring ahead touches
exactly the code that produced that defect, so the deterministic answer needs
to be nailed down before it starts.

WHAT IS PINNED
--------------
1. Both engines reproduce the committed reference for `basic_test`.
2. The two engines agree with each other on that case.
3. The intermediate frames stay small -- the direct guard against defect 1.3.
4. Every defect case in DEFECTS.md §2 gives the same answer on both engines.
   These were non-zero until 2026-08-17; a case reappearing here means a
   divergence has come back.
5. The loader refuses what it is supposed to refuse: unknown keys, a
   composition row with a gap, a bad mass unit, a percentage where a fraction
   was meant, a same-layer transformation.
6. The two resolved semantics produce the agreed numbers -- overlapping rules
   resolve to the specific one, and a scenario is matched exactly rather than
   by prefix.
7. A recovered flow never falls from `TCs` to `TCs_improved`. Added 2026-09-17
   after two tables were found exchanged and nothing here noticed.
8. The stranding check follows the coefficients instead of assuming every
   resource reaches every flow. Added 2026-09-17 with that change.
9. Two scenarios of one case cannot write their figures to the same folder.
"""

from __future__ import annotations

import os
import sys

# Run under the project interpreter whatever was typed, and put the repo
# root on the path. Must come before any third-party import.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if os.path.basename(os.path.dirname(os.path.abspath(__file__)))
                in ('tests', 'tools')
                else os.path.dirname(os.path.abspath(__file__)))
from src.bootstrap import ensure_venv
ensure_venv()


import os
import sys
import traceback

import pandas as pd


from src.recovery_model_LA import RecoveryModelLA
from src.recovery_model_optimized import RecoveryModelOptimized

LAYER_NAMES = ['product', 'component', 'material', 'element']
KEYS = ['Stock/Flow ID', 'Layer 1', 'Layer 2', 'Layer 3', 'Layer 4']

CASE = 'data/reference/basic_test'
REFERENCE = f'{CASE}/output_data/solution.csv'

# Compared with a tolerance rather than exactly, for two reasons: the reference
# CSV round-trips through decimal text, and the LA engine's own answer moves by
# about 1.5 ULP between runs because it builds its integer encoding from an
# unordered set (DEFECTS.md §3.5). Measured worst case against the committed
# reference is 5.7e-14; 1e-9 leaves four orders of magnitude of headroom while
# still catching any change that means anything.
TOLERANCE = 1e-9

# Peak intermediate rows for basic_test is 214. Defect 1.3 grew the frame 16x
# per process step, so a recurrence reaches 704 at the first step and 3,062,016
# by the last. 1000 sits above the real figure with headroom and below anything
# a blow-up could produce.
MAX_INTERMEDIATE_ROWS = 1000

# The largest absolute disagreement between the two engines on each case.
#
# All three were non-zero until 2026-08-17 -- 100.0, 50.0 and 50.0 -- when
# DEFECTS.md §2.1, §2.2 and §2.3 were resolved. They are zero now and this test
# is what holds them there. Every remaining entry in section 2 of DEFECTS.md is
# either caught at load or documented as an input error, so there is no longer
# a case where the two engines are expected to differ.
DOCUMENTED_DIVERGENCES = {
    'data/reference/defect_cases/composition_stock_id': 0.0,
    'data/reference/defect_cases/wildcard_star': 0.0,
    'data/reference/defect_cases/tc_specificity': 0.0,
    'data/reference/defect_cases/scenario_prefix': 0.0,
}


# Cases that declare scenarios have to say which one they mean, since one run
# is one scenario. Everything else has no scenario dimension at all.
SCENARIO_FOR = {'data/reference/defect_cases/scenario_prefix': 'BAU'}


# The committed reference and the defect cases are all written in Mg, so they
# are solved in Mg. The project's working_unit is a reporting choice, and
# letting it reach these tests would make changing it look like the algebra had
# moved -- every pinned number would shift by a clean factor of 1000.
# test_units.py is where the conversion itself is pinned.
REFERENCE_UNIT = 'Mg'

# Blank means 'every year in the file'. Pinned here for the same reason as the
# unit: these tests pin the ALGEBRA, and inheriting run.years made all sixteen
# fail the moment the live setting moved to a range the reference does not hold.
REFERENCE_YEARS = ''


def solve(engine, folder: str) -> pd.DataFrame:
    model = engine(data_folder=folder, layer_names=LAYER_NAMES,
                   scenario=SCENARIO_FOR.get(folder),
                   working_unit=REFERENCE_UNIT, years=REFERENCE_YEARS)
    frame = model.solve_models_and_write_to_output()
    for key in KEYS:
        frame[key] = frame[key].astype(str)
    frame['Value'] = pd.to_numeric(frame['Value'])
    return frame[KEYS + ['Value']]


def load_reference() -> pd.DataFrame:
    frame = pd.read_csv(REFERENCE, keep_default_na=False, na_values=[])
    for key in KEYS:
        frame[key] = frame[key].astype(str)
    frame['Value'] = pd.to_numeric(frame['Value'])
    return frame[KEYS + ['Value']]


def compare(left: pd.DataFrame, right: pd.DataFrame, left_name: str, right_name: str) -> None:
    """Assert two solutions hold the same rows with the same values."""
    merged = left.merge(right, on=KEYS, how='outer',
                        suffixes=('_left', '_right'), indicator=True)

    only_left = merged[merged['_merge'] == 'left_only']
    only_right = merged[merged['_merge'] == 'right_only']
    assert only_left.empty, (
        f'{len(only_left)} row(s) in {left_name} missing from {right_name}:\n'
        f'{only_left[KEYS].head().to_string(index=False)}')
    assert only_right.empty, (
        f'{len(only_right)} row(s) in {right_name} missing from {left_name}:\n'
        f'{only_right[KEYS].head().to_string(index=False)}')

    difference = (merged['Value_left'] - merged['Value_right']).abs()
    worst = difference.max()
    assert worst <= TOLERANCE, (
        f'{left_name} and {right_name} differ by up to {worst:g}, above the '
        f'{TOLERANCE:g} tolerance. Worst rows:\n'
        f'{merged.loc[difference.nlargest(5).index].to_string(index=False)}')


def test_optimized_matches_committed_reference() -> None:
    reference = load_reference()
    result = solve(RecoveryModelOptimized, CASE)
    assert len(result) == len(reference), (
        f'{len(result)} rows, reference has {len(reference)}')
    compare(result, reference, 'optimized', 'committed reference')


def test_LA_matches_committed_reference() -> None:
    reference = load_reference()
    result = solve(RecoveryModelLA, CASE)
    assert len(result) == len(reference), (
        f'{len(result)} rows, reference has {len(reference)}')
    compare(result, reference, 'LA', 'committed reference')


def test_engines_agree_on_basic_test() -> None:
    compare(solve(RecoveryModelOptimized, CASE), solve(RecoveryModelLA, CASE),
            'optimized', 'LA')


def test_no_intermediate_blowup() -> None:
    """
    Replay the process loop and watch the frame size -- the direct guard
    against defect 1.3, which was invisible in the output and only ever
    showed up as memory and time.
    """
    model = RecoveryModelOptimized(data_folder=CASE, layer_names=LAYER_NAMES,
                                   working_unit=REFERENCE_UNIT, years=REFERENCE_YEARS)
    entry = model.input_data[0]
    tcs = entry['tcs_df']
    result = model.create_initial_flows(inflows_df=entry['inflows_df'],
                                        composition_df=entry['composition_df'])

    peak = len(result)
    for _, step in model.get_process_sequence_from_tcs(tcs).iterrows():
        source, target = step['Input_FlowID'], step['Output_FlowID']
        inflow = result[result['Stock/Flow ID'] == source].drop(columns=['Stock/Flow ID'])
        step_tcs = tcs[(tcs['Input_FlowID'] == source) & (tcs['Output_FlowID'] == target)]
        outflow = model.solve_process(process_tcs=step_tcs, process_inflow=inflow)

        unmatched = outflow['Value'].isna().sum()
        assert unmatched == 0, (
            f'{source}->{target} produced {unmatched} NaN values. Unmatched TCs '
            f'are no longer being zero-filled -- this is defect 1.3 returning.')

        outflow['Stock/Flow ID'] = target
        result = pd.concat([result, outflow], ignore_index=True)
        peak = max(peak, len(result))

    assert peak <= MAX_INTERMEDIATE_ROWS, (
        f'peak intermediate frame reached {peak:,} rows, above the '
        f'{MAX_INTERMEDIATE_ROWS:,} bound. Expected 214 for this case; defect '
        f'1.3 reached 3,062,016.')


def test_documented_divergences_unchanged() -> None:
    """
    The known engine divergences, pinned at their documented magnitude.

    These assert current behaviour, not correct behaviour. Fixing one is
    supposed to break this -- update the expected value in the same commit.
    """
    for folder, expected in DOCUMENTED_DIVERGENCES.items():
        optimized = solve(RecoveryModelOptimized, folder)
        linear_algebra = solve(RecoveryModelLA, folder)
        merged = optimized.merge(linear_algebra, on=KEYS, how='outer',
                                 suffixes=('_optimized', '_LA')).fillna(
            {'Value_optimized': 0, 'Value_LA': 0})
        worst = (merged['Value_optimized'] - merged['Value_LA']).abs().max()
        assert abs(worst - expected) <= TOLERANCE, (
            f'{folder}: engines now differ by {worst:g}, documented value is '
            f'{expected:g}. If this is a fix, update DOCUMENTED_DIVERGENCES and '
            f'the matching section of documentation/DEFECTS.md in the same commit.')


def test_composition_closes_on_basic_test() -> None:
    """Every parent's composition shares sum to 1, at all three depths."""
    layers = ['Layer 1', 'Layer 2', 'Layer 3', 'Layer 4']
    composition = pd.read_csv(f'{CASE}/input_data/composition.csv',
                              keep_default_na=False, na_values=[])
    composition['depth'] = (composition[layers] != '').sum(axis=1)

    for depth in sorted(composition['depth'].unique()):
        parent = ['Stock/ID'] + layers[:depth - 1]
        totals = composition[composition['depth'] == depth].groupby(parent)['Value'].sum()
        worst = (totals - 1).abs().max()
        assert worst <= TOLERANCE, (
            f'composition at depth {depth} does not close to 1: worst parent is '
            f'off by {worst:g}')


def _case_with(case: str = None, **edits):
    """
    A throwaway copy of a committed case with one table edited.

    Returns the folder. Used to prove the loader rejects what it is supposed to
    reject, without committing a data folder for every possible mistake.
    """
    import shutil
    import tempfile

    folder = tempfile.mkdtemp()
    shutil.copytree(f'{case or CASE}/input_data', f'{folder}/input_data',
                    dirs_exist_ok=True)
    for name, edit in edits.items():
        path = f'{folder}/input_data/{name.replace("_", ".")}'
        frame = pd.read_csv(path, keep_default_na=False, na_values=[])
        edit(frame).to_csv(path, index=False)
    return folder


def test_validation_accepts_every_committed_case() -> None:
    """No committed data folder may fail its own loader."""
    from src.validate_inputs import check

    folders = [CASE, 'data/reference/template'] + list(DOCUMENTED_DIVERGENCES)
    for folder in folders:
        errors = [p for p in check(folder) if p.severity == 'ERROR']
        assert not errors, (
            f'{folder} does not pass validation:\n'
            + '\n'.join(str(problem) for problem in errors))




def test_a_process_keyed_at_an_empty_layer_is_refused() -> None:
    """
    HANDOVER.md section 5 -- the `child_layer` trap.

    Declaring the wrong child layer does not fail anywhere else: the reader
    files materials where elements belong, every element-keyed coefficient
    matches nothing, and the run still balances and still plots. The observable
    symptom is a process keyed at a layer the composition never fills, so that
    is what is checked -- built here by removing the element rows rather than
    by mis-declaring `child_layer`, so the test needs no upstream data.
    """
    from src.validate_inputs import check

    folder = _case_with(composition_csv=lambda f: f[f['Layer 4'] == ''])
    pd.DataFrame([
        dict(Input_FlowID='F1', Output_FlowID='F2', process='sorting',
             technology='manual', keyed_at='element', role='recovered'),
    ]).to_csv(f'{folder}/input_data/processes.csv', index=False)

    keyed = [p for p in check(folder)
             if p.severity == 'ERROR' and 'keyed at the' in p.message]
    assert keyed, 'a process keyed at a layer nothing fills was accepted'
    assert 'child_layer' in keyed[0].message, (
        'the error does not name the setting that causes it: ' + keyed[0].message)


def test_a_residual_that_could_go_negative_is_refused() -> None:
    """
    HANDOVER.md section 5 -- negative mass that still balances.

    A residual is `1 - the others`, so if the others can all be drawn high at
    once and sum past 1, the residual goes negative. It happened on 17 of 278
    resources in the first 04_01 table and was visible only afterwards, as a
    negative 2.5th percentile on a loss flow.

    The same arithmetic is FINE without a residual row -- conditioning enforces
    the constraint by weighting -- so the second half of this test insists the
    check stays quiet there. Refusing it would wrongly reject a measured case.
    """
    from src.validate_inputs import check

    from src.mass_balance import RESOURCE as KEY
    # reference/template rather than basic_test: this needs a resource reaching
    # THREE flows. With only two, one partner capped at 1 sums to exactly 1 and
    # the residual is pinned at 0 -- tight, but not negative and not a defect.
    TEMPLATE = 'data/reference/template' 

    def widen(frame, residual: bool):
        frame = frame.copy()
        # Text, not floats: a residual row carries a blank bound, and a float
        # column will not take one.
        frame['value_min'] = frame['value'].astype(str)
        frame['value_max'] = frame['value'].astype(str)
        frame['is_residual'] = ''
        # The first group that actually splits: a resource reaching one flow
        # has no partners to sum past 1 with.
        sizes = frame.groupby(KEY, dropna=False).size()
        split = [name for name, count in sizes.items() if count > 1]
        assert split, 'fixture has no group with more than one row'
        group = frame.index[(frame[KEY] == pd.Series(split[0], index=KEY)).all(axis=1)]
        frame.loc[group[1:], 'value_max'] = '1.0'
        if residual:
            frame.loc[group[0], 'is_residual'] = '1'
            frame.loc[group[0], ['value_min', 'value_max']] = ''
        return frame

    found = [p for p in check(_case_with(TCs_csv=lambda f: widen(f, True), case=TEMPLATE))
             if p.severity == 'ERROR' and 'negative mass' in p.message]
    assert found, 'a residual that can be driven negative was accepted'

    quiet = [p for p in check(_case_with(TCs_csv=lambda f: widen(f, False), case=TEMPLATE))
             if 'negative mass' in p.message]
    assert not quiet, (
        'the same maxima were refused without a residual row, where conditioning '
        'handles them: ' + str(quiet[0]))



def _two_tables(improved_by: float = 0.2):
    """A two-row group and an improved version of it, for the ramp tests."""
    current = pd.DataFrame({
        'Input_FlowID': ['F1', 'F1'], 'Input_layer': ['product', 'product'],
        'Input_layer_key': ['BEV', 'BEV'],
        'Output_FlowID': ['F_recovered', 'F_loss'],
        'TC_target_layer': ['component', 'component'],
        'TC_target_key': ['Wiring', 'Wiring'],
        'value_min': [0.50, 0.20], 'value': [0.60, 0.40],
        'value_max': [0.70, 0.50]})
    improved = current.copy()
    improved[['value_min', 'value', 'value_max']] = [
        [0.50 + improved_by, 0.60 + improved_by, 0.70 + improved_by],
        [0.20 - improved_by, 0.40 - improved_by, 0.50 - improved_by]]
    return current, improved


def test_an_improvement_ramps_between_the_two_tables() -> None:
    """
    Current before the window, improved after it, a straight line between.

    The user's shape, 2026-09-03: 2020 and 2070 are the data, 2030 and 2060 the
    window. Before 2030 nothing has changed; by 2060 the improvement is fully
    in; after that it holds.
    """
    from src.case_tables import ramp

    current, improved = _two_tables()
    out = ramp(current, improved, start=2030, end=2060,
               years=[2020, 2030, 2045, 2060, 2070])
    recovered = out[out['Output_FlowID'] == 'F_recovered'].set_index('Year')

    for year, expected in (('2020', 0.60), ('2030', 0.60), ('2045', 0.70),
                           ('2060', 0.80), ('2070', 0.80)):
        got = float(recovered.loc[year, 'value'])
        assert abs(got - expected) < 1e-12, \
            f'{year}: value {got}, expected {expected}'

    # The bounds ramp too, or the improved situation would carry the current
    # one's uncertainty.
    assert abs(float(recovered.loc['2045', 'value_min']) - 0.60) < 1e-12
    assert abs(float(recovered.loc['2045', 'value_max']) - 0.80) < 1e-12


def test_a_ramped_group_still_sums_to_one_every_year() -> None:
    """
    Closure survives the ramp by construction, and is checked anyway.

    Each year is a convex combination of two tables whose groups sum to 1, and
    a convex combination of two such vectors sums to 1. Nothing renormalises,
    so if this ever failed it would mean the two tables did not close.
    """
    from src.case_tables import ramp

    current, improved = _two_tables()
    years = list(range(2020, 2075, 5))
    out = ramp(current, improved, start=2030, end=2060, years=years)
    totals = out.groupby('Year')['value'].sum()
    worst = float((totals - 1.0).abs().max())
    assert worst < 1e-12, f'a year does not close to 1: worst {worst:g}'
    assert len(totals) == len(years), 'a year went missing'


def test_an_unchecked_improved_table_cannot_reach_the_sampler() -> None:
    """
    THE FAULT THAT COST A DAY, 2026-09-04.

    `TCs_improved` was never checked. Gold on the boards case was written
    min 0.995, mode 0.980, max 0.960 -- a min above its own max -- and
    `01_check_inputs.py` reported the case clean, because it only ever looked
    at the `TCs` sheet. `03_run_monte_carlo.py` then died on the same data at
    a year in the middle, quoting three RAMPED numbers that appear in neither
    sheet, and telling the reader to correct them in a file the case does not
    have. Meanwhile the previous run stayed on disk looking finished and FLAT,
    so the improvement appeared to do nothing.

    What is asserted: a bad `TCs_improved` is refused BEFORE a run, wherever
    the check looks -- at the sheet itself and at every ramped year built from
    it -- and the sampler refuses it too, so nothing draws from a crossed
    triangle.
    """
    from src.case_tables import ramp
    from src.mass_balance import check_uncertainty
    from src.sampling import SamplingError, sample

    current, improved = _two_tables(improved_by=0.0)
    assert not len(check_uncertainty(current)), 'TCs was meant to be valid'
    # The gold row's fault: min and max the wrong way round, improved sheet only.
    improved.loc[0, ['value_min', 'value', 'value_max']] = [0.99, 0.98, 0.96]

    assert len(check_uncertainty(improved)), \
        'TCs_improved is invalid and a check that skips it says nothing -- ' \
        'which is exactly how this reached a run'

    years = list(range(2020, 2075, 5))
    blended = ramp(current, improved, start=2030, end=2060, years=years)
    assert len(check_uncertainty(blended)), 'the ramped years must fault too'

    worst = check_uncertainty(blended).iloc[[0]].copy()
    try:
        sample(worst, draws=8)
    except SamplingError as error:
        assert 'min <= mode <= max' in str(error)
    else:
        raise AssertionError('sampling accepted a crossed triangle')


def test_an_improved_table_that_does_not_close_is_caught_before_a_run() -> None:
    """
    THE SECOND HALF OF THE SAME GAP, 2026-09-04.

    Closure was checked on `TCs` and on nothing else. Copper out of F_ground
    summed to 1.035 in the boards `TCs_improved`, so from the improvement
    window onward the model created 3.5% of the copper it reported -- and the
    only thing that ever noticed was the mass balance at the END of the
    pipeline, after a full 200,000-draw run had already been paid for.

    Closure, like ordering, survives blending: a convex combination of two
    vectors that each sum to 1 sums to 1. So a ramped year that does not close
    means a sheet that does not close, and the check has to say WHICH.
    """
    from src.case_tables import ramp
    from src.mass_balance import check_transfer_coefficients

    current, improved = _two_tables(improved_by=0.0)
    assert abs(check_transfer_coefficients(current)['total'].iloc[0] - 1) < 1e-12

    # 0.60 + 0.40 = 1 becomes 0.635 + 0.40 = 1.035: the boards fault exactly.
    improved.loc[0, 'value'] = 0.635

    years = list(range(2020, 2075, 5))
    blended = ramp(current, improved, start=2030, end=2060, years=years)
    for year, block in blended.groupby('Year'):
        totals = check_transfer_coefficients(
            block.assign(value=block['value'].astype(float)))
        worst = float((totals['total'] - 1).abs().max())
        if int(year) <= 2030:
            assert worst < 1e-12, f'{year} should still close: off by {worst:g}'
        else:
            assert worst > 1e-9, \
                f'{year} does not close in the sheet but the ramp hid it'


def test_a_blend_of_two_valid_tables_is_always_valid() -> None:
    """
    THE INVARIANT THAT SAYS WHERE TO LOOK.

    min, mode and max each interpolate linearly, so for a weight w in [0, 1]

        mode_w - min_w = (1-w)(mode_now - min_now) + w(mode_imp - min_imp)

    which is a sum of two non-negative terms. Ordering survives the blend, and
    the same holds for max - mode. So a ramped year can only be invalid if one
    of the two tables it is built from already was.

    This matters because it says the fault is ALWAYS in a sheet somebody typed,
    never in the blending -- so an error message must name a sheet and the
    numbers as written, and must never hand back the ramped numbers alone.
    Asserted rather than assumed: the first version of this check was built on
    the opposite belief and told the reader the blend was at fault.
    """
    import numpy as np

    from src.case_tables import ramp
    from src.mass_balance import check_uncertainty

    rng = np.random.default_rng(11)
    years = list(range(2020, 2075, 5))
    for _ in range(200):
        current, improved = _two_tables(improved_by=0.0)
        for table in (current, improved):
            for row in (0, 1):
                edges = np.sort(rng.random(3))
                table.loc[row, ['value_min', 'value', 'value_max']] = edges
        assert not len(check_uncertainty(current)) and not len(check_uncertainty(improved))

        blended = ramp(current, improved, start=2030, end=2060, years=years)
        bad = check_uncertainty(blended)
        assert not len(bad), \
            f'two valid tables blended into {len(bad)} invalid row(s), which ' \
            f'the algebra says cannot happen:\n{bad.head().to_string()}'


def test_one_draw_is_one_world_across_the_ramp() -> None:
    """
    THE PROPERTY THAT WOULD BREAK SILENTLY.

    Draw 7 has to be the same optimism about a process in 2030 and in 2060 --
    the improvement ramped, not two unrelated guesses. Independent draws per
    year would invent a year-to-year wobble nobody measured, and the answer
    would look plausible.

    It holds because `src/sampling._stream_key` is built from which resource
    moves from where to where and NOT from the year, so both years draw the
    same uniform. Checked by shifting the whole triangle by a constant: with
    one uniform, every draw must move by exactly the ramped shift.

    The group is deliberately left UNCONSTRAINED -- its modes sum to 0.8 -- so
    conditioning does not touch the values and the arithmetic is exact.
    """
    import numpy as np

    from src.case_tables import ramp
    from src.sampling import sample

    current, improved = _two_tables(improved_by=0.2)
    current['value'] = [0.60, 0.20]          # sums to 0.8: nothing to constrain
    improved['value'] = [0.80, 0.00]
    out = ramp(current, improved, start=2030, end=2060, years=[2030, 2060])

    early = out[out['Year'] == '2030'].reset_index(drop=True)
    late = out[out['Year'] == '2060'].reset_index(drop=True)
    assert not sample(early, draws=500)[1]['groups'], \
        'the fixture became constrained; conditioning would move the values'

    first, _ = sample(early, draws=2000, seed=0)
    second, _ = sample(late, draws=2000, seed=0)

    # Row 0's triangle moves +0.2 wholesale between the two years, so with one
    # uniform behind both, every single draw moves by exactly that.
    shift = second[0] - first[0]
    assert np.allclose(shift, 0.2, atol=1e-9), (
        'the same coefficient drew different uniforms in two years -- one draw '
        f'is no longer one world. Shift ranged {shift.min():.4f} to '
        f'{shift.max():.4f}, expected 0.2 throughout.')


def test_a_range_restating_its_own_group_is_reported_by_the_worklist() -> None:
    """
    Not by the RUN. Moved there 2026-09-03, at the user's insistence.

    `1 - the rest of the group` counts one measurement twice -- but two REAL
    measurements of one split look exactly the same, and multiplying their
    densities is then correct. So it is a question about measurement, not a
    defect, and a run that warns about a table which may be perfectly correct
    teaches its reader to ignore warnings.

    `tools/tc_worklist.py` asks it properly: it names the group, says which
    rows, and has columns for the answer. This pins that it still does, and
    that the run stays quiet.
    """
    import importlib.util
    import os

    from src.validate_inputs import check

    template = 'data/reference/template'
    assert not [p for p in check(template) if 'already implies' in p.message], \
        'the run is warning about a reflected pair again'

    spec = importlib.util.spec_from_file_location(
        'worklist', os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), 'tools', 'tc_worklist.py'))
    worklist = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worklist)

    # reference/template's loss rows ARE the reflected case -- it is what the
    # handover has cited as the real instance since 2026-08-26.
    found = worklist.worklist(template)
    flagged = found[found['status'] == worklist.REFLECTED]
    assert len(flagged), (
        "the worklist no longer reports reference/template's reflected rows, "
        'so nothing does')


def test_validation_rejects_unknown_keys() -> None:
    """DEFECTS.md §2.7 -- the phantom-mass and unreadable-TypeError case."""
    from src.validate_inputs import InputDataError, validate

    def unknown_product(frame):
        row = frame.iloc[[0]].copy()
        row['Substance_main_parent'] = 'P9'
        return pd.concat([frame, row], ignore_index=True)

    def unknown_flow(frame):
        row = frame.iloc[[0]].copy()
        row['Stock/Flow ID'] = 'FZZ'
        return pd.concat([frame, row], ignore_index=True)

    for edit, expected in ((unknown_product, 'P9'), (unknown_flow, 'FZZ')):
        try:
            validate(_case_with(inputs_csv=edit))
        except InputDataError as error:
            assert expected in str(error), f'error does not name {expected}: {error}'
        else:
            raise AssertionError(f'an inflow naming {expected} was accepted')


def test_validation_rejects_a_composition_row_with_a_hole() -> None:
    """DEFECTS.md §2.6 -- the row that invents its own product's mass."""
    from src.validate_inputs import InputDataError, validate

    def layer_one_only(frame):
        row = frame.iloc[[0]].copy()
        row[['Layer 2', 'Layer 3', 'Layer 4']] = ''
        row['Value'] = 1.0
        return pd.concat([frame, row], ignore_index=True)

    try:
        validate(_case_with(composition_csv=layer_one_only))
    except InputDataError as error:
        assert 'composition.csv' in str(error)
    else:
        raise AssertionError('a composition row with only Layer 1 was accepted')


def test_validation_rejects_bad_units() -> None:
    """
    DEFECTS.md §3.3. The model never reads the unit, so a wrong one is wrong by
    a clean factor of 1000 with nothing in the output to show for it.
    """
    from src.validate_inputs import InputDataError, validate

    def mixed(frame):
        frame = frame.copy()
        frame['Unit'] = ['Mg'] + ['kg'] * (len(frame) - 1)
        return frame

    def nonsense(frame):
        frame = frame.copy()
        frame['Unit'] = 'bananas'
        return frame

    for edit, description in ((mixed, 'two units in one file'),
                              (nonsense, 'an unrecognised unit')):
        try:
            validate(_case_with(inputs_csv=edit))
        except InputDataError as error:
            assert 'Unit' in str(error)
        else:
            raise AssertionError(f'{description} was accepted')


def test_overlapping_rules_resolve_to_the_specific_one() -> None:
    """
    DEFECTS.md §2.3. Two rules cover the harness in a BEV: one naming BEV at
    0.80, one naming no product at 0.20. The row naming the parent governs.

    Pinned as masses rather than as an engine difference, because the numbers
    are the point: 800 t of BEV harness at 0.80 is 640 t, and the hybrid's
    3000 t at 0.20 is 600 t. Adding the rules instead gives 800 t -- the whole
    harness, perfectly recovered, which is what the optimized engine used to
    report.
    """
    folder = 'data/reference/defect_cases/overlapping_rules'
    expected = {('F2_dismantled', 'BEV', 'Harness'): 640.0,
                ('F2_dismantled', 'HEV', 'Harness'): 600.0}

    for engine in (RecoveryModelOptimized, RecoveryModelLA):
        solution = solve(engine, folder)
        for (flow, product, component), mass in expected.items():
            rows = solution[(solution['Stock/Flow ID'] == flow)
                            & (solution['Layer 1'] == product)
                            & (solution['Layer 2'] == component)
                            & (solution['Layer 3'] == '')]
            assert len(rows) == 1, f'{engine.__name__}: {flow}/{product}/{component} not found'
            got = float(rows['Value'].iloc[0])
            assert abs(got - mass) <= TOLERANCE, (
                f'{engine.__name__}: {component} in {product} is {got:g}, expected {mass:g}')


def test_scenario_is_matched_exactly() -> None:
    """
    DEFECTS.md §2.4. One inflow in scenario 'BAU', and TC rows for 'BAU' at
    0.30 and 'BAU_high' at 0.90. Only the BAU row applies, so 100 t gives 30 t.

    The LA engine used to select with str.contains, so 'BAU' also matched
    'BAU_high' and it returned 90 t -- silently running a different scenario
    than the one asked for.
    """
    folder = 'data/reference/defect_cases/scenario_prefix'
    for engine in (RecoveryModelOptimized, RecoveryModelLA):
        solution = solve(engine, folder)
        rows = solution[(solution['Stock/Flow ID'] == 'F2')
                        & (solution['Layer 2'] == 'C1')
                        & (solution['Layer 3'] == '')]
        assert len(rows) == 1, f'{engine.__name__}: F2/P1/C1 not found'
        got = float(rows['Value'].iloc[0])
        assert abs(got - 30.0) <= TOLERANCE, (
            f'{engine.__name__}: got {got:g}, expected 30 -- 90 means the '
            f'BAU_high row was matched as well')


def test_a_scenario_must_be_chosen() -> None:
    """
    One run is one scenario. Where the data holds scenarios and none is
    chosen, the run stops and lists them rather than solving all of them --
    which used to write each scenario's output over the last one's.
    """
    from src.validate_inputs import InputDataError

    folder = 'data/reference/defect_cases/scenario_prefix'
    try:
        RecoveryModelOptimized(data_folder=folder, layer_names=LAYER_NAMES,
                               scenario='', years=REFERENCE_YEARS)
    except InputDataError as error:
        assert 'BAU' in str(error), f'error does not list what it found: {error}'
    else:
        raise AssertionError('a case with scenarios ran without one being chosen')

    try:
        RecoveryModelOptimized(data_folder=folder, layer_names=LAYER_NAMES,
                               scenario='not_a_scenario', years=REFERENCE_YEARS)
    except InputDataError as error:
        assert 'not_a_scenario' in str(error)
    else:
        raise AssertionError('an unknown scenario name was accepted')


def test_years_can_be_narrowed() -> None:
    """
    A run covers every year in the data, one year, a range, or a range
    thinned by a step -- real inflow data is annual over ~50 years, so a step
    is usually what is wanted.

    Not just convenience: 200,000 draws x 96 years is the memory problem in
    DESIGN_monte_carlo.md §2, and the year axis is the most direct lever on it.
    """
    from src.validate_inputs import InputDataError

    folder = 'data/reference/defect_cases/year_range'   # annual, 2020 to 2070
    expected = {
        '': [str(y) for y in range(2020, 2071)],
        '2040': ['2040'],
        '2030-2035': [str(y) for y in range(2030, 2036)],
        ',10': ['2020', '2030', '2040', '2050', '2060', '2070'],
        '2030-2070,10': ['2030', '2040', '2050', '2060', '2070'],
    }

    for engine in (RecoveryModelOptimized, RecoveryModelLA):
        for setting, wanted in expected.items():
            model = engine(data_folder=folder, layer_names=LAYER_NAMES, years=setting)
            solution = model.solve_models_and_write_to_output()
            got = sorted(str(year) for year in solution['Year'].unique())
            assert got == wanted, (
                f'{engine.__name__} with years={setting!r}: got {got}, '
                f'expected {wanted}')

    for bad, why in (('1999', 'a year matching nothing'), ('2030-2050,0', 'a step of zero')):
        try:
            RecoveryModelOptimized(data_folder=folder, layer_names=LAYER_NAMES, years=bad)
        except InputDataError as error:
            assert bad.split(',')[0] in str(error) or '0' in str(error)
        else:
            raise AssertionError(f'{why} was accepted')


def test_validation_rejects_a_same_layer_transformation() -> None:
    """
    DEFECTS.md §2.5. A transfer within one layer carries a resource unchanged,
    so its two keys must name the same resource.

    Uses the committed case rather than a temporary one, because the point of
    that folder is to hold an input the loader must refuse.
    """
    from src.validate_inputs import InputDataError, validate

    try:
        validate('data/reference/defect_cases/same_layer_key')
    except InputDataError as error:
        assert "'C1' -> 'C2'" in str(error), f'error does not name both keys: {error}'
    else:
        raise AssertionError("a same-layer TC reading C1 -> C2 was accepted")


def test_validation_rejects_percentages() -> None:
    """A share written as 25 rather than 0.25 inflates the answer 100-fold."""
    from src.validate_inputs import InputDataError, validate

    def as_percentage(frame):
        frame = frame.copy()
        frame.loc[0, 'Value'] = 25.0
        return frame

    try:
        validate(_case_with(composition_csv=as_percentage))
    except InputDataError as error:
        assert 'fraction' in str(error)
    else:
        raise AssertionError('a composition share of 25 was accepted')


# ----------------------------------------------------------------------
#  The LA engine must give the same answer in every process
# ----------------------------------------------------------------------

# Run in a subprocess because PYTHONHASHSEED is read once at interpreter start.
# Inside one process the set iteration order is already fixed, so no test that
# stays here can see the defect this guards.
_REPRODUCIBILITY_PROBE = """
import hashlib, os, sys
sys.path.insert(0, os.getcwd())
from src.recovery_model_LA import RecoveryModelLA
model = RecoveryModelLA(data_folder='data/reference/basic_test',
                        layer_names=['product', 'component', 'material', 'element'],
                        working_unit='Mg', years='')
frame = model.solve_models_and_write_to_output()
frame = frame.sort_values(list(frame.columns)).reset_index(drop=True)
values = frame['Value'].astype(float).to_numpy()
print(hashlib.sha256(values.tobytes()).hexdigest())
print(','.join(model.decoding_dict['Stock/Flow ID'].values()))
"""


def _solve_under_hash_seed(seed: str) -> tuple[str, str]:
    """(hash of the solution's values, the flow encoding order) in a fresh process."""
    import subprocess

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    finished = subprocess.run(
        [sys.executable, '-c', _REPRODUCIBILITY_PROBE], cwd=root, text=True,
        capture_output=True, env=dict(os.environ, PYTHONHASHSEED=seed))
    assert finished.returncode == 0, \
        f'the probe failed under PYTHONHASHSEED={seed}:\n{finished.stderr[-800:]}'
    lines = finished.stdout.strip().splitlines()
    return lines[-2], lines[-1]


def test_LA_gives_the_same_answer_in_every_process() -> None:
    """
    The LA engine encoded flows and resources with `list(set(...))`, whose order
    depends on Python's per-process hash randomisation. That changed the
    ordering of the sparse system, and with it the floating-point accumulation
    order in `spsolve` -- so the same input gave different last bits in
    different processes. Measured before the fix: three seeds gave three
    different encodings and two different result hashes.

    About 1.5 ULP, so it never mattered for an answer. It mattered because the
    LA engine is the independent oracle the optimized engine is checked
    against, and an oracle that will not repeat itself cannot settle an
    argument about the last digit.
    """
    first_hash, first_order = _solve_under_hash_seed('1')
    second_hash, second_order = _solve_under_hash_seed('2')

    assert first_order == second_order, (
        'the flow encoding depends on hash randomisation:\n'
        f'  seed 1: {first_order}\n  seed 2: {second_order}')
    assert first_hash == second_hash, (
        'the LA engine produced different values in two processes:\n'
        f'  seed 1: {first_hash}\n  seed 2: {second_hash}')


# ----------------------------------------------------------------------
#  A composition row that describes nothing must contribute nothing
# ----------------------------------------------------------------------

def _one_product_composition(extra: list[dict] | None = None) -> tuple:
    """1000 of P1 in F1, split 60/40 between two components."""
    inflows = pd.DataFrame([{'Stock/Flow ID': 'F1',
                             'Substance_main_parent': 'P1', 'Value': 1000.0}])
    rows = [
        {'Stock/ID': 'F1', 'Layer 1': 'P1', 'Layer 2': 'C1',
         'Layer 3': '', 'Layer 4': '', 'Value': 0.6},
        {'Stock/ID': 'F1', 'Layer 1': 'P1', 'Layer 2': 'C2',
         'Layer 3': '', 'Layer 4': '', 'Value': 0.4},
    ]
    return inflows, pd.DataFrame(rows + (extra or []))


def _depths(frame: pd.DataFrame) -> pd.Series:
    return (frame[['Layer 1', 'Layer 2', 'Layer 3', 'Layer 4']] != '').sum(axis=1)


def test_a_layer_1_only_composition_row_invents_no_mass() -> None:
    """
    The product-to-component filter asked only that Layer 3 and Layer 4 be
    empty, never that Layer 2 be filled. A row with Layer 1 alone therefore
    passed it, merged on Layer 1, and duplicated the product row -- so the
    shallowest depth, which is where a flow's own total is read
    (MODEL_MECHANICS.md section 1), held 2000 against an inflow of 1000.

    Exactly the mass of F1/P1, created by a row that says nothing. The LA
    engine was never affected, which is what made it findable.

    `src/validate_inputs.py` has refused such a row at the file since
    2026-08-17, so this is tested against the function rather than a case
    folder: the guard would stop the input long before the filter saw it, and
    the filter is what is under test.
    """
    inflows, plain = _one_product_composition()
    baseline = RecoveryModelOptimized.create_initial_flows(inflows, plain)
    shallow = baseline[_depths(baseline) == 1]['Value'].sum()
    assert abs(shallow - 1000.0) < 1e-9, f'baseline already wrong: {shallow}'

    inflows, with_empty = _one_product_composition(
        [{'Stock/ID': 'F1', 'Layer 1': 'P1', 'Layer 2': '',
          'Layer 3': '', 'Layer 4': '', 'Value': 1.0}])
    result = RecoveryModelOptimized.create_initial_flows(inflows, with_empty)

    shallow = result[_depths(result) == 1]['Value'].sum()
    assert abs(shallow - 1000.0) < 1e-9, (
        f'a Layer-1-only composition row added mass: {shallow} against an '
        f'inflow of 1000')
    assert len(result) == len(baseline), (
        f'{len(result)} rows with the empty row present, {len(baseline)} '
        f'without -- it should contribute nothing')


def test_a_composition_row_with_a_gap_contributes_nothing() -> None:
    """
    The same under-constraint one layer down: the filters checked the tail of
    each row and never its prefix, so a row with Layer 3 filled and Layer 2
    empty would be treated as a component-to-material share of nothing.
    """
    inflows, with_gap = _one_product_composition(
        [{'Stock/ID': 'F1', 'Layer 1': 'P1', 'Layer 2': '',
          'Layer 3': 'M1', 'Layer 4': '', 'Value': 1.0}])
    result = RecoveryModelOptimized.create_initial_flows(inflows, with_gap)

    assert not len(result[(result['Layer 2'] == '') & (result['Layer 3'] != '')]), \
        'a row with a gap produced output at material depth'
    total = result[_depths(result) == 1]['Value'].sum()
    assert abs(total - 1000.0) < 1e-9, f'mass changed to {total}'


# ----------------------------------------------------------------------
#  An unknown key must be named, not hit as a TypeError deep in numpy
# ----------------------------------------------------------------------

def test_the_LA_engine_names_an_unknown_key() -> None:
    """
    The LA engine encoded every key with `.replace(mapping)`, which leaves an
    unmapped value as the original STRING. That string then reached
    `ravel_multi_index`'s arithmetic and failed as

        TypeError: unsupported operand type(s) for +: 'int' and 'str'

    naming neither the column, the value, nor the file. `.map()` yields NaN for
    a miss, which can be reported properly.

    `src/validate_inputs.py` has refused an unknown key since 2026-08-17, so
    this calls the encoder directly: the guard runs in the constructor and the
    encoder is what was wrong. It is worth fixing behind the guard because a
    guard that is bypassed -- by a caller handing tables over in memory, or by
    a key that becomes unknown only after wildcard expansion -- lands back on
    this message.
    """
    model = RecoveryModelLA(data_folder=CASE, layer_names=LAYER_NAMES,
                            working_unit=REFERENCE_UNIT, years=REFERENCE_YEARS)
    inflows = pd.read_csv(f'{CASE}/input_data/inputs.csv',
                          keep_default_na=False, na_values=[])
    poisoned = inflows.copy()
    poisoned.loc[0, 'Substance_main_parent'] = 'NOT_A_PRODUCT'

    try:
        model.create_inflows_vector(
            poisoned, year=str(inflows['Year'].iloc[0]), scenario=None,
            location=None, additional_specification=None)
    except TypeError as error:
        raise AssertionError(
            f'still failing inside numpy with an unreadable message: {error}')
    except Exception as error:
        message = str(error)
        assert 'NOT_A_PRODUCT' in message, \
            f'the offending value is not named:\n{message}'
        assert 'product' in message, \
            f'the column is not named:\n{message}'
    else:
        raise AssertionError('an unknown key was encoded without complaint')


# ----------------------------------------------------------------------
#  One sparse API, not two
# ----------------------------------------------------------------------

def test_the_LA_engine_builds_only_sparse_arrays() -> None:
    """
    `create_sparse_matrix` built a legacy `coo_matrix(...).tocsr()` -- the
    `spmatrix` branch -- while `solve_model` combined the result with
    `eye_array` from the newer sparse ARRAY API, and every type hint claimed
    `csr_array`, which is not what came back.

    It worked. The reason to care is that the two APIs differ in operator
    semantics -- `*` is matrix multiplication for `spmatrix` and elementwise
    for `sparray` -- so a mix is a trap for whoever edits this next, and the
    hints pointed the wrong way for anyone checking.
    """
    import numpy as np
    from scipy import sparse

    from src.recovery_model_LA import HelperFunctions

    matrix = HelperFunctions.create_sparse_matrix(
        np.array([1.0, 2.0]), np.array([0, 1]), np.array([1, 2]), 3)
    vector = HelperFunctions.create_vector(np.array([3.0]), np.array([1]), 3)

    for name, built in (('create_sparse_matrix', matrix),
                        ('create_vector', vector)):
        assert isinstance(built, sparse.sparray), (
            f'{name} returned {type(built).__name__}, which is the spmatrix '
            f'branch; the rest of this engine uses the sparse array API')

    assert matrix.shape == (3, 3), matrix.shape
    assert vector.shape == (3, 1), vector.shape
    assert matrix.toarray()[0, 1] == 1.0 and matrix.toarray()[1, 2] == 2.0
    assert vector.toarray()[1, 0] == 3.0



# --- the ramp can only go one way -------------------------------------------
#
# 2026-09-17: the battery case's `TCs` and `TCs_improved` had been exchanged.
# Every check this repository owns passed -- both tables summed to 1 in all 45
# groups, every value sat inside its bounds, and the keys matched in the same
# order -- because a swap of two tables with the SAME SHAPE is invisible to all
# of them. What it did was make the case get WORSE with time: copper off the
# pack cables 0.85 in 2030 falling to 0.60 in 2060, while the electronics cases
# those rates were borrowed from run 0.60 -> 0.85. It was found by reading the
# `source` column, which is not a check.
#
# Only a RECOVERED flow can be asserted. An intermediate one legitimately falls
# -- `F_in_car` in the electronics cases is what was not disassembled, and less
# of it is the improvement -- so the case's own `role` column decides this, not
# the flow's name.

RAMP_TOLERANCE = 1e-12

KEY_COLUMNS = ['Input_FlowID', 'Input_layer', 'Input_layer_key',
               'Output_FlowID', 'TC_target_layer', 'TC_target_key']


def _rows_that_fall(now, later, roles):
    """Recovered rows whose coefficient is smaller in the improved table."""
    # The two tables are read row for row, so a difference in the keys would
    # silently compare one row against another. `ramp` relies on the same
    # alignment; this is that prose invariant made executable.
    assert now[KEY_COLUMNS].equals(later[KEY_COLUMNS]), \
        'TCs and TCs_improved do not carry the same keys in the same order'

    keyed = now.merge(roles, on='Output_FlowID', how='left')
    keyed['later'] = later['value'].to_numpy()
    recovered = keyed[keyed['role'] == 'recovered']
    return recovered[recovered['later'] < recovered['value'] - RAMP_TOLERANCE]


def _ramp_of(case):
    """A case's two coefficient tables and its roles, or None if it is flat."""
    from src import case_tables

    if not case_tables.exists(case, 'TCs_improved'):
        return None
    now = case_tables.normalise(case_tables.read(case, 'TCs'))
    later = case_tables.normalise(case_tables.read(case, 'TCs_improved'))
    roles = case_tables.read(case, 'processes')[['Output_FlowID', 'role']]
    return now, later, roles.drop_duplicates()


def test_no_recovered_flow_falls_across_the_ramp() -> None:
    """
    Every committed case that improves, improves.

    Measured 2026-09-17 on all four: wiring, boards, battery and the car
    composition mockup all have zero falling rows. The pre-repair battery
    workbook had seven.
    """
    from src.plot_structure import find_cases

    checked = 0
    for case in find_cases():
        tables = _ramp_of(case)
        if tables is None:
            continue
        checked += 1
        falling = _rows_that_fall(*tables)
        assert falling.empty, (
            f'{case}: {len(falling)} recovered rows fall from TCs to '
            f'TCs_improved, so the case gets worse with time. First: '
            f"{falling.iloc[0]['Input_layer_key']} -> "
            f"{falling.iloc[0]['Output_FlowID']}, "
            f"{falling.iloc[0]['value']} -> {falling.iloc[0]['later']}. "
            f'Are the two sheets the right way round?')

    assert checked >= 3, \
        f'only {checked} cases carry a TCs_improved; this test stopped looking'


def test_two_tables_the_wrong_way_round_are_caught() -> None:
    """
    The detector itself, not the data it happens to be pointed at.

    Without this, weakening `_rows_that_fall` leaves a suite that still passes
    on four healthy cases and would not have caught the defect it was written
    for.
    """
    current, improved = _two_tables()
    roles = pd.DataFrame({'Output_FlowID': ['F_recovered', 'F_loss'],
                          'role': ['recovered', 'loss']})

    assert _rows_that_fall(current, improved, roles).empty, \
        'the right way round must be silent'

    swapped = _rows_that_fall(improved, current, roles)
    assert len(swapped) == 1, \
        f'the swap must be caught; got {len(swapped)} falling rows'
    assert float(swapped.iloc[0]['value']) == 0.80
    assert float(swapped.iloc[0]['later']) == 0.60



# --- a branching case, and what may be reported as stranded ------------------
#
# 2026-09-17: `_check_nothing_strands` took every resource in the composition
# against every non-terminal flow. That holds for a case whose branches all
# carry the same components and fails for one that splits: the battery sends
# the housing to a shredder and the cells to a liquid route, and the check
# asked for cable copper to have an exit from the cell road. 19 resources were
# reported as stranding mass that never arrives there.
#
# The fixture below is that shape and shares no name with any real case.

def _a_case_that_branches():
    """A product whose two components take two different roads."""
    composition = pd.DataFrame([
        # deepest filled layer is 2, so these are the component-layer resources
        dict((('Layer 1', 'Item'), ('Layer 2', 'shell'), ('Layer 3', ''),
              ('Layer 4', ''), ('Value', 0.6))),
        dict((('Layer 1', 'Item'), ('Layer 2', 'core'), ('Layer 3', ''),
              ('Layer 4', ''), ('Value', 0.4))),
        # and these are the elements inside them. TWO ON EACH ROAD, so that a
        # test can take one exit away and leave the flow with coefficients --
        # a flow no row leaves at all is skipped by the check, which is a
        # different hole and not the one these tests are about.
        dict((('Layer 1', 'Item'), ('Layer 2', 'shell'), ('Layer 3', 'steel'),
              ('Layer 4', 'Fe'), ('Value', 0.7))),
        dict((('Layer 1', 'Item'), ('Layer 2', 'shell'), ('Layer 3', 'coat'),
              ('Layer 4', 'Zn'), ('Value', 0.3))),
        dict((('Layer 1', 'Item'), ('Layer 2', 'core'), ('Layer 3', 'salt'),
              ('Layer 4', 'Li'), ('Value', 0.8))),
        dict((('Layer 1', 'Item'), ('Layer 2', 'core'), ('Layer 3', 'brine'),
              ('Layer 4', 'Na'), ('Value', 0.2))),
    ])
    processes = pd.DataFrame([
        dict(Input_FlowID='F_in', Output_FlowID='F_hard', role='intermediate'),
        dict(Input_FlowID='F_in', Output_FlowID='F_soft', role='intermediate'),
        dict(Input_FlowID='F_hard', Output_FlowID='F_iron', role='recovered'),
        dict(Input_FlowID='F_soft', Output_FlowID='F_lithium', role='recovered'),
    ])
    tcs = pd.DataFrame([
        # dismantling, keyed at the component layer: one road each
        dict(Input_FlowID='F_in', Input_layer='product', Input_layer_key='Item',
             Output_FlowID='F_hard', TC_target_layer='component',
             TC_target_key='shell', value=1.0),
        dict(Input_FlowID='F_in', Input_layer='product', Input_layer_key='Item',
             Output_FlowID='F_soft', TC_target_layer='component',
             TC_target_key='core', value=1.0),
        # each road moves on only the element that reaches it
        dict(Input_FlowID='F_hard', Input_layer='material', Input_layer_key='steel',
             Output_FlowID='F_iron', TC_target_layer='element',
             TC_target_key='Fe', value=1.0),
        dict(Input_FlowID='F_hard', Input_layer='material', Input_layer_key='coat',
             Output_FlowID='F_iron', TC_target_layer='element',
             TC_target_key='Zn', value=1.0),
        dict(Input_FlowID='F_soft', Input_layer='material', Input_layer_key='salt',
             Output_FlowID='F_lithium', TC_target_layer='element',
             TC_target_key='Li', value=1.0),
        dict(Input_FlowID='F_soft', Input_layer='material', Input_layer_key='brine',
             Output_FlowID='F_lithium', TC_target_layer='element',
             TC_target_key='Na', value=1.0),
    ])
    return processes, composition, tcs


def _stranding(processes, composition, tcs):
    from src.validate_inputs import _check_nothing_strands
    return _check_nothing_strands(processes, composition, tcs)


def test_a_branch_carrying_only_some_components_is_not_reported() -> None:
    """The battery's shape: nothing is wrong and nothing may be reported."""
    problems = _stranding(*_a_case_that_branches())
    assert not problems, \
        'a branching case was reported as stranding: ' \
        + '; '.join(p.message.splitlines()[0] for p in problems)


def test_a_resource_that_truly_cannot_leave_is_still_reported() -> None:
    """The check must not have been loosened into silence."""
    processes, composition, tcs = _a_case_that_branches()
    tcs = tcs[~((tcs['Input_FlowID'] == 'F_soft')
                & (tcs['TC_target_key'] == 'Li'))].reset_index(drop=True)

    problems = _stranding(processes, composition, tcs)
    assert len(problems) == 1, f'expected one problem, got {len(problems)}'
    assert 'Li' in problems[0].message and 'F_soft' in problems[0].message, \
        problems[0].message


def test_a_coarser_row_carries_its_elements_into_the_flow() -> None:
    """
    An element arrives wherever the component holding it was sent.

    Following reachability layer by layer instead reports NOTHING here: the
    element never appears to have moved, because the row that moved it is
    keyed at the component layer. That was the first version of this change,
    2026-09-17, and it made the check silent rather than wrong-headed.
    """
    processes, composition, tcs = _a_case_that_branches()
    tcs = tcs[~((tcs['Input_FlowID'] == 'F_hard')
                & (tcs['TC_target_key'] == 'Fe'))].reset_index(drop=True)

    problems = _stranding(processes, composition, tcs)
    assert len(problems) == 1, \
        'Fe reaches F_hard because the shell was sent there, and nothing ' \
        'moves it on -- that has to be reported'
    assert 'Fe' in problems[0].message and 'F_hard' in problems[0].message, \
        problems[0].message


def test_a_zero_coefficient_does_not_make_a_resource_arrive() -> None:
    """
    A 0 is the table saying the road is not taken, so nothing arrives by it.

    The battery writes both roads for every component and zeroes the one not
    taken. Reading a 0 as an arrival puts the whole composition on both roads
    and the branching case is back to being unreportable.
    """
    processes, composition, tcs = _a_case_that_branches()
    zero = pd.DataFrame([dict(
        Input_FlowID='F_in', Input_layer='product', Input_layer_key='Item',
        Output_FlowID='F_soft', TC_target_layer='component',
        TC_target_key='shell', value=0.0)])

    with_zero = pd.concat([tcs, zero], ignore_index=True)
    assert not _stranding(processes, composition, with_zero), \
        'a zero-valued row put the shell on the soft road'

    # The same row carrying mass MUST be reported: the shell now reaches
    # F_soft and nothing there moves iron on.
    carrying = with_zero.copy()
    carrying.loc[carrying.index[-1], 'value'] = 0.5
    problems = _stranding(processes, composition, carrying)
    assert len(problems) == 1 and 'F_soft' in problems[0].message, \
        'a real split onto the soft road left iron with no way out, unreported'



def test_two_scenarios_cannot_share_a_figure_folder() -> None:
    """
    The collision `folder_for` exists to prevent, one level down.

    A run is one scenario, so the battery's S1, S2 and S3 are three runs
    writing the same file names. Without the scenario in the path the third
    would sit under the first's name with nothing but a timestamp to say so --
    which is the case-level failure that put this function here in 2026-09-03,
    repeated exactly.
    """
    from src.figure_style import folder_for

    case = 'data/battery'
    plain = folder_for('figures', case)
    assert plain == os.path.join('figures', 'battery'), plain

    folders = {s: folder_for('figures', case, s) for s in ('S1', 'S2', 'S3')}
    assert len(set(folders.values())) == 3, folders
    for scenario, folder in folders.items():
        assert folder == os.path.join(plain, scenario), folder

    # and a second case is still somewhere else entirely
    assert folder_for('figures', 'data/bev_electronics_wiring', 'S1') \
        != folders['S1']


# ----------------------------------------------------------------------
#  Variants: one workbook, several versions of some of its rows (2026-10-08)
# ----------------------------------------------------------------------

def _case_with_versions(improved: bool = False) -> str:
    """
    A throwaway case whose coefficient tables hold two versions of one group.

    The group is `_two_tables()`: a recovered row and a loss row for Wiring.
    Version `own` is that table as it stands; version `BAU` recovers less. Both
    close to 1. Rows of a third group are written once, with the cell blank.
    """
    import tempfile

    folder = tempfile.mkdtemp()
    os.makedirs(f'{folder}/input_data')
    current, better = _two_tables(improved_by=0.2)
    common = current.iloc[:1].copy()
    common['Input_FlowID'] = 'F0'
    common['Output_FlowID'] = 'F1'
    common['TC_target_key'] = 'Frame'
    common[['value_min', 'value', 'value_max']] = [1.0, 1.0, 1.0]

    def stacked(own, bau):
        own = own.assign(variant='tc_set=own')
        bau = bau.assign(variant='tc_set=BAU')
        return pd.concat([common.assign(variant=''), own, bau], ignore_index=True)

    worse, worse_better = _two_tables(improved_by=0.1)
    worse[['value_min', 'value', 'value_max']] = [[0.30, 0.40, 0.50],
                                                  [0.50, 0.60, 0.70]]
    worse_better[['value_min', 'value', 'value_max']] = [[0.40, 0.50, 0.60],
                                                         [0.40, 0.50, 0.60]]
    stacked(current, worse).to_csv(f'{folder}/input_data/TCs.csv', index=False)
    if improved:
        stacked(better, worse_better).to_csv(
            f'{folder}/input_data/TCs_improved.csv', index=False)
        pd.DataFrame([dict(key='improvement_start', value='2030'),
                      dict(key='improvement_end', value='2060')]).to_csv(
            f'{folder}/input_data/source.csv', index=False)
    return folder


def _params_choosing(text: str):
    from src.params_schema import Params
    params = Params()
    params.run.variants = text
    return params


def test_a_case_that_offers_no_versions_reads_exactly_as_before() -> None:
    """
    Nothing about an existing case may move because versions exist.

    No `variant` column means no tags, no choices to make, no folder to add to
    the path, and `active` is `read` -- so the electronics, the traction motor
    and the battery produce the same numbers in the same places as yesterday.
    """
    from src import case_tables
    from src.figure_style import folder_for

    for case in ('data/battery', 'data/tractionmotor', CASE):
        raw = case_tables.read(case, 'TCs')
        assert 'variant' not in raw.columns, f'{case} already has a variant column'
        assert case_tables.active(case, 'TCs').equals(raw), case
        assert case_tables.offers(case) == {}, case
        assert case_tables.label(case) == '', case
        assert case_tables.alternatives(case) == [], case
        assert case_tables.chosen(case) == {}, case
    assert folder_for('figures', 'data/battery', 'S1') \
        == os.path.join('figures', 'battery', 'S1')


def test_the_choice_decides_which_rows_apply() -> None:
    """
    A row with a blank tag is always used; a tagged row only under its choice.

    And the RAW sheet keeps every row. A tool that reads a table, edits it and
    writes it back must not be able to lose the versions that happen not to be
    selected -- so only the model reads through `active`.
    """
    from src import case_tables

    case = _case_with_versions()
    raw = case_tables.read(case, 'TCs')
    assert len(raw) == 5 and 'variant' in raw.columns, raw

    for choice, recovered in (('own', 0.60), ('BAU', 0.40)):
        rows = case_tables.active(case, 'TCs', _params_choosing(f'tc_set={choice}'))
        assert 'variant' not in rows.columns, 'the tag column reached the model'
        assert len(rows) == 3, f'{choice}: {len(rows)} rows, expected the common one and two of its own'
        got = float(rows[rows['Output_FlowID'] == 'F_recovered']['value'].iloc[0])
        assert abs(got - recovered) < 1e-12, f'{choice}: recovered {got}, expected {recovered}'
        assert 'Frame' in set(rows['TC_target_key']), 'the common row was dropped'

    several = case_tables.parse_tag('tc_set=own|REC; sodium_route=mixed')
    assert several == {'tc_set': frozenset({'own', 'REC'}),
                       'sodium_route': frozenset({'mixed'})}, several
    both = pd.DataFrame({'variant': ['tc_set=REC; sodium_route=mixed', 'tc_set=REC'],
                         'x': [1, 2]})
    assert list(case_tables.select(both, {'tc_set': 'REC', 'sodium_route': 'mixed'})['x']) == [1, 2]
    assert list(case_tables.select(both, {'tc_set': 'REC', 'sodium_route': 'other'})['x']) == [2], \
        'a row naming two variants must need BOTH to hold'


def test_a_missing_or_unknown_choice_is_refused_never_defaulted() -> None:
    """
    A silent default would give an answer that looks like any other.

    If the case offers `tc_set` and the settings say nothing, quietly using the
    first version would be a run whose meaning nobody chose. The message names
    what the case offers. A choice for a variant this case does not offer is NOT
    an error: one setting serves a whole study, and its cases differ.
    """
    from src import case_tables

    case = _case_with_versions()
    for text, expected in (('', "does not make it"),
                           ('sodium_route=mechanical', "does not make it"),
                           ('tc_set=REC', "offers BAU | own")):
        try:
            case_tables.chosen(case, _params_choosing(text))
        except case_tables.VariantError as error:
            assert expected in str(error), f'{text!r}: {error}'
        else:
            raise AssertionError(f'{text!r} was accepted for a case that offers tc_set')

    ok = case_tables.chosen(case, _params_choosing('tc_set=BAU; something_else=x'))
    assert ok == {'tc_set': 'BAU'}, ok

    for bad in ('tc_set', 'tc_set=', '=own', 'tc_set=own; tc_set=BAU', 'a=b|c'):
        try:
            case_tables.parse_selection(bad)
        except case_tables.VariantError:
            continue
        raise AssertionError(f'{bad!r} was accepted as a selection')
    assert not [i for i in _params_choosing('tc_set=own').validate() if 'variants' in i]
    assert [i for i in _params_choosing('tc_set').validate()], \
        'the settings did not refuse a selection that reads <name> alone'


def test_the_choice_reaches_the_ramp_and_every_year_closes() -> None:
    """
    The choice is made BEFORE the ramp, on both sheets.

    `ramp` lines the two tables up by identity and finds a coefficient twice if
    both versions are still in them. After the choice each table holds one
    version, the ramp runs on those, and each year of each version closes to 1.
    """
    from src import case_tables

    case = _case_with_versions(improved=True)
    years = list(range(2020, 2075, 5))
    seen = {}
    for choice in ('own', 'BAU'):
        out = case_tables.coefficients(case, years, _params_choosing(f'tc_set={choice}'))
        assert 'variant' not in out.columns
        totals = out[out['Input_FlowID'] == 'F1'].groupby('Year')['value'].sum()
        assert float((totals - 1.0).abs().max()) < 1e-12, f'{choice} does not close'
        seen[choice] = out[(out['Output_FlowID'] == 'F_recovered')
                           & (out['Year'] == '2060')]['value'].astype(float).iloc[0]
    assert abs(seen['own'] - 0.80) < 1e-12 and abs(seen['BAU'] - 0.50) < 1e-12, seen


def test_every_version_is_checked_not_only_the_selected_one() -> None:
    """
    A version nobody has selected yet must not be a surprise when someone does.

    The `BAU` version here totals ABOVE 1, which creates mass. The selected
    version is clean, so the ordinary check passes -- and the every-version
    check names the one that is not, by its choice.
    """
    from src.validate_inputs import check, check_every_choice

    folder = _case_with(TCs_csv=lambda f: f.assign(variant=''))
    tcs = pd.read_csv(f'{folder}/input_data/TCs.csv', keep_default_na=False, na_values=[])
    # One resource -- component C2 of P1 in F1 -- reaching two output flows, at
    # 0.04 each. In the BAU version the first of them is 1.0, so the resource
    # totals 1.04: more of it leaves than entered.
    target = tcs[(tcs['Input_FlowID'] == 'F1') & (tcs['Input_layer_key'] == 'P1')
                 & (tcs['TC_target_key'] == 'C2')]
    assert len(target) == 2, target
    own = target.assign(variant='tc_set=own')
    worse = target.assign(variant='tc_set=BAU')
    worse.loc[worse.index[0], 'value'] = 1.0
    rest = tcs.drop(target.index)
    pd.concat([rest, own, worse], ignore_index=True).to_csv(
        f'{folder}/input_data/TCs.csv', index=False)

    assert not [p for p in check(folder) if p.severity == 'ERROR'], \
        'the selected version was meant to be clean'
    found = [p for p in check_every_choice(folder) if p.severity == 'ERROR']
    assert found, 'a version that creates mass was not reported'
    assert all(p.message.startswith('[tc_set=BAU]') for p in found), found
    assert any('ABOVE 1' in p.message for p in found), found


def test_results_of_different_choices_cannot_share_a_folder() -> None:
    """
    The collision `folder_for` exists to prevent, a third time.

    A REC run written over an `own` run is the last run's figures under every
    name. The choice follows the scenario in the path, for figures and for the
    solution files, and a case that offers nothing keeps its old paths.
    """
    from src import case_tables
    from src.figure_style import folder_for
    from src.recovery_model_optimized import RecoveryModelOptimized

    case = _case_with_versions()
    own = case_tables.label(case, _params_choosing('tc_set=own'))
    bau = case_tables.label(case, _params_choosing('tc_set=BAU'))
    assert (own, bau) == ('own', 'BAU'), (own, bau)

    # the default settings choose tc_set=own, so folder_for names that one
    assert folder_for('figures', case, 'S1').endswith(os.path.join('S1', 'own'))
    assert folder_for('figures', case).endswith(os.path.join(os.path.basename(case), 'own'))
    assert folder_for('figures', 'data/battery', 'S1') \
        == os.path.join('figures', 'battery', 'S1')

    engine = RecoveryModelOptimized.__new__(RecoveryModelOptimized)
    engine.data_folder, engine.scenario = case, 'S1'
    assert os.path.dirname(engine.output_path('solution.csv')).endswith(
        os.path.join('output_data', 'S1', 'own'))
    assert case_tables.label_for([case, 'data/battery'], _params_choosing('tc_set=BAU')) == 'BAU'
    assert case_tables.label_for(['data/battery', 'data/tractionmotor']) == ''


# ----------------------------------------------------------------------
#  The battery cases and the builder that writes them (2026-10-08)
# ----------------------------------------------------------------------

def _builder():
    """tools/build_battery_cases.py, which is a script and so is loaded by path."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        'build_battery_cases', os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), 'tools', 'build_battery_cases.py'))
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs: its dataclasses look their own module up by name.
    sys.modules['build_battery_cases'] = module
    spec.loader.exec_module(module)
    return module


def test_the_route_mix_is_read_from_the_first_block_only() -> None:
    """
    THE FAULT THAT GAVE A DIRECT SHARE OF 82 % FOR A ROUTE THE PAPER GIVES 0.1 %.

    The supplement's Structural_Decomposition sheet repeats `Route 1` ... `Route 5`
    under every table below the route mix -- the efficiency of each route for cobalt,
    copper, lithium, nickel, aluminium and graphite -- with the same column headings.
    A reader that kept going overwrote the shares with the last table's efficiencies.
    What is checked is what the paper states: every scenario and year sums to 1, and
    the direct route is a tenth of a per cent of the mix in 2024 and 2032.
    """
    mix = _builder().read_route_mix()
    for scenario, years in mix.items():
        for year, shares in years.items():
            assert abs(sum(shares.values()) - 1.0) < 2e-3, (scenario, year, shares)
    assert mix['OBS'][2024][5] == 0.001 and mix['BAU'][2032][5] == 0.001, mix['BAU'][2032]
    assert abs(mix['REC'][2050][5] - 0.082) < 1e-9, mix['REC'][2050]


def test_a_line_through_the_papers_two_anchors_is_exact_between_them() -> None:
    """
    The paper runs straight between its anchor years, so the model reproduces it
    exactly from 2032 to 2050 when the 2030 and 2060 tables are the line through
    those two values read at 2030 and 2060. Checked at every year of the window.
    """
    from src.case_tables import _weight

    build = _builder()
    for at_2032, at_2050 in ((0.50, 0.80), (0.2037, 0.5044), (0.9, 0.9), (0.0, 0.0)):
        now, later = build.through(at_2032, at_2050)
        for year in range(2032, 2051):
            paper = at_2032 + (at_2050 - at_2032) * (year - 2032) / 18.0
            model = now + (later - now) * _weight(year, 2030, 2060)
            assert abs(model - paper) < 1e-12, (year, model, paper)

    low, mode, high = (0.6, 0.8, 1.0), (0.5, 0.9, 1.0), None
    now, later = build.fitted(low, mode)
    for triple in (now, later):
        assert 0.0 <= triple[0] <= triple[1] <= triple[2] <= 1.0, triple
    assert build.mirror((0.7, 0.85, 0.97)) == (0.03, 0.15, 0.3), build.mirror((0.7, 0.85, 0.97))


def test_every_battery_case_closes_in_every_version() -> None:
    """
    The five cases, built from the sources, close in all of their versions.

    For every combination of tc_set and sodium_route a case offers: the two sheets
    name the same coefficients once each, every range is inside [0, 1] and in order,
    and every resource's rows add up to 1 at the mode. A version nobody has selected
    is read the day somebody does, so it is checked now -- and the numbers are not
    asserted: they come from the paper and the report, and change when those do.

    This reads `data/battery` for the rows it copies (dismantling, the shredder, the
    collectors), so it fails loudly if those rows go missing.
    """
    build = _builder()
    built = build.build_all()
    assert set(built) == {case.folder for case in build.CASES}, set(built)
    for name, tables in built.items():
        problems = build.check_case(name, tables)
        assert not problems, f'{name}:\n  ' + '\n  '.join(problems)

    from src import case_tables
    offers = {name: {k: sorted(v) for k, v in case_tables.offered(tables['TCs']).items()}
              for name, tables in built.items()}
    assert offers['battery_solid_state'] == {}, 'the solid-state case offers no choice'
    assert offers['battery_sodium']['sodium_route'] == ['mechanical', 'mechanical_direct'], offers
    for name in ('battery_lfp', 'battery_lmfp', 'battery_nmc_high', 'battery_sodium'):
        assert offers[name]['tc_set'] == ['BAU', 'REC', 'own'], (name, offers[name])


def test_a_component_with_no_elements_leaves_at_the_split_not_in_a_road() -> None:
    """
    THE FAULT THAT LOST 3.5 % OF THE CELL STREAM (2 % OF EVERYTHING COLLECTED)
    WITHOUT A WORD.

    The cell casing, the separator and the sodium cells' unitemised remainder have
    no element upstream. In the composition each is a LEAF: its placeholder
    material has no children, so no `rest` is derived under it. A row keyed at
    `rest` never fires, and the component's whole mass arrived at a road and stopped
    there -- no error, nothing in any total. `data/battery` does exactly this.

    So in the new cases such a component is sent to a loss flow at the split, once,
    and appears in no road at all.
    """
    build = _builder()
    built = build.build_all()
    for case in build.CASES:
        if not case.roads:
            continue
        tcs = built[case.folder]['TCs']
        leaves = [c for c in case.cell if not build.has_elements(case, c)]
        assert leaves, f'{case.folder} was expected to have components without elements'
        for component in leaves:
            mine = tcs[(tcs['Input_layer_key'] == component) | (tcs['TC_target_key'] == component)]
            roads = mine[mine['Input_FlowID'].isin([build.ROADS[r]['entry'] for r in case.roads])]
            assert not len(roads), f'{case.folder}: {component} reaches a road'
            leaving = mine[(mine['Input_FlowID'] == 'F_cells')]
            assert list(leaving['Output_FlowID']) == [build.UNRESOLVED], \
                f'{case.folder}: {component} leaves F_cells as {list(leaving["Output_FlowID"])}'
            # Labelled as what it is. The loss figure names each wedge by the process that
            # makes the loss flow, so a road's name here would charge that road with mass
            # that never reached it.
            assert set(leaving['process']) == {build.UNRESOLVED_PROCESS}, \
                f'{case.folder}: {component} is labelled {set(leaving["process"])}, not as unresolved material'


def test_a_subtitle_wraps_to_the_figure_only_when_asked_and_only_when_too_long() -> None:
    """
    05's combined figure lists its streams in the subtitle, and with six of them the
    line ran off the right edge of the figure and cut the sentence that says what
    the bands are (2026-10-09).

    `header(..., wrap=True)` fits the subtitle to the figure. Asked for nothing it
    behaves as it always did, so no other figure moves; and a subtitle that already
    fits is left alone, character for character and in the space it reserves, so the
    figure that fits -- the frozen copper_combined.png -- is the same figure.
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    from src.figure_style import THEMES
    from src.plot_monte_carlo import header

    colours = THEMES['light']
    short = ('2020-2070, means, added per draw.  wiring + boards + battery.  '
             "each band is 95% of that line's own draws")
    long = ('2020-2070, means, added per draw.  '
            + ' + '.join(f'bev electronics case number {n} (Cu)' for n in range(12))
            + ".  each band is 95% of that line's own draws")

    def drawn(subtitle, **kwargs):
        figure = plt.figure(figsize=(10, 6), dpi=100)
        panel = figure.add_subplot(111)
        header(figure, 'a title', colours, subtitle, **kwargs)
        figure.canvas.draw()
        # the subtitle is the smaller text (9.5 pt, >= 9 pt FigureTests minimum); the title is 12.5 pt
        text = next(t for t in figure.texts if abs(t.get_fontsize() - 9.5) < 1e-6)
        return figure, panel, text

    def width(figure, text):
        return text.get_window_extent(figure.canvas.get_renderer()).width

    # the premise: with wrap=False, a long subtitle is wider than the figure
    figure, panel, text = drawn(long, wrap=False)
    assert width(figure, text) > figure.get_figwidth() * figure.dpi, 'the long subtitle already fits'
    plain_top = panel.get_position().y1
    plt.close(figure)

    # asked, it wraps, every line fits, and the room it takes is reserved
    figure, panel, text = drawn(long, wrap=True)
    lines = text.get_text().split('\n')
    assert len(lines) > 1, 'the long subtitle was not wrapped'
    assert ' '.join(lines) == long, 'wrapping changed the words'
    for line in lines:
        piece = figure.text(0, 0, line, fontsize=text.get_fontsize())
        assert piece.get_window_extent(figure.canvas.get_renderer()).width \
            <= figure.get_figwidth() * figure.dpi, f'a wrapped line is still too wide: {line!r}'
        piece.remove()
    assert panel.get_position().y1 < plain_top, 'the extra lines took no room from the panel'
    plt.close(figure)

    # a subtitle that fits is left exactly as it was
    figure_a, panel_a, text_a = drawn(short, wrap=False)
    figure_b, panel_b, text_b = drawn(short, wrap=True)
    assert text_b.get_text() == short, 'a subtitle that fits was changed'
    assert panel_a.get_position().bounds == panel_b.get_position().bounds, \
        'a subtitle that fits moved the panel'
    plt.close(figure_a)
    plt.close(figure_b)


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith('test_') and callable(value)]
    failures = 0
    for test in tests:
        try:
            test()
        except AssertionError as error:
            failures += 1
            print(f'FAIL  {test.__name__}\n      {error}\n')
        except Exception:
            failures += 1
            print(f'ERROR {test.__name__}')
            traceback.print_exc()
        else:
            print(f'ok    {test.__name__}')

    print(f'\n{len(tests) - failures} of {len(tests)} passed')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
