"""
app.py
======

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

ONE-CLICK LOCAL WEB APP (No Command Line Required)
--------------------------------------------------
Launch by double-clicking:
  - macOS:   `Launch_Recovery_Model.command`
  - Windows: `Launch_Recovery_Model.bat`
  - Positron / IDE: open `app.py` and click Run

Runs strictly locally on `http://127.0.0.1:8765` (loopback only — zero cloud
uploads, unpublished data under `data/raw/` never leaves your computer).
"""
from __future__ import annotations

import os
import sys

# Run under the project interpreter whatever was typed, and put the repo
# root on the path. Must come before any third-party import.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from src.bootstrap import ensure_venv
ensure_venv()

import argparse
import threading
import webbrowser

from src.webapp import create_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='RAWCLIC Recovery Model — Local Web App')
    parser.add_argument('--port', type=int, default=8765, help='Preferred local port (default: 8765)')
    parser.add_argument('--no-browser', action='store_true', help='Do not auto-open the web browser')
    args = parser.parse_args(argv)

    server = create_server(port=args.port, host='127.0.0.1')
    host, port = server.server_address
    url = f'http://{host}:{port}/'

    print('==============================================================')
    print('  RAWCLIC Recovery Model — Local Web App (Zero Command Line)')
    print('==============================================================')
    print(f'  Open in browser : {url}')
    print('  Privacy         : 100% local (127.0.0.1 loopback only)')
    print('  Stop server     : Click "Stop App" in browser or press Ctrl+C')
    print('==============================================================', flush=True)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nStopping RAWCLIC Recovery Model Web App...')
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
