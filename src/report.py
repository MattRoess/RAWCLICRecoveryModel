"""
src/report.py
=============

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

Everything the run produced, in one Excel workbook.

WHY A WORKBOOK AND NOT A CSV
----------------------------
A Monte Carlo result is not one table. It is a distribution per row, a set of
totals per element and per year, a mass balance that either closes or does not,
and a coefficient table whose provenance decides how much any of it is worth.
Those are separate sheets, and putting them in one file means the numbers and
the thing that produced them cannot drift apart.

THE SHEETS
----------
    Overview       what produced this run -- case, years, draws, seed, unit
    Recovered      the headline: mass recovered per resource per year (metals
                   first), separating separately recovered vs retained in alloy,
                   with the 95% interval and how far deterministic sits from mean
    Material fate  complete terminal fate per resource (separately recovered,
                   retained in alloy, total circular, handed off, lost)
    Metal Wheel    metallurgical carrier-system partitioning across UNEP (2013)
                   Metal Wheel rings (Rings 1–4), tramp-element alerts, and
                   comparison against literature typical ranges
    Contributions  which terminal flows contributed to each recovered total,
                   tagged by tc_type (recovery vs retention)
    By flow        where the mass ended up, per flow and year
    Mass balance   what entered against what left, per year
    Distribution   every result row: mean, mode, sd, reported percentiles,
                   MCSE, convergence, and a 23-point percentile grid
    Coefficients   the TC table as used, including the `source` and `tc_type`
    Composition    what upstream handed over, for the years in this run

The `source` column is carried into Coefficients on purpose. A recovery number
computed from placeholders and one computed from measurements look identical in
a spreadsheet, and only one of them should be reported.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

LAYERS = ['Layer 1', 'Layer 2', 'Layer 3', 'Layer 4']

# Column widths that make the sheets readable without hand-fitting every time.
WIDTHS = {'Year': 8, 'Stock/Flow ID': 24, 'Layer 1': 10, 'Layer 2': 12,
          'Layer 3': 16, 'Layer 4': 10, 'element': 10, 'flow': 24,
          'source': 70, 'setting': 30, 'value': 46,
          'carrier system': 18, 'process': 28, 'input flow': 20,
          'output flow': 20, 'display name': 28, 'metal wheel element': 18,
          'wheel ring': 24, 'fate phase': 24, 'mw typical %': 20,
          'mw status': 20, 'basis': 32, 'source alloys': 34,
          'side stream': 38, 'loss sink': 38}


def terminal_flows(tcs: pd.DataFrame) -> set[str]:
    return set(tcs['Output_FlowID']) - set(tcs['Input_FlowID'])


def start_flows(tcs: pd.DataFrame) -> set[str]:
    return set(tcs['Input_FlowID']) - set(tcs['Output_FlowID'])


def _shallowest(frame: pd.DataFrame, column: str = 'mean') -> float:
    """
    Total a flow's rows without double counting.

    Rows are nested: an element row is part of its material row, so summing
    every depth counts the same mass up to four times. Each flow is totalled at
    its own shallowest depth, which is that flow's own aggregate.
    """
    if frame.empty:
        return 0.0
    depth = (frame[LAYERS] != '').sum(axis=1)
    return float(frame[depth == depth.min()][column].sum())


def _case_local_db(case: str):
    """Optional `local_db` overlay path declared in the case's `source` sheet."""
    if not case:
        return None
    from src import source as source_module
    if not source_module.exists(case):
        return None
    try:
        return source_module.read(case).get('local_db') or None
    except Exception:
        return None


def _leaf_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """
    Keep only leaf rows within each `(Year, Stock/Flow ID)` so nested parent
    and child rows are never double-counted when totalling fates across layers.
    """
    if frame.empty:
        return frame
    layers = [c for c in LAYERS if c in frame.columns]
    if not layers:
        return frame

    group_cols = ['Stock/Flow ID']
    if 'Year' in frame.columns:
        group_cols = ['Year', 'Stock/Flow ID']

    keep_indices = []
    for _, grp in frame.groupby(group_cols, dropna=False, sort=False):
        paths = [
            tuple(str(v).strip() for v in vals if str(v).strip())
            for vals in grp[layers].itertuples(index=False, name=None)
        ]
        parent_prefixes: set[tuple[str, ...]] = set()
        for path in paths:
            for k in range(1, len(path)):
                parent_prefixes.add(path[:k])
        for idx, path in zip(grp.index, paths):
            if path and path not in parent_prefixes:
                keep_indices.append(idx)
    return frame.loc[keep_indices]


