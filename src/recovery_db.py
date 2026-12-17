"""
src/recovery_db.py
==================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Data-driven common database of recovery materials, processes, transfer
coefficients (TCs), classification rules, variable-name translations, and
studies.

ZERO HARDCODING PRINCIPLE
-------------------------
No product names, material names, metal lists, flow names, or study lists are
hardcoded in Python here. All domain vocabularies live in version-controlled
tables under `data/database/` (mirrored into `recovery_database.xlsx`) and may
be extended or overridden locally via an optional gitignored overlay folder
(e.g. `data/raw/database_local/`) for unpublished datasets:

  1. `material_rules.csv`         Metals-first priority, group, metal flag,
                                  canonical resource family, and base labels.
  2. `materials.csv`              Canonical material/alloy/element registry
                                  (metals & alloys first; non-metals last),
                                  seeded read-only from `../RAWCLICMaterials/`.
  3. `processes.csv`              Canonical recovery processes & technologies.
  4. `transfer_coefficients.csv`  Canonical TC library (`current` & `improved`,
                                  min/mode/max, `is_residual`, `variant`,
                                  provenance, and explicit evidence status).
  5. `translations.csv`           Auto-generated & user-editable plain-English
                                  translations for any flow, material, component,
                                  product, process, or technology name.
  6. `studies.csv`                Study presets (case folders, scenarios, focus
                                  resources, combine titles) — no Python edits
                                  needed to add a new study.

Manual edits to `display_name`, `aliases`, `canonical_resource`, `notes`, or
`translations.csv` are preserved whenever the database is rebuilt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tempfile
import warnings

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import pandas as pd

from src import case_tables

# Canonical default location of the public common database.
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_DIR = ROOT / 'data' / 'database'
DEFAULT_RAWCLIC_MATERIALS = ROOT.parent / 'RAWCLICMaterials'

# Path prefixes that hold private/unpublished data and must NEVER be harvested
# into the public git-tracked database under `data/database/`.
_PRIVATE_PATH_MARKERS = ('data/raw', 'data/heat_pump', 'database_local')

# Standardized column order for every product's case.xlsx (`TCs` & `TCs_improved`).
STANDARD_TC_COLUMNS = [
    'Input_FlowID', 'Input_layer', 'Input_layer_key',
    'Output_FlowID', 'TC_target_layer', 'TC_target_key',
    'value', 'value_min', 'value_max',
    'process', 'technology', 'source',
]

# Allowed metallurgical transfer-coefficient types (`tc_type` column).
#   recovery  : base metal or accompanying element separately recovered into a dedicated stream
#   retention : accompanying/alloying element retained inside a recycled base-metal alloy stream
#   routing   : transfer to an intermediate treatment stage or handoff to another product model
#   loss      : material lost to slag, dross, shredder residue, off-gas, or unrecovered waste
TC_TYPES = ('recovery', 'retention', 'routing', 'loss')

MATERIAL_RULE_COLUMNS = [
    'priority_rank', 'material_group', 'is_metal', 'match_type',
    'pattern', 'canonical_resource', 'display_name', 'notes',
]

MATERIAL_COLUMNS = [
    'material_key', 'layer', 'priority_rank', 'material_group', 'is_metal',
    'canonical_resource', 'display_name', 'aliases',
    'rawclic_materials_source', 'seen_in_cases', 'notes',
]

PROCESS_COLUMNS = [
    'process_id', 'process', 'technology', 'display_name', 'carrier_system',
    'default_keyed_at', 'default_input_layer', 'output_roles',
    'seen_in_cases', 'notes',
]

TC_DB_COLUMNS = [
    'tc_id', 'process_id', 'process', 'technology',
    'input_layer', 'input_key', 'target_layer', 'target_key',
    'output_role', 'output_stream', 'tc_type', 'period', 'variant',
    'value', 'value_min', 'value_max', 'is_residual',
    'status', 'source_origin', 'source', 'estimation_method',
    'origin_case', 'origin_input_flow', 'origin_output_flow',
]

# Explicit provenance categories for every TC row (displayed with colour fills
# and a visual legend in `recovery_database.xlsx`).
SOURCE_ORIGINS: tuple[str, ...] = (
    'measured',
    'peer_reviewed_literature',
    'internet_source',
    'pure_estimate',
    'physical_rule',
    'placeholder',
)

# Colourblind-safe soft pastel Excel fills (hex without '#') and descriptions.
SOURCE_ORIGIN_STYLES: dict[str, tuple[str, str]] = {
    'measured': (
        'D9F2E6',
        'Direct plant, teardown, or laboratory measurement (highest evidence).',
    ),
    'peer_reviewed_literature': (
        'DCEBF7',
        'Published peer-reviewed paper, UNEP Metal Wheel, or technical report.',
    ),
    'internet_source': (
        'D6F0F2',
        'Online / web / industry source found on the internet (URL/source noted; verify quality).',
    ),
    'pure_estimate': (
        'FFE8CC',
        'Pure expert/engineering estimate or proxy — see `estimation_method` for how it was derived.',
    ),
    'physical_rule': (
        'ECEFF1',
        'Definitional or thermodynamic rule (e.g., `rest` -> loss = 1.0, residual = 1 - sum, Ring-4 zero).',
    ),
    'placeholder': (
        'FADBD8',
        'Unverified temporary placeholder — NEVER auto-filled by default; must be replaced.',
    ),
}

METAL_WHEEL_COLUMNS = [
    'carrier_system', 'carrier_resource', 'element', 'wheel_ring',
    'default_tc_type', 'fate_phase', 'tramp_risk', 'separable_byproduct',
    'typical_recovery_min', 'typical_recovery_mode', 'typical_recovery_max',
    'main_tc_min', 'main_tc_max', 'side_tc_min', 'side_tc_max',
    'side_stream', 'loss_sink',
    'source', 'notes',
]

TRANSLATION_COLUMNS = [
    'scope', 'raw_name', 'display_name', 'canonical_key', 'origin', 'notes',
]

STUDY_COLUMNS = [
    'study_id', 'data_folder', 'scenario', 'years', 'variants',
    'resources', 'combine_title', 'description', 'harvest_public',
]

_READ_CSV_KW = dict(dtype=str, keep_default_na=False, na_values=[])


@dataclass
class RecoveryDatabase:
    """In-memory view of the full seven-table common recovery database."""
    materials: pd.DataFrame
    processes: pd.DataFrame
    tcs: pd.DataFrame
    material_rules: pd.DataFrame
    metal_wheel: pd.DataFrame
    translations: pd.DataFrame
    studies: pd.DataFrame


def _slug(text: str) -> str:
    """Stable lowercase identifier for process/technology/stream names."""
    cleaned = re.sub(r'[^a-z0-9]+', '_', str(text or '').strip().lower())
    return cleaned.strip('_')


def _cell_text(value) -> str:
    """Normalise a spreadsheet cell to clean stripped text."""
    if value is None:
        return ''
    if isinstance(value, float) and pd.isna(value):
        return ''
    if isinstance(value, bool):
        return '1' if value else ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _to_float(value) -> float | None:
    """Parse a numeric cell, returning None for blanks."""
    text = _cell_text(value)
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return None if pd.isna(num) else num


def is_truthy_flag(value) -> bool:
    """
    Parse a spreadsheet boolean flag safely.

    Unlike Python's `bool('FALSE')` or `bool('0')` (both True), this treats
    'FALSE', '0', 'no', and blank as False, and '1', '1.0', 'true', 'yes' as True.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not pd.isna(value):
        return float(value) != 0.0
    text = _cell_text(value).lower()
    return text in ('1', '1.0', 'true', 'yes', 'y')


# Unambiguous two-letter chemical element symbols preserved with standard
# element capitalization when splitting camelCase material identifiers
# (e.g. `highCuAlloys2` -> `High Cu alloys 2`; excludes English words like `In`, `As`, `At`, `No`, `He`, `Am`, `Be`).
_CAMEL_ELEMENT_SYMBOLS: frozenset[str] = frozenset({
    'Al', 'Ag', 'Au', 'Ba', 'Bi', 'Br', 'Ca', 'Cd', 'Ce', 'Cl', 'Co', 'Cr',
    'Cu', 'Dy', 'Fe', 'Ga', 'Gd', 'Li', 'Mg', 'Mn', 'Mo', 'Na', 'Nb', 'Nd',
    'Ni', 'Pb', 'Pd', 'Pr', 'Pt', 'Rh', 'Sb', 'Si', 'Sm', 'Sn', 'Sr', 'Ta',
    'Tb', 'Te', 'Ti', 'Zn', 'Zr',
})


def humanize_name(raw_name: str, scope: str = '') -> str:
    """
    Automatic plain-English display label generated purely from identifier
    structure (no hardcoded domain vocabulary).
    """
    text = _cell_text(raw_name)
    if not text:
        return ''

    if scope == 'flow':
        stripped = re.sub(r'^F\d+[-_]\d+[_-]?', '', text, flags=re.IGNORECASE)
        if stripped == text:
            stripped = re.sub(r'^F[_-]?', '', text, flags=re.IGNORECASE)
        text = stripped if stripped else text
    elif re.fullmatch(r'[A-Z]{1,4}\d+[A-Za-z0-9]*', text):
        # Preserve standard alloy / refrigerant / chemical grade codes verbatim (e.g., R410A, S235JR).
        return text
    elif re.fullmatch(r'(?:EN\s+[A-Z]{2,4}|AA|ISO|DIN|SAE|AISI|UNS)[-\s][A-Z0-9-]+', text):
        # Preserve hyphenated standard alloy designations verbatim (e.g., EN AW-5754, EN AC-46000).
        return text

    # Split camelCase and underscore/hyphen separators while keeping acronyms intact.
    spaced = re.sub(r'[_-]+', ' ', text)
    spaced = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', ' ', spaced)
    spaced = re.sub(r'(?<=[A-Z])(?=[A-Z][a-z])', ' ', spaced)
    # Separate a trailing numeric suffix attached to a normal word (e.g. `Alloys2` -> `Alloys 2`).
    spaced = re.sub(r'(?<=[a-z]{2})(?=\d+\b)', ' ', spaced)
    tokens = [tok for tok in spaced.split() if tok]
    if not tokens:
        return raw_name

    formatted = []
    for idx, tok in enumerate(tokens):
        # Preserve short uppercase abbreviations / chemical-like codes (e.g., EAF, PCB, S235JR).
        if tok.isupper() and len(tok) <= 6:
            formatted.append(tok)
        elif tok in _CAMEL_ELEMENT_SYMBOLS and len(tokens) > 1:
            formatted.append(tok)
        elif re.search(r'\d', tok) and any(ch.isupper() for ch in tok):
            formatted.append(tok)
        elif idx == 0:
            formatted.append(tok[0].upper() + tok[1:].lower())
        else:
            formatted.append(tok.lower())
    return ' '.join(formatted)


def _resolve_local_db(local_db: str | Path | None) -> Path | None:
    if not local_db:
        return None
    path = Path(local_db)
    if not path.is_absolute():
        path = ROOT / path
    return path if path.exists() else None


def _read_table_csv_or_xlsx(db_dir: Path, csv_name: str, sheet_name: str,
                            columns: list[str]) -> pd.DataFrame:
    csv_path = db_dir / csv_name
    xlsx_path = db_dir / 'recovery_database.xlsx'
    frame = pd.DataFrame(columns=columns)
    if csv_path.exists():
        frame = pd.read_csv(csv_path, **_READ_CSV_KW)
    elif xlsx_path.exists():
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', UserWarning)
                xl = pd.ExcelFile(xlsx_path)
                if sheet_name in xl.sheet_names:
                    frame = xl.parse(sheet_name, dtype=str).fillna('')
        except Exception:
            frame = pd.DataFrame(columns=columns)
    for col in columns:
        if col not in frame.columns:
            frame[col] = ''
    return frame[columns].copy()


