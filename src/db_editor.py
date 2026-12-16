"""
src/db_editor.py
================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Validated Edit, Append, and Delete operations for all 7 tables of the common
recovery database (`data/database/` and optional `data/raw/database_local/`).

Design & Safety Rules:
  1. Every mutation checks `db_mtime_info()` first (`ConflictError` -> HTTP 409)
     so external Excel edits are never overwritten silently.
  2. Every mutation creates an automatic `.history/*.zip` backup before touching
     disk, writes the target CSV atomically (`os.replace`), and regenerates the
     synchronized `recovery_database.xlsx`.
  3. Rows in `materials.csv` sourced from `RAWCLICMaterials` (`rawclic_materials_source`
     non-empty) are protected: canonical classification cannot be mutated or deleted
     here; only local `aliases` and `notes` may be updated.
  4. `metal_wheel.csv` (UNEP 2013 thermodynamic reference) is read-only by default
     and requires explicit `expert_unlock=True` to edit or append.
  5. Public `studies.csv` refuses any `data_folder` pointing into `data/raw/` or
     `data/heat_pump*` so unpublished studies never leak to public GitHub.
  6. Deleting a process from `processes.csv` is blocked if any row in
     `transfer_coefficients.csv` still references its `process_id`.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile

import pandas as pd

from src.recovery_db import (
    MATERIAL_COLUMNS,
    MATERIAL_RULE_COLUMNS,
    METAL_WHEEL_COLUMNS,
    PROCESS_COLUMNS,
    SOURCE_ORIGINS,
    STUDY_COLUMNS,
    TC_DB_COLUMNS,
    TC_TYPES,
    TRANSLATION_COLUMNS,
    is_truthy_flag,
    lookup_metal_wheel,
    read_full_database,
    write_database,
)
from src.rest import KEYED_AT, ROLES
from src.sampling import AUTO_BOUND_LABEL, is_auto_bound
from src.version_history import (
    check_no_external_conflict,
    compute_dataframe_diff,
    create_snapshot,
    db_mtime_info,
    list_snapshots,
)

TABLE_FILES: dict[str, tuple[str, list[str]]] = {
    'transfer_coefficients': ('transfer_coefficients.csv', list(TC_DB_COLUMNS)),
    'processes': ('processes.csv', list(PROCESS_COLUMNS)),
    'materials': ('materials.csv', list(MATERIAL_COLUMNS)),
    'material_rules': ('material_rules.csv', list(MATERIAL_RULE_COLUMNS)),
    'translations': ('translations.csv', list(TRANSLATION_COLUMNS)),
    'studies': ('studies.csv', list(STUDY_COLUMNS)),
    'metal_wheel': ('metal_wheel.csv', list(METAL_WHEEL_COLUMNS)),
}

TABLE_PK_COLS: dict[str, tuple[str, ...]] = {
    'transfer_coefficients': ('tc_id',),
    'processes': ('process_id',),
    'materials': ('material_key', 'layer'),
    'material_rules': ('material_group', 'match_type', 'pattern'),
    'translations': ('scope', 'raw_name'),
    'studies': ('study_id',),
    'metal_wheel': ('carrier_system', 'element'),
}

MATCH_TYPES = ('exact', 'word', 'prefix', 'contains', 'regex')
TRANSLATION_SCOPES = ('component', 'flow', 'material', 'process', 'product', 'technology')
TC_PERIODS = ('current', 'improved')
TC_STATUSES = ('literature', 'estimated', 'rule_fixed', 'placeholder')
WHEEL_RINGS = (
    '1_carrier',
    '2_dissolve_alloy',
    '2_dissolve_refinable',
    '3_byproduct_dust_slag',
    '4_lost_slag_gas',
)
TRAMP_RISKS = ('none', 'low', 'high')
DEFAULT_MATERIAL_GROUPS = (
    '01_ferrous_steel',
    '02_copper_brass',
    '03_aluminium',
    '04_magnets_ree',
    '05_battery_metals',
    '06_pcb_electronics_metals',
    '90_non_metals_other',
    '99_unspecified_rest',
)

_ORIGIN_TO_STATUS = {
    'measured': 'literature',
    'peer_reviewed_literature': 'literature',
    'internet_source': 'literature',
    'pure_estimate': 'estimated',
    'physical_rule': 'rule_fixed',
    'placeholder': 'placeholder',
}


def _slug(text: str) -> str:
    return re.sub(r'[^a-z0-9]+', '_', str(text or '').strip().lower()).strip('_')


def _is_private_folder(folder_str: str) -> bool:
    for part in str(folder_str or '').split(';'):
        norm = part.strip().replace('\\', '/').lstrip('./').lower()
        if norm.startswith('data/raw/') or norm == 'data/raw' or norm.startswith('data/heat_pump'):
            return True
    return False


def _next_tc_id(df: pd.DataFrame) -> str:
    max_num = 0
    if 'tc_id' in df.columns:
        for val in df['tc_id'].astype(str):
            m = re.fullmatch(r'TC_(\d+)', val.strip())
            if m:
                max_num = max(max_num, int(m.group(1)))
    return f'TC_{max_num + 1:04d}'


def _parse_unit_float(raw: str, label: str, errors: list[str], *, required: bool = False) -> float | None:
    s = str(raw or '').strip()
    if not s:
        if required:
            errors.append(f'{label} is required.')
        return None
    try:
        v = float(s)
    except ValueError:
        errors.append(f'{label} must be a number between 0 and 1 (got {s!r}).')
        return None
    if v < -1e-9 or v > 1.0 + 1e-9:
        errors.append(f'{label} must lie in [0, 1] (got {v}).')
        return None
    return max(0.0, min(1.0, v))


def _atomic_write_csv(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_h = tempfile.NamedTemporaryFile(
        dir=str(path.parent),
        prefix=f'.{path.stem}-',
        suffix='.part',
        mode='w',
        encoding='utf-8',
        newline='',
        delete=False,
    )
    try:
        df.to_csv(tmp_h, index=False)
        tmp_h.flush()
        os.fsync(tmp_h.fileno())
        tmp_h.close()
        os.replace(tmp_h.name, path)
    except Exception:
        tmp_h.close()
        Path(tmp_h.name).unlink(missing_ok=True)
        raise


def _read_table_df(db_dir: Path, table: str) -> pd.DataFrame:
    fname, cols = TABLE_FILES[table]
    p = db_dir / fname
    if p.exists():
        df = pd.read_csv(p, dtype=str, keep_default_na=False, na_values=[])
    else:
        df = pd.DataFrame(columns=cols)
    for c in cols:
        if c not in df.columns:
            df[c] = ''
    return df[cols].copy()


def _sync_excel_if_present(db_dir: Path) -> None:
    """Regenerate `recovery_database.xlsx` whenever this DB dir carries a workbook or TC table."""
    if not ((db_dir / 'transfer_coefficients.csv').exists() or (db_dir / 'recovery_database.xlsx').exists()):
        return
    db = read_full_database(db_dir)
    write_database(
        db_dir,
        db.materials,
        db.processes,
        db.tcs,
        material_rules=db.material_rules if not db.material_rules.empty else None,
        metal_wheel=db.metal_wheel if not db.metal_wheel.empty else None,
        translations=db.translations if not db.translations.empty else None,
        studies=db.studies if not db.studies.empty else None,
    )


def get_table_schema(table: str, db_dir: Path, *, fallback_db_dir: Path | None = None) -> dict:
    """Return UI-ready schema metadata and live vocabularies for any of the 7 DB tables."""
    if table not in TABLE_FILES:
        raise ValueError(f'Unknown database table: {table!r}')

    ref_dir = db_dir if (db_dir / 'metal_wheel.csv').exists() else (fallback_db_dir or db_dir)
    mw_df = _read_table_df(ref_dir, 'metal_wheel')
    carriers = sorted({str(v).strip() for v in mw_df['carrier_system'] if str(v).strip()})

    proc_ref = db_dir if (db_dir / 'processes.csv').exists() else (fallback_db_dir or db_dir)
    proc_df = _read_table_df(proc_ref, 'processes')
    process_choices = [
        {
            'process_id': str(r['process_id']).strip(),
            'process': str(r['process']).strip(),
            'technology': str(r['technology']).strip(),
            'display_name': str(r['display_name']).strip(),
            'carrier_system': str(r['carrier_system']).strip(),
        }
        for _, r in proc_df.iterrows()
        if str(r['process_id']).strip()
    ]

    rules_ref = db_dir if (db_dir / 'material_rules.csv').exists() else (fallback_db_dir or db_dir)
    rules_df = _read_table_df(rules_ref, 'material_rules')
    mat_groups = sorted(
        set(DEFAULT_MATERIAL_GROUPS)
        | {str(v).strip() for v in rules_df['material_group'] if str(v).strip()}
    )

    if table == 'transfer_coefficients':
        return {
            'table': table,
            'singular': 'Transfer Coefficient',
            'pk_cols': list(TABLE_PK_COLS[table]),
            'editable': True,
            'read_only_default': False,
            'allow_add': True,
            'allow_delete': True,
            'policy_note': (
                'Add or edit common transfer coefficients with realistic [min, mode, max] bounds and '
                'explicit provenance. Every save runs a UNEP Metal Wheel check, backs up automatically, '
                'and syncs recovery_database.xlsx.'
            ),
            'process_choices': process_choices,
            'fields': [
                {'name': 'tc_id', 'label': 'TC ID', 'type': 'text', 'readonly_on_edit': True, 'placeholder': 'Auto-assigned (e.g. TC_1061)', 'hint': 'Leave blank when adding to auto-generate the next TC ID.'},
                {'name': 'process', 'label': 'Process', 'type': 'text', 'required': True, 'placeholder': 'e.g. copper_smelting'},
                {'name': 'technology', 'label': 'Technology', 'type': 'text', 'placeholder': 'e.g. pyro_electrorefining'},
                {'name': 'process_id', 'label': 'Process ID', 'type': 'text', 'placeholder': 'Auto-built from process + technology'},
                {'name': 'input_layer', 'label': 'Input Layer', 'type': 'select', 'options': ['', *KEYED_AT], 'default': 'component'},
                {'name': 'input_key', 'label': 'Input Key (component / wildcard)', 'type': 'text', 'placeholder': 'e.g. * or PCB'},
                {'name': 'target_layer', 'label': 'Target Layer', 'type': 'select', 'required': True, 'options': list(KEYED_AT), 'default': 'element'},
                {'name': 'target_key', 'label': 'Target Material / Element', 'type': 'text', 'required': True, 'placeholder': 'e.g. Cu, Fe, CW024A, Steel'},
                {'name': 'output_role', 'label': 'Output Role', 'type': 'select', 'required': True, 'options': list(ROLES), 'default': 'recovered'},
                {'name': 'output_stream', 'label': 'Output Stream Name', 'type': 'text', 'required': True, 'placeholder': 'e.g. cu_refined or slag'},
                {'name': 'tc_type', 'label': 'Metallurgical TC Type', 'type': 'select', 'required': True, 'options': list(TC_TYPES), 'default': 'recovery'},
                {'name': 'period', 'label': 'Period', 'type': 'select', 'options': list(TC_PERIODS), 'default': 'current'},
                {'name': 'variant', 'label': 'Variant Filter (optional)', 'type': 'text', 'placeholder': 'e.g. tc_set=own'},
                {'name': 'is_residual', 'label': 'Residual (auto = 1 − other outputs)', 'type': 'checkbox', 'default': ''},
                {'name': 'value', 'label': 'Mode (value, 0–1)', 'type': 'number', 'required': True, 'placeholder': 'e.g. 0.95'},
                {'name': 'value_min', 'label': 'Min (0–1)', 'type': 'number', 'placeholder': 'e.g. 0.90'},
                {'name': 'value_max', 'label': 'Max (0–1)', 'type': 'number', 'placeholder': 'e.g. 0.98'},
                {'name': 'source_origin', 'label': 'Evidence / Provenance Category', 'type': 'select', 'required': True, 'options': list(SOURCE_ORIGINS), 'default': 'peer_reviewed_literature'},
                {'name': 'source', 'label': 'Source Citation / URL / Basis', 'type': 'textarea', 'required': True, 'placeholder': 'Author (Year), DOI, report, or URL'},
                {'name': 'estimation_method', 'label': 'Estimation Method (required for pure_estimate)', 'type': 'textarea', 'placeholder': 'Explain how the value and [min, max] range were estimated'},
                {'name': 'origin_case', 'label': 'Origin Study / Case (optional)', 'type': 'text', 'placeholder': 'e.g. tractionmotor'},
                {'name': 'origin_input_flow', 'label': 'Origin Input Flow (optional)', 'type': 'text', 'placeholder': 'e.g. F3-5_copper'},
                {'name': 'origin_output_flow', 'label': 'Origin Output Flow (optional)', 'type': 'text', 'placeholder': 'e.g. F5-0_copper'},
            ],
        }

    if table == 'processes':
        return {
            'table': table,
            'singular': 'Process',
            'pk_cols': list(TABLE_PK_COLS[table]),
            'editable': True,
            'read_only_default': False,
            'allow_add': True,
            'allow_delete': True,
            'policy_note': (
                'Define reusable recycling & metallurgical processes and link them to UNEP Metal Wheel '
                'carrier systems. Processes still referenced by transfer coefficients cannot be deleted.'
            ),
            'fields': [
                {'name': 'process_id', 'label': 'Process ID', 'type': 'text', 'readonly_on_edit': True, 'placeholder': 'Auto-built from process + technology'},
                {'name': 'process', 'label': 'Process Name (code)', 'type': 'text', 'required': True, 'placeholder': 'e.g. copper_smelting'},
                {'name': 'technology', 'label': 'Technology (optional)', 'type': 'text', 'placeholder': 'e.g. pyro_electrorefining'},
                {'name': 'display_name', 'label': 'Plain-English Display Name', 'type': 'text', 'required': True, 'placeholder': 'e.g. Copper smelting (Pyro + electrorefining)'},
                {'name': 'carrier_system', 'label': 'UNEP Metal Wheel Carrier System', 'type': 'select', 'options': ['', *carriers], 'default': ''},
                {'name': 'default_keyed_at', 'label': 'Default Keyed-At Layer(s)', 'type': 'text', 'placeholder': 'e.g. material or element; material', 'default': 'material'},
                {'name': 'default_input_layer', 'label': 'Default Input Layer', 'type': 'select', 'options': ['', *KEYED_AT], 'default': 'component'},
                {'name': 'output_roles', 'label': 'Typical Output Roles', 'type': 'text', 'placeholder': 'e.g. recovered; loss', 'default': 'recovered; loss'},
                {'name': 'seen_in_cases', 'label': 'Seen in Cases', 'type': 'text', 'placeholder': 'e.g. tractionmotor'},
                {'name': 'notes', 'label': 'Notes', 'type': 'textarea', 'placeholder': 'Optional process description or scope notes'},
            ],
        }

    if table == 'translations':
        return {
            'table': table,
            'singular': 'Display Label',
            'pk_cols': list(TABLE_PK_COLS[table]),
            'editable': True,
            'read_only_default': False,
            'allow_add': True,
            'allow_delete': True,
            'policy_note': (
                'Map internal code identifiers (alloys, components, flows, processes) to plain-English '
                'figure and report labels. Manual labels are preserved automatically across Stage 01 syncs.'
            ),
            'fields': [
                {'name': 'scope', 'label': 'Scope', 'type': 'select', 'required': True, 'readonly_on_edit': True, 'options': list(TRANSLATION_SCOPES), 'default': 'material'},
                {'name': 'raw_name', 'label': 'Raw Code Identifier', 'type': 'text', 'required': True, 'readonly_on_edit': True, 'placeholder': 'e.g. CW024A or F3-4_ferrous'},
                {'name': 'display_name', 'label': 'Plain-English Display Name', 'type': 'text', 'required': True, 'placeholder': 'e.g. Copper (CW024A)'},
                {'name': 'canonical_key', 'label': 'Canonical Key (optional)', 'type': 'text', 'placeholder': 'Auto-derived if left blank'},
                {'name': 'notes', 'label': 'Notes', 'type': 'textarea', 'placeholder': 'Optional note on label usage'},
            ],
        }

    if table == 'material_rules':
        return {
            'table': table,
            'singular': 'Material Classification Rule',
            'pk_cols': list(TABLE_PK_COLS[table]),
            'editable': True,
            'read_only_default': False,
            'allow_add': True,
            'allow_delete': True,
            'policy_note': (
                'Priority rules keep secondary raw materials (metals/alloys, rank < 90) strictly ahead of '
                'non-metals (rank ≥ 90). Regex patterns are syntax-checked before saving.'
            ),
            'fields': [
                {'name': 'priority_rank', 'label': 'Priority Rank (metals < 90, non-metals ≥ 90)', 'type': 'number', 'required': True, 'default': '10'},
                {'name': 'material_group', 'label': 'Material Group', 'type': 'select', 'required': True, 'readonly_on_edit': True, 'options': mat_groups, 'default': '01_ferrous_steel'},
                {'name': 'is_metal', 'label': 'Metal / Secondary Raw Material', 'type': 'checkbox', 'default': 'True'},
                {'name': 'match_type', 'label': 'Match Type', 'type': 'select', 'required': True, 'readonly_on_edit': True, 'options': list(MATCH_TYPES), 'default': 'contains'},
                {'name': 'pattern', 'label': 'Pattern', 'type': 'text', 'required': True, 'readonly_on_edit': True, 'placeholder': 'e.g. brass or ^CW\\d+'},
                {'name': 'canonical_resource', 'label': 'Canonical Resource', 'type': 'text', 'required': True, 'placeholder': 'e.g. copper, steel, aluminium'},
                {'name': 'display_name', 'label': 'Group Display Name', 'type': 'text', 'required': True, 'placeholder': 'e.g. Copper & brass alloys'},
                {'name': 'notes', 'label': 'Notes', 'type': 'textarea', 'placeholder': 'Why this rule exists'},
            ],
        }

    if table == 'studies':
        return {
            'table': table,
            'singular': 'Study Registry Entry',
            'pk_cols': list(TABLE_PK_COLS[table]),
            'editable': True,
            'read_only_default': False,
            'allow_add': True,
            'allow_delete': True,
            'policy_note': (
                'Register or edit product studies shown in the dropdowns. Public studies.csv blocks private '
                'data/raw/ paths automatically so unpublished datasets never leak to public GitHub.'
            ),
            'fields': [
                {'name': 'study_id', 'label': 'Study ID', 'type': 'text', 'required': True, 'readonly_on_edit': True, 'placeholder': 'e.g. solar_pv_modules'},
                {'name': 'data_folder', 'label': 'Data Folder(s) (semicolon-separated)', 'type': 'text', 'required': True, 'placeholder': 'e.g. data/my_study or data/raw/my_private_study'},
                {'name': 'scenario', 'label': 'Default Scenario (optional)', 'type': 'text', 'placeholder': 'e.g. BAU'},
                {'name': 'years', 'label': 'Default Years (optional)', 'type': 'text', 'placeholder': 'e.g. 2025-2070, 5'},
                {'name': 'variants', 'label': 'Variants (optional)', 'type': 'text', 'placeholder': 'e.g. tc_set=own'},
                {'name': 'resources', 'label': 'Focus Resources (semicolon-separated)', 'type': 'text', 'placeholder': 'e.g. Cu; Al; Fe; Nd'},
                {'name': 'combine_title', 'label': 'Plain-English Title', 'type': 'text', 'required': True, 'placeholder': 'e.g. Solar PV Modules'},
                {'name': 'description', 'label': 'Description', 'type': 'textarea', 'placeholder': 'Short summary of scope and routes'},
                {'name': 'harvest_public', 'label': 'Include in Public DB Harvest', 'type': 'checkbox', 'default': 'False'},
            ],
        }

    if table == 'materials':
        return {
            'table': table,
            'singular': 'Material Entry',
            'pk_cols': list(TABLE_PK_COLS[table]),
            'editable': True,
            'read_only_default': False,
            'allow_add': True,
            'allow_delete': True,
            'protect_rawclic': True,
            'policy_note': (
                'Rows sourced from RAWCLICMaterials are protected (canonical fields locked; only local '
                'aliases and notes can be edited). You can also add new custom materials.'
            ),
            'fields': [
                {'name': 'material_key', 'label': 'Material Key', 'type': 'text', 'required': True, 'readonly_on_edit': True, 'protected_lock': True, 'placeholder': 'e.g. S235JR or NdFeB'},
                {'name': 'layer', 'label': 'Layer', 'type': 'select', 'required': True, 'readonly_on_edit': True, 'protected_lock': True, 'options': list(KEYED_AT), 'default': 'material'},
                {'name': 'priority_rank', 'label': 'Priority Rank', 'type': 'number', 'required': True, 'protected_lock': True, 'default': '10'},
                {'name': 'material_group', 'label': 'Material Group', 'type': 'select', 'required': True, 'protected_lock': True, 'options': mat_groups, 'default': '01_ferrous_steel'},
                {'name': 'is_metal', 'label': 'Metal / Secondary Raw Material', 'type': 'checkbox', 'protected_lock': True, 'default': 'True'},
                {'name': 'canonical_resource', 'label': 'Canonical Resource', 'type': 'text', 'required': True, 'protected_lock': True, 'placeholder': 'e.g. steel, copper, aluminium'},
                {'name': 'display_name', 'label': 'Plain-English Display Name', 'type': 'text', 'required': True, 'protected_lock': True, 'placeholder': 'e.g. Structural steel (S235JR)'},
                {'name': 'aliases', 'label': 'Aliases (semicolon-separated)', 'type': 'text', 'placeholder': 'e.g. St37; EN 10025'},
                {'name': 'rawclic_materials_source', 'label': 'RAWCLICMaterials Source (read-only)', 'type': 'text', 'readonly_always': True},
                {'name': 'seen_in_cases', 'label': 'Seen in Cases', 'type': 'text', 'protected_lock': True},
                {'name': 'notes', 'label': 'Notes', 'type': 'textarea', 'placeholder': 'Local notes or alloy details'},
            ],
        }

    # metal_wheel
    return {
        'table': table,
        'singular': 'Metal Wheel Entry',
        'pk_cols': list(TABLE_PK_COLS[table]),
        'editable': True,
        'read_only_default': True,
        'allow_add': True,
        'allow_delete': True,
        'policy_note': (
            'UNEP (2013) Metal Wheel thermodynamic reference table — locked read-only by default to '
            'prevent accidental edits. Enable "Unlock Expert Editing" only when adding or refining metallurgical rules.'
        ),
        'fields': [
            {'name': 'carrier_system', 'label': 'Carrier System', 'type': 'text', 'required': True, 'readonly_on_edit': True, 'placeholder': 'e.g. Cu_smelting'},
            {'name': 'carrier_resource', 'label': 'Carrier Base Metal', 'type': 'text', 'required': True, 'placeholder': 'e.g. copper'},
            {'name': 'element', 'label': 'Element', 'type': 'text', 'required': True, 'readonly_on_edit': True, 'placeholder': 'e.g. Ag, Au, Bi, Sn'},
            {'name': 'wheel_ring', 'label': 'Metal Wheel Ring', 'type': 'select', 'required': True, 'options': list(WHEEL_RINGS), 'default': '2_dissolve_refinable'},
            {'name': 'default_tc_type', 'label': 'Default TC Type', 'type': 'select', 'required': True, 'options': list(TC_TYPES), 'default': 'recovery'},
            {'name': 'fate_phase', 'label': 'Thermodynamic Fate Phase', 'type': 'text', 'required': True, 'placeholder': 'e.g. anode_slime, slag, alloy_solution'},
            {'name': 'tramp_risk', 'label': 'Tramp-Element Risk', 'type': 'select', 'required': True, 'options': list(TRAMP_RISKS), 'default': 'none'},
            {'name': 'separable_byproduct', 'label': 'Separable Byproduct', 'type': 'checkbox', 'default': 'False'},
            {'name': 'typical_recovery_min', 'label': 'Typical Recovery / Retention Min (0–1)', 'type': 'number', 'required': False, 'placeholder': 'e.g. 0.90 (0.00 for Ring 4)'},
            {'name': 'typical_recovery_mode', 'label': 'Typical Recovery / Retention Mode (0–1)', 'type': 'number', 'required': False, 'placeholder': 'e.g. 0.94 (0.00 for Ring 4)'},
            {'name': 'typical_recovery_max', 'label': 'Typical Recovery / Retention Max (0–1)', 'type': 'number', 'required': False, 'placeholder': 'e.g. 0.97 (0.00 for Ring 4)'},
            {'name': 'main_tc_min', 'label': 'Main Alloy Stream TC Min (0–1)', 'type': 'number', 'required': False, 'placeholder': 'e.g. 0.95 (stays in metal)'},
            {'name': 'main_tc_max', 'label': 'Main Alloy Stream TC Max (0–1)', 'type': 'number', 'required': False, 'placeholder': 'e.g. 0.99 (stays in metal)'},
            {'name': 'side_tc_min', 'label': 'Side Byproduct Stream TC Min (0–1)', 'type': 'number', 'required': False, 'placeholder': 'e.g. 0.30 (e.g. Waelz / slimes)'},
            {'name': 'side_tc_max', 'label': 'Side Byproduct Stream TC Max (0–1)', 'type': 'number', 'required': False, 'placeholder': 'e.g. 0.85 (e.g. Waelz / slimes)'},
            {'name': 'side_stream', 'label': 'Side Byproduct Stream', 'type': 'text', 'required': False, 'placeholder': 'e.g. EAF/BOF dust -> Waelz kiln -> Zn smelter'},
            {'name': 'loss_sink', 'label': 'Loss Sink (Chemical Form)', 'type': 'text', 'required': False, 'placeholder': 'e.g. Al2O3 in steel slag'},
            {'name': 'source', 'label': 'Reference Source', 'type': 'textarea', 'required': True, 'placeholder': 'e.g. UNEP (2013) Metal Wheel'},
            {'name': 'notes', 'label': 'Notes', 'type': 'textarea', 'placeholder': 'Metallurgical partitioning explanation'},
        ],
    }


def _match_pk_mask(df: pd.DataFrame, pk_cols: tuple[str, ...], key_vals: dict[str, str]) -> pd.Series:
    mask = pd.Series(True, index=df.index)
    for col in pk_cols:
        target = str(key_vals.get(col, '') or '').strip()
        mask &= df[col].astype(str).str.strip() == target
    return mask


def _bool_str(val) -> str:
    return 'True' if is_truthy_flag(val) else 'False'


def _validate_row(
    table: str,
    raw_row: dict,
    *,
    scope: str,
    mode: str,
    existing_df: pd.DataFrame,
    existing_match: dict | None,
    db_dir: Path,
    fallback_db_dir: Path | None,
) -> tuple[dict[str, str], list[str], list[str]]:
    """Validate and normalize one row for `table`; returns `(clean_row, errors, warnings)`."""
    _, cols = TABLE_FILES[table]
    errors: list[str] = []
    warnings: list[str] = []
    rec: dict[str, str] = {c: str(raw_row.get(c, '') or '').strip() for c in cols}

    if table == 'transfer_coefficients':
        if mode == 'add' and not rec['tc_id']:
            rec['tc_id'] = _next_tc_id(existing_df)
        elif not rec['tc_id']:
            errors.append('TC ID is required.')

        if not rec['process']:
            errors.append('Process name is required.')
        if not rec['process_id'] and rec['process']:
            p_slug = _slug(rec['process'])
            t_slug = _slug(rec['technology'])
            rec['process_id'] = f'{p_slug}__{t_slug}' if t_slug else p_slug

        if rec['input_layer'] and rec['input_layer'] not in KEYED_AT:
            errors.append(f"Input Layer must be one of {KEYED_AT} (got {rec['input_layer']!r}).")
        if rec['target_layer'] not in KEYED_AT:
            errors.append(f"Target Layer must be one of {KEYED_AT} (got {rec['target_layer']!r}).")
        if not rec['target_key']:
            errors.append('Target Material / Element is required.')
        if rec['output_role'] not in ROLES:
            errors.append(f"Output Role must be one of {ROLES} (got {rec['output_role']!r}).")
        if not rec['output_stream']:
            errors.append('Output Stream Name is required.')
        if rec['tc_type'] not in TC_TYPES:
            errors.append(f"TC Type must be one of {TC_TYPES} (got {rec['tc_type']!r}).")
        if not rec['period']:
            rec['period'] = 'current'
        if rec['period'] not in TC_PERIODS:
            errors.append(f"Period must be 'current' or 'improved' (got {rec['period']!r}).")

        is_res = is_truthy_flag(rec['is_residual'])
        rec['is_residual'] = '1' if is_res else ''
        v_mode = _parse_unit_float(rec['value'], 'Mode (value)', errors, required=True)
        if is_res:
            if is_auto_bound(rec['value_min']):
                rec['value_min'] = AUTO_BOUND_LABEL
            else:
                _parse_unit_float(rec['value_min'], 'Min', errors, required=False)
            if is_auto_bound(rec['value_max']):
                rec['value_max'] = AUTO_BOUND_LABEL
            else:
                _parse_unit_float(rec['value_max'], 'Max', errors, required=False)
        else:
            v_min = _parse_unit_float(rec['value_min'], 'Min', errors, required=False)
            v_max = _parse_unit_float(rec['value_max'], 'Max', errors, required=False)
            if (v_min is None) != (v_max is None):
                errors.append('Provide both Min and Max bounds (or leave both blank for a fixed rule).')
            elif v_min is not None and v_max is not None and v_mode is not None:
                if v_min > v_mode + 1e-9 or v_mode > v_max + 1e-9:
                    errors.append(
                        f'Bounds must satisfy Min ≤ Mode ≤ Max (got [{v_min}, {v_mode}, {v_max}]).'
                    )
                elif rec['source_origin'] == 'pure_estimate' and abs(v_max - v_min) < 1e-9 and v_mode not in (0.0, 1.0):
                    warnings.append(
                        'Pure estimate has zero uncertainty width (Min = Max). Consider setting realistic [Min, Max] bounds.'
                    )
            elif v_min is None and v_max is None and rec['source_origin'] != 'physical_rule' and v_mode not in (None, 0.0, 1.0):
                warnings.append(
                    'Min and Max bounds are blank — Monte Carlo will treat this value as fixed unless bounds are added.'
                )

        if rec['source_origin'] not in SOURCE_ORIGINS:
            errors.append(f"Evidence category must be one of {SOURCE_ORIGINS} (got {rec['source_origin']!r}).")
        else:
            if not rec['status'] or rec['status'] not in TC_STATUSES:
                rec['status'] = _ORIGIN_TO_STATUS.get(rec['source_origin'], 'estimated')
            if rec['source_origin'] in ('measured', 'peer_reviewed_literature', 'internet_source') and not rec['source']:
                errors.append(f"Source citation or URL is required for '{rec['source_origin']}'.")
            if rec['source_origin'] == 'pure_estimate' and not rec['estimation_method']:
                errors.append("Estimation Method is required when provenance is 'pure_estimate'.")
            if not rec['source']:
                errors.append('Source / Basis is required.')

        # Live UNEP Metal Wheel thermodynamic sanity check (non-blocking warning!)
        if not errors and v_mode is not None:
            ref_dir = db_dir if (db_dir / 'metal_wheel.csv').exists() else (fallback_db_dir or db_dir)
            proc_ref = db_dir if (db_dir / 'processes.csv').exists() else (fallback_db_dir or db_dir)
            procs = _read_table_df(proc_ref, 'processes')
            mw = _read_table_df(ref_dir, 'metal_wheel')
            p_hit = procs[procs['process_id'].str.strip() == rec['process_id']]
            carrier = str(p_hit.iloc[0]['carrier_system']).strip() if not p_hit.empty else ''
            if carrier and not mw.empty:
                entry = lookup_metal_wheel(carrier, rec['target_key'], rec['target_layer'], metal_wheel=mw)
                if entry is not None:
                    ring = str(entry.get('wheel_ring', '')).strip()
                    tramp = str(entry.get('tramp_risk', '')).strip().lower()
                    if ring == '4_lost_slag_gas' and rec['output_role'] == 'recovered' and v_mode > 1e-6:
                        warnings.append(
                            f"UNEP Metal Wheel Alert: {rec['target_key']} is Ring-4 (thermodynamically lost to "
                            f"slag/gas) in {carrier}, yet value={v_mode} enters a recovered stream."
                        )
                    elif ring == '2_dissolve_alloy' and rec['tc_type'] == 'recovery' and rec['output_role'] == 'recovered':
                        warnings.append(
                            f"UNEP Metal Wheel Note: {rec['target_key']} dissolves into the {carrier} alloy phase "
                            f"(Ring 2) — consider tc_type='retention' unless separately refined."
                        )
                    if tramp == 'high' and rec['output_role'] == 'recovered' and v_mode > 1e-6:
                        warnings.append(
                            f"UNEP Metal Wheel Tramp Risk: {rec['target_key']} has HIGH tramp-element risk in {carrier}."
                        )

    elif table == 'processes':
        if not rec['process']:
            errors.append('Process Name is required.')
        if not rec['process_id'] and rec['process']:
            p_slug = _slug(rec['process'])
            t_slug = _slug(rec['technology'])
            rec['process_id'] = f'{p_slug}__{t_slug}' if t_slug else p_slug
        if not rec['display_name']:
            errors.append('Plain-English Display Name is required.')
        if rec['carrier_system']:
            ref_dir = db_dir if (db_dir / 'metal_wheel.csv').exists() else (fallback_db_dir or db_dir)
            mw = _read_table_df(ref_dir, 'metal_wheel')
            valid_carriers = {str(v).strip() for v in mw['carrier_system'] if str(v).strip()}
            if valid_carriers and rec['carrier_system'] not in valid_carriers:
                errors.append(
                    f"Carrier system {rec['carrier_system']!r} is not in metal_wheel.csv "
                    f"(valid: {', '.join(sorted(valid_carriers))})."
                )

    elif table == 'translations':
        if rec['scope'] not in TRANSLATION_SCOPES:
            errors.append(f"Scope must be one of {TRANSLATION_SCOPES} (got {rec['scope']!r}).")
        if not rec['raw_name']:
            errors.append('Raw Code Identifier is required.')
        if not rec['display_name']:
            errors.append('Plain-English Display Name is required.')
        if not rec['canonical_key'] and rec['raw_name']:
            rec['canonical_key'] = _slug(rec['raw_name'])
        rec['origin'] = 'manual'

    elif table == 'material_rules':
        try:
            rank = int(float(rec['priority_rank']))
            if rank < 1 or rank > 999:
                errors.append('Priority Rank must be an integer between 1 and 999.')
            else:
                rec['priority_rank'] = str(rank)
        except ValueError:
            errors.append(f"Priority Rank must be an integer (got {rec['priority_rank']!r}).")
        rec['is_metal'] = _bool_str(rec['is_metal'])
        if rec['is_metal'] == 'True' and rec['priority_rank'].isdigit() and int(rec['priority_rank']) >= 90:
            warnings.append('Metals normally use priority_rank < 90 so they sort strictly ahead of non-metals.')
        if not rec['material_group']:
            errors.append('Material Group is required.')
        if rec['match_type'] not in MATCH_TYPES:
            errors.append(f"Match Type must be one of {MATCH_TYPES} (got {rec['match_type']!r}).")
        if not rec['pattern']:
            errors.append('Pattern is required.')
        elif rec['match_type'] == 'regex':
            try:
                re.compile(rec['pattern'])
            except re.error as err:
                errors.append(f'Invalid regex pattern: {err}')
        if not rec['canonical_resource']:
            errors.append('Canonical Resource is required.')
        if not rec['display_name']:
            errors.append('Group Display Name is required.')

    elif table == 'studies':
        sid = rec['study_id']
        if not sid or not re.fullmatch(r'[A-Za-z0-9_-]+', sid):
            errors.append('Study ID must contain only letters, numbers, underscores, or hyphens (no spaces).')
        if not rec['data_folder']:
            errors.append('Data Folder is required.')
        if not rec['combine_title']:
            errors.append('Plain-English Title is required.')
        rec['harvest_public'] = _bool_str(rec['harvest_public'])
        if scope == 'public' and _is_private_folder(rec['data_folder']):
            errors.append(
                'Refused: private paths (data/raw/... or data/heat_pump*) cannot be registered in the '
                'public database. Switch Database Scope to "Private Local Overlay" instead.'
            )

    elif table == 'materials':
        # RAWCLICMaterials protection: canonical fields are locked on imported rows!
        if existing_match and str(existing_match.get('rawclic_materials_source', '')).strip():
            preserved = dict(existing_match)
            preserved['aliases'] = rec['aliases']
            preserved['notes'] = rec['notes']
            return preserved, [], []
        if not rec['material_key']:
            errors.append('Material Key is required.')
        if rec['layer'] not in KEYED_AT:
            errors.append(f"Layer must be one of {KEYED_AT} (got {rec['layer']!r}).")
        try:
            rank = int(float(rec['priority_rank']))
            if rank < 1 or rank > 999:
                errors.append('Priority Rank must be an integer between 1 and 999.')
            else:
                rec['priority_rank'] = str(rank)
        except ValueError:
            errors.append(f"Priority Rank must be an integer (got {rec['priority_rank']!r}).")
        if not rec['material_group']:
            errors.append('Material Group is required.')
        rec['is_metal'] = _bool_str(rec['is_metal'])
        if not rec['canonical_resource']:
            errors.append('Canonical Resource is required.')
        if not rec['display_name']:
            errors.append('Plain-English Display Name is required.')
        # Never allow web edits to fabricate a RAWCLICMaterials provenance tag
        rec['rawclic_materials_source'] = ''

    elif table == 'metal_wheel':
        if not rec['carrier_system']:
            errors.append('Carrier System is required.')
        if not rec['carrier_resource']:
            errors.append('Carrier Base Metal is required.')
        if not rec['element']:
            errors.append('Element is required.')
        if rec['wheel_ring'] not in WHEEL_RINGS:
            errors.append(f"Metal Wheel Ring must be one of {WHEEL_RINGS} (got {rec['wheel_ring']!r}).")
        if rec['default_tc_type'] not in TC_TYPES:
            errors.append(f"Default TC Type must be one of {TC_TYPES} (got {rec['default_tc_type']!r}).")
        if not rec['fate_phase']:
            errors.append('Thermodynamic Fate Phase is required.')
        if rec['tramp_risk'] not in TRAMP_RISKS:
            errors.append(f"Tramp Risk must be one of {TRAMP_RISKS} (got {rec['tramp_risk']!r}).")
        rec['separable_byproduct'] = _bool_str(rec['separable_byproduct'])
        mw_min = _parse_unit_float(rec['typical_recovery_min'], 'Typical Recovery Min', errors, required=False)
        mw_mode = _parse_unit_float(rec['typical_recovery_mode'], 'Typical Recovery Mode', errors, required=False)
        mw_max = _parse_unit_float(rec['typical_recovery_max'], 'Typical Recovery Max', errors, required=False)
        if any(v is not None for v in (mw_min, mw_mode, mw_max)):
            if mw_mode is None:
                errors.append('Typical Recovery Mode is required when Min or Max is set.')
            else:
                lo = mw_mode if mw_min is None else mw_min
                hi = mw_mode if mw_max is None else mw_max
                if lo > mw_mode + 1e-9 or mw_mode > hi + 1e-9:
                    errors.append(
                        f'Metal Wheel typical bounds must satisfy Min ≤ Mode ≤ Max (got [{lo}, {mw_mode}, {hi}]).'
                    )
                if rec['wheel_ring'] == '4_lost_slag_gas' and hi > 1e-6:
                    warnings.append(
                        'Ring-4 elements normally have typical_recovery = 0.00 (thermodynamically lost to slag/gas).'
                    )
                rec['typical_recovery_min'] = f'{lo:.2f}'
                rec['typical_recovery_mode'] = f'{mw_mode:.2f}'
                rec['typical_recovery_max'] = f'{hi:.2f}'
        elif rec['wheel_ring'] == '4_lost_slag_gas':
            rec['typical_recovery_min'] = '0.00'
            rec['typical_recovery_mode'] = '0.00'
            rec['typical_recovery_max'] = '0.00'
        for lo_c, hi_c, lbl in (
            ('main_tc_min', 'main_tc_max', 'Main TC'),
            ('side_tc_min', 'side_tc_max', 'Side TC'),
        ):
            v_lo = _parse_unit_float(rec[lo_c], f'{lbl} Min', errors, required=False)
            v_hi = _parse_unit_float(rec[hi_c], f'{lbl} Max', errors, required=False)
            if v_lo is not None and v_hi is not None and v_lo > v_hi + 1e-9:
                errors.append(f'{lbl} Min must be ≤ {lbl} Max (got [{v_lo}, {v_hi}]).')
            if v_lo is not None:
                rec[lo_c] = f'{v_lo:.2f}'
            if v_hi is not None:
                rec[hi_c] = f'{v_hi:.2f}'
        if not rec['source']:
            errors.append('Reference Source is required.')

    return rec, errors, warnings


def upsert_database_row(
    db_dir: Path,
    table: str,
    row: dict,
    *,
    scope: str = 'public',
    mode: str = 'add',
    original_key: dict | None = None,
    expected_mtime: str | None = None,
    force: bool = False,
    expert_unlock: bool = False,
    fallback_db_dir: Path | None = None,
) -> dict:
    """Validate, snapshot, upsert one row into `table`, and sync `recovery_database.xlsx`."""
    if table not in TABLE_FILES:
        raise ValueError(f'Unknown database table: {table!r}')
    if table == 'metal_wheel' and not expert_unlock:
        raise PermissionError(
            'metal_wheel.csv is locked read-only by default. Enable "Unlock Expert Editing" to edit it.'
        )
    if mode not in ('add', 'edit'):
        raise ValueError("mode must be 'add' or 'edit'.")

    db_dir.mkdir(parents=True, exist_ok=True)
    cur_mtime, cur_human = db_mtime_info(db_dir)
    check_no_external_conflict(
        cur_mtime,
        cur_human,
        expected_mtime,
        label=f'Common Database ({scope})',
        force=force,
    )

    fname, cols = TABLE_FILES[table]
    pk_cols = TABLE_PK_COLS[table]
    df = _read_table_df(db_dir, table)

    existing_match: dict | None = None
    edit_mask = pd.Series(False, index=df.index)
    if mode == 'edit':
        key_lookup = original_key if isinstance(original_key, dict) and original_key else {c: row.get(c, '') for c in pk_cols}
        edit_mask = _match_pk_mask(df, pk_cols, key_lookup)
        if not edit_mask.any():
            raise FileNotFoundError(f'Could not find existing row in {table} matching {key_lookup}.')
        existing_match = df.loc[edit_mask].iloc[0].to_dict()

    clean_row, errors, warnings = _validate_row(
        table,
        row,
        scope=scope,
        mode=mode,
        existing_df=df,
        existing_match=existing_match,
        db_dir=db_dir,
        fallback_db_dir=fallback_db_dir,
    )
    if errors:
        raise ValueError('Validation failed:\n' + '\n'.join(f'• {e}' for e in errors))

    new_key = {c: clean_row[c] for c in pk_cols}
    dup_mask = _match_pk_mask(df, pk_cols, new_key)
    if mode == 'add' and dup_mask.any():
        key_str = ', '.join(f'{c}={new_key[c]!r}' for c in pk_cols)
        raise ValueError(f'A row with {key_str} already exists in {table}. Use Edit instead.')
    if mode == 'edit' and (dup_mask & ~edit_mask).any():
        key_str = ', '.join(f'{c}={new_key[c]!r}' for c in pk_cols)
        raise ValueError(f'Cannot rename key: another row with {key_str} already exists in {table}.')

    if mode == 'edit':
        out_df = df.copy()
        first_idx = out_df.index[edit_mask][0]
        for c in cols:
            out_df.at[first_idx, c] = clean_row[c]
    else:
        out_df = pd.concat([df, pd.DataFrame([clean_row], columns=cols)], ignore_index=True)

    diff = compute_dataframe_diff(df, out_df, key_cols=pk_cols)
    key_label = ' / '.join(new_key.values())
    verb = 'Edit' if mode == 'edit' else 'Add'
    snap = create_snapshot(
        'database',
        db_dir,
        label=f'Before {verb} {table} ({key_label[:28]})',
        summary=f'{fname}: {diff["summary"]}',
    )

    _atomic_write_csv(db_dir / fname, out_df[cols])
    _sync_excel_if_present(db_dir)

    new_mtime, new_human = db_mtime_info(db_dir)
    return {
        'ok': True,
        'action': mode,
        'table': table,
        'row': clean_row,
        'diff_summary': diff['summary'],
        'warnings': warnings,
        'file_mtime': new_mtime,
        'file_mtime_str': new_human,
        'history_count': len(list_snapshots('database', db_dir)),
        'snapshot_id': snap['snapshot_id'] if snap else '',
    }


def delete_database_row(
    db_dir: Path,
    table: str,
    row_key: dict,
    *,
    scope: str = 'public',
    expected_mtime: str | None = None,
    force: bool = False,
    expert_unlock: bool = False,
) -> dict:
    """Safely delete one row after protection, referential integrity, and conflict checks."""
    if table not in TABLE_FILES:
        raise ValueError(f'Unknown database table: {table!r}')
    if table == 'metal_wheel' and not expert_unlock:
        raise PermissionError(
            'metal_wheel.csv is locked read-only by default. Enable "Unlock Expert Editing" to delete rows.'
        )

    cur_mtime, cur_human = db_mtime_info(db_dir)
    check_no_external_conflict(
        cur_mtime,
        cur_human,
        expected_mtime,
        label=f'Common Database ({scope})',
        force=force,
    )

    fname, cols = TABLE_FILES[table]
    pk_cols = TABLE_PK_COLS[table]
    df = _read_table_df(db_dir, table)
    mask = _match_pk_mask(df, pk_cols, row_key or {})
    if not mask.any():
        raise FileNotFoundError(f'Row not found in {table}: {row_key}')

    target_rec = df.loc[mask].iloc[0].to_dict()
    if table == 'materials' and str(target_rec.get('rawclic_materials_source', '')).strip():
        raise PermissionError(
            f"Material {target_rec.get('material_key')!r} comes from RAWCLICMaterials and cannot be deleted."
        )

    # Referential integrity: block deleting a process still referenced by TCs
    if table == 'processes':
        pid = str(target_rec.get('process_id', '')).strip()
        tc_df = _read_table_df(db_dir, 'transfer_coefficients')
        ref_count = int((tc_df['process_id'].astype(str).str.strip() == pid).sum())
        if ref_count > 0:
            raise ValueError(
                f'Cannot delete process {pid!r}: {ref_count} transfer coefficient row(s) still reference it. '
                f'Update or remove those TC rows first.'
            )

    first_idx = df.index[mask][0]
    out_df = df.drop(index=[first_idx]).reset_index(drop=True)
    key_label = ' / '.join(str(target_rec.get(c, '')).strip() for c in pk_cols)
    snap = create_snapshot(
        'database',
        db_dir,
        label=f'Before Delete {table} ({key_label[:28]})',
        summary=f'{fname}: -1 removed ({key_label})',
    )

    _atomic_write_csv(db_dir / fname, out_df[cols])
    _sync_excel_if_present(db_dir)

    new_mtime, new_human = db_mtime_info(db_dir)
    return {
        'ok': True,
        'action': 'delete',
        'table': table,
        'deleted_key': {c: str(target_rec.get(c, '')).strip() for c in pk_cols},
        'file_mtime': new_mtime,
        'file_mtime_str': new_human,
        'history_count': len(list_snapshots('database', db_dir)),
        'snapshot_id': snap['snapshot_id'] if snap else '',
    }
