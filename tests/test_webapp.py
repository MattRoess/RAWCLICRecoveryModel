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
import tempfile
import threading
import time
import traceback
from urllib import error as urlerror, request as urlrequest

import openpyxl

from src import webapp, webapp_backend as backend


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

        with urlrequest.urlopen(base + '/api/database?table=metal_wheel&scope=public&q=Cu', timeout=5) as resp:
            mw = json.loads(resp.read().decode('utf-8'))
            assert mw['total'] >= 190
            assert mw['filtered'] >= 10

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
