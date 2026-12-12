"""
src/recovery_db.py
==================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Common database of recovery processes, materials, and transfer coefficients (TCs).

WHY THIS EXISTS
---------------
Every product in the RAWCLIC portfolio (BEV electronics, traction motors,
traction batteries, heat pumps, data centres, robots) shares the same underlying
recovery processes (collection, dismantling/depollution, shredding/sorting,
steelmaking, copper smelting/refining, aluminium remelting, hydrometallurgy,
pyrometallurgy) and the same secondary raw materials (steels, copper alloys,
aluminium alloys, permanent magnets, battery metals, PCB precious metals).

Instead of copying engine code across repositories or re-entering the same TCs
into differently shaped spreadsheets for each product, this module defines one
canonical, version-controlled database under `data/database/`:

  1. `materials.csv`              Canonical material/alloy/element registry
                                  (metals and alloys first; non-metals last),
                                  linked to read-only `../RAWCLICMaterials/`.
  2. `processes.csv`              Canonical process & technology catalogue
                                  (supporting both hierarchical splits and
                                  same-layer refining such as material -> material).
  3. `transfer_coefficients.csv`  Canonical TC library (current & improved,
                                  with min/mode/max ranges, provenance, and
                                  explicit status separating real literature/
                                  measured values from estimates and placeholders).
  4. `recovery_database.xlsx`     Formatted Excel view kept in sync with the CSVs.

From this database, `fill_case_from_db()` fills any product's standardized
`case.xlsx` (`TCs` and `TCs_improved`) without overwriting manual overrides and
without silently promoting placeholders.
"""

from __future__ import annotations

import os
import re
import tempfile
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import pandas as pd

from src import case_tables

# Canonical default location of the common database inside RAWCLICRecoveryModel.
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_DIR = ROOT / 'data' / 'database'
DEFAULT_RAWCLIC_MATERIALS = ROOT.parent / 'RAWCLICMaterials'

# Active cases harvested by default (excludes legacy `data/battery` and
# `data/carcomposition_mockup`).
DEFAULT_HARVEST_CASES = (
    'data/bev_electronics_wiring',
    'data/bev_electronics_boards',
    'data/tractionmotor',
    'data/battery_lfp',
    'data/battery_lmfp',
    'data/battery_nmc_high',
    'data/battery_sodium',
    'data/battery_solid_state',
)

# Standardized column order for every product's case.xlsx (`TCs` & `TCs_improved`).
STANDARD_TC_COLUMNS = [
    'Input_FlowID', 'Input_layer', 'Input_layer_key',
    'Output_FlowID', 'TC_target_layer', 'TC_target_key',
    'value_min', 'value', 'value_max',
    'process', 'technology', 'source',
]

MATERIAL_COLUMNS = [
    'material_key', 'layer', 'priority_rank', 'material_group', 'is_metal',
    'aliases', 'rawclic_materials_source', 'seen_in_cases', 'notes',
]

PROCESS_COLUMNS = [
    'process_id', 'process', 'technology', 'default_keyed_at',
    'default_input_layer', 'output_roles', 'seen_in_cases', 'notes',
]

TC_DB_COLUMNS = [
    'tc_id', 'process_id', 'process', 'technology',
    'input_layer', 'input_key', 'target_layer', 'target_key',
    'output_role', 'output_stream', 'period', 'variant',
    'value_min', 'value', 'value_max', 'status', 'source',
    'origin_case', 'origin_input_flow', 'origin_output_flow',
]

# Metals-first classification rules (checked in strict priority order).
# Non-metals of no recovery interest always sort last (priority >= 90).
_MATERIAL_RULES: tuple[tuple[int, str, bool, tuple[str, ...]], ...] = (
    (99, '99_unspecified_rest', False, ('^rest$', 'unitemised', 'unspecified')),
    (1, '01_ferrous_steel', True, (
        '^fe$', 'fealloy', 'fe_alloy', 'steel', 'ferrous', 'castfe', 'iron',
        'lamination', 's235', 's355', 'stainless', '304', '316', 'm19', 'm27',
        'm36', 'electricalsteel',
    )),
    (2, '02_copper_brass', True, (
        '^cu$', 'cualloy', 'cu_alloy', 'copper', 'brass', 'bronze', 'cw0',
        'wiring', 'cable', 'winding', 'terminal', 'busbar', 'heatexchanger',
    )),
    (3, '03_aluminium', True, (
        '^al$', 'alalloy', 'al_alloy', 'alumin', 'alsi', 'al_5xxx', 'al_6xxx',
        'al_7xxx', 'wrought1000', 'wrought2000', 'wrought3000', 'wrought4000',
        'wrought5000', 'wrought6000', 'wrought7000', 'en aw', 'en_aw', 'castal',
        'a356', 'a380', '6060', '6061', '6082', '3003', 'housing', 'enclosure',
        'supportframe',
    )),
    (4, '04_magnets_ree', True, (
        '^nd$', '^pr$', '^dy$', '^tb$', '^sm$', '^gd$', '^ce$', '^la$',
        'ndfeb', 'magnet', 'ferrit', 'rare_earth', 'ree',
    )),
    (5, '05_battery_metals', True, (
        '^li$', '^co$', '^ni$', '^mn$', '^na$', '^p$', 'cathode', 'anode',
        'black_mass', 'blackmass', 'lithium', 'cobalt', 'nickel', 'manganese',
        'sodium', 'electrolyte', 'cell',
    )),
    (6, '06_pcb_electronics_metals', True, (
        '^au$', '^ag$', '^pd$', '^pt$', '^sn$', '^in$', '^ta$', '^ga$', '^ge$',
        '^sb$', '^bi$', '^pb$', '^zn$', '^cr$', '^ti$', '^si$', '^mg$', 'mgalloy',
        '^nb$', '^v$', '^w$', '^mo$', '^cd$', '^b$', 'pcb', 'board', 'electronics',
        'sensor', 'gold', 'silver', 'palladium', 'tin', 'indium', 'tantalum',
        'zinc', 'magnesium', 'graphite', '^c$',
    )),
    (90, '90_non_metals_other', False, (
        '^o$', '^h$', '^n$', '^f$', '^cl$',
        'plastic', 'polymer', 'insulation', 'paint', 'rubber', 'glass',
        'refrigerant', 'coolant', 'separator', 'casing', 'epoxy', 'resin',
        'pvc', 'pp', 'pe', 'abs', 'pa6', 'foam', 'wood', 'paper', 'oil',
    )),
)


