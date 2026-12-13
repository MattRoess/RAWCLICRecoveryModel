"""
src/version_history.py
======================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Automatic timestamped snapshots, structured row-level diffs, undoable restore,
and external-edit conflict detection for:
  - Case workbooks (`<case>/input_data/case.xlsx`)
  - Common & local databases (`data/database/` and `data/raw/database_local/`)

Design rules:
  * Snapshots are stored as compact `.zip` archives inside `.history/` (NEVER
    named `*.tmp`, so iCloud Drive stays happy) and excluded via `.gitignore`.
  * Restoring an older version ALWAYS snapshots the current state first so even
    an accidental restore can be undone in one click.
  * Keeps up to `MAX_SNAPSHOTS` (default 30) newest archives per target.
"""
from __future__ import annotations

from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import zipfile

import pandas as pd

HISTORY_DIRNAME = '.history'
MAX_SNAPSHOTS = 30

DB_TRACKED_FILES = (
    'studies.csv',
    'translations.csv',
    'material_rules.csv',
    'materials.csv',
    'processes.csv',
    'metal_wheel.csv',
    'transfer_coefficients.csv',
)

CASE_CSV_FILES = ('source.csv', 'processes.csv', 'TCs.csv', 'TCs_improved.csv')

TC_DIFF_KEY_COLS = (
    'Input_FlowID', 'Input_layer', 'Input_layer_key',
    'Output_FlowID', 'TC_target_layer', 'TC_target_key',
)
TC_DIFF_COMPARE_COLS = ('value', 'value_min', 'value_max', 'is_residual', 'tc_type', 'source', 'source_origin')


class ConflictError(RuntimeError):
    """Raised when a file on disk was modified externally (e.g. in Excel) since loaded."""

    def __init__(self, message: str, *, disk_mtime: str, disk_time_str: str) -> None:
        super().__init__(message)
        self.disk_mtime = disk_mtime
        self.disk_time_str = disk_time_str


def file_mtime_info(path: Path) -> tuple[str, str]:
    """Return `(mtime_ns_str, human_time_str)` for conflict detection, or `('', '')` if missing."""
    if not path.exists():
        return '', ''
    st = path.stat()
    ns = str(st.st_mtime_ns)
    human = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))
    return ns, human


def case_mtime_info(input_dir: Path) -> tuple[str, str]:
    """Return mtime token for either `case.xlsx` or CSV-backed case tables."""
    xlsx = input_dir / 'case.xlsx'
    if xlsx.exists():
        return file_mtime_info(xlsx)
    latest_ns = 0
    latest_sec = 0.0
    for name in CASE_CSV_FILES:
        p = input_dir / name
        if p.exists():
            st = p.stat()
            if st.st_mtime_ns > latest_ns:
                latest_ns = st.st_mtime_ns
                latest_sec = st.st_mtime
    if latest_ns == 0:
        return '', ''
    return str(latest_ns), time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(latest_sec))


def db_mtime_info(db_dir: Path) -> tuple[str, str]:
    """Combined mtime token across all canonical CSVs in a database directory."""
    latest_ns = 0
    latest_sec = 0.0
    for name in DB_TRACKED_FILES:
        p = db_dir / name
        if p.exists():
            st = p.stat()
            if st.st_mtime_ns > latest_ns:
                latest_ns = st.st_mtime_ns
                latest_sec = st.st_mtime
    if latest_ns == 0:
        return '', ''
    return str(latest_ns), time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(latest_sec))


def check_no_external_conflict(
    current_mtime: str,
    current_human: str,
    expected_mtime: str | None,
    *,
    label: str = 'File',
    force: bool = False,
) -> None:
    """Raise `ConflictError` if disk mtime changed externally since the client loaded it."""
    if force or not expected_mtime or not current_mtime:
        return
    if str(expected_mtime).strip() != str(current_mtime).strip():
        raise ConflictError(
            f'{label} was modified outside the Web App (last saved at {current_human}, '
            f'for example in Excel). Reload the latest version from disk to keep external '
            f'edits, or click "Overwrite with My Draft" to save your changes anyway.',
            disk_mtime=current_mtime,
            disk_time_str=current_human,
        )


def _slug(text: str) -> str:
    s = re.sub(r'[^A-Za-z0-9_-]+', '_', str(text or 'save').strip()).strip('_')
    return (s[:40] or 'save')


def _history_dir(target_dir: Path) -> Path:
    return target_dir / HISTORY_DIRNAME


