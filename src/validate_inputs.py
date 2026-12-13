"""
src/validate_inputs.py
======================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

Check the three input tables before the model uses them.

WHY THIS EXISTS
---------------
Four of the seven engine divergences in documentation/DEFECTS.md are the same
absence: nothing looked at the input tables before they were used. What each
engine did instead:

  - An inflow naming a flow that appears in no TC added 4000 Mg of phantom mass
    to basic_test under the optimized engine, silently, and killed the LA
    engine with `TypeError: can only concatenate str (not "int") to str`
    (DEFECTS.md 2.7).
  - A composition row filling only Layer 1 invented exactly the mass of its own
    product, again silently (2.6).
  - A composition defined for one flow was applied to every flow sharing its
    parent (2.1) -- since fixed in the engine itself, so what remains here is
    the check that every inflow's (flow, product) pair actually has a
    composition to expand into.

Every one of those is visible in the CSVs before a single row is joined, and at
that point the message can still name the file, the column and the value. That
is what this module does.

ERRORS AND WARNINGS
-------------------
An ERROR means the input cannot be read as meaning anything: a key that names
nothing, a row with a hole in it. The run stops.

A WARNING means the input is readable but the two engines disagree about what
it means. That is now only DEFECTS.md 2.3, an unspecified semantic whose answer
belongs to whoever owns the method -- not a mistake, and the answer belongs to whoever owns the method -- so they are
reported and the run continues. The defect-case folders are built from exactly
these patterns and must stay runnable, which is the other reason they do not
stop anything.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import pandas as pd

LAYERS = ['Layer 1', 'Layer 2', 'Layer 3', 'Layer 4']

# The user guide's layer names, in depth order, as they appear in TCs.csv.
LAYER_NAMES = ['product', 'component', 'material', 'element']

READ = dict(keep_default_na=False, na_values=[])


class InputDataError(ValueError):
    """Raised when an input table cannot be read as meaning anything."""


@dataclass
class Problem:
    severity: str        # 'ERROR' or 'WARNING'
    defect: str          # the DEFECTS.md section this prevents
    message: str

    def __str__(self) -> str:
        return f'  {self.severity:<7} [{self.defect}] {self.message}'


def _load(folder: str, tables: dict | None = None, selection: dict | None = None
          ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Read the three tables, or take the ones already in memory.

    `selection` names the version of the coefficients to read when a case offers
    several (src/case_tables.py); None means the one the settings choose.
    """
    if tables is not None:
        # The inflow and composition come straight from the upstream draws and
        # are never written to disk; only TCs.csv is a file anyone keeps.
        from src import case_tables
        tcs = tables.get('tcs')
        if tcs is None:
            if not case_tables.exists(folder, 'TCs'):
                raise InputDataError(
                    f"{folder} has no transfer coefficients.\nThey are the one "
                    f"table you write; run tools/make_skeleton.py to generate it.")
            tcs = case_tables.active(folder, 'TCs', selection=selection)
        return tables['inputs'], tables['composition'], tcs

    return _load_from_disk(folder, selection)


