"""
tools/fill_case_from_db.py
==========================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Populate blank transfer coefficients in a product's `case.xlsx` from the common
database (`data/database/`, plus an optional gitignored `--local-db=...` or
`local_db` declared in the case's `source` sheet), preserving manual overrides,
Excel dropdowns, and standardised sheet column order.

    ./.venv/bin/python tools/fill_case_from_db.py data/<case_folder>
    ./.venv/bin/python tools/fill_case_from_db.py --dry-run data/<case_folder>
    ./.venv/bin/python tools/fill_case_from_db.py --local-db=data/raw/database_local data/<case_folder>

With no folder argument, reads `run.data_folder` from `src/params_schema.py`.
Placeholders in the database are never auto-filled unless `--include-placeholders`
is explicitly passed.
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

from src.params_schema import current
from src.recovery_db import DEFAULT_DB_DIR, fill_case_from_db
from src.upstream import cases_to_run


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    dry_run = '--dry-run' in args
    overwrite = '--overwrite' in args
    include_placeholders = '--include-placeholders' in args
    fill_metal_wheel_tcs = ('--metal-wheel' in args) or ('--metal-wheel-tcs' in args)
    fill_metal_wheel_zeros = ('--metal-wheel-zeros' in args) or fill_metal_wheel_tcs
    db_dir = DEFAULT_DB_DIR
    local_db: Path | None = None
    variant = ''
    folders: list[str] = []

    for arg in args:
        if arg.startswith('--db='):
            db_dir = Path(arg.split('=', 1)[1])
        elif arg.startswith('--local-db='):
            local_db = Path(arg.split('=', 1)[1])
        elif arg.startswith('--variant='):
            variant = arg.split('=', 1)[1]
        elif not arg.startswith('--'):
            folders.append(arg)

    if not folders:
        folders = cases_to_run(current())

    for folder in folders:
        report = fill_case_from_db(
            folder,
            db_dir=db_dir,
            local_db=local_db,
            overwrite=overwrite,
            include_placeholders=include_placeholders,
            fill_metal_wheel_zeros=fill_metal_wheel_zeros,
            fill_metal_wheel_tcs=fill_metal_wheel_tcs,
            variant=variant,
            dry_run=dry_run,
        )
        mode = 'DRY RUN' if dry_run else 'FILLED'
        print(f'[{mode}] {report.case_folder}')
        for sheet, counts in report.period_counts.items():
            mw_cnt = counts.get('filled_metal_wheel', 0)
            filled = counts['filled_L1'] + counts['filled_L2'] + counts['filled_L3'] + mw_cnt
            mw_note = f', MW={mw_cnt}' if mw_cnt else ''
            print(f'  {sheet:<14} filled={filled} '
                  f'(L1={counts["filled_L1"]}, L2={counts["filled_L2"]}, L3={counts["filled_L3"]}{mw_note}), '
                  f'kept={counts["kept"]}, ambiguous={counts["ambiguous"]}, missing={counts["missing"]}')
        if report.ambiguous:
            print(f'  AMBIGUOUS ({len(report.ambiguous)} -- left blank for manual choice):')
            for item in report.ambiguous[:10]:
                print(f'    - {item}')
        if report.missing:
            print(f'  MISSING ({len(report.missing)} -- not yet in database):')
            for item in report.missing[:10]:
                print(f'    - {item}')
        if report.unbalanced_groups:
            print(f'  WARNING -- unbalanced groups ({len(report.unbalanced_groups)}):')
            for item in report.unbalanced_groups[:10]:
                print(f'    - {item}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