def _target_files(kind: str, target_dir: Path) -> list[Path]:
    if kind == 'case':
        xlsx = target_dir / 'case.xlsx'
        if xlsx.exists():
            return [xlsx]
        return [target_dir / name for name in CASE_CSV_FILES if (target_dir / name).exists()]
    if kind == 'database':
        return [target_dir / name for name in DB_TRACKED_FILES if (target_dir / name).exists()]
    raise ValueError(f'Unknown history kind: {kind!r}')


def compute_dataframe_diff(
    before: pd.DataFrame | None,
    after: pd.DataFrame | None,
    *,
    key_cols: tuple[str, ...] | list[str] = (),
    compare_cols: tuple[str, ...] | list[str] | None = None,
    max_details: int = 25,
) -> dict:
    """Compute human-readable row additions, removals, and field-level modifications."""
    b_df = before.fillna('').astype(str) if before is not None else pd.DataFrame()
    a_df = after.fillna('').astype(str) if after is not None else pd.DataFrame()

    use_keys = [c for c in key_cols if c in b_df.columns and c in a_df.columns]
    if not use_keys:
        # Fallback to positional row comparison
        n_b, n_a = len(b_df), len(a_df)
        common_cols = [c for c in a_df.columns if c in b_df.columns]
        cmp_cols = [c for c in (compare_cols or common_cols) if c in common_cols]
        modified = 0
        details: list[str] = []
        for idx in range(min(n_b, n_a)):
            diffs = [
                f'{c}: {b_df.iloc[idx][c]} → {a_df.iloc[idx][c]}'
                for c in cmp_cols
                if str(b_df.iloc[idx][c]).strip() != str(a_df.iloc[idx][c]).strip()
            ]
            if diffs:
                modified += 1
                if len(details) < max_details:
                    details.append(f'Row {idx + 2}: ' + '; '.join(diffs[:4]))
        added = max(0, n_a - n_b)
        removed = max(0, n_b - n_a)
        return {
            'added': added, 'removed': removed, 'modified': modified,
            'summary': _format_diff_summary(added, modified, removed),
            'details': details,
        }

    def _index_rows(df: pd.DataFrame) -> dict[str, dict]:
        out: dict[str, dict] = {}
        counts: dict[str, int] = {}
        for rec in df.to_dict(orient='records'):
            base_k = ' | '.join(str(rec.get(c, '')).strip() for c in use_keys)
            n = counts.get(base_k, 0)
            counts[base_k] = n + 1
            k = base_k if n == 0 else f'{base_k} #{n + 1}'
            out[k] = {c: str(v).strip() for c, v in rec.items()}
        return out

    b_map = _index_rows(b_df)
    a_map = _index_rows(a_df)
    common_cols = [c for c in a_df.columns if c in b_df.columns and c not in use_keys]
    cmp_cols = [c for c in (compare_cols or common_cols) if c in common_cols]

    added_keys = [k for k in a_map if k not in b_map]
    removed_keys = [k for k in b_map if k not in a_map]
    modified = 0
    details = []

    for k in added_keys[:max_details]:
        details.append(f'+ Added: {k}')
    for k in removed_keys[:max(0, max_details - len(details))]:
        details.append(f'− Removed: {k}')
    for k, a_rec in a_map.items():
        if k not in b_map:
            continue
        b_rec = b_map[k]
        changes = [
            f'{c}: {b_rec.get(c, "")!r} → {a_rec.get(c, "")!r}'
            for c in cmp_cols
            if b_rec.get(c, '') != a_rec.get(c, '')
        ]
        if changes:
            modified += 1
            if len(details) < max_details:
                short_k = k.replace(' | ', ' · ')
                details.append(f'~ {short_k}: ' + '; '.join(changes[:4]))

    return {
        'added': len(added_keys),
        'removed': len(removed_keys),
        'modified': modified,
        'summary': _format_diff_summary(len(added_keys), modified, len(removed_keys)),
        'details': details,
    }


def _format_diff_summary(added: int, modified: int, removed: int) -> str:
    parts = []
    if added:
        parts.append(f'+{added} added')
    if modified:
        parts.append(f'{modified} edited')
    if removed:
        parts.append(f'-{removed} removed')
    return ', '.join(parts) if parts else 'No row changes'