def _resolve_tc_type_map(
    tcs: pd.DataFrame,
    case: str,
    local_db=None,
) -> tuple[dict[tuple[str, str], str], dict[str, dict], object, object]:
    """
    Build a `(Output_FlowID, target_key) -> tc_type` lookup combining explicit
    `tc_type` cells in `tcs`, `processes` metadata, and the UNEP (2013) Metal
    Wheel (`metal_wheel.csv`).
    """
    from src import case_tables
    from src.recovery_db import (
        canonical_stream_name,
        infer_tc_type,
        read_material_rules,
        read_metal_wheel,
    )

    rules = read_material_rules(local_db=local_db)
    wheel = read_metal_wheel(local_db=local_db)

    flow_meta: dict[str, dict] = {}
    if case and case_tables.exists(case, 'processes'):
        try:
            procs = case_tables.read(case, 'processes')
            for _, prow in procs.iterrows():
                out_f = str(prow.get('Output_FlowID', '')).strip()
                if out_f:
                    flow_meta[out_f] = {
                        'process': str(prow.get('process', '')).strip(),
                        'technology': str(prow.get('technology', '')).strip(),
                        'role': str(prow.get('role', '')).strip(),
                        'keyed_at': str(prow.get('keyed_at', '')).strip(),
                        'carrier_system': str(prow.get('carrier_system', '')).strip(),
                    }
        except Exception:
            flow_meta = {}

    tc_types: dict[tuple[str, str], str] = {}
    if tcs is not None and not tcs.empty:
        for _, row in tcs.iterrows():
            out_f = str(row.get('Output_FlowID', '')).strip()
            tgt_key = str(row.get('TC_target_key', '')).strip()
            tgt_layer = str(row.get('TC_target_layer', '')).strip()
            if not out_f or not tgt_key:
                continue
            meta = flow_meta.get(out_f, {})
            role = meta.get('role', '')
            proc = str(row.get('process', '')).strip() or meta.get('process', '')
            tech = str(row.get('technology', '')).strip() or meta.get('technology', '')
            explicit = str(row.get('tc_type', '')).strip() if 'tc_type' in tcs.columns else ''
            inferred = infer_tc_type(
                role or 'recovered', tgt_key, tgt_layer,
                canonical_stream_name(out_f, role),
                explicit_tc_type=explicit,
                process=proc, technology=tech,
                carrier_system=meta.get('carrier_system', ''),
                keyed_at=meta.get('keyed_at', '') or tgt_layer,
                metal_wheel=wheel, rules=rules,
            )
            # If multiple rows feed the same (out_f, tgt_key), prefer explicit or retention.
            key = (out_f, tgt_key)
            if key not in tc_types or explicit or inferred == 'retention':
                tc_types[key] = inferred
    return tc_types, flow_meta, wheel, rules


def _tc_type_for_row(
    out_flow: str,
    resource: str,
    tc_type_map: dict[tuple[str, str], str],
    flow_meta: dict[str, dict],
    wheel,
    rules,
) -> str:
    """Resolve `'recovery'` vs `'retention'` for one `(flow, resource)` pair."""
    hit = tc_type_map.get((out_flow, resource))
    if hit in ('recovery', 'retention'):
        return hit
    from src.recovery_db import canonical_stream_name, infer_tc_type
    meta = flow_meta.get(out_flow, {})
    return infer_tc_type(
        meta.get('role', 'recovered') or 'recovered',
        resource, '', canonical_stream_name(out_flow, meta.get('role', 'recovered')),
        process=meta.get('process', ''),
        technology=meta.get('technology', ''),
        carrier_system=meta.get('carrier_system', ''),
        keyed_at=meta.get('keyed_at', ''),
        metal_wheel=wheel, rules=rules,
    )


def overview(params, run, case: str = '') -> pd.DataFrame:
    """What produced this run. First sheet, so a stray file can be identified."""
    from src import source as source_module

    active_case = case or getattr(run, 'case', '') or params.run.data_folder
    described = {}
    if active_case and source_module.exists(active_case):
        try:
            described = source_module.read(active_case, params)
        except Exception:
            described = {}

    input_mode = described.get('input_mode') or (
        'upstream' if getattr(run, 'upstream', None) is not None else 'local'
    )
    prod_source = (run.summary_frame if getattr(run, 'summary_frame', None) is not None
                   else getattr(run, 'keys', None))
    products = sorted({
        str(p).strip() for p in prod_source.get('Layer 1', pd.Series(dtype=str)).unique()
        if str(p).strip()
    }) if prod_source is not None else list(described.get('products', ()))
    groups = described.get('groups') or ()
    description = described.get('description') or (
        f"Collected inflows for {', '.join(products)}" if products else 'Case inflow tables'
    )

    report = run.report
    mem_mode = ('in RAM (streaming, product-collapsed)'
                if getattr(run, 'collapsed_products', False)
                else 'in RAM (full)')
    rows = [
        ('case', active_case),
        ('input mode', input_mode),
        ('products', ', '.join(products) if products else 'from input data'),
        ('scenario', params.run.scenario or 'none'),
        ('years', params.run.years or 'all available'),
        ('inflow flow', described.get('flow') if input_mode == 'upstream' else 'local inputs.csv'),
        ('groups', ', '.join(groups) if groups else 'all'),
        ('draws', f'{run.draws:,}'),
        ('memory mode', mem_mode),
        ('seed', params.monte_carlo.seed),
        ('PRNG', 'PCG64DXSM (SeedSequence per-coefficient streams)'),
        ('sum-to-1 rule', params.monte_carlo.sum_to_one),
        ('unit', params.run.working_unit),
        ('engine', params.run.engine),
        ('constrained groups', f"{report.get('groups', 0)} summing to 1"),
        ('worst acceptance rate', (
            f"{report['worst_acceptance_rate']:.1%}"
            + (f" (year {report['worst_ess_year']})" if report.get('worst_ess_year') else '')
            if report.get('conditioned') else 'n/a'
        )),
        ('bounds clamped into [0,1]', len(report.get('clamped', []))),
        ('negative residuals', report.get('negative_residuals', 0)),
        ('', ''),
        ('WHAT THE INFLOW IS', description),
        ('WHY RECOVERY IS A LOWER BOUND',
         'unspecified material (`rest`) is treated as unrecovered'),
        ('CHECK THE SOURCE COLUMN',
         'coefficients marked PLACEHOLDER are not data'),
    ]
    return pd.DataFrame(rows, columns=['setting', 'value'])


from src.rest import drop_unused_layers


