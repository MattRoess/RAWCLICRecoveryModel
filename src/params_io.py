"""
src/params_io.py
================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Reads and writes `params.xlsx` (the non-coder Excel control panel) and
generates `documentation/PARAMETER_REFERENCE.md`.

Non-coder workflow:
  1. Open `params.xlsx`, edit only the light-blue `value` cells on the
     `parameters` sheet (use the dropdowns for `run.study`, `run.working_unit`,
     `figures.theme`, etc.), and save.
  2. Run `00_parameters.py` (validates your choices and refreshes `params.xlsx`
     and `documentation/PARAMETER_REFERENCE.md`), then run `01` -> `02` ->
     `03` -> `04` (-> `05`).

When `params.xlsx` is missing (e.g., fresh clone before `00_parameters.py`),
`src/params_schema.py` defaults apply automatically.
"""
from __future__ import annotations

import json
import os
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

import pandas as pd

from src.params_schema import Params, flatten

PARAMS_FILE = 'params.xlsx'
SHEET = 'parameters'
QUICK_START_SHEET = 'Quick_Start'
LISTS_SHEET = '_lists'

# Keys rendered with Excel dropdown menus (key -> list of allowed values).
# `run.study` choices are populated dynamically from `studies.csv` (+ local overlay).
_STATIC_DROPDOWNS: dict[str, tuple[str, ...]] = {
    'run.engine': ('optimized', 'LA'),
    'run.working_unit': ('g', 'kg', 't', 'Mg', 'kt', 'Mt'),
    'run.draw_structure': ('True', 'False'),
    'monte_carlo.enabled': ('True', 'False'),
    'monte_carlo.sum_to_one': ('condition', 'normalise', 'none'),
    'figures.png': ('True', 'False'),
    'figures.svg': ('True', 'False'),
    'figures.pdf': ('True', 'False'),
    'figures.theme': ('light', 'dark'),
    'figures.element_figures': ('True', 'False'),
    'figures.metal_wheel': ('True', 'False'),
    'figures.sankey_nodes': ('process', 'flow'),
    'figures.sankey_split': ('component_material', 'material', 'component', 'element', 'metal_wheel', 'none'),
    'figures.sankey_flow_labels': ('True', 'False'),
}

_FORMAT_HINTS: dict[str, str] = {
    'run.study': 'Dropdown from studies.csv (blank = use data_folder directly)',
    'run.data_folder': 'Folder path(s) separated by semicolons (;)',
    'run.scenario': 'Blank = all scenarios, or single scenario name',
    'run.years': "Blank = all, '2030', '2020-2070', or '2020-2070, 5'",
    'run.engine': 'Dropdown: optimized | LA',
    'run.variants': "key=value pairs separated by ';' (e.g. tc_set=own)",
    'run.working_unit': 'Dropdown: g | kg | t | Mg | kt | Mt',
    'run.draw_structure': 'Dropdown: True | False',
    'data.draws': 'Positive integer (e.g. 10000 for checks, 200000 for publication)',
    'monte_carlo.seed': 'Non-negative integer seed (0 = reproducible default)',
    'monte_carlo.chunk': '0 = automatic sizing from memory_budget_gb',
    'monte_carlo.memory_budget_gb': 'Positive number in GB (e.g. 8.0)',
    'monte_carlo.sum_to_one': 'Dropdown: condition | normalise | none',
    'figures.dpi': 'Integer DPI (e.g. 200 or 300)',
    'figures.theme': 'Dropdown: light | dark',
    'figures.metal_wheel': 'Dropdown: True | False (radial UNEP Metal Wheel chart)',
    'figures.resources': 'Blank = all/study default, or semicolon/JSON list',
    'figures.sankey_nodes': 'Dropdown: process | flow',
    'figures.sankey_split': 'Dropdown: component_material | material | component | element | metal_wheel | none',
    'figures.sankey_detail': "Blank = none, or list e.g. 'material; component'",
    'figures.sankey_components_after': "Blank = auto-detect, process number (e.g. '2'), or 'none'",
    'figures.sankey_by_component': "Blank = auto-detect, numbers (e.g. '3, 4'), or 'none'",
    'figures.sankey_flow_labels': 'Dropdown: True | False (mid-ribbon stream names on major flows)',
    'combine.cases': 'JSON list or semicolon-separated case folders',
    'combine.resources': 'Blank / {} = auto from materials.csv, or JSON object',
}


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _parse_bool(raw: Any, key: str) -> bool:
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ('true', '1', 'yes', 'y'):
        return True
    if text in ('false', '0', 'no', 'n'):
        return False
    raise ValueError(f"{key} must be True or False, got {raw!r}.")