def create_snapshot(
    kind: str,
    target_dir: Path,
    *,
    label: str = 'Auto backup before save',
    summary: str = '',
    max_keep: int = MAX_SNAPSHOTS,
) -> dict | None:
    """Archive tracked files in `target_dir` into `.history/<timestamp>__<slug>.zip`."""
    files = _target_files(kind, target_dir)
    if not files:
        return None

    hdir = _history_dir(target_dir)
    hdir.mkdir(parents=True, exist_ok=True)

    now = datetime.now()
    base_ts = now.strftime('%Y-%m-%d_%H-%M-%S') + f'_{now.microsecond:06d}'
    slug = _slug(label)
    seq = 0
    while True:
        snap_id = f'{base_ts}_{seq:02d}__{slug}'
        zip_path = hdir / f'{snap_id}.zip'
        if not zip_path.exists():
            break
        seq += 1

    meta = {
        'snapshot_id': snap_id,
        'kind': kind,
        'created_at': now.strftime('%Y-%m-%d %H:%M:%S'),
        'label': str(label or 'Backup'),
        'summary': str(summary or ''),
        'files': [p.name for p in files],
    }

    handle = tempfile.NamedTemporaryFile(dir=str(hdir), prefix='.snap-', suffix='.zip', delete=False)
    handle.close()
    try:
        with zipfile.ZipFile(handle.name, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('meta.json', json.dumps(meta, indent=2, ensure_ascii=False))
            for p in files:
                zf.write(p, arcname=f'files/{p.name}')
        os.replace(handle.name, zip_path)
    except Exception:
        Path(handle.name).unlink(missing_ok=True)
        raise

    # Prune oldest snapshots beyond `max_keep`
    existing = sorted(hdir.glob('*.zip'), key=lambda p: p.name, reverse=True)
    for stale in existing[max_keep:]:
        stale.unlink(missing_ok=True)

    meta['size_kb'] = round(zip_path.stat().st_size / 1024.0, 1)
    return meta


def list_snapshots(kind: str, target_dir: Path) -> list[dict]:
    """Return snapshots newest-first."""
    hdir = _history_dir(target_dir)
    if not hdir.is_dir():
        return []
    out: list[dict] = []
    for zp in sorted(hdir.glob('*.zip'), key=lambda p: p.name, reverse=True):
        try:
            with zipfile.ZipFile(zp, 'r') as zf:
                meta = json.loads(zf.read('meta.json').decode('utf-8'))
            if meta.get('kind') and meta['kind'] != kind:
                continue
            meta['size_kb'] = round(zp.stat().st_size / 1024.0, 1)
            out.append(meta)
        except Exception:
            continue
    return out


def _snapshot_path(target_dir: Path, snapshot_id: str) -> Path:
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', str(snapshot_id or '')):
        raise ValueError(f'Invalid snapshot ID: {snapshot_id!r}')
    zp = (_history_dir(target_dir) / f'{snapshot_id}.zip').resolve()
    zp.relative_to(_history_dir(target_dir).resolve())
    if not zp.is_file():
        raise FileNotFoundError(f'Snapshot not found: {snapshot_id}')
    return zp


def preview_restore_diff(kind: str, target_dir: Path, snapshot_id: str) -> dict:
    """Compare current files on disk vs. a stored snapshot before restoring."""
    zp = _snapshot_path(target_dir, snapshot_id)
    with zipfile.ZipFile(zp, 'r') as zf:
        meta = json.loads(zf.read('meta.json').decode('utf-8'))
        sections: list[dict] = []

        if kind == 'case':
            if 'files/case.xlsx' in zf.namelist():
                cur_xlsx = target_dir / 'case.xlsx'
                snap_bytes = zf.read('files/case.xlsx')
                for sheet in ('TCs', 'TCs_improved', 'processes'):
                    cur_df = _read_xlsx_sheet_safe(cur_xlsx, sheet)
                    snap_df = _read_xlsx_sheet_safe(io.BytesIO(snap_bytes), sheet)
                    if cur_df is None and snap_df is None:
                        continue
                    keys = TC_DIFF_KEY_COLS if sheet.startswith('TCs') else ('Input_FlowID', 'Output_FlowID')
                    cmp_c = TC_DIFF_COMPARE_COLS if sheet.startswith('TCs') else None
                    diff = compute_dataframe_diff(cur_df, snap_df, key_cols=keys, compare_cols=cmp_c)
                    if diff['added'] or diff['modified'] or diff['removed']:
                        sections.append({'name': sheet, **diff})
            else:
                for fname in meta.get('files', []):
                    arc = f'files/{fname}'
                    if arc not in zf.namelist() or not fname.endswith('.csv'):
                        continue
                    snap_df = pd.read_csv(io.BytesIO(zf.read(arc)), keep_default_na=False, dtype=str)
                    cur_path = target_dir / fname
                    cur_df = (
                        pd.read_csv(cur_path, keep_default_na=False, dtype=str)
                        if cur_path.exists() else pd.DataFrame(columns=snap_df.columns)
                    )
                    keys = TC_DIFF_KEY_COLS if fname.startswith('TCs') else ('Input_FlowID', 'Output_FlowID')
                    cmp_c = TC_DIFF_COMPARE_COLS if fname.startswith('TCs') else None
                    diff = compute_dataframe_diff(cur_df, snap_df, key_cols=keys, compare_cols=cmp_c)
                    if diff['added'] or diff['modified'] or diff['removed']:
                        sections.append({'name': fname, **diff})
        elif kind == 'database':
            key_map = {
                'transfer_coefficients.csv': ('tc_id',),
                'processes.csv': ('process_id',),
                'translations.csv': ('scope', 'raw_name'),
                'studies.csv': ('study_id',),
                'material_rules.csv': ('material_group', 'match_type', 'pattern'),
                'materials.csv': ('material_key', 'layer'),
                'metal_wheel.csv': ('carrier_system', 'element'),
            }
            for fname in meta.get('files', []):
                arc = f'files/{fname}'
                if arc not in zf.namelist():
                    continue
                snap_df = pd.read_csv(io.BytesIO(zf.read(arc)), keep_default_na=False, dtype=str)
                cur_path = target_dir / fname
                cur_df = (
                    pd.read_csv(cur_path, keep_default_na=False, dtype=str)
                    if cur_path.exists() else pd.DataFrame(columns=snap_df.columns)
                )
                diff = compute_dataframe_diff(cur_df, snap_df, key_cols=key_map.get(fname, ()))
                if diff['added'] or diff['modified'] or diff['removed']:
                    sections.append({'name': fname, **diff})

    return {
        'snapshot': meta,
        'has_changes': len(sections) > 0,
        'sections': sections,
    }


def _read_xlsx_sheet_safe(source, sheet: str) -> pd.DataFrame | None:
    try:
        if isinstance(source, Path) and not source.exists():
            return None
        xl = pd.ExcelFile(source)
        if sheet not in xl.sheet_names:
            return None
        return xl.parse(sheet, dtype=str).fillna('')
    except Exception:
        return None


def restore_snapshot(kind: str, target_dir: Path, snapshot_id: str) -> dict:
    """
    Restore `snapshot_id` atomically into `target_dir`.

    Always creates a fresh safety backup of the current state first so even a
    restore is 100% undoable, and regenerates `recovery_database.xlsx` for
    database restores so CSV and Excel stay synchronized.
    """
    zp = _snapshot_path(target_dir, snapshot_id)
    safety = create_snapshot(
        kind,
        target_dir,
        label=f'Before restore to {snapshot_id[:19]}',
        summary='Automatic safety snapshot taken before restore',
    )

    restored_files: list[str] = []
    with zipfile.ZipFile(zp, 'r') as zf:
        meta = json.loads(zf.read('meta.json').decode('utf-8'))
        for fname in meta.get('files', []):
            arc = f'files/{fname}'
            if arc not in zf.namelist():
                continue
            dest = target_dir / fname
            data = zf.read(arc)
            tmp_h = tempfile.NamedTemporaryFile(dir=str(target_dir), prefix='.restore-', suffix='.part', delete=False)
            try:
                tmp_h.write(data)
                tmp_h.flush()
                os.fsync(tmp_h.fileno())
                tmp_h.close()
                os.replace(tmp_h.name, dest)
                restored_files.append(fname)
            except Exception:
                tmp_h.close()
                Path(tmp_h.name).unlink(missing_ok=True)
                raise

    # For databases, keep recovery_database.xlsx 100% in sync with restored CSVs
    if kind == 'database' and (target_dir / 'transfer_coefficients.csv').exists():
        from src.recovery_db import read_full_database, write_database
        db = read_full_database(target_dir)
        write_database(
            target_dir, db.materials, db.processes, db.tcs,
            material_rules=db.material_rules if not db.material_rules.empty else None,
            metal_wheel=db.metal_wheel if not db.metal_wheel.empty else None,
            translations=db.translations if not db.translations.empty else None,
            studies=db.studies if not db.studies.empty else None,
        )

    return {
        'ok': True,
        'restored_snapshot_id': snapshot_id,
        'restored_files': restored_files,
        'safety_backup_id': safety['snapshot_id'] if safety else '',
    }