def finest_layer(summary: pd.DataFrame) -> str:
    """
    The deepest layer this case actually resolves.

    NOT always Layer 4. 04_02 resolves elements within a placeholder material;
    04_01 stops at material, so Layer 4 is empty everywhere and Layer 3 is.

    ⚠️ ONE DEPTH FOR THE WHOLE CASE, which is why `recovered` no longer uses
    this. See `resource_of`.
    """
    for column in ('Layer 4', 'Layer 3', 'Layer 2'):
        if column in summary.columns and (summary[column] != '').any():
            return column
    return 'Layer 2'


def resource_of(frame: pd.DataFrame) -> pd.Series:
    """
    What each row is a quantity OF: the value of its own deepest filled layer.

    A CASE DOES NOT HAVE ONE DEPTH. The traction motor resolves the magnet to
    elements -- Nd, Pr, Dy, Tb at Layer 4 -- and copper, aluminium, steel and
    lamination to materials at Layer 3. Asking `finest_layer` for one answer
    gives Layer 4, because the rare earths fill it, and every metal row then
    has a blank in that column.

    2026-09-25: that is exactly what happened. Copper, aluminium and steel were
    solved correctly, reached their recovered flows, and were then dropped by a
    `summary[layer] != ''` filter before anything was reported -- 0.6% of the
    recovered mass was being shown. Copper alone is nineteen times the whole
    rare-earth output by weight and has its own figure upstream.

    Reading the depth PER ROW is the same rule the mass balance already uses:
    each flow totalled at its own depth, never at one depth chosen for all.
    """
    layers = [column for column in LAYERS if column in frame.columns]
    if not layers:
        return pd.Series([''] * len(frame), index=frame.index)
    # Deepest first, so the first non-empty value found is the row's own.
    deepest = frame[layers[::-1]].astype(str)
    out = deepest.iloc[:, 0].copy()
    for column in deepest.columns[1:]:
        out = out.where(out != '', deepest[column])
    return out.fillna('')


def recovered(summary: pd.DataFrame, tcs: pd.DataFrame, case: str,
              run=None) -> pd.DataFrame:
    """
    The headline: mass recovered per resource per year, at each row's own depth.

    Recovered means reaching a terminal flow that is not a loss. The gap to the
    deterministic run is given as a percentage of the mean, because that is the
    number that says whether the Monte Carlo changed the answer or only put
    error bars on it.

    INTERVALS COME FROM THE DRAWS WHEN A RESOURCE ARRIVES BY SEVERAL FLOWS.
    Adding the p50s of two flows does not give the median of their sum, and the
    same goes for the interval bounds -- only the mean adds. Where a group has
    one row the two agree exactly and the percentile columns are used directly;
    where it has more, `run` supplies the draws, they are summed per draw, and
    the percentiles are taken from that. The split case needs this: it sends the
    magnet down both loops, so every rare earth arrives by two flows.

    Without `run` a multi-row group cannot be done correctly, so its interval is
    left empty rather than filled with a number that adds percentiles.
    """
    # Which flows count as recovered is stated in processes.csv, not guessed
    # from the name -- a handoff to a separate recovery model is neither
    # recovered here nor lost (src/rest.py, ROLES).
    from src.rest import recovered_flows
    keep = recovered_flows(case, tcs)

    frame = summary[summary['Stock/Flow ID'].isin(keep)].copy()
    frame['resource'] = resource_of(frame)
    frame = frame[frame['resource'] != '']

    # Always index `run.values` via `run.keys` (never assume positional row-order
    # alignment with `summary`, which may be sorted or product-expanded relative
    # to a streaming product-collapsed `run`).
    draws = None
    run_group_pos: dict[tuple[str, str], np.ndarray] = {}
    if (run is not None and getattr(run, 'values', None) is not None
            and len(run.values) and hasattr(run, 'keys')
            and len(run.keys) == len(run.values)):
        draws = run.values
        rk = run.keys.copy()
        rk['__pos'] = np.arange(len(rk))
        rk = rk[rk['Stock/Flow ID'].isin(keep)].copy()
        rk['__res'] = resource_of(rk)
        rk['__yr'] = rk['Year'].fillna('').astype(str) if 'Year' in rk.columns else ''
        for (yr_k, res_k), grp_k in rk[rk['__res'] != ''].groupby(['__yr', '__res'], sort=False):
            run_group_pos[(str(yr_k), str(res_k))] = grp_k['__pos'].to_numpy(dtype=int)

    local_db = _case_local_db(case)
    from src.recovery_db import material_priority, translate
    tc_type_map, flow_meta, wheel, rules = _resolve_tc_type_map(tcs, case, local_db=local_db)

    frame['tc_type'] = [
        _tc_type_for_row(str(f), str(r), tc_type_map, flow_meta, wheel, rules)
        for f, r in zip(frame['Stock/Flow ID'], frame['resource'])
    ]

    has_year = 'Year' in frame.columns and frame['Year'].notna().any()
    if not has_year:
        frame['Year'] = ''

    from src.sensitivity import mcse_diagnostics

    rows = []
    for (year, resource), group in frame.groupby(['Year', 'resource'], dropna=False):
        mean = float(group['mean'].sum())
        sep_rec = float(group.loc[group['tc_type'] != 'retention', 'mean'].sum())
        retained = float(group.loc[group['tc_type'] == 'retention', 'mean'].sum())
        point = float(group['deterministic'].sum())
        mcse_m = mcse_lo = mcse_mid = mcse_hi = w1_iqr = np.nan
        yr_str = '' if pd.isna(year) else str(year)
        pos_arr = run_group_pos.get((yr_str, str(resource))) if draws is not None else None
        if draws is not None and pos_arr is not None and len(pos_arr):
            total = draws[pos_arr].sum(axis=0)
            low, mid, high = np.percentile(total, [2.5, 50, 97.5])
            diag = mcse_diagnostics(total)
            mcse_m = float(diag['mcse_mean'])
            mcse_lo = float(diag['mcse_p2_5'])
            mcse_mid = float(diag['mcse_p50'])
            mcse_hi = float(diag['mcse_p97_5'])
            w1_iqr = float(diag['split_half_w1_iqr'])
            exact = True
        elif len(group) == 1:
            low, mid, high = (float(group['p2_5'].iloc[0]),
                              float(group['p50'].iloc[0]),
                              float(group['p97_5'].iloc[0]))
            if 'mcse_mean' in group.columns:
                mcse_m = float(group['mcse_mean'].iloc[0])
                mcse_lo = float(group['mcse_p2_5'].iloc[0])
                mcse_mid = float(group['mcse_p50'].iloc[0])
                mcse_hi = float(group['mcse_p97_5'].iloc[0])
                w1_iqr = float(group['split_half_w1_iqr'].iloc[0])
            exact = True
        else:
            low = mid = high = np.nan
            exact = False
        rank, mat_group, _ = material_priority(str(resource), local_db=local_db)
        rows.append({
            '_rank': rank,
            '_group': mat_group,
            'Year': year, 'resource': resource,
            'display name': translate(str(resource), local_db=local_db),
            'flows': len(group),
            'separately recovered': sep_rec,
            'retained in alloy': retained,
            'mean': mean, 'p2.5': low if exact else np.nan,
            'p50': mid if exact else np.nan,
            'p97.5': high if exact else np.nan,
            'mcse mean': mcse_m,
            'mcse p2.5': mcse_lo,
            'mcse p50': mcse_mid,
            'mcse p97.5': mcse_hi,
            'split-half W1/IQR': w1_iqr,
            'deterministic': point,
            'deterministic vs mean %': (100.0 * (point - mean) / mean) if mean else np.nan,
            'relative spread %': (100.0 * (high - low) / mean)
                                 if mean and exact else np.nan,
        })
    if not rows:
        return pd.DataFrame(columns=[
            'Year', 'resource', 'display name', 'flows',
            'separately recovered', 'retained in alloy',
            'mean', 'p2.5', 'p50', 'p97.5',
            'mcse mean', 'mcse p2.5', 'mcse p50', 'mcse p97.5',
            'split-half W1/IQR',
            'deterministic', 'deterministic vs mean %', 'relative spread %',
        ])
    # Metals and alloys strictly first, non-metals and `rest` last (from DB rules).
    out = pd.DataFrame(rows).sort_values(['_rank', '_group', 'resource', 'Year'])
    return out.drop(columns=['_rank', '_group']).reset_index(drop=True)


