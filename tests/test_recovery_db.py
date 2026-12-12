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

from src import bootstrap
from src.recovery_db import (
    DEFAULT_DB_DIR,
    MATERIAL_COLUMNS,
    PROCESS_COLUMNS,
    STANDARD_TC_COLUMNS,
    TC_DB_COLUMNS,
    classify_material,
    classify_status,
    fill_case_from_db,
    read_database,
    write_database,
)
from src.recovery_model_LA import RecoveryModelLA
from src.recovery_model_optimized import RecoveryModelOptimized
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

        # Check standardised column order
        filled_tcs = pd.read_excel(case_dir / 'input_data' / 'case.xlsx', sheet_name='TCs')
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
