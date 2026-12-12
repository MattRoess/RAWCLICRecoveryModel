"""
00_parameters.py
================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

STAGE 00 -- validate your settings in `params.xlsx` and refresh dropdowns and
`documentation/PARAMETER_REFERENCE.md`.

    ./.venv/bin/python 00_parameters.py

**No coding needed:** open `params.xlsx`, edit only the light-blue `value`
cells on the `parameters` tab (start with the `run.study` dropdown, `run.years`,
and `data.draws`), save, and run `00` -> `01` -> `02` -> `03` -> `04` (-> `05`).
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


from src.params_io import PARAMS_FILE, reference, save
from src.params_schema import (
    ParameterError,
    STUDY_VARIABLE,
    STUDIES,
    _load_studies,
    current,
    data_status,
    flatten,
)

REFERENCE_FILE = os.path.join('documentation', 'PARAMETER_REFERENCE.md')


def main(argv=None) -> int:
    """
    Validate active settings (from `params.xlsx` + `src/params_schema.py`),
    print them clearly, list available table-driven studies, and refresh
    `params.xlsx` dropdowns and `documentation/PARAMETER_REFERENCE.md`.
    """
    try:
        params = current()
    except ParameterError as error:
        print(error, file=sys.stderr)
        return 1

    rows = flatten(params)
    available = _load_studies() or STUDIES

    print('Settings are valid. Active values:')
    for _, _, key, value in rows:
        print(f'  {key:<28} {value}')

    print('\nAvailable studies (from data/database/studies.csv + optional local overlay):')
    for name in sorted(available):
        marker = '  <-- active' if name == params.run.study else ''
        print(f'  {name:<24} {available[name].get("run.data_folder", "")}{marker}')

    print(f'\nData status\n  {data_status(params)}\n')

    env_study = os.environ.get(STUDY_VARIABLE, '').strip()
    if env_study:
        print(f'(Skipped overwriting {PARAMS_FILE} because {STUDY_VARIABLE}={env_study!r} '
              f'was passed as a one-off environment override.)')
    else:
        save(params, PARAMS_FILE)
        print(f'{PARAMS_FILE}: validated & refreshed ({len(rows)} parameters, dropdowns updated)')

        os.makedirs(os.path.dirname(REFERENCE_FILE), exist_ok=True)
        with open(REFERENCE_FILE, 'w') as handle:
            handle.write(reference(params))
        print(f'{REFERENCE_FILE}: regenerated')

    print('\nRun order: 00_parameters -> 01_database_and_translations -> '
          '02_check_inputs -> 03_run_model -> 04_run_monte_carlo -> '
          '05_combine_cases (optional) -> 99_check_all')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