def material_fate(summary: pd.DataFrame, tcs: pd.DataFrame, case: str) -> pd.DataFrame:
    """
    Complete terminal fate per resource per year (metals first), separating:
      - `separately recovered` (`tc_type == 'recovery'`)
      - `retained in alloy` (`tc_type == 'retention'`)
      - `total circular` (`separately recovered + retained in alloy`)
      - `handed off` (terminal flows with role `'handoff'`)
      - `lost` (terminal flows with role `'loss'`)

    Uses leaf rows only within each terminal flow so nested parent/child rows
    are never double-counted and `total circular + handed off + lost == total terminal`.
    """
    from src.recovery_db import material_priority, translate
    from src.rest import flow_roles

    ends = terminal_flows(tcs)
    frame = _leaf_rows(summary[summary['Stock/Flow ID'].isin(ends)].copy())
    if frame.empty:
        return pd.DataFrame(columns=[
            'Year', 'resource', 'display name',
            'separately recovered', 'retained in alloy', 'total circular',
            'handed off', 'lost', 'total terminal',
            'separate recovery %', 'alloy retention %', 'total circular %',
        ])

    frame['resource'] = resource_of(frame)
    frame = frame[frame['resource'] != ''].copy()
    if 'Year' not in frame.columns or frame['Year'].isna().all():
        frame['Year'] = ''

    roles = flow_roles(case)
    local_db = _case_local_db(case)
    tc_type_map, flow_meta, wheel, rules = _resolve_tc_type_map(tcs, case, local_db=local_db)

    buckets = []
    for flow, res in zip(frame['Stock/Flow ID'], frame['resource']):
        flow_s, res_s = str(flow), str(res)
        role = roles.get(flow_s, 'loss' if 'loss' in flow_s.lower() else 'recovered')
        if role == 'loss':
            buckets.append('lost')
        elif role == 'handoff':
            buckets.append('handed_off')
        else:
            tt = _tc_type_for_row(flow_s, res_s, tc_type_map, flow_meta, wheel, rules)
            buckets.append('retained' if tt == 'retention' else 'recovered')
    frame['_bucket'] = buckets

    rows = []
    for (year, resource), grp in frame.groupby(['Year', 'resource'], dropna=False):
        sep_rec = float(grp.loc[grp['_bucket'] == 'recovered', 'mean'].sum())
        retained = float(grp.loc[grp['_bucket'] == 'retained', 'mean'].sum())
        handed = float(grp.loc[grp['_bucket'] == 'handed_off', 'mean'].sum())
        lost = float(grp.loc[grp['_bucket'] == 'lost', 'mean'].sum())
        circular = sep_rec + retained
        total = circular + handed + lost
        rank, mat_group, _ = material_priority(str(resource), local_db=local_db)
        rows.append({
            '_rank': rank,
            '_group': mat_group,
            'Year': year,
            'resource': resource,
            'display name': translate(str(resource), local_db=local_db),
            'separately recovered': sep_rec,
            'retained in alloy': retained,
            'total circular': circular,
            'handed off': handed,
            'lost': lost,
            'total terminal': total,
            'separate recovery %': (100.0 * sep_rec / total) if total else np.nan,
            'alloy retention %': (100.0 * retained / total) if total else np.nan,
            'total circular %': (100.0 * circular / total) if total else np.nan,
        })
    out = pd.DataFrame(rows).sort_values(['_rank', '_group', 'resource', 'Year'])
    return out.drop(columns=['_rank', '_group']).reset_index(drop=True)


