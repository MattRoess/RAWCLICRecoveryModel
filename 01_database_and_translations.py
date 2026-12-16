"""
01_database_and_translations.py
===============================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

STAGE 01 -- synchronize the common recovery database, Metal Wheel table,
translation table, and optional private local overlay before running a study.

    ./.venv/bin/python 01_database_and_translations.py
    ./.venv/bin/python 01_database_and_translations.py --fill
    ./.venv/bin/python 01_database_and_translations.py --fill --metal-wheel
    ./.venv/bin/python 01_database_and_translations.py --fill --metal-wheel-zeros

What this stage does:
  1. Refreshes `data/database/` (`material_rules.csv`, `materials.csv`,
     `processes.csv`, `metal_wheel.csv`, `transfer_coefficients.csv`,
     `translations.csv`, `studies.csv`, and `recovery_database.xlsx`) from
     public studies and read-only `../RAWCLICMaterials/`, preserving every
     manual edit in `translations.csv` and `materials.csv`.
  2. If the active study or `run.data_folder` includes private/unpublished
     case folders (e.g. under `data/raw/` or `data/heat_pump*`), builds or
     updates the gitignored local overlay `data/raw/database_local/` instead
     of writing any private entries into public `data/database/`.
  3. Checks each active case workbook (`case.xlsx`) for blank transfer
     coefficients and reports how many blanks can be filled from the database
     (pass `--fill` to write those blanks in place; add `--metal-wheel-zeros`
     to also fill unambiguous UNEP Metal Wheel Ring-4 thermodynamic zeros).
"""

from __future__ import annotations

import os
import sys

# Run under the project interpreter whatever was typed, and put the repo
# root on the path. Must come before any third-party import.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                if os.path.basename(os.path.dirname(os.path.abspath(__file__)))
                in ('tests', 'tools')
                else os.path.dirname(os.path.abspath(__file__)))
from src.bootstrap import ensure_venv
ensure_venv()

from pathlib import Path

from src.params_schema import ParameterError, current
from src.recovery_db import (
    DEFAULT_DB_DIR,
    DEFAULT_RAWCLIC_MATERIALS,
    fill_case_from_db,
    harvest_cases,
    is_private_case_path,
    public_harvest_cases,
    write_database,
)
from src.upstream import cases_to_run

LOCAL_OVERLAY_DIR = Path('data') / 'raw' / 'database_local'


def _sync_public_db() -> None:
    selected = public_harvest_cases(db_dir=DEFAULT_DB_DIR)
    mat_dir = DEFAULT_RAWCLIC_MATERIALS if DEFAULT_RAWCLIC_MATERIALS.is_dir() else None
    materials, processes, tcs, translations = harvest_cases(
        selected,
        rawclic_materials_dir=mat_dir,
        db_dir=DEFAULT_DB_DIR,
        preserve_existing_dir=DEFAULT_DB_DIR if DEFAULT_DB_DIR.exists() else None,
        include_translations=True,
    )
    write_database(DEFAULT_DB_DIR, materials, processes, tcs, translations=translations)
    if mat_dir is not None:
        from src.alloy_elements import harvest_alloy_compositions
        alloy_df = harvest_alloy_compositions(mat_dir)
        if not alloy_df.empty:
            (DEFAULT_DB_DIR / 'alloy_compositions.csv').write_text(
                alloy_df.to_csv(index=False), encoding='utf-8',
            )
    n_metals = int(materials['is_metal'].sum()) if len(materials) else 0
    print(f'Public database synced : {DEFAULT_DB_DIR}')
    print(f'  materials={len(materials)} ({n_metals} metals/alloys/assemblies), '
          f'processes={len(processes)}, TCs={len(tcs)}, '
          f'translations={len(translations)}')


def _sync_private_overlay(private_cases: list[str]) -> Path | None:
    if not private_cases:
        return LOCAL_OVERLAY_DIR if LOCAL_OVERLAY_DIR.is_dir() else None
    materials, processes, tcs, translations = harvest_cases(
        tuple(private_cases),
        rawclic_materials_dir=None,
        db_dir=DEFAULT_DB_DIR,
        local_db=LOCAL_OVERLAY_DIR if LOCAL_OVERLAY_DIR.exists() else None,
        preserve_existing_dir=LOCAL_OVERLAY_DIR if LOCAL_OVERLAY_DIR.exists() else None,
        include_translations=True,
    )
    write_database(LOCAL_OVERLAY_DIR, materials, processes, tcs, translations=translations)
    print(f'Local overlay synced   : {LOCAL_OVERLAY_DIR}  '
          f'({len(private_cases)} private case(s), gitignored)')
    print(f'  materials={len(materials)}, processes={len(processes)}, '
          f'TCs={len(tcs)}, translations={len(translations)}')
    return LOCAL_OVERLAY_DIR


def main(argv=None) -> int:
    try:
        params = current()
    except ParameterError as error:
        print(error, file=sys.stderr)
        return 1

    raw_args = list(sys.argv[1:] if argv is None else argv)
    do_fill = '--fill' in raw_args
    mw_tcs = ('--metal-wheel' in raw_args) or ('--metal-wheel-tcs' in raw_args)
    mw_zeros = ('--metal-wheel-zeros' in raw_args) or mw_tcs
    cli_cases = [arg for arg in raw_args if not arg.startswith('--')]
    if cli_cases:
        params.run.data_folder = '; '.join(cli_cases)

    _sync_public_db()

    cases = [folder for folder in cases_to_run(params) if os.path.isdir(folder)]
    private_cases = [folder for folder in cases if is_private_case_path(folder)]
    local_db = _sync_private_overlay(private_cases)

    if not cases:
        print('\nNo active case folders found to inspect.')
        return 0

    print(f'\nActive case check ({len(cases)} case(s); '
          f'mode={"FILL" if do_fill else "dry-run report"}):')
    for folder in cases:
        wb = Path(folder) / 'input_data' / 'case.xlsx'
        if not wb.is_file():
            print(f'  {folder}: CSV-only case (no case.xlsx to auto-fill)')
            continue
        report = fill_case_from_db(
            folder,
            db_dir=DEFAULT_DB_DIR,
            local_db=local_db,
            dry_run=not do_fill,
            fill_metal_wheel_zeros=mw_zeros,
            fill_metal_wheel_tcs=mw_tcs,
        )
        total_filled = 0
        for sheet, counts in report.period_counts.items():
            mw_cnt = counts.get('filled_metal_wheel', 0)
            filled = (counts.get('filled_L1', 0) + counts.get('filled_L2', 0)
                      + counts.get('filled_L3', 0) + mw_cnt)
            total_filled += filled
            mw_note = f' (incl. {mw_cnt} Metal Wheel)' if mw_cnt else ''
            print(f'  {folder} [{sheet}]: filled={filled}{mw_note}, '
                  f'kept={counts.get("kept", 0)}, '
                  f'missing={counts.get("missing", 0)}, '
                  f'ambiguous={counts.get("ambiguous", 0)}')
        if not do_fill and total_filled > 0:
            print('    (re-run with `--fill` to write matched database values into case.xlsx)')

    print('\nNext step: run 02_check_inputs.py')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
