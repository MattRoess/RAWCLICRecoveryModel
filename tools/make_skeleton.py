"""
tools/make_skeleton.py
======================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Build or update a standardized `TCs` (and optionally `TCs_improved`) skeleton
from a case's `processes` and composition, and optionally pre-fill it from the
common recovery database (`data/database/` + optional `--local-db=...`).

    ./.venv/bin/python tools/make_skeleton.py data/<case>
    ./.venv/bin/python tools/make_skeleton.py --fill-from-db data/<case>
    ./.venv/bin/python tools/make_skeleton.py --improved --reachable --fill-from-db data/<case>

Key capabilities:
  * **Uniform layout:** writes `STANDARD_TC_COLUMNS` (`value, value_min, value_max`)
    and metals-first row ordering driven purely by `data/database/`.
  * **Flexible & same-layer `input_layer`:** if the `processes` table includes an
    optional `input_layer` column, any layer at or above `keyed_at` is allowed
    (including same-layer `material -> material` refining or parent-skipping
    `product -> material`), matching `src/process_join.py` and `src/validate_inputs.py`.
  * **Reachability filtering (`--reachable`):** on branching networks with upstream
    routing already filled in, generates downstream rows only for resources that
    actually reach each process's `Input_FlowID`.
  * **Non-destructive merge:** preserves every filled value, reports rows left
    inert by a level change (`left_by_a_level_change`), and deletes nothing filled.
  * **Common DB integration (`--fill-from-db`):** automatically populates blank
    rows from `data/database/` (+ optional `--local-db=...` or `source.local_db`).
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

from pathlib import Path
import tempfile

import pandas as pd

from src.recovery_db import (
    DEFAULT_DB_DIR,
    STANDARD_TC_COLUMNS,
    TC_TYPES,
    canonical_stream_name,
    fill_case_from_db,
    infer_carrier_system,
    infer_tc_type,
    lookup_metal_wheel,
    material_priority,
    read_material_rules,
    read_metal_wheel,
)
from src.rest import KEYED_AT, REST, add_rest
from src.upstream import load as refresh

# Uniform column order shared across every case workbook and the common database.
COLUMNS = list(STANDARD_TC_COLUMNS)

LAYER_COLUMN = {'product': 'Layer 1', 'component': 'Layer 2',
                'material': 'Layer 3', 'element': 'Layer 4'}

# Default input layer for each target layer: the layer directly above it.
# Derived from the nesting so its keys always agree with `src.rest.KEYED_AT`.
_NESTING = list(LAYER_COLUMN)
INPUT_LAYER_FOR = {child: _NESTING[depth - 1]
                   for depth, child in enumerate(_NESTING) if depth}


def inputs_allowed(keyed_at: str) -> list[str]:
    """
    Every layer a coefficient targeting `keyed_at` may read its `Input_layer`
    from: every layer above it, plus `keyed_at` itself (same-layer refining,
    e.g., `material -> material` metal refining).
    """
    if keyed_at not in _NESTING:
        return []
    return _NESTING[:_NESTING.index(keyed_at) + 1]


def input_layer_for(keyed_at: str, requested: str = '') -> str:
    """Resolve the `Input_layer` for a process row, validating against `inputs_allowed`."""
    req = str(requested or '').strip()
    if not req:
        return 'product' if keyed_at == 'product' else INPUT_LAYER_FOR[keyed_at]
    allowed = inputs_allowed(keyed_at)
    if req not in allowed:
        raise ValueError(
            f"processes: input_layer={req!r} is not allowed for keyed_at={keyed_at!r}. "
            f"Allowed: {', '.join(allowed)}.")
    return req


# Generic starter network (zero product-specific names).
DEFAULT_PROCESSES = """\
Input_FlowID,Output_FlowID,process,technology,keyed_at,role
F_in,F_separated,separation,manual,component,intermediate
F_in,F_residual,separation,manual,component,intermediate
F_separated,F_recovered_primary,refining,primary,material,recovered
F_separated,F_loss_primary,refining,primary,material,loss
F_residual,F_recovered_secondary,mechanical_sorting,mechanical,material,recovered
F_residual,F_loss_secondary,mechanical_sorting,mechanical,material,loss
"""


def loss_destinations_of(processes: pd.DataFrame) -> dict[str, int]:
    """
    How many loss destinations each input flow has.

    A `rest` row is filled in automatically only where there is exactly one loss
    destination; with none or several it is left blank for explicit splitting.
    """
    counts: dict[str, int] = {}
    for _, step in processes.iterrows():
        flow = step['Input_FlowID']
        to_loss = str(step.get('role', '')).strip() == 'loss'
        counts[flow] = counts.get(flow, 0) + int(to_loss)
    return counts


def resources_at(
    composition: pd.DataFrame,
    keyed_at: str,
    input_layer: str = '',
    *,
    allowed_indices: set[int] | None = None,
    local_db: str | Path | None = None,
) -> list[tuple[str, str]]:
    """
    Every `(input_key, target_key)` pair a process keyed at `keyed_at` (with
    optional flexible `input_layer`) must cover, ordered metals-first via the
    common database (`data/database/` + optional `local_db`).
    """
    in_layer = input_layer_for(keyed_at, input_layer)
    target_col = LAYER_COLUMN[keyed_at]
    input_col = LAYER_COLUMN[in_layer]

    frame = composition if allowed_indices is None else composition.iloc[sorted(allowed_indices)]
    rows = frame[(frame[target_col] != '') & (frame[input_col] != '')]

    # Rows deeper than the target layer describe sub-quantities carried along by
    # their parent and must not duplicate the pair.
    deeper = [column for layer, column in LAYER_COLUMN.items()
              if _NESTING.index(layer) > _NESTING.index(keyed_at)]
    for column in deeper:
        rows = rows[rows[column] == '']

    pairs = {(str(row[input_col]), str(row[target_col])) for _, row in rows.iterrows()}

    def _sort_key(pair: tuple[str, str]):
        parent_key, target_key = pair
        rank, group, _ = material_priority(target_key, keyed_at, local_db=local_db)
        return (rank, group, target_key.lower(), parent_key.lower())

    return sorted(pairs, key=_sort_key)


def _reachable_indices_by_flow(
    processes: pd.DataFrame,
    composition: pd.DataFrame,
    existing_tcs: pd.DataFrame | None,
) -> dict[str, set[int]]:
    """
    Compute which composition row indices reach each flow based on filled rows in
    `existing_tcs`, reusing `src.validate_inputs._what_reaches`.
    """
    if existing_tcs is None or existing_tcs.empty:
        return {}
    from src.validate_inputs import LAYERS, _what_reaches

    inputs = {str(f).strip() for f in processes['Input_FlowID']}
    outputs = ({str(f).strip() for f in processes['Output_FlowID']}
               if 'Output_FlowID' in processes.columns else set())
    entered = (inputs - outputs) or inputs

    paths = [tuple(str(row[col]) for col in LAYERS) for _, row in composition.iterrows()]
    return _what_reaches(paths, existing_tcs, entered)


def build(
    case: str,
    composition: pd.DataFrame | None = None,
    *,
    reachable_from: pd.DataFrame | None = None,
    local_db: str | Path | None = None,
    with_tc_type: bool = False,
    use_metal_wheel: bool = False,
) -> pd.DataFrame:
    """
    Expand the process list against the resources in the composition.

    When `with_tc_type=True` (or `use_metal_wheel=True`), appends the `tc_type`
    column (`recovery`, `retention`, `routing`, `loss`) pre-classified via the
    common database & UNEP (2013) Metal Wheel. When `use_metal_wheel=True`,
    Ring-4 incompatible elements in metallurgical carrier processes with a
    single loss outlet are also pre-filled with `0.0` (recovered) and `1.0`
    (loss), explicitly attributed to the Metal Wheel.
    """
    input_dir = os.path.join(case, 'input_data')
    from src import case_tables

    if not case_tables.exists(case, 'processes'):
        os.makedirs(input_dir, exist_ok=True)
        processes_path = os.path.join(input_dir, 'processes.csv')
        with open(processes_path, 'w') as handle:
            handle.write(DEFAULT_PROCESSES)
        print(f'{processes_path}: written as a starting point. EDIT IT -- it is a')
        print('  placeholder network, not a description of your system.')

    processes = case_tables.read(case, 'processes')
    loss_destinations = loss_destinations_of(processes)

    for flow, count in sorted(loss_destinations.items()):
        if count != 1:
            print(f'  NOTE: {flow} has {count} loss destinations, so its `rest` rows '
                  f'are left blank for you to split.')

    if composition is None:
        from src.params_schema import current
        params = current()
        tables = refresh(params, case, quiet=True)
        if tables is None:
            composition = pd.read_csv(os.path.join(input_dir, 'composition.csv'),
                                      keep_default_na=False, na_values=[])
        else:
            composition = tables['composition']

    composition, _ = add_rest(composition)
    reach = _reachable_indices_by_flow(processes, composition, reachable_from)
    include_tc_type = bool(with_tc_type or use_metal_wheel)
    rules = read_material_rules(local_db=local_db) if include_tc_type else None
    wheel = read_metal_wheel(local_db=local_db) if include_tc_type else None

    rows = []
    for _, step in processes.iterrows():
        keyed_at = str(step['keyed_at']).strip()
        if keyed_at not in KEYED_AT:
            raise ValueError(
                f"processes: keyed_at={keyed_at!r} for "
                f"{step['Input_FlowID']} -> {step['Output_FlowID']}. "
                f"Must be one of {', '.join(KEYED_AT)}.")

        in_layer = input_layer_for(keyed_at, step.get('input_layer', ''))
        role = str(step.get('role', '')).strip()
        to_loss = role == 'loss'
        in_flow = str(step['Input_FlowID']).strip()
        out_flow = str(step['Output_FlowID']).strip()
        proc_name = str(step.get('process', '')).strip()
        tech_name = str(step.get('technology', '')).strip()
        explicit_cs = str(step.get('carrier_system', '')).strip()
        allowed = reach.get(in_flow) if reach else None

        csys = (infer_carrier_system(
            proc_name, tech_name, keyed_at=keyed_at,
            explicit_carrier=explicit_cs, rules=rules, metal_wheel=wheel,
        ) if include_tc_type else '')

        for parent_key, target_key in resources_at(
            composition, keyed_at, in_layer,
            allowed_indices=allowed, local_db=local_db,
        ):
            fills_in = target_key == REST and loss_destinations[in_flow] == 1
            value: float | str = (1.0 if to_loss else 0.0) if fills_in else ''
            src_note = 'decision: unspecified material is not recovered' if fills_in else ''

            if use_metal_wheel and value == '' and csys and role in ('recovered', 'loss'):
                mw = lookup_metal_wheel(csys, target_key, keyed_at, metal_wheel=wheel, rules=rules)
                if mw is not None and str(mw.get('wheel_ring', '')).strip() == '4_lost_slag_gas':
                    if role == 'recovered' or loss_destinations[in_flow] == 1:
                        value = 1.0 if to_loss else 0.0
                        src_note = (
                            f"[Metal Wheel: {csys}] {mw.get('source', 'UNEP 2013')}: "
                            f"Ring 4 ({mw.get('fate_phase', 'slag_oxidised')})"
                        )

            rec = {
                'Input_FlowID': in_flow,
                'Input_layer': in_layer,
                'Input_layer_key': parent_key,
                'Output_FlowID': out_flow,
                'TC_target_layer': keyed_at,
                'TC_target_key': target_key,
                'value': value,
                'value_min': value,
                'value_max': value,
                'process': proc_name,
                'technology': tech_name,
                'source': src_note,
            }
            if include_tc_type:
                rec['tc_type'] = infer_tc_type(
                    role, target_key, keyed_at, canonical_stream_name(out_flow, role),
                    process=proc_name, technology=tech_name, carrier_system=csys,
                    keyed_at=keyed_at, metal_wheel=wheel, rules=rules,
                )
            rows.append(rec)

    cols = list(COLUMNS) + (['tc_type'] if include_tc_type else [])
    return pd.DataFrame(rows, columns=cols)


KEY = ['Input_FlowID', 'Input_layer', 'Input_layer_key',
       'Output_FlowID', 'TC_target_layer', 'TC_target_key']


def left_by_a_level_change(existing: pd.DataFrame, skeleton: pd.DataFrame) -> list[str]:
    """
    Identify `(Input_FlowID -> Output_FlowID)` edges whose filled rows in
    `existing` sit at a different `(Input_layer, TC_target_layer)` than the new
    `skeleton` (so a level change in `processes` is flagged loudly).
    """
    if existing.empty or skeleton.empty or 'value' not in existing.columns:
        return []
    filled = existing[existing['value'].astype(str).str.strip() != '']
    if filled.empty:
        return []

    def _edge_layers(df: pd.DataFrame) -> dict[tuple[str, str], set[tuple[str, str]]]:
        out: dict[tuple[str, str], set[tuple[str, str]]] = {}
        for _, row in df.iterrows():
            edge = (str(row['Input_FlowID']).strip(), str(row['Output_FlowID']).strip())
            pair = (str(row['Input_layer']).strip(), str(row['TC_target_layer']).strip())
            out.setdefault(edge, set()).add(pair)
        return out

    old_edges = _edge_layers(filled)
    new_edges = _edge_layers(skeleton)
    changed: list[str] = []
    for edge in sorted(set(old_edges) & set(new_edges)):
        stale = old_edges[edge] - new_edges[edge]
        if stale:
            old_desc = ', '.join(f'{a}->{b}' for a, b in sorted(stale))
            new_desc = ', '.join(f'{a}->{b}' for a, b in sorted(new_edges[edge]))
            changed.append(f'{edge[0]} -> {edge[1]}: old [{old_desc}] vs new [{new_desc}]')
    return changed


def merge(existing: pd.DataFrame, skeleton: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """
    Keep what is filled in, add what is new, and delete nothing filled.
    """
    filled = existing[existing['value'].astype(str).str.strip() != ''] \
        if 'value' in existing.columns else existing.iloc[0:0]
    known = filled.set_index(KEY) if len(filled) else None

    merged, kept, added, covered = [], 0, 0, set()
    for _, row in skeleton.iterrows():
        key = tuple(row[column] for column in KEY)
        if known is not None and key in known.index:
            hit = known.loc[key]
            if isinstance(hit, pd.DataFrame):
                hit = hit.iloc[0]
            merged.append(hit.to_dict() | dict(zip(KEY, key)))
            covered.add(key)
            kept += 1
        else:
            merged.append(row.to_dict())
            added += int(str(row['value']).strip() == '')

    inert = [row.to_dict() for _, row in filled.iterrows()
             if tuple(row[column] for column in KEY) not in covered]
    merged.extend(inert)

    extra = [column for column in existing.columns if column not in skeleton.columns]
    level_changes = left_by_a_level_change(existing, skeleton)
    return (pd.DataFrame(merged, columns=list(skeleton.columns) + extra),
            {'kept': kept, 'added': added, 'inert': len(inert),
             'level_changes': level_changes})


def write_atomically(frame: pd.DataFrame, path: str) -> None:
    """Write CSV atomically via temp file + fsync + replace."""
    directory = os.path.dirname(path) or '.'
    handle = tempfile.NamedTemporaryFile(
        'w', dir=directory, prefix='.TCs-', suffix='.tmp',
        delete=False, newline='')
    try:
        with handle:
            frame.to_csv(handle, index=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


WIDTHS = {'Input_FlowID': 20, 'Output_FlowID': 22, 'Input_layer': 13,
          'Input_layer_key': 20, 'TC_target_layer': 16, 'TC_target_key': 18,
          'value_min': 18, 'value': 10, 'value_max': 18, 'is_residual': 11,
          'tc_type': 12,
          'process': 16, 'technology': 16, 'source': 60}


def processes_of(case: str) -> pd.DataFrame:
    from src import case_tables
    return case_tables.read(case, 'processes')


def dropdowns_for(case: str, skeleton: pd.DataFrame,
                  processes: pd.DataFrame) -> dict[str, list[str]]:
    """Dropdown lists for `case_tables.write_sheet()`."""
    def unique(series) -> list[str]:
        return sorted({str(value).strip() for value in series if str(value).strip()})

    flows = unique(pd.concat([processes['Input_FlowID'], processes['Output_FlowID']]))
    out = {
        'Input_FlowID': flows,
        'Output_FlowID': flows,
        'Input_layer': list(_NESTING),
        'TC_target_layer': list(INPUT_LAYER_FOR),
        'Input_layer_key': unique(skeleton['Input_layer_key']),
        'TC_target_key': unique(skeleton['TC_target_key']),
    }
    if 'is_residual' in skeleton.columns:
        out['is_residual'] = ['', '1', '0']
    if 'tc_type' in skeleton.columns:
        out['tc_type'] = list(TC_TYPES)
    return out


def _sync_table(case: str, sheet: str, skeleton: pd.DataFrame) -> tuple[str, pd.DataFrame, dict]:
    from src import case_tables

    where = case_tables.where(case, sheet)
    path = where[1] if where else (
        case_tables.workbook_path(case)
        if os.path.exists(case_tables.workbook_path(case))
        else case_tables.csv_path(case, sheet)
    )
    change = {
        'kept': 0,
        'added': int((skeleton['value'].astype(str).str.strip() == '').sum()),
        'inert': 0,
        'level_changes': [],
    }
    out_df = skeleton
    if where is not None:
        existing = case_tables.read(case, sheet, dtype=str)
        if case_tables.VARIANT in existing.columns:
            raise ValueError(
                f"{path} ({sheet}) has a '{case_tables.VARIANT}' column holding "
                f"multiple versions; edit variant rows explicitly rather than "
                f"merging with make_skeleton.py.")
        out_df, change = merge(existing, skeleton)

    if path.endswith('.xlsx'):
        case_tables.write_sheet(case, sheet, out_df,
                                dropdowns=dropdowns_for(case, out_df, processes_of(case)),
                                widths=WIDTHS)
    else:
        write_atomically(out_df, path)
    return path, out_df, change


def main(argv: list[str] | str | None = None) -> int:
    from src import case_tables

    if isinstance(argv, str):
        args = [argv]
    else:
        args = list(sys.argv[1:] if argv is None else argv)

    fill_db = '--fill-from-db' in args
    with_improved = '--improved' in args
    use_reachable = '--reachable' in args
    with_tc_type = '--with-tc-type' in args
    use_metal_wheel_tcs = '--metal-wheel-tcs' in args
    use_metal_wheel = ('--metal-wheel' in args) or use_metal_wheel_tcs
    db_dir = DEFAULT_DB_DIR
    local_db: Path | None = None
    variant = ''
    positional: list[str] = []

    for arg in args:
        if arg.startswith('--db='):
            db_dir = Path(arg.split('=', 1)[1])
        elif arg.startswith('--local-db='):
            local_db = Path(arg.split('=', 1)[1])
        elif arg.startswith('--variant='):
            variant = arg.split('=', 1)[1]
        elif not arg.startswith('--'):
            positional.append(arg)

    case = positional[0] if positional else _default_case()
    if not os.path.isdir(case):
        print(f"There is no case folder called '{case}'.\n\n"
              f"Cases available:", file=sys.stderr)
        for folder in sorted(
                os.path.join('data', name)
                for name in os.listdir('data')
                if os.path.isdir(os.path.join('data', name, 'input_data'))):
            print(f'  {folder}', file=sys.stderr)
        print("\nUsage: ./.venv/bin/python tools/make_skeleton.py "
              "[--improved] [--reachable] [--fill-from-db] [--local-db=...] <case folder>",
              file=sys.stderr)
        return 1

    existing_tcs = (case_tables.read(case, 'TCs', dtype=str)
                    if use_reachable and case_tables.exists(case, 'TCs') else None)
    skeleton = build(
        case, reachable_from=existing_tcs, local_db=local_db,
        with_tc_type=with_tc_type, use_metal_wheel=use_metal_wheel,
    )

    sheets = ['TCs']
    if with_improved or case_tables.exists(case, case_tables.IMPROVED):
        sheets.append(case_tables.IMPROVED)

    for sheet in sheets:
        try:
            path, result, change = _sync_table(case, sheet, skeleton)
        except ValueError as err:
            print(err, file=sys.stderr)
            return 1

        blank = result['value'].astype(str).str.strip() == ''
        print(f'\n{path} [{sheet}]: {len(result)} rows')
        if change['kept']:
            print(f'  {change["kept"]:4d} kept -- already filled in, untouched')
        if change['inert']:
            print(f'  {change["inert"]:4d} kept but inert -- filled in, resource not in active skeleton')
        for note in change.get('level_changes', ()):
            print(f'  LEVEL CHANGE: {note}')
        print(f'  {int(blank.sum()):4d} still to fill in')
        for keyed_at, group in result[blank].groupby('TC_target_layer', sort=False):
            print(f'       {len(group):4d} keyed at {keyed_at}')

    if fill_db and os.path.exists(case_tables.workbook_path(case)):
        rep = fill_case_from_db(
            case, db_dir=db_dir, local_db=local_db, variant=variant,
            fill_metal_wheel_zeros=use_metal_wheel,
            fill_metal_wheel_tcs=use_metal_wheel_tcs,
        )
        print(f'\nAuto-filled from common database ({db_dir}):')
        for sheet, counts in rep.period_counts.items():
            mw_cnt = counts.get('filled_metal_wheel', 0)
            filled = counts['filled_L1'] + counts['filled_L2'] + counts['filled_L3'] + mw_cnt
            mw_note = f', MW={mw_cnt}' if mw_cnt else ''
            print(f'  {sheet:<14} filled={filled} '
                  f'(L1={counts["filled_L1"]}, L2={counts["filled_L2"]}, L3={counts["filled_L3"]}{mw_note}), '
                  f'kept={counts["kept"]}, ambiguous={counts["ambiguous"]}, missing={counts["missing"]}')
        if rep.unbalanced_groups:
            print(f'  WARNING -- unbalanced groups ({len(rep.unbalanced_groups)})')

    return 0


def _default_case() -> str:
    """First case configured in `src/params_schema.py`."""
    from src.params_schema import current
    from src.upstream import cases_to_run
    return cases_to_run(current())[0]


if __name__ == '__main__':
    raise SystemExit(main())