def _carrier_edges(
    tcs: pd.DataFrame,
    case: str,
    wheel: pd.DataFrame,
    rules: pd.DataFrame,
    *,
    local_db=None,
) -> list[dict]:
    """
    Resolve every metallurgical carrier-linked `(Input_FlowID, Output_FlowID)`
    edge in `case` (with `role in ('recovered', 'loss')`), combining the case's
    `processes` sheet, `processes.csv` (`carrier_system`), and zero-hardcoding
    carrier inference.
    """
    from src import case_tables
    from src.recovery_db import (
        DEFAULT_DB_DIR,
        PROCESS_COLUMNS,
        _merge_overlay,
        _read_table_csv_or_xlsx,
        _resolve_local_db,
        canonical_process_id,
        infer_carrier_system,
    )
    from src.rest import flow_roles

    if wheel is None or wheel.empty:
        return []

    proc_db = _read_table_csv_or_xlsx(DEFAULT_DB_DIR, 'processes.csv', 'processes', PROCESS_COLUMNS)
    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc_p = _read_table_csv_or_xlsx(local_path, 'processes.csv', 'processes', PROCESS_COLUMNS)
        proc_db = _merge_overlay(proc_db, loc_p, ['process_id'])
    db_carrier_by_pid = {
        str(r.process_id).strip(): str(r.carrier_system).strip()
        for r in proc_db.itertuples(index=False) if str(r.carrier_system).strip()
    }

    raw_edges: list[dict] = []
    if case and case_tables.exists(case, 'processes'):
        try:
            procs = case_tables.read(case, 'processes')
            for _, prow in procs.iterrows():
                in_f = str(prow.get('Input_FlowID', '')).strip()
                out_f = str(prow.get('Output_FlowID', '')).strip()
                if not in_f or not out_f:
                    continue
                raw_edges.append({
                    'input_flow': in_f,
                    'output_flow': out_f,
                    'process': str(prow.get('process', '')).strip(),
                    'technology': str(prow.get('technology', '')).strip(),
                    'role': str(prow.get('role', '')).strip().lower(),
                    'keyed_at': str(prow.get('keyed_at', '')).strip(),
                    'carrier_system': str(prow.get('carrier_system', '')).strip(),
                })
        except Exception:
            raw_edges = []

    if not raw_edges and tcs is not None and not tcs.empty:
        roles = flow_roles(case) if case else {}
        seen_e: set[tuple[str, str]] = set()
        for _, row in tcs.iterrows():
            in_f = str(row.get('Input_FlowID', '')).strip()
            out_f = str(row.get('Output_FlowID', '')).strip()
            if not in_f or not out_f or (in_f, out_f) in seen_e:
                continue
            seen_e.add((in_f, out_f))
            role = roles.get(out_f, 'loss' if 'loss' in out_f.lower() else 'recovered')
            raw_edges.append({
                'input_flow': in_f,
                'output_flow': out_f,
                'process': str(row.get('process', '')).strip(),
                'technology': str(row.get('technology', '')).strip(),
                'role': role.lower(),
                'keyed_at': str(row.get('TC_target_layer', '')).strip(),
                'carrier_system': '',
            })

    out_edges: list[dict] = []
    for e in raw_edges:
        if e['role'] not in ('recovered', 'loss'):
            continue
        pid = canonical_process_id(e['process'], e['technology'])
        explicit_cs = e['carrier_system'] or db_carrier_by_pid.get(pid, '')
        csys = infer_carrier_system(
            e['process'], e['technology'],
            keyed_at=e['keyed_at'],
            explicit_carrier=explicit_cs,
            rules=rules, metal_wheel=wheel,
        )
        if not csys:
            continue
        rec = dict(e)
        rec['carrier_system'] = csys
        out_edges.append(rec)
    return out_edges


