"""
tools/build_recovery_db.py
==========================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Build or refresh the common recovery database under `data/database/` from the
active product cases and read-only `../RAWCLICMaterials/`.

    ./.venv/bin/python tools/build_recovery_db.py

Writes four synchronized files under `data/database/`:
  - `materials.csv`              Metals and alloys first; non-metals last.
  - `processes.csv`              Canonical recovery processes and technologies.
  - `transfer_coefficients.csv`  Transfer coefficients with provenance & status.
  - `recovery_database.xlsx`     Formatted Excel view (read_me + 3 tables).

Nothing in `../RAWCLICMaterials/` or in any case workbook is modified.
"""

from __future__ import annotations

import os
import sys

# Run under the project interpreter whatever was typed, and put the repo
# root on the path. Must come before any third-party import.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.bootstrap import ensure_venv
ensure_venv()

from pathlib import Path

from src.recovery_db import (
    DEFAULT_DB_DIR,
    DEFAULT_HARVEST_CASES,
    DEFAULT_RAWCLIC_MATERIALS,
    harvest_cases,
    write_database,
)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    db_dir = DEFAULT_DB_DIR
    cases: list[str] = []
    for arg in args:
        if arg.startswith('--out='):
            db_dir = Path(arg.split('=', 1)[1])
        else:
            cases.append(arg)

    selected_cases = tuple(cases) if cases else DEFAULT_HARVEST_CASES
    mat_dir = DEFAULT_RAWCLIC_MATERIALS if DEFAULT_RAWCLIC_MATERIALS.is_dir() else None

    print('Building common recovery database...')
    print(f'  Cases harvested   : {len(selected_cases)}')
    print(f'  RAWCLICMaterials  : {mat_dir if mat_dir else "(not found; skipping)"}')

    materials, processes, tcs = harvest_cases(selected_cases, rawclic_materials_dir=mat_dir)
    xlsx = write_database(db_dir, materials, processes, tcs)

    n_metals = int(materials['is_metal'].sum()) if len(materials) else 0
    n_nonmetals = len(materials) - n_metals
    status_counts = tcs['status'].value_counts().to_dict() if len(tcs) else {}

    print(f'\nWritten to {db_dir}:')
    print(f'  materials.csv              {len(materials):4d} rows  '
          f'({n_metals} metals/alloys/assemblies, {n_nonmetals} non-metals/rest)')
    print(f'  processes.csv              {len(processes):4d} rows')
    print(f'  transfer_coefficients.csv  {len(tcs):4d} rows  {status_counts}')
    print(f'  Excel view                 {xlsx.name}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
