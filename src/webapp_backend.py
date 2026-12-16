"""
src/webapp_backend.py
=====================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Zero-dependency local backend powering the RAWCLIC Recovery Model Web App
(New Study Wizard, Pipeline Runner, Transfer Coefficient Editor, Common
Database & Metal Wheel Explorer, and Results & Figure Gallery).

All operations run strictly locally inside the repository workspace and reuse
the exact same validated modules as the numbered `00` -> `05` scripts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

import numpy as np
import pandas as pd

from src import case_tables, db_editor, source as source_module, wizard_intelligence
from src.bootstrap import project_root, venv_python
from src.figure_style import ESSENTIAL, ESSENTIAL_PER_RESOURCE, folder_for
from src.mass_balance import RESOURCE
from src.monte_carlo import effective_ram_budget_gb, physical_ram_gb
from src.params_io import PARAMS_FILE, save as save_params_xlsx
from src.params_schema import (
    ParameterError,
    Params,
    STUDIES,
    STUDY_VARIABLE,
    _load_studies,
    current as current_params,
    data_status,
)
from src.recovery_db import (
    DEFAULT_DB_DIR,
    SOURCE_ORIGINS,
    SOURCE_ORIGIN_STYLES,
    STUDY_COLUMNS,
    TC_TYPES,
    TRANSLATION_COLUMNS,
    check_metal_wheel_tcs,
    classify_provenance,
    fill_case_from_db,
    is_truthy_flag,
    read_full_database,
    read_metal_wheel,
    read_studies,
    read_translations,
    write_database,
)
from src.rest import KEYED_AT, ROLES, add_rest
from src.sampling import (
    AUTO_BOUND_LABEL,
    SUM_TOLERANCE,
    detect_mirror_residuals,
    is_auto_bound,
    is_residual_mask,
    numeric_bounds,
)
from src.validate_inputs import check as validate_case_check
from src.version_history import (
    ConflictError,
    TC_DIFF_COMPARE_COLS,
    TC_DIFF_KEY_COLS,
    case_mtime_info,
    check_no_external_conflict,
    compute_dataframe_diff,
    create_snapshot,
    db_mtime_info,
    list_snapshots,
    preview_restore_diff,
    restore_snapshot,
)

ROOT = Path(project_root()).resolve()
LOCAL_DB_DIR = ROOT / 'data' / 'raw' / 'database_local'

STAGE_SCRIPTS: dict[str, tuple[str, str]] = {
    '00': ('00_parameters.py', 'Validate parameters & refresh params.xlsx'),
    '01': ('01_database_and_translations.py', 'Sync common database & translations'),
    '02': ('02_check_inputs.py', 'Check inputs, mass closure & Metal Wheel'),
    '03': ('03_run_model.py', 'Run deterministic model & flowsheet/Sankeys'),
    '04': ('04_run_monte_carlo.py', 'Run Monte Carlo, 6-metric GSA & figures'),
    '05': ('05_combine_cases.py', 'Combine multiple product streams per draw'),
    '99': ('99_check_all.py', 'Run automated code verification suite'),
}

# Built-in reusable starter process networks for the New Study Wizard
WIZARD_PROCESS_TEMPLATES: list[dict] = [
    {
        'id': 'multi_metal_appliance',
        'name': 'Depollution → Shredding → Multi-Metal Smelting (Appliance / Equipment)',
        'description': (
            'Standard 3-stage plant: manual depollution/dismantling (components), '
            'shredding & sorting (materials), and dedicated ferrous, copper, and '
            'aluminium smelting/remelting with UNEP Metal Wheel links.'
        ),
        'child_layer': 'material',
        'inflow_flow_id': 'F1-2',
        'processes': [
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-3', 'process': 'depollution', 'technology': 'manual', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-0_handoff', 'process': 'depollution', 'technology': 'manual', 'keyed_at': 'component', 'role': 'handoff', 'carrier_system': ''},
            {'Input_FlowID': 'F2-3', 'Output_FlowID': 'F3-4_ferrous', 'process': 'shredding_and_sorting', 'technology': 'shredder_magnetic', 'keyed_at': 'material', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F2-3', 'Output_FlowID': 'F3-5_copper', 'process': 'shredding_and_sorting', 'technology': 'shredder_eddy_current', 'keyed_at': 'material', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F2-3', 'Output_FlowID': 'F3-6_aluminium', 'process': 'shredding_and_sorting', 'technology': 'shredder_eddy_current', 'keyed_at': 'material', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F2-3', 'Output_FlowID': 'F3-0_loss', 'process': 'shredding_and_sorting', 'technology': 'shredder_residue', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': ''},
            {'Input_FlowID': 'F3-4_ferrous', 'Output_FlowID': 'F4-0_steel', 'process': 'steelmaking', 'technology': 'EAF', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Fe_steel'},
            {'Input_FlowID': 'F3-4_ferrous', 'Output_FlowID': 'F4-0_slag', 'process': 'steelmaking', 'technology': 'EAF', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Fe_steel'},
            {'Input_FlowID': 'F3-5_copper', 'Output_FlowID': 'F5-0_copper', 'process': 'copper_smelting', 'technology': 'pyro_electrorefining', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Cu_smelting'},
            {'Input_FlowID': 'F3-5_copper', 'Output_FlowID': 'F5-0_slag', 'process': 'copper_smelting', 'technology': 'pyro_electrorefining', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Cu_smelting'},
            {'Input_FlowID': 'F3-6_aluminium', 'Output_FlowID': 'F6-0_aluminium', 'process': 'aluminium_remelting', 'technology': 'remelting', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Al_remelting'},
            {'Input_FlowID': 'F3-6_aluminium', 'Output_FlowID': 'F6-0_dross', 'process': 'aluminium_remelting', 'technology': 'remelting', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Al_remelting'},
        ],
    },
    {
        'id': 'two_route_electronics',
        'name': 'Dismantling vs. Shredding → Copper / Precious Metal Refining',
        'description': (
            'Classic two-route split at component level (dismantled vs. shredded) '
            'converging into copper/precious-metal refining with explicit dismantling, '
            'shredding, and refining loss streams.'
        ),
        'child_layer': 'element',
        'inflow_flow_id': 'F1_collected',
        'processes': [
            {'Input_FlowID': 'F1_collected', 'Output_FlowID': 'F2_dismantled', 'process': 'dismantling', 'technology': 'manual', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F1_collected', 'Output_FlowID': 'F3_shredded', 'process': 'dismantling', 'technology': 'manual', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F1_collected', 'Output_FlowID': 'F8_loss_dismantling', 'process': 'dismantling', 'technology': 'manual', 'keyed_at': 'component', 'role': 'loss', 'carrier_system': ''},
            {'Input_FlowID': 'F2_dismantled', 'Output_FlowID': 'F6_refined', 'process': 'refining', 'technology': 'pyrometallurgy', 'keyed_at': 'element', 'role': 'recovered', 'carrier_system': 'Cu_smelting'},
            {'Input_FlowID': 'F2_dismantled', 'Output_FlowID': 'F9_loss_refining', 'process': 'refining', 'technology': 'pyrometallurgy', 'keyed_at': 'element', 'role': 'loss', 'carrier_system': 'Cu_smelting'},
            {'Input_FlowID': 'F3_shredded', 'Output_FlowID': 'F6_refined', 'process': 'shredding', 'technology': 'hammer_mill', 'keyed_at': 'element', 'role': 'recovered', 'carrier_system': 'Cu_smelting'},
            {'Input_FlowID': 'F3_shredded', 'Output_FlowID': 'F7_loss_shredding', 'process': 'shredding', 'technology': 'hammer_mill', 'keyed_at': 'element', 'role': 'loss', 'carrier_system': 'Cu_smelting'},
        ],
    },
    {
        'id': 'simple_two_stage',
        'name': 'Minimal 2-Stage Sorting → Recovery / Loss',
        'description': (
            'Clean minimal starter flowsheet for quick screening of any product: '
            'collected inflow splits into recovered output and process loss.'
        ),
        'child_layer': 'material',
        'inflow_flow_id': 'F1_collected',
        'processes': [
            {'Input_FlowID': 'F1_collected', 'Output_FlowID': 'F2_sorted', 'process': 'pre_treatment', 'technology': 'mechanical', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F1_collected', 'Output_FlowID': 'F2_loss', 'process': 'pre_treatment', 'technology': 'mechanical', 'keyed_at': 'component', 'role': 'loss', 'carrier_system': ''},
            {'Input_FlowID': 'F2_sorted', 'Output_FlowID': 'F3_recovered', 'process': 'refining', 'technology': 'smelting', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': ''},
            {'Input_FlowID': 'F2_sorted', 'Output_FlowID': 'F3_loss', 'process': 'refining', 'technology': 'smelting', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': ''},
        ],
    },
]

SAMPLE_DEMO_INPUTS_CSV = """Year,Stock/Flow ID,Substance_main_parent,Value,Unit
2025,F1_collected,DemoUnit,1000,t
2030,F1_collected,DemoUnit,1250,t
2035,F1_collected,DemoUnit,1500,t
"""

SAMPLE_DEMO_COMPOSITION_CSV = """Stock/ID,Layer 1,Layer 2,Layer 3,Layer 4,Value
F1_collected,DemoUnit,Frame,Steel,,0.65
F1_collected,DemoUnit,Coils,Copper,,0.25
F1_collected,DemoUnit,Electronics,PCB,,0.10
"""


def is_public_only() -> bool:
    return os.environ.get('RECOVERY_PUBLIC_ONLY', '').strip().lower() in ('1', 'true', 'yes')


def safe_repo_path(rel_or_abs: str, *, allow_missing: bool = False) -> Path:
    """Resolve a path strictly inside `ROOT`, blocking directory traversal."""
    raw = str(rel_or_abs or '').strip()
    if not raw:
        raise ValueError('Path cannot be empty.')
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = ROOT / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(ROOT)
    except ValueError as err:
        raise PermissionError(f'Path outside repository is not allowed: {rel_or_abs}') from err
    if not allow_missing and not resolved.exists():
        raise FileNotFoundError(f'Path does not exist: {rel_or_abs}')
    return resolved


def _is_private_case_path(path_str: str) -> bool:
    norm = str(path_str or '').replace('\\', '/').lstrip('./')
    return norm.startswith('data/raw/') or norm.startswith('data/heat_pump')


def _sanitise_study_id(raw: str) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9_-]+', '_', str(raw or '').strip()).strip('_')
    if not cleaned:
        raise ValueError('Study ID must contain letters or numbers (e.g. "pv_modules" or "server_racks").')
    if cleaned.lower() in ('all', 'database', 'reference', 'raw', 'combined'):
        raise ValueError(f'Study ID {cleaned!r} is reserved; choose a more specific name.')
    return cleaned


def _carrier_systems() -> list[str]:
    wheel = read_metal_wheel(DEFAULT_DB_DIR)
    if wheel.empty or 'carrier_system' not in wheel.columns:
        return []
    return sorted({str(v).strip() for v in wheel['carrier_system'] if str(v).strip()})


def list_studies_detailed() -> list[dict]:
    """Return every configured study (public + optional local overlay) with readiness info."""
    pub_df = read_studies(DEFAULT_DB_DIR)
    loc_df = (
        pd.DataFrame(columns=STUDY_COLUMNS)
        if is_public_only() or not (LOCAL_DB_DIR / 'studies.csv').exists()
        else read_studies(LOCAL_DB_DIR)
    )
    entries: dict[str, dict] = {}
    for scope, df in (('public', pub_df), ('private', loc_df)):
        for _, row in df.iterrows():
            sid = str(row.get('study_id', '')).strip()
            if not sid:
                continue
            folder_str = str(row.get('data_folder', '')).strip()
            folders = [f.strip() for f in folder_str.split(';') if f.strip()]
            first = folders[0] if folders else ''
            is_priv = scope == 'private' or any(_is_private_case_path(f) for f in folders)
            if is_public_only() and is_priv:
                continue
            has_case = bool(first) and case_tables.exists(first, 'TCs')
            res_xlsx = (
                ROOT / first / 'output_data' / 'recovery_results.xlsx'
                if first else None
            )
            has_results = bool(res_xlsx and res_xlsx.exists())
            fig_root = (
                ROOT / folder_for('figures', first, str(row.get('scenario', '')).strip())
                if first else None
            )
            n_figs = 0
            if fig_root and fig_root.is_dir():
                n_figs = sum(1 for _ in fig_root.rglob('*.png'))
            entries[sid] = {
                'study_id': sid,
                'data_folder': folder_str,
                'folders': folders,
                'primary_folder': first,
                'scenario': str(row.get('scenario', '')).strip(),
                'years': str(row.get('years', '')).strip(),
                'variants': str(row.get('variants', '')).strip(),
                'resources': [r.strip() for r in str(row.get('resources', '')).split(';') if r.strip()],
                'combine_title': str(row.get('combine_title', '')).strip(),
                'description': str(row.get('description', '')).strip(),
                'scope': 'private' if is_priv else 'public',
                'has_case': has_case,
                'has_results': has_results,
                'results_mtime': (
                    time.strftime('%Y-%m-%d %H:%M', time.localtime(res_xlsx.stat().st_mtime))
                    if has_results and res_xlsx else ''
                ),
                'figure_count': n_figs,
            }

    # Also surface reference/template so users can explore a clean public example immediately.
    if 'template' not in entries and (ROOT / 'data' / 'reference' / 'template').is_dir():
        tpl = ROOT / 'data' / 'reference' / 'template'
        res_xlsx = tpl / 'output_data' / 'recovery_results.xlsx'
        fig_root = ROOT / 'figures' / 'template'
        entries['template'] = {
            'study_id': 'template',
            'data_folder': 'data/reference/template',
            'folders': ['data/reference/template'],
            'primary_folder': 'data/reference/template',
            'scenario': '',
            'years': '2030',
            'variants': '',
            'resources': ['Cu', 'Au'],
            'combine_title': 'Reference template (Cu & Au)',
            'description': 'Small built-in public reference example (1 product, 2 metals, 7 flows).',
            'scope': 'public',
            'has_case': case_tables.exists(str(tpl), 'TCs'),
            'has_results': res_xlsx.exists(),
            'results_mtime': (
                time.strftime('%Y-%m-%d %H:%M', time.localtime(res_xlsx.stat().st_mtime))
                if res_xlsx.exists() else ''
            ),
            'figure_count': sum(1 for _ in fig_root.rglob('*.png')) if fig_root.is_dir() else 0,
        }

    return sorted(entries.values(), key=lambda e: (0 if e['scope'] == 'private' else 1, e['study_id'].lower()))


def get_state() -> dict:
    """Snapshot of active settings, available studies, RAM budget, and vocabularies."""
    try:
        params = current_params()
        valid = True
        param_error = ''
    except ParameterError as err:
        params = Params()
        valid = False
        param_error = str(err)

    studies = list_studies_detailed()
    if is_public_only() and params.run.study:
        if params.run.study not in {s['study_id'] for s in studies}:
            params.run.study = ''
            params.run.data_folder = 'data/reference/template'

    ram_total = physical_ram_gb()
    ram_safe, _ = effective_ram_budget_gb(params.monte_carlo.memory_budget_gb)
    return {
        'public_only': is_public_only(),
        'repo_root': str(ROOT),
        'valid': valid,
        'param_error': param_error,
        'ram_gb': round(ram_total, 1) if ram_total else None,
        'safe_ram_budget_gb': round(ram_safe, 2),
        'data_status': data_status(params) if valid else '',
        'settings': {
            'run.study': params.run.study,
            'run.data_folder': params.run.data_folder,
            'run.scenario': params.run.scenario,
            'run.years': params.run.years,
            'run.working_unit': params.run.working_unit,
            'run.engine': params.run.engine,
            'data.draws': int(params.data.draws),
            'monte_carlo.seed': int(params.monte_carlo.seed),
            'monte_carlo.memory_budget_gb': float(params.monte_carlo.memory_budget_gb),
            'monte_carlo.sum_to_one': params.monte_carlo.sum_to_one,
            'figures.theme': params.figures.theme,
            'figures.dpi': int(params.figures.dpi),
            'figures.element_figures': bool(params.figures.element_figures),
            'figures.metal_wheel': bool(params.figures.metal_wheel),
            'figures.sankey_nodes': params.figures.sankey_nodes,
            'figures.sankey_split': params.figures.sankey_split,
            'figures.sankey_detail': list(params.figures.sankey_detail),
            'figures.sankey_components_after': params.figures.sankey_components_after,
            'figures.sankey_by_component': params.figures.sankey_by_component,
        },
        'studies': studies,
        'vocabularies': {
            'roles': list(ROLES),
            'keyed_at': list(KEYED_AT),
            'tc_types': list(TC_TYPES),
            'carrier_systems': _carrier_systems(),
            'source_origins': list(SOURCE_ORIGINS),
            'source_origin_styles': {
                k: {'color': f'#{hex_c}', 'description': desc}
                for k, (hex_c, desc) in SOURCE_ORIGIN_STYLES.items()
            },
            'working_units': ['g', 'kg', 't', 'Mg', 'kt', 'Mt'],
            'sum_to_one_rules': ['condition', 'normalise'],
        },
    }


def save_settings(payload: dict) -> dict:
    """Apply user settings from the Web App into `params.xlsx` after full validation."""
    params = current_params()
    study_id = str(payload.get('run.study', params.run.study) or '').strip()
    if study_id == 'template':
        params.run.study = ''
        params.run.data_folder = 'data/reference/template'
        params.run.scenario = ''
        params.run.years = str(payload.get('run.years', '2030') or '').strip()
    elif study_id:
        available = _load_studies() or STUDIES
        if study_id not in available:
            raise ValueError(f'Unknown study {study_id!r}.')
        params.run.study = study_id
        params.run.data_folder = str(available[study_id].get('run.data_folder', params.run.data_folder))
        params.run.scenario = str(payload.get('run.scenario', available[study_id].get('run.scenario', '')) or '').strip()
        params.run.years = str(payload.get('run.years', available[study_id].get('run.years', '')) or '').strip()
    else:
        params.run.study = ''
        if 'run.data_folder' in payload:
            params.run.data_folder = str(payload['run.data_folder'] or '').strip()
        if 'run.scenario' in payload:
            params.run.scenario = str(payload['run.scenario'] or '').strip()
        if 'run.years' in payload:
            params.run.years = str(payload['run.years'] or '').strip()

    if 'run.working_unit' in payload:
        params.run.working_unit = str(payload['run.working_unit']).strip()
    if 'data.draws' in payload:
        params.data.draws = int(payload['data.draws'])
    if 'monte_carlo.seed' in payload:
        params.monte_carlo.seed = int(payload['monte_carlo.seed'])
    if 'monte_carlo.memory_budget_gb' in payload:
        params.monte_carlo.memory_budget_gb = float(payload['monte_carlo.memory_budget_gb'])
    if 'monte_carlo.sum_to_one' in payload:
        params.monte_carlo.sum_to_one = str(payload['monte_carlo.sum_to_one']).strip()
    if 'figures.theme' in payload:
        params.figures.theme = str(payload['figures.theme']).strip()
    if 'figures.dpi' in payload:
        params.figures.dpi = int(payload['figures.dpi'])
    if 'figures.metal_wheel' in payload:
        raw_mw = payload['figures.metal_wheel']
        params.figures.metal_wheel = (
            raw_mw if isinstance(raw_mw, bool)
            else str(raw_mw).strip().lower() in ('1', 'true', 'yes', 'on')
        )
    if 'figures.sankey_nodes' in payload:
        params.figures.sankey_nodes = str(payload['figures.sankey_nodes']).strip()
    if 'figures.sankey_split' in payload:
        params.figures.sankey_split = str(payload['figures.sankey_split']).strip()
    if 'figures.sankey_detail' in payload:
        raw_det = payload['figures.sankey_detail']
        if isinstance(raw_det, str):
            raw_det = [p.strip() for p in raw_det.replace(';', ',').split(',') if p.strip()]
        params.figures.sankey_detail = tuple(str(x).strip() for x in (raw_det or ()) if str(x).strip())
    if 'figures.sankey_components_after' in payload:
        params.figures.sankey_components_after = str(payload['figures.sankey_components_after'] or '').strip()
    if 'figures.sankey_by_component' in payload:
        params.figures.sankey_by_component = str(payload['figures.sankey_by_component'] or '').strip()

    issues = params.validate()
    if issues:
        raise ParameterError('Invalid settings:\n' + '\n'.join(f'• {i}' for i in issues))

    save_params_xlsx(params, str(ROOT / PARAMS_FILE))
    return get_state()


def reset_public_params() -> dict:
    """Reset `params.xlsx` cleanly to public-only studies before any GitHub commit."""
    old = os.environ.get('RECOVERY_PUBLIC_ONLY')
    os.environ['RECOVERY_PUBLIC_ONLY'] = '1'
    try:
        params = Params()
        save_params_xlsx(params, str(ROOT / PARAMS_FILE))
    finally:
        if old is None:
            os.environ.pop('RECOVERY_PUBLIC_ONLY', None)
        else:
            os.environ['RECOVERY_PUBLIC_ONLY'] = old
    return {'ok': True, 'message': 'params.xlsx reset cleanly to public studies only (safe for GitHub).'}


# ----------------------------------------------------------------------
#  New Study Wizard Backend
# ----------------------------------------------------------------------

def get_process_catalog() -> dict:
    """Return enriched reusable processes from `processes.csv` (+ optional local overlay)."""
    local_db = None if is_public_only() else (LOCAL_DB_DIR if LOCAL_DB_DIR.exists() else None)
    items = wizard_intelligence.build_process_catalog(db_dir=DEFAULT_DB_DIR, local_db=local_db)
    return {
        'processes': items,
        'count': len(items),
        'carrier_systems': _carrier_systems(),
    }


def get_wizard_templates() -> dict:
    """Return built-in flowsheet templates, copyable studies, and enriched DB process catalog."""
    copyable = []
    for study in list_studies_detailed():
        folder = study['primary_folder']
        if not folder or not case_tables.exists(folder, 'processes'):
            continue
        try:
            procs = case_tables.read(folder, 'processes', dtype=str)
            copyable.append({
                'id': f"copy::{study['study_id']}",
                'name': f"Copy flowsheet from: {study['study_id']} ({study['scope']})",
                'description': study['description'] or f"Reuse process network from {folder}",
                'child_layer': 'element' if (procs.get('keyed_at', pd.Series(dtype=str)) == 'element').any() else 'material',
                'inflow_flow_id': str(procs['Input_FlowID'].iloc[0]) if len(procs) else 'F1-2',
                'processes': procs.fillna('').to_dict(orient='records'),
            })
        except Exception:
            continue
    return {
        'templates': WIZARD_PROCESS_TEMPLATES + copyable,
        'process_catalog': get_process_catalog()['processes'],
        'sample_inputs_csv': SAMPLE_DEMO_INPUTS_CSV,
        'sample_composition_csv': SAMPLE_DEMO_COMPOSITION_CSV,
    }


def _parse_csv_text(text: str, label: str) -> pd.DataFrame:
    raw = str(text or '').strip()
    if not raw:
        raise ValueError(f'{label} is empty.')
    # Auto-detect tab (direct Excel copy-paste), semicolon (EU Excel), or comma CSV delimiter
    first_line = raw.splitlines()[0]
    tabs = first_line.count('\t')
    semis = first_line.count(';')
    commas = first_line.count(',')
    if tabs > 0 and tabs >= max(semis, commas):
        sep = '\t'
    elif semis > commas:
        sep = ';'
    else:
        sep = ','
    df = pd.read_csv(io.StringIO(raw), sep=sep, keep_default_na=False, na_values=[])
    df.columns = [str(c).strip() for c in df.columns]
    return df


def inspect_csv_upload(inputs_csv: str, composition_csv: str) -> dict:
    """Validate uploaded Tier-A CSVs before creating files, returning instant diagnostics."""
    errors: list[str] = []
    warnings: list[str] = []

    try:
        df_in = _parse_csv_text(inputs_csv, 'inputs.csv')
    except Exception as err:
        return {'ok': False, 'errors': [f'Could not read inputs.csv: {err}'], 'warnings': []}

    try:
        df_comp = _parse_csv_text(composition_csv, 'composition.csv')
    except Exception as err:
        return {'ok': False, 'errors': [f'Could not read composition.csv: {err}'], 'warnings': []}

    req_in = ['Year', 'Stock/Flow ID', 'Substance_main_parent', 'Value', 'Unit']
    miss_in = [c for c in req_in if c not in df_in.columns]
    if miss_in:
        errors.append(f"inputs.csv is missing required column(s): {', '.join(miss_in)}")

    req_comp = ['Stock/ID', 'Layer 1', 'Layer 2', 'Layer 3', 'Layer 4', 'Value']
    miss_comp = [c for c in req_comp if c not in df_comp.columns]
    if miss_comp:
        errors.append(f"composition.csv is missing required column(s): {', '.join(miss_comp)}")

    if errors:
        return {'ok': False, 'errors': errors, 'warnings': warnings}

    vals_in = pd.to_numeric(df_in['Value'], errors='coerce')
    if vals_in.isna().any() or (vals_in < 0).any():
        errors.append('inputs.csv contains blank, non-numeric, or negative mass values.')

    units = sorted({str(u).strip() for u in df_in['Unit'] if str(u).strip()})
    if len(units) != 1:
        errors.append(f'inputs.csv must use exactly one consistent mass unit (found: {units}).')

    vals_comp = pd.to_numeric(df_comp['Value'], errors='coerce')
    if vals_comp.isna().any() or (vals_comp < 0).any() or (vals_comp > 1 + 1e-6).any():
        errors.append('composition.csv Value column must contain fractions in [0, 1].')

    # Check composition closure via add_rest
    rest_notes: list[str] = []
    if not errors:
        try:
            df_comp_num = df_comp.copy()
            df_comp_num['Value'] = vals_comp
            _, rest_notes = add_rest(df_comp_num)
            if rest_notes:
                warnings.append(
                    f'{len(rest_notes)} parent composition group(s) sum below 1.0 — '
                    f'the model will track the unspecified remainder explicitly as `rest`.'
                )
        except Exception as err:
            errors.append(f'Composition shares do not close: {err}')

    years = sorted({str(y).strip() for y in df_in['Year'] if str(y).strip()})
    flows = sorted({str(f).strip() for f in df_in['Stock/Flow ID'] if str(f).strip()})
    products = sorted({str(p).strip() for p in df_in['Substance_main_parent'] if str(p).strip()})
    components = sorted({str(c).strip() for c in df_comp['Layer 2'] if str(c).strip()})
    materials = sorted({str(m).strip() for m in df_comp['Layer 3'] if str(m).strip()})
    elements = sorted({str(e).strip() for e in df_comp['Layer 4'] if str(e).strip()})
    deepest = 'element' if elements else ('material' if materials else 'component')

    # Check entry flow alignment
    comp_flows = sorted({str(f).strip() for f in df_comp['Stock/ID'] if str(f).strip()})
    if set(flows) - set(comp_flows):
        errors.append(
            f'Entry Stock/Flow ID(s) in inputs.csv ({sorted(set(flows) - set(comp_flows))}) '
            f'do not match Stock/ID in composition.csv ({comp_flows}).'
        )

    analysis = None
    if not errors:
        local_db = None if is_public_only() else (LOCAL_DB_DIR if LOCAL_DB_DIR.exists() else None)
        target_items = elements if deepest == 'element' else (materials if deepest == 'material' else components)
        analysis = wizard_intelligence.analyze_inflow_materials(
            target_items,
            layer=deepest,
            inflow_flow_id=flows[0] if flows else 'F1_collected',
            components=components,
            db_dir=DEFAULT_DB_DIR,
            local_db=local_db,
        )

    return {
        'ok': len(errors) == 0,
        'errors': errors,
        'warnings': warnings,
        'summary': {
            'inputs_rows': len(df_in),
            'composition_rows': len(df_comp),
            'years': years,
            'inflow_flow_id': flows[0] if flows else '',
            'unit': units[0] if units else '',
            'products': products,
            'components': components[:25],
            'materials': materials[:40],
            'elements': elements[:40],
            'deepest_layer': deepest,
            'rest_groups': len(rest_notes),
        },
        'analysis': analysis,
        'preview_inputs': df_in.head(6).to_dict(orient='records'),
        'preview_composition': df_comp.head(8).to_dict(orient='records'),
    }


def inspect_upstream_dir(
    upstream_root: str,
    upstream_dir: str,
    scenario: str = '',
    *,
    flow: str = '',
    inflow_flow_id: str = 'F_collected',
    child_layer: str = 'material',
    material_suffix: str = '',
) -> dict:
    """Read-only inspection of a Tier-B upstream `.npy` folder + material-mix DB coverage analysis."""
    base = Path(str(upstream_root or '../RAWCLICStockAndFlow').strip())
    if not base.is_absolute():
        base = (ROOT / base).resolve()
    target = (base / str(upstream_dir or '').strip()).resolve()
    if scenario:
        target = target / scenario.strip()
    if not target.is_dir():
        return {'ok': False, 'errors': [f'Upstream folder not found: {target}']}

    scenarios = sorted(d.name for d in target.iterdir() if d.is_dir())
    npy_files = list(target.rglob('*.npy'))
    years_candidates = [p for p in npy_files if p.name == 'years.npy']
    years = np.load(years_candidates[0]).tolist() if years_candidates else []
    flows = sorted({p.parent.name for p in npy_files if p.name != 'years.npy'})

    # Extract material/element stems from `.npy` filenames in the selected flow folder
    chosen_flow = str(flow or '').strip()
    relevant_npys = [
        p for p in npy_files
        if p.name != 'years.npy' and (not chosen_flow or p.parent.name == chosen_flow)
    ]
    if not relevant_npys:
        relevant_npys = [p for p in npy_files if p.name != 'years.npy']
    suffix = str(material_suffix or '').strip()
    detected_mats: set[str] = set()
    for p in relevant_npys:
        stem = p.stem
        if '__' in stem:
            stem = stem.split('__')[-1]
        if suffix and stem.endswith(suffix):
            stem = stem[:-len(suffix)]
        if stem and stem.lower() not in ('total', 'sum', 'years'):
            detected_mats.add(stem)

    analysis = None
    if detected_mats:
        local_db = None if is_public_only() else (LOCAL_DB_DIR if LOCAL_DB_DIR.exists() else None)
        analysis = wizard_intelligence.analyze_inflow_materials(
            sorted(detected_mats),
            layer=str(child_layer or 'material').strip() or 'material',
            inflow_flow_id=str(inflow_flow_id or 'F_collected').strip() or 'F_collected',
            db_dir=DEFAULT_DB_DIR,
            local_db=local_db,
        )

    return {
        'ok': len(npy_files) > 0,
        'errors': [] if npy_files else [f'No .npy arrays found under {target}'],
        'resolved_path': str(target),
        'npy_count': len(npy_files),
        'subfolders': scenarios[:20],
        'flows': flows[:20],
        'years': years[:15] if len(years) <= 15 else [years[0], '...', years[-1], f'({len(years)} years)'],
        'analysis': analysis,
    }


def create_new_study(payload: dict, *, base_root: Path | None = None) -> dict:
    """
    Create a complete, standardized study from the 4-step New Study Wizard:
      1. Creates `data/raw/<id>/input_data/` (private) or `data/<id>/input_data/` (public)
      2. Writes `inputs.csv` + `composition.csv` (Tier A) or upstream `source` config (Tier B)
      3. Writes `case.xlsx` (`source` + `processes`)
      4. Runs `make_skeleton.build()` + `write_sheet()` + `fill_case_from_db()` + Metal Wheel zeros
      5. Registers the study in `studies.csv` (+ optional `translations.csv`) in the right scope
      6. Runs `validate_inputs.check()` so the user immediately sees what's ready vs. still blank!
    """
    root = (base_root or ROOT).resolve()
    study_id = _sanitise_study_id(payload.get('study_id', ''))
    is_private = bool(payload.get('is_private', True))
    if is_public_only() and is_private and base_root is None:
        raise PermissionError('Public-only mode is active; create public studies or restart without RECOVERY_PUBLIC_ONLY.')

    input_mode = str(payload.get('input_mode', 'local')).strip().lower()
    if input_mode not in ('local', 'upstream'):
        raise ValueError("input_mode must be 'local' or 'upstream'.")

    description = str(payload.get('description', '') or f'Recovery model study: {study_id}').strip()
    combine_title = str(payload.get('combine_title', '') or study_id.replace('_', ' ').title()).strip()
    include_improved = bool(payload.get('include_improved', False))
    use_metal_wheel = bool(payload.get('use_metal_wheel', True))
    auto_fill_db = bool(payload.get('auto_fill_db', True))
    overwrite = bool(payload.get('overwrite', False))

    rel_folder = f'data/raw/{study_id}' if is_private else f'data/{study_id}'
    case_dir = root / rel_folder
    inp_dir = case_dir / 'input_data'
    if case_dir.exists() and not overwrite:
        raise FileExistsError(
            f'Folder {rel_folder} already exists. Choose a new Study ID or check "Overwrite existing study".'
        )

    processes_rows = payload.get('processes') or []
    if not processes_rows:
        raise ValueError('Define at least one process arrow in Step 3 before creating the study.')

    # Validate Tier A CSVs upfront before touching disk
    df_in = df_comp = None
    inflow_flow_id = str(payload.get('inflow_flow_id', '') or processes_rows[0].get('Input_FlowID', 'F1-2')).strip()
    child_layer = str(payload.get('child_layer', 'material') or 'material').strip()
    if input_mode == 'local':
        insp = inspect_csv_upload(payload.get('inputs_csv', ''), payload.get('composition_csv', ''))
        if not insp['ok']:
            raise ValueError('Input CSV validation failed:\n' + '\n'.join(f'• {e}' for e in insp['errors']))
        df_in = _parse_csv_text(payload['inputs_csv'], 'inputs.csv')
        df_comp = _parse_csv_text(payload['composition_csv'], 'composition.csv')
        inflow_flow_id = insp['summary']['inflow_flow_id'] or inflow_flow_id
        child_layer = insp['summary']['deepest_layer'] or child_layer

    inp_dir.mkdir(parents=True, exist_ok=True)
    if input_mode == 'local' and df_in is not None and df_comp is not None:
        df_in.to_csv(inp_dir / 'inputs.csv', index=False)
        df_comp.to_csv(inp_dir / 'composition.csv', index=False)

    # Build `source` sheet
    local_db_rel = 'data/raw/database_local' if is_private else ''
    source_rows = [
        ('input_mode', input_mode),
        ('child_layer', child_layer),
        ('inflow_flow_id', inflow_flow_id),
        ('description', description),
    ]
    if local_db_rel:
        source_rows.append(('local_db', local_db_rel))
    if include_improved:
        source_rows.append(('improvement_start', str(payload.get('improvement_start', '2025') or '2025').strip()))
        source_rows.append(('improvement_end', str(payload.get('improvement_end', '2050') or '2050').strip()))
        source_rows.append(('improvement_after_end', str(payload.get('improvement_after_end', 'hold') or 'hold').strip()))
    if input_mode == 'upstream':
        for key in ('upstream_dir', 'flow', 'product', 'group_marker', 'material_suffix', 'groups', 'draws', 'scenario_alias'):
            val = str(payload.get(key, '') or '').strip()
            if val:
                source_rows.append((key, val))

    source_df = pd.DataFrame(source_rows, columns=['key', 'value'])
    proc_cols = ['Input_FlowID', 'Output_FlowID', 'process', 'technology', 'keyed_at', 'role', 'carrier_system']
    proc_clean = []
    for row in processes_rows:
        in_f = str(row.get('Input_FlowID', '')).strip()
        out_f = str(row.get('Output_FlowID', '')).strip()
        if not in_f or not out_f:
            continue
        proc_clean.append({c: str(row.get(c, '') or '').strip() for c in proc_cols})
    if not proc_clean:
        raise ValueError('Every process row must specify both Input_FlowID and Output_FlowID.')
    proc_df = pd.DataFrame(proc_clean, columns=proc_cols)

    case_tables.write_sheet(str(case_dir), 'source', source_df, widths={'key': 24, 'value': 48})
    case_tables.write_sheet(str(case_dir), 'processes', proc_df)

    # Generate standardized TC skeleton + pre-fill from common database + Metal Wheel
    from tools import make_skeleton
    local_db_path = (root / local_db_rel) if local_db_rel and (root / local_db_rel).exists() else None
    skeleton = make_skeleton.build(
        str(case_dir),
        local_db=local_db_path,
        with_tc_type=True,
        use_metal_wheel=use_metal_wheel,
    )
    sheets = ['TCs', case_tables.IMPROVED] if include_improved else ['TCs']
    for sheet in sheets:
        make_skeleton._sync_table(str(case_dir), sheet, skeleton)

    fill_summary: dict[str, dict] = {}
    if auto_fill_db and os.path.exists(case_tables.workbook_path(str(case_dir))):
        rep = fill_case_from_db(
            str(case_dir),
            db_dir=DEFAULT_DB_DIR,
            local_db=local_db_path,
            fill_metal_wheel_zeros=use_metal_wheel,
            fill_metal_wheel_tcs=use_metal_wheel,
        )
        for sh, cnt in rep.period_counts.items():
            fill_summary[sh] = {
                'filled': cnt['filled_L1'] + cnt['filled_L2'] + cnt['filled_L3'] + cnt.get('filled_metal_wheel', 0),
                'filled_metal_wheel': cnt.get('filled_metal_wheel', 0),
                'kept': cnt['kept'],
                'missing': cnt['missing'],
                'ambiguous': cnt['ambiguous'],
            }

    # Re-apply soft-grey `auto (1 - others)` styling cleanly on written TC sheets
    tcs_final = case_tables.read(str(case_dir), 'TCs', dtype=str)
    for sheet in sheets:
        sh_df = case_tables.read(str(case_dir), sheet, dtype=str)
        case_tables.write_sheet(str(case_dir), sheet, sh_df)

    blank_count = int((tcs_final['value'].astype(str).str.strip() == '').sum())

    # Register in studies.csv (strictly private local overlay for private studies!)
    reg_dir = (root / 'data' / 'raw' / 'database_local') if is_private else (root / 'data' / 'database')
    reg_dir.mkdir(parents=True, exist_ok=True)
    studies_csv = reg_dir / 'studies.csv'
    if studies_csv.exists():
        st_df = pd.read_csv(studies_csv, keep_default_na=False, dtype=str)
    else:
        st_df = pd.DataFrame(columns=STUDY_COLUMNS)
    for col in STUDY_COLUMNS:
        if col not in st_df.columns:
            st_df[col] = ''
    st_df = st_df[st_df['study_id'].astype(str).str.strip() != study_id].copy()

    focus_resources = str(payload.get('resources', '') or '').strip()
    if not focus_resources and df_comp is not None:
        layer_col = 'Layer 4' if child_layer == 'element' else 'Layer 3'
        found_res = sorted({str(v).strip() for v in df_comp[layer_col] if str(v).strip()})
        focus_resources = '; '.join(found_res[:10])

    new_row = pd.DataFrame([{
        'study_id': study_id,
        'data_folder': rel_folder,
        'scenario': str(payload.get('scenario', '') or '').strip(),
        'years': str(payload.get('years', '') or '').strip(),
        'variants': '',
        'resources': focus_resources,
        'combine_title': combine_title,
        'description': description,
        'harvest_public': 'False' if is_private else 'True',
    }], columns=STUDY_COLUMNS)
    st_df = pd.concat([st_df[STUDY_COLUMNS], new_row], ignore_index=True)
    st_df.to_csv(studies_csv, index=False)

    # Optional custom translations from Step 4
    custom_trans = payload.get('translations') or []
    if custom_trans:
        _upsert_translations(reg_dir, custom_trans)

    # Quick validation preview (only for Tier A where CSVs are on disk)
    val_errors: list[str] = []
    val_warnings: list[str] = []
    if input_mode == 'local':
        try:
            probs = validate_case_check(str(case_dir))
            for p in probs:
                if p.severity == 'ERROR':
                    val_errors.append(p.message)
                else:
                    val_warnings.append(p.message)
        except Exception as err:
            val_errors.append(str(err))

    return {
        'ok': True,
        'study_id': study_id,
        'data_folder': rel_folder,
        'scope': 'private' if is_private else 'public',
        'case_xlsx': str(case_dir / 'input_data' / 'case.xlsx'),
        'rows_generated': len(tcs_final),
        'blank_rows_remaining': blank_count,
        'fill_summary': fill_summary,
        'validation_errors': val_errors[:12],
        'validation_warnings': val_warnings[:12],
        'registered_in': str(studies_csv.relative_to(root)),
    }


def _upsert_translations(db_dir: Path, items: list[dict]) -> int:
    csv_path = db_dir / 'translations.csv'
    if csv_path.exists():
        df = pd.read_csv(csv_path, keep_default_na=False, dtype=str)
    else:
        df = pd.DataFrame(columns=TRANSLATION_COLUMNS)
    for col in TRANSLATION_COLUMNS:
        if col not in df.columns:
            df[col] = ''
    updated = 0
    for item in items:
        scope = str(item.get('scope', 'material') or 'material').strip()
        raw_name = str(item.get('raw_name', '')).strip()
        disp = str(item.get('display_name', '')).strip()
        if not raw_name or not disp:
            continue
        mask = (df['scope'].astype(str).str.strip() == scope) & (df['raw_name'].astype(str).str.strip() == raw_name)
        if mask.any():
            df.loc[mask, 'display_name'] = disp
            df.loc[mask, 'origin'] = 'manual'
            if item.get('notes'):
                df.loc[mask, 'notes'] = str(item['notes']).strip()
        else:
            df = pd.concat([df, pd.DataFrame([{
                'scope': scope,
                'raw_name': raw_name,
                'display_name': disp,
                'canonical_key': re.sub(r'[^a-z0-9]+', '_', raw_name.lower()).strip('_'),
                'origin': 'manual',
                'notes': str(item.get('notes', '') or '').strip(),
            }], columns=TRANSLATION_COLUMNS)], ignore_index=True)
        updated += 1
    df[TRANSLATION_COLUMNS].to_csv(csv_path, index=False)
    return updated


# ----------------------------------------------------------------------
#  Transfer Coefficient Editor Backend
# ----------------------------------------------------------------------

def get_tcs(case_folder: str, sheet: str = 'TCs') -> dict:
    """Load TCs / TCs_improved with live group sums, residual/mirror flags, and Metal Wheel checks."""
    case_path = safe_repo_path(case_folder)
    if sheet not in ('TCs', 'TCs_improved'):
        raise ValueError("Sheet must be 'TCs' or 'TCs_improved'.")
    if not case_tables.exists(str(case_path), sheet):
        inp_dir = case_path / 'input_data'
        f_mtime, f_mtime_str = case_mtime_info(inp_dir)
        return {
            'exists': False, 'sheet': sheet, 'case': case_folder,
            'file_mtime': f_mtime, 'file_mtime_str': f_mtime_str,
            'history_count': len(list_snapshots('case', inp_dir)),
            'rows': [], 'groups': [], 'mw_warnings': [],
        }

    df = case_tables.read(str(case_path), sheet, dtype=str)
    processes = (
        case_tables.read(str(case_path), 'processes', dtype=str)
        if case_tables.exists(str(case_path), 'processes') else pd.DataFrame()
    )

    num = numeric_bounds(df)
    res_mask = is_residual_mask(df)
    mirror_mask, _ = detect_mirror_residuals(df)

    # Group sums for live visual feedback
    group_totals: dict[tuple, float] = {}
    if all(c in df.columns for c in RESOURCE):
        for gkey, grp in num.groupby(RESOURCE, dropna=False, sort=False):
            group_totals[gkey] = float(pd.to_numeric(grp['value'], errors='coerce').fillna(0.0).sum())

    # Map (Input_FlowID, Output_FlowID) -> process output role for 1-click DB promote
    role_map: dict[tuple[str, str], str] = {}
    if not processes.empty and {'Input_FlowID', 'Output_FlowID', 'role'}.issubset(processes.columns):
        for _, prow in processes.iterrows():
            role_map[(str(prow['Input_FlowID']).strip(), str(prow['Output_FlowID']).strip())] = str(prow['role']).strip()

    rows_out = []
    for idx, row in df.iterrows():
        gkey = tuple(row[c] for c in RESOURCE) if all(c in df.columns for c in RESOURCE) else ()
        gsum = group_totals.get(gkey, float('nan'))
        gok = (not np.isnan(gsum)) and (abs(gsum - 1.0) <= 1e-4)
        is_r = bool(res_mask[idx])
        is_m = bool(mirror_mask[idx])
        val_raw = str(row.get('value', '')).strip()
        vmin_raw = str(row.get('value_min', '')).strip()
        vmax_raw = str(row.get('value_max', '')).strip()
        if is_r and is_auto_bound(vmin_raw):
            vmin_raw = AUTO_BOUND_LABEL
        if is_r and is_auto_bound(vmax_raw):
            vmax_raw = AUTO_BOUND_LABEL

        src_orig = str(row.get('source_origin', '')).strip()
        if not src_orig:
            val_f = pd.to_numeric(val_raw, errors='coerce')
            vmin_f = pd.to_numeric(vmin_raw, errors='coerce')
            vmax_f = pd.to_numeric(vmax_raw, errors='coerce')
            src_orig, _ = classify_provenance(
                str(row.get('source', '')),
                'rule_fixed' if is_r else 'estimated',
                None if pd.isna(val_f) else float(val_f),
                None if pd.isna(vmin_f) else float(vmin_f),
                None if pd.isna(vmax_f) else float(vmax_f),
                is_residual='1' if is_r else '',
                target_key=str(row.get('TC_target_key', '')),
            )

        rec = {col: str(row.get(col, '') or '').strip() for col in df.columns}
        rec['value'] = val_raw
        rec['value_min'] = vmin_raw
        rec['value_max'] = vmax_raw
        rec['source_origin'] = src_orig
        rec['_row'] = int(idx) + 2
        rec['_is_residual'] = is_r
        rec['_auto_mirror'] = is_m
        rec['_group_sum'] = None if np.isnan(gsum) else round(gsum, 6)
        rec['_group_ok'] = gok
        rec['_blank'] = val_raw == ''
        rec['_output_role'] = role_map.get(
            (str(row.get('Input_FlowID', '')).strip(), str(row.get('Output_FlowID', '')).strip()),
            'loss' if 'loss' in str(row.get('Output_FlowID', '')).lower() else 'recovered',
        )
        rows_out.append(rec)

    # Metal Wheel checks
    local_db = LOCAL_DB_DIR if _is_private_case_path(case_folder) and LOCAL_DB_DIR.exists() else None
    mw_warnings: list[str] = []
    try:
        for w in check_metal_wheel_tcs(df, processes, local_db=local_db):
            if isinstance(w, dict):
                msg = str(w.get('message') or w.get('detail') or w)
                sev = str(w.get('severity') or 'WARNING').upper()
                flow = f"{w.get('input_flow', '')} -> {w.get('output_flow', '')}".strip(' ->')
                mat = str(w.get('target_key') or w.get('element') or '')
                prefix = f"[{sev}] " + (f"{flow} ({mat}): " if flow or mat else '')
                mw_warnings.append(f'{prefix}{msg}')
            else:
                mw_warnings.append(str(w))
    except Exception:
        pass

    unbalanced = sum(1 for v in group_totals.values() if abs(v - 1.0) > 1e-4)
    inp_dir = case_path / 'input_data'
    f_mtime, f_mtime_str = case_mtime_info(inp_dir)
    return {
        'exists': True,
        'sheet': sheet,
        'has_improved': case_tables.exists(str(case_path), 'TCs_improved'),
        'case': case_folder,
        'file_mtime': f_mtime,
        'file_mtime_str': f_mtime_str,
        'history_count': len(list_snapshots('case', inp_dir)),
        'columns': list(df.columns),
        'rows': rows_out,
        'stats': {
            'total_rows': len(rows_out),
            'blank_rows': sum(1 for r in rows_out if r['_blank']),
            'residual_rows': int(res_mask.sum()),
            'auto_mirror_rows': int(mirror_mask.sum()),
            'total_groups': len(group_totals),
            'unbalanced_groups': unbalanced,
        },
        'mw_warnings': mw_warnings,
    }


def save_tcs(
    case_folder: str,
    sheet: str,
    rows: list[dict],
    columns: list[str] | None = None,
    *,
    expected_mtime: str | None = None,
    force: bool = False,
) -> dict:
    """Save edited TC rows back into `case.xlsx` with conflict guard and auto-snapshot."""
    case_path = safe_repo_path(case_folder)
    if sheet not in ('TCs', 'TCs_improved'):
        raise ValueError("Sheet must be 'TCs' or 'TCs_improved'.")
    if not rows:
        raise ValueError('Cannot save an empty TC table.')

    inp_dir = case_path / 'input_data'
    cur_mtime, cur_human = case_mtime_info(inp_dir)
    target_name = 'case.xlsx' if (inp_dir / 'case.xlsx').exists() else f'{sheet}.csv'
    check_no_external_conflict(
        cur_mtime,
        cur_human,
        expected_mtime,
        label=f'{case_folder}/input_data/{target_name}',
        force=force,
    )

    existing = case_tables.read(str(case_path), sheet, dtype=str) if case_tables.exists(str(case_path), sheet) else None
    cols = list(columns or (list(existing.columns) if existing is not None else [k for k in rows[0] if not k.startswith('_')]))
    cols = [c for c in cols if not c.startswith('_')]
    clean_rows = []
    for r in rows:
        is_r = is_truthy_flag(r.get('is_residual', ''))
        item = {}
        for c in cols:
            v = str(r.get(c, '') or '').strip()
            if c in ('value_min', 'value_max') and is_r and is_auto_bound(v):
                v = AUTO_BOUND_LABEL
            item[c] = v
        clean_rows.append(item)

    out_df = pd.DataFrame(clean_rows, columns=cols)
    diff = compute_dataframe_diff(
        existing,
        out_df,
        key_cols=TC_DIFF_KEY_COLS,
        compare_cols=TC_DIFF_COMPARE_COLS,
    )
    snap = create_snapshot(
        'case',
        inp_dir,
        label=f'Before saving {sheet}',
        summary=diff['summary'],
    )

    if (inp_dir / f'{sheet}.csv').exists() and not (inp_dir / 'case.xlsx').exists():
        out_df.to_csv(inp_dir / f'{sheet}.csv', index=False)
    else:
        case_tables.write_sheet(str(case_path), sheet, out_df)
    refreshed = get_tcs(case_folder, sheet)
    refreshed['saved'] = True
    refreshed['diff_summary'] = diff['summary']
    refreshed['snapshot_id'] = snap['snapshot_id'] if snap else ''
    return refreshed


def autofill_tcs(
    case_folder: str,
    *,
    metal_wheel_zeros: bool = True,
    metal_wheel_tcs: bool = True,
    expected_mtime: str | None = None,
    force: bool = False,
) -> dict:
    """Fill remaining blank TCs in `case.xlsx` from the common database (+ Metal Wheel Rings 1–4)."""
    case_path = safe_repo_path(case_folder)
    inp_dir = case_path / 'input_data'
    cur_mtime, cur_human = case_mtime_info(inp_dir)
    check_no_external_conflict(
        cur_mtime,
        cur_human,
        expected_mtime,
        label=f'{case_folder}/input_data/case.xlsx',
        force=force,
    )
    snap = create_snapshot(
        'case',
        inp_dir,
        label='Before DB auto-fill',
        summary='Automatic backup before filling blank TCs from Common Database & Metal Wheel',
    )

    local_db = LOCAL_DB_DIR if _is_private_case_path(case_folder) and LOCAL_DB_DIR.exists() else None
    rep = fill_case_from_db(
        str(case_path),
        db_dir=DEFAULT_DB_DIR,
        local_db=local_db,
        fill_metal_wheel_zeros=metal_wheel_zeros,
        fill_metal_wheel_tcs=metal_wheel_tcs,
    )
    # Re-apply soft-grey formatting cleanly
    for sh in ('TCs', 'TCs_improved'):
        if case_tables.exists(str(case_path), sh):
            df = case_tables.read(str(case_path), sh, dtype=str)
            case_tables.write_sheet(str(case_path), sh, df)
    summary = {
        sh: {
            'filled': c['filled_L1'] + c['filled_L2'] + c['filled_L3'] + c.get('filled_metal_wheel', 0),
            'filled_metal_wheel': c.get('filled_metal_wheel', 0),
            'kept': c['kept'],
            'missing': c['missing'],
            'ambiguous': c['ambiguous'],
        }
        for sh, c in rep.period_counts.items()
    }
    res = get_tcs(case_folder, 'TCs')
    res['autofill_summary'] = summary
    res['snapshot_id'] = snap['snapshot_id'] if snap else ''
    return res


# ----------------------------------------------------------------------
#  Common Database & Metal Wheel Explorer Backend
# ----------------------------------------------------------------------

def get_database_table(table: str, scope: str = 'public', query: str = '', origin: str = '', limit: int = 250) -> dict:
    """Read any of the 7 database tables with search/filter and provenance counts."""
    if scope == 'local' and is_public_only():
        raise PermissionError('Local overlay is hidden in public-only mode.')
    db_dir = LOCAL_DB_DIR if scope == 'local' else DEFAULT_DB_DIR
    schema = db_editor.get_table_schema(table, db_dir, fallback_db_dir=DEFAULT_DB_DIR)
    if not db_dir.exists():
        return {
            'table': table, 'scope': scope, 'columns': [], 'rows': [],
            'total': 0, 'filtered': 0, 'origin_counts': {},
            'has_local_db': (not is_public_only()) and LOCAL_DB_DIR.exists(),
            'file_mtime': '', 'file_mtime_str': '', 'history_count': 0,
            'schema': schema,
        }

    db = read_full_database(db_dir)
    mapping = {
        'transfer_coefficients': db.tcs,
        'metal_wheel': db.metal_wheel,
        'materials': db.materials,
        'processes': db.processes,
        'translations': db.translations,
        'studies': db.studies,
        'material_rules': db.material_rules,
    }
    if table not in mapping:
        raise ValueError(f'Unknown database table: {table!r}')
    df = mapping[table].fillna('').astype(str)
    total = len(df)

    origin_counts: dict[str, int] = {}
    if 'source_origin' in df.columns:
        origin_counts = {str(k): int(v) for k, v in df['source_origin'].value_counts().items() if str(k)}

    filtered_df = df
    if origin and 'source_origin' in filtered_df.columns:
        filtered_df = filtered_df[filtered_df['source_origin'] == origin]
    q = str(query or '').strip().lower()
    if q:
        mask = filtered_df.apply(lambda col: col.str.lower().str.contains(re.escape(q), regex=True)).any(axis=1)
        filtered_df = filtered_df[mask]

    shown = filtered_df.head(max(1, min(int(limit), 1000)))
    pk_cols = schema.get('pk_cols', [])
    rows_out = []
    for rec in shown.to_dict(orient='records'):
        rec['_pk'] = {c: str(rec.get(c, '')).strip() for c in pk_cols}
        rec['_protected'] = (
            table == 'materials' and bool(str(rec.get('rawclic_materials_source', '')).strip())
        )
        rows_out.append(rec)
    d_mtime, d_mtime_str = db_mtime_info(db_dir)
    return {
        'table': table,
        'scope': scope,
        'has_local_db': (not is_public_only()) and LOCAL_DB_DIR.exists(),
        'file_mtime': d_mtime,
        'file_mtime_str': d_mtime_str,
        'history_count': len(list_snapshots('database', db_dir)),
        'schema': schema,
        'columns': list(df.columns),
        'rows': rows_out,
        'total': total,
        'filtered': len(filtered_df),
        'origin_counts': origin_counts,
    }


def save_database_row(
    table: str,
    row: dict,
    *,
    scope: str = 'public',
    mode: str = 'add',
    original_key: dict | None = None,
    expected_mtime: str | None = None,
    force: bool = False,
    expert_unlock: bool = False,
) -> dict:
    """Validate, backup, and upsert one database row (public or local overlay)."""
    if scope == 'local' and is_public_only():
        raise PermissionError('Local overlay is hidden in public-only mode.')
    if scope not in ('public', 'local'):
        raise ValueError(f'Unknown database scope: {scope!r}')
    db_dir = LOCAL_DB_DIR if scope == 'local' else DEFAULT_DB_DIR
    return db_editor.upsert_database_row(
        db_dir,
        table,
        row,
        scope=scope,
        mode=mode,
        original_key=original_key,
        expected_mtime=expected_mtime,
        force=force,
        expert_unlock=expert_unlock,
        fallback_db_dir=DEFAULT_DB_DIR,
    )


def remove_database_row(
    table: str,
    row_key: dict,
    *,
    scope: str = 'public',
    expected_mtime: str | None = None,
    force: bool = False,
    expert_unlock: bool = False,
) -> dict:
    """Validate protection/integrity, backup, and delete one database row."""
    if scope == 'local' and is_public_only():
        raise PermissionError('Local overlay is hidden in public-only mode.')
    if scope not in ('public', 'local'):
        raise ValueError(f'Unknown database scope: {scope!r}')
    db_dir = LOCAL_DB_DIR if scope == 'local' else DEFAULT_DB_DIR
    return db_editor.delete_database_row(
        db_dir,
        table,
        row_key,
        scope=scope,
        expected_mtime=expected_mtime,
        force=force,
        expert_unlock=expert_unlock,
    )


def save_translation(
    scope_db: str,
    trans_scope: str,
    raw_name: str,
    display_name: str,
    notes: str = '',
    *,
    expected_mtime: str | None = None,
    force: bool = False,
) -> dict:
    if scope_db == 'local' and is_public_only():
        raise PermissionError('Local overlay is hidden in public-only mode.')
    db_dir = LOCAL_DB_DIR if scope_db == 'local' else DEFAULT_DB_DIR
    db_dir.mkdir(parents=True, exist_ok=True)
    cur_mtime, cur_human = db_mtime_info(db_dir)
    check_no_external_conflict(
        cur_mtime,
        cur_human,
        expected_mtime,
        label=f'Common Database ({scope_db})',
        force=force,
    )
    snap = create_snapshot(
        'database',
        db_dir,
        label=f'Before label edit ({raw_name})',
        summary=f'{trans_scope}: {raw_name} → {display_name}',
    )
    count = _upsert_translations(db_dir, [{
        'scope': trans_scope,
        'raw_name': raw_name,
        'display_name': display_name,
        'notes': notes,
    }])
    # Refresh synchronized Excel workbook
    if (db_dir / 'transfer_coefficients.csv').exists():
        db = read_full_database(db_dir)
        write_database(
            db_dir, db.materials, db.processes, db.tcs,
            material_rules=db.material_rules if not db.material_rules.empty else None,
            metal_wheel=db.metal_wheel if not db.metal_wheel.empty else None,
            translations=db.translations if not db.translations.empty else None,
            studies=db.studies if not db.studies.empty else None,
        )
    new_mtime, new_human = db_mtime_info(db_dir)
    return {
        'ok': True,
        'updated': count,
        'file_mtime': new_mtime,
        'file_mtime_str': new_human,
        'history_count': len(list_snapshots('database', db_dir)),
        'snapshot_id': snap['snapshot_id'] if snap else '',
    }


# ----------------------------------------------------------------------
#  Version History & Undoable Restore Backend
# ----------------------------------------------------------------------

def _resolve_history_target(kind: str, target: str) -> tuple[Path, str]:
    """Validate and resolve a history target strictly inside the repository."""
    k = str(kind or '').strip().lower()
    t = str(target or '').strip()
    if k == 'case':
        case_path = safe_repo_path(t)
        if is_public_only() and _is_private_case_path(t):
            raise PermissionError('Private studies are hidden in public-only mode.')
        inp_dir = case_path / 'input_data'
        fname = 'case.xlsx' if (inp_dir / 'case.xlsx').exists() else 'TCs.csv'
        return inp_dir, f'{t}/input_data/{fname}'
    if k == 'database':
        scope = t.lower() or 'public'
        if scope not in ('public', 'local'):
            raise ValueError(f'Unknown database scope: {target!r}')
        if scope == 'local' and is_public_only():
            raise PermissionError('Local database overlay is hidden in public-only mode.')
        db_dir = LOCAL_DB_DIR if scope == 'local' else DEFAULT_DB_DIR
        label = 'Private Local Database (data/raw/database_local/)' if scope == 'local' else 'Public Common Database (data/database/)'
        return db_dir, label
    raise ValueError(f'Unknown history kind: {kind!r}')


def get_history(kind: str, target: str) -> dict:
    target_dir, label = _resolve_history_target(kind, target)
    snaps = list_snapshots(kind, target_dir)
    return {
        'kind': kind,
        'target': target,
        'target_label': label,
        'snapshots': snaps,
        'count': len(snaps),
    }


def preview_history(kind: str, target: str, snapshot_id: str) -> dict:
    target_dir, label = _resolve_history_target(kind, target)
    diff = preview_restore_diff(kind, target_dir, snapshot_id)
    diff['target_label'] = label
    return diff


def restore_history(kind: str, target: str, snapshot_id: str) -> dict:
    target_dir, label = _resolve_history_target(kind, target)
    res = restore_snapshot(kind, target_dir, snapshot_id)
    res['target_label'] = label
    return res


def create_manual_checkpoint(kind: str, target: str, label: str = '') -> dict:
    target_dir, target_label = _resolve_history_target(kind, target)
    clean_label = str(label or '').strip() or 'Manual checkpoint'
    snap = create_snapshot(
        kind,
        target_dir,
        label=clean_label,
        summary='Saved manually by user',
    )
    if snap is None:
        raise FileNotFoundError(f'No files available to snapshot for {target_label}.')
    return {
        'ok': True,
        'snapshot': snap,
        'target_label': target_label,
    }


# ----------------------------------------------------------------------
#  Results & Figure Gallery Backend
# ----------------------------------------------------------------------

def _read_excel_sheet_records(xlsx: Path, sheet: str, max_rows: int = 200) -> list[dict]:
    try:
        df = pd.read_excel(xlsx, sheet_name=sheet)
    except Exception:
        return []
    df = df.head(max_rows)
    out = []
    for rec in df.to_dict(orient='records'):
        clean = {}
        for k, v in rec.items():
            if pd.isna(v):
                clean[str(k)] = ''
            elif isinstance(v, (np.floating, float)):
                clean[str(k)] = round(float(v), 6)
            elif isinstance(v, (np.integer, int)):
                clean[str(k)] = int(v)
            else:
                clean[str(k)] = str(v)
        out.append(clean)
    return out


def get_results(study_id: str = '', case_folder: str = '') -> dict:
    """Return metals-first workbook tables and grouped figure gallery paths for a study."""
    scenario = ''
    if study_id:
        matches = [s for s in list_studies_detailed() if s['study_id'] == study_id]
        if matches:
            if not case_folder:
                case_folder = matches[0]['primary_folder']
            scenario = matches[0]['scenario']
    if not case_folder:
        params = current_params()
        case_folder = [p.strip() for p in params.run.data_folder.split(';') if p.strip()][0]
        scenario = params.run.scenario

    case_path = safe_repo_path(case_folder)
    xlsx = case_path / 'output_data' / 'recovery_results.xlsx'
    fig_rel_root = folder_for('figures', case_folder, scenario)
    fig_root = ROOT / fig_rel_root

    essential_figs: list[dict] = []
    deterministic_figs: list[dict] = []
    detail_figs: list[dict] = []
    if fig_root.is_dir():
        for png in sorted(fig_root.rglob('*.png')):
            rel = str(png.relative_to(ROOT)).replace('\\', '/')
            rel_in_case = str(png.relative_to(fig_root)).replace('\\', '/')
            stem = png.stem
            item = {
                'name': png.name,
                'stem': stem,
                'rel_path': rel,
                'url': f'/api/figure?path={rel}',
                'mtime': time.strftime('%Y-%m-%d %H:%M', time.localtime(png.stat().st_mtime)),
            }
            if rel_in_case.startswith('deterministic/'):
                deterministic_figs.append(item)
            elif rel_in_case.startswith('detail/'):
                detail_figs.append(item)
            else:
                essential_figs.append(item)

    # Order essential figures with material_fate, Metal Wheel (alloy + element) & total first!
    order_hint = {
        'material_fate': 0,
        'metal_wheel': 1,
        'metal_wheel_elements': 2,
        'metal_wheel_sankey': 3,
        'metal_wheel_sankey_elements': 4,
        'metal_wheel_sankey_alloying': 5,
        'total': 6,
        'recovery_rate': 7,
        'over_time': 8,
        'pdf_all': 9,
        'structure': 10,
        'structure_coefficients': 11,
    }
    essential_figs.sort(key=lambda x: (order_hint.get(x['stem'], 99), x['stem']))

    tables = {}
    if xlsx.exists():
        for sh in ('Overview', 'Recovered', 'Material fate', 'Metal Wheel',
                   'Metal Wheel (Elements)', 'Sensitivity (GSA)', 'Mass balance'):
            tables[sh] = _read_excel_sheet_records(xlsx, sh)

    return {
        'study_id': study_id,
        'case_folder': case_folder,
        'has_workbook': xlsx.exists(),
        'workbook_rel': str(xlsx.relative_to(ROOT)).replace('\\', '/'),
        'figures_dir_rel': fig_rel_root.replace('\\', '/'),
        'tables': tables,
        'figures': {
            'essential': essential_figs,
            'deterministic': deterministic_figs,
            'detail': detail_figs,
        },
    }


# ----------------------------------------------------------------------
#  Background Pipeline Runner (Live Logs + Cancel)
# ----------------------------------------------------------------------

@dataclass
class JobState:
    job_id: str
    stage: str
    study: str
    started_at: float
    status: str = 'running'  # running | done | failed | cancelled
    return_code: int | None = None
    finished_at: float | None = None
    lines: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    written: list[str] = field(default_factory=list)
    proc: subprocess.Popen | None = None
    cancel_requested: bool = False


class JobManager:
    """Runs numbered stages (`00`..`05`, `99`, or `all`) asynchronously with live log streaming."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobState] = {}

    def start(self, stage: str, *, study: str = '', draws: int | None = None,
              fill_db: bool = False, metal_wheel_zeros: bool = False,
              metal_wheel_tcs: bool = False, code_only: bool = False) -> dict:
        if stage not in STAGE_SCRIPTS and stage != 'all':
            raise ValueError(f'Unknown stage {stage!r}.')

        with self._lock:
            running = [j for j in self._jobs.values() if j.status == 'running']
            if running:
                raise RuntimeError(
                    f'Another stage ({running[0].stage}) is already running. '
                    f'Wait for it to finish or click Stop first.'
                )
            job_id = uuid.uuid4().hex[:10]
            job = JobState(job_id=job_id, stage=stage, study=study, started_at=time.time())
            self._jobs[job_id] = job

        commands = self._build_commands(
            stage, study=study, draws=draws, fill_db=fill_db,
            metal_wheel_zeros=metal_wheel_zeros,
            metal_wheel_tcs=metal_wheel_tcs, code_only=code_only,
        )
        t = threading.Thread(target=self._run_worker, args=(job, commands, study), daemon=True)
        t.start()
        return self.snapshot(job_id)

    def _build_commands(self, stage: str, *, study: str, draws: int | None,
                        fill_db: bool, metal_wheel_zeros: bool,
                        metal_wheel_tcs: bool, code_only: bool) -> list[tuple[str, list[str]]]:
        py = venv_python() if os.path.exists(venv_python()) else sys.executable
        seq = ['00', '01', '02', '03', '04'] if stage == 'all' else [stage]
        out: list[tuple[str, list[str]]] = []
        for st in seq:
            script, label = STAGE_SCRIPTS[st]
            cmd = [py, str(ROOT / script)]
            if st == '01':
                if fill_db:
                    cmd.append('--fill')
                if metal_wheel_tcs:
                    cmd.append('--metal-wheel')
                elif metal_wheel_zeros:
                    cmd.append('--metal-wheel-zeros')
            elif st == '04' and draws is not None and int(draws) > 0:
                cmd.append(f'--draws={int(draws)}')
            elif st == '99' and code_only:
                cmd.append('--code')
            elif study == 'template' and st in ('02', '03', '04'):
                cmd.append('data/reference/template')
            out.append((f'Stage {st} — {label}', cmd))
        return out

    def _run_worker(self, job: JobState, commands: list[tuple[str, list[str]]], study: str) -> None:
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        env.setdefault('MPLCONFIGDIR', '/tmp/mpl_cache')
        if study and study != 'template':
            env[STUDY_VARIABLE] = study
        elif study == 'template':
            env.pop(STUDY_VARIABLE, None)

        try:
            for title, cmd in commands:
                if job.cancel_requested:
                    break
                with self._lock:
                    job.lines.append(f'=== {title} ===')
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(ROOT),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                with self._lock:
                    job.proc = proc
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    line = raw_line.rstrip('\r\n')
                    with self._lock:
                        job.lines.append(line)
                        if len(job.lines) > 4000:
                            job.lines = job.lines[-4000:]
                        stripped = line.strip()
                        if stripped.startswith('ERROR') or 'ERROR:' in stripped or 'MemoryBudgetExceeded' in stripped:
                            job.errors.append(stripped)
                        elif stripped.startswith('WARNING'):
                            job.warnings.append(stripped)
                        elif stripped.startswith('wrote ') or stripped.startswith('figures/') or stripped.endswith('.xlsx'):
                            job.written.append(stripped)
                rc = proc.wait()
                with self._lock:
                    job.proc = None
                    job.return_code = rc
                if job.cancel_requested:
                    break
                if rc != 0:
                    with self._lock:
                        job.status = 'failed'
                        job.finished_at = time.time()
                    return
            with self._lock:
                job.status = 'cancelled' if job.cancel_requested else 'done'
                job.finished_at = time.time()
        except Exception as err:
            with self._lock:
                job.lines.append(f'ERROR: {err}')
                job.errors.append(str(err))
                job.status = 'failed'
                job.return_code = 1
                job.finished_at = time.time()

    def cancel(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f'Unknown job {job_id}')
            job.cancel_requested = True
            proc = job.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        return self.snapshot(job_id)

    def snapshot(self, job_id: str, since: int = 0) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(f'Unknown job {job_id}')
            elapsed = (job.finished_at or time.time()) - job.started_at
            return {
                'job_id': job.job_id,
                'stage': job.stage,
                'study': job.study,
                'status': job.status,
                'return_code': job.return_code,
                'elapsed_s': round(elapsed, 1),
                'total_lines': len(job.lines),
                'lines': job.lines[max(0, since):],
                'errors': job.errors[-15:],
                'warnings': job.warnings[-15:],
                'written': job.written[-25:],
            }


def open_local_path(rel_path: str) -> dict:
    """Open a whitelisted file or folder inside the repository in Excel / Finder."""
    target = safe_repo_path(rel_path)
    if sys.platform == 'darwin':
        subprocess.Popen(['open', str(target)])
    elif os.name == 'nt':
        os.startfile(str(target))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(['xdg-open', str(target)])
    return {'ok': True, 'opened': str(target.relative_to(ROOT))}
