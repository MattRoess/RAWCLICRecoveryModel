"""
tests/test_webapp.py
====================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

End-to-end tests for the zero-dependency local Web App (`src/webapp_backend.py`
and `src/webapp.py`):
  - State & template discovery
  - Tier-A CSV upload inspection (comma & semicolon delimited, error detection)
  - Full 4-step New Study Wizard creation in an isolated temporary directory
    (case.xlsx generation, Metal Wheel zeros, common DB auto-fill, soft-grey
    `auto (1 - others)` residual formatting, and private `studies.csv` registration)
  - Live HTTP server routes (static assets, bundled Luciole fonts, JSON APIs,
    path-traversal 403 protection, and background stage runner polling)

    ./.venv/bin/python tests/test_webapp.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.bootstrap import ensure_venv
ensure_venv()

import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import traceback
from urllib import error as urlerror, request as urlrequest

import openpyxl
import pandas as pd

from src import case_tables, db_editor, version_history as vh, webapp, webapp_backend as backend, wizard_intelligence


def test_state_and_templates_load_cleanly() -> None:
    st = backend.get_state()
    assert st['valid'] is True
    assert 'studies' in st and len(st['studies']) >= 1
    assert 'Fe_steel' in st['vocabularies']['carrier_systems']
    assert 'measured' in st['vocabularies']['source_origins']

    tpl = backend.get_wizard_templates()
    assert len(tpl['templates']) >= 3
    assert 'Year,Stock/Flow ID' in tpl['sample_inputs_csv']


def test_csv_upload_inspector_handles_valid_semicolon_and_errors() -> None:
    # Valid comma CSV (built-in demo)
    ok = backend.inspect_csv_upload(backend.SAMPLE_DEMO_INPUTS_CSV, backend.SAMPLE_DEMO_COMPOSITION_CSV)
    assert ok['ok'] is True, f'Expected valid demo CSVs, got {ok}'
    assert ok['summary']['inflow_flow_id'] == 'F1_collected'
    assert ok['summary']['deepest_layer'] == 'material'
    assert ok['summary']['unit'] == 't'

    # European semicolon-delimited Excel CSV export
    semi_in = backend.SAMPLE_DEMO_INPUTS_CSV.replace(',', ';')
    semi_comp = backend.SAMPLE_DEMO_COMPOSITION_CSV.replace(',', ';')
    ok_semi = backend.inspect_csv_upload(semi_in, semi_comp)
    assert ok_semi['ok'] is True, f'Semicolon CSV should parse cleanly: {ok_semi}'

    # Direct Excel tab-separated copy-paste (TSV)
    tsv_in = backend.SAMPLE_DEMO_INPUTS_CSV.replace(',', '\t')
    tsv_comp = backend.SAMPLE_DEMO_COMPOSITION_CSV.replace(',', '\t')
    ok_tsv = backend.inspect_csv_upload(tsv_in, tsv_comp)
    assert ok_tsv['ok'] is True, f'Excel TSV paste should parse cleanly: {ok_tsv}'
    assert ok_tsv['summary']['inflow_flow_id'] == 'F1_collected'

    # Missing required columns must fail loudly with plain-English message
    bad = backend.inspect_csv_upload('Year,Value\n2030,100\n', backend.SAMPLE_DEMO_COMPOSITION_CSV)
    assert bad['ok'] is False
    assert any('missing required column' in e.lower() for e in bad['errors'])


def test_new_study_wizard_end_to_end_isolated() -> None:
    """Create a complete private study inside a temp root without touching repo files."""
    tpl = backend.WIZARD_PROCESS_TEMPLATES[2]  # Minimal 2-stage template
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        res = backend.create_new_study(
            {
                'study_id': 'pv_demo_unit',
                'combine_title': 'PV Demo Unit',
                'description': 'Isolated wizard end-to-end test',
                'is_private': True,
                'include_improved': True,
                'improvement_start': '2025',
                'improvement_end': '2050',
                'input_mode': 'local',
                'inputs_csv': backend.SAMPLE_DEMO_INPUTS_CSV,
                'composition_csv': backend.SAMPLE_DEMO_COMPOSITION_CSV,
                'processes': tpl['processes'],
                'auto_fill_db': True,
                'use_metal_wheel': True,
                'translations': [
                    {'scope': 'material', 'raw_name': 'DemoUnit', 'display_name': 'Demo Unit (Test)'},
                ],
            },
            base_root=tmp_root,
        )
        assert res['ok'] is True
        assert res['scope'] == 'private'
        assert res['data_folder'] == 'data/raw/pv_demo_unit'
        assert res['rows_generated'] > 0

        case_xlsx = tmp_root / 'data' / 'raw' / 'pv_demo_unit' / 'input_data' / 'case.xlsx'
        assert case_xlsx.exists()
        wb = openpyxl.load_workbook(case_xlsx)
        assert {'source', 'processes', 'TCs', 'TCs_improved'}.issubset(set(wb.sheetnames))
        wb.close()

        # Registered strictly inside private database_local/studies.csv, NOT public DB!
        loc_studies = tmp_root / 'data' / 'raw' / 'database_local' / 'studies.csv'
        assert loc_studies.exists()
        assert 'pv_demo_unit' in loc_studies.read_text()
        assert not (tmp_root / 'data' / 'database' / 'studies.csv').exists()

        loc_trans = tmp_root / 'data' / 'raw' / 'database_local' / 'translations.csv'
        assert loc_trans.exists()
        assert 'Demo Unit (Test)' in loc_trans.read_text()


def test_backend_apis_security_and_live_job() -> None:
    """Verify database explorer, TC editor, path-traversal guard, and live Stage 02 job."""
    mw = backend.get_database_table('metal_wheel', scope='public', query='Cu')
    assert mw['total'] >= 190
    assert mw['filtered'] >= 10

    tcs = backend.get_tcs('data/reference/template', 'TCs')
    assert tcs['exists'] is True
    assert tcs['stats']['total_rows'] == 22
    assert tcs['stats']['unbalanced_groups'] == 0
    assert tcs['file_mtime'] != ''
    assert isinstance(tcs['history_count'], int)
    assert all('_output_role' in r for r in tcs['rows'])

    # Multi-case explicit sub-stream results routing (`batteries` -> `data/battery_nmc_high`)
    res_sub = backend.get_results(study_id='batteries', case_folder='data/battery_nmc_high')
    assert res_sub['case_folder'] == 'data/battery_nmc_high'

    # Path traversal outside repo must raise PermissionError
    try:
        backend.safe_repo_path('../../etc')
        raise AssertionError('Path traversal should have raised PermissionError')
    except PermissionError:
        pass

    # Live background job: Stage 02 check on `template`
    jm = backend.JobManager()
    job = jm.start('02', study='template')
    job_id = job['job_id']
    deadline = time.time() + 30
    final = job
    while time.time() < deadline:
        final = jm.snapshot(job_id)
        if final['status'] != 'running':
            break
        time.sleep(0.15)
    assert final['status'] == 'done', f'Stage 02 job did not complete cleanly: {final}'
    assert final['return_code'] == 0


def test_version_history_snapshots_pruning_diff_and_undoable_restore() -> None:
    """Verify automatic snapshots, 30-cap pruning, conflict guard, diff preview, and undoable restore."""
    # 1. Case workbook history (isolated temp copy of a real case.xlsx workbook)
    with tempfile.TemporaryDirectory() as tmp:
        case_dir = Path(tmp) / 'case_copy'
        inp_dir = case_dir / 'input_data'
        inp_dir.mkdir(parents=True)
        src_xlsx = backend.ROOT / 'data' / 'bev_electronics_wiring' / 'input_data' / 'case.xlsx'
        dst_xlsx = inp_dir / 'case.xlsx'
        shutil.copy2(src_xlsx, dst_xlsx)

        mtime1, human1 = vh.file_mtime_info(dst_xlsx)
        assert mtime1 and human1

        # Matching mtime passes; mismatched mtime raises ConflictError; force=True bypasses
        vh.check_no_external_conflict(mtime1, human1, mtime1, label='case.xlsx')
        try:
            vh.check_no_external_conflict(mtime1, human1, 'stale_mtime_999', label='case.xlsx')
            raise AssertionError('Expected ConflictError on stale mtime')
        except vh.ConflictError as err:
            assert err.disk_mtime == mtime1
            assert err.disk_time_str == human1
        vh.check_no_external_conflict(mtime1, human1, 'stale_mtime_999', label='case.xlsx', force=True)

        # Rapid snapshot burst: 35 snapshots must prune cleanly to MAX_SNAPSHOTS (30) without collisions
        for i in range(35):
            meta = vh.create_snapshot('case', inp_dir, label=f'Burst checkpoint {i:02d}', summary=f'step {i}')
            assert meta is not None
        snaps = vh.list_snapshots('case', inp_dir)
        assert len(snaps) == vh.MAX_SNAPSHOTS, f'Expected {vh.MAX_SNAPSHOTS} pruned snapshots, got {len(snaps)}'
        assert snaps[0]['label'] == 'Burst checkpoint 34'

        # Capture clean baseline snapshot, edit one TC cell, verify row-level diff preview
        df_orig = case_tables.read(str(case_dir), 'TCs', dtype=str)
        orig_val = str(df_orig.loc[0, 'value'])
        new_val = '0.777' if orig_val != '0.777' else '0.666'
        snap_base = vh.create_snapshot('case', inp_dir, label='Baseline before edit', summary='initial')
        assert snap_base is not None

        df_mod = df_orig.copy()
        df_mod.loc[0, 'value'] = new_val
        case_tables.write_sheet(str(case_dir), 'TCs', df_mod)
        assert str(case_tables.read(str(case_dir), 'TCs', dtype=str).loc[0, 'value']) == new_val

        diff = vh.preview_restore_diff('case', inp_dir, snap_base['snapshot_id'])
        assert diff['has_changes'] is True
        assert any(sec['name'] == 'TCs' and sec['modified'] == 1 for sec in diff['sections'])

        # Undoable restore: restores original value AND creates a safety backup of the edited state!
        restored = vh.restore_snapshot('case', inp_dir, snap_base['snapshot_id'])
        assert restored['ok'] is True
        assert restored['safety_backup_id']
        assert str(case_tables.read(str(case_dir), 'TCs', dtype=str).loc[0, 'value']) == orig_val

        # Undo the restore using the automatic safety backup -> recovers `new_val`
        undo_res = vh.restore_snapshot('case', inp_dir, restored['safety_backup_id'])
        assert undo_res['ok'] is True
        assert str(case_tables.read(str(case_dir), 'TCs', dtype=str).loc[0, 'value']) == new_val

    # 2. Database history + synchronized recovery_database.xlsx regeneration
    with tempfile.TemporaryDirectory() as tmp:
        db_dir = Path(tmp) / 'db_copy'
        db_dir.mkdir(parents=True)
        for fname in vh.DB_TRACKED_FILES:
            src_f = backend.DEFAULT_DB_DIR / fname
            if src_f.exists():
                shutil.copy2(src_f, db_dir / fname)

        db_mtime, _ = vh.db_mtime_info(db_dir)
        assert db_mtime
        snap_db = vh.create_snapshot('database', db_dir, label='Clean DB baseline')
        assert snap_db is not None

        # Append a synthetic translation row on disk
        tr_path = db_dir / 'translations.csv'
        tr_df = pd.read_csv(tr_path, keep_default_na=False, dtype=str)
        tr_df = pd.concat([tr_df, pd.DataFrame([{
            'scope': 'material',
            'raw_name': 'TEST_ALLOY_PHASE_A',
            'display_name': 'Test Alloy Phase A',
            'canonical_key': 'test_alloy_phase_a',
            'origin': 'manual',
            'notes': 'phase A unit test',
        }])], ignore_index=True)
        tr_df.to_csv(tr_path, index=False)

        db_diff = vh.preview_restore_diff('database', db_dir, snap_db['snapshot_id'])
        assert db_diff['has_changes'] is True
        assert any(sec['name'] == 'translations.csv' and sec['removed'] == 1 for sec in db_diff['sections'])

        # Restore database -> removes synthetic row AND regenerates synchronized recovery_database.xlsx
        db_rest = vh.restore_snapshot('database', db_dir, snap_db['snapshot_id'])
        assert db_rest['ok'] is True
        assert 'TEST_ALLOY_PHASE_A' not in tr_path.read_text(encoding='utf-8')
        synced_xlsx = db_dir / 'recovery_database.xlsx'
        assert synced_xlsx.exists(), 'Database restore must regenerate synchronized recovery_database.xlsx'
        wb = openpyxl.load_workbook(synced_xlsx, read_only=True)
        assert {'transfer_coefficients', 'translations', 'metal_wheel'}.issubset(set(wb.sheetnames))
        wb.close()


def test_db_editor_crud_validation_protections_and_sync() -> None:
    """Verify validated Add/Edit/Delete across all 7 DB tables, protections, Metal Wheel alerts, and sync."""
    with tempfile.TemporaryDirectory() as tmp:
        db_dir = Path(tmp) / 'db_copy'
        db_dir.mkdir(parents=True)
        for fname in vh.DB_TRACKED_FILES:
            src_f = backend.DEFAULT_DB_DIR / fname
            if src_f.exists():
                shutil.copy2(src_f, db_dir / fname)

        # 1. Schema builder returns live vocabularies & policies
        tc_schema = db_editor.get_table_schema('transfer_coefficients', db_dir)
        assert tc_schema['editable'] is True
        assert len(tc_schema['process_choices']) >= 5
        mw_schema = db_editor.get_table_schema('metal_wheel', db_dir)
        assert mw_schema['read_only_default'] is True

        # 2. transfer_coefficients: reject invalid bounds & missing estimation_method for pure_estimate
        try:
            db_editor.upsert_database_row(db_dir, 'transfer_coefficients', {
                'process': 'steelmaking', 'technology': 'EAF',
                'target_layer': 'element', 'target_key': 'Fe',
                'output_role': 'recovered', 'output_stream': 'steel',
                'tc_type': 'recovery', 'value': '0.5', 'value_min': '0.9', 'value_max': '0.95',
                'source_origin': 'peer_reviewed_literature', 'source': 'Test paper 2026',
            }, scope='public', mode='add')
            raise AssertionError('Should reject Min > Mode')
        except ValueError as err:
            assert 'Min ≤ Mode ≤ Max' in str(err)

        try:
            db_editor.upsert_database_row(db_dir, 'transfer_coefficients', {
                'process': 'steelmaking', 'technology': 'EAF',
                'target_layer': 'element', 'target_key': 'Fe',
                'output_role': 'recovered', 'output_stream': 'steel',
                'tc_type': 'recovery', 'value': '0.9', 'value_min': '0.85', 'value_max': '0.95',
                'source_origin': 'pure_estimate', 'source': 'Internal estimate', 'estimation_method': '',
            }, scope='public', mode='add')
            raise AssertionError('Should require estimation_method for pure_estimate')
        except ValueError as err:
            assert 'estimation_method' in str(err).lower() or 'estimation method' in str(err).lower()

        # 3. Valid TC Add + Edit + Delete + auto-ID + Metal Wheel Ring-4 warning + Excel sync
        # First add an EAF process linked to Fe_steel so Metal Wheel check fires on Ring-4 Al!
        p_add = db_editor.upsert_database_row(db_dir, 'processes', {
            'process': 'eaf_test_smelter', 'technology': 'EAF',
            'display_name': 'EAF Test Smelter', 'carrier_system': 'Fe_steel',
            'default_keyed_at': 'element', 'default_input_layer': 'component',
            'output_roles': 'recovered; loss',
        }, scope='public', mode='add')
        assert p_add['ok'] is True
        assert p_add['row']['process_id'] == 'eaf_test_smelter__eaf'

        tc_add = db_editor.upsert_database_row(db_dir, 'transfer_coefficients', {
            'process_id': 'eaf_test_smelter__eaf',
            'process': 'eaf_test_smelter', 'technology': 'EAF',
            'input_layer': 'component', 'input_key': '*',
            'target_layer': 'element', 'target_key': 'Al',
            'output_role': 'recovered', 'output_stream': 'steel',
            'tc_type': 'recovery', 'value': '0.5', 'value_min': '0.4', 'value_max': '0.6',
            'source_origin': 'measured', 'source': 'Empa plant test 2026',
        }, scope='public', mode='add')
        assert tc_add['ok'] is True
        new_tc_id = tc_add['row']['tc_id']
        assert new_tc_id.startswith('TC_')
        assert any('Ring-4' in w for w in tc_add['warnings']), f'Expected Metal Wheel Ring-4 alert, got {tc_add["warnings"]}'
        assert (db_dir / 'recovery_database.xlsx').exists()

        # Referential integrity: cannot delete eaf_test_smelter__eaf while TC references it!
        try:
            db_editor.delete_database_row(db_dir, 'processes', {'process_id': 'eaf_test_smelter__eaf'})
            raise AssertionError('Should block deleting process referenced by TC')
        except ValueError as err:
            assert 'still reference it' in str(err)

        # Edit TC value to 0.0 (physically valid), then delete TC and process cleanly
        tc_edit = db_editor.upsert_database_row(db_dir, 'transfer_coefficients', {
            **tc_add['row'], 'value': '0.0', 'value_min': '0.0', 'value_max': '0.0',
            'source_origin': 'physical_rule',
        }, scope='public', mode='edit', original_key={'tc_id': new_tc_id})
        assert tc_edit['ok'] is True
        assert tc_edit['row']['value'] == '0.0'

        tc_del = db_editor.delete_database_row(db_dir, 'transfer_coefficients', {'tc_id': new_tc_id})
        assert tc_del['ok'] is True
        p_del = db_editor.delete_database_row(db_dir, 'processes', {'process_id': 'eaf_test_smelter__eaf'})
        assert p_del['ok'] is True

        # 4. RAWCLICMaterials protection on `materials.csv`
        mat_df = pd.read_csv(db_dir / 'materials.csv', dtype=str, keep_default_na=False)
        prot_row = mat_df[mat_df['rawclic_materials_source'].str.strip() != ''].iloc[0].to_dict()
        prot_pk = {'material_key': prot_row['material_key'], 'layer': prot_row['layer']}
        # Attempting to alter canonical_resource on protected row preserves canonical fields, updates aliases/notes
        m_edit = db_editor.upsert_database_row(db_dir, 'materials', {
            **prot_row,
            'canonical_resource': 'HACKED_RESOURCE',
            'aliases': 'CustomAlias1; CustomAlias2',
            'notes': 'Updated local note',
        }, scope='public', mode='edit', original_key=prot_pk)
        assert m_edit['row']['canonical_resource'] == prot_row['canonical_resource']
        assert m_edit['row']['aliases'] == 'CustomAlias1; CustomAlias2'
        # Deleting protected RAWCLICMaterials row is forbidden
        try:
            db_editor.delete_database_row(db_dir, 'materials', prot_pk)
            raise AssertionError('Should forbid deleting RAWCLICMaterials row')
        except PermissionError:
            pass
        # Adding & deleting a brand-new custom material succeeds
        c_add = db_editor.upsert_database_row(db_dir, 'materials', {
            'material_key': 'CustomAlloy99', 'layer': 'material', 'priority_rank': '15',
            'material_group': '02_copper_brass', 'is_metal': 'True',
            'canonical_resource': 'copper', 'display_name': 'Custom Copper Alloy 99',
        }, scope='public', mode='add')
        assert c_add['ok'] is True
        assert c_add['row']['rawclic_materials_source'] == ''
        assert db_editor.delete_database_row(db_dir, 'materials', {'material_key': 'CustomAlloy99', 'layer': 'material'})['ok'] is True

        # 5. Metal Wheel read-only lock by default; unlocked with expert_unlock=True
        try:
            db_editor.upsert_database_row(db_dir, 'metal_wheel', {
                'carrier_system': 'Test_system', 'carrier_resource': 'copper', 'element': 'Xx',
                'wheel_ring': '4_lost_slag_gas', 'default_tc_type': 'loss',
                'fate_phase': 'slag', 'tramp_risk': 'none', 'source': 'Test',
            }, scope='public', mode='add', expert_unlock=False)
            raise AssertionError('Metal Wheel should be locked without expert_unlock')
        except PermissionError:
            pass
        mw_add = db_editor.upsert_database_row(db_dir, 'metal_wheel', {
            'carrier_system': 'Test_system', 'carrier_resource': 'copper', 'element': 'Xx',
            'wheel_ring': '4_lost_slag_gas', 'default_tc_type': 'loss',
            'fate_phase': 'slag', 'tramp_risk': 'none', 'source': 'Test',
        }, scope='public', mode='add', expert_unlock=True)
        assert mw_add['ok'] is True
        assert db_editor.delete_database_row(
            db_dir, 'metal_wheel', {'carrier_system': 'Test_system', 'element': 'Xx'}, expert_unlock=True
        )['ok'] is True

        # 6. Public privacy guard on `studies.csv` + regex validation on `material_rules.csv`
        try:
            db_editor.upsert_database_row(db_dir, 'studies', {
                'study_id': 'secret_hp', 'data_folder': 'data/raw/secret_hp',
                'combine_title': 'Secret HP',
            }, scope='public', mode='add')
            raise AssertionError('Public studies.csv must refuse data/raw/ paths')
        except ValueError as err:
            assert 'private' in str(err).lower()

        try:
            db_editor.upsert_database_row(db_dir, 'material_rules', {
                'priority_rank': '10', 'material_group': '01_ferrous_steel', 'is_metal': 'True',
                'match_type': 'regex', 'pattern': '[unclosed_regex',
                'canonical_resource': 'steel', 'display_name': 'Steel',
            }, scope='public', mode='add')
            raise AssertionError('Invalid regex must be rejected')
        except ValueError as err:
            assert 'regex' in str(err).lower()

        # 7. Stale mtime raises ConflictError before mutating disk
        try:
            db_editor.upsert_database_row(db_dir, 'translations', {
                'scope': 'material', 'raw_name': 'X_CONFLICT', 'display_name': 'Conflict Test',
            }, scope='public', mode='add', expected_mtime='123_stale')
            raise AssertionError('Stale expected_mtime must raise ConflictError')
        except vh.ConflictError:
            pass


def test_phase_c_material_analysis_process_catalog_and_route_suggestions() -> None:
    """Verify metals-first inflow analysis, DB coverage scoring, process catalog, and alternative routes."""
    # 1. Process catalog enriches processes.csv with TC counts, typical outputs, and sibling alternatives
    cat = backend.get_process_catalog()
    assert cat['count'] >= 20
    by_id = {p['process_id']: p for p in cat['processes']}
    assert 'steel_recovery__metallurgical' in by_id
    assert 'steel_recovery__shredder' in by_id['steel_recovery__metallurgical']['alternatives']
    assert 'cu_recovery__shredder' in by_id['cu_recovery__metallurgical']['alternatives']
    assert 'al_recovery__shredder' in by_id['al_recovery__metallurgical']['alternatives']
    assert by_id['steel_recovery__metallurgical']['tc_count'] > 0
    assert len(by_id['steel_recovery__metallurgical']['typical_outputs']) >= 1

    # 2. Material-mix analysis on mixed metals + non-metals puts metals strictly first & detects alternatives
    analysis = wizard_intelligence.analyze_inflow_materials(
        ['PVC_plastic', 'Copper', 'Steel', 'Aluminium', 'Nd', 'UnmappedSuperAlloyXYZ'],
        layer='material',
        inflow_flow_id='F1_collected',
        components=['Frame', 'Coils', 'Housing'],
    )
    assert analysis['inflow_flow_id'] == 'F1_collected'
    assert analysis['metals_total'] >= 4
    assert analysis['metals_covered'] >= 4
    # Metals strictly precede non-metals in groups and materials list
    seen_non_metal = False
    for g in analysis['groups']:
        if not g['is_metal']:
            seen_non_metal = True
        else:
            assert not seen_non_metal, f'Metal group {g["material_group"]} appeared after non-metal group!'
    # Unmatched custom material surfaced cleanly
    assert 'UnmappedSuperAlloyXYZ' in analysis['unmatched_materials']
    # Suggested flowsheet starts at F1_collected, links carrier systems, and has competing alternatives
    sug = analysis['suggested_processes']
    assert len(sug) >= 8
    assert sug[0]['Input_FlowID'] == 'F1_collected'
    carriers_used = {r['carrier_system'] for r in sug if r.get('carrier_system')}
    assert {'Fe_steel', 'Cu_smelting', 'Al_remelting'}.issubset(carriers_used)
    assert len(analysis['alternative_routes']) >= 3

    # 3. inspect_csv_upload integrates `analysis` automatically on Tier-A CSV uploads
    insp = backend.inspect_csv_upload(backend.SAMPLE_DEMO_INPUTS_CSV, backend.SAMPLE_DEMO_COMPOSITION_CSV)
    assert insp['ok'] is True
    assert insp['analysis'] is not None
    assert insp['analysis']['metals_total'] >= 2
    assert len(insp['analysis']['suggested_processes']) >= 4


def test_http_server_routes_and_security() -> None:
    """Spin up the actual ThreadingHTTPServer on an ephemeral port and verify HTTP routes."""
    try:
        server = webapp.create_server(port=0, host='127.0.0.1')
    except PermissionError:
        return  # Sandboxed environment disallows loopback sockets
    port = server.server_address[1]
    base = f'http://127.0.0.1:{port}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Static HTML, JS, CSS, and bundled Luciole font
        for path, needle in (
            ('/', b'RAWCLIC Recovery Model'),
            ('/static/styles.css', b'Luciole'),
            ('/static/app.js', b'submitNewStudy'),
        ):
            try:
                with urlrequest.urlopen(base + path, timeout=5) as resp:
                    assert resp.status == 200
                    assert needle in resp.read()
            except urlerror.URLError as err:
                if isinstance(getattr(err, 'reason', None), PermissionError):
                    return  # Sandboxed environment disallows loopback client connect
                raise

        with urlrequest.urlopen(base + '/fonts/Luciole/Luciole-Regular.ttf', timeout=5) as resp:
            assert resp.status == 200
            assert len(resp.read()) > 10_000

        # 2. JSON APIs: state, database, TCs
        with urlrequest.urlopen(base + '/api/state', timeout=5) as resp:
            st = json.loads(resp.read().decode('utf-8'))
            assert st['valid'] is True

        with urlrequest.urlopen(base + '/api/wizard/processes', timeout=5) as resp:
            cat_http = json.loads(resp.read().decode('utf-8'))
            assert cat_http['count'] >= 20
            assert any(p['process_id'] == 'steel_recovery__metallurgical' for p in cat_http['processes'])

        with urlrequest.urlopen(base + '/api/database?table=metal_wheel&scope=public&q=Cu', timeout=5) as resp:
            mw = json.loads(resp.read().decode('utf-8'))
            assert mw['total'] >= 190
            assert mw['filtered'] >= 10
            assert mw['schema']['read_only_default'] is True

        # 5. Phase B Database mutation guards over HTTP (403 on locked metal_wheel, 409 on stale mtime)
        mw_req = urlrequest.Request(
            base + '/api/database/row',
            data=json.dumps({
                'table': 'metal_wheel', 'scope': 'public', 'mode': 'add', 'row': {},
                'expert_unlock': False,
            }).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            urlrequest.urlopen(mw_req, timeout=5)
            raise AssertionError('Locked metal_wheel edit should return HTTP 403')
        except urlerror.HTTPError as err:
            assert err.code == 403, f'Expected 403, got {err.code}'

        db_conflict_req = urlrequest.Request(
            base + '/api/database/row',
            data=json.dumps({
                'table': 'translations', 'scope': 'public', 'mode': 'add',
                'row': {'scope': 'material', 'raw_name': 'NOOP', 'display_name': 'Noop'},
                'expected_mtime': '123456_stale', 'force': False,
            }).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            urlrequest.urlopen(db_conflict_req, timeout=5)
            raise AssertionError('Stale expected_mtime on /api/database/row should return HTTP 409')
        except urlerror.HTTPError as err:
            assert err.code == 409, f'Expected 409, got {err.code}'
            payload = json.loads(err.read().decode('utf-8'))
            assert payload.get('conflict') is True

        with urlrequest.urlopen(base + '/api/tcs?case=data/reference/template&sheet=TCs', timeout=5) as resp:
            tcs = json.loads(resp.read().decode('utf-8'))
            assert tcs['exists'] is True
            assert tcs['stats']['total_rows'] == 22

        # 3. Path traversal must be rejected with 403 Forbidden
        try:
            urlrequest.urlopen(base + '/api/tcs?case=../../etc&sheet=TCs', timeout=5)
            raise AssertionError('Path traversal should have been refused with HTTP 403')
        except urlerror.HTTPError as err:
            assert err.code == 403, f'Expected 403, got {err.code}'

        # 4. Phase A Version History routes & HTTP 409 Conflict guard (read-only on template)
        with urlrequest.urlopen(base + '/api/history?kind=case&target=data/reference/template', timeout=5) as resp:
            hist = json.loads(resp.read().decode('utf-8'))
            assert hist['kind'] == 'case'
            assert isinstance(hist['snapshots'], list)

        with urlrequest.urlopen(base + '/api/history?kind=database&target=public', timeout=5) as resp:
            db_hist = json.loads(resp.read().decode('utf-8'))
            assert db_hist['kind'] == 'database'

        # Path traversal on history endpoint -> 403
        try:
            urlrequest.urlopen(base + '/api/history?kind=case&target=../../etc', timeout=5)
            raise AssertionError('History path traversal should have been refused with HTTP 403')
        except urlerror.HTTPError as err:
            assert err.code == 403, f'Expected 403, got {err.code}'

        # Stale expected_mtime on POST /api/tcs/save -> 409 Conflict BEFORE touching disk!
        req_body = json.dumps({
            'case': 'data/reference/template',
            'sheet': 'TCs',
            'rows': tcs['rows'],
            'expected_mtime': '123456789_stale',
            'force': False,
        }).encode('utf-8')
        req = urlrequest.Request(
            base + '/api/tcs/save',
            data=req_body,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            urlrequest.urlopen(req, timeout=5)
            raise AssertionError('Stale expected_mtime should have returned HTTP 409 Conflict')
        except urlerror.HTTPError as err:
            assert err.code == 409, f'Expected 409 Conflict, got {err.code}'
            payload = json.loads(err.read().decode('utf-8'))
            assert payload.get('conflict') is True
            assert payload.get('disk_mtime') == tcs['file_mtime']
    finally:
        server.shutdown()
        server.server_close()


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_') and callable(v)]
    failures = 0
    for fn in tests:
        try:
            fn()
            print(f'ok    {fn.__name__}')
        except Exception:
            failures += 1
            print(f'FAIL  {fn.__name__}')
            traceback.print_exc()
    print(f'{len(tests) - failures} of {len(tests)} passed')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
