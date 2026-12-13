#!/bin/bash
# One-click macOS launcher for the RAWCLIC Recovery Model Local Web App.
# Double-click this file in Finder (no command line needed).

cd "$(dirname "$0")" || exit 1

if [ ! -x "./.venv/bin/python" ]; then
  echo "============================================================"
  echo "  First-time setup: creating Python virtual environment..."
  echo "============================================================"
  python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
fi

exec ./.venv/bin/python app.py