def _parse_tuple(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple)):
        return tuple(str(x).strip() for x in raw if str(x).strip())
    text = str(raw).strip()
    if not text or text == '[]':
        return ()
    if text.startswith('['):
        parsed = json.loads(text)
        return tuple(str(x).strip() for x in parsed if str(x).strip())
    sep = ';' if ';' in text else ','
    return tuple(part.strip() for part in text.split(sep) if part.strip())


def _parse_dict(raw: Any, key: str) -> dict[str, tuple[str, ...]]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {str(k): tuple(v) if isinstance(v, (list, tuple)) else (str(v),)
                for k, v in raw.items()}
    text = str(raw).strip()
    if not text or text == '{}':
        return {}
    try:
        parsed = json.loads(text)
    except Exception as exc:
        raise ValueError(f'{key} must be a valid JSON object (or {{}}), got {raw!r}.') from exc
    if not isinstance(parsed, dict):
        raise ValueError(f'{key} must be a JSON object, got {raw!r}.')
    return {
        str(k): (tuple(str(x) for x in v) if isinstance(v, (list, tuple)) else (str(v),))
        for k, v in parsed.items()
    }


def _coerce_value(default_val: Any, raw: Any, key: str) -> Any:
    if isinstance(default_val, bool):
        return _parse_bool(raw, key)
    if isinstance(default_val, int):
        if raw is None or str(raw).strip() == '':
            return default_val
        try:
            return int(float(str(raw).strip()))
        except ValueError as exc:
            raise ValueError(f'{key} must be a whole number, got {raw!r}.') from exc
    if isinstance(default_val, float):
        if raw is None or str(raw).strip() == '':
            return default_val
        try:
            return float(str(raw).strip())
        except ValueError as exc:
            raise ValueError(f'{key} must be a number, got {raw!r}.') from exc
    if isinstance(default_val, tuple):
        return _parse_tuple(raw)
    if isinstance(default_val, dict):
        return _parse_dict(raw, key)
    if raw is None:
        return ''
    return str(raw).strip()


def load_overrides(params: Params, path: str | Path = PARAMS_FILE) -> Params:
    """
    Read user-edited values from `params.xlsx` (`parameters` sheet) and apply
    them onto `params`. Returns `params` unchanged if `params.xlsx` is absent.
    """
    target = Path(path)
    if not target.is_absolute():
        target = _repo_root() / target
    if not target.is_file():
        return params

    try:
        frame = pd.read_excel(target, sheet_name=SHEET, dtype=str, keep_default_na=False)
    except Exception:
        return params

    if 'key' not in frame.columns or 'value' not in frame.columns:
        return params

    from src.params_schema import ParameterError

    errors: list[str] = []
    for _, row in frame.iterrows():
        key = str(row.get('key', '')).strip()
        if not key or '.' not in key:
            continue
        section_name, _, field_name = key.partition('.')
        section = getattr(params, section_name, None)
        if section is None or not hasattr(section, field_name):
            continue
        default_val = getattr(section, field_name)
        raw = row.get('value', '')
        try:
            coerced = _coerce_value(default_val, raw, key)
            setattr(section, field_name, coerced)
        except ValueError as err:
            errors.append(str(err))

    if errors:
        raise ParameterError(
            f'There is a problem with your entries in {target.name}:\n\n'
            + '\n'.join(f'  - {e}' for e in errors)
            + f'\n\nOpen {target.name}, fix the highlighted value, save, and run again.'
        )
    return params


def _available_studies_table() -> pd.DataFrame:
    from src.recovery_db import DEFAULT_DB_DIR, read_studies

    public_only = os.environ.get('RECOVERY_PUBLIC_ONLY', '').strip() in ('1', 'true', 'yes')
    local_db = None if public_only else (_repo_root() / 'data' / 'raw' / 'database_local')
    df = read_studies(
        db_dir=DEFAULT_DB_DIR,
        local_db=local_db if (local_db is not None and local_db.is_dir()) else None,
    )
    if df.empty:
        return pd.DataFrame(columns=['study_id', 'data_folder', 'years', 'resources', 'description'])
    cols = [c for c in ('study_id', 'data_folder', 'years', 'resources', 'description') if c in df.columns]
    return df[cols].copy()