def metal_wheel_report(
    summary: pd.DataFrame,
    tcs: pd.DataFrame,
    case: str,
    run=None,
) -> pd.DataFrame:
    """
    Metallurgical carrier-system audit across UNEP (2013) Metal Wheel rings.

    Reports one row per `(Year, carrier system, input flow, output flow, resource)`
    with entering mass, leaving mass (exact per-draw p2.5 / p97.5 when `run` is
    supplied), effective transfer %, UNEP Metal Wheel ring/fate/tramp metadata,
    literature typical range, and thermodynamic alignment status.
    """
    from src.recovery_db import (
        METAL_WHEEL_RING_LABELS,
        lookup_metal_wheel,
        metal_wheel_typical_range,
        translate,
    )

    cols = [
        'Year', 'carrier system', 'process', 'input flow', 'output flow',
        'resource', 'display name', 'metal wheel element', 'wheel ring',
        'fate phase', 'tc type', 'tramp risk', 'input mass', 'output mass',
        'p2.5', 'p97.5', 'effective tc %', 'mw typical %', 'mw status',
    ]
    if summary is None or summary.empty or tcs is None or tcs.empty:
        return pd.DataFrame(columns=cols)

    local_db = _case_local_db(case)
    tc_type_map, flow_meta, wheel, rules = _resolve_tc_type_map(tcs, case, local_db=local_db)
    edges = _carrier_edges(tcs, case, wheel, rules, local_db=local_db)
    if not edges:
        return pd.DataFrame(columns=cols)

    relevant_flows = {e['input_flow'] for e in edges} | {e['output_flow'] for e in edges}
    frame = _leaf_rows(summary[summary['Stock/Flow ID'].isin(relevant_flows)].copy())
    if frame.empty:
        return pd.DataFrame(columns=cols)
    frame['resource'] = resource_of(frame)
    frame = frame[(frame['resource'] != '') & (frame['resource'].str.lower() != 'rest')].copy()
    if frame.empty:
        return pd.DataFrame(columns=cols)
    if 'Year' not in frame.columns or frame['Year'].isna().all():
        frame['Year'] = ''
    else:
        frame['Year'] = frame['Year'].astype(str)

    # Exact per-draw index for output flow percentiles when `run` is supplied.
    draws = None
    draw_pos: dict[tuple[str, str, str], np.ndarray] = {}
    if (run is not None and getattr(run, 'values', None) is not None
            and len(run.values) and hasattr(run, 'keys')
            and len(run.keys) == len(run.values)):
        draws = run.values
        rk = run.keys.copy()
        rk['__pos'] = np.arange(len(rk))
        rk = rk[rk['Stock/Flow ID'].isin(relevant_flows)]
        rk = _leaf_rows(rk)
        rk['__res'] = resource_of(rk)
        rk['__yr'] = rk['Year'].fillna('').astype(str) if 'Year' in rk.columns else ''
        for (yr_k, fl_k, res_k), grp_k in rk.groupby(['__yr', 'Stock/Flow ID', '__res'], sort=False):
            draw_pos[(str(yr_k), str(fl_k), str(res_k))] = grp_k['__pos'].to_numpy(dtype=int)

    # Aggregate entering and leaving means by `(Year, flow, resource)`.
    agg = frame.groupby(['Year', 'Stock/Flow ID', 'resource'], dropna=False)['mean'].sum()
    in_means: dict[tuple[str, str, str], float] = {
        (str(y), str(f), str(r)): float(v)
        for (y, f, r), v in agg.items()
    }
    single_p = {}
    for (y, f, r), grp in frame.groupby(['Year', 'Stock/Flow ID', 'resource'], dropna=False):
        if len(grp) == 1:
            single_p[(str(y), str(f), str(r))] = (
                float(grp['p2_5'].iloc[0]) if 'p2_5' in grp.columns else np.nan,
                float(grp['p97_5'].iloc[0]) if 'p97_5' in grp.columns else np.nan,
            )

    years = sorted({str(y) for y in frame['Year'].unique()})
    ring_order = {
        '1_carrier': 1, '2_dissolve_alloy': 2, '2_dissolve_refinable': 3,
        '3_byproduct_dust_slag': 4, '4_lost_slag_gas': 5, '': 9,
    }

    rows = []
    for edge in edges:
        in_f = edge['input_flow']
        out_f = edge['output_flow']
        csys = edge['carrier_system']
        role = edge['role']
        proc_disp = translate(edge['process'], scope='process', local_db=local_db) if edge['process'] else ''
        for yr in years:
            # Find all resources entering `in_f` in `yr` with meaningful mass.
            entering_res = [
                (r, m) for (y_k, f_k, r), m in in_means.items()
                if y_k == yr and f_k == in_f and m > 1e-9
            ]
            for res, in_m in entering_res:
                out_m = in_means.get((yr, out_f, res), 0.0)
                if draws is not None and (yr, out_f, res) in draw_pos:
                    tot_d = draws[draw_pos[(yr, out_f, res)]].sum(axis=0)
                    p_lo, p_hi = np.percentile(tot_d, [2.5, 97.5])
                elif (yr, out_f, res) in single_p:
                    p_lo, p_hi = single_p[(yr, out_f, res)]
                elif out_m == 0.0:
                    p_lo, p_hi = 0.0, 0.0
                else:
                    p_lo, p_hi = np.nan, np.nan

                mw = lookup_metal_wheel(csys, res, '', metal_wheel=wheel, rules=rules)
                ring_raw = str(mw.get('wheel_ring', '')).strip() if mw else ''
                ring_lbl = METAL_WHEEL_RING_LABELS.get(ring_raw, ring_raw or 'Unmapped')
                mw_elem = str(mw.get('element', '')).strip() if mw else ''
                phase = str(mw.get('fate_phase', '')).strip() if mw else ''
                tramp = str(mw.get('tramp_risk', 'none')).strip().lower() if mw else 'none'
                default_tt = str(mw.get('default_tc_type', '')).strip().lower() if mw else ''
                tc_t = ('loss' if role == 'loss'
                        else _tc_type_for_row(out_f, res, tc_type_map, flow_meta, wheel, rules))
                eff_pct = (100.0 * out_m / in_m) if in_m > 0 else np.nan
                rng = metal_wheel_typical_range(mw)
                if rng is None:
                    typ_txt = ''
                elif role == 'loss':
                    typ_txt = f'{(1.0 - rng[1]) * 100:.1f}% [{(1.0 - rng[2]) * 100:.0f}–{(1.0 - rng[0]) * 100:.0f}%]'
                else:
                    typ_txt = f'{rng[1] * 100:.1f}% [{rng[0] * 100:.0f}–{rng[2] * 100:.0f}%]'

                if mw is None:
                    status = 'unmapped'
                elif role == 'recovered' and ring_raw == '4_lost_slag_gas' and eff_pct > 0.1:
                    status = 'ring 4 violation'
                elif role == 'recovered' and tramp == 'high' and tc_t == 'retention' and eff_pct > 0.1:
                    status = 'tramp element'
                elif role == 'recovered' and tc_t == 'recovery' and default_tt == 'retention' and eff_pct > 0.1:
                    status = 'retention mismatch'
                elif rng is not None and role == 'recovered' and eff_pct > 0.1:
                    if eff_pct < rng[0] * 100.0 - 0.5:
                        status = 'below typical'
                    elif eff_pct > rng[2] * 100.0 + 0.5:
                        status = 'above typical'
                    else:
                        status = 'aligned'
                else:
                    status = 'aligned'

                rows.append({
                    '_rord': ring_order.get(ring_raw, 9),
                    'Year': yr,
                    'carrier system': csys,
                    'process': proc_disp or edge['process'],
                    'input flow': in_f,
                    'output flow': out_f,
                    'resource': res,
                    'display name': translate(res, local_db=local_db),
                    'metal wheel element': mw_elem,
                    'wheel ring': ring_lbl,
                    'fate phase': phase,
                    'tc type': tc_t,
                    'tramp risk': tramp,
                    'input mass': in_m,
                    'output mass': out_m,
                    'p2.5': float(p_lo) if np.isfinite(p_lo) else np.nan,
                    'p97.5': float(p_hi) if np.isfinite(p_hi) else np.nan,
                    'effective tc %': eff_pct,
                    'mw typical %': typ_txt,
                    'mw status': status,
                })
    if not rows:
        return pd.DataFrame(columns=cols)
    out = pd.DataFrame(rows).sort_values(
        ['carrier system', 'Year', '_rord', 'input mass', 'resource', 'output flow'],
        ascending=[True, True, True, False, True, True],
    )
    return out.drop(columns=['_rord']).reset_index(drop=True)


