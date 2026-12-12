"""
tools/build_recovery_db.py
==========================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Build or refresh the common data-driven recovery database under `data/database/`
(or a private gitignored local overlay such as `data/raw/database_local/`) from
product cases and read-only `../RAWCLICMaterials/`.

    ./.venv/bin/python tools/build_recovery_db.py
    ./.venv/bin/python tools/build_recovery_db.py --local-out=data/raw/database_local <private_case>

Writes synchronized CSV tables and a formatted `recovery_database.xlsx`:
  - `materials.csv`              Metals and alloys first; non-metals last.
  - `processes.csv`              Canonical recovery processes and technologies.
  - `transfer_coefficients.csv`  Transfer coefficients with provenance & status.
  - `translations.csv`           Auto-generated & editable display labels.
  - `material_rules.csv`         Metals-first classification & canonical mappings.
  - `studies.csv`                Study presets (public DB only unless provided).
  - `recovery_database.xlsx`     Formatted Excel view (read_me + all tables).

Nothing in `../RAWCLICMaterials/` or in any case workbook is modified.
Public builds refuse private/unpublished paths (`data/raw/`, `data/heat_pump*`).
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
    DEFAULT_RAWCLIC_MATERIALS,
    harvest_cases,
    is_private_case_path,
    public_harvest_cases,
    write_database,
)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    db_dir = DEFAULT_DB_DIR
    is_local = False
    cases: list[str] = []
    for arg in args:
        if arg.startswith('--out='):
            db_dir = Path(arg.split('=', 1)[1])
        elif arg.startswith('--local-out='):
            db_dir = Path(arg.split('=', 1)[1])
            is_local = True
        elif not arg.startswith('--'):
            cases.append(arg)

    if cases:
        selected_cases = tuple(cases)
    elif is_local:
        print('Specify one or more case folders when building a local overlay database.',
              file=sys.stderr)
        return 1
    else:
        selected_cases = public_harvest_cases(db_dir=DEFAULT_DB_DIR)

    # Confidentiality guard: refuse to harvest private/unpublished case folders
    # into the public git-tracked database under `data/database/`.
    if not is_local and db_dir.resolve() == DEFAULT_DB_DIR.resolve():
        private = [c for c in selected_cases if is_private_case_path(c)]
        if private:
            print('REFUSED: private/unpublished case folder(s) cannot be harvested '
                  f'into the public database ({DEFAULT_DB_DIR}): {", ".join(private)}\n'
                  'Use `--local-out=data/raw/database_local` for unpublished data.',
                  file=sys.stderr)
            return 1

    mat_dir = (None if is_local
               else (DEFAULT_RAWCLIC_MATERIALS if DEFAULT_RAWCLIC_MATERIALS.is_dir() else None))

    print(f'Building {"private local overlay" if is_local else "common public"} recovery database...')
    print(f'  Output directory  : {db_dir}')
    print(f'  Cases harvested   : {len(selected_cases)}')
    print(f'  RAWCLICMaterials  : {mat_dir if mat_dir else "(skipped)"}')

    materials, processes, tcs, translations = harvest_cases(
        selected_cases,
        rawclic_materials_dir=mat_dir,
        db_dir=DEFAULT_DB_DIR,
        local_db=db_dir if is_local and db_dir.exists() else None,
        preserve_existing_dir=db_dir if db_dir.exists() else None,
        include_translations=True,
    )
    xlsx = write_database(
        db_dir, materials, processes, tcs,
        translations=translations,
    )

    n_metals = int(materials['is_metal'].sum()) if len(materials) else 0
    n_nonmetals = len(materials) - n_metals
    status_counts = tcs['status'].value_counts().to_dict() if len(tcs) else {}
    tc_type_counts = tcs['tc_type'].value_counts().to_dict() if 'tc_type' in tcs.columns and len(tcs) else {}
    n_carriers = int((processes['carrier_system'].astype(str).str.strip() != '').sum()) if 'carrier_system' in processes.columns else 0

    print(f'\nWritten to {db_dir}:')
    print(f'  materials.csv              {len(materials):4d} rows  '
          f'({n_metals} metals/alloys/assemblies, {n_nonmetals} non-metals/rest)')
    print(f'  processes.csv              {len(processes):4d} rows  '
          f'({n_carriers} linked to Metal Wheel carrier systems)')
    print(f'  transfer_coefficients.csv  {len(tcs):4d} rows  {status_counts}')
    if tc_type_counts:
        print(f'                             tc_type: {tc_type_counts}')
    print(f'  translations.csv           {len(translations):4d} rows')
    if (db_dir / 'metal_wheel.csv').exists():
        from src.recovery_db import read_metal_wheel
        mw = read_metal_wheel(db_dir=db_dir)
        print(f'  metal_wheel.csv            {len(mw):4d} rows  '
              f'({mw["carrier_system"].nunique()} carrier systems)')
    print(f'  Excel view                 {xlsx.name}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