def save(params: Params, path: str | Path = PARAMS_FILE) -> pd.DataFrame:
    """
    Write `params.xlsx` as a clean, non-coder control panel with:
      - `Quick_Start`: plain-English 3-step guide + available studies table
      - `parameters`: editable blue `value` column + Excel dropdown validations
      - `_lists` (hidden): dropdown source lists
    """
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    rows = []
    for name, description, key, value in flatten(params):
        section = key.split('.')[0]
        hint = _FORMAT_HINTS.get(key, '')
        rows.append({
            'section': section,
            'name': name,
            'key': key,
            'value': value,
            'allowed / format': hint,
            'description': description,
        })
    frame = pd.DataFrame(rows)
    studies_df = _available_studies_table()

    # Build dropdown map (including dynamic study_id values)
    dropdowns = dict(_STATIC_DROPDOWNS)
    study_ids = tuple(studies_df['study_id'].astype(str).tolist()) if not studies_df.empty else ()
    dropdowns['run.study'] = ('',) + study_ids

    with pd.ExcelWriter(path, engine='openpyxl') as writer:
        # 1. Quick_Start guide sheet
        wb = writer.book
        qs = wb.create_sheet(title=QUICK_START_SHEET)
        # 2. Parameters table sheet
        frame.to_excel(writer, sheet_name=SHEET, index=False)
        ws = writer.sheets[SHEET]
        # 3. Hidden _lists sheet for dropdowns
        ls = wb.create_sheet(title=LISTS_SHEET)
        ls.sheet_state = 'hidden'

        # Styles (USWDS Grade 60 blue header + light-blue editable input cells)
        header_fill = PatternFill('solid', fgColor='005EA2')
        header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
        title_font = Font(name='Calibri', size=14, bold=True, color='111111')
        sub_font = Font(name='Calibri', size=11, bold=True, color='005EA2')
        body_font = Font(name='Calibri', size=10, color='111111')
        edit_fill = PatternFill('solid', fgColor='E8F2FA')
        edit_font = Font(name='Calibri', size=10, bold=True, color='003E6B')
        section_fill = PatternFill('solid', fgColor='F3F4F6')
        thin = Side(style='thin', color='C5CFD9')
        cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)

        # Format `Quick_Start`
        qs['A1'] = 'RAWCLICRecoveryModel — Quick Start Control Panel'
        qs['A1'].font = title_font
        qs['A2'] = 'No coding needed. Edit ONLY the light-blue "value" cells on the `parameters` tab, save, and press Run in order.'
        qs['A2'].font = body_font

        steps = [
            ('Step 1 — Pick your study & settings',
             'Open the `parameters` tab. Choose a study from the `run.study` dropdown (or leave it blank and set `run.data_folder`), '
             'adjust `run.years` and `data.draws` (e.g. 10,000 for checks, 200,000 for publication), then save `params.xlsx`.'),
            ('Step 2 — Run the numbered scripts in order',
             '00_parameters.py -> 01_database_and_translations.py -> 02_check_inputs.py -> 03_run_model.py -> 04_run_monte_carlo.py -> 05_combine_cases.py (optional).'),
            ('Step 3 — Read your results',
             'Open `<case>/output_data/recovery_results.xlsx` (Overview, Recovered, Material fate, Sensitivity (GSA)) and `figures/<case>/`.'),
            ('Confidentiality note',
             'Keep unpublished datasets inside gitignored `data/raw/<case>/` and private study/translation rows inside `data/raw/database_local/`.'),
        ]
        row_cursor = 4
        for heading, text in steps:
            qs.cell(row_cursor, 1, heading).font = sub_font
            qs.cell(row_cursor, 2, text).font = body_font
            qs.cell(row_cursor, 2).alignment = Alignment(wrap_text=True, vertical='top')
            row_cursor += 1

        row_cursor += 1
        qs.cell(row_cursor, 1, 'Colour legend').font = sub_font
        row_cursor += 1
        leg_edit = qs.cell(row_cursor, 1, 'Light blue cell = editable setting')
        leg_edit.fill = edit_fill
        leg_edit.font = edit_font
        leg_edit.border = cell_border
        qs.cell(row_cursor, 2, 'Safe for users to change on the `parameters` tab.').font = body_font
        row_cursor += 1
        leg_ro = qs.cell(row_cursor, 1, 'White / grey cell = reference info')
        leg_ro.fill = section_fill
        leg_ro.font = body_font
        leg_ro.border = cell_border
        qs.cell(row_cursor, 2, 'Key name, allowed format, and plain-English explanation (do not rename keys).').font = body_font

        row_cursor += 2
        qs.cell(row_cursor, 1, 'Available studies (from data/database/studies.csv + optional local overlay)').font = sub_font
        row_cursor += 1
        for col_i, col_name in enumerate(studies_df.columns, start=1):
            c = qs.cell(row_cursor, col_i, col_name)
            c.fill = header_fill
            c.font = header_font
            c.border = cell_border
        row_cursor += 1
        for _, srow in studies_df.iterrows():
            for col_i, col_name in enumerate(studies_df.columns, start=1):
                c = qs.cell(row_cursor, col_i, str(srow[col_name]))
                c.font = body_font
                c.border = cell_border
                c.alignment = Alignment(wrap_text=True, vertical='top')
            row_cursor += 1

        qs.column_dimensions['A'].width = 36
        qs.column_dimensions['B'].width = 72
        qs.column_dimensions['C'].width = 18
        qs.column_dimensions['D'].width = 42
        qs.column_dimensions['E'].width = 56

        # Format `parameters` sheet
        for col_i in range(1, 7):
            cell = ws.cell(1, col_i)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(vertical='center')
            cell.border = cell_border
        ws.row_dimensions[1].height = 24

        # Populate `_lists` & attach Excel dropdowns
        list_col_map: dict[str, tuple[str, int]] = {}
        for idx, (d_key, choices) in enumerate(dropdowns.items(), start=1):
            col_letter = get_column_letter(idx)
            ls.cell(1, idx, d_key)
            for r_i, val in enumerate(choices, start=2):
                ls.cell(r_i, idx, val)
            list_col_map[d_key] = (col_letter, len(choices) + 1)

        for r_idx, row in frame.iterrows():
            excel_r = r_idx + 2
            key = str(row['key'])
            for col_i in range(1, 7):
                c = ws.cell(excel_r, col_i)
                c.border = cell_border
                if col_i == 4:  # Editable `value` column
                    c.fill = edit_fill
                    c.font = edit_font
                    c.alignment = Alignment(vertical='center', wrap_text=True)
                else:
                    c.font = body_font
                    if col_i == 1:
                        c.fill = section_fill
                    c.alignment = Alignment(vertical='center', wrap_text=(col_i >= 5))
            if key in list_col_map:
                col_letter, end_row = list_col_map[key]
                dv = DataValidation(
                    type='list',
                    formula1=f"'{LISTS_SHEET}'!${col_letter}$2:${col_letter}${end_row}",
                    allow_blank=True,
                )
                dv.promptTitle = key
                dv.prompt = _FORMAT_HINTS.get(key, 'Pick an allowed option from the dropdown.')
                ws.add_data_validation(dv)
                dv.add(ws.cell(excel_r, 4))

        for col_i, width in enumerate((14, 24, 30, 38, 42, 78), start=1):
            ws.column_dimensions[get_column_letter(col_i)].width = width
        ws.freeze_panes = 'A2'

    return frame


def reference(params: Params) -> str:
    """Markdown parameter reference for `documentation/PARAMETER_REFERENCE.md`."""
    lines = [
        '# Parameter reference',
        '',
        'Generated by `00_parameters.py`.',
        '',
        '**To change a parameter (no coding needed):** edit the light-blue `value`',
        'cells on the `parameters` tab of `params.xlsx`, save, and run:',
        '',
        '```bash',
        './.venv/bin/python 00_parameters.py',
        '```',
        '',
        'Defaults live in `src/params_schema.py` and are used if `params.xlsx` is absent.',
        '',
    ]
    current_section = None
    for _, description, key, value in flatten(params):
        section = key.split('.')[0]
        if section != current_section:
            current_section = section
            lines += ['', f'## `{section}`', '',
                      '| Parameter | Value | What it does |',
                      '|---|---|---|']
        lines.append(f'| `{key}` | `{value}` | {description} |')
    lines.append('')
    return '\n'.join(lines)
