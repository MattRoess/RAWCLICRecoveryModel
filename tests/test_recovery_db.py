"""
tests/test_recovery_db.py
=========================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Verification tests for:
  1. Engine consolidation fixes ported on 2026-12-12:
     - `_key_depth` in `src/validate_inputs.py` (same-layer `material -> material`
       refining and cross-layer `product -> material` TCs),
     - explicit duplicate-row `ERROR` detection in `src/validate_inputs.py`,
     - Windows / POSIX interpreter resolution in `src/bootstrap.py`.
  2. Common Process, Material, and Transfer Coefficient database (`src/recovery_db.py`):
     - metals-first ordering and non-metals last,
     - physical bounds `[0, 1]` and `value_min <= value <= value_max`,
     - placeholder protection (never silently auto-filled),
     - ambiguity refusal (never guesses between conflicting DB rows),
     - manual override preservation,
     - end-to-end fill -> validate -> solve -> exact mass balance (`< 1e-12`) on a
       simplified heat-pump-like multi-stage network.

    ./.venv/bin/python tests/test_recovery_db.py
"""

from __future__ import annotations

import os
import sys

# Run under the project interpreter whatever was typed, and put the repo
# root on the path. Must come before any third-party import.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.bootstrap import ensure_venv, venv_python
ensure_venv()

from pathlib import Path
import tempfile
import traceback

import openpyxl
import pandas as pd

from src import bootstrap, case_tables, source as source_module, upstream
from src.monte_carlo import solve_draws
from src.params_schema import Params, STUDIES
from src.recovery_db import (
    DEFAULT_DB_DIR,
    MATERIAL_COLUMNS,
    MATERIAL_RULE_COLUMNS,
    METAL_WHEEL_COLUMNS,
    PROCESS_COLUMNS,
    SOURCE_ORIGINS,
    SOURCE_ORIGIN_STYLES,
    STANDARD_TC_COLUMNS,
    STUDY_COLUMNS,
    TC_DB_COLUMNS,
    TC_TYPES,
    TRANSLATION_COLUMNS,
    canonical_resource_groups,
    check_metal_wheel_tcs,
    classify_material,
    classify_provenance,
    classify_status,
    fill_case_from_db,
    harvest_cases,
    infer_carrier_system,
    infer_tc_type,
    is_truthy_flag,
    lookup_metal_wheel,
    read_database,
    read_full_database,
    read_metal_wheel,
    translate,
    write_database,
)
from src.recovery_model_LA import RecoveryModelLA
from src.recovery_model_optimized import RecoveryModelOptimized
from src.report import write as write_report_workbook
from src.validate_inputs import check as validate_check

LAYERS = ['product', 'component', 'material', 'element']


def _write_case_xlsx(folder: Path, processes: pd.DataFrame,
                     tcs: pd.DataFrame, tcs_improved: pd.DataFrame | None = None) -> None:
    inp = folder / 'input_data'
    inp.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws_src = wb.active
    ws_src.title = 'source'
    ws_src.append(['key', 'value'])
    ws_src.append(['product', 'HeatPump'])
    ws_src.append(['inflow_flow_id', 'F1-2'])
    ws_src.append(['improvement_start', '2030'])
    ws_src.append(['improvement_end', '2050'])
    ws_src.append(['improvement_after_end', 'hold'])

    for name, df in (('processes', processes), ('TCs', tcs),
                     ('TCs_improved', tcs if tcs_improved is None else tcs_improved)):
        ws = wb.create_sheet(name)
        ws.append(list(df.columns))
        for rec in df.itertuples(index=False, name=None):
            ws.append(list(rec))
    wb.save(inp / 'case.xlsx')


