"""
tools/check_ratios.py -- does the fleet case agree with the review?

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

    ./.venv/bin/python tools/check_ratios.py

ONE FIGURE, ONE QUESTION. The fleet case runs both routes at once, and the
review publishes each route's end-to-end coefficient. So the case's ratio is
predictable from them, and this figure checks that it lands where it should.

    expected  =  disassembly  +  (1 - step 2) x shredder

⚠️ THAT IS NOT A WEIGHTED AVERAGE, AND THE `d x dis + (1-d) x shr` THIS FILE
USED TO WRITE WAS WRONG TWICE OVER. The review's disassembly coefficient
ALREADY contains step 2 -- it is capture x removal x the rest of the chain --
so the disassembly road contributes the published number in full, not a share
of it. The shredder road is fed only by what step 2 leaves behind, and the
review's shredder coefficient already contains capture x feed, so that road
contributes the published number scaled by `1 - step 2`.

The consequence is worth stating plainly: **the fleet recovers MORE than pure
disassembly**, because the pure disassembly case writes the unremoved 7% off
as a loss while the fleet sends it to a shredder that gets some of it back.

The earlier version was also not a check at all. It blended at an invented
`DISASSEMBLY_SHARE` that the case itself was built from, so it compared the
case against a number derived from the case and agreed with itself to within
1.9 pp. It now blends at the review's own step 2, and the two anchors are the
review's published end-to-end values, so the case and the expectation come
from different places and disagreeing is possible.

The figure draws the model's own recovered/collected per year, and that
expectation at 2030 and 2060. If the line does not land on it, either the case
or the review's arithmetic is wrong -- and the figure says which way it is off
rather than leaving it to be taken on trust.
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.bootstrap import ensure_venv

ensure_venv()

from src.figure_style import PALETTE, chart, report_sweep, write
from src.params_schema import current

# ⚠️ THE REVIEW'S OWN END-TO-END COEFFICIENTS, typed from
# RAWCLIC_BEV_Motor_Recycling_TC_V1.xlsx (TC_2030 / TC_2060, both route
# sheets). They are the thing being checked against, so they are not computed
# from the case -- that would be the case checking itself.
#
# The 2030 shredder magnet value is 0.0157, not the sheet's 0.02: that cell
# quotes the STEP as if it were the chain, while the same sheet applies capture
# and feed to copper, aluminium and steel, and the 2060 sheet applies them to
# the magnet too. See tools/build_tractionmotor_case.py, SHR30.
REVIEW = {
    'Nd':         {'dis': (0.41, 0.65), 'shr': (0.0157, 0.265)},
    'Pr':         {'dis': (0.41, 0.65), 'shr': (0.0157, 0.265)},
    'Dy':         {'dis': (0.41, 0.65), 'shr': (0.0157, 0.265)},
    'Tb':         {'dis': (0.41, 0.65), 'shr': (0.0157, 0.265)},
    'copper':     {'dis': (0.64, 0.74), 'shr': (0.59, 0.70)},
    'aluminium':  {'dis': (0.66, 0.76), 'shr': (0.61, 0.73)},
    'steel':      {'dis': (0.60, 0.71), 'shr': (0.72, 0.83)},
}
ANCHORS = (2030, 2060)
CASE = 'data/tractionmotor'


def model_ratio(case: str, scenario: str) -> pd.DataFrame:
    """Recovered over collected, per resource per year, from the workbook."""
    from src.rest import recovered_flows
    from src import case_tables

    # NO SCENARIO FOLDER. The case declares `scenario_alias = *=mix`, so it
    # has one export and no scenario dimension, and its outputs sit at the top
    # of output_data/ -- see STUDIES['tractionmotors'] in params_schema.
    path = os.path.join(case, 'output_data', scenario,
                        'recovery_results.xlsx') if scenario else \
        os.path.join(case, 'output_data', 'recovery_results.xlsx')
    if not os.path.exists(path):
        raise SystemExit(f'{path} is not there. Set run.study="tractionmotors" and run 04_run_monte_carlo.py.')

    layers = ['Layer 1', 'Layer 2', 'Layer 3', 'Layer 4']
    rows = pd.read_excel(path, sheet_name='Distribution').fillna('')
    for column in layers:
        if column not in rows.columns:
            rows[column] = ''
    deepest = rows[layers[::-1]].astype(str)
    resource = deepest.iloc[:, 0].copy()
    for column in deepest.columns[1:]:
        resource = resource.where(resource != '', deepest[column])
    rows['resource'] = resource.fillna('')
    rows['depth'] = (rows[layers].astype(str) != '').sum(axis=1)
    keys = ['Stock/Flow ID', 'Year', 'resource']
    rows = rows[rows['depth'] == rows.groupby(keys)['depth'].transform('min')]

    keep = set(recovered_flows(case, case_tables.read(case, 'TCs')))
    back = (rows[rows['Stock/Flow ID'].isin(keep)]
            .groupby(['Year', 'resource'], as_index=False)['mean'].sum())
    into = (rows[rows['Stock/Flow ID'] == 'F_collected']
            .groupby(['Year', 'resource'], as_index=False)['mean'].sum())
    joined = back.merge(into, on=['Year', 'resource'], suffixes=('_back', '_in'))
    joined['ratio'] = 100 * joined['mean_back'] / joined['mean_in']
    return joined


def share_of(case: str) -> tuple[float, float]:
    """
    The case's own step 2 -- motor removal -- at both horizons.

    Read from the case rather than typed, because it is the thing the fork is
    made of: if the workbook is revised and the builder rerun, the expectation
    has to move with it.
    """
    from src import case_tables
    out = []
    for sheet in ('TCs', 'TCs_improved'):
        table = case_tables.read(case, sheet)
        row = table[(table['Output_FlowID'] == 'F_removed')
                    & (table['TC_target_key'].astype(str) == 'magnet')]
        out.append(float(row['value'].iloc[0]))
    return out[0], out[1]


def main() -> int:
    params = current()
    scenario = params.run.scenario
    ratios = model_ratio(CASE, scenario)
    share = share_of(CASE)

    resources = [r for r in REVIEW if r in set(ratios['resource'])]
    figure, panel, colours = chart(1200, 760, params.figures.theme)

    print(f'{"resource":12s} {"year":>6s} {"model":>8s} {"expected":>9s} {"gap":>8s}')
    worst = 0.0
    for place, resource in enumerate(resources):
        colour = PALETTE[place % len(PALETTE)]
        here = ratios[ratios['resource'] == resource].sort_values('Year')
        panel.plot(here['Year'], here['ratio'], color=colour, linewidth=2.4,
                   marker='o', markersize=3.5, label=resource)
        for index, year in enumerate(ANCHORS):
            dis, shr = REVIEW[resource]['dis'][index], REVIEW[resource]['shr'][index]
            expected = 100 * (dis + (1 - share[index]) * shr)
            panel.plot([year], [expected], marker='_', markersize=26,
                       markeredgewidth=3.0, color=colour, zorder=5)
            got = here[here['Year'] == year]['ratio']
            if len(got):
                gap = float(got.iloc[0]) - expected
                worst = max(worst, abs(gap))
                print(f'{resource:12s} {year:6d} {float(got.iloc[0]):7.1f}% '
                      f'{expected:8.1f}% {gap:+7.1f} pp')

    panel.set_ylabel('recovered, % of what reached a recycler',
                     color=colours['title'], fontsize=14)
    panel.set_xlabel('year', color=colours['meta'], fontsize=13)
    panel.set_ylim(0, 100)
    panel.grid(True, axis='y', color=colours['rule'], linewidth=0.7)
    panel.tick_params(labelsize=13)
    panel.legend(fontsize=12, frameon=False, loc='upper left', ncol=2)
    panel.text(0.0, 1.11, 'Does the fleet case agree with the review?',
               transform=panel.transAxes, fontsize=17, fontweight='bold',
               color=colours['title'], va='center', parse_math=False)
    panel.text(0.0, 1.045,
               f'lines: this model, magnet grade drawn per draw.  dashes at '
               f'2030 and '
               f'2060: the review’s disassembly coefficient plus its '
               f'shredder coefficient on the {1 - share[0]:.0%} and '
               f'{1 - share[1]:.0%} that step 2 leaves in the hulk.  '
               f'worst gap {worst:.1f} pp.',
               transform=panel.transAxes, fontsize=11, color=colours['sub'],
               va='center', parse_math=False)
    figure.subplots_adjust(top=0.85, left=0.09, right=0.98, bottom=0.11)

    out = os.path.join(params.figures.out_dir, 'tractionmotor', scenario) \
        if scenario else os.path.join(params.figures.out_dir, 'tractionmotor')
    written = write(figure, out, 'agreement_with_the_review',
                    params.figures.enabled(), params.figures.dpi,
                    essential=True)
    for path in written:
        print(f'\nwrote {path}')
    # This writes into the case's own figure folder, which 02 and 03 sweep.
    # Claiming the file keeps it out of their "nobody wrote this" report --
    # and means a renamed check figure is cleared like any other.
    report_sweep(out, 'ratio check', written)
    print(f'worst gap: {worst:.1f} percentage points')
    return 0


if __name__ == '__main__':
    sys.exit(main())