def _slug(text: str) -> str:
    """Stable lowercase identifier for process/technology/stream names."""
    cleaned = re.sub(r'[^a-z0-9]+', '_', str(text or '').strip().lower())
    return cleaned.strip('_')


def _cell_text(value) -> str:
    """Normalise a spreadsheet cell to clean stripped text."""
    if value is None:
        return ''
    if isinstance(value, float) and pd.isna(value):
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _to_float(value) -> float | None:
    """Parse a numeric cell, returning None for blanks."""
    text = _cell_text(value)
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return None if pd.isna(num) else num


def classify_material(key: str, layer: str = '') -> tuple[int, str, bool]:
    """
    Classify a resource key so metals and alloys always come first and
    non-metals of no recovery interest always come last.

    Returns `(priority_rank, material_group, is_metal)`.
    """
    raw = str(key or '').strip()
    low = raw.lower()
    if not low:
        return 99, '99_unspecified_rest', False

    for rank, group, is_metal, patterns in _MATERIAL_RULES:
        for pat in patterns:
            if pat.startswith('^'):
                if re.match(pat, low):
                    return rank, group, is_metal
            elif pat in low:
                return rank, group, is_metal

    # Components/products that do not match an explicit non-metal keyword are
    # grouped separately from confirmed metals and confirmed non-metals.
    if str(layer or '').strip().lower() in ('product', 'component'):
        return 50, '50_assemblies_components', True
    return 90, '90_non_metals_other', False


def classify_status(source: str, value: float | None,
                    value_min: float | None, value_max: float | None,
                    target_key: str = '') -> str:
    """
    Classify a TC row's evidence status transparently.

    Never promotes a placeholder or unattributed row to `measured`/`literature`.
    """
    if value is None:
        return 'blank'
    src = str(source or '').strip()
    low = src.lower()
    if 'placeholder' in low or 'todo' in low or 'tbd' in low:
        return 'placeholder'
    if str(target_key).strip().lower() == 'rest' and value in (0.0, 1.0):
        return 'rule_fixed'
    if value in (0.0, 1.0) and value_min == value and value_max == value and (
        not src or 'structural' in low or 'zero' in low or 'not taken' in low
        or 'decision' in low or 'by construction' in low
    ):
        return 'rule_fixed'
    if not src:
        return 'placeholder'
    if any(word in low for word in ('assumed', 'estimate', 'guess', 'borrow', 'proxy', 'expert')):
        return 'estimated'
    if any(word in low for word in ('measured', 'teardown', 'assay', 'plant data')):
        return 'measured'
    return 'literature'


def canonical_process_id(process: str, technology: str = '') -> str:
    """Canonical key pairing a process name and technology."""
    p = _slug(process)
    t = _slug(technology)
    if p and t:
        return f'{p}__{t}'
    return p or t or 'unspecified_process'


def canonical_stream_name(output_flow: str, output_role: str = '') -> str:
    """
    Strip case-specific flow numbering prefixes (`F3-0_copper` -> `copper`,
    `F_cu_recovered` -> `cu_recovered`) so output destinations match across
    products with different flow numbering.
    """
    raw = str(output_flow or '').strip()
    stripped = re.sub(r'^F\d+[-_]\d+[_-]?', '', raw, flags=re.IGNORECASE)
    if stripped == raw:
        stripped = re.sub(r'^F[_-]?', '', raw, flags=re.IGNORECASE)
    name = _slug(stripped)
    return name or _slug(output_role) or _slug(raw)