def contributions(summary: pd.DataFrame, tcs: pd.DataFrame, case: str,
                  run=None) -> pd.DataFrame:
    """
    WHAT MADE UP EACH TOTAL: one row per contributing flow, not per resource.

    `recovered` answers "how much Nd came back". This answers "from where" --
    the split case recovers Nd down both loops and the headline total says only
    that it arrived, which is the question asked on 2026-09-25: "I want to know,
    what contributed to the total!!".

    Each row carries the feeding flow as well as the recovered one, so the chain
    is readable without opening the coefficient table: F_recycled_magnet is
    reached from F_magnet_short, F_nd from F_ree_oxides.

    THE SHARE IS OF MEANS, and means add exactly -- that is the one central
    value that does. The intervals are each flow's own; they are NOT shares and
    do not sum to the total's interval, which is why the total is reported by
    `recovered` from the summed draws rather than from this sheet.
    """
    from src.rest import recovered_flows
    keep = recovered_flows(case, tcs)

    frame = summary[summary['Stock/Flow ID'].isin(keep)].copy()
    frame['resource'] = resource_of(frame)
    frame = frame[frame['resource'] != '']

    local_db = _case_local_db(case)
    from src.recovery_db import material_priority, translate
    tc_type_map, flow_meta, wheel, rules = _resolve_tc_type_map(tcs, case, local_db=local_db)

    if 'Year' not in frame.columns or frame['Year'].isna().all():
        frame['Year'] = ''

    # Which flow feeds each recovered one. A recovered flow reached from two
    # different places for the SAME resource cannot be told apart in this
    # table, so say so rather than printing one of them.
    feeds = {}
    for (target, key), group in tcs.groupby(['Output_FlowID', 'TC_target_key']):
        sources = sorted(set(group['Input_FlowID']))
        feeds[(target, key)] = (sources[0] if len(sources) == 1
                                else ' + '.join(sources))

    totals = frame.groupby(['Year', 'resource'], dropna=False)['mean'].sum()
    rows = []
    for _, row in frame.iterrows():
        whole = totals.get((row['Year'], row['resource']), 0.0)
        res = str(row['resource'])
        flow_id = str(row['Stock/Flow ID'])
        rank, mat_group, _ = material_priority(res, local_db=local_db)
        rows.append({
            '_rank': rank,
            '_group': mat_group,
            'Year': row['Year'], 'resource': res,
            'display name': translate(res, local_db=local_db),
            'recovered flow': flow_id,
            'tc type': _tc_type_for_row(flow_id, res, tc_type_map, flow_meta, wheel, rules),
            'fed by': feeds.get((flow_id, res), ''),
            'mean': row['mean'],
            'share of total %': (100.0 * row['mean'] / whole) if whole else np.nan,
            'p2.5': row['p2_5'], 'p50': row['p50'], 'p97.5': row['p97_5'],
            'deterministic': row['deterministic'],
        })
    if not rows:
        return pd.DataFrame()
    out = pd.DataFrame(rows).sort_values(['_rank', '_group', 'resource', 'Year', 'recovered flow'])
    return out.drop(columns=['_rank', '_group']).reset_index(drop=True)