def _load_from_disk(folder: str, selection: dict | None = None
                    ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    from src import case_tables

    path = os.path.join(folder, 'input_data')
    # inputs and composition are only ever files for a hand-built case with no
    # upstream -- the fixtures, and test_generality's panel. TCs may be a sheet.
    missing = [name for name in ('inputs.csv', 'composition.csv')
               if not os.path.exists(os.path.join(path, name))]
    if not case_tables.exists(folder, 'TCs'):
        missing.append('TCs')
    if missing:
        raise InputDataError(
            f"{path} is missing {', '.join(missing)}.\n"
            f"A case folder needs inputs.csv, composition.csv, and transfer "
            f"coefficients as either TCs.csv or a TCs sheet in case.xlsx.")
    return (pd.read_csv(os.path.join(path, 'inputs.csv'), **READ),
            pd.read_csv(os.path.join(path, 'composition.csv'), **READ),
            case_tables.active(folder, 'TCs', selection=selection))


def _known_keys(composition: pd.DataFrame) -> dict[str, set[str]]:
    """Every resource name that exists at each layer, from the composition."""
    return {name: {value for value in composition[column].unique() if value}
            for name, column in zip(LAYER_NAMES, LAYERS)}


def _key_depth(row: pd.Series, target_depth: int) -> int:
    """
    The layer a coefficient's `Input_layer_key` is read at: its own `Input_layer`.

    Added 2026-12-12 (ported from Biborka Boga's 2026-12-11 fix in
    RAWCLICHeatPumps). `_what_reaches` and `_check_nothing_strands` used to read
    the input key one layer above the target, always. That held for skeleton rows
    keyed on the immediate parent, but failed for rows keyed further up
    (product -> material) or within the same layer (component -> component,
    material -> material, DEFECTS.md 2.5 -- e.g. metal refining routes keyed on
    each material regardless of component). The engines read the key at the row's
    own `Input_layer` (`src/process_join.py`), so those rows moved mass while
    validation falsely flagged them as stranded.

    An `Input_layer` that is not a known layer name falls back to the layer above
    the target; the invalid name itself is reported in `check`.
    """
    depth_of = {name: depth for depth, name in enumerate(LAYER_NAMES)}
    layer = str(row.get('Input_layer', '')).strip()
    return depth_of[layer] if layer in depth_of else max(target_depth - 1, 0)


def _what_reaches(paths: list[tuple], tcs: pd.DataFrame,
                  entered: set) -> dict[str, set]:
    """
    Which composition rows actually arrive in each flow, by following the
    coefficients. Returned as {flow: {position in `paths`, ...}}.

    Everything the composition defines enters at the flows mass enters by, and
    from there a row reaches a flow only if some coefficient MOVES it there.

    WHY THIS EXISTS -- 2026-09-17
    -----------------------------
    `_check_nothing_strands` used to assume every resource reached every flow.
    That is true of a case whose branches all carry the same components, and
    false of the battery: dismantling sends the housing one way and the cells
    the other, and the two carry disjoint components. The check asked for cable
    copper to have an exit from the cell road and for cathode lithium to have
    one from the shredder -- 19 resources reported as stranding mass that never
    arrives. Any case that branches would have hit the same wall.

    A COARSER ROW CARRIES ITS FINER ONES. A coefficient keyed at the component
    layer moves every element inside that component, so reachability is
    followed on whole composition rows and projected onto a layer afterwards.
    Following it layer by layer instead reports nothing, because the element
    that a component-keyed row carried never appears to have moved at all.

    A COEFFICIENT OF EXACTLY 0 MOVES NOTHING, so it does not make a row reach
    anywhere: that is the row saying the road is not taken, and this check
    exists to protect mass that is actually there. A BLANK coefficient is
    treated as open -- a number nobody has written yet must not switch a check
    off, and an unfilled table is refused elsewhere anyway.

    THE INPUT KEY IS READ AT THE ROW'S OWN `Input_layer` (`_key_depth`), matching
    `src/process_join.py` -- not always one layer above the target.
    """
    depth_of = {name: depth for depth, name in enumerate(LAYER_NAMES)}
    values = (pd.to_numeric(tcs['value'], errors='coerce')
              if 'value' in tcs.columns else None)

    moves = []
    for position, (_, row) in enumerate(tcs.iterrows()):
        layer = str(row['TC_target_layer']).strip()
        if layer not in depth_of:
            continue                       # reported already as an unknown layer
        if values is not None and values.iloc[position] == 0:
            continue
        moves.append((str(row['Input_FlowID']).strip(),
                      str(row['Output_FlowID']).strip(),
                      depth_of[layer],
                      str(row['TC_target_key']),
                      str(row['Input_layer_key']),
                      _key_depth(row, depth_of[layer])))

    reach = {flow: set(range(len(paths))) for flow in entered}
    moving = True
    while moving:                          # a fixed point; the graph is tiny
        moving = False
        for source, target, depth, key, parent_key, parent_depth in moves:
            arrived = reach.setdefault(target, set())
            for index in list(reach.get(source, ())):
                path = paths[index]
                if path[depth] != key:
                    continue
                if parent_key and '*' not in parent_key \
                        and path[parent_depth] != parent_key:
                    continue
                if index not in arrived:
                    arrived.add(index)
                    moving = True
    return reach


def _check_nothing_strands(processes: pd.DataFrame | None,
                           composition: pd.DataFrame,
                           tcs: pd.DataFrame) -> list[Problem]:
    """
    Every resource entering a flow that something leaves must have a
    coefficient to leave it by. Otherwise its mass stops there and vanishes.

    A flow nothing leaves is terminal and exempt -- recovered, lost, handed
    off. Which flows those are is read from the `processes` table, never
    listed here: a flow is terminal exactly when it is no process's input.

    WHY THIS IS AN ERROR AND NOT A WARNING
    --------------------------------------
    The mass does not go somewhere questionable. It is gone, the totals no
    longer add up, and nothing else notices -- the run writes a solution, draws
    its figures and reports a recovery rate computed from less mass than
    entered. On 2026-09-01 that was 5.9% of the electronics case, found by
    totalling the terminal flows by hand.

    The opposite direction has been checked since 2026-08-17: a TC row naming a
    resource that does not exist. That one is a warning, correctly -- an inert
    row costs nothing. This one is the same join read the other way round, and
    it costs the answer.

    WHICH RESOURCES ARRIVE IS FOLLOWED, NOT ASSUMED. `_what_reaches` walks the
    coefficients from the flows mass enters by. Before 2026-09-17 this took
    every resource in the composition against every flow, which a branching
    case fails for no reason -- see that function.

    THE MATCHING RULE IS THE ENGINE'S
    ---------------------------------
    A row covers a resource when its target key names the resource and its
    input key names what the resource sits in at the row's own `Input_layer` --
    or is blank or a wildcard, which both mean "whatever sits there". That is
    the join `src/process_join.py` makes, and the same precedence the engine
    applies (DEFECTS.md 2.3), stated once here for coverage rather than for
    which row wins.

    Changed 2026-12-12 (ported from RAWCLICHeatPumps 2026-12-11): the input key
    used to be compared with the layer directly above the target, rejecting valid
    rows keyed further up (`product -> material`) or on the same layer
    (`component -> component`, `material -> material`, DEFECTS.md 2.5).
    """
    if processes is None or 'Input_FlowID' not in tcs.columns:
        return []

    flows_with_an_exit = {str(flow).strip() for flow in processes['Input_FlowID']}
    # WHERE MASS ENTERS: a flow the processes table names as an input and never
    # as an output. The mirror of how terminal flows are found, and for the same
    # reason -- no flow name is written in this file. A table that names none
    # keeps the old assumption rather than leaving the check with nothing to do.
    outputs = ({str(flow).strip() for flow in processes['Output_FlowID']}
               if 'Output_FlowID' in processes.columns else set())
    entered = (flows_with_an_exit - outputs) or flows_with_an_exit

    depth_of = {name: depth for depth, name in enumerate(LAYER_NAMES)}
    paths = [tuple(str(row[column]) for column in LAYERS)
             for _, row in composition.iterrows()]
    reach = _what_reaches(paths, tcs, entered)

    problems = []
    for flow in sorted(flows_with_an_exit):
        leaving = tcs[tcs['Input_FlowID'].astype(str).str.strip() == flow]
        if not len(leaving):
            continue                       # named as an input by no coefficient

        for layer in sorted({str(value).strip()
                             for value in leaving['TC_target_layer']}):
            if layer not in depth_of:
                continue                   # already reported as an unknown layer
            depth = depth_of[layer]
            # What each row leaving at this layer covers, by its target key: the
            # input key it needs, read at the row's own `Input_layer` -- or none,
            # for a blank or a wildcard, which match whatever sits there.
            rules: dict[str, list[tuple[str, int]]] = {}
            for _, row in leaving[leaving['TC_target_layer'].astype(str)
                                  .str.strip() == layer].iterrows():
                target, parent = str(row['TC_target_key']), str(row['Input_layer_key'])
                rules.setdefault(target, []).append(
                    ('' if not parent or '*' in parent else parent,
                     _key_depth(row, depth)))

            # The resources this layer defines: rows whose deepest filled layer
            # is this one. A deeper row is a sub-quantity of one of them and is
            # carried along by whatever moves its parent.
            stranded = set()
            for index in reach.get(flow, ()):
                path = paths[index]
                if not path[depth] or any(path[deeper] for deeper in
                                          range(depth + 1, len(LAYERS))):
                    continue
                if any(not parent or path[at] == parent
                       for parent, at in rules.get(path[depth], ())):
                    continue
                stranded.add((path[depth - 1] if depth else '', path[depth]))
            stranded = sorted(stranded)

            if not stranded:
                continue
            named = ', '.join(f'{parent}/{child}' if parent else child
                              for parent, child in stranded[:8])
            more = f' ... and {len(stranded) - 8} more' if len(stranded) > 8 else ''
            problems.append(Problem(
                'ERROR', '-',
                f'{len(stranded)} resource(s) reach {flow} and no coefficient '
                f'moves them on:\n'
                f'          {named}{more}\n'
                f'          Their mass stops there and disappears from every '
                f'total. {flow} is not\n'
                f'          terminal -- the processes table gives it an exit -- '
                f'so each of these\n'
                f'          needs a row in TCs. tools/make_skeleton.py writes them.'))
    return problems


# The unit table and the conversion itself live in src/units.py, so that the
# check here and the conversion done on load cannot disagree about what a
# unit means.
from src.units import AMBIGUOUS_UNITS, MASS_UNITS


def _check_units(inputs: pd.DataFrame) -> list[Problem]:
    """
    The unit of the inflow data.

    The model multiplies fractions and never reads the unit, which is precisely
    why an unreadable one is dangerous: every number downstream would be wrong
    by a clean factor of 1000 and nothing about the output would look unusual.

    The unit no longer has to *match* the project's -- the loader converts it.
    What this checks is that it can be converted at all: exactly one unit per
    file, recognised, and not one of the ambiguous names.
    """
    from src.params_schema import Params
    expected = Params().run.working_unit
    problems: list[Problem] = []

    if 'Unit' not in inputs.columns:
        return [Problem('ERROR', '3.3',
                        f"inputs.csv has no 'Unit' column, so there is nothing saying "
                        f"what its numbers are. Add one, reading {expected!r} "
                        f"on every row.")]

    declared = sorted({str(unit).strip() for unit in inputs['Unit'] if str(unit).strip()})

    if not declared:
        return [Problem('ERROR', '3.3',
                        f"inputs.csv, column 'Unit': every row is blank. Fill it in "
                        f"with {expected!r}.")]

    if len(declared) > 1:
        sizes = []
        for unit in declared:
            factor = MASS_UNITS.get(unit)
            sizes.append(f'{unit} ({factor:g} kg)' if factor else f'{unit} (unknown)')
        problems.append(Problem(
            'ERROR', '3.3',
            f"inputs.csv, column 'Unit': the file mixes {', '.join(sizes)}. The model "
            f"adds these numbers together without converting them, so one unit per "
            f"file is the only safe arrangement."))
        return problems

    unit = declared[0]

    if unit in AMBIGUOUS_UNITS:
        problems.append(Problem(
            'ERROR', '3.3',
            f"inputs.csv, column 'Unit': {unit!r} names more than one quantity "
            f"depending on where it is written. Use an unambiguous one -- "
            f"{expected!r} for this project, or kg, kt, Mt."))
    elif unit not in MASS_UNITS:
        problems.append(Problem(
            'ERROR', '3.3',
            f"inputs.csv, column 'Unit': {unit!r} is not a mass unit this project "
            f"recognises. Known: {', '.join(sorted(MASS_UNITS))}."))
    # A unit that differs from the working one is NOT a problem any more. The
    # loader converts it (src/units.py), so a file in kt and a project working
    # in kg are a normal combination rather than a mistake to report. What is
    # still refused is a unit that cannot be converted safely: unknown,
    # ambiguous, or more than one in the same file.

    return problems


def _check_coefficients_present(tcs: pd.DataFrame) -> list[Problem]:
    """
    Every transfer coefficient has to be a number.

    A skeleton written by tools/make_skeleton.py has the rows and no values, which
    is the point -- but it must be said plainly. Left to reach the arithmetic, a
    blank value is read as the empty string and surfaces as
    "unsupported operand type(s) for -: 'str' and 'int'" from somewhere deep in
    pandas, naming neither the file nor the row.
    """
    if 'value' not in tcs.columns:
        return [Problem('ERROR', '-', "TCs.csv has no 'value' column.")]

    blank = tcs['value'].astype(str).str.strip() == ''
    if not blank.any():
        return []

    total = int(blank.sum())
    first = tcs[blank].iloc[0]
    return [Problem(
        'ERROR', '-',
        f"TCs.csv: {total} of {len(tcs)} rows have no value. The first is row "
        f"{int(blank.idxmax()) + 2}: {first['Input_FlowID']} "
        f"{first['Input_layer_key']} -> {first['Output_FlowID']} "
        f"{first['TC_target_key']}.\n"
        f"    This is what a freshly generated skeleton looks like. Fill in "
        f"value, and value_min/value_max if the coefficient is uncertain.")]



from src.mass_balance import RESOURCE


def _numeric(tcs: pd.DataFrame):
    """value, value_min, value_max as floats, bounds falling back to the mode."""
    mode = pd.to_numeric(tcs['value'], errors='coerce')
    low = pd.to_numeric(tcs.get('value_min'), errors='coerce') if 'value_min' in tcs else mode
    high = pd.to_numeric(tcs.get('value_max'), errors='coerce') if 'value_max' in tcs else mode
    return low.fillna(mode), mode, high.fillna(mode)


def _is_residual(tcs: pd.DataFrame):
    from src.recovery_db import is_truthy_flag
    from src.sampling import RESIDUAL_COLUMN
    if RESIDUAL_COLUMN not in tcs.columns:
        return pd.Series(False, index=tcs.index)
    return tcs[RESIDUAL_COLUMN].map(is_truthy_flag).astype(bool)


def _check_keyed_layers(processes: pd.DataFrame,
                        composition: pd.DataFrame) -> list[Problem]:
    """
    Every layer a process is keyed at must actually hold resources.

    THIS IS THE `child_layer` GUARD. Declaring the wrong one does not fail
    anywhere else: the reader files 04_01's materials at Layer 4 under an
    invented placeholder, every element-keyed coefficient then matches nothing,
    and the run still balances and still plots. The mass is right and the
    answer is wrong.

    It cannot be checked from `source.csv` alone -- nothing there knows what the
    upstream files contain. It CAN be checked here: a process keyed at a layer
    the composition never fills can never fire, so either the process names the
    wrong layer or the case declares the wrong `child_layer`.
    """
    if processes is None or 'keyed_at' not in processes.columns:
        return []

    problems = []
    for layer in sorted({str(value).strip() for value in processes['keyed_at']
                         if str(value).strip()}):
        if layer not in LAYER_NAMES:
            continue                      # named elsewhere as an unknown layer
        column = LAYERS[LAYER_NAMES.index(layer)]
        if (composition[column] != '').any():
            continue
        filled = [name for name, col in zip(LAYER_NAMES, LAYERS)
                  if (composition[col] != '').any()]
        rows = int((processes['keyed_at'].astype(str).str.strip() == layer).sum())
        problems.append(Problem(
            'ERROR', '-',
            f"processes: {rows} process(es) are keyed at the {layer} layer, but "
            f"nothing in this case's composition sits there, so not one of their "
            f"coefficients can ever fire.\n"
            f"          The composition fills: {', '.join(filled) or 'nothing'}.\n"
            f"          Either those processes name the wrong layer, or the case "
            f"declares the wrong `child_layer` in its source table -- which does "
            f"not fail on its own, and leaves a run that balances while being wrong."))
    return problems


def _check_auto_bounds_on_non_residual(tcs: pd.DataFrame) -> list[Problem]:
    """
    Accept plain-English `'auto (1 - others)'` markers in `value_min`/`value_max`
    on `is_residual = 1` rows, and flag any non-residual row that accidentally
    contains an `'auto...'` string so it is never silently treated as fixed.
    """
    from src.sampling import AUTO_BOUND_LABEL
    if not {'value_min', 'value_max'}.issubset(tcs.columns):
        return []
    residual = _is_residual(tcs)
    problems: list[Problem] = []
    for idx, row in tcs.iterrows():
        if bool(residual.loc[idx]):
            continue
        for col in ('value_min', 'value_max'):
            text = str(row.get(col, '')).strip().lower()
            if text.startswith('auto'):
                problems.append(Problem(
                    'ERROR', '-',
                    f"TCs row {int(idx) + 2}: {col} is '{row.get(col)}' on "
                    f"{row.get('Input_FlowID')} -> {row.get('Output_FlowID')} "
                    f"({row.get('TC_target_key')}), but is_residual is not set to 1.\n"
                    f"          Either set is_residual = 1 (so it is derived as "
                    f"1 - sum(other outputs)) or enter numeric bounds instead of "
                    f"'{AUTO_BOUND_LABEL}'."))
    return problems


def _check_residual_headroom(tcs: pd.DataFrame) -> list[Problem]:
    """
    A residual row must not be able to go negative.

    A residual is `1 - the others`, so if the others can all be drawn high at
    once and sum past 1, the residual goes NEGATIVE -- negative mass, which
    balances perfectly and is nonsense. It happened: 17 of 278 resources in the
    first 04_01 table, surfacing only afterwards as a negative 2.5th percentile.

    ONLY FOR GROUPS THAT HAVE A RESIDUAL ROW. Where every row is measured the
    constraint is enforced by conditioning, which handles maxima summing past 1
    by weighting -- so the same arithmetic is perfectly fine there, and
    refusing it would wrongly reject a conditioned case.
    """
    if not {'value_min', 'value_max'}.issubset(tcs.columns):
        return []

    low, mode, high = _numeric(tcs)
    residual = _is_residual(tcs)
    problems = []
    for name, rows in tcs.groupby(RESOURCE, dropna=False).groups.items():
        rows = pd.Index(rows)
        if not residual[rows].any():
            continue
        others = rows[~residual[rows]]
        total = float(high[others].sum())
        if total <= 1.0 + 1e-9:
            continue
        worst = 1.0 - total
        problems.append(Problem(
            'ERROR', '-',
            f"TCs: the coefficients of {name[4]!r} out of {name[0]} can sum to "
            f"{total:.4g} at their maxima, but one of them is derived as the "
            f"residual.\n"
            f"          On a draw near those maxima the residual becomes "
            f"{worst:+.4g} -- negative mass, which still balances.\n"
            f"          Lower the maxima so they sum to at most 1, or measure "
            f"the residual row too so the group is conditioned instead."))
    return problems


_OPTIONAL_DIMS = ['Year', 'Scenario', 'Location', 'additionalSpecification']
_DUPLICATE_KEYS = (
    ('inputs.csv', ['Stock/Flow ID', 'Substance_main_parent']),
    ('composition.csv', ['Stock/ID', *LAYERS]),
    ('TCs', ['Input_FlowID', 'Input_layer', 'Input_layer_key',
             'Output_FlowID', 'TC_target_layer', 'TC_target_key']),
)


def _check_no_duplicates(inputs: pd.DataFrame, composition: pd.DataFrame,
                         tcs: pd.DataFrame) -> list[Problem]:
    """
    Refuse duplicate key rows rather than silently dropping or double-counting them.

    Upstream FutuRaM-Recovery-Model added `.drop_duplicates()` on selected tables
    on 2026-10-09. Silently dropping duplicates can hide conflicting numbers or
    accidental double-entries in a workbook, so we reject duplicate keys loudly
    at validation time instead.
    """
    problems: list[Problem] = []
    for (label, base_keys), frame in zip(_DUPLICATE_KEYS, (inputs, composition, tcs)):
        if frame.empty:
            continue
        dims = [col for col in _OPTIONAL_DIMS if col in frame.columns]
        keys = [col for col in dims + base_keys if col in frame.columns]
        if not keys:
            continue
        normalised = frame[keys].apply(lambda col: col.astype(str).str.strip())
        dup_mask = normalised.duplicated(keep=False)
        if not dup_mask.any():
            continue
        first_dups = normalised[normalised.duplicated(keep='first')].drop_duplicates()
        examples = [
            ' / '.join(val for val in row if val)
            for row in first_dups.head(5).itertuples(index=False, name=None)
        ]
        more = f' ... and {len(first_dups) - 5} more' if len(first_dups) > 5 else ''
        problems.append(Problem(
            'ERROR', '-',
            f"{label}: {int(dup_mask.sum())} row(s) share duplicate keys "
            f"({len(first_dups)} unique duplicate key(s)): "
            f"{', '.join(examples)}{more}.\n"
            f"          Remove the duplicate rows rather than letting the solve "
            f"double-count or silently drop one."))
    return problems


def check(folder: str, tables: dict | None = None,
          selection: dict | None = None) -> list[Problem]:
    """Every problem with a case's three tables. Empty means clean."""
    inputs, composition, tcs = _load(folder, tables, selection)

    # Catch duplicate key rows early so they never silently double-count mass
    # or trigger confusing downstream rest/sum-to-1 errors.
    duplicate_problems = _check_no_duplicates(inputs, composition, tcs)
    if duplicate_problems:
        return duplicate_problems

    # The engine derives a `rest` child for every parent whose known children
    # fall short (src/rest.py), so `rest` is a legitimate key in TCs.csv -- and
    # it has to be, because unspecified material is most of the mass. Checking
    # against the raw composition refused it as an unknown element, which is
    # the loader disagreeing with itself about what exists.
    # A share written as 25 rather than 0.25 is the classic mistake here, and it
    # has to be diagnosed BEFORE the rest is derived: 25 exceeds the whole, so
    # add_rest refuses first and reports "the parts sum to more than the whole",
    # which is true but says nothing about the actual error.
    out_of_range = pd.to_numeric(composition['Value'], errors='coerce')
    if ((out_of_range > 1) | (out_of_range < 0)).any():
        composition_with_rest = composition
    else:
        from src.rest import RestError, add_rest
        try:
            composition_with_rest, _ = add_rest(composition)
        except RestError as error:
            # Swallowing this hid a real bug once: a composition given per year
            # was grouped without the year, its shares summed to the number of
            # years, add_rest refused, and the only symptom was `rest` being
            # reported as an unknown element. Say what actually happened.
            raise InputDataError(f'The composition cannot be completed:\n\n  {error}')

    known = _known_keys(composition_with_rest)
    problems: list[Problem] = []

    # Before anything else: a table with no numbers in it cannot be checked for
    # anything else, and every later check would fail confusingly.
    blank = _check_coefficients_present(tcs)
    if blank:
        return blank

    # A WARNING HERE MEANS SOMETHING IS WRONG. Two of section 5's traps are
    # defects and are checked: a `child_layer` that balances while being wrong,
    # and a residual that can be driven negative.
    #
    # The third -- a range that restates what its group already implies -- is
    # NOT a defect and was removed from the run on 2026-09-03. Two real
    # measurements of one split look exactly like one counted twice, and
    # multiplying their densities is then correct. It is a question about
    # measurement, and it belongs in tools/tc_worklist.py, which asks it better:
    # it names the group, says which rows, and has columns for the answer.
    # Warning about a table that may be perfectly correct is how a reader learns
    # to ignore warnings.
    from src import case_tables
    processes = (case_tables.read(folder, 'processes')
                 if case_tables.exists(folder, 'processes') else None)
    problems += _check_keyed_layers(processes, composition_with_rest)
    problems += _check_nothing_strands(processes, composition_with_rest, tcs)
    problems += _check_auto_bounds_on_non_residual(tcs)
    problems += _check_residual_headroom(tcs)

    # ---- 2.7  every key in inputs.csv has to name something -----------------
    # Checked as a (flow, product) PAIR, because composition is defined per flow
    # via 'Stock/ID'. A product that exists in the file but not for this flow no
    # longer expands into components at all -- the mass stops at product depth
    # and quietly never reaches the layers the whole model is about.
    products = known['product']
    if 'Stock/ID' in composition.columns:
        defined = set(zip(composition['Stock/ID'], composition['Layer 1']))
        for flow, product in sorted(set(zip(inputs['Stock/Flow ID'],
                                            inputs['Substance_main_parent']))):
            if (flow, product) in defined:
                continue
            if product not in products:
                problems.append(Problem(
                    'ERROR', '2.7',
                    f"inputs.csv: {product!r} appears in no composition.csv row. "
                    f"Known products: {', '.join(sorted(products)) or 'none'}."))
            else:
                elsewhere = sorted({s for s, p in defined if p == product})
                problems.append(Problem(
                    'ERROR', '2.7',
                    f"inputs.csv: flow {flow!r} carries {product!r}, but composition.csv "
                    f"defines that product only for {', '.join(map(repr, elsewhere))}. "
                    f"Composition is per flow ('Stock/ID'), so this inflow would never "
                    f"be split into components."))
    else:
        for value in sorted(set(inputs['Substance_main_parent']) - products):
            problems.append(Problem(
                'ERROR', '2.7',
                f"inputs.csv, column 'Substance_main_parent': {value!r} appears in no "
                f"composition.csv row. Known products: {', '.join(sorted(products)) or 'none'}."))

    tc_flows = set(tcs['Input_FlowID'])
    for value in sorted(set(inputs['Stock/Flow ID']) - tc_flows):
        problems.append(Problem(
            'ERROR', '2.7',
            f"inputs.csv, column 'Stock/Flow ID': {value!r} appears in no TCs.csv "
            f"'Input_FlowID', so its mass would enter the system and go nowhere."))

    # ---- 2.6  a composition row must not have a hole in it -----------------
    depth = (composition[LAYERS] != '').sum(axis=1)
    filled_to = composition[LAYERS].apply(
        lambda row: max((i + 1 for i, value in enumerate(row) if value), default=0), axis=1)
    for index, row in composition[(depth != filled_to) | (depth < 2)].iterrows():
        written = ' / '.join(value or '-' for value in row[LAYERS])
        problems.append(Problem(
            'ERROR', '2.6',
            f'composition.csv row {index + 2}: {written}. A composition row has to '
            f'describe a resource inside its parent, so it needs at least Layer 1 and '
            f'Layer 2 filled and no gaps between them.'))

    # ---- TC keys and layer names have to name something --------------------
    #
    # An unmatched key is NOT automatically an error. One coefficient table is
    # meant to serve several runs of the same study -- 04_01's table carries all
    # five drivetrains, and a run covering BEV leaves four fifths of its
    # product-keyed rows matching nothing. Those rows are inert: they are never
    # looked up, and nothing they could affect exists.
    #
    # What IS an error is a table where NOTHING at a layer matches, because then
    # it is not this case's table at all -- a typo, or the wrong folder. So the
    # keys are collected first and judged together, which also turns 342 lines
    # of the same complaint into one line naming the four drivetrains.
    unmatched: dict[tuple[str, str], dict[str, list[int]]] = {}
    matched: dict[tuple[str, str], set[str]] = {}
    for column, layer_column in (('Input_layer_key', 'Input_layer'),
                                 ('TC_target_key', 'TC_target_layer')):
        for index, row in tcs.iterrows():
            key, layer = row[column], row[layer_column]
            if not key or '*' in str(key):        # blank means 'all', * is the wildcard
                continue
            if layer not in known:
                problems.append(Problem(
                    'ERROR', '-',
                    f"TCs.csv row {index + 2}, column '{layer_column}': {layer!r} is not "
                    f"a layer name. Expected one of {', '.join(LAYER_NAMES)}."))
                continue
            if key not in known[layer]:
                unmatched.setdefault((column, layer), {}).setdefault(key, []).append(index + 2)
            else:
                matched.setdefault((column, layer), set()).add(key)

    for (column, layer), keys in sorted(unmatched.items()):
        rows = sum(len(where) for where in keys.values())
        named = ', '.join(sorted(keys))
        if matched.get((column, layer)):
            problems.append(Problem(
                'WARNING', '-',
                f"TCs.csv, column '{column}': {len(keys)} {layer}(s) in "
                f"{rows} row(s) are not in this case's composition, so those rows "
                f"never fire: {named}.\n"
                f"          Expected when one coefficient table serves several runs. "
                f"If one of those is a typo, it is inert and silent -- check it."))
        else:
            problems.append(Problem(
                'ERROR', '-',
                f"TCs.csv, column '{column}': NO {layer} matches this case's "
                f"composition, so not one of these {rows} row(s) can ever fire.\n"
                f"          TCs.csv names: {named}\n"
                f"          composition has: "
                f"{', '.join(sorted(known[layer])) or 'none'}"))

    # ---- 3.3  units ---------------------------------------------------------
    problems += _check_units(inputs)

    # ---- 3.3  shares and transfer coefficients are fractions, not percents --
    # The classic unit mistake in a table like this is writing 50 where 0.5 was
    # meant. Nothing downstream can tell the difference: the model just
    # multiplies, so a percentage inflates the answer a hundredfold in silence.
    columns = [('composition.csv', composition, 'Value'), ('TCs.csv', tcs, 'value')]
    # The optional triangular columns are fractions too, and are the ones the
    # Monte Carlo will sample from, so a range reaching outside [0, 1] would
    # draw impossible transfer coefficients on some fraction of the draws.
    columns += [('TCs.csv', tcs, name) for name in ('value_min', 'value_max')
                if name in tcs.columns]

    # A TOLERANCE, BECAUSE THE COMPOSITION IS COMPUTED AND NOT TYPED. Upstream
    # normalises in floating point, so a share can land a hair above 1: measured
    # on the battery 2026-09-17, 29 of 473 rows exceeded 1, the largest by
    # 1.3e-4 and the smallest by 6.6e-7, and none was above 1.01. This check is
    # here to catch 50 written where 0.5 was meant -- a hundredfold error -- and
    # refusing 1.000134 finds no unit mistake while stopping the run dead.
    FRACTION_TOLERANCE = 1e-3

    for name, frame, column in columns:
        numeric = pd.to_numeric(frame[column], errors='coerce')
        outside = (numeric > 1 + FRACTION_TOLERANCE) | (numeric < -FRACTION_TOLERANCE)
        for index, value in numeric[outside].items():
            hint = ' -- looks like a percentage where a fraction was meant' \
                if 1 < value <= 100 else ''
            problems.append(Problem(
                'ERROR', '3.3',
                f"{name} row {index + 2}, column '{column}': {value:g}. A share has to "
                f"be a fraction between 0 and 1{hint}."))

    # A triangular needs min <= mode <= max, or the inverse-CDF sampling in
    # DESIGN_monte_carlo.md §4 has no distribution to invert.
    if {'value_min', 'value_max'}.issubset(tcs.columns):
        low = pd.to_numeric(tcs['value_min'], errors='coerce')
        mode = pd.to_numeric(tcs['value'], errors='coerce')
        high = pd.to_numeric(tcs['value_max'], errors='coerce')
        for index in tcs.index[(low > mode) | (mode > high)]:
            problems.append(Problem(
                'ERROR', '3.3',
                f"TCs.csv row {index + 2}: value_min {low[index]:g}, value "
                f"{mode[index]:g}, value_max {high[index]:g}. A triangular range needs "
                f"value_min <= value <= value_max."))

    # ---- 2.5  a same-layer TC carries a resource, it does not transform it --
    # Decided 2026-08-17: a transfer within one layer moves a resource to
    # another flow unchanged. A component does not become a different
    # component, so the two keys have to name the same resource.
    #
    # This is enforced here rather than handled in the engines because neither
    # engine can express a transformation: RecoveryModelLA reads only
    # Input_layer_key and ignores the target, the optimized engine used to read
    # only TC_target_key and ignored the input. They agreed solely because every
    # same-layer TC written so far is an identity. DEFECTS.md §2.5 records what
    # implementing the transformation reading would take, if it is ever wanted.
    same_layer = tcs[tcs['Input_layer'] == tcs['TC_target_layer']]
    for index, row in same_layer.iterrows():
        source_key, target_key = row['Input_layer_key'], row['TC_target_key']
        if source_key and target_key and source_key == target_key:
            continue
        problems.append(Problem(
            'ERROR', '2.5',
            f"TCs.csv row {index + 2}: {row['Input_FlowID']} -> {row['Output_FlowID']} "
            f"stays within the {row['Input_layer']} layer but reads "
            f"{source_key or '(blank)'!r} -> {target_key or '(blank)'!r}. A transfer "
            f"within one layer moves a resource unchanged, so both keys must name "
            f"the same resource. Write {target_key or source_key!r} on both sides, "
            f"or target a deeper layer if the resource really does become "
            f"something else."))

    # ---- tc_type vocabulary & UNEP (2013) Metal Wheel sanity checks --------
    from src.recovery_db import TC_TYPES, check_metal_wheel_tcs
    from src import source as source_module

    if 'tc_type' in tcs.columns:
        allowed = set(TC_TYPES)
        for index, raw_type in tcs['tc_type'].items():
            cleaned = str(raw_type or '').strip().lower()
            if cleaned and cleaned not in allowed:
                problems.append(Problem(
                    'ERROR', '-',
                    f"TCs.csv row {index + 2}: tc_type={raw_type!r} is not one of "
                    f"{', '.join(TC_TYPES)}."))

    local_db = None
    if source_module.exists(folder):
        try:
            local_db = source_module.read(folder).get('local_db') or None
        except Exception:
            local_db = None
    for finding in check_metal_wheel_tcs(tcs, processes=processes, local_db=local_db):
        problems.append(Problem('WARNING', 'MW', finding['message']))

    return problems


# What has already been said this run. A warning is about the TABLE, so saying
# it again tells the reader nothing -- and validate() runs once per engine, of
# which 03_run_monte_carlo.py builds four. The same block appeared four times in
# one run, which teaches people to scroll past warnings.
_ALREADY_SAID: set[tuple[str, str]] = set()


def report(folder: str, problems: list[Problem]) -> None:
    """Print the warnings, and raise on the errors."""
    warnings = [p for p in problems if p.severity == 'WARNING']
    errors = [p for p in problems if p.severity == 'ERROR']

    fresh = [p for p in warnings if (folder, p.message) not in _ALREADY_SAID]
    if fresh:
        _ALREADY_SAID.update((folder, p.message) for p in fresh)
        print(f'\n{len(fresh)} warning(s) about {folder}:')
        for problem in fresh:
            print(problem)
        print('  These are open method questions, not mistakes -- see '
              'documentation/DEFECTS.md. The run continues.')

    if errors:
        raise InputDataError(
            f'{len(errors)} problem(s) with the input tables in {folder}:\n\n'
            + '\n'.join(str(problem) for problem in errors)
            + '\n\nNothing was computed. Correct the input files and run again.')


def validate(folder: str, tables: dict | None = None) -> None:
    """Check a case, printing warnings and raising on errors."""
    report(folder, check(folder, tables))


def _version_blocks(folder: str, tables: dict | None, selection: dict):
    """
    The coefficient table(s) one version is solved with, as (year, block) pairs.

    Ramped, one block per year, when the case improves; the sheet itself when it
    does not. Raises whatever the ramp raises -- the caller says it plainly.
    """
    from src import case_tables
    from src.mass_balance import _years_of
    from src.sampling import numeric_bounds

    if case_tables.exists(folder, case_tables.IMPROVED):
        ramped = numeric_bounds(case_tables.coefficients(
            folder, _years_of(tables or {}, folder), selection=selection))
        if 'Year' in ramped.columns:
            return ramped, list(ramped.groupby('Year'))
        return ramped, [(None, ramped)]
    static = numeric_bounds(case_tables.active(folder, 'TCs', selection=selection))
    return static, [(None, static)]


def _closure(blocks) -> tuple[int, int, str]:
    """
    How many resources total above 1, how many below, and the first that is off.

    Per year when the table is ramped, because each year closes on its own.
    """
    from src.mass_balance import TOLERANCE, check_transfer_coefficients

    above = below = 0
    example = ''
    for year, block in blocks:
        numeric = block.assign(value=pd.to_numeric(block['value'], errors='coerce'))
        totals = check_transfer_coefficients(numeric)
        over = totals[totals['total'] > 1 + TOLERANCE]
        under = totals[totals['total'] < 1 - TOLERANCE]
        if len(over) + len(under) > above + below:
            first = (over if len(over) else under).iloc[0]
            example = (f"{first['Input_FlowID']} {first['Input_layer_key']} -> "
                       f"{first['TC_target_key']} totals {first['total']:.6g}"
                       f"{f' in {year}' if year else ''}")
        above, below = max(above, len(over)), max(below, len(under))
    return above, below, example


def _check_version(folder: str, tables: dict | None, selection: dict,
                   described: str, closed: bool) -> list[Problem]:
    """
    Does one version close, and are its ranges ordered, in every year it is solved?

    `closed` is whether the SELECTED version closes everywhere. A case written
    with explicit loss flows closes in every group and every version of it must;
    a case written without them (the reference fixtures) leaves mass unrecorded
    by design, and demanding more of an alternative than of the version in use
    would only teach people to ignore the message. A total ABOVE 1 creates mass
    and is refused in any case.
    """
    from src.mass_balance import check_uncertainty

    try:
        table, blocks = _version_blocks(folder, tables, selection)
    except Exception as error:               # said plainly, not raised here
        return [Problem('ERROR', '-', f'[{described}] {error}')]

    problems = []
    bad = check_uncertainty(table) if {'value_min', 'value_max'} <= set(table.columns) \
        else None
    if bad is not None and len(bad):
        first = bad.iloc[0]
        problems.append(Problem(
            'ERROR', '3.3',
            f"[{described}] {len(bad)} row(s) break min <= mode <= max <= 1; the "
            f"first is {first['Input_FlowID']} {first['Input_layer_key']} -> "
            f"{first['Output_FlowID']} {first['TC_target_key']}"
            f"{f', year {first['Year']}' if 'Year' in first.index else ''}."))

    above, below, example = _closure(blocks)
    if above:
        problems.append(Problem(
            'ERROR', '-',
            f"[{described}] {above} resource(s) total ABOVE 1, which creates "
            f"mass; the first is {example}."))
    elif below and closed:
        problems.append(Problem(
            'ERROR', '-',
            f"[{described}] {below} resource(s) do not total 1, so mass is "
            f"destroyed; the first is {example}. Every group of the selected "
            f"version closes, and this one has to as well."))
    return problems


def check_every_choice(folder: str, tables: dict | None = None) -> list[Problem]:
    """
    The checks on every version a case offers and the settings do NOT select.

    ⚠️ THE SELECTED VERSION IS NOT THE ONLY ONE THAT HAS TO BE RIGHT. The others
    are read only when somebody changes `run.variants`, and a closure fault in
    one of them would then surface as a refused run, or -- worse -- as a wrong
    answer, at the moment a person switches to it. Checking them here, with the
    others, means a version that does not close is found when it is written.

    One name at a time with the other choices left as they are
    (`case_tables.alternatives`): the questions asked -- does it close, does
    anything strand -- are about one version of one thing.
    """
    from src import case_tables

    given = ({key: value for key, value in tables.items() if key != 'tcs'}
             if tables is not None else None)
    alternatives = case_tables.alternatives(folder)
    if not alternatives:
        return []

    try:
        _, selected = _version_blocks(folder, given, case_tables.chosen(folder))
        closed = not any(_closure(selected)[:2])
    except Exception:
        closed = True            # the selected version's own error is reported elsewhere

    found: list[Problem] = []
    for described, selection in alternatives:
        for problem in check(folder, given, selection=selection):
            found.append(Problem(problem.severity, problem.defect,
                                 f'[{described}] {problem.message}'))
        found += _check_version(folder, given, selection, described, closed)
    return found


def validate_every_choice(folder: str, tables: dict | None = None) -> None:
    """Check the versions that are not selected; say what was done; raise on errors."""
    from src import case_tables

    alternatives = case_tables.alternatives(folder)
    if not alternatives:
        return
    chosen = case_tables.chosen(folder)
    print('\nVERSIONS -- every choice the case offers, not only the one selected')
    print('  selected : ' + ', '.join(f'{name}={choice}'
                                      for name, choice in chosen.items()))
    problems = check_every_choice(folder, tables)
    errors = [p for p in problems if p.severity == 'ERROR']
    for described, _ in alternatives:
        mine = [p for p in errors if p.message.startswith(f'[{described}]')]
        print(f'  {described:<28} {"OK" if not mine else f"{len(mine)} PROBLEM(S)"}')
    report(folder, problems)