def _index_rawclic_materials(materials_dir: Path | None) -> list[dict]:
    """
    Read-only scan of `../RAWCLICMaterials/` Excel workbooks to seed canonical
    alloy/material families and grades (never modifies `RAWCLICMaterials`).
    """
    if materials_dir is None or not materials_dir.is_dir():
        return []

    rows: list[dict] = []
    for path in sorted(materials_dir.glob('*.xlsx')):
        if path.name.startswith('~$'):
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', UserWarning)
                xl = pd.ExcelFile(path)
        except Exception:
            continue
        for sheet in xl.sheet_names:
            # Skip audit/check/description/meta sheets in RAWCLICMaterials.
            sheet_low = sheet.strip().lower()
            if any(skip in sheet_low for skip in (
                'report', 'check', 'summary', 'description', 'readme', 'read_me',
                'notes', 'meta', 'appendix', 'overview', 'sources', 'changelog',
            )):
                continue
            try:
                frame = xl.parse(sheet, nrows=200)
            except Exception:
                continue
            # Look for Grade / Material / Alloy columns if present.
            grade_cols = [c for c in frame.columns
                          if str(c).strip().lower() in (
                              'grade', 'material', 'alloy', 'materialkeylevel1',
                              'materialkeylevel2', 'materialkeylevel3',
                              'materialkeylevel4', 'materialkeylevel5')]
            file_rank, file_group, file_is_metal = classify_material(
                f'{path.stem} {sheet}', 'material')
            if not grade_cols:
                # Register the sheet family itself (e.g., ElectricalSteel, CastAl).
                rows.append({
                    'material_key': sheet,
                    'layer': 'material',
                    'priority_rank': file_rank,
                    'material_group': file_group,
                    'is_metal': file_is_metal,
                    'aliases': '',
                    'rawclic_materials_source': f'{path.name}:{sheet}',
                    'seen_in_cases': '',
                    'notes': 'Material family from RAWCLICMaterials (read-only reference)',
                })
                continue
            for col in grade_cols:
                layer = 'material'
                for val in sorted({
                    _cell_text(v) for v in frame[col].dropna().tolist()
                    if _cell_text(v)
                    and not _cell_text(v).startswith('(')
                    and _cell_text(v).lower() not in ('min', 'max', 'balance', 'nan', 'n/a')
                }):
                    # Prefer workbook/sheet metal family when the workbook is an alloy catalogue.
                    if file_is_metal:
                        rank, group, is_metal = file_rank, file_group, True
                    else:
                        rank, group, is_metal = classify_material(val, layer)
                    rows.append({
                        'material_key': val,
                        'layer': layer,
                        'priority_rank': rank,
                        'material_group': group,
                        'is_metal': is_metal,
                        'aliases': '',
                        'rawclic_materials_source': f'{path.name}:{sheet}',
                        'seen_in_cases': '',
                        'notes': f'Canonical grade from {path.name} [{sheet}]',
                    })
    return rows