def by_flow(summary: pd.DataFrame, run=None) -> pd.DataFrame:
    """
    Where the mass ended up: one row per flow and year, totalled honestly.

    When `run` supplies the per-draw array, shallowest rows within a flow are
    summed PER DRAW before computing p2.5 / p50 / p97.5, avoiding percentile
    addition across products or components.
    """
    draws = None
    run_flow_pos: dict[tuple[str, str], np.ndarray] = {}
    if (run is not None and getattr(run, 'values', None) is not None
            and len(run.values) and hasattr(run, 'keys')
            and len(run.keys) == len(run.values)):
        draws = run.values
        rk = run.keys.copy()
        rk['__pos'] = np.arange(len(rk))
        rk['__yr'] = rk['Year'].fillna('').astype(str) if 'Year' in rk.columns else ''
        for (yr_k, fl_k), grp_k in rk.groupby(['__yr', 'Stock/Flow ID'], sort=False):
            d_k = (grp_k[LAYERS] != '').sum(axis=1)
            run_flow_pos[(str(yr_k), str(fl_k))] = grp_k.loc[d_k == d_k.min(), '__pos'].to_numpy(dtype=int)

    frame = summary.copy()
    if 'Year' not in frame.columns or frame['Year'].isna().all():
        frame['Year'] = ''

    rows = []
    for (year, flow), group in frame.groupby(['Year', 'Stock/Flow ID'], dropna=False):
        depth = (group[LAYERS] != '').sum(axis=1)
        shallow = group[depth == depth.min()]
        mean = float(shallow['mean'].sum())
        det = float(shallow['deterministic'].sum()) if 'deterministic' in shallow.columns else np.nan
        yr_str = '' if pd.isna(year) else str(year)
        positions = run_flow_pos.get((yr_str, str(flow))) if draws is not None else None
        if draws is not None and positions is not None and len(positions):
            total = draws[positions].sum(axis=0)
            low, mid, high = np.percentile(total, [2.5, 50, 97.5])
        elif len(shallow) == 1:
            low = float(shallow['p2_5'].iloc[0])
            mid = float(shallow['p50'].iloc[0])
            high = float(shallow['p97_5'].iloc[0])
        else:
            low = mid = high = np.nan
        rows.append({'Year': year, 'flow': flow,
                     'mean': mean,
                     'p2.5': float(low) if np.isfinite(low) else np.nan,
                     'p50': float(mid) if np.isfinite(mid) else np.nan,
                     'p97.5': float(high) if np.isfinite(high) else np.nan,
                     'deterministic': det})
    return pd.DataFrame(rows).sort_values(['Year', 'flow']).reset_index(drop=True)


def mass_balance(summary: pd.DataFrame, tcs: pd.DataFrame) -> pd.DataFrame:
    """What entered against what left, per year. The check that it means anything."""
    starts, ends = start_flows(tcs), terminal_flows(tcs)
    rows = []
    for year, group in summary.groupby('Year'):
        entering = sum(_shallowest(group[group['Stock/Flow ID'] == f]) for f in starts)
        leaving = sum(_shallowest(group[group['Stock/Flow ID'] == f]) for f in ends)
        rows.append({'Year': year, 'in': entering, 'out': leaving,
                     'residual': entering - leaving,
                     'relative residual': (entering - leaving) / entering if entering else 0.0})
    return pd.DataFrame(rows)


def metal_wheel_elements_report(run, case: str) -> pd.DataFrame:
    """
    Element-level UNEP Metal Wheel partitioning across all active metallurgical
    carrier systems (expanding Layer-3 alloy grades via `alloy_compositions.csv`
    when needed, or using direct Layer-4 draws).
    """
    from src.alloy_elements import evaluate_metal_wheel_elements

    if run is None or getattr(run, 'values', None) is None or not len(run.values):
        return pd.DataFrame()
    return evaluate_metal_wheel_elements(run, case).dataframe()


def write(path: str, params, run, summary: pd.DataFrame, tcs: pd.DataFrame,
          composition: pd.DataFrame, case: str = '') -> list[str]:
    """Write the workbook. Returns the sheet names written."""
    from src.sensitivity import gsa_for_run

    active_case = case or params.run.data_folder
    mw_sheet = metal_wheel_report(summary, tcs, active_case, run=run)
    mw_elem_sheet = metal_wheel_elements_report(run, active_case)
    sheets = {
        'Overview': overview(params, run, case=active_case),
        'Recovered': recovered(summary, tcs, active_case, run=run),
        'Material fate': material_fate(summary, tcs, active_case),
    }
    if not mw_sheet.empty:
        sheets['Metal Wheel'] = mw_sheet
    if not mw_elem_sheet.empty:
        sheets['Metal Wheel (Elements)'] = mw_elem_sheet
    sheets.update({
        'Contributions': contributions(summary, tcs, active_case),
        'Sensitivity (GSA)': gsa_for_run(run, case=active_case),
        'By flow': by_flow(summary, run=run),
        'Mass balance': mass_balance(summary, tcs),
        'Distribution': drop_unused_layers(summary),
        'Coefficients': tcs,
        'Composition': drop_unused_layers(composition),
    })

    with pd.ExcelWriter(path, engine='openpyxl') as writer:
        for name, frame in sheets.items():
            frame.to_excel(writer, sheet_name=name, index=False)
            sheet = writer.sheets[name]
            # Freeze the header and size the columns, so the file opens usable
            # rather than as a wall of ####.
            sheet.freeze_panes = 'A2'
            for position, column in enumerate(frame.columns, start=1):
                width = WIDTHS.get(str(column))
                if width is None:
                    longest = frame[column].astype(str).str.len().max() if len(frame) else 0
                    width = int(min(max(len(str(column)) + 2, longest + 2), 18))
                sheet.column_dimensions[
                    sheet.cell(row=1, column=position).column_letter].width = width
                if frame[column].dtype.kind == 'f':
                    for cell in sheet[sheet.cell(row=1, column=position).column_letter][1:]:
                        cell.number_format = '#,##0.000'

    return list(sheets)
