"""
src/webapp.py
=============

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Zero-dependency local HTTP server (`127.0.0.1` loopback only) for the
RAWCLIC Recovery Model Web App. Serves the Luciole/USWDS static frontend,
bundled Luciole fonts, generated figures, and JSON APIs backed by
`src/webapp_backend.py`.
"""
from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import socket
import threading
import traceback
from urllib.parse import parse_qs, urlparse

from src import webapp_backend as backend
from src.bootstrap import project_root
from src.version_history import ConflictError

ROOT = Path(project_root()).resolve()
STATIC_DIR = Path(__file__).resolve().parent / 'webapp_static'
FONTS_DIR = ROOT / 'fonts'


def find_free_port(preferred: int = 8765, host: str = '127.0.0.1') -> int:
    for port in range(preferred, preferred + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


class RecoveryWebServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], handler_cls):
        super().__init__(server_address, handler_cls)
        self.jobs = backend.JobManager()


class RecoveryHandler(BaseHTTPRequestHandler):
    server: RecoveryWebServer

    def log_message(self, format: str, *args) -> None:
        # Keep terminal quiet unless debugging
        return

    def _send_json(self, data: dict, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, *, cache: bool = False) -> None:
        if not path.is_file():
            self._send_json({'error': f'Not found: {path.name}'}, status=HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(path))
        if path.suffix.lower() == '.ttf':
            ctype = 'font/ttf'
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', ctype or 'application/octet-stream')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'public, max-age=3600' if cache else 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        length = int(self.headers.get('Content-Length', '0') or '0')
        if length <= 0:
            return {}
        if length > 25 * 1024 * 1024:
            raise ValueError('Upload exceeds 25 MB limit.')
        raw = self.rfile.read(length).decode('utf-8')
        return json.loads(raw) if raw.strip() else {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        def q(key: str, default: str = '') -> str:
            vals = qs.get(key)
            return vals[0] if vals else default

        try:
            if path in ('/', '/index.html'):
                self._send_file(STATIC_DIR / 'index.html')
                return
            if path.startswith('/static/'):
                rel = path[len('/static/'):]
                target = (STATIC_DIR / rel).resolve()
                target.relative_to(STATIC_DIR.resolve())
                self._send_file(target)
                return
            if path.startswith('/fonts/'):
                rel = path[len('/fonts/'):]
                target = (FONTS_DIR / rel).resolve()
                target.relative_to(FONTS_DIR.resolve())
                self._send_file(target, cache=True)
                return

            if path == '/api/state':
                self._send_json(backend.get_state())
                return
            if path == '/api/wizard/templates':
                self._send_json(backend.get_wizard_templates())
                return
            if path == '/api/wizard/processes':
                self._send_json(backend.get_process_catalog())
                return
            if path == '/api/tcs':
                self._send_json(backend.get_tcs(q('case'), q('sheet', 'TCs')))
                return
            if path == '/api/database':
                self._send_json(backend.get_database_table(
                    q('table', 'transfer_coefficients'),
                    scope=q('scope', 'public'),
                    query=q('q', ''),
                    origin=q('origin', ''),
                    limit=int(q('limit', '250') or '250'),
                ))
                return
            if path == '/api/results':
                self._send_json(backend.get_results(study_id=q('study', ''), case_folder=q('case', '')))
                return
            if path == '/api/history':
                self._send_json(backend.get_history(q('kind', ''), q('target', '')))
                return
            if path == '/api/history/preview':
                self._send_json(backend.preview_history(q('kind', ''), q('target', ''), q('id', '')))
                return
            if path == '/api/figure':
                rel = q('path', '')
                target = backend.safe_repo_path(rel)
                target.relative_to((ROOT / 'figures').resolve())
                self._send_file(target)
                return
            if path.startswith('/api/jobs/'):
                job_id = path[len('/api/jobs/'):].strip('/')
                since = int(q('since', '0') or '0')
                self._send_json(self.server.jobs.snapshot(job_id, since=since))
                return

            self._send_json({'error': f'Unknown route: {path}'}, status=HTTPStatus.NOT_FOUND)
        except ConflictError as err:
            self._send_json(
                {
                    'error': str(err),
                    'conflict': True,
                    'disk_mtime': err.disk_mtime,
                    'disk_time_str': err.disk_time_str,
                },
                status=HTTPStatus.CONFLICT,
            )
        except PermissionError as err:
            self._send_json({'error': str(err)}, status=HTTPStatus.FORBIDDEN)
        except (FileNotFoundError, KeyError) as err:
            self._send_json({'error': str(err)}, status=HTTPStatus.NOT_FOUND)
        except Exception as err:
            self._send_json({'error': str(err), 'detail': traceback.format_exc(limit=3)}, status=HTTPStatus.BAD_REQUEST)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json()

            if path == '/api/settings':
                self._send_json(backend.save_settings(body))
                return
            if path == '/api/settings/reset-public':
                self._send_json(backend.reset_public_params())
                return
            if path == '/api/wizard/inspect-upload':
                self._send_json(backend.inspect_csv_upload(
                    body.get('inputs_csv', ''), body.get('composition_csv', ''),
                ))
                return
            if path == '/api/wizard/inspect-upstream':
                self._send_json(backend.inspect_upstream_dir(
                    body.get('upstream_root', '../RAWCLICStockAndFlow'),
                    body.get('upstream_dir', ''),
                    body.get('scenario', ''),
                    flow=body.get('flow', ''),
                    inflow_flow_id=body.get('inflow_flow_id', 'F_collected'),
                    child_layer=body.get('child_layer', 'material'),
                    material_suffix=body.get('material_suffix', ''),
                ))
                return
            if path == '/api/wizard/create':
                self._send_json(backend.create_new_study(body))
                return
            if path == '/api/tcs/save':
                self._send_json(backend.save_tcs(
                    body.get('case', ''),
                    body.get('sheet', 'TCs'),
                    body.get('rows', []),
                    body.get('columns'),
                    expected_mtime=body.get('expected_mtime'),
                    force=bool(body.get('force', False)),
                ))
                return
            if path == '/api/tcs/autofill':
                self._send_json(backend.autofill_tcs(
                    body.get('case', ''),
                    metal_wheel_zeros=bool(body.get('metal_wheel_zeros', True)),
                    metal_wheel_tcs=bool(body.get('metal_wheel_tcs', True)),
                    expected_mtime=body.get('expected_mtime'),
                    force=bool(body.get('force', False)),
                ))
                return
            if path == '/api/database/translation':
                self._send_json(backend.save_translation(
                    body.get('scope_db', 'public'),
                    body.get('scope', 'material'),
                    body.get('raw_name', ''),
                    body.get('display_name', ''),
                    body.get('notes', ''),
                    expected_mtime=body.get('expected_mtime'),
                    force=bool(body.get('force', False)),
                ))
                return
            if path == '/api/database/row':
                self._send_json(backend.save_database_row(
                    body.get('table', ''),
                    body.get('row', {}),
                    scope=body.get('scope', 'public'),
                    mode=body.get('mode', 'add'),
                    original_key=body.get('original_key'),
                    expected_mtime=body.get('expected_mtime'),
                    force=bool(body.get('force', False)),
                    expert_unlock=bool(body.get('expert_unlock', False)),
                ))
                return
            if path == '/api/database/row/delete':
                self._send_json(backend.remove_database_row(
                    body.get('table', ''),
                    body.get('row_key', {}),
                    scope=body.get('scope', 'public'),
                    expected_mtime=body.get('expected_mtime'),
                    force=bool(body.get('force', False)),
                    expert_unlock=bool(body.get('expert_unlock', False)),
                ))
                return
            if path == '/api/history/restore':
                self._send_json(backend.restore_history(
                    body.get('kind', ''),
                    body.get('target', ''),
                    body.get('snapshot_id', ''),
                ))
                return
            if path == '/api/history/snapshot':
                self._send_json(backend.create_manual_checkpoint(
                    body.get('kind', ''),
                    body.get('target', ''),
                    body.get('label', ''),
                ))
                return
            if path == '/api/run':
                draws_val = body.get('draws')
                draws_int = int(draws_val) if draws_val not in (None, '', 0, '0') else None
                self._send_json(self.server.jobs.start(
                    str(body.get('stage', '02')),
                    study=str(body.get('study', '') or '').strip(),
                    draws=draws_int,
                    fill_db=bool(body.get('fill_db', False)),
                    metal_wheel_zeros=bool(body.get('metal_wheel_zeros', False)),
                    metal_wheel_tcs=bool(body.get('metal_wheel_tcs', False)),
                    code_only=bool(body.get('code_only', False)),
                ))
                return
            if path.startswith('/api/jobs/') and path.endswith('/cancel'):
                job_id = path[len('/api/jobs/'):-len('/cancel')].strip('/')
                self._send_json(self.server.jobs.cancel(job_id))
                return
            if path == '/api/open-path':
                self._send_json(backend.open_local_path(str(body.get('path', ''))))
                return
            if path == '/api/shutdown':
                self._send_json({'ok': True, 'message': 'Server shutting down...'})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            self._send_json({'error': f'Unknown endpoint: {path}'}, status=HTTPStatus.NOT_FOUND)
        except ConflictError as err:
            self._send_json(
                {
                    'error': str(err),
                    'conflict': True,
                    'disk_mtime': err.disk_mtime,
                    'disk_time_str': err.disk_time_str,
                },
                status=HTTPStatus.CONFLICT,
            )
        except PermissionError as err:
            self._send_json({'error': str(err)}, status=HTTPStatus.FORBIDDEN)
        except FileExistsError as err:
            self._send_json({'error': str(err)}, status=HTTPStatus.CONFLICT)
        except (FileNotFoundError, KeyError) as err:
            self._send_json({'error': str(err)}, status=HTTPStatus.NOT_FOUND)
        except Exception as err:
            self._send_json({'error': str(err)}, status=HTTPStatus.BAD_REQUEST)


def create_server(port: int = 8765, host: str = '127.0.0.1') -> RecoveryWebServer:
    actual_port = find_free_port(port, host) if port > 0 else 0
    return RecoveryWebServer((host, actual_port), RecoveryHandler)