def harvest_cases(
    case_folders: list[str | Path] | tuple[str | Path, ...] = DEFAULT_HARVEST_CASES,
    rawclic_materials_dir: Path | None = DEFAULT_RAWCLIC_MATERIALS,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Harvest processes, materials, and transfer coefficients from existing cases
    (and optionally read-only `../RAWCLICMaterials/`) into the three canonical
    database tables.
    """
    mat_records: dict[tuple[str, str], dict] = {}
    proc_records: dict[str, dict] = {}
    tc_rows: list[dict] = []

    # 1. Seed canonical materials from read-only RAWCLICMaterials first.
    for rec in _index_rawclic_materials(rawclic_materials_dir):
        key = (rec['material_key'], rec['layer'])
        if key not in mat_records:
            mat_records[key] = {
                **rec,
                '_sources': {rec['rawclic_materials_source']} if rec['rawclic_materials_source'] else set(),
                '_cases': set(),
            }
        elif rec['rawclic_materials_source']:
            mat_records[key]['_sources'].add(rec['rawclic_materials_source'])

    # 2. Harvest every listed case workbook.
    for folder_arg in case_folders:
        folder = Path(folder_arg)
        if not folder.is_absolute():
            folder = ROOT / folder
        case_name = folder.name
        if not case_tables.exists(str(folder), 'TCs'):
            continue

        processes = (case_tables.read(str(folder), 'processes')
                     if case_tables.exists(str(folder), 'processes')
                     else pd.DataFrame())

        # Map (Input_FlowID, Output_FlowID) -> (process, technology, keyed_at, role)
        edge_meta: dict[tuple[str, str], dict] = {}
        if not processes.empty:
            for _, prow in processes.iterrows():
                in_f = _cell_text(prow.get('Input_FlowID', ''))
                out_f = _cell_text(prow.get('Output_FlowID', ''))
                proc_name = _cell_text(prow.get('process', ''))
                tech_name = _cell_text(prow.get('technology', ''))
                keyed_at = _cell_text(prow.get('keyed_at', ''))
                role = _cell_text(prow.get('role', ''))
                edge_meta[(in_f, out_f)] = {
                    'process': proc_name,
                    'technology': tech_name,
                    'keyed_at': keyed_at,
                    'role': role,
                }
                pid = canonical_process_id(proc_name, tech_name)
                if pid not in proc_records:
                    proc_records[pid] = {
                        'process_id': pid,
                        'process': proc_name,
                        'technology': tech_name,
                        '_keyed_at': set(),
                        '_input_layers': set(),
                        '_roles': set(),
                        '_cases': set(),
                    }
                if keyed_at:
                    proc_records[pid]['_keyed_at'].add(keyed_at)
                if role:
                    proc_records[pid]['_roles'].add(role)
                proc_records[pid]['_cases'].add(case_name)

        # Read both TCs (current) and TCs_improved (improved), if present.
        periods = [('current', 'TCs')]
        if case_tables.exists(str(folder), 'TCs_improved'):
            periods.append(('improved', 'TCs_improved'))

        for period, table_name in periods:
            tcs = case_tables.read(str(folder), table_name)
            for _, row in tcs.iterrows():
                in_f = _cell_text(row.get('Input_FlowID', ''))
                out_f = _cell_text(row.get('Output_FlowID', ''))
                in_layer = _cell_text(row.get('Input_layer', ''))
                in_key = _cell_text(row.get('Input_layer_key', ''))
                tgt_layer = _cell_text(row.get('TC_target_layer', ''))
                tgt_key = _cell_text(row.get('TC_target_key', ''))

                meta = edge_meta.get((in_f, out_f), {})
                proc_name = _cell_text(row.get('process', '')) or meta.get('process', '')
                tech_name = _cell_text(row.get('technology', '')) or meta.get('technology', '')
                role = meta.get('role', '')
                pid = canonical_process_id(proc_name, tech_name)

                if pid not in proc_records:
                    proc_records[pid] = {
                        'process_id': pid,
                        'process': proc_name,
                        'technology': tech_name,
                        '_keyed_at': set(),
                        '_input_layers': set(),
                        '_roles': set(),
                        '_cases': set(),
                    }
                if tgt_layer:
                    proc_records[pid]['_keyed_at'].add(tgt_layer)
                if in_layer:
                    proc_records[pid]['_input_layers'].add(in_layer)
                if role:
                    proc_records[pid]['_roles'].add(role)
                proc_records[pid]['_cases'].add(case_name)

                # Register target resource (and input resource) in materials registry.
                for rkey, rlayer in ((tgt_key, tgt_layer), (in_key, in_layer)):
                    if not rkey or '*' in rkey or rlayer not in ('component', 'material', 'element'):
                        continue
                    mk = (rkey, rlayer)
                    if mk not in mat_records:
                        rank, group, is_metal = classify_material(rkey, rlayer)
                        mat_records[mk] = {
                            'material_key': rkey,
                            'layer': rlayer,
                            'priority_rank': rank,
                            'material_group': group,
                            'is_metal': is_metal,
                            'aliases': '',
                            'rawclic_materials_source': '',
                            'seen_in_cases': '',
                            'notes': '',
                            '_sources': set(),
                            '_cases': set(),
                        }
                    mat_records[mk]['_cases'].add(case_name)

                val = _to_float(row.get('value', ''))
                vmin = _to_float(row.get('value_min', ''))
                vmax = _to_float(row.get('value_max', ''))
                if val is not None and vmin is None:
                    vmin = val
                if val is not None and vmax is None:
                    vmax = val
                source_txt = _cell_text(row.get('source', ''))
                variant_txt = _cell_text(row.get('variant', ''))
                status = classify_status(source_txt, val, vmin, vmax, target_key=tgt_key)

                # Guard physical bounds on harvested values: flag any fault loudly.
                for bound_name, bound_val in (('value_min', vmin), ('value', val), ('value_max', vmax)):
                    if bound_val is not None and not (0.0 - 1e-12 <= bound_val <= 1.0 + 1e-12):
                        raise ValueError(
                            f'{case_name} [{table_name}]: {bound_name}={bound_val} outside [0, 1] '
                            f'for {in_f}->{out_f} ({tgt_key})'
                        )
                if vmin is not None and val is not None and vmax is not None:
                    if vmin > val + 1e-12 or val > vmax + 1e-12:
                        raise ValueError(
                            f'{case_name} [{table_name}]: bounds out of order '
                            f'({vmin}, {val}, {vmax}) for {in_f}->{out_f} ({tgt_key})'
                        )

                tc_rows.append({
                    'tc_id': '',
                    'process_id': pid,
                    'process': proc_name,
                    'technology': tech_name,
                    'input_layer': in_layer,
                    'input_key': in_key,
                    'target_layer': tgt_layer,
                    'target_key': tgt_key,
                    'output_role': role,
                    'output_stream': canonical_stream_name(out_f, role),
                    'period': period,
                    'variant': variant_txt,
                    'value_min': '' if vmin is None else vmin,
                    'value': '' if val is None else val,
                    'value_max': '' if vmax is None else vmax,
                    'status': status,
                    'source': source_txt,
                    'origin_case': case_name,
                    'origin_input_flow': in_f,
                    'origin_output_flow': out_f,
                })

    # 3. Assemble materials DataFrame (metals & alloys first, non-metals last).
    mat_list = []
    for rec in mat_records.values():
        mat_list.append({
            'material_key': rec['material_key'],
            'layer': rec['layer'],
            'priority_rank': int(rec['priority_rank']),
            'material_group': rec['material_group'],
            'is_metal': bool(rec['is_metal']),
            'aliases': rec['aliases'],
            'rawclic_materials_source': '; '.join(sorted(rec['_sources'])),
            'seen_in_cases': '; '.join(sorted(rec['_cases'])),
            'notes': rec['notes'],
        })
    materials_df = (
        pd.DataFrame(mat_list, columns=MATERIAL_COLUMNS)
        .sort_values(['priority_rank', 'material_group', 'layer', 'material_key'])
        .reset_index(drop=True)
    )

    # 4. Assemble processes DataFrame.
    proc_list = []
    for rec in proc_records.values():
        proc_list.append({
            'process_id': rec['process_id'],
            'process': rec['process'],
            'technology': rec['technology'],
            'default_keyed_at': '; '.join(sorted(rec['_keyed_at'])),
            'default_input_layer': '; '.join(sorted(rec['_input_layers'])),
            'output_roles': '; '.join(sorted(rec['_roles'])),
            'seen_in_cases': '; '.join(sorted(rec['_cases'])),
            'notes': '',
        })
    processes_df = (
        pd.DataFrame(proc_list, columns=PROCESS_COLUMNS)
        .sort_values(['process', 'technology', 'process_id'])
        .reset_index(drop=True)
    )

    # 5. Assemble transfer_coefficients DataFrame, deduplicating identical rows
    #    that come from multiple cases while keeping distinct origin cases noted,
    #    and sorting metals first!
    tcs_raw = pd.DataFrame(tc_rows, columns=TC_DB_COLUMNS)
    if not tcs_raw.empty:
        dedup_cols = [
            'process_id', 'input_layer', 'input_key', 'target_layer', 'target_key',
            'output_role', 'output_stream', 'period', 'variant',
            'value_min', 'value', 'value_max', 'status', 'source',
        ]
        # Aggregate origin_case / flows when identical coefficients appear in >1 case.
        grouped_rows = []
        for _, grp in tcs_raw.groupby(dedup_cols, dropna=False, sort=False):
            first = grp.iloc[0].to_dict()
            first['origin_case'] = '; '.join(sorted({str(v) for v in grp['origin_case'] if v}))
            first['origin_input_flow'] = '; '.join(sorted({str(v) for v in grp['origin_input_flow'] if v}))
            first['origin_output_flow'] = '; '.join(sorted({str(v) for v in grp['origin_output_flow'] if v}))
            grouped_rows.append(first)
        tcs_df = pd.DataFrame(grouped_rows, columns=TC_DB_COLUMNS)
        ranks = [classify_material(k, l)[0] for k, l in zip(tcs_df['target_key'], tcs_df['target_layer'])]
        tcs_df = tcs_df.assign(_rank=ranks).sort_values([
            '_rank', 'target_key', 'process_id', 'period', 'variant',
            'input_layer', 'input_key', 'output_role', 'output_stream',
        ]).drop(columns=['_rank']).reset_index(drop=True)
        tcs_df['tc_id'] = [f'TC_{i + 1:04d}' for i in range(len(tcs_df))]
    else:
        tcs_df = pd.DataFrame(columns=TC_DB_COLUMNS)

    return materials_df, processes_df, tcs_df


def _write_excel_database(xlsx_path: Path, materials: pd.DataFrame,
                          processes: pd.DataFrame, tcs: pd.DataFrame) -> None:
    """Write a clean, formatted Excel view alongside the canonical CSV tables."""
    wb = openpyxl.Workbook()
    readme = wb.active
    readme.title = 'read_me'
    readme_lines = [
        'RAWCLIC Recovery Model — Common Process, Material & Transfer Coefficient Database',
        '',
        'Canonical tables (mirrored in CSV files in the same folder for git diffing):',
        '  materials              Canonical materials, alloys, and elements (metals first; non-metals last).',
        '  processes              Canonical recovery processes and technologies.',
        '  transfer_coefficients  Transfer coefficients (current & improved, min/mode/max, provenance & status).',
        '',
        'Status labels in transfer_coefficients:',
        '  measured     Direct plant/teardown measurement.',
        '  literature   Published peer-reviewed or technical report coefficient.',
        '  estimated    Explicitly assumed/estimated value with uncertainty range.',
        '  rule_fixed   Deterministic structural rule (e.g., unspecified `rest` -> loss = 1.0).',
        '  placeholder  Temporary placeholder — NEVER auto-filled into new cases by default.',
        '',
        'Workflow:',
        '  1. Rebuild/sync database from cases:  ./.venv/bin/python tools/build_recovery_db.py',
        '  2. Fill any product case from DB:     ./.venv/bin/python tools/fill_case_from_db.py <case_folder>',
    ]
    title_font = Font(name='Calibri', size=12, bold=True)
    body_font = Font(name='Calibri', size=10)
    for idx, line in enumerate(readme_lines, start=1):
        cell = readme.cell(row=idx, column=1, value=line)
        cell.font = title_font if idx == 1 else body_font
    readme.column_dimensions['A'].width = 105

    header_fill = PatternFill('solid', fgColor='1F4E79')
    header_font = Font(name='Calibri', size=10, bold=True, color='FFFFFF')
    placeholder_fill = PatternFill('solid', fgColor='FFF2CC')
    nonmetal_fill = PatternFill('solid', fgColor='F2F2F2')

    sheets = [
        ('materials', materials),
        ('processes', processes),
        ('transfer_coefficients', tcs),
    ]
    for sheet_name, df in sheets:
        ws = wb.create_sheet(sheet_name)
        ws.freeze_panes = 'A2'
        for col_idx, col_name in enumerate(df.columns, start=1):
            cell = ws.cell(row=1, column=col_idx, value=col_name)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='left', vertical='center')

        status_col = list(df.columns).index('status') + 1 if 'status' in df.columns else None
        is_metal_col = list(df.columns).index('is_metal') + 1 if 'is_metal' in df.columns else None

        for row_idx, record in enumerate(df.itertuples(index=False, name=None), start=2):
            row_fill = None
            if status_col and record[status_col - 1] == 'placeholder':
                row_fill = placeholder_fill
            elif is_metal_col and not record[is_metal_col - 1]:
                row_fill = nonmetal_fill
            for col_idx, val in enumerate(record, start=1):
                cell = ws.cell(row=row_idx, column=col_idx, value=val)
                cell.font = body_font
                if row_fill is not None:
                    cell.fill = row_fill

        # Practical column widths capped for readability.
        for col_idx, col_name in enumerate(df.columns, start=1):
            col_letter = openpyxl.utils.get_column_letter(col_idx)
            sample_len = max([len(str(col_name))] + [len(str(v)) for v in df[col_name].head(80)])
            ws.column_dimensions[col_letter].width = min(max(sample_len + 3, 10), 48)

    # Atomic save via temporary file in the same directory.
    handle = tempfile.NamedTemporaryFile(
        dir=str(xlsx_path.parent), prefix='.recovery_db-', suffix='.xlsx', delete=False)
    handle.close()
    try:
        wb.save(handle.name)
        os.replace(handle.name, xlsx_path)
    except Exception:
        Path(handle.name).unlink(missing_ok=True)
        raise


def write_database(db_dir: str | Path, materials: pd.DataFrame,
                   processes: pd.DataFrame, tcs: pd.DataFrame) -> Path:
    """Write the canonical CSV tables and synchronized Excel workbook."""
    target = Path(db_dir)
    target.mkdir(parents=True, exist_ok=True)
    materials[MATERIAL_COLUMNS].to_csv(target / 'materials.csv', index=False)
    processes[PROCESS_COLUMNS].to_csv(target / 'processes.csv', index=False)
    tcs[TC_DB_COLUMNS].to_csv(target / 'transfer_coefficients.csv', index=False)
    xlsx_path = target / 'recovery_database.xlsx'
    _write_excel_database(xlsx_path, materials[MATERIAL_COLUMNS],
                          processes[PROCESS_COLUMNS], tcs[TC_DB_COLUMNS])
    return xlsx_path


def read_database(db_dir: str | Path = DEFAULT_DB_DIR) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Read the canonical database CSV tables (falls back to `.xlsx` if CSVs are absent)."""
    target = Path(db_dir)
    read_kw = dict(dtype=str, keep_default_na=False, na_values=[])
    if (target / 'transfer_coefficients.csv').exists():
        materials = pd.read_csv(target / 'materials.csv', **read_kw)
        processes = pd.read_csv(target / 'processes.csv', **read_kw)
        tcs = pd.read_csv(target / 'transfer_coefficients.csv', **read_kw)
    elif (target / 'recovery_database.xlsx').exists():
        xlsx = target / 'recovery_database.xlsx'
        materials = pd.read_excel(xlsx, sheet_name='materials', dtype=str).fillna('')
        processes = pd.read_excel(xlsx, sheet_name='processes', dtype=str).fillna('')
        tcs = pd.read_excel(xlsx, sheet_name='transfer_coefficients', dtype=str).fillna('')
    else:
        raise FileNotFoundError(
            f'No recovery database found in {target}. '
            f'Run `./.venv/bin/python tools/build_recovery_db.py` first.'
        )
    return materials, processes, tcs


@dataclass
class FillReport:
    """Summary returned by `fill_case_from_db` for transparent auditing."""
    case_folder: str
    period_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    ambiguous: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unbalanced_groups: list[str] = field(default_factory=list)


def _build_alias_map(materials: pd.DataFrame) -> dict[str, str]:
    """Map lowercase material keys and aliases to their canonical `material_key`."""
    mapping: dict[str, str] = {}
    if materials.empty:
        return mapping
    for _, row in materials.iterrows():
        canonical = _cell_text(row.get('material_key', ''))
        if not canonical:
            continue
        mapping[canonical.lower()] = canonical
        for alias in _cell_text(row.get('aliases', '')).split(';'):
            alias_clean = alias.strip().lower()
            if alias_clean:
                mapping[alias_clean] = canonical
    return mapping


def _unique_candidate(candidates: pd.DataFrame) -> tuple[str, dict | None]:
    """
    Return `('match', row_dict)` if candidates agree on one (min, mode, max),
    `('none', None)` if empty, or `('ambiguous', None)` if multiple conflicting
    numeric entries exist.
    """
    if candidates.empty:
        return 'none', None
    numeric_sig = candidates[['value_min', 'value', 'value_max']].drop_duplicates()
    if len(numeric_sig) == 1:
        return 'match', candidates.iloc[0].to_dict()
    return 'ambiguous', None


def _lookup_tc(
    db_tcs: pd.DataFrame,
    *,
    process_id: str,
    input_layer: str,
    input_key: str,
    target_layer: str,
    target_key: str,
    output_role: str,
    output_stream: str,
    period: str,
    variant: str,
) -> tuple[str, str, dict | None]:
    """
    Strict 3-level lookup cascade (never guesses across conflicting values):
      1. Exact match on process_id, input/target layer & keys, role, stream, period, variant.
      2. Process + target layer/key + role + stream (independent of component/input_key).
      3. Process + target layer/key + role (when output flow name differs across products).
    Returns `(status, match_level, row_dict_or_None)`.
    """
    base = db_tcs[
        (db_tcs['process_id'] == process_id)
        & (db_tcs['target_layer'] == target_layer)
        & (db_tcs['target_key'].str.lower() == target_key.lower())
        & (db_tcs['period'] == period)
    ]
    if variant:
        var_sub = base[(base['variant'] == variant) | (base['variant'] == '')]
        # Prefer exact variant match over un-varianted fallback.
        exact_var = base[base['variant'] == variant]
        base = exact_var if not exact_var.empty else var_sub
    else:
        unvar = base[base['variant'] == '']
        base = unvar if not unvar.empty else base

    if base.empty:
        return 'none', '', None

    # Level 1: exact (including input_layer, input_key, role, stream)
    lvl1 = base[
        (base['input_layer'] == input_layer)
        & (base['input_key'].str.lower() == input_key.lower())
        & (base['output_stream'] == output_stream)
    ]
    if output_role:
        lvl1_role = lvl1[lvl1['output_role'] == output_role]
        if not lvl1_role.empty:
            lvl1 = lvl1_role
    st, rec = _unique_candidate(lvl1)
    if st != 'none':
        return st, 'L1_exact', rec

    # Level 2: target resource + output_stream + output_role (any parent/input_key)
    lvl2 = base[base['output_stream'] == output_stream]
    if output_role:
        lvl2_role = lvl2[lvl2['output_role'] == output_role]
        if not lvl2_role.empty:
            lvl2 = lvl2_role
    st, rec = _unique_candidate(lvl2)
    if st != 'none':
        return st, 'L2_stream', rec

    # Level 3: target resource + output_role (flow name differs across products)
    if output_role:
        lvl3 = base[base['output_role'] == output_role]
        st, rec = _unique_candidate(lvl3)
        if st != 'none':
            return st, 'L3_role', rec

    return 'none', '', None


def fill_case_from_db(
    case_folder: str | Path,
    db_dir: str | Path = DEFAULT_DB_DIR,
    *,
    overwrite: bool = False,
    include_placeholders: bool = False,
    variant: str = '',
    dry_run: bool = False,
) -> FillReport:
    """
    Fill blank TC rows in `<case_folder>/input_data/case.xlsx` (`TCs` and
    `TCs_improved`) from the common database, preserving manual overrides and
    standardising sheet column order.
    """
    folder = Path(case_folder)
    xlsx = folder / 'input_data' / 'case.xlsx'
    if not xlsx.exists():
        raise FileNotFoundError(f'No case.xlsx found at {xlsx}')

    materials, _, db_tcs = read_database(db_dir)
    if not include_placeholders and not db_tcs.empty:
        db_tcs = db_tcs[db_tcs['status'].isin(('measured', 'literature', 'estimated', 'rule_fixed'))].copy()
    alias_map = _build_alias_map(materials)

    # Read case processes for flow roles and process/technology fallback.
    processes = (case_tables.read(str(folder), 'processes')
                 if case_tables.exists(str(folder), 'processes')
                 else pd.DataFrame())
    edge_meta: dict[tuple[str, str], dict] = {}
    if not processes.empty:
        for _, prow in processes.iterrows():
            edge_meta[(_cell_text(prow.get('Input_FlowID', '')),
                       _cell_text(prow.get('Output_FlowID', '')))] = {
                'process': _cell_text(prow.get('process', '')),
                'technology': _cell_text(prow.get('technology', '')),
                'role': _cell_text(prow.get('role', '')),
            }

    report = FillReport(case_folder=str(folder))
    updated_sheets: dict[str, pd.DataFrame] = {}

    for period, sheet_name in (('current', 'TCs'), ('improved', 'TCs_improved')):
        if not case_tables.exists(str(folder), sheet_name):
            continue
        df = case_tables.read(str(folder), sheet_name).copy()
        # Standardise column set and order (keeping any extra columns such as variant/is_residual).
        for col in STANDARD_TC_COLUMNS:
            if col not in df.columns:
                df[col] = ''
        extra_cols = [c for c in df.columns if c not in STANDARD_TC_COLUMNS]
        # Cast to object so pandas 3 allows assigning mixed strings/floats cleanly
        # whether the sheet started all-blank or all-numeric.
        df = df[STANDARD_TC_COLUMNS + extra_cols].astype(object)

        counts = {'kept': 0, 'filled_L1': 0, 'filled_L2': 0, 'filled_L3': 0,
                  'ambiguous': 0, 'missing': 0}

        for idx, row in df.iterrows():
            existing_val = _cell_text(row.get('value', ''))
            if existing_val and not overwrite:
                counts['kept'] += 1
                continue

            in_f = _cell_text(row.get('Input_FlowID', ''))
            out_f = _cell_text(row.get('Output_FlowID', ''))
            in_layer = _cell_text(row.get('Input_layer', ''))
            in_key_raw = _cell_text(row.get('Input_layer_key', ''))
            tgt_layer = _cell_text(row.get('TC_target_layer', ''))
            tgt_key_raw = _cell_text(row.get('TC_target_key', ''))
            in_key = alias_map.get(in_key_raw.lower(), in_key_raw)
            tgt_key = alias_map.get(tgt_key_raw.lower(), tgt_key_raw)

            meta = edge_meta.get((in_f, out_f), {})
            proc_name = _cell_text(row.get('process', '')) or meta.get('process', '')
            tech_name = _cell_text(row.get('technology', '')) or meta.get('technology', '')
            role = meta.get('role', '')
            pid = canonical_process_id(proc_name, tech_name)
            stream = canonical_stream_name(out_f, role)
            row_variant = variant or _cell_text(row.get('variant', ''))

            status, level, matched = _lookup_tc(
                db_tcs,
                process_id=pid,
                input_layer=in_layer,
                input_key=in_key,
                target_layer=tgt_layer,
                target_key=tgt_key,
                output_role=role,
                output_stream=stream,
                period=period,
                variant=row_variant,
            )

            label = f'{sheet_name}: {in_f}->{out_f} ({proc_name}/{tech_name}, {tgt_key})'
            if status == 'match' and matched is not None:
                df.at[idx, 'value_min'] = matched['value_min']
                df.at[idx, 'value'] = matched['value']
                df.at[idx, 'value_max'] = matched['value_max']
                df.at[idx, 'process'] = proc_name
                df.at[idx, 'technology'] = tech_name
                db_src = _cell_text(matched.get('source', ''))
                tc_id = _cell_text(matched.get('tc_id', ''))
                df.at[idx, 'source'] = f'[{tc_id}] {db_src}' if tc_id and db_src else (tc_id or db_src)
                counts[f'filled_{level.split("_")[0]}'] += 1
            elif status == 'ambiguous':
                counts['ambiguous'] += 1
                report.ambiguous.append(label)
            else:
                counts['missing'] += 1
                report.missing.append(label)

        # Check group sum-to-1 on filled numeric groups (tolerance 1e-6).
        group_cols = ['Input_FlowID', 'Input_layer', 'Input_layer_key', 'TC_target_layer', 'TC_target_key']
        if 'variant' in df.columns:
            group_cols = group_cols + ['variant']
        vals = pd.to_numeric(df['value'], errors='coerce')
        for gkey, gidx in df.groupby(group_cols, dropna=False).groups.items():
            sub_vals = vals.loc[gidx]
            if sub_vals.notna().all() and len(sub_vals):
                total = float(sub_vals.sum())
                if abs(total - 1.0) > 1e-6:
                    report.unbalanced_groups.append(
                        f'{sheet_name}: {" / ".join(str(x) for x in gkey if x)} sums to {total:.6f}'
                    )

        report.period_counts[sheet_name] = counts
        updated_sheets[sheet_name] = df

    if not dry_run and updated_sheets:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            book = openpyxl.load_workbook(xlsx)
        for sheet_name, df in updated_sheets.items():
            if sheet_name in book.sheetnames:
                pos = book.sheetnames.index(sheet_name)
                del book[sheet_name]
                ws = book.create_sheet(sheet_name, pos)
            else:
                ws = book.create_sheet(sheet_name)
            ws.freeze_panes = 'A2'
            for c_idx, col_name in enumerate(df.columns, start=1):
                ws.cell(row=1, column=c_idx, value=col_name)
            num_cols = {'value_min', 'value', 'value_max'}
            for r_idx, record in enumerate(df.itertuples(index=False, name=None), start=2):
                for c_idx, (col_name, val) in enumerate(zip(df.columns, record), start=1):
                    out_val = _to_float(val) if col_name in num_cols else val
                    ws.cell(row=r_idx, column=c_idx, value='' if out_val is None else out_val)

        handle = tempfile.NamedTemporaryFile(
            dir=str(xlsx.parent), prefix='.case-', suffix='.xlsx', delete=False)
        handle.close()
        try:
            book.save(handle.name)
            os.replace(handle.name, xlsx)
        except Exception:
            Path(handle.name).unlink(missing_ok=True)
            raise

    return report