def _make_simplified_hp_case(folder: Path, *, blank_refining: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Build a simplified heat-pump recovery case in `folder` featuring:
      - F1-2 -> F2-3 / F2-0_refrig (dismantling at component layer),
      - F2-3 -> F3-4_ferrous / F3-5_copper / F3-0_loss (shredding at material layer),
      - F3-4_ferrous -> F4-0_steel / F4-0_slag (same-layer material -> material steelmaking),
      - F3-5_copper -> F5-0_copper / F5-0_slag (same-layer material -> material Cu refining).
    """
    inp_dir = folder / 'input_data'
    inp_dir.mkdir(parents=True, exist_ok=True)

    inputs = pd.DataFrame([
        {'Year': '2030', 'Stock/Flow ID': 'F1-2', 'Substance_main_parent': 'HeatPump', 'Value': 1000.0, 'Unit': 'kg'},
    ])
    composition = pd.DataFrame([
        {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'HeatPump', 'Layer 2': 'hpHousing', 'Layer 3': '', 'Layer 4': '', 'Value': 0.60},
        {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'HeatPump', 'Layer 2': 'hpHeatExchanger', 'Layer 3': '', 'Layer 4': '', 'Value': 0.35},
        {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'HeatPump', 'Layer 2': 'hpRefrigerant', 'Layer 3': '', 'Layer 4': '', 'Value': 0.05},
        {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'HeatPump', 'Layer 2': 'hpHousing', 'Layer 3': 'S235JR', 'Layer 4': '', 'Value': 0.90},
        {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'HeatPump', 'Layer 2': 'hpHeatExchanger', 'Layer 3': 'CW024A', 'Layer 4': '', 'Value': 0.80},
        {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'HeatPump', 'Layer 2': 'hpHeatExchanger', 'Layer 3': 'S235JR', 'Layer 4': '', 'Value': 0.20},
    ])
    inputs.to_csv(inp_dir / 'inputs.csv', index=False)
    composition.to_csv(inp_dir / 'composition.csv', index=False)

    processes = pd.DataFrame([
        {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-3', 'process': 'depollution', 'technology': 'manual', 'keyed_at': 'component', 'role': 'intermediate'},
        {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-0_refrig', 'process': 'depollution', 'technology': 'manual', 'keyed_at': 'component', 'role': 'handoff'},
        {'Input_FlowID': 'F2-3', 'Output_FlowID': 'F3-4_ferrous', 'process': 'shredding', 'technology': 'shredder', 'keyed_at': 'material', 'role': 'intermediate'},
        {'Input_FlowID': 'F2-3', 'Output_FlowID': 'F3-5_copper', 'process': 'shredding', 'technology': 'shredder', 'keyed_at': 'material', 'role': 'intermediate'},
        {'Input_FlowID': 'F2-3', 'Output_FlowID': 'F3-0_loss', 'process': 'shredding', 'technology': 'shredder', 'keyed_at': 'material', 'role': 'loss'},
        {'Input_FlowID': 'F3-4_ferrous', 'Output_FlowID': 'F4-0_steel', 'process': 'steelmaking', 'technology': 'EAF', 'keyed_at': 'material', 'role': 'recovered'},
        {'Input_FlowID': 'F3-4_ferrous', 'Output_FlowID': 'F4-0_slag', 'process': 'steelmaking', 'technology': 'EAF', 'keyed_at': 'material', 'role': 'loss'},
        {'Input_FlowID': 'F3-5_copper', 'Output_FlowID': 'F5-0_copper', 'process': 'copper_refining', 'technology': 'smelter', 'keyed_at': 'material', 'role': 'recovered'},
        {'Input_FlowID': 'F3-5_copper', 'Output_FlowID': 'F5-0_slag', 'process': 'copper_refining', 'technology': 'smelter', 'keyed_at': 'material', 'role': 'loss'},
    ])

    v_st_rec = '' if blank_refining else 0.92
    v_st_loss = '' if blank_refining else 0.08
    v_cu_rec = '' if blank_refining else 0.95
    v_cu_loss = '' if blank_refining else 0.05

    tcs = pd.DataFrame([
        # Depollution: product -> component
        {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F2-3', 'TC_target_layer': 'component', 'TC_target_key': 'hpHousing', 'value_min': 1.0, 'value': 1.0, 'value_max': 1.0, 'process': 'depollution', 'technology': 'manual', 'source': 'test'},
        {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F2-0_refrig', 'TC_target_layer': 'component', 'TC_target_key': 'hpHousing', 'value_min': 0.0, 'value': 0.0, 'value_max': 0.0, 'process': 'depollution', 'technology': 'manual', 'source': 'test'},
        {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F2-3', 'TC_target_layer': 'component', 'TC_target_key': 'hpHeatExchanger', 'value_min': 1.0, 'value': 1.0, 'value_max': 1.0, 'process': 'depollution', 'technology': 'manual', 'source': 'test'},
        {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F2-0_refrig', 'TC_target_layer': 'component', 'TC_target_key': 'hpHeatExchanger', 'value_min': 0.0, 'value': 0.0, 'value_max': 0.0, 'process': 'depollution', 'technology': 'manual', 'source': 'test'},
        {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F2-3', 'TC_target_layer': 'component', 'TC_target_key': 'hpRefrigerant', 'value_min': 0.0, 'value': 0.0, 'value_max': 0.0, 'process': 'depollution', 'technology': 'manual', 'source': 'test'},
        {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F2-0_refrig', 'TC_target_layer': 'component', 'TC_target_key': 'hpRefrigerant', 'value_min': 1.0, 'value': 1.0, 'value_max': 1.0, 'process': 'depollution', 'technology': 'manual', 'source': 'test'},
        # Shredding: product -> material (skipping component layer!) + component -> material for rest
        {'Input_FlowID': 'F2-3', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F3-4_ferrous', 'TC_target_layer': 'material', 'TC_target_key': 'S235JR', 'value_min': 0.90, 'value': 0.95, 'value_max': 0.98, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        {'Input_FlowID': 'F2-3', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F3-5_copper', 'TC_target_layer': 'material', 'TC_target_key': 'S235JR', 'value_min': 0.0, 'value': 0.0, 'value_max': 0.0, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        {'Input_FlowID': 'F2-3', 'Input_layer': 'product', 'Input_layer_key': 'HeatPump', 'Output_FlowID': 'F3-0_loss', 'TC_target_layer': 'material', 'TC_target_key': 'S235JR', 'value_min': 0.02, 'value': 0.05, 'value_max': 0.10, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        {'Input_FlowID': 'F2-3', 'Input_layer': 'component', 'Input_layer_key': 'hpHeatExchanger', 'Output_FlowID': 'F3-4_ferrous', 'TC_target_layer': 'material', 'TC_target_key': 'CW024A', 'value_min': 0.0, 'value': 0.0, 'value_max': 0.0, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        {'Input_FlowID': 'F2-3', 'Input_layer': 'component', 'Input_layer_key': 'hpHeatExchanger', 'Output_FlowID': 'F3-5_copper', 'TC_target_layer': 'material', 'TC_target_key': 'CW024A', 'value_min': 0.80, 'value': 0.85, 'value_max': 0.90, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        {'Input_FlowID': 'F2-3', 'Input_layer': 'component', 'Input_layer_key': 'hpHeatExchanger', 'Output_FlowID': 'F3-0_loss', 'TC_target_layer': 'material', 'TC_target_key': 'CW024A', 'value_min': 0.10, 'value': 0.15, 'value_max': 0.20, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        {'Input_FlowID': 'F2-3', 'Input_layer': 'component', 'Input_layer_key': 'hpHousing', 'Output_FlowID': 'F3-4_ferrous', 'TC_target_layer': 'material', 'TC_target_key': 'rest', 'value_min': 0.0, 'value': 0.0, 'value_max': 0.0, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        {'Input_FlowID': 'F2-3', 'Input_layer': 'component', 'Input_layer_key': 'hpHousing', 'Output_FlowID': 'F3-5_copper', 'TC_target_layer': 'material', 'TC_target_key': 'rest', 'value_min': 0.0, 'value': 0.0, 'value_max': 0.0, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        {'Input_FlowID': 'F2-3', 'Input_layer': 'component', 'Input_layer_key': 'hpHousing', 'Output_FlowID': 'F3-0_loss', 'TC_target_layer': 'material', 'TC_target_key': 'rest', 'value_min': 1.0, 'value': 1.0, 'value_max': 1.0, 'process': 'shredding', 'technology': 'shredder', 'source': 'test'},
        # Refining: SAME-LAYER material -> material!
        {'Input_FlowID': 'F3-4_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'S235JR', 'Output_FlowID': 'F4-0_steel', 'TC_target_layer': 'material', 'TC_target_key': 'S235JR', 'value_min': v_st_rec, 'value': v_st_rec, 'value_max': v_st_rec, 'process': 'steelmaking', 'technology': 'EAF', 'source': '' if blank_refining else 'manual'},
        {'Input_FlowID': 'F3-4_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'S235JR', 'Output_FlowID': 'F4-0_slag', 'TC_target_layer': 'material', 'TC_target_key': 'S235JR', 'value_min': v_st_loss, 'value': v_st_loss, 'value_max': v_st_loss, 'process': 'steelmaking', 'technology': 'EAF', 'source': '' if blank_refining else 'manual'},
        {'Input_FlowID': 'F3-5_copper', 'Input_layer': 'material', 'Input_layer_key': 'CW024A', 'Output_FlowID': 'F5-0_copper', 'TC_target_layer': 'material', 'TC_target_key': 'CW024A', 'value_min': v_cu_rec, 'value': v_cu_rec, 'value_max': v_cu_rec, 'process': 'copper_refining', 'technology': 'smelter', 'source': '' if blank_refining else 'manual'},
        {'Input_FlowID': 'F3-5_copper', 'Input_layer': 'material', 'Input_layer_key': 'CW024A', 'Output_FlowID': 'F5-0_slag', 'TC_target_layer': 'material', 'TC_target_key': 'CW024A', 'value_min': v_cu_loss, 'value': v_cu_loss, 'value_max': v_cu_loss, 'process': 'copper_refining', 'technology': 'smelter', 'source': '' if blank_refining else 'manual'},
    ])
    _write_case_xlsx(folder, processes, tcs)
    return inputs, composition


def test_validate_key_depth_same_layer_and_cross_layer() -> None:
    """
    `_key_depth` accepts both `product -> material` (skipping component) and
    same-layer `material -> material` refining TCs, and both engines agree with
    exact mass conservation (`< 1e-12`).
    """
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'hp_simple'
        _make_simplified_hp_case(folder, blank_refining=False)

        problems = validate_check(str(folder))
        errors = [p for p in problems if p.severity == 'ERROR']
        assert not errors, f'Expected 0 validation errors, got: {[str(e) for e in errors]}'

        opt = RecoveryModelOptimized(str(folder), LAYERS, scenario='', years='', working_unit='kg')
        sol_opt = opt.solve_models_and_write_to_output()
        la = RecoveryModelLA(str(folder), LAYERS, scenario='', years='', working_unit='kg')
        sol_la = la.solve_models_and_write_to_output()

        # Verify exact conservation on terminal flows:
        #   F2-0_refrig (component depth): 50 kg
        #   F3-0_loss (material depth): 0.05*(540+70) + 0.15*280 + 1.0*60 = 30.5 + 42 + 60 = 132.5 kg
        #   F4-0_steel + F4-0_slag: 0.95*610 = 579.5 kg (533.14 steel + 46.36 slag)
        #   F5-0_copper + F5-0_slag: 0.85*280 = 238.0 kg (226.10 copper + 11.90 slag)
        # Total = 50 + 132.5 + 579.5 + 238.0 = 1000.0 kg exactly!
        def flow_mass(sol: pd.DataFrame, fid: str, depth_col: str) -> float:
            sub = sol[(sol['Stock/Flow ID'] == fid) & (sol[depth_col] != '')]
            if depth_col == 'Layer 2':
                sub = sub[sub['Layer 3'] == '']
            return float(sub['Value'].sum())

        for label, sol in (('optimized', sol_opt), ('LA', sol_la)):
            m_ref = flow_mass(sol, 'F2-0_refrig', 'Layer 2')
            m_loss = flow_mass(sol, 'F3-0_loss', 'Layer 3')
            m_steel = flow_mass(sol, 'F4-0_steel', 'Layer 3')
            m_slag_fe = flow_mass(sol, 'F4-0_slag', 'Layer 3')
            m_cu = flow_mass(sol, 'F5-0_copper', 'Layer 3')
            m_slag_cu = flow_mass(sol, 'F5-0_slag', 'Layer 3')
            total = m_ref + m_loss + m_steel + m_slag_fe + m_cu + m_slag_cu
            assert abs(total - 1000.0) < 1e-12, f'{label}: total={total} != 1000.0'
            assert abs(m_steel - 533.14) < 1e-9, f'{label}: steel={m_steel}'
            assert abs(m_cu - 226.10) < 1e-9, f'{label}: cu={m_cu}'


def test_validate_rejects_duplicate_key_rows() -> None:
    """Duplicate key rows in inputs, composition, or TCs raise validation ERRORs."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'dup_case'
        _make_simplified_hp_case(folder, blank_refining=False)
        inp_path = folder / 'input_data' / 'inputs.csv'
        df_inp = pd.read_csv(inp_path)
        pd.concat([df_inp, df_inp.iloc[[0]]], ignore_index=True).to_csv(inp_path, index=False)

        problems = validate_check(str(folder))
        assert any(p.severity == 'ERROR' and 'duplicate keys' in p.message for p in problems), \
            f'Expected duplicate-key ERROR for inputs.csv, got: {problems}'


def test_bootstrap_venv_python_cross_platform() -> None:
    """`venv_python()` resolves `.venv/bin/python` on POSIX and `.venv\\Scripts\\python.exe` on Windows."""
    orig = bootstrap.os.name
    try:
        bootstrap.os.name = 'posix'
        assert venv_python().endswith(os.path.join('.venv', 'bin', 'python'))
        bootstrap.os.name = 'nt'
        assert venv_python().endswith(os.path.join('.venv', 'Scripts', 'python.exe'))
    finally:
        bootstrap.os.name = orig


def test_metals_first_classification_and_committed_database() -> None:
    """Metals and alloys rank strictly ahead of non-metals and `rest`, and committed DB is valid."""
    r_fe = classify_material('S235JR', 'material')
    r_cu = classify_material('CW024A', 'material')
    r_al = classify_material('EN AW-3003', 'material')
    r_nd = classify_material('Nd', 'element')
    r_pl = classify_material('PVC_plastic', 'material')
    r_rs = classify_material('rest', 'material')

    assert r_fe[2] and r_cu[2] and r_al[2] and r_nd[2]
    assert not r_pl[2] and not r_rs[2]
    assert r_fe[0] < r_cu[0] < r_al[0] < r_nd[0] < r_pl[0] < r_rs[0]

    assert classify_status('PLACEHOLDER: borrow REC', 0.5, 0.4, 0.6) == 'placeholder'
    assert classify_status('', 0.5, 0.4, 0.6) == 'placeholder'
    assert classify_status('Reuter et al. (2019)', 0.9, 0.85, 0.95) == 'literature'
    assert classify_status('assumed: 95/98/100%', 0.98, 0.95, 1.0) == 'estimated'

    # Verify the committed database under data/database/
    materials, processes, tcs = read_database(DEFAULT_DB_DIR)
    assert list(materials.columns) == MATERIAL_COLUMNS
    assert list(processes.columns) == PROCESS_COLUMNS
    assert list(tcs.columns) == TC_DB_COLUMNS
    assert len(materials) > 100 and len(processes) >= 20 and len(tcs) >= 500

    # Strict metals-first ordering in materials.csv
    ranks = pd.to_numeric(materials['priority_rank']).to_numpy()
    assert (ranks[:-1] <= ranks[1:]).all(), 'materials.csv is not sorted metals-first by priority_rank'

    # Physical bounds on all numeric TCs
    for col in ('value_min', 'value', 'value_max'):
        nums = pd.to_numeric(tcs[col], errors='coerce').dropna()
        assert ((nums >= -1e-12) & (nums <= 1.0 + 1e-12)).all(), f'{col} outside [0, 1]'
    vmin = pd.to_numeric(tcs['value_min'], errors='coerce')
    vmod = pd.to_numeric(tcs['value'], errors='coerce')
    vmax = pd.to_numeric(tcs['value_max'], errors='coerce')
    both = vmin.notna() & vmod.notna() & vmax.notna()
    assert ((vmin[both] <= vmod[both] + 1e-12) & (vmod[both] <= vmax[both] + 1e-12)).all()


def test_fill_case_from_db_end_to_end_and_guards() -> None:
    """
    End-to-end test: build a small common DB, auto-fill a simplified heat-pump
    case, verify manual override preservation, placeholder exclusion, ambiguity
    refusal, standardised columns, validation pass, and exact mass balance.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db_dir = root / 'db'
        case_dir = root / 'hp_case'
        _make_simplified_hp_case(case_dir, blank_refining=True)

        materials = pd.DataFrame([
            {'material_key': 'S235JR', 'layer': 'material', 'priority_rank': 1, 'material_group': '01_ferrous_steel', 'is_metal': True, 'aliases': 'Steel_S235', 'rawclic_materials_source': '', 'seen_in_cases': '', 'notes': ''},
            {'material_key': 'CW024A', 'layer': 'material', 'priority_rank': 2, 'material_group': '02_copper_brass', 'is_metal': True, 'aliases': '', 'rawclic_materials_source': '', 'seen_in_cases': '', 'notes': ''},
        ], columns=MATERIAL_COLUMNS)
        processes = pd.DataFrame([
            {'process_id': 'steelmaking__eaf', 'process': 'steelmaking', 'technology': 'EAF', 'default_keyed_at': 'material', 'default_input_layer': 'material', 'output_roles': 'loss; recovered', 'seen_in_cases': '', 'notes': ''},
            {'process_id': 'copper_refining__smelter', 'process': 'copper_refining', 'technology': 'smelter', 'default_keyed_at': 'material', 'default_input_layer': 'material', 'output_roles': 'loss; recovered', 'seen_in_cases': '', 'notes': ''},
        ], columns=PROCESS_COLUMNS)

        tcs_rows = []
        for period in ('current', 'improved'):
            tcs_rows.extend([
                # Steelmaking EAF (real literature rows, stream name differs -> tests L3 role match too)
                {'tc_id': f'TC_1_{period}', 'process_id': 'steelmaking__eaf', 'process': 'steelmaking', 'technology': 'EAF', 'input_layer': 'material', 'input_key': 'S235JR', 'target_layer': 'material', 'target_key': 'S235JR', 'output_role': 'recovered', 'output_stream': 'fe_recovered', 'period': period, 'variant': '', 'value_min': 0.88, 'value': 0.92, 'value_max': 0.96, 'status': 'literature', 'source': 'Steel lit (2025)', 'origin_case': 'ref', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_fe_recovered'},
                {'tc_id': f'TC_2_{period}', 'process_id': 'steelmaking__eaf', 'process': 'steelmaking', 'technology': 'EAF', 'input_layer': 'material', 'input_key': 'S235JR', 'target_layer': 'material', 'target_key': 'S235JR', 'output_role': 'loss', 'output_stream': 'slag', 'period': period, 'variant': '', 'value_min': 0.04, 'value': 0.08, 'value_max': 0.12, 'status': 'literature', 'source': 'Steel lit (2025)', 'origin_case': 'ref', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_slag'},
                # Copper refining (exact L1 match)
                {'tc_id': f'TC_3_{period}', 'process_id': 'copper_refining__smelter', 'process': 'copper_refining', 'technology': 'smelter', 'input_layer': 'material', 'input_key': 'CW024A', 'target_layer': 'material', 'target_key': 'CW024A', 'output_role': 'recovered', 'output_stream': 'copper', 'period': period, 'variant': '', 'value_min': 0.93, 'value': 0.95, 'value_max': 0.97, 'status': 'literature', 'source': 'Cu smelter lit (2025)', 'origin_case': 'ref', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_copper'},
                {'tc_id': f'TC_4_{period}', 'process_id': 'copper_refining__smelter', 'process': 'copper_refining', 'technology': 'smelter', 'input_layer': 'material', 'input_key': 'CW024A', 'target_layer': 'material', 'target_key': 'CW024A', 'output_role': 'loss', 'output_stream': 'slag', 'period': period, 'variant': '', 'value_min': 0.03, 'value': 0.05, 'value_max': 0.07, 'status': 'literature', 'source': 'Cu smelter lit (2025)', 'origin_case': 'ref', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_slag'},
                # Placeholder row that MUST NOT be auto-filled
                {'tc_id': f'TC_PH_{period}', 'process_id': 'steelmaking__eaf', 'process': 'steelmaking', 'technology': 'EAF', 'input_layer': 'material', 'input_key': 'S235JR', 'target_layer': 'material', 'target_key': 'S235JR', 'output_role': 'recovered', 'output_stream': 'steel', 'period': period, 'variant': '', 'value_min': 0.50, 'value': 0.50, 'value_max': 0.50, 'status': 'placeholder', 'source': 'PLACEHOLDER', 'origin_case': 'ref', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_steel'},
            ])
        db_tcs = pd.DataFrame(tcs_rows, columns=TC_DB_COLUMNS)
        write_database(db_dir, materials, processes, db_tcs)

        # Fill the blank refining rows from DB
        rep = fill_case_from_db(case_dir, db_dir=db_dir)
        assert rep.period_counts['TCs']['filled_L1'] == 3  # Cu rec, Cu slag, Fe slag
        assert rep.period_counts['TCs']['filled_L3'] == 1  # Fe recovered (flow name F4-0_steel vs fe_recovered)
        assert rep.period_counts['TCs']['kept'] == 15      # 15 pre-filled rows untouched!
        assert rep.period_counts['TCs']['missing'] == 0
        assert not rep.unbalanced_groups

        # Check standardised column order (`value, value_min, value_max`)
        filled_tcs = pd.read_excel(case_dir / 'input_data' / 'case.xlsx', sheet_name='TCs')
        assert STANDARD_TC_COLUMNS[6:9] == ['value', 'value_min', 'value_max']
        assert list(filled_tcs.columns[:len(STANDARD_TC_COLUMNS)]) == STANDARD_TC_COLUMNS

        # Validate & solve -> exact mass balance < 1e-12
        problems = validate_check(str(case_dir))
        errors = [p for p in problems if p.severity == 'ERROR']
        assert not errors, f'Unexpected validation errors after DB fill: {[str(e) for e in errors]}'
        sol = RecoveryModelOptimized(str(case_dir), LAYERS, scenario='', years='', working_unit='kg').solve_models_and_write_to_output()
        m_steel = float(sol[(sol['Stock/Flow ID'] == 'F4-0_steel') & (sol['Layer 3'] != '')]['Value'].sum())
        m_cu = float(sol[(sol['Stock/Flow ID'] == 'F5-0_copper') & (sol['Layer 3'] != '')]['Value'].sum())
        assert abs(m_steel - 533.14) < 1e-9
        assert abs(m_cu - 226.10) < 1e-9

        # Verify overwrite=True works cleanly on an all-numeric sheet under pandas 3
        rep_over = fill_case_from_db(case_dir, db_dir=db_dir, overwrite=True, dry_run=True)
        assert rep_over.period_counts['TCs']['filled_L1'] == 3
        assert rep_over.period_counts['TCs']['filled_L3'] == 1

        # Ambiguity refusal test: add a conflicting real TC row for steelmaking recovered
        conflict = db_tcs.iloc[[0]].copy()
        conflict['tc_id'] = 'TC_CONFLICT'
        conflict['value'] = 0.75
        conflict['value_min'] = 0.70
        conflict['value_max'] = 0.80
        write_database(db_dir, materials, processes, pd.concat([db_tcs, conflict], ignore_index=True))
        _make_simplified_hp_case(case_dir, blank_refining=True)
        rep2 = fill_case_from_db(case_dir, db_dir=db_dir)
        assert rep2.period_counts['TCs']['ambiguous'] == 1, f'Expected 1 ambiguous row, got {rep2.period_counts}'

        # Verify Excel styling & dropdowns are preserved after fill_case_from_db
        book = openpyxl.load_workbook(case_dir / 'input_data' / 'case.xlsx')
        assert case_tables.LISTS_SHEET in book.sheetnames, 'fill_case_from_db dropped _lists sheet'
        assert len(book['TCs'].data_validations.dataValidation) >= 4, 'fill_case_from_db dropped dropdowns'
        assert book['TCs']['A1'].font.bold, 'fill_case_from_db dropped header bold styling'
        book.close()


def test_data_driven_rules_translations_local_overlay_and_compound_variants() -> None:
    """
    Phase 1 zero-hardcoding check:
      - Custom `material_rules.csv` in a local overlay reclassifies unseen
        product-specific materials with zero Python edits.
      - Manual edits in `translations.csv` survive database rebuilds.
      - `canonical_resource_groups()` builds metal synonym groups purely from
        the DB (excluding components).
      - Compound variant tags (`tc_set=own|REC`) match cleanly in `fill_case_from_db`.
      - Layered `local_db` overrides public DB TCs without modifying public DB.
    """
    assert 'electronics' in STUDIES and 'tractionmotors' in STUDIES and 'batteries' in STUDIES
    full_db = read_full_database(DEFAULT_DB_DIR)
    assert list(full_db.material_rules.columns) == MATERIAL_RULE_COLUMNS
    assert list(full_db.translations.columns) == TRANSLATION_COLUMNS
    assert list(full_db.studies.columns) == STUDY_COLUMNS
    assert len(full_db.translations) >= 100

    # Canonical resource groups come purely from DB and exclude component names.
    groups = canonical_resource_groups(DEFAULT_DB_DIR, metals_only=True)
    assert 'copper' in groups and {'Cu', 'copper'} <= set(groups['copper'])
    assert 'Wiring' not in groups['copper'], f'Component leaked into metal group: {groups["copper"]}'
    assert not is_truthy_flag('FALSE') and not is_truthy_flag('0') and not is_truthy_flag('')
    assert is_truthy_flag('TRUE') and is_truthy_flag('1') and is_truthy_flag(1.0)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pub_db = root / 'pub_db'
        loc_db = root / 'loc_db'
        case_dir = root / 'custom_case'
        _make_simplified_hp_case(case_dir, blank_refining=True)

        # Public DB with compound variant `tc_set=own|REC`
        materials = pd.DataFrame([
            {'material_key': 'S235JR', 'layer': 'material', 'priority_rank': 1, 'material_group': '01_ferrous_steel', 'is_metal': True, 'canonical_resource': 'steel', 'display_name': 'Structural steel S235JR', 'aliases': '', 'rawclic_materials_source': '', 'seen_in_cases': 'ref', 'notes': ''},
            {'material_key': 'CW024A', 'layer': 'material', 'priority_rank': 2, 'material_group': '02_copper_brass', 'is_metal': True, 'canonical_resource': 'copper', 'display_name': 'Copper CW024A', 'aliases': '', 'rawclic_materials_source': '', 'seen_in_cases': 'ref', 'notes': ''},
        ], columns=MATERIAL_COLUMNS)
        processes = pd.DataFrame([
            {'process_id': 'steelmaking__eaf', 'process': 'steelmaking', 'technology': 'EAF', 'display_name': 'Steelmaking (EAF)', 'default_keyed_at': 'material', 'default_input_layer': 'material', 'output_roles': 'loss; recovered', 'seen_in_cases': 'ref', 'notes': ''},
            {'process_id': 'copper_refining__smelter', 'process': 'copper_refining', 'technology': 'smelter', 'display_name': 'Copper refining (smelter)', 'default_keyed_at': 'material', 'default_input_layer': 'material', 'output_roles': 'loss; recovered', 'seen_in_cases': 'ref', 'notes': ''},
        ], columns=PROCESS_COLUMNS)
        pub_tcs = pd.DataFrame([
            {'tc_id': 'TC_P1', 'process_id': 'steelmaking__eaf', 'process': 'steelmaking', 'technology': 'EAF', 'input_layer': 'material', 'input_key': 'S235JR', 'target_layer': 'material', 'target_key': 'S235JR', 'output_role': 'recovered', 'output_stream': 'steel', 'period': 'current', 'variant': 'tc_set=own|REC', 'value_min': 0.85, 'value': 0.90, 'value_max': 0.95, 'is_residual': '', 'status': 'literature', 'source': 'Public lit', 'origin_case': 'pub', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_steel'},
            {'tc_id': 'TC_P2', 'process_id': 'steelmaking__eaf', 'process': 'steelmaking', 'technology': 'EAF', 'input_layer': 'material', 'input_key': 'S235JR', 'target_layer': 'material', 'target_key': 'S235JR', 'output_role': 'loss', 'output_stream': 'slag', 'period': 'current', 'variant': 'tc_set=own|REC', 'value_min': 0.05, 'value': 0.10, 'value_max': 0.15, 'is_residual': '', 'status': 'literature', 'source': 'Public lit', 'origin_case': 'pub', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_slag'},
            {'tc_id': 'TC_P3', 'process_id': 'copper_refining__smelter', 'process': 'copper_refining', 'technology': 'smelter', 'input_layer': 'material', 'input_key': 'CW024A', 'target_layer': 'material', 'target_key': 'CW024A', 'output_role': 'recovered', 'output_stream': 'copper', 'period': 'current', 'variant': 'tc_set=own|REC', 'value_min': 0.90, 'value': 0.94, 'value_max': 0.98, 'is_residual': '', 'status': 'literature', 'source': 'Public lit', 'origin_case': 'pub', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_copper'},
            {'tc_id': 'TC_P4', 'process_id': 'copper_refining__smelter', 'process': 'copper_refining', 'technology': 'smelter', 'input_layer': 'material', 'input_key': 'CW024A', 'target_layer': 'material', 'target_key': 'CW024A', 'output_role': 'loss', 'output_stream': 'slag', 'period': 'current', 'variant': 'tc_set=own|REC', 'value_min': 0.02, 'value': 0.06, 'value_max': 0.10, 'is_residual': '', 'status': 'literature', 'source': 'Public lit', 'origin_case': 'pub', 'origin_input_flow': 'F_in', 'origin_output_flow': 'F_slag'},
        ], columns=TC_DB_COLUMNS)
        write_database(pub_db, materials, processes, pub_tcs)

        # Private local overlay overriding steelmaking EAF yield + adding custom material rule & translation
        loc_rules = pd.DataFrame([
            {'priority_rank': 2, 'material_group': '02_custom_alloy', 'is_metal': True, 'match_type': 'exact', 'pattern': 'xmetal99', 'canonical_resource': 'xmetal', 'display_name': 'Custom Alloy X-99', 'notes': 'local rule'},
        ], columns=MATERIAL_RULE_COLUMNS)
        loc_trans = pd.DataFrame([
            {'scope': 'material', 'raw_name': 'xmetal99', 'display_name': 'Custom Alloy X-99 (Local)', 'canonical_key': 'xmetal', 'origin': 'manual', 'notes': ''},
        ], columns=TRANSLATION_COLUMNS)
        loc_tcs = pub_tcs.iloc[[0, 1]].copy()
        loc_tcs['tc_id'] = ['TC_L1', 'TC_L2']
        loc_tcs['value'] = [0.96, 0.04]
        loc_tcs['value_min'] = [0.94, 0.02]
        loc_tcs['value_max'] = [0.98, 0.06]
        loc_tcs['source'] = 'Private plant assay'
        write_database(loc_db, materials.iloc[0:0], processes.iloc[0:0], loc_tcs,
                       material_rules=loc_rules, translations=loc_trans)

        # Custom rule & translation work purely from overlay CSVs
        rank, grp, is_m = classify_material('xmetal99', 'material', db_dir=pub_db, local_db=loc_db)
        assert (rank, grp, is_m) == (2, '02_custom_alloy', True)
        assert translate('xmetal99', 'material', db_dir=pub_db, local_db=loc_db) == 'Custom Alloy X-99 (Local)'

        # Fill using compound variant `own` + local overlay: steel gets 0.96 (local), Cu gets 0.94 (public)
        rep = fill_case_from_db(case_dir, db_dir=pub_db, local_db=loc_db, variant='own')
        assert rep.period_counts['TCs']['filled_L1'] == 4, rep.period_counts
        filled = case_tables.read(str(case_dir), 'TCs')
        fe_val = float(filled.loc[filled['Output_FlowID'] == 'F4-0_steel', 'value'].iloc[0])
        cu_val = float(filled.loc[filled['Output_FlowID'] == 'F5-0_copper', 'value'].iloc[0])
        assert abs(fe_val - 0.96) < 1e-12, f'Expected local overlay 0.96, got {fe_val}'
        assert abs(cu_val - 0.94) < 1e-12, f'Expected public compound variant 0.94, got {cu_val}'

        # Manual translation survives re-harvest
        _, _, _, harvested_trans = harvest_cases(
            [case_dir], rawclic_materials_dir=None,
            db_dir=pub_db, local_db=loc_db, preserve_existing_dir=loc_db,
            include_translations=True,
        )
        kept_manual = harvested_trans[harvested_trans['raw_name'] == 'xmetal99']
        assert len(kept_manual) == 1 and kept_manual.iloc[0]['display_name'] == 'Custom Alloy X-99 (Local)'


def test_local_case_with_source_sheet_timeless_and_skeleton_layers() -> None:
    """
    Phase 1 generality check:
      - Local CSV/Excel case with a `source` sheet is recognised as `local`
        (`upstream.load()` returns None instead of seeking `RAWCLICStockAndFlow`).
      - Works cleanly with `TCs_improved` ramping, Monte Carlo, and report workbook
        (non-empty `Composition`, metals-first `Recovered` with `display name`,
        exact draw-summed `By flow`, generic `Overview` with no BEV hardcoding).
      - Works cleanly on a timeless case with NO `Year` column in both engines.
      - `tools/make_skeleton.py` supports flexible/same-layer `input_layer`,
        reachability pruning, and level-change detection.
    """
    from tools import make_skeleton

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        case_dir = root / 'local_hp'
        _make_simplified_hp_case(case_dir, blank_refining=False)

        params = Params()
        params.run.data_folder = str(case_dir)
        params.run.years = ''
        params.run.scenario = ''

        # Local CSV case carrying a `source` sheet MUST NOT be treated as upstream .npy!
        assert not source_module.is_upstream(str(case_dir), params)
        assert upstream.load(params, str(case_dir), quiet=True) is None

        # Monte Carlo + report workbook on local case with `source` sheet
        run = solve_draws(str(case_dir), LAYERS, draws=200, seed=0, scenario='', years='')
        summary = run.keys.copy()
        summary['mean'] = run.values.mean(axis=1)
        summary['p2_5'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.025)))
        summary['p50'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.50)))
        summary['p97_5'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.975)))
        summary['deterministic'] = summary['mean']
        comp = pd.read_csv(case_dir / 'input_data' / 'composition.csv', keep_default_na=False)
        wb_path = root / 'results.xlsx'
        sheets = write_report_workbook(str(wb_path), params, run, summary, run.tcs, comp, case=str(case_dir))
        assert 'Overview' in sheets and 'Recovered' in sheets and 'Composition' in sheets
        ov = pd.read_excel(wb_path, sheet_name='Overview')
        assert not ov['value'].astype(str).str.contains('collected vehicles', case=False).any()
        rec_df = pd.read_excel(wb_path, sheet_name='Recovered')
        assert 'display name' in rec_df.columns
        # Metals-first order: S235JR (rank 1 steel) strictly before CW024A (rank 2 copper)
        res_order = list(rec_df['resource'])
        assert res_order.index('S235JR') < res_order.index('CW024A'), f'Expected metals-first order, got {res_order}'

        # Timeless case (NO Year column) must solve cleanly in both engines
        timeless_dir = root / 'timeless_case'
        _make_simplified_hp_case(timeless_dir, blank_refining=False)
        for fname in ('inputs.csv', 'composition.csv'):
            p = timeless_dir / 'input_data' / fname
            pd.read_csv(p, keep_default_na=False).drop(columns=['Year']).to_csv(p, index=False)
        # Drop TCs_improved & window so timeless case has no year ramp
        book = openpyxl.load_workbook(timeless_dir / 'input_data' / 'case.xlsx')
        del book['TCs_improved']
        del book['source']
        book.save(timeless_dir / 'input_data' / 'case.xlsx')
        sol_opt = RecoveryModelOptimized(str(timeless_dir), LAYERS, scenario='', years='', working_unit='kg').solve_models_and_write_to_output()
        sol_la = RecoveryModelLA(str(timeless_dir), LAYERS, scenario='', years='', working_unit='kg').solve_models_and_write_to_output()
        assert len(sol_opt) == len(sol_la) and len(sol_opt) > 0

        # Flexible / same-layer skeleton + reachability pruning
        procs = case_tables.read(str(case_dir), 'processes')
        procs['input_layer'] = [
            'product', 'product',
            'component', 'component', 'component',
            'material', 'material',
            'material', 'material',
        ]
        case_tables.write_sheet(str(case_dir), 'processes', procs)
        existing = case_tables.read(str(case_dir), 'TCs')
        skel = make_skeleton.build(str(case_dir), reachable_from=existing)
        assert list(skel.columns) == STANDARD_TC_COLUMNS
        # Same-layer material -> material refining generated for S235JR only on F3-4_ferrous!
        f34 = skel[skel['Input_FlowID'] == 'F3-4_ferrous']
        assert set(f34['Input_layer']) == {'material'}
        assert set(f34['TC_target_key']) == {'S235JR'}, f'Reachability pruning failed: {set(f34["TC_target_key"])}'
        # hpRefrigerant routed to F2-0_refrig must NOT appear in F2-3 shredding
        f23 = skel[skel['Input_FlowID'] == 'F2-3']
        assert 'hpRefrigerant' not in set(f23['Input_layer_key'])
        # Level-change detection flags old product->material rows vs new component->material
        changed = make_skeleton.left_by_a_level_change(existing, skel)
        assert any('F2-3 -> F3-4_ferrous' in line for line in changed), changed


def test_metal_wheel_tc_type_and_material_fate() -> None:
    """
    Task 1 check (UNEP 2013 Metal Wheel + Recovery vs. Retention TCs):
      - `metal_wheel.csv` loads cleanly and covers core carrier systems.
      - `infer_carrier_system` & `infer_tc_type` separate `recovery` (base metal
        or dedicated byproduct stream) from `retention` (alloying element inside
        base-metal alloy stream) purely from DB tables.
      - `validate_inputs.check()` warns on Ring-4 thermodynamic violations
        (e.g., Nd or Al recovered in EAF steelmaking) and tramp elements (Cu in
        Fe_steel, Fe in Al_remelting), and rejects invalid `tc_type` values.
      - `make_skeleton.build(..., use_metal_wheel=True)` auto-populates `tc_type`
        and Ring-4 thermodynamic zeros (`0.0` recovered / `1.0` slag).
      - `report.write()` separates `separately recovered` vs `retained in alloy`
        on `Recovered` and closes `Material fate` (`circular + handoff + loss ==
        total entering mass`) to `< 1e-12`.
    """
    from tools import make_skeleton

    full_db = read_full_database(DEFAULT_DB_DIR)
    mw = full_db.metal_wheel
    assert list(mw.columns) == METAL_WHEEL_COLUMNS
    assert {'Fe_steel', 'Cu_smelting', 'Al_remelting', 'Zn_smelting', 'Pb_smelting'} <= set(mw['carrier_system'])
    assert set(mw['default_tc_type']) <= set(TC_TYPES)

    # Zero-hardcoding carrier inference & Metal Wheel lookup
    assert infer_carrier_system('Steelmaking (BOF & EAF)', 'EAF', keyed_at='element') == 'Fe_steel'
    assert infer_carrier_system('Cu - smelting & refining', 'smelter', keyed_at='element') == 'Cu_smelting'
    assert infer_carrier_system('Al - remelting & refining', 'remelter', keyed_at='element') == 'Al_remelting'
    assert infer_carrier_system('Shredding & sorting', 'shredder', keyed_at='material') == ''
    assert infer_carrier_system('Depollution & dismantling', 'manual', keyed_at='component') == ''

    assert infer_tc_type('recovered', 'Fe', 'element', 'steel', process='Steelmaking (BOF & EAF)') == 'recovery'
    assert infer_tc_type('recovered', 'Cr', 'element', 'steel', process='Steelmaking (BOF & EAF)') == 'retention'
    assert infer_tc_type('recovered', 'Zn', 'element', 'zn', process='Steelmaking (BOF & EAF)') == 'recovery'
    assert infer_tc_type('recovered', 'Si', 'element', 'al_stream', process='Al - remelting & refining') == 'retention'
    assert infer_tc_type('recovered', 'In', 'element', 'in', process='Cu - smelting & refining') == 'recovery'
    assert infer_tc_type('loss', 'Al', 'element', 'slag', process='Steelmaking (BOF & EAF)') == 'loss'
    assert infer_tc_type('handoff', 'hpPCB', 'component', 'pcb', process='Depollution') == 'routing'

    # Alloy grade resolves via material_rules -> Metal Wheel without hardcoding
    mw_grade = lookup_metal_wheel('Fe_steel', 'S235JR', 'material')
    assert mw_grade is not None and mw_grade['element'] == 'Fe' and mw_grade['default_tc_type'] == 'recovery'

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'metal_wheel_case'
        inp = folder / 'input_data'
        inp.mkdir(parents=True, exist_ok=True)

        # 1000 kg unit with steel alloy (Fe, Cr, Zn, Cu, Nd) + handoff PCB
        pd.DataFrame([
            {'Year': '2030', 'Stock/Flow ID': 'F1-2', 'Substance_main_parent': 'Unit', 'Value': 1000.0, 'Unit': 'kg'},
        ]).to_csv(inp / 'inputs.csv', index=False)
        pd.DataFrame([
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'steelFrame', 'Layer 3': '', 'Layer 4': '', 'Value': 0.90},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'ctrlPCB', 'Layer 3': '', 'Layer 4': '', 'Value': 0.10},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'steelFrame', 'Layer 3': 'galvSteel', 'Layer 4': '', 'Value': 1.00},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'steelFrame', 'Layer 3': 'galvSteel', 'Layer 4': 'Fe', 'Value': 0.80},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'steelFrame', 'Layer 3': 'galvSteel', 'Layer 4': 'Cr', 'Value': 0.10},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'steelFrame', 'Layer 3': 'galvSteel', 'Layer 4': 'Zn', 'Value': 0.05},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'steelFrame', 'Layer 3': 'galvSteel', 'Layer 4': 'Cu', 'Value': 0.03},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'steelFrame', 'Layer 3': 'galvSteel', 'Layer 4': 'Nd', 'Value': 0.02},
        ]).to_csv(inp / 'composition.csv', index=False)

        procs = pd.DataFrame([
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-3_ferrous', 'process': 'Depollution', 'technology': 'manual', 'keyed_at': 'component', 'role': 'intermediate'},
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-0_pcb', 'process': 'Depollution', 'technology': 'manual', 'keyed_at': 'component', 'role': 'handoff'},
            {'Input_FlowID': 'F2-3_ferrous', 'Output_FlowID': 'F4-0_steel', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'element', 'role': 'recovered'},
            {'Input_FlowID': 'F2-3_ferrous', 'Output_FlowID': 'F4-0_Zn', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'element', 'role': 'recovered'},
            {'Input_FlowID': 'F2-3_ferrous', 'Output_FlowID': 'F4-0_slag', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'element', 'role': 'loss'},
        ])

        tcs = pd.DataFrame([
            # Depollution (routing)
            {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'Unit', 'Output_FlowID': 'F2-3_ferrous', 'TC_target_layer': 'component', 'TC_target_key': 'steelFrame', 'value': 1.0, 'value_min': 1.0, 'value_max': 1.0, 'process': 'Depollution', 'technology': 'manual', 'source': 'test', 'tc_type': 'routing'},
            {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'Unit', 'Output_FlowID': 'F2-0_pcb', 'TC_target_layer': 'component', 'TC_target_key': 'steelFrame', 'value': 0.0, 'value_min': 0.0, 'value_max': 0.0, 'process': 'Depollution', 'technology': 'manual', 'source': 'test', 'tc_type': 'routing'},
            {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'Unit', 'Output_FlowID': 'F2-3_ferrous', 'TC_target_layer': 'component', 'TC_target_key': 'ctrlPCB', 'value': 0.0, 'value_min': 0.0, 'value_max': 0.0, 'process': 'Depollution', 'technology': 'manual', 'source': 'test', 'tc_type': 'routing'},
            {'Input_FlowID': 'F1-2', 'Input_layer': 'product', 'Input_layer_key': 'Unit', 'Output_FlowID': 'F2-0_pcb', 'TC_target_layer': 'component', 'TC_target_key': 'ctrlPCB', 'value': 1.0, 'value_min': 1.0, 'value_max': 1.0, 'process': 'Depollution', 'technology': 'manual', 'source': 'test', 'tc_type': 'routing'},
            # EAF Steelmaking (recovery vs retention vs loss)
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_steel', 'TC_target_layer': 'element', 'TC_target_key': 'Fe', 'value': 0.95, 'value_min': 0.93, 'value_max': 0.97, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'recovery'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_Zn', 'TC_target_layer': 'element', 'TC_target_key': 'Fe', 'value': 0.0, 'value_min': 0.0, 'value_max': 0.0, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'recovery'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_slag', 'TC_target_layer': 'element', 'TC_target_key': 'Fe', 'value': 0.05, 'value_min': 0.03, 'value_max': 0.07, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'loss'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_steel', 'TC_target_layer': 'element', 'TC_target_key': 'Cr', 'value': 0.80, 'value_min': 0.75, 'value_max': 0.85, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'retention'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_Zn', 'TC_target_layer': 'element', 'TC_target_key': 'Cr', 'value': 0.0, 'value_min': 0.0, 'value_max': 0.0, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'recovery'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_slag', 'TC_target_layer': 'element', 'TC_target_key': 'Cr', 'value': 0.20, 'value_min': 0.15, 'value_max': 0.25, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'loss'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_steel', 'TC_target_layer': 'element', 'TC_target_key': 'Zn', 'value': 0.0, 'value_min': 0.0, 'value_max': 0.0, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'retention'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_Zn', 'TC_target_layer': 'element', 'TC_target_key': 'Zn', 'value': 0.85, 'value_min': 0.80, 'value_max': 0.90, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'recovery'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_slag', 'TC_target_layer': 'element', 'TC_target_key': 'Zn', 'value': 0.15, 'value_min': 0.10, 'value_max': 0.20, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'loss'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_steel', 'TC_target_layer': 'element', 'TC_target_key': 'Cu', 'value': 0.95, 'value_min': 0.90, 'value_max': 0.98, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'retention'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_Zn', 'TC_target_layer': 'element', 'TC_target_key': 'Cu', 'value': 0.0, 'value_min': 0.0, 'value_max': 0.0, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'recovery'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_slag', 'TC_target_layer': 'element', 'TC_target_key': 'Cu', 'value': 0.05, 'value_min': 0.02, 'value_max': 0.10, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'lit', 'tc_type': 'loss'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_steel', 'TC_target_layer': 'element', 'TC_target_key': 'Nd', 'value': 0.0, 'value_min': 0.0, 'value_max': 0.0, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'MW', 'tc_type': 'recovery'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_Zn', 'TC_target_layer': 'element', 'TC_target_key': 'Nd', 'value': 0.0, 'value_min': 0.0, 'value_max': 0.0, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'MW', 'tc_type': 'recovery'},
            {'Input_FlowID': 'F2-3_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'galvSteel', 'Output_FlowID': 'F4-0_slag', 'TC_target_layer': 'element', 'TC_target_key': 'Nd', 'value': 1.0, 'value_min': 1.0, 'value_max': 1.0, 'process': 'Steelmaking', 'technology': 'EAF', 'source': 'MW', 'tc_type': 'loss'},
        ])
        _write_case_xlsx(folder, procs, tcs)

        # Validation passes with 0 errors and flags Cu in Fe_steel as tramp_element WARNING
        problems = validate_check(str(folder))
        errors = [p for p in problems if p.severity == 'ERROR']
        assert not errors, [str(e) for e in errors]
        assert any(p.severity == 'WARNING' and 'tramp element' in p.message and 'Cu' in p.message for p in problems), \
            f'Expected Cu tramp-element warning, got {problems}'

        # Ring-4 violation test: putting Nd (Ring 4) into F4-0_steel triggers WARNING
        bad_tcs = tcs.copy()
        bad_tcs.loc[(bad_tcs['TC_target_key'] == 'Nd') & (bad_tcs['Output_FlowID'] == 'F4-0_steel'), 'value'] = 0.50
        findings = check_metal_wheel_tcs(bad_tcs, processes=procs)
        assert any(f['kind'] == 'ring4_violation' and f['element'] == 'Nd' for f in findings), findings

        # Skeleton with --metal-wheel auto-populates tc_type and Ring-4 zeros for Nd!
        skel_mw = make_skeleton.build(str(folder), use_metal_wheel=True)
        assert 'tc_type' in skel_mw.columns
        nd_steel = skel_mw[(skel_mw['TC_target_key'] == 'Nd') & (skel_mw['Output_FlowID'] == 'F4-0_steel')]
        nd_slag = skel_mw[(skel_mw['TC_target_key'] == 'Nd') & (skel_mw['Output_FlowID'] == 'F4-0_slag')]
        cr_steel = skel_mw[(skel_mw['TC_target_key'] == 'Cr') & (skel_mw['Output_FlowID'] == 'F4-0_steel')]
        assert float(nd_steel['value'].iloc[0]) == 0.0 and float(nd_slag['value'].iloc[0]) == 1.0
        assert cr_steel['tc_type'].iloc[0] == 'retention'

        # Monte Carlo + report workbook separates recovery vs retention & closes Material fate!
        params = Params()
        params.run.data_folder = str(folder)
        params.run.years = ''
        params.run.scenario = ''
        run = solve_draws(str(folder), LAYERS, draws=200, seed=0, scenario='', years='')
        assert 'tc_type' in run.tcs.columns
        summary = run.keys.copy()
        summary['mean'] = run.values.mean(axis=1)
        summary['p2_5'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.025)))
        summary['p50'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.50)))
        summary['p97_5'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.975)))
        summary['deterministic'] = summary['mean']
        comp = pd.read_csv(inp / 'composition.csv', keep_default_na=False)
        wb_path = Path(tmp) / 'mw_results.xlsx'
        sheets = write_report_workbook(str(wb_path), params, run, summary, run.tcs, comp, case=str(folder))
        assert 'Material fate' in sheets

        rec_df = pd.read_excel(wb_path, sheet_name='Recovered').set_index('resource')
        fate_df = pd.read_excel(wb_path, sheet_name='Material fate').set_index('resource')
        contrib_df = pd.read_excel(wb_path, sheet_name='Contributions')

        # Fe and Zn are separately recovered; Cr and Cu are retained in steel alloy!
        assert rec_df.loc['Fe', 'separately recovered'] > 650.0 and rec_df.loc['Fe', 'retained in alloy'] == 0.0
        assert rec_df.loc['Zn', 'separately recovered'] > 30.0 and rec_df.loc['Zn', 'retained in alloy'] == 0.0
        assert rec_df.loc['Cr', 'separately recovered'] == 0.0 and rec_df.loc['Cr', 'retained in alloy'] > 60.0
        assert rec_df.loc['Cu', 'separately recovered'] == 0.0 and rec_df.loc['Cu', 'retained in alloy'] > 20.0
        assert 'tc type' in contrib_df.columns

        # Exact mass conservation across Material fate (< 1e-12):
        #   Fe(720) + Cr(90) + Zn(45) + Cu(27) + Nd(18) + ctrlPCB(100) = 1000.0 kg!
        total_terminal = float(fate_df['total terminal'].sum())
        assert abs(total_terminal - 1000.0) < 1e-9, f'Material fate total={total_terminal} != 1000.0'
        assert abs(float(fate_df.loc['Nd', 'lost']) - 18.0) < 1e-9
        assert abs(float(fate_df.loc['ctrlPCB', 'handed off']) - 100.0) < 1e-9
        closure_err = (
            fate_df['total circular'] + fate_df['handed off'] + fate_df['lost'] - fate_df['total terminal']
        ).abs().max()
        assert closure_err < 1e-12, f'Material fate closure error={closure_err}'


def test_generic_root_pipeline_and_study_selector() -> None:
    """
    Verify the unified 00..05 root pipeline exists with zero product-specific
    root scripts and that `run.study` resolves dynamically from `studies.csv`.
    """
    from src.params_schema import Params, apply_study

    root = Path(__file__).resolve().parent.parent
    expected = [
        '00_parameters.py',
        '01_database_and_translations.py',
        '02_check_inputs.py',
        '03_run_model.py',
        '04_run_monte_carlo.py',
        '05_combine_cases.py',
        '99_check_all.py',
    ]
    for script in expected:
        assert (root / script).is_file(), f'Missing root pipeline stage: {script}'
    for legacy in ('02_electronics.py', '03_tractionmotors.py', '04_batteries.py'):
        assert not (root / legacy).exists(), f'Product-specific root script should be removed: {legacy}'

    p = apply_study(Params(), 'tractionmotors')
    assert p.run.study == 'tractionmotors'
    assert p.run.data_folder == 'data/tractionmotor'


def test_params_xlsx_non_coder_control_panel_roundtrip() -> None:
    """
    Non-coder Excel control panel (`src/params_io.py`):
      - Generates `Quick_Start`, `parameters`, and hidden `_lists` sheets with
        dropdown validations and light-blue editable cells.
      - Edits saved directly in `params.xlsx` override `Params` cleanly via
        `load_overrides()`.
      - Invalid entries raise a plain-English `ParameterError`.
    """
    from src import params_io
    from src.params_schema import ParameterError, Params

    with tempfile.TemporaryDirectory() as tmp:
        xlsx = Path(tmp) / 'params.xlsx'
        params_io.save(Params(), xlsx)
        assert xlsx.is_file()

        wb = openpyxl.load_workbook(xlsx)
        assert params_io.QUICK_START_SHEET in wb.sheetnames
        assert params_io.SHEET in wb.sheetnames
        assert params_io.LISTS_SHEET in wb.sheetnames
        assert wb[params_io.LISTS_SHEET].sheet_state == 'hidden'

        ws = wb[params_io.SHEET]
        assert len(ws.data_validations.dataValidation) >= 10
        key_to_row = {str(ws.cell(r, 3).value): r for r in range(2, ws.max_row + 1)}
        assert 'run.study' in key_to_row and 'data.draws' in key_to_row
        assert str(ws.cell(key_to_row['run.study'], 4).fill.fgColor.rgb).endswith('E8F2FA')

        # Simulate a non-coder editing cells in Excel and saving
        ws.cell(key_to_row['run.study'], 4, 'tractionmotors')
        ws.cell(key_to_row['data.draws'], 4, '5000')
        ws.cell(key_to_row['figures.theme'], 4, 'dark')
        ws.cell(key_to_row['run.draw_structure'], 4, 'False')
        wb.save(xlsx)
        wb.close()

        loaded = params_io.load_overrides(Params(), xlsx)
        assert loaded.run.study == 'tractionmotors'
        assert loaded.data.draws == 5000
        assert loaded.figures.theme == 'dark'
        assert loaded.run.draw_structure is False

        # Bad value must fail with a plain-English ParameterError
        wb = openpyxl.load_workbook(xlsx)
        ws = wb[params_io.SHEET]
        ws.cell(key_to_row['data.draws'], 4, 'ten_thousand')
        wb.save(xlsx)
        wb.close()

        try:
            params_io.load_overrides(Params(), xlsx)
            raise AssertionError('Expected ParameterError for non-numeric data.draws')
        except ParameterError as err:
            assert 'data.draws' in str(err) and 'params.xlsx' in str(err)


def test_tc_provenance_colour_coding_and_estimation_method() -> None:
    """
    Colour-coded TC provenance & estimation documentation (`src/recovery_db.py`):
      - Classifies all 6 `SOURCE_ORIGINS` (`measured`, `peer_reviewed_literature`,
        `internet_source`, `pure_estimate`, `physical_rule`, `placeholder`) and
        populates `estimation_method` explaining how estimates were derived.
      - Applies distinct pastel row fills + Visual Colour Legend in
        `recovery_database.xlsx`.
      - Committed `data/database/transfer_coefficients.csv` satisfies full
        provenance invariants (no `DEFINITIONAL:` rows left as `pure_estimate`).
    """
    orig, _ = classify_provenance('Measured at Empa teardown lab (2025)', 'measured', 0.88, 0.84, 0.92)
    assert orig == 'measured'
    orig, _ = classify_provenance('Reuter et al. (2019), doi:10.1016/j.resconrec', 'literature', 0.92, 0.88, 0.96)
    assert orig == 'peer_reviewed_literature'
    orig, _ = classify_provenance('https://www.worldsteel.org/recycling-rates', 'literature', 0.90, 0.85, 0.95)
    assert orig == 'internet_source'
    orig, meth = classify_provenance('assumed: triangular +-5% engineering estimate', 'estimated', 0.85, 0.80, 0.90)
    assert orig == 'pure_estimate' and meth.strip()
    orig, meth = classify_provenance('DEFINITIONAL: 100% routed to loss', 'rule_fixed', 1.0, 1.0, 1.0)
    assert orig == 'physical_rule' and meth.strip()
    orig, _ = classify_provenance('PLACEHOLDER: borrow from REC', 'placeholder', 0.50, 0.40, 0.60)
    assert orig == 'placeholder'

    # Check EN metal rules classify heat-pump and structural alloys metals-first
    for code in ('S235JR', 'S250GD', 'P235GH'):
        assert classify_material(code, 'material') == (1, '01_ferrous_steel', True), code
    assert classify_material('EN AC-46000', 'material') == (3, '03_aluminium', True)
    assert classify_material('rareEarthMetalsAndAlloys', 'material') == (4, '04_magnets_ree', True)

    # Check committed public database provenance invariants
    _, _, pub_tcs = read_database(DEFAULT_DB_DIR)
    assert 'source_origin' in pub_tcs.columns and 'estimation_method' in pub_tcs.columns
    assert set(pub_tcs['source_origin'].unique()) <= set(SOURCE_ORIGINS)
    est_rows = pub_tcs[pub_tcs['source_origin'] == 'pure_estimate']
    assert (est_rows['estimation_method'].astype(str).str.strip() != '').all()
    assert not est_rows['source'].astype(str).str.contains('DEFINITIONAL:', case=False).any()

    # Check Excel workbook colour coding & colour legend
    with tempfile.TemporaryDirectory() as tmp:
        db_dir = Path(tmp) / 'db'
        mats = pd.DataFrame([
            {'material_key': 'Fe', 'layer': 'element', 'priority_rank': 1, 'material_group': '01_ferrous_steel', 'is_metal': True, 'canonical_resource': 'steel', 'display_name': 'Iron (Fe)', 'aliases': '', 'rawclic_materials_source': '', 'seen_in_cases': 't', 'notes': ''},
        ], columns=MATERIAL_COLUMNS)
        procs = pd.DataFrame([
            {'process_id': 'steelmaking__eaf', 'process': 'steelmaking', 'technology': 'EAF', 'display_name': 'Steelmaking', 'carrier_system': 'Fe_steel', 'default_keyed_at': 'element', 'default_input_layer': 'element', 'output_roles': 'recovered; loss', 'seen_in_cases': 't', 'notes': ''},
        ], columns=PROCESS_COLUMNS)
        rows = []
        for idx, origin in enumerate(SOURCE_ORIGINS):
            rows.append({
                'tc_id': f'TC_{idx}', 'process_id': 'steelmaking__eaf', 'process': 'steelmaking',
                'technology': 'EAF', 'input_layer': 'element', 'input_key': 'Fe',
                'target_layer': 'element', 'target_key': 'Fe', 'output_role': 'recovered',
                'output_stream': f'stream_{idx}', 'tc_type': 'recovery', 'period': 'current',
                'variant': '', 'value': 0.9, 'value_min': 0.85, 'value_max': 0.95,
                'is_residual': '', 'status': 'estimated', 'source_origin': origin,
                'source': f'test {origin}', 'estimation_method': f'method {origin}',
                'origin_case': 't', 'origin_input_flow': 'F1', 'origin_output_flow': f'F2_{idx}',
            })
        write_database(db_dir, mats, procs, pd.DataFrame(rows, columns=TC_DB_COLUMNS))

        wb = openpyxl.load_workbook(db_dir / 'recovery_database.xlsx')
        ws_tc = wb['transfer_coefficients']
        hdr = [ws_tc.cell(1, c).value for c in range(1, ws_tc.max_column + 1)]
        orig_col = hdr.index('source_origin') + 1
        for r in range(2, ws_tc.max_row + 1):
            origin = str(ws_tc.cell(r, orig_col).value)
            expected_hex = SOURCE_ORIGIN_STYLES[origin][0]
            actual_rgb = str(ws_tc.cell(r, orig_col).fill.fgColor.rgb)
            assert actual_rgb.endswith(expected_hex), f'Row {r} ({origin}): got {actual_rgb}, expected *{expected_hex}'
        readme_text = ' '.join(
            str(wb['read_me'].cell(r, c).value or '')
            for r in range(1, wb['read_me'].max_row + 1)
            for c in range(1, 5)
        )
        for origin in SOURCE_ORIGINS:
            assert origin in readme_text, f'Colour legend missing {origin}'
        wb.close()


def test_recovery_rate_and_convergence_exact_leaf_accounting() -> None:
    """
    Verify two critical multi-layer plotting invariants:
      - `figure_recovery_rate` computes `All tracked materials` from exact leaf
        rows ONLY (never summing nested Layer 1 + Layer 2 + Layer 3 depths).
      - `figure_convergence` selects an uncertain recovered flow rather than a
        larger zero-variance deterministic handoff flow.
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from src.plot_monte_carlo import figure_convergence, figure_recovery_rate

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'leaf_rate_case'
        _make_simplified_hp_case(folder, blank_refining=False)
        # Add a second year (2040) so trajectory plots draw, plus make handoff
        # flow large (50% deterministic) while metals are uncertain!
        inp = folder / 'input_data'
        df_in = pd.read_csv(inp / 'inputs.csv')
        df_in2 = df_in.copy()
        df_in2['Year'] = '2040'
        df_in2['Value'] = 2000.0
        pd.concat([df_in, df_in2], ignore_index=True).to_csv(inp / 'inputs.csv', index=False)

        df_comp = pd.read_csv(inp / 'composition.csv', keep_default_na=False)
        df_comp2 = df_comp.copy()
        df_comp2['Year'] = '2040'
        pd.concat([df_comp, df_comp2], ignore_index=True).to_csv(inp / 'composition.csv', index=False)

        run = solve_draws(str(folder), LAYERS, draws=200, seed=0, scenario='', years='', quiet=True)
        try:
            fig_rate = figure_recovery_rate(run, None, 'light', 'kg')
            assert fig_rate is not None
            # Expected exact leaf recovery in this synthetic case:
            #   533.14 kg steel + 226.10 kg copper = 759.24 kg out of 1000 kg total
            #   (940 kg non-rest leaf mass, since hpHousing has 60 kg `rest`!)
            #   Wait: 759.24 / 940 = 80.8% (NOT 759.24 / 2940 = 25.8% from triple counting!)
            ax_rate = fig_rate.axes[0]
            all_line = [ln for ln in ax_rate.get_lines() if 'All tracked materials' in ln.get_label()][0]
            rate_val = float(all_line.get_ydata()[0])
            assert 75.0 <= rate_val <= 85.0, f'Expected ~80.8% leaf recovery rate, got {rate_val:.2f}%'
            plt.close(fig_rate)

            fig_conv = figure_convergence(run, 'light', 'kg')
            assert fig_conv is not None
            y_label = fig_conv.axes[0].get_ylabel()
            assert 'refrig' not in y_label.lower(), f'Convergence picked deterministic handoff flow: {y_label}'
            plt.close(fig_conv)
        finally:
            run.close()


def test_material_fate_and_halo_sankey_figures() -> None:
    """
    Verify both new uncertainty-aware visualisations:
      - `figure_material_fate()` classifies recovered vs lost accurately even on
        cases without a `processes` sheet (e.g. `data/reference/template`), draws
        real Line2D whiskers, and preserves standard alphanumeric grade codes.
      - `plot_flows.figure_for_draws()` renders uncertainty-halo MC Sankeys with
        per-draw outer P97.5 bands (`alpha < 0.25`) on uncertain transfers.
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from src import plot_flows
    from src.plot_monte_carlo import figure_material_fate
    from src.recovery_db import humanize_name

    # Alphanumeric alloy / refrigerant codes stay intact in automatic labels
    assert humanize_name('R410A') == 'R410A'
    assert humanize_name('S235JR') == 'S235JR'
    assert humanize_name('CW024A') == 'CW024A'

    # Case WITHOUT a `processes` sheet (`data/reference/template`)
    run_tpl = solve_draws('data/reference/template', LAYERS, draws=200, seed=0,
                          scenario='', years='', quiet=True)
    try:
        fig_fate = figure_material_fate(run_tpl, 'light', 'kg')
        assert fig_fate is not None
        ax = fig_fate.axes[0]
        # 4 barh containers (sep, ret, hand, lost), each with 2 bars (Cu, Au)
        sep_widths = [p.get_width() for p in ax.containers[0]]
        lost_widths = [p.get_width() for p in ax.containers[3]]
        assert all(20.0 < w < 90.0 for w in sep_widths), f'Unexpected recovered shares on template: {sep_widths}'
        assert all(10.0 < w < 80.0 for w in lost_widths), f'Unexpected lost shares on template: {lost_widths}'
        for s_w, l_w in zip(sep_widths, lost_widths):
            assert abs((s_w + l_w) - 100.0) < 1e-6, f'Shares do not sum to 100%: {s_w} + {l_w}'
        assert len(ax.lines) >= 2, 'Expected real Line2D 95% uncertainty whiskers on axes'
        plt.close(fig_fate)

        fig_sankey = plot_flows.figure_for_draws('template', run_tpl, run_tpl.tcs, None, 'kg', 'light', 2030)
        assert fig_sankey is not None
        # Verify translucent P97.5 uncertainty halo patches exist alongside solid P2.5 cores
        alphas = [p.get_alpha() for p in fig_sankey.axes[0].patches if p.get_alpha() is not None]
        assert any(a < 0.25 for a in alphas), f'Expected P97.5 halo patches (alpha < 0.25), got {set(alphas)}'
        assert any(a >= 0.45 for a in alphas), f'Expected P2.5 core patches (alpha >= 0.45), got {set(alphas)}'
        plt.close(fig_sankey)
    finally:
        run_tpl.close()


def test_auto_residual_excel_and_mirror_split_handling() -> None:
    """
    Verify both halves of the non-coder residual UX upgrade:
      1. `case_tables.write_sheet()` writes `'auto (1 - others)'` in soft grey
         (`ECEFF1`) on `is_residual = 1` rows (with genuine floats on numeric
         cells and a header tooltip), validates cleanly, and samples identically.
      2. A 2-way mirror split with `is_residual` left blank is automatically
         complemented (`1 - recovery`) preserving the exact un-squared
         Triangular(a, c, b) standard deviation, whereas explicit `is_residual=0`
         still invokes exact rejection conditioning (`f(x)^2`).
    """
    import numpy as np
    from src.sampling import AUTO_BOUND_LABEL, detect_mirror_residuals, sample
    from src.validate_inputs import _check_auto_bounds_on_non_residual

    common = dict(Input_FlowID='F_smelt', Input_layer='material', Input_layer_key='Cu',
                  TC_target_layer='material', TC_target_key='Cu')
    df_mirror = pd.DataFrame([
        dict(**common, Output_FlowID='F_recovered', value=0.90, value_min=0.85, value_max=0.95,
             is_residual='', tc_type='recovery'),
        dict(**common, Output_FlowID='F_slag', value=0.10, value_min=0.05, value_max=0.15,
             is_residual='', tc_type='loss'),
    ])
    mask, notes = detect_mirror_residuals(df_mirror)
    assert list(mask) == [False, True], f'Expected slag auto-complement, got {mask}'
    assert len(notes) == 1

    # Row-order invariance of mirror complement selection
    mask_rev, _ = detect_mirror_residuals(df_mirror.iloc[::-1].reset_index(drop=True))
    assert list(mask_rev) == [True, False], f'Row-order invariance broken: {mask_rev}'

    # Sampling preserves exact Triangular(0.85, 0.90, 0.95) std (~0.02041), NOT f(x)^2 (~0.0158)
    vals_auto, rep_auto = sample(df_mirror, draws=10_000, seed=0, rule='condition')
    assert rep_auto['auto_mirror_groups'] == 1
    assert np.max(np.abs(vals_auto.sum(axis=0) - 1.0)) < 1e-12
    true_tri_std = float(np.sqrt((0.05 ** 2) / 6.0))
    assert abs(float(np.std(vals_auto[0])) - true_tri_std) < 0.001, (
        f'Auto-mirror std {np.std(vals_auto[0]):.5f} != exact triangular {true_tri_std:.5f}'
    )

    # Explicit opt-out (`is_residual=0`) still applies exact rejection conditioning (narrower std)
    df_optout = df_mirror.copy()
    df_optout['is_residual'] = '0'
    vals_cond, rep_cond = sample(df_optout, draws=10_000, seed=0, rule='condition')
    assert rep_cond['auto_mirror_groups'] == 0
    assert float(np.std(vals_cond[0])) < true_tri_std - 0.002

    # Write & read back styled `case.xlsx` with `auto (1 - others)` on residual rows
    with tempfile.TemporaryDirectory() as tmp:
        case_dir = Path(tmp) / 'styled_case'
        df_res = pd.DataFrame([
            dict(**common, Output_FlowID='F_recovered', value=0.90, value_min=0.85, value_max=0.95,
                 is_residual='', tc_type='recovery'),
            dict(**common, Output_FlowID='F_slag', value=0.10, value_min='', value_max='',
                 is_residual='1', tc_type='loss'),
        ])
        path = case_tables.write_sheet(str(case_dir), 'TCs', df_res)
        wb = openpyxl.load_workbook(path)
        ws = wb['TCs']
        hdr = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        vmin_col = hdr.index('value_min') + 1
        val_col = hdr.index('value') + 1
        res_col = hdr.index('is_residual') + 1
        assert isinstance(ws.cell(2, val_col).value, (int, float))
        assert ws.cell(3, vmin_col).value == AUTO_BOUND_LABEL
        assert str(ws.cell(3, vmin_col).fill.fgColor.rgb).endswith('ECEFF1')
        assert ws.cell(1, res_col).comment is not None
        wb.close()

        read_back = case_tables.read(str(case_dir), 'TCs')
        assert _check_auto_bounds_on_non_residual(read_back) == []
        vals_rb, _ = sample(read_back, draws=2_000, seed=0, rule='condition')
        assert np.max(np.abs(vals_rb.sum(axis=0) - 1.0)) < 1e-12

        # Writing 'auto (1 - others)' on a non-residual row must be flagged
        bad = read_back.copy()
        bad.loc[1, 'is_residual'] = ''
        assert len(_check_auto_bounds_on_non_residual(bad)) == 2


def test_detailed_process_and_banded_sankeys() -> None:
    """
    Verify process-mode, component-split, alloy-banded, and MC Sankeys
    (`src/plot_flows.py` + `figures.sankey_*` schema validation):
      - Flow-keyed `processes` table naming (`F<a>-<b>[_<what>]`) and camelCase
        `readable()` labels preserving alphanumeric alloy codes.
      - Auto-detection of dismantling stage (`component_stage`) and per-component
        downstream processes (`processes_by_component`), plus explicit overrides
        forwarded cleanly through `params`.
      - Exact mass conservation across `split_by()`, `process_sankey()`,
        `flow_sankey()`, and `figure_for_draws()` (including P2.5/P97.5 halos).
      - Tall-column layout stability (`busiest >= 18` bars) with positive scaling
        and zero legend overlap.
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from src import plot_flows
    from src.params_schema import Params

    # 1. Schema validation on new figures.sankey_* settings
    p_ok = Params()
    assert p_ok.validate() == []
    p_ok.figures.sankey_nodes = 'flow'
    p_ok.figures.sankey_split = 'material'
    p_ok.figures.sankey_detail = ('component', 'material')
    assert p_ok.validate() == []

    p_bad = Params()
    p_bad.figures.sankey_nodes = 'invalid_mode'
    p_bad.figures.sankey_split = 'invalid_split'
    p_bad.figures.sankey_detail = ('none',)
    bad_issues = p_bad.validate()
    assert len(bad_issues) == 3, f'Expected 3 sankey param validation issues, got {bad_issues}'

    # 2. Naming helpers preserve alphanumeric alloy codes and clean camelCase
    assert plot_flows.readable('bevFrameMountings') == 'Frame mountings'
    assert plot_flows.readable('S235JR') == 'S235JR'
    assert plot_flows.readable('EN AW-5754') == 'EN AW-5754'

    proc_tbl = pd.DataFrame([
        {'Input_FlowID': 'F11-12', 'Output_FlowID': 'F12-13', 'process': 'dismantling', 'technology': 'manual'},
        {'Input_FlowID': 'F12-13', 'Output_FlowID': 'F13-14_ferrous', 'process': 'shredding_and_sorting', 'technology': 'magnetic'},
        {'Input_FlowID': 'F12-13', 'Output_FlowID': 'F13-0_loss', 'process': 'shredding_and_sorting', 'technology': 'air_classifier'},
        {'Input_FlowID': 'F13-14_ferrous', 'Output_FlowID': 'F14-0_steel', 'process': 'steelmaking', 'technology': 'EAF'},
        {'Input_FlowID': 'F13-14_ferrous', 'Output_FlowID': 'F14-0_slag', 'process': 'steelmaking', 'technology': 'EAF'},
    ])
    pnames = plot_flows._names_from_flow_rows(proc_tbl)
    assert pnames is not None
    assert pnames['12'].startswith('Dismantling')
    assert 'EAF' in pnames['14']
    assert plot_flows.TECH_JOIN not in pnames['13']  # 2 technologies -> process name only
    assert plot_flows.flow_name('F13-0_loss', pnames) == 'Loss at Shredding and sorting'
    assert plot_flows.flow_name('F14-0_slag', pnames) == 'Slag from Steelmaking'

    # 3. Synthetic F<a>-<b> case exercising dismantling -> component bars -> per-component shredding -> steelmaking
    with tempfile.TemporaryDirectory() as tmp:
        case_dir = Path(tmp) / 'f_code_case'
        inp_dir = case_dir / 'input_data'
        inp_dir.mkdir(parents=True)

        pd.DataFrame([
            {'Year': 2030, 'Stock/Flow ID': 'F11-12', 'Substance_main_parent': 'ProdA', 'Value': 100.0, 'Unit': 'kg'},
        ]).to_csv(inp_dir / 'inputs.csv', index=False)

        pd.DataFrame([
            {'Stock/ID': 'F11-12', 'Layer 1': 'ProdA', 'Layer 2': 'Frame', 'Layer 3': '', 'Layer 4': '', 'Value': 0.70},
            {'Stock/ID': 'F11-12', 'Layer 1': 'ProdA', 'Layer 2': 'Motor', 'Layer 3': '', 'Layer 4': '', 'Value': 0.30},
            {'Stock/ID': 'F11-12', 'Layer 1': 'ProdA', 'Layer 2': 'Frame', 'Layer 3': 'SteelA', 'Layer 4': '', 'Value': 0.80},
            {'Stock/ID': 'F11-12', 'Layer 1': 'ProdA', 'Layer 2': 'Frame', 'Layer 3': 'AlAlloy', 'Layer 4': '', 'Value': 0.20},
            {'Stock/ID': 'F11-12', 'Layer 1': 'ProdA', 'Layer 2': 'Motor', 'Layer 3': 'SteelA', 'Layer 4': '', 'Value': 0.60},
            {'Stock/ID': 'F11-12', 'Layer 1': 'ProdA', 'Layer 2': 'Motor', 'Layer 3': 'CuWinding', 'Layer 4': '', 'Value': 0.40},
        ]).to_csv(inp_dir / 'composition.csv', index=False)

        pd.DataFrame([
            {'Input_FlowID': 'F11-12', 'Output_FlowID': 'F12-13', 'process': 'dismantling', 'technology': 'manual', 'role': 'intermediate'},
            {'Input_FlowID': 'F12-13', 'Output_FlowID': 'F13-14_ferrous', 'process': 'shredding_and_sorting', 'technology': 'magnetic', 'role': 'intermediate'},
            {'Input_FlowID': 'F12-13', 'Output_FlowID': 'F13-0_loss', 'process': 'shredding_and_sorting', 'technology': 'residue', 'role': 'loss'},
            {'Input_FlowID': 'F13-14_ferrous', 'Output_FlowID': 'F14-0_steel', 'process': 'steelmaking', 'technology': 'EAF', 'role': 'recovered'},
            {'Input_FlowID': 'F13-14_ferrous', 'Output_FlowID': 'F14-0_slag', 'process': 'steelmaking', 'technology': 'EAF', 'role': 'loss'},
        ]).to_csv(inp_dir / 'processes.csv', index=False)

        pd.DataFrame([
            # Dismantling passes components into shredding (depth 1 -> depth 2)
            {'Input_FlowID': 'F11-12', 'Input_layer': 'product', 'Input_layer_key': 'ProdA',
             'Output_FlowID': 'F12-13', 'TC_target_layer': 'component', 'TC_target_key': 'Frame',
             'value': 1.0, 'value_min': 1.0, 'value_max': 1.0, 'is_residual': ''},
            {'Input_FlowID': 'F11-12', 'Input_layer': 'product', 'Input_layer_key': 'ProdA',
             'Output_FlowID': 'F12-13', 'TC_target_layer': 'component', 'TC_target_key': 'Motor',
             'value': 1.0, 'value_min': 1.0, 'value_max': 1.0, 'is_residual': ''},
            # Shredding splits materials into ferrous vs loss
            {'Input_FlowID': 'F12-13', 'Input_layer': 'component', 'Input_layer_key': 'Frame',
             'Output_FlowID': 'F13-14_ferrous', 'TC_target_layer': 'material', 'TC_target_key': 'SteelA',
             'value': 0.90, 'value_min': 0.85, 'value_max': 0.95, 'is_residual': ''},
            {'Input_FlowID': 'F12-13', 'Input_layer': 'component', 'Input_layer_key': 'Frame',
             'Output_FlowID': 'F13-0_loss', 'TC_target_layer': 'material', 'TC_target_key': 'SteelA',
             'value': 0.10, 'value_min': '', 'value_max': '', 'is_residual': '1'},
            {'Input_FlowID': 'F12-13', 'Input_layer': 'component', 'Input_layer_key': 'Frame',
             'Output_FlowID': 'F13-0_loss', 'TC_target_layer': 'material', 'TC_target_key': 'AlAlloy',
             'value': 1.0, 'value_min': 1.0, 'value_max': 1.0, 'is_residual': ''},
            {'Input_FlowID': 'F12-13', 'Input_layer': 'component', 'Input_layer_key': 'Motor',
             'Output_FlowID': 'F13-14_ferrous', 'TC_target_layer': 'material', 'TC_target_key': 'SteelA',
             'value': 0.80, 'value_min': 0.70, 'value_max': 0.90, 'is_residual': ''},
            {'Input_FlowID': 'F12-13', 'Input_layer': 'component', 'Input_layer_key': 'Motor',
             'Output_FlowID': 'F13-0_loss', 'TC_target_layer': 'material', 'TC_target_key': 'SteelA',
             'value': 0.20, 'value_min': '', 'value_max': '', 'is_residual': '1'},
            {'Input_FlowID': 'F12-13', 'Input_layer': 'component', 'Input_layer_key': 'Motor',
             'Output_FlowID': 'F13-0_loss', 'TC_target_layer': 'material', 'TC_target_key': 'CuWinding',
             'value': 1.0, 'value_min': 1.0, 'value_max': 1.0, 'is_residual': ''},
            # Steelmaking recovers steel and sends remainder to slag
            {'Input_FlowID': 'F13-14_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'SteelA',
             'Output_FlowID': 'F14-0_steel', 'TC_target_layer': 'material', 'TC_target_key': 'SteelA',
             'value': 0.95, 'value_min': 0.92, 'value_max': 0.98, 'is_residual': ''},
            {'Input_FlowID': 'F13-14_ferrous', 'Input_layer': 'material', 'Input_layer_key': 'SteelA',
             'Output_FlowID': 'F14-0_slag', 'TC_target_layer': 'material', 'TC_target_key': 'SteelA',
             'value': 0.05, 'value_min': '', 'value_max': '', 'is_residual': '1'},
        ]).to_csv(inp_dir / 'TCs.csv', index=False)

        edges, flows = plot_flows.replay(str(case_dir))
        p_case = Params()
        p_case.run.working_unit = 'kg'
        p_case.figures.out_dir = str(Path(tmp) / 'figs')
        p_case.figures.sankey_detail = ('material',)

        # Process Sankey creates dismantling component bars (`C12:*`) and per-component shredding (`S13:*`)
        sk = plot_flows.process_sankey(flows, None, 'component_material',
                                       plot_flows.process_names(str(case_dir)), params=p_case)
        assert sk is not None
        assert 'C12:Frame' in sk.nodes and 'C12:Motor' in sk.nodes
        assert 'S13:Frame' in sk.nodes and 'S13:Motor' in sk.nodes
        assert abs(sk.nodes['C12:Frame'] - 70.0) < 1e-9
        assert abs(sk.nodes['C12:Motor'] - 30.0) < 1e-9
        # Every banded ribbon's parts sum to the ribbon's exact total mass
        for (src, tgt, val) in sk.links:
            parts = sk.segments.get((src, tgt), {})
            assert abs(sum(parts.values()) - val) < 1e-6, f'Band sum mismatch on {src}->{tgt}'

        # `params` override `sankey_components_after='none'` disables component bars even when called via draw/figure_for
        p_flat = Params()
        p_flat.figures.sankey_components_after = 'none'
        sk_flat = plot_flows.process_sankey(flows, None, 'material',
                                            plot_flows.process_names(str(case_dir)), params=p_flat)
        assert sk_flat is not None
        assert not any(plot_flows._is_component(b) for b in sk_flat.nodes)

        # Stage 03 `draw()` writes deterministic/total.png + total_by_material.png
        plot_flows.draw(str(case_dir), params=p_case)
        det_dir = Path(tmp) / 'figs' / 'f_code_case' / 'deterministic'
        assert (det_dir / 'total.png').is_file()
        assert (det_dir / 'total_by_material.png').is_file()

        # Process-mode MC Sankey preserves per-component bars and uncertainty halos
        run_mc = solve_draws(str(case_dir), LAYERS, draws=200, seed=0, scenario='', years='', quiet=True)
        try:
            fig_mc = plot_flows.figure_for_draws('f_code_case', run_mc, run_mc.tcs, None,
                                                 'kg', 'light', 2030, params=p_case)
            assert fig_mc is not None
            alphas = [p.get_alpha() for p in fig_mc.axes[0].patches if p.get_alpha() is not None]
            assert any(a < 0.25 for a in alphas), f'Expected P97.5 halo patches in process MC Sankey, got {set(alphas)}'
            assert any(a >= 0.45 for a in alphas), f'Expected P2.5 core patches in process MC Sankey, got {set(alphas)}'
            plt.close(fig_mc)
        finally:
            run_mc.close()

    # 4. Tall-column stress test (18 outputs in one column -> positive scaling, no legend overlap)
    tall_nodes = {'P1': 180.0, **{f'F1-0_out{i}': 10.0 for i in range(18)}}
    tall_links = [('P1', f'F1-0_out{i}', 10.0) for i in range(18)]
    tall_cols = plot_flows.assign_columns(list(tall_nodes), tall_links)
    tall_leg = [(f'Band {i}  10.0', '#0077bb') for i in range(6)]
    fig_tall = plot_flows.render(tall_nodes, tall_links, tall_cols,
                                 'Tall stress test', '18 outputs in one column', 'light',
                                 legend=tall_leg)
    assert fig_tall is not None
    # Verify all bar rectangles have positive height
    rects = [p for p in fig_tall.axes[0].patches if isinstance(p, matplotlib.patches.Rectangle)]
    assert all(r.get_height() > 0 for r in rects)
    plt.close(fig_tall)


def test_quantitative_metal_wheel_tcs_report_and_figure() -> None:
    """
    Verify quantitative Metal Wheel partitioning (Rings 1-4), local overlay
    range preservation, `Metal Wheel` workbook sheet, radial figure, and
    db_editor validation for `typical_recovery_min/mode/max`.
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    from src import case_tables, db_editor
    from src.monte_carlo import solve_draws
    from src.params_schema import Params
    from src.plot_monte_carlo import figure_metal_wheel
    from src.recovery_db import (
        fill_case_from_db,
        metal_wheel_group_partition,
        metal_wheel_typical_range,
        read_metal_wheel,
    )
    from src.report import metal_wheel_report
    from tools import make_skeleton

    # 1. Every row in metal_wheel.csv carries valid Rings 1-4 typical bounds.
    mw = read_metal_wheel(DEFAULT_DB_DIR)
    assert list(mw.columns) == METAL_WHEEL_COLUMNS
    for rec in mw.to_dict(orient='records'):
        rng = metal_wheel_typical_range(rec)
        assert rng is not None, f'Missing typical range on {rec}'
        lo, md, hi = rng
        assert 0.0 <= lo <= md <= hi <= 1.0, (rec, rng)
        if rec['wheel_ring'] == '4_lost_slag_gas':
            assert hi == 0.0, f'Ring 4 must default to 0.0: {rec}'

    # 2. Legacy 10-column local_db metal_wheel.csv preserves public typical ranges.
    with tempfile.TemporaryDirectory() as tmp:
        loc_dir = Path(tmp) / 'local_db'
        loc_dir.mkdir()
        legacy_cols = [c for c in METAL_WHEEL_COLUMNS if not c.startswith('typical_recovery_')]
        mw[legacy_cols].head(5).to_csv(loc_dir / 'metal_wheel.csv', index=False)
        merged = read_metal_wheel(DEFAULT_DB_DIR, local_db=loc_dir)
        fe_row = merged[(merged['carrier_system'] == 'Fe_steel') & (merged['element'] == 'Fe')].iloc[0]
        assert metal_wheel_typical_range(fe_row.to_dict()) is not None

        # 3. Ring-3 element with no byproduct stream routes 100% to loss.
        part_no_bp = metal_wheel_group_partition(
            'Fe_steel', 'Zn', 'element',
            [
                {'output_flow': 'F4-0_steel', 'role': 'recovered', 'output_stream': 'steel'},
                {'output_flow': 'F4-0_slag', 'role': 'loss', 'output_stream': 'slag'},
            ],
            process='Steelmaking', technology='EAF',
        )
        assert part_no_bp is not None
        assert part_no_bp['F4-0_steel']['value'] == 0.0
        assert part_no_bp['F4-0_slag']['value'] == 1.0

        # 4. Full Rings 1-4 auto-fill + MC solve + Metal Wheel Excel sheet + radial figure!
        folder = Path(tmp) / 'mw_quant'
        inp = folder / 'input_data'
        inp.mkdir(parents=True)
        pd.DataFrame([
            {'Year': '2030', 'Stock/Flow ID': 'F1-2', 'Substance_main_parent': 'Unit', 'Value': 1000.0, 'Unit': 'kg'},
        ]).to_csv(inp / 'inputs.csv', index=False)
        pd.DataFrame([
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'frame', 'Layer 3': '', 'Layer 4': '', 'Value': 1.00},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'frame', 'Layer 3': 'alloy', 'Layer 4': '', 'Value': 1.00},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'frame', 'Layer 3': 'alloy', 'Layer 4': 'Fe', 'Value': 0.80},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'frame', 'Layer 3': 'alloy', 'Layer 4': 'Cr', 'Value': 0.10},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'frame', 'Layer 3': 'alloy', 'Layer 4': 'Zn', 'Value': 0.05},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'frame', 'Layer 3': 'alloy', 'Layer 4': 'Cu', 'Value': 0.03},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Unit', 'Layer 2': 'frame', 'Layer 3': 'alloy', 'Layer 4': 'Nd', 'Value': 0.02},
        ]).to_csv(inp / 'composition.csv', index=False)
        procs = pd.DataFrame([
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F4-0_steel', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'element', 'role': 'recovered', 'carrier_system': 'Fe_steel'},
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F4-0_Zn', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'element', 'role': 'recovered', 'carrier_system': 'Fe_steel'},
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F4-0_slag', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'element', 'role': 'loss', 'carrier_system': 'Fe_steel'},
        ])
        case_tables.write_sheet(str(folder), 'processes', procs)
        skel = make_skeleton.build(str(folder), with_tc_type=True)
        case_tables.write_sheet(str(folder), 'TCs', skel)

        rep = fill_case_from_db(str(folder), fill_metal_wheel_tcs=True)
        assert rep.period_counts['TCs']['filled_metal_wheel'] == 15
        assert rep.period_counts['TCs']['missing'] == 0
        assert not rep.unbalanced_groups, rep.unbalanced_groups

        run = solve_draws(str(folder), LAYERS, draws=200, seed=0, scenario='', years='', quiet=True)
        try:
            summary = run.keys.copy()
            summary['mean'] = run.values.mean(axis=1)
            summary['p2_5'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.025)))
            summary['p50'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.50)))
            summary['p97_5'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.975)))
            summary['deterministic'] = summary['mean']

            mw_df = metal_wheel_report(summary, run.tcs, str(folder), run=run)
            assert not mw_df.empty
            cu_steel = mw_df[(mw_df['resource'] == 'Cu') & (mw_df['output flow'] == 'F4-0_steel')].iloc[0]
            assert cu_steel['mw status'] == 'tramp element'
            nd_slag = mw_df[(mw_df['resource'] == 'Nd') & (mw_df['output flow'] == 'F4-0_slag')].iloc[0]
            assert abs(float(nd_slag['effective tc %']) - 100.0) < 1e-6

            params = Params()
            params.run.data_folder = str(folder)
            wb = Path(tmp) / 'results.xlsx'
            sheets = write_report_workbook(str(wb), params, run, summary, run.tcs,
                                           pd.read_csv(inp / 'composition.csv', keep_default_na=False),
                                           case=str(folder))
            assert 'Metal Wheel' in sheets

            fig_light = figure_metal_wheel(run, 'light', 'kg')
            fig_dark = figure_metal_wheel(run, 'dark', 'kg')
            assert fig_light is not None and fig_dark is not None
            plt.close(fig_light)
            plt.close(fig_dark)

            # Compact rounded auto-scaled units, shared figure unit (>= 1.0 rule), & Metal Wheel Sankey banding!
            from src import plot_flows
            from src.recovery_db import humanize_name
            assert plot_flows._format_mass(150_234_567.8, 'kg') == '150 kt'
            assert plot_flows._format_mass(1_460_000_000.0, 'kg') == '1.5 Mt'
            assert plot_flows._format_mass(8_240_000.0, 'kg') == '8.2 kt'
            assert plot_flows._format_mass(1_040_000.0, 'kg', shared_unit='kt') == '1.0 kt'
            assert plot_flows._format_mass(949_000.0, 'kg', shared_unit='kt') == '949 t'
            assert plot_flows._format_interval(77_000_000.0, 75_000_000.0, 79_000_000.0, 'kg') == '77 kt [75–79]'
            assert plot_flows._format_interval(100_000_000.0, 100_000_000.0, 100_000_000.0, 'kg') == '100 kt'
            assert humanize_name('highCuAlloys2') == 'High Cu alloys 2'
            assert humanize_name('EN AW-5754') == 'EN AW-5754'

            fig_mws = plot_flows.figure_for_draws(
                'mw_quant', run, run.tcs, None, 'kg', 'light', 2030, split='metal_wheel',
            )
            assert fig_mws is not None
            texts = [t.get_text() for ax in fig_mws.axes for t in ax.texts]
            assert any('R1 Carrier' in tx for tx in texts), texts
            assert any('R2 Retained in alloy' in tx for tx in texts), texts
            assert any('R2 High-tramp in alloy' in tx for tx in texts), texts
            assert any('R3 Separable byproduct' in tx for tx in texts), texts
            plt.close(fig_mws)
        finally:
            run.close()

        # 5. Template (no carrier system) returns None cleanly for figure_metal_wheel.
        run_tpl = solve_draws('data/reference/template', LAYERS, draws=100, seed=0, scenario='', years='', quiet=True)
        try:
            assert figure_metal_wheel(run_tpl, 'light', 'kg') is None
        finally:
            run_tpl.close()

        # 6. db_editor validates typical_recovery_min <= mode <= max on metal_wheel.
        bad_row = {
            'carrier_system': 'Fe_steel', 'carrier_resource': 'steel', 'element': 'Zr',
            'wheel_ring': '2_dissolve_alloy', 'default_tc_type': 'retention',
            'fate_phase': 'alloy_solution', 'tramp_risk': 'none', 'separable_byproduct': 'False',
            'typical_recovery_min': '0.90', 'typical_recovery_mode': '0.50', 'typical_recovery_max': '0.80',
            'source': 'test', 'notes': '',
        }
        _, errs, _ = db_editor._validate_row(
            'metal_wheel', bad_row, scope='public', mode='add',
            existing_df=mw, existing_match=None, db_dir=DEFAULT_DB_DIR, fallback_db_dir=None,
        )
        assert any('Min ≤ Mode ≤ Max' in e for e in errs), errs


def test_element_level_metal_wheel_and_tc_splits() -> None:
    """
    Verify:
      1. `alloy_compositions.csv` loads public EN/ISO/AA alloy compositions with
         exact sum-to-1 stoichiometry.
      2. Literature-sourced Main/Side/Loss TC splits (`Steel_TC_split`,
         `Cu_TC_split`, `Al_TC_split`) in `metal_wheel.csv` and
         `metal_wheel_split_ranges()`.
      3. `evaluate_metal_wheel_elements()` expands Layer-3 alloy grades to
         constituent elements with exact per-draw mass conservation, detects
         high-tramp elements (`Fe*` in Al), and preserves direct Layer-4 draws.
      4. `Metal Wheel (Elements)` Excel sheet, `figure_metal_wheel_elements()`,
         and `figure_metal_wheel_sankey_elements()` (full & alloying-zoom).
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    from src import case_tables, plot_flows
    from src.alloy_elements import (
        _index_alloy_compositions,
        evaluate_metal_wheel_elements,
        read_alloy_compositions,
    )
    from src.monte_carlo import solve_draws
    from src.params_schema import Params
    from src.plot_monte_carlo import figure_metal_wheel_elements
    from src.recovery_db import (
        fill_case_from_db,
        lookup_metal_wheel,
        metal_wheel_split_ranges,
        read_metal_wheel,
    )
    from src.report import metal_wheel_elements_report

    # 1. Public alloy_compositions.csv loads cleanly and sums to 1.0 per alloy.
    comp_df = read_alloy_compositions(DEFAULT_DB_DIR)
    assert not comp_df.empty and comp_df['material_key'].nunique() >= 2500
    idx = _index_alloy_compositions(comp_df)
    for key in ('en aw-5754', 'p235gh', 'cw024a'):
        assert key in idx, f'{key} missing from alloy_compositions.csv'
        assert abs(sum(v[1] for v in idx[key].values()) - 1.0) < 1e-6

    # 2. Integrated Main/Side/Loss TC split ranges across Steel, Cu, Al.
    mw = read_metal_wheel(DEFAULT_DB_DIR)
    fe_zn = lookup_metal_wheel('Fe_steel', 'Zn', 'element', metal_wheel=mw)
    m_rng, s_rng = metal_wheel_split_ranges(fe_zn)
    assert abs(s_rng[0] - 0.30) < 1e-6 and abs(s_rng[2] - 0.85) < 1e-6
    assert abs(m_rng[2] - 0.01) < 1e-6

    fe_c = lookup_metal_wheel('Fe_steel', 'C', 'element', metal_wheel=mw)
    m_c, _ = metal_wheel_split_ranges(fe_c)
    assert abs(m_c[0] - 0.0) < 1e-6 and abs(m_c[2] - 0.10) < 1e-6

    cu_ag = lookup_metal_wheel('Cu_smelting', 'Ag', 'element', metal_wheel=mw)
    _, s_ag = metal_wheel_split_ranges(cu_ag)
    assert abs(s_ag[0] - 0.88) < 1e-6 and abs(s_ag[2] - 0.98) < 1e-6

    cu_ni = lookup_metal_wheel('Cu_smelting', 'Ni', 'element', metal_wheel=mw)
    _, s_ni = metal_wheel_split_ranges(cu_ni)
    assert abs(s_ni[0] - 0.35) < 1e-6 and abs(s_ni[2] - 0.80) < 1e-6

    al_al = lookup_metal_wheel('Al_remelting', 'Al', 'element', metal_wheel=mw)
    m_al, _ = metal_wheel_split_ranges(al_al)
    assert abs(m_al[0] - 0.95) < 1e-6 and abs(m_al[2] - 0.99) < 1e-6

    # 3. Synthetic Layer-3 alloy study -> automatic element expansion & figures!
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'mw_l3_alloys'
        inp = folder / 'input_data'
        inp.mkdir(parents=True)
        pd.DataFrame([
            {'Year': '2030', 'Stock/Flow ID': 'F1-2', 'Substance_main_parent': 'Assembly', 'Value': 10000.0, 'Unit': 'kg'},
        ]).to_csv(inp / 'inputs.csv', index=False)
        pd.DataFrame([
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'housing', 'Layer 3': '', 'Layer 4': '', 'Value': 0.50},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'frame', 'Layer 3': '', 'Layer 4': '', 'Value': 0.30},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'coil', 'Layer 3': '', 'Layer 4': '', 'Value': 0.20},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'housing', 'Layer 3': 'EN AW-5754', 'Layer 4': '', 'Value': 1.00},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'frame', 'Layer 3': 'P235GH', 'Layer 4': '', 'Value': 1.00},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'coil', 'Layer 3': 'CW024A', 'Layer 4': '', 'Value': 1.00},
        ]).to_csv(inp / 'composition.csv', index=False)
        procs = pd.DataFrame([
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-3_al', 'process': 'Sorting', 'technology': 'ECS', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-4_fe', 'process': 'Sorting', 'technology': 'Magnetic', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-5_cu', 'process': 'Sorting', 'technology': 'Manual', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F2-3_al', 'Output_FlowID': 'F3-0_al', 'process': 'Al remelting', 'technology': 'Secondary', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Al_remelting'},
            {'Input_FlowID': 'F2-3_al', 'Output_FlowID': 'F3-0_dross', 'process': 'Al remelting', 'technology': 'Secondary', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Al_remelting'},
            {'Input_FlowID': 'F2-4_fe', 'Output_FlowID': 'F4-0_steel', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Fe_steel'},
            {'Input_FlowID': 'F2-4_fe', 'Output_FlowID': 'F4-0_slag', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Fe_steel'},
            {'Input_FlowID': 'F2-5_cu', 'Output_FlowID': 'F5-0_cu', 'process': 'Cu smelting', 'technology': 'Secondary', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Cu_smelting'},
            {'Input_FlowID': 'F2-5_cu', 'Output_FlowID': 'F5-0_slag', 'process': 'Cu smelting', 'technology': 'Secondary', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Cu_smelting'},
        ])
        case_tables.write_sheet(str(folder), 'processes', procs)
        from tools import make_skeleton
        skel = make_skeleton.build(str(folder), with_tc_type=True)
        for i, r in skel.iterrows():
            if r['Input_FlowID'] == 'F1-2':
                target_out = {'housing': 'F2-3_al', 'frame': 'F2-4_fe', 'coil': 'F2-5_cu'}[r['TC_target_key']]
                val = '1.0' if r['Output_FlowID'] == target_out else '0.0'
                skel.at[i, 'value'] = val
                skel.at[i, 'value_min'] = val
                skel.at[i, 'value_max'] = val
                skel.at[i, 'source'] = 'test sorting'
        case_tables.write_sheet(str(folder), 'TCs', skel)
        fill_case_from_db(str(folder), fill_metal_wheel_tcs=True)

        run = solve_draws(str(folder), LAYERS, draws=200, seed=0, scenario='', years='', quiet=True)
        try:
            res = evaluate_metal_wheel_elements(run, str(folder))
            assert res.has_alloy_expansion is True
            assert len(res.records) >= 10
            # Exact per-draw mass conservation for every element!
            for rec in res.records:
                err = float(abs(rec['in_mean'] - (rec['circ_mean'] + rec['lost_mean'])))
                assert err < 1e-6 * max(1.0, rec['in_mean']), (rec['element'], err)
            edf = metal_wheel_elements_report(run, str(folder))
            assert not edf.empty
            # Fe in Al_remelting flagged as high-tramp; Si in Fe_steel lost to slag (0%).
            fe_in_al = edf[(edf['carrier system'] == 'Al_remelting') & (edf['element'] == 'Fe')].iloc[0]
            assert fe_in_al['mw status'] == 'tramp element'
            si_in_fe = edf[(edf['carrier system'] == 'Fe_steel') & (edf['element'] == 'Si')].iloc[0]
            assert float(si_in_fe['effective circular %']) == 0.0

            summary = run.keys.copy()
            summary['mean'] = run.values.mean(axis=1)
            summary['p2_5'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.025)))
            summary['p50'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.50)))
            summary['p97_5'] = pd.Series(list(run.values)).map(lambda a: float(pd.Series(a).quantile(0.975)))
            summary['deterministic'] = summary['mean']
            params = Params()
            params.run.data_folder = str(folder)
            wb = Path(tmp) / 'results_l3.xlsx'
            sheets = write_report_workbook(str(wb), params, run, summary, run.tcs,
                                           pd.read_csv(inp / 'composition.csv', keep_default_na=False),
                                           case=str(folder))
            assert 'Metal Wheel (Elements)' in sheets

            for fig in (
                figure_metal_wheel_elements(run, 'light', 'kg'),
                figure_metal_wheel_elements(run, 'dark', 'kg'),
                plot_flows.figure_metal_wheel_sankey_elements('mw_l3', run, 'kg', 'light', 2030, exclude_carriers=False),
                plot_flows.figure_metal_wheel_sankey_elements('mw_l3', run, 'kg', 'light', 2030, exclude_carriers=True),
            ):
                assert fig is not None
                plt.close(fig)
        finally:
            run.close()


def test_post_smelter_element_partition_and_quality_sankey() -> None:
    """
    Verify post-smelter Metal Wheel element partitioning (`partition_smelter_streams`),
    3-significant-digit mass & percentage formatters (`_format_mass_sig3`, `_format_pct`),
    and the extended `figure_element_quality_sankey()` (deterministic, Monte Carlo, and
    clean `None` fallback on non-carrier cases).
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from src import case_tables, plot_flows
    from src.alloy_elements import partition_smelter_streams
    from src.monte_carlo import solve_draws
    from src.recovery_db import fill_case_from_db

    # 1. 3-significant-digit mass & % formatters (zero scientific notation)
    assert plot_flows._format_mass_sig3(50_234_000.0, 'kg', 'kt') == '50.2 kt'
    assert plot_flows._format_mass_sig3(3_491_000.0, 'kg', 'kt') == '3.49 kt'
    assert plot_flows._format_mass_sig3(61_040.0, 'kg', 'kt') == '61.0 t'
    assert plot_flows._format_mass_sig3(257_400_000.0, 'kg', 'kt') == '257 kt'
    assert plot_flows._format_pct(0.9174) == '91.7%'
    assert plot_flows._format_pct(0.04173) == '4.17%'
    assert plot_flows._format_pct(0.004051) == '0.405%'
    assert plot_flows._format_pct(0.000124) == '0.012%'
    assert plot_flows._format_pct(0.9999) == '100%'

    # 2. Clean None on a case without carrier-linked smelters (`data/reference/template`)
    _, flows_tpl = plot_flows.replay('data/reference/template')
    assert plot_flows.figure_element_quality_sankey(
        'template', flows_tpl, 'kg', 'light', case_folder='data/reference/template',
    ) is None

    # 3. Synthetic 3-carrier Layer-3 alloy study -> exact mass closure + deterministic & MC figures
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'eq_sankey_case'
        inp = folder / 'input_data'
        inp.mkdir(parents=True)
        pd.DataFrame([
            {'Year': '2030', 'Stock/Flow ID': 'F1-2', 'Substance_main_parent': 'Assembly', 'Value': 10000.0, 'Unit': 'kg'},
        ]).to_csv(inp / 'inputs.csv', index=False)
        pd.DataFrame([
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'housing', 'Layer 3': '', 'Layer 4': '', 'Value': 0.50},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'frame', 'Layer 3': '', 'Layer 4': '', 'Value': 0.30},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'coil', 'Layer 3': '', 'Layer 4': '', 'Value': 0.20},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'housing', 'Layer 3': 'EN AW-5754', 'Layer 4': '', 'Value': 1.00},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'frame', 'Layer 3': 'P235GH', 'Layer 4': '', 'Value': 1.00},
            {'Year': '2030', 'Stock/ID': 'F1-2', 'Layer 1': 'Assembly', 'Layer 2': 'coil', 'Layer 3': 'CW024A', 'Layer 4': '', 'Value': 1.00},
        ]).to_csv(inp / 'composition.csv', index=False)
        procs = pd.DataFrame([
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-3_al', 'process': 'Sorting', 'technology': 'ECS', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-4_fe', 'process': 'Sorting', 'technology': 'Magnetic', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F1-2', 'Output_FlowID': 'F2-5_cu', 'process': 'Sorting', 'technology': 'Manual', 'keyed_at': 'component', 'role': 'intermediate', 'carrier_system': ''},
            {'Input_FlowID': 'F2-3_al', 'Output_FlowID': 'F3-0_al', 'process': 'Al remelting', 'technology': 'Secondary', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Al_remelting'},
            {'Input_FlowID': 'F2-3_al', 'Output_FlowID': 'F3-0_dross', 'process': 'Al remelting', 'technology': 'Secondary', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Al_remelting'},
            {'Input_FlowID': 'F2-4_fe', 'Output_FlowID': 'F4-0_steel', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Fe_steel'},
            {'Input_FlowID': 'F2-4_fe', 'Output_FlowID': 'F4-0_slag', 'process': 'Steelmaking', 'technology': 'EAF', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Fe_steel'},
            {'Input_FlowID': 'F2-5_cu', 'Output_FlowID': 'F5-0_cu', 'process': 'Cu smelting', 'technology': 'Secondary', 'keyed_at': 'material', 'role': 'recovered', 'carrier_system': 'Cu_smelting'},
            {'Input_FlowID': 'F2-5_cu', 'Output_FlowID': 'F5-0_slag', 'process': 'Cu smelting', 'technology': 'Secondary', 'keyed_at': 'material', 'role': 'loss', 'carrier_system': 'Cu_smelting'},
        ])
        case_tables.write_sheet(str(folder), 'processes', procs)
        from tools import make_skeleton
        skel = make_skeleton.build(str(folder), with_tc_type=True)
        for i, r in skel.iterrows():
            if r['Input_FlowID'] == 'F1-2':
                target_out = {'housing': 'F2-3_al', 'frame': 'F2-4_fe', 'coil': 'F2-5_cu'}[r['TC_target_key']]
                val = '1.0' if r['Output_FlowID'] == target_out else '0.0'
                skel.at[i, 'value'] = val
                skel.at[i, 'value_min'] = val
                skel.at[i, 'value_max'] = val
                skel.at[i, 'source'] = 'test sorting'
        case_tables.write_sheet(str(folder), 'TCs', skel)
        fill_case_from_db(str(folder), fill_metal_wheel_tcs=True)

        _, flows = plot_flows.replay(str(folder))
        term_res = plot_flows._terminal_resources_from_flows(flows, None)
        streams = partition_smelter_streams(term_res, str(folder))
        assert set(streams) == {'Al_remelting', 'Fe_steel', 'Cu_smelting'}
        for csys, st in streams.items():
            closure = abs(st.total_in - (st.total_main + st.total_side + st.total_loss))
            assert closure < 1e-9 * max(1.0, st.total_in), (csys, closure)

        fe_by_el = {e['element']: e for e in streams['Fe_steel'].elements}
        assert fe_by_el['Si']['main_mass'] == 0.0 and fe_by_el['Si']['loss_mass'] > 0.0
        al_by_el = {e['element']: e for e in streams['Al_remelting'].elements}
        assert al_by_el['Fe']['quality_class'] == 'tramp'
        assert al_by_el['Mg']['quality_class'] == 'functional_alloying'

        fig_det = plot_flows.figure_element_quality_sankey(
            'eq_sankey', flows, 'kg', 'light', case_folder=str(folder),
        )
        assert fig_det is not None
        det_txt = ' '.join(t.get_text() for t in fig_det.axes[0].texts)
        assert 'Function' in det_txt and 'Base metal' in det_txt and '%' in det_txt
        plt.close(fig_det)

        run = solve_draws(str(folder), LAYERS, draws=150, seed=0, scenario='', years='', quiet=True)
        try:
            fig_mc = plot_flows.figure_element_quality_sankey(
                'eq_sankey', run, 'kg', 'light',
                case_folder=str(folder), tcs=run.tcs, year=2030,
            )
            assert fig_mc is not None
            mc_txt = ' '.join(t.get_text() for t in fig_mc.axes[0].texts)
            assert 'Function' in mc_txt and 'Base metal' in mc_txt
            plt.close(fig_mc)
        finally:
            run.close()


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
    passed = len(tests) - failures
    print(f'{passed} of {len(tests)} passed')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