def read_material_rules(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> pd.DataFrame:
    """
    Read classification rules from `material_rules.csv` (and optional local
    overlay). Local rules are placed ahead of public rules so local definitions
    override public ones on match.
    """
    frames: list[pd.DataFrame] = []
    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc = _read_table_csv_or_xlsx(
            local_path, 'material_rules.csv', 'material_rules', MATERIAL_RULE_COLUMNS)
        if not loc.empty:
            frames.append(loc)

    base_path = Path(db_dir)
    base = _read_table_csv_or_xlsx(
        base_path, 'material_rules.csv', 'material_rules', MATERIAL_RULE_COLUMNS)
    if base.empty and base_path.resolve() != DEFAULT_DB_DIR.resolve():
        base = _read_table_csv_or_xlsx(
            DEFAULT_DB_DIR, 'material_rules.csv', 'material_rules', MATERIAL_RULE_COLUMNS)
    if not base.empty:
        frames.append(base)

    if not frames:
        return pd.DataFrame(columns=MATERIAL_RULE_COLUMNS)
    return pd.concat(frames, ignore_index=True)


def _rule_matches(low_key: str, match_type: str, pattern: str) -> bool:
    pat = pattern.strip().lower()
    if not pat:
        return False
    mtype = match_type.strip().lower()
    if mtype == 'exact':
        return low_key == pat
    if mtype == 'prefix':
        return low_key.startswith(pat)
    if mtype == 'word':
        return re.search(rf'(?:^|[^a-z0-9]){re.escape(pat)}(?:$|[^a-z0-9])', low_key) is not None
    if mtype == 'regex':
        return re.search(pat, low_key) is not None
    # Default: substring (`contains`)
    return pat in low_key


def classify_material_detail(
    key: str,
    layer: str = '',
    *,
    rules: pd.DataFrame | None = None,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> dict:
    """
    Data-driven material classification backed strictly by `material_rules.csv`.

    Returns a dict with keys: `priority_rank`, `material_group`, `is_metal`,
    `canonical_resource`, `display_name`.
    """
    raw = _cell_text(key)
    low = raw.lower()
    if not low:
        return {
            'priority_rank': 99,
            'material_group': '99_unspecified_rest',
            'is_metal': False,
            'canonical_resource': 'rest',
            'display_name': 'Unspecified remainder',
        }

    rule_df = rules if rules is not None else read_material_rules(db_dir=db_dir, local_db=local_db)
    if not rule_df.empty:
        for rec in rule_df.itertuples(index=False):
            if _rule_matches(low, str(rec.match_type), str(rec.pattern)):
                rank = int(_to_float(rec.priority_rank) or 90)
                is_metal = is_truthy_flag(rec.is_metal)
                canon = _cell_text(rec.canonical_resource) or _slug(raw)
                # Use rule display_name directly for exact matches; keep specific
                # grade/name humanization for substring/alloy-grade rules.
                disp = (_cell_text(rec.display_name)
                        if str(rec.match_type).strip().lower() == 'exact' and _cell_text(rec.display_name)
                        else humanize_name(raw, scope=layer or 'material'))
                return {
                    'priority_rank': rank,
                    'material_group': _cell_text(rec.material_group) or '90_non_metals_other',
                    'is_metal': is_metal,
                    'canonical_resource': canon,
                    'display_name': disp,
                }

    if str(layer or '').strip().lower() in ('product', 'component'):
        return {
            'priority_rank': 50,
            'material_group': '50_assemblies_components',
            'is_metal': True,
            'canonical_resource': _slug(raw),
            'display_name': humanize_name(raw, scope=layer.lower()),
        }
    return {
        'priority_rank': 90,
        'material_group': '90_non_metals_other',
        'is_metal': False,
        'canonical_resource': _slug(raw),
        'display_name': humanize_name(raw, scope=layer or 'material'),
    }


def classify_material(
    key: str,
    layer: str = '',
    *,
    rules: pd.DataFrame | None = None,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> tuple[int, str, bool]:
    """
    Classify a resource key so metals and alloys always come first and
    non-metals of no recovery interest always come last.

    Returns `(priority_rank, material_group, is_metal)`.
    """
    info = classify_material_detail(key, layer, rules=rules, db_dir=db_dir, local_db=local_db)
    return int(info['priority_rank']), str(info['material_group']), bool(info['is_metal'])


def classify_status(source: str, value: float | None,
                    value_min: float | None, value_max: float | None,
                    target_key: str = '') -> str:
    """
    Classify a TC row's evidence status transparently.

    Never promotes a placeholder or unattributed row to `measured`/`literature`.
    """
    if value is None:
        return 'blank'
    src = str(source or '').strip()
    low = src.lower()
    if 'placeholder' in low or 'todo' in low or 'tbd' in low:
        return 'placeholder'
    if str(target_key).strip().lower() == 'rest' and value in (0.0, 1.0):
        return 'rule_fixed'
    if value in (0.0, 1.0) and value_min == value and value_max == value and (
        not src or 'structural' in low or 'definitional' in low or 'zero' in low
        or 'not taken' in low or 'decision' in low or 'by construction' in low
    ):
        return 'rule_fixed'
    if not src:
        return 'placeholder'
    if any(word in low for word in ('assumed', 'estimate', 'guess', 'borrow', 'proxy', 'expert')):
        return 'estimated'
    if any(word in low for word in ('measured', 'teardown', 'assay', 'plant data')):
        return 'measured'
    return 'literature'


def classify_provenance(
    source: str,
    status: str,
    value: float | None,
    value_min: float | None,
    value_max: float | None,
    *,
    is_residual: str = '',
    target_key: str = '',
    explicit_origin: str = '',
    explicit_method: str = '',
) -> tuple[str, str]:
    """
    Determine `(source_origin, estimation_method)` transparently so every TC
    row states whether it comes from a measurement, peer-reviewed literature,
    an internet/web source, a physical/structural rule, a pure estimate (with
    explicit derivation), or an unverified placeholder.
    """
    src = _cell_text(source)
    low = src.lower()

    # 1. Determine `source_origin`
    origin = _cell_text(explicit_origin).lower()
    if origin not in SOURCE_ORIGINS:
        if status == 'placeholder' or status == 'blank':
            origin = 'placeholder'
        elif status == 'rule_fixed' or is_truthy_flag(is_residual):
            origin = 'physical_rule'
        elif status == 'measured':
            origin = 'measured'
        elif status == 'estimated':
            origin = 'pure_estimate'
        elif any(tok in low for tok in (
            'http://', 'https://', 'www.', '.org', '.gov', '.eu', '.com',
            'website', 'online', 'internet', 'web ', 'wikipedia', 'factsheet',
            'datasheet', 'industry association',
        )):
            origin = 'internet_source'
        elif any(tok in low for tok in (
            'assumed', 'estimate', 'guess', 'borrow', 'proxy', 'expert',
            'simplified', 'judgment', 'judgement', 'personal comm', 'approx',
        )):
            origin = 'pure_estimate'
        else:
            origin = 'peer_reviewed_literature'

    # 2. Determine `estimation_method` (preserve explicit explanation if supplied)
    method = _cell_text(explicit_method)
    if method:
        return origin, method

    bounds_txt = ''
    if value is not None and value_min is not None and value_max is not None:
        if abs(value_max - value_min) > 1e-12:
            half_lo = value - value_min
            half_hi = value_max - value
            if abs(half_lo - half_hi) < 1e-6:
                bounds_txt = f'Triangular [{value_min:g}, {value:g}, {value_max:g}] (symmetric ±{half_hi:g}).'
            else:
                bounds_txt = f'Triangular [{value_min:g}, {value:g}, {value_max:g}] (asymmetric -{half_lo:g}/+{half_hi:g}).'
        else:
            bounds_txt = f'Fixed value {value:g}.'

    if origin == 'measured':
        method = f'Direct primary measurement (not estimated). {bounds_txt}'.strip()
    elif origin == 'peer_reviewed_literature':
        method = f'Direct value from cited peer-reviewed/technical literature (not a pure estimate). {bounds_txt}'.strip()
    elif origin == 'internet_source':
        method = f'Extracted from internet/online source in `source` (verify authority before publication). {bounds_txt}'.strip()
    elif origin == 'physical_rule':
        if is_truthy_flag(is_residual):
            method = 'Derived exactly on every Monte Carlo draw as 1 minus the sum of all other outputs in the group.'
        elif _cell_text(target_key).lower() == 'rest':
            method = 'Boundary rule: unspecified material (`rest`) is routed 100% to loss (conservative lower bound).'
        elif 'metal wheel' in low or 'ring 4' in low:
            method = 'Thermodynamic boundary rule from UNEP (2013) Metal Wheel Ring 4 (irreversible slag/gas loss).'
        else:
            method = f'Structural/definitional routing rule ({bounds_txt or "fixed 0 or 1"}).'
    elif origin == 'pure_estimate':
        basis = f' Source note: {src}.' if src else ' No derivation note supplied yet — document how this estimate was chosen.'
        method = f'Pure estimate / engineering proxy. {bounds_txt}{basis}'.strip()
    else:
        method = 'UNVERIFIED PLACEHOLDER — temporary stand-in; never auto-filled by default. Replace with measured, literature, internet, or documented estimate.'

    return origin, method


def canonical_process_id(process: str, technology: str = '') -> str:
    """Canonical key pairing a process name and technology."""
    p = _slug(process)
    t = _slug(technology)
    if p and t:
        return f'{p}__{t}'
    return p or t or 'unspecified_process'


def canonical_stream_name(output_flow: str, output_role: str = '') -> str:
    """
    Strip case-specific flow numbering prefixes (`F3-0_copper` -> `copper`,
    `F_cu_recovered` -> `cu_recovered`) so output destinations match across
    products with different flow numbering.
    """
    raw = str(output_flow or '').strip()
    stripped = re.sub(r'^F\d+[-_]\d+[_-]?', '', raw, flags=re.IGNORECASE)
    if stripped == raw:
        stripped = re.sub(r'^F[_-]?', '', raw, flags=re.IGNORECASE)
    name = _slug(stripped)
    return name or _slug(output_role) or _slug(raw)


def read_metal_wheel(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> pd.DataFrame:
    """
    Read the UNEP (2013) / Reuter Metal Wheel partitioning table from
    `metal_wheel.csv` (with optional gitignored `local_db` overlay merged on top).
    """
    base_path = Path(db_dir)
    base = _read_table_csv_or_xlsx(
        base_path, 'metal_wheel.csv', 'metal_wheel', METAL_WHEEL_COLUMNS)
    if base.empty and base_path.resolve() != DEFAULT_DB_DIR.resolve():
        base = _read_table_csv_or_xlsx(
            DEFAULT_DB_DIR, 'metal_wheel.csv', 'metal_wheel', METAL_WHEEL_COLUMNS)

    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc = _read_table_csv_or_xlsx(
            local_path, 'metal_wheel.csv', 'metal_wheel', METAL_WHEEL_COLUMNS)
        if not loc.empty:
            # Backfill blank numeric/metadata fields in older 10/13-column local
            # overlays from the matching public base row instead of blanking them.
            backfill_cols = (
                'typical_recovery_min', 'typical_recovery_mode', 'typical_recovery_max',
                'main_tc_min', 'main_tc_max', 'side_tc_min', 'side_tc_max',
                'side_stream', 'loss_sink',
            )
            if not base.empty:
                base_vals = {
                    (_cell_text(r.carrier_system).lower(), _cell_text(r.element).lower()): tuple(
                        _cell_text(getattr(r, c, '')) for c in backfill_cols
                    )
                    for r in base.itertuples(index=False)
                }
                loc = loc.copy()
                for idx, r in loc.iterrows():
                    hit = base_vals.get((
                        _cell_text(r['carrier_system']).lower(),
                        _cell_text(r['element']).lower(),
                    ))
                    if hit:
                        for col_c, val_c in zip(backfill_cols, hit):
                            if not _cell_text(r[col_c]) and val_c:
                                loc.at[idx, col_c] = val_c
            return _merge_overlay(base, loc, ['carrier_system', 'element'])
    return base.reset_index(drop=True)


def _split_tokens(text: str) -> list[str]:
    """Split an identifier/phrase into lowercase alphanumeric tokens."""
    return [tok for tok in re.split(r'[^a-z0-9]+', str(text or '').lower()) if tok]


def _carrier_resource_map(metal_wheel: pd.DataFrame) -> dict[str, str]:
    """Map each `carrier_resource` in `metal_wheel.csv` to its `carrier_system`."""
    mapping: dict[str, str] = {}
    if metal_wheel is None or metal_wheel.empty:
        return mapping
    for rec in metal_wheel.itertuples(index=False):
        cres = _cell_text(rec.carrier_resource).lower()
        csys = _cell_text(rec.carrier_system)
        if cres and csys and cres not in mapping:
            mapping[cres] = csys
    return mapping


def _stream_metal_resource(
    output_stream: str,
    rules: pd.DataFrame,
) -> tuple[str, bool]:
    """
    Identify the canonical metal resource named by an output stream (e.g.
    `steel` -> `('steel', True)`, `cu_stream` -> `('copper', True)`,
    `al_stream` -> `('aluminium', True)`, `recovered_own` -> `('', False)`).
    """
    stream = _cell_text(output_stream)
    if not stream:
        return '', False
    whole = classify_material_detail(stream, 'material', rules=rules)
    if whole['is_metal']:
        return str(whole['canonical_resource']), True
    for tok in _split_tokens(stream):
        info = classify_material_detail(tok, 'element', rules=rules)
        if info['is_metal']:
            return str(info['canonical_resource']), True
    return '', False


def infer_carrier_system(
    process: str,
    technology: str = '',
    *,
    keyed_at: str = '',
    explicit_carrier: str = '',
    rules: pd.DataFrame | None = None,
    metal_wheel: pd.DataFrame | None = None,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> str:
    """
    Infer a metallurgical Metal Wheel `carrier_system` purely from
    `metal_wheel.csv` + `material_rules.csv` (zero hardcoded process names).

    Only metallurgical steps operating at `material` or `element` level map to
    a carrier system; purely `component`-level disassembly/dismantling steps
    return `''`.
    """
    explicit = _cell_text(explicit_carrier)
    if explicit:
        return explicit

    layers = {tok for tok in _split_tokens(keyed_at)}
    if layers and not (layers & {'material', 'element'}):
        return ''

    wheel = metal_wheel if metal_wheel is not None else read_metal_wheel(db_dir=db_dir, local_db=local_db)
    cmap = _carrier_resource_map(wheel)
    if not cmap:
        return ''

    rule_df = rules if rules is not None else read_material_rules(db_dir=db_dir, local_db=local_db)
    for candidate_text in (_cell_text(process), _cell_text(technology)):
        if not candidate_text:
            continue
        whole = classify_material_detail(candidate_text, 'material', rules=rule_df)
        if whole['is_metal'] and str(whole['canonical_resource']).lower() in cmap:
            return cmap[str(whole['canonical_resource']).lower()]
        for tok in _split_tokens(candidate_text):
            info = classify_material_detail(tok, 'element', rules=rule_df)
            if info['is_metal'] and str(info['canonical_resource']).lower() in cmap:
                return cmap[str(info['canonical_resource']).lower()]
    return ''


def lookup_metal_wheel(
    carrier_system: str,
    target_key: str,
    target_layer: str = '',
    *,
    metal_wheel: pd.DataFrame | None = None,
    rules: pd.DataFrame | None = None,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> dict | None:
    """
    Look up `(carrier_system, target_key)` in `metal_wheel.csv`.

    Matches exact element symbols first (`Cr`, `Zn`, `Fe`), then falls back to
    the target's `canonical_resource` via `material_rules.csv` so alloy grades
    (e.g. `S235JR` -> `steel` -> `Fe`, `CW024A` -> `copper` -> `Cu`) resolve
    automatically without hardcoding.
    """
    csys = _cell_text(carrier_system)
    key = _cell_text(target_key)
    if not csys or not key or key.lower() == 'rest':
        return None

    wheel = metal_wheel if metal_wheel is not None else read_metal_wheel(db_dir=db_dir, local_db=local_db)
    if wheel.empty:
        return None
    sub = wheel[wheel['carrier_system'].str.lower() == csys.lower()]
    if sub.empty:
        return None

    exact = sub[sub['element'].str.lower() == key.lower()]
    if not exact.empty:
        return exact.iloc[0].to_dict()

    rule_df = rules if rules is not None else read_material_rules(db_dir=db_dir, local_db=local_db)
    tgt_info = classify_material_detail(key, target_layer, rules=rule_df)
    tgt_canon = str(tgt_info['canonical_resource']).lower()
    if not tgt_info['is_metal'] or not tgt_canon:
        return None

    for _, row in sub.iterrows():
        elem_info = classify_material_detail(str(row['element']), 'element', rules=rule_df)
        if str(elem_info['canonical_resource']).lower() == tgt_canon:
            return row.to_dict()
    return None


METAL_WHEEL_RING_LABELS: dict[str, str] = {
    '1_carrier': 'Ring 1 (Carrier metal)',
    '2_dissolve_alloy': 'Ring 2 (Alloy retention)',
    '2_dissolve_refinable': 'Ring 2 (Refinable)',
    '3_byproduct_dust_slag': 'Ring 3 (Byproduct)',
    '4_lost_slag_gas': 'Ring 4 (Lost to slag/gas)',
}


def metal_wheel_typical_range(mw_entry: dict | None) -> tuple[float, float, float] | None:
    """
    Parse `(typical_recovery_min, typical_recovery_mode, typical_recovery_max)`
    from one `metal_wheel.csv` entry. Returns `(0.0, 0.0, 0.0)` for Ring 4
    even if cells are blank, or `None` when no valid range is present.
    """
    if mw_entry is None:
        return None
    ring = _cell_text(mw_entry.get('wheel_ring', ''))
    lo = _to_float(mw_entry.get('typical_recovery_min', ''))
    md = _to_float(mw_entry.get('typical_recovery_mode', ''))
    hi = _to_float(mw_entry.get('typical_recovery_max', ''))
    if md is None:
        if ring == '4_lost_slag_gas':
            return (0.0, 0.0, 0.0)
        return None
    lo = md if lo is None else lo
    hi = md if hi is None else hi
    lo = max(0.0, min(1.0, float(lo)))
    md = max(0.0, min(1.0, float(md)))
    hi = max(0.0, min(1.0, float(hi)))
    if lo > md + 1e-9 or md > hi + 1e-9:
        return None
    return (lo, md, hi)


def metal_wheel_split_ranges(
    mw_entry: dict | None,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """
    Return `((main_min, main_mode, main_max), (side_min, side_mode, side_max))`
    for one `metal_wheel.csv` entry:
      - `main_*`: fraction staying in the main alloy / carrier metal stream
      - `side_*`: fraction separated and recovered in a dedicated by-product stream
      - `loss = 1 - main - side`

    Falls back smoothly to `typical_recovery_*` and `wheel_ring` when explicit
    `main_tc_*` / `side_tc_*` cells are blank.
    """
    zero = (0.0, 0.0, 0.0)
    if mw_entry is None:
        return zero, zero

    ring = _cell_text(mw_entry.get('wheel_ring', ''))
    typ = metal_wheel_typical_range(mw_entry) or zero

    m_lo = _to_float(mw_entry.get('main_tc_min', ''))
    m_hi = _to_float(mw_entry.get('main_tc_max', ''))
    s_lo = _to_float(mw_entry.get('side_tc_min', ''))
    s_hi = _to_float(mw_entry.get('side_tc_max', ''))

    if m_lo is not None or m_hi is not None:
        lo = max(0.0, min(1.0, float(m_lo if m_lo is not None else m_hi)))
        hi = max(lo, min(1.0, float(m_hi if m_hi is not None else lo)))
        # Use typical_recovery_mode if this is primarily a main-stream row and mode lies in [lo, hi]
        md = typ[1] if (ring in ('1_carrier', '2_dissolve_alloy') and lo - 1e-9 <= typ[1] <= hi + 1e-9) else 0.5 * (lo + hi)
        main_rng = (lo, max(lo, min(hi, md)), hi)
    elif ring in ('1_carrier', '2_dissolve_alloy'):
        main_rng = typ
    else:
        main_rng = zero

    if s_lo is not None or s_hi is not None:
        lo = max(0.0, min(1.0, float(s_lo if s_lo is not None else s_hi)))
        hi = max(lo, min(1.0, float(s_hi if s_hi is not None else lo)))
        md = typ[1] if (ring in ('2_dissolve_refinable', '3_byproduct_dust_slag') and lo - 1e-9 <= typ[1] <= hi + 1e-9) else 0.5 * (lo + hi)
        side_rng = (lo, max(lo, min(hi, md)), hi)
    elif ring in ('2_dissolve_refinable', '3_byproduct_dust_slag'):
        side_rng = typ
    else:
        side_rng = zero

    return main_rng, side_rng


def metal_wheel_group_partition(
    carrier_system: str,
    target_key: str,
    target_layer: str,
    outputs: list[dict],
    *,
    process: str = '',
    technology: str = '',
    keyed_at: str = '',
    include_rings_1_to_3: bool = True,
    use_residual_label: bool = True,
    metal_wheel: pd.DataFrame | None = None,
    rules: pd.DataFrame | None = None,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> dict[str, dict] | None:
    """
    Compute an exact sum-to-1 Metal Wheel transfer-coefficient partition across
    every output flow of one metallurgical carrier-process group.

    Each item in `outputs` must provide `output_flow`, `role`, and `output_stream`.
    Returns `{output_flow: {value, value_min, value_max, tc_type, is_residual,
    source_origin, estimation_method, source}}` or `None` if the group cannot be
    partitioned unambiguously (e.g. non-carrier element, non-recovered/loss
    routes, or != 1 loss outlet).
    """
    from src.sampling import AUTO_BOUND_LABEL

    csys = _cell_text(carrier_system)
    if not csys or not outputs:
        return None
    roles = [_cell_text(o.get('role', '')).lower() for o in outputs]
    if any(r not in ('recovered', 'loss') for r in roles):
        return None
    rec_outs = [o for o, r in zip(outputs, roles) if r == 'recovered']
    loss_outs = [o for o, r in zip(outputs, roles) if r == 'loss']
    if len(loss_outs) != 1 or not rec_outs:
        return None

    wheel = metal_wheel if metal_wheel is not None else read_metal_wheel(db_dir=db_dir, local_db=local_db)
    rule_df = rules if rules is not None else read_material_rules(db_dir=db_dir, local_db=local_db)
    mw = lookup_metal_wheel(csys, target_key, target_layer, metal_wheel=wheel, rules=rule_df)
    if mw is None:
        return None

    ring = _cell_text(mw.get('wheel_ring', ''))
    if not include_rings_1_to_3 and ring != '4_lost_slag_gas':
        return None
    rng = metal_wheel_typical_range(mw)
    if rng is None:
        return None

    r_min, r_mode, r_max = rng
    ring_label = METAL_WHEEL_RING_LABELS.get(ring, ring)
    phase = _cell_text(mw.get('fate_phase', '')) or 'slag_oxidised'
    mw_src = _cell_text(mw.get('source', '')) or 'UNEP (2013) Metal Wheel'
    carrier_res = _cell_text(mw.get('carrier_resource', '')).lower()
    mw_elem = _cell_text(mw.get('element', '')).lower()
    tgt_info = classify_material_detail(target_key, target_layer, rules=rule_df)
    tgt_canon = str(tgt_info['canonical_resource']).lower()

    # Select which recovered output stream (if any) receives the target metal/byproduct.
    target_rec: dict | None = None
    if ring != '4_lost_slag_gas' and r_max > 1e-12:
        # 1. Dedicated target stream explicitly naming this element or canonical resource
        #    (for Rings 2-3, prefer a non-carrier stream first, e.g. F4-0_Zn over F4-0_steel).
        dedicated_non_carrier: list[dict] = []
        dedicated_any: list[dict] = []
        for out in rec_outs:
            stream = _cell_text(out.get('output_stream', ''))
            tokens = set(_split_tokens(stream))
            s_canon, _ = _stream_metal_resource(stream, rule_df)
            s_canon_l = s_canon.lower()
            matches_target = (
                (mw_elem and mw_elem in tokens)
                or (_cell_text(target_key).lower() in tokens)
                or (s_canon_l and tgt_canon and s_canon_l == tgt_canon)
            )
            if matches_target:
                dedicated_any.append(out)
                if s_canon_l != carrier_res:
                    dedicated_non_carrier.append(out)
        if ring != '1_carrier' and dedicated_non_carrier:
            target_rec = dedicated_non_carrier[0]
        elif dedicated_any:
            target_rec = dedicated_any[0]
        elif ring in ('1_carrier', '2_dissolve_alloy', '2_dissolve_refinable'):
            # 2. Carrier base-metal stream (Ring 1 carrier or Ring 2 alloy/matte dissolution)
            for out in rec_outs:
                s_canon, _ = _stream_metal_resource(_cell_text(out.get('output_stream', '')), rule_df)
                if carrier_res and s_canon.lower() == carrier_res:
                    target_rec = out
                    break
            if target_rec is None and len(rec_outs) == 1:
                target_rec = rec_outs[0]
        # Ring 3 with no dedicated byproduct stream -> target_rec remains None (reports to dust/loss).

    result: dict[str, dict] = {}
    loss_flow = _cell_text(loss_outs[0]['output_flow'])

    if target_rec is None or r_max <= 1e-12:
        note = f'[Metal Wheel: {csys}] {mw_src}: {ring_label} ({phase})'
        for out in rec_outs:
            oflow = _cell_text(out['output_flow'])
            tt = infer_tc_type(
                'recovered', target_key, target_layer, _cell_text(out.get('output_stream', '')),
                process=process, technology=technology, carrier_system=csys,
                keyed_at=keyed_at or target_layer, metal_wheel=wheel, rules=rule_df,
            )
            result[oflow] = {
                'value': 0.0, 'value_min': 0.0, 'value_max': 0.0,
                'tc_type': tt, 'is_residual': '',
                'source_origin': 'physical_rule',
                'estimation_method': 'metal_wheel_default',
                'source': note,
            }
        result[loss_flow] = {
            'value': 1.0, 'value_min': 1.0, 'value_max': 1.0,
            'tc_type': 'loss', 'is_residual': '',
            'source_origin': 'physical_rule',
            'estimation_method': 'metal_wheel_default',
            'source': note,
        }
        return result

    target_flow = _cell_text(target_rec['output_flow'])
    for out in rec_outs:
        oflow = _cell_text(out['output_flow'])
        tt = infer_tc_type(
            'recovered', target_key, target_layer, _cell_text(out.get('output_stream', '')),
            process=process, technology=technology, carrier_system=csys,
            keyed_at=keyed_at or target_layer, metal_wheel=wheel, rules=rule_df,
        )
        if oflow == target_flow:
            result[oflow] = {
                'value': round(r_mode, 6),
                'value_min': round(r_min, 6),
                'value_max': round(r_max, 6),
                'tc_type': tt,
                'is_residual': '',
                'source_origin': 'peer_reviewed_literature',
                'estimation_method': 'metal_wheel_default',
                'source': f'[Metal Wheel: {csys}] {mw_src}: {ring_label} ({phase})',
            }
        else:
            result[oflow] = {
                'value': 0.0, 'value_min': 0.0, 'value_max': 0.0,
                'tc_type': tt, 'is_residual': '',
                'source_origin': 'physical_rule',
                'estimation_method': 'metal_wheel_default',
                'source': f'[Metal Wheel: {csys}] zero to non-target stream ({ring_label})',
            }

    loss_mode = round(1.0 - r_mode, 6)
    has_spread = (r_max - r_min) > 1e-9
    if has_spread and use_residual_label:
        loss_min: float | str = AUTO_BOUND_LABEL
        loss_max: float | str = AUTO_BOUND_LABEL
        loss_res = '1'
    else:
        loss_min = round(1.0 - r_max, 6)
        loss_max = round(1.0 - r_min, 6)
        loss_res = ''
    result[loss_flow] = {
        'value': loss_mode,
        'value_min': loss_min,
        'value_max': loss_max,
        'tc_type': 'loss',
        'is_residual': loss_res,
        'source_origin': 'physical_rule',
        'estimation_method': 'metal_wheel_default',
        'source': f'[Metal Wheel: {csys}] slag/dross complement ({phase})',
    }
    return result


def infer_tc_type(
    output_role: str,
    target_key: str,
    target_layer: str = '',
    output_stream: str = '',
    *,
    explicit_tc_type: str = '',
    process: str = '',
    technology: str = '',
    carrier_system: str = '',
    keyed_at: str = '',
    metal_wheel: pd.DataFrame | None = None,
    rules: pd.DataFrame | None = None,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> str:
    """
    Determine a TC row's metallurgical type (`recovery`, `retention`,
    `routing`, or `loss`) purely from explicit tags, `processes` roles,
    `material_rules.csv`, and `metal_wheel.csv`.

    - `recovery`  : base metal or accompanying element separately recovered into
                    a dedicated stream (e.g., `Fe` -> `F4-0_steel`, `Zn` -> `F4-0_Zn`).
    - `retention` : accompanying/alloying element retained inside a recycled
                    base-metal alloy stream (e.g., `Cr` -> `F4-0_steel`,
                    `Si` -> `F6-0_Al_stream`).
    - `routing`   : transfer to an intermediate process or handoff flow.
    - `loss`      : transfer to slag, dross, shredder residue, or waste.
    """
    explicit = _cell_text(explicit_tc_type).lower()
    if explicit in TC_TYPES:
        return explicit

    role = _cell_text(output_role).lower()
    if role == 'loss':
        return 'loss'
    if role in ('intermediate', 'handoff'):
        return 'routing'

    rule_df = rules if rules is not None else read_material_rules(db_dir=db_dir, local_db=local_db)
    wheel = metal_wheel if metal_wheel is not None else read_metal_wheel(db_dir=db_dir, local_db=local_db)
    cmap = _carrier_resource_map(wheel)

    tgt_key = _cell_text(target_key)
    if tgt_key.lower() == 'rest':
        return 'loss' if role == 'loss' else 'recovery'

    tgt_info = classify_material_detail(tgt_key, target_layer, rules=rule_df)
    tgt_canon = str(tgt_info['canonical_resource']).lower()
    stream_canon, stream_is_metal = _stream_metal_resource(output_stream, rule_df)
    stream_tokens = set(_split_tokens(output_stream))

    # Dedicated stream explicitly naming the target element/resource -> separate recovery.
    if (tgt_key.lower() in stream_tokens) or (stream_canon and stream_canon == tgt_canon):
        return 'recovery'

    csys = infer_carrier_system(
        process, technology, keyed_at=keyed_at or target_layer,
        explicit_carrier=carrier_system, rules=rule_df, metal_wheel=wheel,
    )
    if csys:
        mw_entry = lookup_metal_wheel(csys, tgt_key, target_layer, metal_wheel=wheel, rules=rule_df)
        carrier_rows = wheel[wheel['carrier_system'].str.lower() == csys.lower()]
        carrier_res = (_cell_text(carrier_rows.iloc[0]['carrier_resource']).lower()
                       if not carrier_rows.empty else '')
        # Accompanying metal entering the carrier's own recycled base-metal stream -> retention.
        if stream_canon and carrier_res and stream_canon == carrier_res and tgt_canon != carrier_res:
            return 'retention'
        if mw_entry is not None and _cell_text(mw_entry.get('default_tc_type', '')).lower() == 'retention':
            return 'retention'

    # Even when no carrier_system is declared on the process, an accompanying metal
    # entering a distinct base-metal carrier stream (e.g. Cr -> F4-0_steel) is retention.
    if stream_is_metal and stream_canon in cmap and stream_canon != tgt_canon:
        return 'retention'

    return 'recovery'


def check_metal_wheel_tcs(
    tcs: pd.DataFrame,
    processes: pd.DataFrame | None = None,
    *,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> list[dict]:
    """
    Audit a case's TC table against the UNEP (2013) / Reuter Metal Wheel.

    Returns a list of structured diagnostic dicts (`kind`, `message`,
    `carrier_system`, `element`, `output_flow`, `value`) covering:
      - `ring4_violation`    : Ring-4 element (thermodynamically oxidised to
                               slag/dross) given positive recovery into a
                               `recovered` output flow.
      - `retention_mismatch` : Ring-2 alloying element entering a carrier stream
                               explicitly tagged `tc_type='recovery'` instead of
                               `retention`.
      - `tramp_element`      : High-tramp-risk element (e.g., Cu/Sn in Fe_steel,
                               Fe/Cu/Zn in Al_remelting) entering a recycled
                               carrier metal stream (`value > 0`).
    """
    if tcs is None or tcs.empty:
        return []
    wheel = read_metal_wheel(db_dir=db_dir, local_db=local_db)
    if wheel.empty:
        return []
    rules = read_material_rules(db_dir=db_dir, local_db=local_db)
    proc_db = _read_table_csv_or_xlsx(Path(db_dir), 'processes.csv', 'processes', PROCESS_COLUMNS)
    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc_p = _read_table_csv_or_xlsx(local_path, 'processes.csv', 'processes', PROCESS_COLUMNS)
        proc_db = _merge_overlay(proc_db, loc_p, ['process_id'])
    db_carrier_by_pid = {
        _cell_text(r.process_id): _cell_text(r.carrier_system)
        for r in proc_db.itertuples(index=False) if _cell_text(r.carrier_system)
    }

    edge_meta: dict[tuple[str, str], dict] = {}
    if processes is not None and not processes.empty:
        for _, prow in processes.iterrows():
            edge_meta[(_cell_text(prow.get('Input_FlowID', '')),
                       _cell_text(prow.get('Output_FlowID', '')))] = {
                'process': _cell_text(prow.get('process', '')),
                'technology': _cell_text(prow.get('technology', '')),
                'role': _cell_text(prow.get('role', '')),
                'keyed_at': _cell_text(prow.get('keyed_at', '')),
                'carrier_system': _cell_text(prow.get('carrier_system', '')),
            }

    findings: list[dict] = []
    seen_keys: set[tuple[str, str, str, str]] = set()
    for _, row in tcs.iterrows():
        val = _to_float(row.get('value', ''))
        if val is None or val <= 1e-12:
            continue
        in_f = _cell_text(row.get('Input_FlowID', ''))
        out_f = _cell_text(row.get('Output_FlowID', ''))
        tgt_layer = _cell_text(row.get('TC_target_layer', ''))
        tgt_key = _cell_text(row.get('TC_target_key', ''))
        if tgt_layer not in ('material', 'element') or not tgt_key or tgt_key.lower() == 'rest':
            continue

        meta = edge_meta.get((in_f, out_f), {})
        role = meta.get('role', '').lower()
        if role != 'recovered':
            continue

        proc_name = _cell_text(row.get('process', '')) or meta.get('process', '')
        tech_name = _cell_text(row.get('technology', '')) or meta.get('technology', '')
        pid = canonical_process_id(proc_name, tech_name)
        explicit_cs = meta.get('carrier_system', '') or db_carrier_by_pid.get(pid, '')
        csys = infer_carrier_system(
            proc_name, tech_name, keyed_at=meta.get('keyed_at', '') or tgt_layer,
            explicit_carrier=explicit_cs, rules=rules, metal_wheel=wheel,
        )
        if not csys:
            continue

        mw = lookup_metal_wheel(csys, tgt_key, tgt_layer, metal_wheel=wheel, rules=rules)
        if mw is None:
            continue

        ring = _cell_text(mw.get('wheel_ring', ''))
        default_type = _cell_text(mw.get('default_tc_type', '')).lower()
        tramp = _cell_text(mw.get('tramp_risk', '')).lower()
        phase = _cell_text(mw.get('fate_phase', ''))
        explicit_type = _cell_text(row.get('tc_type', '')).lower()
        stream = canonical_stream_name(out_f, role)
        inferred_type = infer_tc_type(
            role, tgt_key, tgt_layer, stream,
            process=proc_name, technology=tech_name, carrier_system=csys,
            keyed_at=tgt_layer, metal_wheel=wheel, rules=rules,
        )

        if ring == '4_lost_slag_gas' and default_type == 'loss':
            sig = ('ring4_violation', csys, tgt_key, out_f)
            if sig not in seen_keys:
                seen_keys.add(sig)
                findings.append({
                    'kind': 'ring4_violation',
                    'carrier_system': csys,
                    'element': tgt_key,
                    'output_flow': out_f,
                    'value': val,
                    'message': (
                        f"Metal Wheel ({csys}): '{tgt_key}' is Ring 4 ({phase} — "
                        f"thermodynamically lost per {mw.get('source', 'UNEP 2013')}), "
                        f"yet TC assigns {val:g} to recovered flow '{out_f}'."
                    ),
                })
        elif explicit_type == 'recovery' and inferred_type == 'retention':
            sig = ('retention_mismatch', csys, tgt_key, out_f)
            if sig not in seen_keys:
                seen_keys.add(sig)
                findings.append({
                    'kind': 'retention_mismatch',
                    'carrier_system': csys,
                    'element': tgt_key,
                    'output_flow': out_f,
                    'value': val,
                    'message': (
                        f"Metal Wheel ({csys}): '{tgt_key}' entering '{out_f}' dissolves "
                        f"in the carrier alloy (Ring 2: retention), but tc_type is marked "
                        f"'recovery' instead of 'retention'."
                    ),
                })

        if tramp == 'high' and inferred_type == 'retention':
            sig = ('tramp_element', csys, tgt_key, out_f)
            if sig not in seen_keys:
                seen_keys.add(sig)
                findings.append({
                    'kind': 'tramp_element',
                    'carrier_system': csys,
                    'element': tgt_key,
                    'output_flow': out_f,
                    'value': val,
                    'message': (
                        f"Metal Wheel ({csys}): '{tgt_key}' entering '{out_f}' ({val:g}) "
                        f"is a high-risk tramp element ({mw.get('notes', 'drives downcycling')})."
                    ),
                })

    return findings


def is_private_case_path(path: str | Path) -> bool:
    """True when `path` points to a gitignored/unpublished private folder."""
    norm = str(path).replace('\\', '/').lower()
    return any(marker in norm for marker in _PRIVATE_PATH_MARKERS)


def read_studies(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> pd.DataFrame:
    """Read study presets from `studies.csv` (with optional local overlay)."""
    base = _read_table_csv_or_xlsx(Path(db_dir), 'studies.csv', 'studies', STUDY_COLUMNS)
    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc = _read_table_csv_or_xlsx(local_path, 'studies.csv', 'studies', STUDY_COLUMNS)
        if not loc.empty:
            if base.empty:
                return loc.reset_index(drop=True)
            # Local study_id overrides public study_id cleanly.
            loc_ids = set(loc['study_id'])
            base = base[~base['study_id'].isin(loc_ids)]
            return pd.concat([base, loc], ignore_index=True)
    return base.reset_index(drop=True)


def load_studies_dict(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> dict[str, dict]:
    """
    Convert `studies.csv` rows into the `Params` override dictionary format
    used by `src/params_schema.py` (`STUDIES`).
    """
    frame = read_studies(db_dir=db_dir, local_db=local_db)
    studies: dict[str, dict] = {}
    for _, row in frame.iterrows():
        sid = _cell_text(row.get('study_id', ''))
        if not sid:
            continue
        entry: dict = {}
        data_folder = _cell_text(row.get('data_folder', ''))
        if data_folder:
            entry['run.data_folder'] = data_folder
        # Preserve explicit scenario setting (including blank '').
        entry['run.scenario'] = _cell_text(row.get('scenario', ''))
        years = _cell_text(row.get('years', ''))
        if years:
            entry['run.years'] = years
        variants = _cell_text(row.get('variants', ''))
        if variants:
            entry['run.variants'] = variants
        res_raw = _cell_text(row.get('resources', ''))
        if res_raw:
            entry['figures.resources'] = tuple(
                r.strip() for r in res_raw.split(';') if r.strip()
            )
        studies[sid] = entry
    return studies


def public_harvest_cases(db_dir: str | Path = DEFAULT_DB_DIR) -> tuple[str, ...]:
    """
    Collect public case folders listed in `studies.csv` with `harvest_public=True`,
    explicitly filtering out any private/unpublished paths.
    """
    studies = read_studies(db_dir=db_dir)
    cases: list[str] = []
    seen: set[str] = set()
    for _, row in studies.iterrows():
        if not is_truthy_flag(row.get('harvest_public', '')):
            continue
        for folder in _cell_text(row.get('data_folder', '')).split(';'):
            clean = folder.strip()
            if clean and clean not in seen and not is_private_case_path(clean):
                seen.add(clean)
                cases.append(clean)
    return tuple(cases)


def _index_rawclic_materials(
    materials_dir: Path | None,
    rules: pd.DataFrame,
) -> list[dict]:
    """
    Read-only scan of `../RAWCLICMaterials/` Excel workbooks to seed canonical
    alloy/material families and grades (never modifies `RAWCLICMaterials`).
    """
    if materials_dir is None or not materials_dir.is_dir():
        return []

    rows: list[dict] = []
    for path in sorted(materials_dir.glob('*.xlsx')):
        if path.name.startswith('~$'):
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', UserWarning)
                xl = pd.ExcelFile(path)
        except Exception:
            continue
        for sheet in xl.sheet_names:
            sheet_low = sheet.strip().lower()
            if any(skip in sheet_low for skip in (
                'report', 'check', 'summary', 'description', 'readme', 'read_me',
                'notes', 'meta', 'appendix', 'overview', 'sources', 'changelog',
            )):
                continue
            try:
                frame = xl.parse(sheet, nrows=200)
            except Exception:
                continue
            grade_cols = [c for c in frame.columns
                          if str(c).strip().lower() in (
                              'grade', 'material', 'alloy', 'materialkeylevel1',
                              'materialkeylevel2', 'materialkeylevel3',
                              'materialkeylevel4', 'materialkeylevel5')]
            file_info = classify_material_detail(
                f'{path.stem} {sheet}', 'material', rules=rules)
            if not grade_cols:
                rows.append({
                    'material_key': sheet,
                    'layer': 'material',
                    'priority_rank': file_info['priority_rank'],
                    'material_group': file_info['material_group'],
                    'is_metal': file_info['is_metal'],
                    'canonical_resource': file_info['canonical_resource'],
                    'display_name': humanize_name(sheet, scope='material'),
                    'aliases': '',
                    'rawclic_materials_source': f'{path.name}:{sheet}',
                    'seen_in_cases': '',
                    'notes': 'Material family from RAWCLICMaterials (read-only reference)',
                })
                continue
            for col in grade_cols:
                layer = 'material'
                for val in sorted({
                    _cell_text(v) for v in frame[col].dropna().tolist()
                    if _cell_text(v)
                    and not _cell_text(v).startswith('(')
                    and _cell_text(v).lower() not in ('min', 'max', 'balance', 'nan', 'n/a')
                }):
                    val_info = classify_material_detail(val, layer, rules=rules)
                    if file_info['is_metal']:
                        rank = file_info['priority_rank']
                        group = file_info['material_group']
                        is_metal = True
                        canon = (val_info['canonical_resource']
                                 if val_info['is_metal'] else file_info['canonical_resource'])
                    else:
                        rank = val_info['priority_rank']
                        group = val_info['material_group']
                        is_metal = val_info['is_metal']
                        canon = val_info['canonical_resource']
                    rows.append({
                        'material_key': val,
                        'layer': layer,
                        'priority_rank': rank,
                        'material_group': group,
                        'is_metal': is_metal,
                        'canonical_resource': canon,
                        'display_name': val_info['display_name'],
                        'aliases': '',
                        'rawclic_materials_source': f'{path.name}:{sheet}',
                        'seen_in_cases': '',
                        'notes': f'Canonical grade from {path.name} [{sheet}]',
                    })
    return rows


def _existing_manual_overrides(db_dir: Path | None) -> tuple[dict, dict, dict, dict]:
    """
    Read existing manual edits in `materials.csv`, `processes.csv`,
    `translations.csv`, and `transfer_coefficients.csv` so rebuilding the DB
    never discards user edits.
    """
    mat_over: dict[tuple[str, str], dict] = {}
    proc_over: dict[str, dict] = {}
    trans_over: dict[tuple[str, str], dict] = {}
    tc_over: dict[tuple[str, ...], dict[str, str]] = {}
    if db_dir is None or not db_dir.exists():
        return mat_over, proc_over, trans_over, tc_over

    if (db_dir / 'materials.csv').exists():
        m_df = _read_table_csv_or_xlsx(db_dir, 'materials.csv', 'materials', MATERIAL_COLUMNS)
        for _, row in m_df.iterrows():
            key = (_cell_text(row['material_key']), _cell_text(row['layer']))
            if key[0]:
                mat_over[key] = {
                    'aliases': _cell_text(row['aliases']),
                    'display_name': _cell_text(row['display_name']),
                    'canonical_resource': _cell_text(row['canonical_resource']),
                    'notes': _cell_text(row['notes']),
                }

    if (db_dir / 'processes.csv').exists():
        p_df = _read_table_csv_or_xlsx(db_dir, 'processes.csv', 'processes', PROCESS_COLUMNS)
        for _, row in p_df.iterrows():
            pid = _cell_text(row['process_id'])
            if pid:
                proc_over[pid] = {
                    'display_name': _cell_text(row['display_name']),
                    'carrier_system': _cell_text(row['carrier_system']),
                    'notes': _cell_text(row['notes']),
                }

    if (db_dir / 'translations.csv').exists():
        t_df = _read_table_csv_or_xlsx(db_dir, 'translations.csv', 'translations', TRANSLATION_COLUMNS)
        for _, row in t_df.iterrows():
            tkey = (_cell_text(row['scope']), _cell_text(row['raw_name']))
            if tkey[0] and tkey[1]:
                trans_over[tkey] = row.to_dict()

    if (db_dir / 'transfer_coefficients.csv').exists():
        tc_df = _read_table_csv_or_xlsx(db_dir, 'transfer_coefficients.csv', 'transfer_coefficients', TC_DB_COLUMNS)
        for _, row in tc_df.iterrows():
            k = (
                _cell_text(row['process_id']), _cell_text(row['input_layer']),
                _cell_text(row['input_key']), _cell_text(row['target_layer']),
                _cell_text(row['target_key']), _cell_text(row['output_role']),
                _cell_text(row['output_stream']), _cell_text(row['period']),
                _cell_text(row['variant']),
            )
            orig = _cell_text(row.get('source_origin', ''))
            meth = _cell_text(row.get('estimation_method', ''))
            if orig or meth:
                tc_over[k] = {'source_origin': orig, 'estimation_method': meth}

    return mat_over, proc_over, trans_over, tc_over


def harvest_cases(
    case_folders: list[str | Path] | tuple[str | Path, ...] | None = None,
    rawclic_materials_dir: Path | None = DEFAULT_RAWCLIC_MATERIALS,
    *,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
    preserve_existing_dir: str | Path | None = None,
    include_translations: bool = False,
):
    """
    Harvest processes, materials, transfer coefficients, and translations from
    case workbooks (plus optional read-only `../RAWCLICMaterials/`).

    By default returns `(materials_df, processes_df, tcs_df)` for backward
    compatibility; pass `include_translations=True` to receive
    `(materials_df, processes_df, tcs_df, translations_df)`.
    """
    if case_folders is None:
        case_folders = public_harvest_cases(db_dir=db_dir)

    rules = read_material_rules(db_dir=db_dir, local_db=local_db)
    wheel = read_metal_wheel(db_dir=db_dir, local_db=local_db)
    preserve_path = Path(preserve_existing_dir) if preserve_existing_dir else None
    mat_over, proc_over, trans_over, tc_over = _existing_manual_overrides(preserve_path)

    mat_records: dict[tuple[str, str], dict] = {}
    proc_records: dict[str, dict] = {}
    tc_rows: list[dict] = []
    trans_records: dict[tuple[str, str], dict] = dict(trans_over)

    def _register_translation(scope: str, raw_name: str, display_name: str = '',
                              canonical_key: str = '', notes: str = '') -> None:
        raw = _cell_text(raw_name)
        if not raw or '*' in raw:
            return
        tkey = (scope, raw)
        if tkey in trans_records and _cell_text(trans_records[tkey].get('origin', '')).lower() == 'manual':
            return
        if tkey not in trans_records:
            trans_records[tkey] = {
                'scope': scope,
                'raw_name': raw,
                'display_name': display_name or humanize_name(raw, scope=scope),
                'canonical_key': canonical_key or _slug(raw),
                'origin': 'auto',
                'notes': notes,
            }

    # 1. Seed canonical materials from read-only RAWCLICMaterials first.
    #    When ../RAWCLICMaterials/ is unavailable locally, preserve any existing
    #    RAWCLICMaterials-sourced rows already committed in `preserve_existing_dir`.
    for rec in _index_rawclic_materials(rawclic_materials_dir, rules=rules):
        key = (rec['material_key'], rec['layer'])
        if key not in mat_records:
            mat_records[key] = {
                **rec,
                '_sources': {rec['rawclic_materials_source']} if rec['rawclic_materials_source'] else set(),
                '_cases': set(),
            }
        elif rec['rawclic_materials_source']:
            mat_records[key]['_sources'].add(rec['rawclic_materials_source'])

    if rawclic_materials_dir is None and preserve_existing_dir is not None:
        existing_mat = _read_table_csv_or_xlsx(
            Path(preserve_existing_dir), 'materials.csv', 'materials', MATERIAL_COLUMNS)
        if not existing_mat.empty and 'rawclic_materials_source' in existing_mat.columns:
            for r in existing_mat.itertuples(index=False):
                src_tag = _cell_text(r.rawclic_materials_source)
                if not src_tag:
                    continue
                key = (_cell_text(r.material_key), _cell_text(r.layer))
                if key[0] and key not in mat_records:
                    mat_records[key] = {
                        'material_key': key[0],
                        'layer': key[1],
                        'priority_rank': int(_to_float(r.priority_rank) or 50),
                        'material_group': _cell_text(r.material_group),
                        'is_metal': is_truthy_flag(r.is_metal),
                        'canonical_resource': _cell_text(r.canonical_resource),
                        'display_name': _cell_text(r.display_name),
                        'aliases': _cell_text(r.aliases),
                        'rawclic_materials_source': src_tag,
                        'seen_in_cases': '',
                        'notes': _cell_text(r.notes),
                        '_sources': {s.strip() for s in src_tag.split(';') if s.strip()},
                        '_cases': set(),
                    }

    # 2. Harvest every listed case workbook.
    for folder_arg in case_folders:
        folder = Path(folder_arg)
        if not folder.is_absolute():
            folder = ROOT / folder
        case_name = folder.name
        if not case_tables.exists(str(folder), 'TCs'):
            continue

        processes = (case_tables.read(str(folder), 'processes')
                     if case_tables.exists(str(folder), 'processes')
                     else pd.DataFrame())

        edge_meta: dict[tuple[str, str], dict] = {}
        if not processes.empty:
            for _, prow in processes.iterrows():
                in_f = _cell_text(prow.get('Input_FlowID', ''))
                out_f = _cell_text(prow.get('Output_FlowID', ''))
                proc_name = _cell_text(prow.get('process', ''))
                tech_name = _cell_text(prow.get('technology', ''))
                keyed_at = _cell_text(prow.get('keyed_at', ''))
                role = _cell_text(prow.get('role', ''))
                carrier_sys = _cell_text(prow.get('carrier_system', ''))
                edge_meta[(in_f, out_f)] = {
                    'process': proc_name,
                    'technology': tech_name,
                    'keyed_at': keyed_at,
                    'role': role,
                    'carrier_system': carrier_sys,
                }
                _register_translation('flow', in_f, canonical_key=canonical_stream_name(in_f))
                _register_translation('flow', out_f, canonical_key=canonical_stream_name(out_f, role))
                if proc_name:
                    _register_translation('process', proc_name, canonical_key=_slug(proc_name))
                if tech_name:
                    _register_translation('technology', tech_name, canonical_key=_slug(tech_name))

                pid = canonical_process_id(proc_name, tech_name)
                if pid not in proc_records:
                    proc_records[pid] = {
                        'process_id': pid,
                        'process': proc_name,
                        'technology': tech_name,
                        'display_name': (
                            f'{humanize_name(proc_name, "process")} ({humanize_name(tech_name, "technology")})'
                            if proc_name and tech_name
                            else humanize_name(proc_name or tech_name, 'process')
                        ),
                        '_carrier_systems': set(),
                        '_keyed_at': set(),
                        '_input_layers': set(),
                        '_roles': set(),
                        '_cases': set(),
                    }
                if carrier_sys:
                    proc_records[pid]['_carrier_systems'].add(carrier_sys)
                if keyed_at:
                    proc_records[pid]['_keyed_at'].add(keyed_at)
                if role:
                    proc_records[pid]['_roles'].add(role)
                proc_records[pid]['_cases'].add(case_name)

        periods = [('current', 'TCs')]
        if case_tables.exists(str(folder), 'TCs_improved'):
            periods.append(('improved', 'TCs_improved'))

        for period, table_name in periods:
            tcs = case_tables.read(str(folder), table_name)
            for _, row in tcs.iterrows():
                in_f = _cell_text(row.get('Input_FlowID', ''))
                out_f = _cell_text(row.get('Output_FlowID', ''))
                in_layer = _cell_text(row.get('Input_layer', ''))
                in_key = _cell_text(row.get('Input_layer_key', ''))
                tgt_layer = _cell_text(row.get('TC_target_layer', ''))
                tgt_key = _cell_text(row.get('TC_target_key', ''))

                meta = edge_meta.get((in_f, out_f), {})
                proc_name = _cell_text(row.get('process', '')) or meta.get('process', '')
                tech_name = _cell_text(row.get('technology', '')) or meta.get('technology', '')
                role = meta.get('role', '')
                pid = canonical_process_id(proc_name, tech_name)

                _register_translation('flow', in_f, canonical_key=canonical_stream_name(in_f))
                _register_translation('flow', out_f, canonical_key=canonical_stream_name(out_f, role))
                if proc_name:
                    _register_translation('process', proc_name, canonical_key=_slug(proc_name))
                if tech_name:
                    _register_translation('technology', tech_name, canonical_key=_slug(tech_name))

                if pid not in proc_records:
                    proc_records[pid] = {
                        'process_id': pid,
                        'process': proc_name,
                        'technology': tech_name,
                        'display_name': (
                            f'{humanize_name(proc_name, "process")} ({humanize_name(tech_name, "technology")})'
                            if proc_name and tech_name
                            else humanize_name(proc_name or tech_name, 'process')
                        ),
                        '_carrier_systems': set(),
                        '_keyed_at': set(),
                        '_input_layers': set(),
                        '_roles': set(),
                        '_cases': set(),
                    }
                if tgt_layer:
                    proc_records[pid]['_keyed_at'].add(tgt_layer)
                if in_layer:
                    proc_records[pid]['_input_layers'].add(in_layer)
                if role:
                    proc_records[pid]['_roles'].add(role)
                proc_records[pid]['_cases'].add(case_name)

                for rkey, rlayer in ((tgt_key, tgt_layer), (in_key, in_layer)):
                    if not rkey or '*' in rkey:
                        continue
                    if rlayer == 'product':
                        _register_translation('product', rkey, canonical_key=_slug(rkey))
                        continue
                    if rlayer not in ('component', 'material', 'element'):
                        continue
                    mk = (rkey, rlayer)
                    info = classify_material_detail(rkey, rlayer, rules=rules)
                    if mk not in mat_records:
                        mat_records[mk] = {
                            'material_key': rkey,
                            'layer': rlayer,
                            'priority_rank': info['priority_rank'],
                            'material_group': info['material_group'],
                            'is_metal': info['is_metal'],
                            'canonical_resource': info['canonical_resource'],
                            'display_name': info['display_name'],
                            'aliases': '',
                            'rawclic_materials_source': '',
                            'seen_in_cases': '',
                            'notes': '',
                            '_sources': set(),
                            '_cases': set(),
                        }
                    mat_records[mk]['_cases'].add(case_name)
                    scope = 'component' if rlayer == 'component' else 'material'
                    _register_translation(
                        scope, rkey,
                        display_name=mat_records[mk]['display_name'],
                        canonical_key=mat_records[mk]['canonical_resource'],
                    )

                val = _to_float(row.get('value', ''))
                vmin = _to_float(row.get('value_min', ''))
                vmax = _to_float(row.get('value_max', ''))
                res_flag = '1' if is_truthy_flag(row.get('is_residual', '')) else ''
                if val is not None and vmin is None and not res_flag:
                    vmin = val
                if val is not None and vmax is None and not res_flag:
                    vmax = val
                source_txt = _cell_text(row.get('source', ''))
                variant_txt = _cell_text(row.get('variant', ''))
                status = classify_status(source_txt, val, vmin, vmax, target_key=tgt_key)

                for bound_name, bound_val in (('value_min', vmin), ('value', val), ('value_max', vmax)):
                    if bound_val is not None and not (0.0 - 1e-12 <= bound_val <= 1.0 + 1e-12):
                        raise ValueError(
                            f'{case_name} [{table_name}]: {bound_name}={bound_val} outside [0, 1] '
                            f'for {in_f}->{out_f} ({tgt_key})'
                        )
                if vmin is not None and val is not None and vmax is not None:
                    if vmin > val + 1e-12 or val > vmax + 1e-12:
                        raise ValueError(
                            f'{case_name} [{table_name}]: bounds out of order '
                            f'({vmin}, {val}, {vmax}) for {in_f}->{out_f} ({tgt_key})'
                        )

                stream_name = canonical_stream_name(out_f, role)
                explicit_cs = meta.get('carrier_system', '') or proc_over.get(pid, {}).get('carrier_system', '')
                tc_type = infer_tc_type(
                    role, tgt_key, tgt_layer, stream_name,
                    explicit_tc_type=_cell_text(row.get('tc_type', '')),
                    process=proc_name, technology=tech_name,
                    carrier_system=explicit_cs,
                    keyed_at=meta.get('keyed_at', '') or tgt_layer,
                    metal_wheel=wheel, rules=rules,
                )

                tc_key_9 = (
                    pid, in_layer, in_key, tgt_layer, tgt_key,
                    role, stream_name, period, variant_txt,
                )
                prev_tc = tc_over.get(tc_key_9, {})
                prev_origin = prev_tc.get('source_origin', '')
                prev_method = prev_tc.get('estimation_method', '')
                # Do not carry over a stale `pure_estimate` when the current
                # source rule classifies strictly as `rule_fixed` (e.g. DEFINITIONAL).
                if status == 'rule_fixed' and prev_origin == 'pure_estimate':
                    prev_origin, prev_method = '', ''
                source_origin, estimation_method = classify_provenance(
                    source_txt, status, val, vmin, vmax,
                    is_residual=res_flag, target_key=tgt_key,
                    explicit_origin=_cell_text(row.get('source_origin', '')) or prev_origin,
                    explicit_method=_cell_text(row.get('estimation_method', '')) or prev_method,
                )

                tc_rows.append({
                    'tc_id': '',
                    'process_id': pid,
                    'process': proc_name,
                    'technology': tech_name,
                    'input_layer': in_layer,
                    'input_key': in_key,
                    'target_layer': tgt_layer,
                    'target_key': tgt_key,
                    'output_role': role,
                    'output_stream': stream_name,
                    'tc_type': tc_type,
                    'period': period,
                    'variant': variant_txt,
                    'value': '' if val is None else val,
                    'value_min': '' if vmin is None else vmin,
                    'value_max': '' if vmax is None else vmax,
                    'is_residual': res_flag,
                    'status': status,
                    'source_origin': source_origin,
                    'source': source_txt,
                    'estimation_method': estimation_method,
                    'origin_case': case_name,
                    'origin_input_flow': in_f,
                    'origin_output_flow': out_f,
                })

    # 3. Assemble materials DataFrame (metals & alloys first, non-metals last),
    #    preserving any manual overrides on aliases / display_name / canonical_resource.
    mat_list = []
    for mk, rec in mat_records.items():
        over = mat_over.get(mk, {})
        mat_list.append({
            'material_key': rec['material_key'],
            'layer': rec['layer'],
            'priority_rank': int(rec['priority_rank']),
            'material_group': rec['material_group'],
            'is_metal': bool(rec['is_metal']),
            'canonical_resource': over.get('canonical_resource') or rec['canonical_resource'],
            'display_name': over.get('display_name') or rec['display_name'],
            'aliases': over.get('aliases') or rec['aliases'],
            'rawclic_materials_source': '; '.join(sorted(rec['_sources'])),
            'seen_in_cases': '; '.join(sorted(rec['_cases'])),
            'notes': over.get('notes') or rec['notes'],
        })
    materials_df = (
        pd.DataFrame(mat_list, columns=MATERIAL_COLUMNS)
        .sort_values(['priority_rank', 'material_group', 'layer', 'material_key'])
        .reset_index(drop=True)
    )

    # 4. Assemble processes DataFrame.
    proc_list = []
    for pid, rec in proc_records.items():
        over = proc_over.get(pid, {})
        keyed_joined = '; '.join(sorted(rec['_keyed_at']))
        explicit_cs = (
            over.get('carrier_system')
            or ('; '.join(sorted(rec.get('_carrier_systems', set()))) if rec.get('_carrier_systems') else '')
        )
        carrier_sys = explicit_cs or infer_carrier_system(
            rec['process'], rec['technology'],
            keyed_at=keyed_joined, rules=rules, metal_wheel=wheel,
        )
        proc_list.append({
            'process_id': rec['process_id'],
            'process': rec['process'],
            'technology': rec['technology'],
            'display_name': over.get('display_name') or rec['display_name'],
            'carrier_system': carrier_sys,
            'default_keyed_at': keyed_joined,
            'default_input_layer': '; '.join(sorted(rec['_input_layers'])),
            'output_roles': '; '.join(sorted(rec['_roles'])),
            'seen_in_cases': '; '.join(sorted(rec['_cases'])),
            'notes': over.get('notes') or '',
        })
    processes_df = (
        pd.DataFrame(proc_list, columns=PROCESS_COLUMNS)
        .sort_values(['process', 'technology', 'process_id'])
        .reset_index(drop=True)
    )

    # 5. Assemble transfer_coefficients DataFrame (deduplicated, sorted metals-first).
    tcs_raw = pd.DataFrame(tc_rows, columns=TC_DB_COLUMNS)
    if not tcs_raw.empty:
        dedup_cols = [
            'process_id', 'input_layer', 'input_key', 'target_layer', 'target_key',
            'output_role', 'output_stream', 'tc_type', 'period', 'variant',
            'value', 'value_min', 'value_max', 'is_residual',
            'status', 'source_origin', 'source', 'estimation_method',
        ]
        grouped_rows = []
        for _, grp in tcs_raw.groupby(dedup_cols, dropna=False, sort=False):
            first = grp.iloc[0].to_dict()
            first['origin_case'] = '; '.join(sorted({str(v) for v in grp['origin_case'] if v}))
            first['origin_input_flow'] = '; '.join(sorted({str(v) for v in grp['origin_input_flow'] if v}))
            first['origin_output_flow'] = '; '.join(sorted({str(v) for v in grp['origin_output_flow'] if v}))
            grouped_rows.append(first)
        tcs_df = pd.DataFrame(grouped_rows, columns=TC_DB_COLUMNS)
        ranks = [
            classify_material(k, l, rules=rules)[0]
            for k, l in zip(tcs_df['target_key'], tcs_df['target_layer'])
        ]
        tcs_df = tcs_df.assign(_rank=ranks).sort_values([
            '_rank', 'target_key', 'process_id', 'period', 'variant',
            'input_layer', 'input_key', 'output_role', 'output_stream',
        ]).drop(columns=['_rank']).reset_index(drop=True)
        tcs_df['tc_id'] = [f'TC_{i + 1:04d}' for i in range(len(tcs_df))]
    else:
        tcs_df = pd.DataFrame(columns=TC_DB_COLUMNS)

    # 6. Assemble translations DataFrame.
    translations_df = (
        pd.DataFrame(list(trans_records.values()), columns=TRANSLATION_COLUMNS)
        .sort_values(['scope', 'raw_name'])
        .reset_index(drop=True)
        if trans_records
        else pd.DataFrame(columns=TRANSLATION_COLUMNS)
    )

    if include_translations:
        return materials_df, processes_df, tcs_df, translations_df
    return materials_df, processes_df, tcs_df


def _write_excel_database(
    xlsx_path: Path,
    materials: pd.DataFrame,
    processes: pd.DataFrame,
    tcs: pd.DataFrame,
    *,
    material_rules: pd.DataFrame | None = None,
    metal_wheel: pd.DataFrame | None = None,
    translations: pd.DataFrame | None = None,
    studies: pd.DataFrame | None = None,
) -> None:
    """Write a clean, formatted Excel view synchronized with the canonical CSVs."""
    wb = openpyxl.Workbook()
    readme = wb.active
    readme.title = 'read_me'
    readme_lines = [
        'RAWCLIC Recovery Model — Common Data-Driven Process, Material, Metal Wheel & TC Database',
        '',
        'All variable names, classifications, thermodynamic Metal Wheel fates, translations,',
        'studies, and transfer coefficients live in these tables (mirrored in CSV files).',
        'No product or material names are hardcoded in Python.',
        '',
        'Canonical tables:',
        '  materials              Canonical materials, alloys, and elements (metals first; non-metals last).',
        '  processes              Canonical recovery processes, technologies, and Metal Wheel carrier systems.',
        '  transfer_coefficients  Transfer coefficients (current & improved, value/min/max, tc_type, status).',
        '  metal_wheel            UNEP (2013) / Reuter Metal Wheel partitioning & tramp-element flags.',
        '  translations           Plain-English display names & canonical keys (manual edits preserved).',
        '  material_rules         Metals-first classification & canonical resource mapping rules.',
        '  studies                Study definitions (case folders, scenarios, focus resources).',
        '',
        'Transfer coefficient types (`tc_type`):',
        '  recovery     Base metal or accompanying element separately recovered into a dedicated stream.',
        '  retention    Accompanying/alloying element retained inside a recycled base-metal alloy.',
        '  routing      Transfer to an intermediate treatment stage or handoff to another model.',
        '  loss         Transfer to slag, dross, shredder residue, off-gas, or unrecovered waste.',
        '',
        'Source provenance & colour key in `transfer_coefficients` (`source_origin` + `estimation_method`):',
        '  measured                  Direct plant, teardown, or lab measurement (soft green).',
        '  peer_reviewed_literature  Published paper, UNEP Metal Wheel, or technical report (soft blue).',
        '  internet_source           Online / web / industry source found on the internet with URL (soft teal).',
        '  pure_estimate             Pure expert/engineering estimate — check `estimation_method` (soft amber).',
        '  physical_rule             Definitional or thermodynamic rule, e.g. `rest` -> loss = 1 (soft grey).',
        '  placeholder               Unverified temporary stand-in — NEVER auto-filled (soft red).',
        '',
        'Private / unpublished datasets:',
        '  Keep unpublished TCs and translations in a gitignored local overlay folder',
        '  (e.g. data/raw/database_local/) and reference it via `local_db` in the case `source` sheet.',
        '',
        'Workflow:',
        '  1. Validate settings (`params.xlsx`):  ./.venv/bin/python 00_parameters.py',
        '  2. Sync DB, translations & check TCs:  ./.venv/bin/python 01_database_and_translations.py',
        '  3. Auto-fill blank TCs in active case: ./.venv/bin/python 01_database_and_translations.py --fill --metal-wheel-zeros',
    ]
    from openpyxl.styles import Border, Side
    thin_border = Border(
        left=Side(style='thin', color='D0D7DE'),
        right=Side(style='thin', color='D0D7DE'),
        top=Side(style='thin', color='D0D7DE'),
        bottom=Side(style='thin', color='D0D7DE'),
    )
    title_font = Font(name='Calibri', size=12, bold=True, color='111111')
    body_font = Font(name='Calibri', size=10, color='111111')
    bold_font = Font(name='Calibri', size=10, bold=True, color='111111')
    for idx, line in enumerate(readme_lines, start=1):
        cell = readme.cell(row=idx, column=1, value=line)
        cell.font = title_font if idx == 1 else body_font

    # Add colour swatch legend table directly on `read_me`
    legend_row = len(readme_lines) + 2
    readme.cell(row=legend_row, column=1, value='Visual Colour Legend (`transfer_coefficients` sheet)').font = title_font
    legend_row += 1
    header_fill = PatternFill('solid', fgColor='005EA2')
    header_font = Font(name='Calibri', size=10, bold=True, color='FFFFFF')
    for c_i, hdr in enumerate(('source_origin (row colour)', 'Meaning & verification guidance'), start=1):
        hc = readme.cell(row=legend_row, column=c_i, value=hdr)
        hc.fill = header_fill
        hc.font = header_font
        hc.border = thin_border
    legend_row += 1
    origin_fills = {k: PatternFill('solid', fgColor=hex_c) for k, (hex_c, _) in SOURCE_ORIGIN_STYLES.items()}
    for origin_key in SOURCE_ORIGINS:
        hex_c, desc = SOURCE_ORIGIN_STYLES[origin_key]
        c1 = readme.cell(row=legend_row, column=1, value=origin_key)
        c2 = readme.cell(row=legend_row, column=2, value=desc)
        c1.fill = origin_fills[origin_key]
        c2.fill = origin_fills[origin_key]
        c1.font = bold_font
        c2.font = body_font
        c1.border = thin_border
        c2.border = thin_border
        legend_row += 1
    readme.column_dimensions['A'].width = 40
    readme.column_dimensions['B'].width = 86

    placeholder_fill = origin_fills['placeholder']
    nonmetal_fill = PatternFill('solid', fgColor='F2F2F2')

    sheets: list[tuple[str, pd.DataFrame]] = [
        ('materials', materials),
        ('processes', processes),
        ('transfer_coefficients', tcs),
    ]
    if metal_wheel is not None:
        sheets.append(('metal_wheel', metal_wheel))
    if translations is not None:
        sheets.append(('translations', translations))
    if material_rules is not None:
        sheets.append(('material_rules', material_rules))
    if studies is not None:
        sheets.append(('studies', studies))

    for sheet_name, df in sheets:
        ws = wb.create_sheet(sheet_name)
        ws.freeze_panes = 'A2'
        for col_idx, col_name in enumerate(df.columns, start=1):
            cell = ws.cell(row=1, column=col_idx, value=col_name)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='left', vertical='center')
            cell.border = thin_border
        ws.row_dimensions[1].height = 22

        origin_col = list(df.columns).index('source_origin') + 1 if 'source_origin' in df.columns else None
        status_col = list(df.columns).index('status') + 1 if 'status' in df.columns else None
        is_metal_col = list(df.columns).index('is_metal') + 1 if 'is_metal' in df.columns else None
        res_col = list(df.columns).index('is_residual') + 1 if 'is_residual' in df.columns else None
        auto_bound_cols = {
            idx for idx, cname in enumerate(df.columns, start=1)
            if sheet_name == 'transfer_coefficients' and cname in ('value_min', 'value_max')
        }
        auto_italic_font = Font(name='Calibri', size=10, italic=True, color='546E7A')
        from src.sampling import AUTO_BOUND_LABEL, is_auto_bound
        wrap_cols = {
            idx for idx, cname in enumerate(df.columns, start=1)
            if cname in ('source', 'estimation_method', 'notes', 'description')
        }

        for row_idx, record in enumerate(df.itertuples(index=False, name=None), start=2):
            row_fill = None
            is_res_row = bool(res_col and is_truthy_flag(record[res_col - 1]))
            if origin_col and record[origin_col - 1] in origin_fills:
                row_fill = origin_fills[record[origin_col - 1]]
            elif status_col and record[status_col - 1] == 'placeholder':
                row_fill = placeholder_fill
            elif is_metal_col and not is_truthy_flag(record[is_metal_col - 1]):
                row_fill = nonmetal_fill
            for col_idx, val in enumerate(record, start=1):
                is_auto_cell = is_res_row and col_idx in auto_bound_cols and is_auto_bound(val)
                cell = ws.cell(row=row_idx, column=col_idx, value=AUTO_BOUND_LABEL if is_auto_cell else val)
                cell.font = (
                    auto_italic_font if is_auto_cell
                    else (bold_font if col_idx == origin_col else body_font)
                )
                cell.border = thin_border
                if col_idx in wrap_cols:
                    cell.alignment = Alignment(horizontal='left', vertical='top', wrap_text=True)
                if row_fill is not None:
                    cell.fill = row_fill

        if len(df) > 0 and len(df.columns) > 0:
            last_col = openpyxl.utils.get_column_letter(len(df.columns))
            ws.auto_filter.ref = f'A1:{last_col}{len(df) + 1}'

        for col_idx, col_name in enumerate(df.columns, start=1):
            col_letter = openpyxl.utils.get_column_letter(col_idx)
            sample_len = max([len(str(col_name))] + [len(str(v)) for v in df[col_name].head(80)])
            if col_idx in auto_bound_cols:
                sample_len = max(sample_len, len(AUTO_BOUND_LABEL))
            max_w = 56 if col_name in ('source', 'estimation_method', 'notes') else 40
            ws.column_dimensions[col_letter].width = min(max(sample_len + 3, 11), max_w)

    handle = tempfile.NamedTemporaryFile(
        dir=str(xlsx_path.parent), prefix='.recovery_db-', suffix='.xlsx', delete=False)
    handle.close()
    try:
        wb.save(handle.name)
        os.replace(handle.name, xlsx_path)
    except Exception:
        Path(handle.name).unlink(missing_ok=True)
        raise


def _ensure_columns(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    out = frame.copy()
    for col in columns:
        if col not in out.columns:
            out[col] = ''
    return out[columns]


def write_database(
    db_dir: str | Path,
    materials: pd.DataFrame,
    processes: pd.DataFrame,
    tcs: pd.DataFrame,
    *,
    material_rules: pd.DataFrame | None = None,
    metal_wheel: pd.DataFrame | None = None,
    translations: pd.DataFrame | None = None,
    studies: pd.DataFrame | None = None,
) -> Path:
    """Write the canonical CSV tables and synchronized Excel workbook."""
    target = Path(db_dir)
    target.mkdir(parents=True, exist_ok=True)

    mat_out = _ensure_columns(materials, MATERIAL_COLUMNS)
    proc_out = _ensure_columns(processes, PROCESS_COLUMNS)
    tcs_out = _ensure_columns(tcs, TC_DB_COLUMNS)

    mat_out.to_csv(target / 'materials.csv', index=False)
    proc_out.to_csv(target / 'processes.csv', index=False)
    tcs_out.to_csv(target / 'transfer_coefficients.csv', index=False)

    rules_out = None
    if material_rules is not None:
        rules_out = _ensure_columns(material_rules, MATERIAL_RULE_COLUMNS)
        rules_out.to_csv(target / 'material_rules.csv', index=False)
    elif (target / 'material_rules.csv').exists():
        rules_out = _read_table_csv_or_xlsx(
            target, 'material_rules.csv', 'material_rules', MATERIAL_RULE_COLUMNS)

    wheel_out = None
    if metal_wheel is not None:
        wheel_out = _ensure_columns(metal_wheel, METAL_WHEEL_COLUMNS)
        wheel_out.to_csv(target / 'metal_wheel.csv', index=False)
    elif (target / 'metal_wheel.csv').exists():
        wheel_out = _read_table_csv_or_xlsx(
            target, 'metal_wheel.csv', 'metal_wheel', METAL_WHEEL_COLUMNS)

    trans_out = None
    if translations is not None:
        trans_out = _ensure_columns(translations, TRANSLATION_COLUMNS)
        trans_out.to_csv(target / 'translations.csv', index=False)
    elif (target / 'translations.csv').exists():
        trans_out = _read_table_csv_or_xlsx(
            target, 'translations.csv', 'translations', TRANSLATION_COLUMNS)

    studies_out = None
    if studies is not None:
        studies_out = _ensure_columns(studies, STUDY_COLUMNS)
        studies_out.to_csv(target / 'studies.csv', index=False)
    elif (target / 'studies.csv').exists():
        studies_out = _read_table_csv_or_xlsx(
            target, 'studies.csv', 'studies', STUDY_COLUMNS)

    xlsx_path = target / 'recovery_database.xlsx'
    _write_excel_database(
        xlsx_path, mat_out, proc_out, tcs_out,
        material_rules=rules_out, metal_wheel=wheel_out,
        translations=trans_out, studies=studies_out,
    )
    return xlsx_path


def _merge_overlay(base: pd.DataFrame, overlay: pd.DataFrame, key_cols: list[str]) -> pd.DataFrame:
    """Merge an optional local overlay table onto the public base (local wins)."""
    if overlay.empty:
        return base.copy()
    if base.empty:
        return overlay.copy()
    over_keys = set(
        tuple(_cell_text(v).lower() for v in row)
        for row in overlay[key_cols].itertuples(index=False, name=None)
    )
    keep_mask = [
        tuple(_cell_text(v).lower() for v in row) not in over_keys
        for row in base[key_cols].itertuples(index=False, name=None)
    ]
    return pd.concat([base.loc[keep_mask], overlay], ignore_index=True)


def read_database(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Read `(materials, processes, tcs)` from `db_dir` (and optional private
    `local_db` overlay merged on top).
    """
    target = Path(db_dir)
    if not (target / 'transfer_coefficients.csv').exists() and not (target / 'recovery_database.xlsx').exists():
        raise FileNotFoundError(
            f'No recovery database found in {target}. '
            f'Run `./.venv/bin/python tools/build_recovery_db.py` first.'
        )

    materials = _read_table_csv_or_xlsx(target, 'materials.csv', 'materials', MATERIAL_COLUMNS)
    processes = _read_table_csv_or_xlsx(target, 'processes.csv', 'processes', PROCESS_COLUMNS)
    tcs = _read_table_csv_or_xlsx(target, 'transfer_coefficients.csv', 'transfer_coefficients', TC_DB_COLUMNS)

    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc_mat = _read_table_csv_or_xlsx(local_path, 'materials.csv', 'materials', MATERIAL_COLUMNS)
        loc_proc = _read_table_csv_or_xlsx(local_path, 'processes.csv', 'processes', PROCESS_COLUMNS)
        loc_tcs = _read_table_csv_or_xlsx(local_path, 'transfer_coefficients.csv', 'transfer_coefficients', TC_DB_COLUMNS)

        materials = _merge_overlay(materials, loc_mat, ['material_key', 'layer'])
        processes = _merge_overlay(processes, loc_proc, ['process_id'])
        tcs = _merge_overlay(tcs, loc_tcs, [
            'process_id', 'input_layer', 'input_key', 'target_layer',
            'target_key', 'output_role', 'output_stream', 'period', 'variant',
        ])

    return materials, processes, tcs


def read_full_database(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> RecoveryDatabase:
    """Read all seven canonical tables (with optional local overlay merged on top)."""
    materials, processes, tcs = read_database(db_dir=db_dir, local_db=local_db)
    rules = read_material_rules(db_dir=db_dir, local_db=local_db)
    wheel = read_metal_wheel(db_dir=db_dir, local_db=local_db)
    studies = read_studies(db_dir=db_dir, local_db=local_db)

    base_trans = _read_table_csv_or_xlsx(
        Path(db_dir), 'translations.csv', 'translations', TRANSLATION_COLUMNS)
    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc_trans = _read_table_csv_or_xlsx(
            local_path, 'translations.csv', 'translations', TRANSLATION_COLUMNS)
        translations = _merge_overlay(base_trans, loc_trans, ['scope', 'raw_name'])
    else:
        translations = base_trans

    return RecoveryDatabase(
        materials=materials,
        processes=processes,
        tcs=tcs,
        material_rules=rules,
        metal_wheel=wheel,
        translations=translations,
        studies=studies,
    )


def read_translations(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> pd.DataFrame:
    """Read `translations.csv` merged with optional local overlay."""
    base = _read_table_csv_or_xlsx(
        Path(db_dir), 'translations.csv', 'translations', TRANSLATION_COLUMNS)
    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc = _read_table_csv_or_xlsx(
            local_path, 'translations.csv', 'translations', TRANSLATION_COLUMNS)
        return _merge_overlay(base, loc, ['scope', 'raw_name'])
    return base


def translate(
    raw_name: str,
    scope: str = '',
    *,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> str:
    """
    Look up the plain-English display label for any variable/flow/resource name
    in `translations.csv` (plus optional `local_db`), falling back cleanly to
    `materials.csv` and structural humanization.
    """
    raw = _cell_text(raw_name)
    if not raw:
        return ''
    low = raw.lower()
    trans = read_translations(db_dir=db_dir, local_db=local_db)
    if not trans.empty:
        if scope:
            exact = trans[(trans['scope'] == scope) & (trans['raw_name'].str.lower() == low)]
            if not exact.empty and _cell_text(exact.iloc[0]['display_name']):
                return _cell_text(exact.iloc[0]['display_name'])
        any_scope = trans[trans['raw_name'].str.lower() == low]
        if not any_scope.empty and _cell_text(any_scope.iloc[0]['display_name']):
            return _cell_text(any_scope.iloc[0]['display_name'])

    # Fall back to exact material_rules display_name (e.g., element symbols).
    info = classify_material_detail(raw, layer=scope, db_dir=db_dir, local_db=local_db)
    return info['display_name'] or humanize_name(raw, scope=scope)


def material_priority(
    key: str,
    layer: str = '',
    *,
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> tuple[int, str, bool]:
    """
    Metals-first sort priority for `key` from `materials.csv` + `material_rules.csv`
    (with optional `local_db` overlay).
    """
    raw = _cell_text(key)
    if not raw:
        return 99, '99_unspecified_rest', False
    try:
        materials, _, _ = read_database(db_dir=db_dir, local_db=local_db)
    except FileNotFoundError:
        materials = pd.DataFrame(columns=MATERIAL_COLUMNS)
    if not materials.empty:
        low = raw.lower()
        sub = materials[materials['material_key'].str.lower() == low]
        if layer and not sub.empty:
            by_layer = sub[sub['layer'].str.lower() == layer.lower()]
            if not by_layer.empty:
                sub = by_layer
        if not sub.empty:
            first = sub.iloc[0]
            return (
                int(_to_float(first['priority_rank']) or 90),
                _cell_text(first['material_group']) or '90_non_metals_other',
                is_truthy_flag(first['is_metal']),
            )
    return classify_material(raw, layer, db_dir=db_dir, local_db=local_db)


def canonical_resource_groups(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
    *,
    metals_only: bool = True,
) -> dict[str, tuple[str, ...]]:
    """
    Build `{canonical_resource: (spelling1, spelling2, ...)}` purely from the
    database (`materials.csv` + `translations.csv` + optional `local_db`),
    ordered metals-first by `priority_rank`.

    Replaces hardcoded metal synonym dictionaries (e.g. `{'copper': ('copper', 'Cu')}`).
    """
    try:
        materials, _, _ = read_database(db_dir=db_dir, local_db=local_db)
    except FileNotFoundError:
        return {}
    if materials.empty:
        return {}

    groups: dict[str, dict] = {}
    for _, row in materials.iterrows():
        key = _cell_text(row.get('material_key', ''))
        canon = _cell_text(row.get('canonical_resource', ''))
        is_metal = is_truthy_flag(row.get('is_metal', ''))
        rank = int(_to_float(row.get('priority_rank', 90)) or 90)
        seen = _cell_text(row.get('seen_in_cases', ''))
        layer = _cell_text(row.get('layer', ''))
        if not key or not canon or canon == 'rest':
            continue
        if layer not in ('material', 'element'):
            continue
        if metals_only and not is_metal:
            continue
        # Only include case-active keys or element/material entries seen in cases,
        # plus aliases, so combine checks stay focused on active resource spellings.
        if not seen and layer == 'material':
            continue
        rec = groups.setdefault(canon, {'rank': rank, 'spellings': []})
        rec['rank'] = min(rec['rank'], rank)
        for cand in [key] + [a.strip() for a in _cell_text(row.get('aliases', '')).split(';') if a.strip()]:
            if cand not in rec['spellings']:
                rec['spellings'].append(cand)

    ordered = sorted(groups.items(), key=lambda item: (item[1]['rank'], item[0]))
    return {canon: tuple(info['spellings']) for canon, info in ordered if info['spellings']}


@dataclass
class FillReport:
    """Summary returned by `fill_case_from_db` for transparent auditing."""
    case_folder: str
    period_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    ambiguous: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unbalanced_groups: list[str] = field(default_factory=list)


def _build_alias_map(materials: pd.DataFrame) -> dict[str, str]:
    """Map lowercase material keys and aliases to their canonical `material_key`."""
    mapping: dict[str, str] = {}
    if materials.empty:
        return mapping
    for _, row in materials.iterrows():
        canonical = _cell_text(row.get('material_key', ''))
        if not canonical:
            continue
        mapping[canonical.lower()] = canonical
        for alias in _cell_text(row.get('aliases', '')).split(';'):
            alias_clean = alias.strip().lower()
            if alias_clean:
                mapping[alias_clean] = canonical
    return mapping


def _unique_candidate(candidates: pd.DataFrame) -> tuple[str, dict | None]:
    """
    Return `('match', row_dict)` if candidates agree on one (min, mode, max),
    `('none', None)` if empty, or `('ambiguous', None)` if multiple conflicting
    numeric entries exist.
    """
    if candidates.empty:
        return 'none', None
    numeric_sig = candidates[['value_min', 'value', 'value_max']].drop_duplicates()
    if len(numeric_sig) == 1:
        return 'match', candidates.iloc[0].to_dict()
    return 'ambiguous', None


def _parse_variant_query(variant: str) -> tuple[dict[str, set[str]], str]:
    """
    Parse a variant request into `(structured_clauses, bare_token)`.

    Supports:
      - `tc_set=own; sodium_route=mechanical` (selection syntax)
      - `tc_set=own|REC` (tag syntax from a case row's own `variant` column)
      - `own` (bare choice token matched against any tag dimension)
    """
    text = _cell_text(variant)
    if not text:
        return {}, ''
    if '=' in text:
        try:
            tag = case_tables.parse_tag(text)
            return {k: set(v) for k, v in tag.items()}, ''
        except case_tables.VariantError:
            pass
    return {}, text


def _variant_row_score(db_variant: str, query_clauses: dict[str, set[str]],
                       bare_token: str) -> int:
    """
    Score compatibility between a DB row's `variant` tag and the requested variant:
      - `0`: incompatible (exclude)
      - `1`: compatible via un-varianted fallback (`db_variant == ''`)
      - `2`: compatible via exact/compound tag match (preferred over fallback)
    """
    cell = _cell_text(db_variant)
    if not query_clauses and not bare_token:
        return 2 if not cell else 1
    if not cell:
        return 1

    try:
        db_tag = case_tables.parse_tag(cell)
    except case_tables.VariantError:
        # Plain text fallback comparison if an unusual tag appears.
        return 2 if cell == bare_token else 0

    if query_clauses:
        for dim, db_choices in db_tag.items():
            if dim in query_clauses:
                if not (query_clauses[dim] & db_choices):
                    return 0
            else:
                # DB row restricts a dimension not mentioned in the query: keep
                # incompatible unless the query explicitly selected it.
                return 0
        return 2

    # Bare choice token (e.g. `--variant=own`): match if ANY dimension offers it.
    if any(bare_token in choices for choices in db_tag.values()):
        return 2
    return 0


def _lookup_tc(
    db_tcs: pd.DataFrame,
    *,
    process_id: str,
    input_layer: str,
    input_key: str,
    target_layer: str,
    target_key: str,
    output_role: str,
    output_stream: str,
    period: str,
    variant: str,
) -> tuple[str, str, dict | None]:
    """
    Strict 3-level lookup cascade (never guesses across conflicting values):
      1. Exact match on process_id, input/target layer & keys, role, stream, period, variant.
      2. Process + target layer/key + role + stream (independent of component/input_key).
      3. Process + target layer/key + role (when output flow name differs across products).
    Returns `(status, match_level, row_dict_or_None)`.
    """
    base = db_tcs[
        (db_tcs['process_id'] == process_id)
        & (db_tcs['target_layer'] == target_layer)
        & (db_tcs['target_key'].str.lower() == target_key.lower())
        & (db_tcs['period'] == period)
    ]
    if base.empty:
        return 'none', '', None

    query_clauses, bare_token = _parse_variant_query(variant)
    scores = base['variant'].map(
        lambda v: _variant_row_score(v, query_clauses, bare_token)
    )
    if (scores == 2).any():
        base = base[scores == 2]
    elif (scores == 1).any():
        base = base[scores == 1]
    else:
        return 'none', '', None

    # Level 1: exact (including input_layer, input_key, role, stream)
    lvl1 = base[
        (base['input_layer'] == input_layer)
        & (base['input_key'].str.lower() == input_key.lower())
        & (base['output_stream'] == output_stream)
    ]
    if output_role:
        lvl1_role = lvl1[lvl1['output_role'] == output_role]
        if not lvl1_role.empty:
            lvl1 = lvl1_role
    st, rec = _unique_candidate(lvl1)
    if st != 'none':
        return st, 'L1_exact', rec

    # Level 2: target resource + output_stream + output_role (any parent/input_key)
    lvl2 = base[base['output_stream'] == output_stream]
    if output_role:
        lvl2_role = lvl2[lvl2['output_role'] == output_role]
        if not lvl2_role.empty:
            lvl2 = lvl2_role
    st, rec = _unique_candidate(lvl2)
    if st != 'none':
        return st, 'L2_stream', rec

    # Level 3: target resource + output_role (flow name differs across products)
    if output_role:
        lvl3 = base[base['output_role'] == output_role]
        st, rec = _unique_candidate(lvl3)
        if st != 'none':
            return st, 'L3_role', rec

    return 'none', '', None


def _case_local_db(case_folder: Path) -> Path | None:
    """Read optional `local_db` path declared in the case's `source` sheet."""
    if not case_tables.exists(str(case_folder), 'source'):
        return None
    try:
        src = case_tables.read(str(case_folder), 'source')
    except Exception:
        return None
    if not {'key', 'value'} <= set(src.columns):
        return None
    for k, v in zip(src['key'], src['value']):
        if _cell_text(k) == 'local_db' and _cell_text(v):
            return _resolve_local_db(_cell_text(v))
    return None


def _tc_dropdowns_and_widths(df: pd.DataFrame, processes: pd.DataFrame) -> tuple[dict, dict]:
    """Dropdowns and column widths for `case_tables.write_sheet()`."""
    def unique(series) -> list[str]:
        return sorted({_cell_text(v) for v in series if _cell_text(v)})

    flows = (unique(pd.concat([processes['Input_FlowID'], processes['Output_FlowID']]))
             if not processes.empty and {'Input_FlowID', 'Output_FlowID'} <= set(processes.columns)
             else unique(pd.concat([df['Input_FlowID'], df['Output_FlowID']])))
    dropdowns = {
        'Input_FlowID': flows,
        'Output_FlowID': flows,
        'Input_layer': ['product', 'component', 'material', 'element'],
        'TC_target_layer': ['component', 'material', 'element'],
        'Input_layer_key': unique(df['Input_layer_key']),
        'TC_target_key': unique(df['TC_target_key']),
    }
    if 'is_residual' in df.columns:
        dropdowns['is_residual'] = ['', '1', '0']
    if 'tc_type' in df.columns:
        dropdowns['tc_type'] = list(TC_TYPES)
    widths = {
        'Input_FlowID': 20, 'Output_FlowID': 22, 'Input_layer': 13,
        'Input_layer_key': 20, 'TC_target_layer': 16, 'TC_target_key': 18,
        'value_min': 10, 'value': 10, 'value_max': 10, 'is_residual': 11,
        'tc_type': 12,
        'process': 16, 'technology': 16, 'source': 60, 'variant': 24,
    }
    return dropdowns, widths


def fill_case_from_db(
    case_folder: str | Path,
    db_dir: str | Path = DEFAULT_DB_DIR,
    *,
    local_db: str | Path | None = None,
    overwrite: bool = False,
    include_placeholders: bool = False,
    fill_metal_wheel_zeros: bool = False,
    fill_metal_wheel_tcs: bool = False,
    variant: str = '',
    dry_run: bool = False,
) -> FillReport:
    """
    Fill blank TC rows in `<case_folder>/input_data/case.xlsx` (`TCs` and
    `TCs_improved`) from the common database (plus optional `local_db` overlay),
    preserving manual overrides, standardising column order, propagating
    `tc_type` (via DB / Metal Wheel), and keeping `case_tables.write_sheet()`
    styling and Excel dropdowns intact.

    - `fill_metal_wheel_zeros=True`: fills Ring-4 incompatible elements in a
      carrier-metal process with one loss outlet (`0.0` recovered / `1.0` loss).
    - `fill_metal_wheel_tcs=True`: fills ALL four UNEP Metal Wheel rings
      (Rings 1–4) for blank groups in carrier-linked processes using the
      literature `typical_recovery_min/mode/max` ranges in `metal_wheel.csv`,
      guaranteeing exact group sum-to-1 conservation (residual slag/dross
      complement).
    """
    folder = Path(case_folder)
    xlsx = folder / 'input_data' / 'case.xlsx'
    if not xlsx.exists():
        raise FileNotFoundError(f'No case.xlsx found at {xlsx}')

    effective_local_db = local_db if local_db is not None else _case_local_db(folder)
    materials, _, db_tcs = read_database(db_dir, local_db=effective_local_db)
    rules = read_material_rules(db_dir, local_db=effective_local_db)
    wheel = read_metal_wheel(db_dir, local_db=effective_local_db)
    if not include_placeholders and not db_tcs.empty:
        db_tcs = db_tcs[db_tcs['status'].isin(('measured', 'literature', 'estimated', 'rule_fixed'))].copy()
    alias_map = _build_alias_map(materials)

    processes = (case_tables.read(str(folder), 'processes')
                 if case_tables.exists(str(folder), 'processes')
                 else pd.DataFrame())
    edge_meta: dict[tuple[str, str], dict] = {}
    loss_count_by_inflow: dict[str, int] = {}
    if not processes.empty:
        for _, prow in processes.iterrows():
            in_flow_p = _cell_text(prow.get('Input_FlowID', ''))
            out_flow_p = _cell_text(prow.get('Output_FlowID', ''))
            role_p = _cell_text(prow.get('role', ''))
            edge_meta[(in_flow_p, out_flow_p)] = {
                'process': _cell_text(prow.get('process', '')),
                'technology': _cell_text(prow.get('technology', '')),
                'role': role_p,
                'keyed_at': _cell_text(prow.get('keyed_at', '')),
                'carrier_system': _cell_text(prow.get('carrier_system', '')),
            }
            loss_count_by_inflow[in_flow_p] = (
                loss_count_by_inflow.get(in_flow_p, 0) + int(role_p.lower() == 'loss')
            )

    report = FillReport(case_folder=str(folder))
    updated_sheets: dict[str, pd.DataFrame] = {}

    for period, sheet_name in (('current', 'TCs'), ('improved', 'TCs_improved')):
        if not case_tables.exists(str(folder), sheet_name):
            continue
        df = case_tables.read(str(folder), sheet_name).copy()
        for col in STANDARD_TC_COLUMNS:
            if col not in df.columns:
                df[col] = ''
        extra_cols = [c for c in df.columns if c not in STANDARD_TC_COLUMNS]
        df = df[STANDARD_TC_COLUMNS + extra_cols].astype(object)

        counts = {'kept': 0, 'filled_L1': 0, 'filled_L2': 0, 'filled_L3': 0,
                  'filled_metal_wheel': 0, 'ambiguous': 0, 'missing': 0}
        missing_rows: list[tuple[int, str]] = []

        for idx, row in df.iterrows():
            existing_val = _cell_text(row.get('value', ''))
            in_f = _cell_text(row.get('Input_FlowID', ''))
            out_f = _cell_text(row.get('Output_FlowID', ''))
            in_layer = _cell_text(row.get('Input_layer', ''))
            in_key_raw = _cell_text(row.get('Input_layer_key', ''))
            tgt_layer = _cell_text(row.get('TC_target_layer', ''))
            tgt_key_raw = _cell_text(row.get('TC_target_key', ''))
            in_key = alias_map.get(in_key_raw.lower(), in_key_raw)
            tgt_key = alias_map.get(tgt_key_raw.lower(), tgt_key_raw)

            meta = edge_meta.get((in_f, out_f), {})
            proc_name = _cell_text(row.get('process', '')) or meta.get('process', '')
            tech_name = _cell_text(row.get('technology', '')) or meta.get('technology', '')
            role = meta.get('role', '')
            pid = canonical_process_id(proc_name, tech_name)
            stream = canonical_stream_name(out_f, role)

            if existing_val and not overwrite:
                # Populate blank `tc_type` cells without altering filled numbers.
                if 'tc_type' in df.columns and not _cell_text(row.get('tc_type', '')):
                    df.at[idx, 'tc_type'] = infer_tc_type(
                        role, tgt_key, tgt_layer, stream,
                        process=proc_name, technology=tech_name,
                        carrier_system=meta.get('carrier_system', ''),
                        keyed_at=meta.get('keyed_at', '') or tgt_layer,
                        metal_wheel=wheel, rules=rules,
                    )
                counts['kept'] += 1
                continue

            # Prefer explicit row variant tag when present alongside CLI variant.
            row_tag = _cell_text(row.get('variant', ''))
            row_variant = row_tag or variant

            status, level, matched = _lookup_tc(
                db_tcs,
                process_id=pid,
                input_layer=in_layer,
                input_key=in_key,
                target_layer=tgt_layer,
                target_key=tgt_key,
                output_role=role,
                output_stream=stream,
                period=period,
                variant=row_variant,
            )

            label = f'{sheet_name}: {in_f}->{out_f} ({proc_name}/{tech_name}, {tgt_key})'
            if status == 'match' and matched is not None:
                df.at[idx, 'value_min'] = matched['value_min']
                df.at[idx, 'value'] = matched['value']
                df.at[idx, 'value_max'] = matched['value_max']
                df.at[idx, 'process'] = proc_name
                df.at[idx, 'technology'] = tech_name
                if 'is_residual' in df.columns and _cell_text(matched.get('is_residual', '')):
                    df.at[idx, 'is_residual'] = '1' if is_truthy_flag(matched['is_residual']) else ''
                if 'tc_type' in df.columns:
                    df.at[idx, 'tc_type'] = infer_tc_type(
                        role, tgt_key, tgt_layer, stream,
                        explicit_tc_type=_cell_text(matched.get('tc_type', '')),
                        process=proc_name, technology=tech_name,
                        carrier_system=meta.get('carrier_system', ''),
                        keyed_at=meta.get('keyed_at', '') or tgt_layer,
                        metal_wheel=wheel, rules=rules,
                    )
                db_src = _cell_text(matched.get('source', ''))
                tc_id = _cell_text(matched.get('tc_id', ''))
                df.at[idx, 'source'] = f'[{tc_id}] {db_src}' if tc_id and db_src else (tc_id or db_src)
                counts[f'filled_{level.split("_")[0]}'] += 1
            elif status == 'ambiguous':
                counts['ambiguous'] += 1
                report.ambiguous.append(label)
            else:
                missing_rows.append((idx, label))

        # Second pass: Metal Wheel quantitative partitioning for remaining blank
        # groups (Rings 1-4 when `fill_metal_wheel_tcs=True`, or Ring-4 zeros
        # only when `fill_metal_wheel_zeros=True`). Group-level assignment keeps
        # exact sum-to-1 conservation by construction.
        mw_filled_indices: set[int] = set()
        if missing_rows and (fill_metal_wheel_tcs or fill_metal_wheel_zeros):
            group_cols_mw = ['Input_FlowID', 'Input_layer', 'Input_layer_key',
                             'TC_target_layer', 'TC_target_key']
            if 'variant' in df.columns:
                group_cols_mw = group_cols_mw + ['variant']
            missing_idx_set = {idx for idx, _ in missing_rows}
            for _, gidx in df.groupby(group_cols_mw, dropna=False).groups.items():
                g_indices = list(gidx)
                # Only fill a group when every row in the group is blank (or
                # being overwritten) so partial manual groups are never disturbed.
                if not all(i in missing_idx_set for i in g_indices):
                    continue
                first_row = df.loc[g_indices[0]]
                in_f = _cell_text(first_row.get('Input_FlowID', ''))
                tgt_layer = _cell_text(first_row.get('TC_target_layer', ''))
                tgt_key_raw = _cell_text(first_row.get('TC_target_key', ''))
                tgt_key = alias_map.get(tgt_key_raw.lower(), tgt_key_raw)
                if tgt_key.lower() == 'rest':
                    continue
                first_meta = edge_meta.get((in_f, _cell_text(first_row.get('Output_FlowID', ''))), {})
                proc_name = _cell_text(first_row.get('process', '')) or first_meta.get('process', '')
                tech_name = _cell_text(first_row.get('technology', '')) or first_meta.get('technology', '')
                explicit_cs = ''
                outputs_spec: list[dict] = []
                for gi in g_indices:
                    r_g = df.loc[gi]
                    oflow = _cell_text(r_g.get('Output_FlowID', ''))
                    m_g = edge_meta.get((in_f, oflow), {})
                    if not explicit_cs and m_g.get('carrier_system'):
                        explicit_cs = m_g['carrier_system']
                    r_role = m_g.get('role', '')
                    outputs_spec.append({
                        'output_flow': oflow,
                        'role': r_role,
                        'output_stream': canonical_stream_name(oflow, r_role),
                    })
                csys = infer_carrier_system(
                    proc_name, tech_name,
                    keyed_at=first_meta.get('keyed_at', '') or tgt_layer,
                    explicit_carrier=explicit_cs, rules=rules, metal_wheel=wheel,
                )
                if not csys:
                    continue
                part = metal_wheel_group_partition(
                    csys, tgt_key, tgt_layer, outputs_spec,
                    process=proc_name, technology=tech_name,
                    keyed_at=first_meta.get('keyed_at', '') or tgt_layer,
                    include_rings_1_to_3=bool(fill_metal_wheel_tcs),
                    use_residual_label=('is_residual' in df.columns),
                    metal_wheel=wheel, rules=rules,
                )
                if part is None:
                    continue
                for gi in g_indices:
                    oflow = _cell_text(df.at[gi, 'Output_FlowID'])
                    spec = part.get(oflow)
                    if spec is None:
                        continue
                    df.at[gi, 'value'] = spec['value']
                    df.at[gi, 'value_min'] = spec['value_min']
                    df.at[gi, 'value_max'] = spec['value_max']
                    df.at[gi, 'process'] = proc_name
                    df.at[gi, 'technology'] = tech_name
                    if 'tc_type' in df.columns:
                        df.at[gi, 'tc_type'] = spec['tc_type']
                    if 'is_residual' in df.columns:
                        df.at[gi, 'is_residual'] = spec['is_residual']
                    if 'source_origin' in df.columns:
                        df.at[gi, 'source_origin'] = spec['source_origin']
                    if 'estimation_method' in df.columns:
                        df.at[gi, 'estimation_method'] = spec['estimation_method']
                    df.at[gi, 'source'] = spec['source']
                    mw_filled_indices.add(gi)
                    counts['filled_metal_wheel'] += 1

        for idx, label in missing_rows:
            if idx not in mw_filled_indices:
                counts['missing'] += 1
                report.missing.append(label)

        # Check group sum-to-1 on filled numeric groups (tolerance 1e-6).
        group_cols = ['Input_FlowID', 'Input_layer', 'Input_layer_key', 'TC_target_layer', 'TC_target_key']
        if 'variant' in df.columns:
            group_cols = group_cols + ['variant']
        vals = pd.to_numeric(df['value'], errors='coerce')
        for gkey, gidx in df.groupby(group_cols, dropna=False).groups.items():
            sub_vals = vals.loc[gidx]
            if sub_vals.notna().all() and len(sub_vals):
                total = float(sub_vals.sum())
                if abs(total - 1.0) > 1e-6:
                    report.unbalanced_groups.append(
                        f'{sheet_name}: {" / ".join(str(x) for x in gkey if x)} sums to {total:.6f}'
                    )

        report.period_counts[sheet_name] = counts
        updated_sheets[sheet_name] = df

    if not dry_run and updated_sheets:
        from src.sampling import AUTO_BOUND_LABEL, is_auto_bound
        num_cols = {'value_min', 'value', 'value_max'}
        for sheet_name, df in updated_sheets.items():
            out_df = df.copy()
            for col in num_cols:
                if col in out_df.columns:
                    def _fmt_num_or_auto(v, _col=col):
                        if _col in ('value_min', 'value_max') and is_auto_bound(v):
                            return AUTO_BOUND_LABEL
                        f = _to_float(v)
                        return '' if f is None else f
                    out_df[col] = out_df[col].map(_fmt_num_or_auto)
            dropdowns, widths = _tc_dropdowns_and_widths(out_df, processes)
            case_tables.write_sheet(
                str(folder), sheet_name, out_df,
                dropdowns=dropdowns, widths=widths,
            )

    return report
