"""
src/alloy_elements.py
=====================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Data-driven alloy-to-element composition library and element-level UNEP (2013)
Metal Wheel evaluator.

ZERO HARDCODING PRINCIPLE
-------------------------
No product names, alloy lists, or elemental percentages are hardcoded in Python.
All standard alloy elemental compositions live in `data/database/alloy_compositions.csv`
(harvested read-only from `../RAWCLICMaterials/` EN/ISO/AA reference workbooks,
with optional local overrides in `data/raw/database_local/alloy_compositions.csv`).

When a study's inflows/TCs already reach Layer 4 (`element`), element-level Metal
Wheel results read those simulated draws directly. When a study stops at Layer 3
(`material` / alloy grades), each entering alloy stream at a carrier-linked
metallurgical process is expanded to its constituent elements via
`alloy_compositions.csv` and propagated per Monte Carlo draw (`PCG64DXSM`) through
its carrier system's UNEP Metal Wheel Rings 1–4 partitioning (`metal_wheel.csv`).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import zlib

import numpy as np
import pandas as pd

from src.recovery_db import (
    DEFAULT_DB_DIR,
    DEFAULT_RAWCLIC_MATERIALS,
    METAL_WHEEL_RING_LABELS,
    _cell_text,
    _merge_overlay,
    _read_table_csv_or_xlsx,
    _resolve_local_db,
    _to_float,
    classify_material_detail,
    lookup_metal_wheel,
    metal_wheel_split_ranges,
    metal_wheel_typical_range,
    read_material_rules,
    read_metal_wheel,
    translate,
)

ALLOY_COMP_COLUMNS = [
    'material_key', 'element', 'share_min', 'share_mode', 'share_max', 'source',
]

# Standard periodic-table symbols recognised when harvesting RAWCLICMaterials sheets.
CHEMICAL_ELEMENTS: frozenset[str] = frozenset({
    'H', 'Li', 'Be', 'B', 'C', 'N', 'O', 'F', 'Na', 'Mg', 'Al', 'Si', 'P', 'S',
    'Cl', 'K', 'Ca', 'Sc', 'Ti', 'V', 'Cr', 'Mn', 'Fe', 'Co', 'Ni', 'Cu', 'Zn',
    'Ga', 'Ge', 'As', 'Se', 'Br', 'Sr', 'Y', 'Zr', 'Nb', 'Mo', 'Ru', 'Rh', 'Pd',
    'Ag', 'Cd', 'In', 'Sn', 'Sb', 'Te', 'Ba', 'La', 'Ce', 'Pr', 'Nd', 'Sm', 'Eu',
    'Gd', 'Tb', 'Dy', 'Ho', 'Er', 'Tm', 'Yb', 'Lu', 'Hf', 'Ta', 'W', 'Re', 'Os',
    'Ir', 'Pt', 'Au', 'Hg', 'Tl', 'Pb', 'Bi',
})
_ELEM_BY_LOWER: dict[str, str] = {e.lower(): e for e in CHEMICAL_ELEMENTS}
_COL_RE = re.compile(r'^([A-Z][a-z]?)(?:\s+(?:Low|High|min\.?|max\.?)\b.*)?$')


def _parse_comp_cell(value) -> tuple[float | None, bool]:
    """Return `(numeric_value, is_balance_marker)` for a RAWCLICMaterials cell."""
    if pd.isna(value):
        return None, False
    s = str(value).strip()
    if not s or s.lower() in ('-', 'n/a', 'nan', 'none'):
        return None, False
    if any(tok in s.lower() for tok in ('bal', 'rem')):
        return None, True
    s = s.replace(',', '.').lstrip('<≤>≥~').strip()
    if '-' in s and not s.startswith('-'):
        parts = [p.strip() for p in s.split('-') if p.strip()]
        try:
            vals = [float(p) for p in parts]
            return sum(vals) / len(vals), False
        except ValueError:
            return None, False
    try:
        return float(s), False
    except ValueError:
        return None, False


def _base_element_for_workbook(filename: str) -> str:
    low = filename.lower()
    if 'fealloy' in low:
        return 'Fe'
    if 'alalloy' in low:
        return 'Al'
    if 'cualloy' in low:
        return 'Cu'
    if 'mgalloy' in low:
        return 'Mg'
    return ''


def harvest_alloy_compositions(
    rawclic_materials_dir: str | Path | None = DEFAULT_RAWCLIC_MATERIALS,
    *,
    min_mode_share: float = 1e-4,
) -> pd.DataFrame:
    """
    Extract normalized elemental mass fractions (`share_min`, `share_mode`,
    `share_max`, summing to 1.0 per `material_key`) from read-only
    `../RAWCLICMaterials/MaterialElement*.xlsx` Low/High sheets.
    """
    if rawclic_materials_dir is None:
        return pd.DataFrame(columns=ALLOY_COMP_COLUMNS)
    mdir = Path(rawclic_materials_dir)
    if not mdir.is_dir():
        return pd.DataFrame(columns=ALLOY_COMP_COLUMNS)

    grade_rows: dict[str, tuple[str, dict[str, tuple[float, float, float]], str]] = {}
    family_acc: dict[str, tuple[str, list[dict[str, tuple[float, float, float]]], str]] = {}

    for fp in sorted(mdir.glob('MaterialElement*.xlsx')):
        if fp.name.startswith('~'):
            continue
        try:
            xl = pd.ExcelFile(fp)
        except Exception:
            continue
        lows = {s[:-3]: s for s in xl.sheet_names if s.endswith('Low')}
        highs = {s[:-4]: s for s in xl.sheet_names if s.endswith('High')}
        base_el = _base_element_for_workbook(fp.name)
        is_pcb = 'pcb' in fp.name.lower()
        is_mag = 'magnet' in fp.name.lower()

        for stem, sh_lo in lows.items():
            sh_hi = highs.get(stem)
            if not sh_hi:
                continue
            try:
                d_lo = pd.read_excel(fp, sheet_name=sh_lo)
                d_hi = pd.read_excel(fp, sheet_name=sh_hi)
            except Exception:
                continue
            if d_lo.empty or len(d_lo) != len(d_hi):
                continue

            el_lo: dict[str, str] = {}
            el_hi: dict[str, str] = {}
            for col in d_lo.columns:
                m = _COL_RE.match(str(col).strip())
                if m and m.group(1) in CHEMICAL_ELEMENTS:
                    el_lo[m.group(1)] = col
            for col in d_hi.columns:
                m = _COL_RE.match(str(col).strip())
                if m and m.group(1) in CHEMICAL_ELEMENTS:
                    el_hi[m.group(1)] = col
            common_els = sorted(set(el_lo) | set(el_hi))
            if not common_els:
                continue

            # Auto-detect 0-1 fractions (permanent magnets) vs wt% (0-100).
            sample_vals: list[float] = []
            for el in common_els:
                col = el_hi.get(el) or el_lo.get(el)
                for v in d_hi[col].head(10):
                    num, _ = _parse_comp_cell(v)
                    if num is not None and num > 0:
                        sample_vals.append(num)
            scale = 1.0 if (is_mag and max(sample_vals, default=0.0) <= 1.05) else 0.01

            lvl_cols = [
                c for c in ('materialKeyLevel5', 'materialKeyLevel4',
                            'materialKeyLevel3', 'materialKeyLevel2')
                if c in d_lo.columns
            ]
            if not lvl_cols:
                continue

            src_tag = f'{fp.name}:{stem.rstrip("_")}'
            for i in range(len(d_lo)):
                r_lo = d_lo.iloc[i]
                r_hi = d_hi.iloc[i]
                deep_key = ''
                fam_keys: list[str] = []
                for lc in lvl_cols:
                    v = _cell_text(r_lo.get(lc, ''))
                    if v and v.lower() != 'nan':
                        if not deep_key:
                            deep_key = v
                        else:
                            fam_keys.append(v)
                if not deep_key:
                    continue

                comp: dict[str, tuple[float, float, float]] = {}
                bal_el = base_el
                for el in common_els:
                    v_lo, b_lo = _parse_comp_cell(r_lo[el_lo[el]]) if el in el_lo else (None, False)
                    v_hi, b_hi = _parse_comp_cell(r_hi[el_hi[el]]) if el in el_hi else (None, False)
                    if b_lo or b_hi:
                        bal_el = el
                        continue
                    if v_lo is None and v_hi is None:
                        continue
                    lo = max(0.0, (v_lo or 0.0) * scale)
                    hi = max(0.0, (v_hi if v_hi is not None else (v_lo or 0.0)) * scale)
                    if lo > hi:
                        lo, hi = hi, lo
                    if hi <= 1e-7:
                        continue
                    if el == base_el and lo < 0.01 and hi >= 0.95:
                        bal_el = el
                        continue
                    comp[el] = (lo, 0.5 * (lo + hi), hi)

                other_mode = sum(v[1] for el, v in comp.items() if el != bal_el)
                if bal_el and not is_pcb:
                    rem_mode = max(0.0, 1.0 - other_mode)
                    other_min = sum(v[0] for el, v in comp.items() if el != bal_el)
                    other_max = sum(v[2] for el, v in comp.items() if el != bal_el)
                    rem_lo = max(0.0, 1.0 - other_max)
                    rem_hi = min(1.0, max(rem_mode, 1.0 - other_min))
                    if bal_el not in comp or abs(other_mode + comp[bal_el][1] - 1.0) > 0.02:
                        comp[bal_el] = (rem_lo, rem_mode, rem_hi)
                elif is_pcb and other_mode < 0.999:
                    comp['rest'] = (
                        max(0.0, 1.0 - sum(v[2] for v in comp.values())),
                        max(0.0, 1.0 - other_mode),
                        min(1.0, 1.0 - sum(v[0] for v in comp.values())),
                    )

                # Fold ultra-trace elements (< min_mode_share) into balance/largest element.
                if min_mode_share > 0 and len(comp) > 1:
                    keep = {e: v for e, v in comp.items() if v[1] >= min_mode_share}
                    if keep:
                        comp = keep

                tot_m = sum(v[1] for v in comp.values())
                if tot_m <= 1e-6:
                    continue
                norm = {
                    el: (
                        min(1.0, v[0] / tot_m),
                        v[1] / tot_m,
                        min(1.0, v[2] / tot_m),
                    )
                    for el, v in comp.items()
                }
                kl = deep_key.lower()
                if kl not in grade_rows:
                    grade_rows[kl] = (deep_key, norm, src_tag)
                for fk in fam_keys:
                    fl = fk.lower()
                    if fl not in family_acc:
                        family_acc[fl] = (fk, [], f'{fp.name}:family')
                    family_acc[fl][1].append(norm)

    # Assemble output rows: exact grades first, then family averages where not already a grade.
    out_rows: list[dict] = []

    def _emit(mat_key: str, comp: dict[str, tuple[float, float, float]], src: str) -> None:
        items = sorted(comp.items(), key=lambda kv: (-kv[1][1], kv[0]))
        for el, (lo, md, hi) in items:
            if md < min_mode_share:
                continue
            lo = max(0.0, min(lo, md))
            hi = min(1.0, max(hi, md))
            out_rows.append({
                'material_key': mat_key,
                'element': el,
                'share_min': f'{lo:.6f}',
                'share_mode': f'{md:.6f}',
                'share_max': f'{hi:.6f}',
                'source': src,
            })

    for _, (mkey, comp, src) in sorted(grade_rows.items(), key=lambda kv: kv[1][0].lower()):
        _emit(mkey, comp, src)

    for fl, (fkey, clist, src) in sorted(family_acc.items(), key=lambda kv: kv[1][0].lower()):
        if fl in grade_rows or not clist:
            continue
        n = float(len(clist))
        all_e = sorted({e for d in clist for e in d})
        avg: dict[str, tuple[float, float, float]] = {}
        for el in all_e:
            lo = sum(d.get(el, (0.0, 0.0, 0.0))[0] for d in clist) / n
            md = sum(d.get(el, (0.0, 0.0, 0.0))[1] for d in clist) / n
            hi = sum(d.get(el, (0.0, 0.0, 0.0))[2] for d in clist) / n
            if md >= min_mode_share:
                avg[el] = (lo, md, hi)
        tot = sum(v[1] for v in avg.values())
        if tot > 1e-6:
            avg = {e: (v[0] / tot, v[1] / tot, min(1.0, v[2] / tot)) for e, v in avg.items()}
            _emit(fkey, avg, f'{src} (n={len(clist)})')

    return pd.DataFrame(out_rows, columns=ALLOY_COMP_COLUMNS)


def read_alloy_compositions(
    db_dir: str | Path = DEFAULT_DB_DIR,
    local_db: str | Path | None = None,
) -> pd.DataFrame:
    """Read `alloy_compositions.csv` (public base + optional gitignored `local_db` overlay)."""
    base_path = Path(db_dir)
    base = _read_table_csv_or_xlsx(
        base_path, 'alloy_compositions.csv', 'alloy_compositions', ALLOY_COMP_COLUMNS)
    if base.empty and base_path.resolve() != DEFAULT_DB_DIR.resolve():
        base = _read_table_csv_or_xlsx(
            DEFAULT_DB_DIR, 'alloy_compositions.csv', 'alloy_compositions', ALLOY_COMP_COLUMNS)
    local_path = _resolve_local_db(local_db)
    if local_path is not None:
        loc = _read_table_csv_or_xlsx(
            local_path, 'alloy_compositions.csv', 'alloy_compositions', ALLOY_COMP_COLUMNS)
        if not loc.empty:
            return _merge_overlay(base, loc, ['material_key', 'element'])
    return base.reset_index(drop=True)


def _index_alloy_compositions(df: pd.DataFrame) -> dict[str, dict[str, tuple[float, float, float]]]:
    """Index `material_key.lower() -> {element: (share_min, share_mode, share_max)}`."""
    idx: dict[str, dict[str, tuple[float, float, float]]] = {}
    if df is None or df.empty:
        return idx
    for r in df.itertuples(index=False):
        mk = _cell_text(r.material_key).lower()
        el = _cell_text(r.element)
        md = _to_float(r.share_mode)
        if not mk or not el or md is None or md <= 0.0:
            continue
        lo = _to_float(r.share_min)
        hi = _to_float(r.share_max)
        lo_f = md if lo is None else max(0.0, min(lo, md))
        hi_f = md if hi is None else min(1.0, max(hi, md))
        idx.setdefault(mk, {})[el] = (lo_f, float(md), hi_f)
    # Normalise each alloy's mode shares to exact 1.0.
    for mk, comp in idx.items():
        tot = sum(v[1] for v in comp.values())
        if tot > 0 and abs(tot - 1.0) > 1e-9:
            idx[mk] = {e: (v[0] / tot, v[1] / tot, min(1.0, v[2] / tot)) for e, v in comp.items()}
    return idx


def lookup_alloy_elements(
    material_key: str,
    alloy_index: dict[str, dict[str, tuple[float, float, float]]],
    *,
    carrier_system: str = '',
    wheel: pd.DataFrame | None = None,
    rules: pd.DataFrame | None = None,
) -> tuple[dict[str, tuple[float, float, float]], bool]:
    """
    Resolve `material_key` to `{element: (min, mode, max)}` mass fractions.

    Returns `(composition_dict, expanded_from_alloy)`:
      - Exact chemical element symbol -> `{Symbol: (1, 1, 1)}, False`
      - Match in `alloy_compositions.csv` -> normalized element dict, `True`
      - Fallback via `material_rules.csv` + `metal_wheel.csv` -> carrier element
        or `rest`, `False`
    """
    key = _cell_text(material_key)
    if not key or key.lower() == 'rest':
        return {'rest': (1.0, 1.0, 1.0)}, False

    # 1. Already an exact element symbol (Layer 4).
    if key.lower() in _ELEM_BY_LOWER:
        return {_ELEM_BY_LOWER[key.lower()]: (1.0, 1.0, 1.0)}, False

    # 2. Direct match in alloy_compositions.csv (or stripping trailing numeric suffix).
    kl = key.lower()
    hit = alloy_index.get(kl)
    if hit:
        return hit, True
    stripped_kl = re.sub(r'[\s_-]*\d+$', '', kl).strip()
    if stripped_kl and stripped_kl != kl and stripped_kl in alloy_index:
        return alloy_index[stripped_kl], True

    # 2b. Data-driven family fallback inside alloy_compositions.csv using material_rules.csv.
    eff_rules = rules
    if eff_rules is None and alloy_index:
        try:
            eff_rules = read_material_rules()
        except Exception:
            eff_rules = None
    if eff_rules is not None and alloy_index:
        info = classify_material_detail(key, 'material', rules=eff_rules)
        canon = str(info.get('canonical_resource', '')).lower()
        family_candidates: tuple[str, ...] = ()
        if canon in ('rare_earth', 'magnet') or 'rareearth' in kl or 'ndfeb' in kl:
            family_candidates = ('magnetalloysndfeb', 'sinteredndfeb')
        elif canon == 'copper':
            if 'bronze' in kl:
                family_candidates = ('wroughtcusnbronze', 'castcusnbronze', 'purecu')
            else:
                family_candidates = ('purecu', 'wroughtcusnbronze')
        elif canon == 'steel':
            family_candidates = ('steelandsteelalloys', 'carbonsteel')
        elif canon == 'aluminium':
            family_candidates = ('castal', 'wrought5000')
        for cand in family_candidates:
            if cand in alloy_index:
                return alloy_index[cand], True

    # 3. Canonical resource fallback -> base element (e.g. generic steel -> Fe).
    if eff_rules is not None and wheel is not None and carrier_system:
        mw = lookup_metal_wheel(carrier_system, key, 'material', metal_wheel=wheel, rules=eff_rules)
        if mw is not None and _cell_text(mw.get('element', '')):
            return {_cell_text(mw['element']): (1.0, 1.0, 1.0)}, False
    if eff_rules is not None:
        info = classify_material_detail(key, 'material', rules=eff_rules)
        canon = str(info.get('canonical_resource', '')).lower()
        if wheel is not None and canon:
            sub = wheel[wheel['carrier_resource'].str.lower() == canon]
            r1 = sub[sub['wheel_ring'].astype(str).str.startswith('1_')]
            if not r1.empty:
                return {_cell_text(r1.iloc[0]['element']): (1.0, 1.0, 1.0)}, False
    return {'rest': (1.0, 1.0, 1.0)}, False


def top_alloy_elements(
    material_key: str,
    alloy_index: dict[str, dict[str, tuple[float, float, float]]],
    *,
    rules: pd.DataFrame | None = None,
    wheel: pd.DataFrame | None = None,
    min_share: float = 0.001,
    max_elements: int = 5,
) -> list[str]:
    """
    Return the top constituent chemical element symbols (`share_mode >= min_share`,
    excluding `'rest'`, sorted by descending mass fraction) for `material_key`.

    Returns `[]` for non-metallic streams without elemental metal breakdown
    (e.g. refrigerants or unspecified `rest`).
    """
    comp, _ = lookup_alloy_elements(
        material_key, alloy_index, rules=rules, wheel=wheel,
    )
    items = [
        (el, vals[1]) for el, vals in comp.items()
        if el.lower() != 'rest' and vals[1] > 0.0
    ]
    if not items:
        return []
    items.sort(key=lambda kv: (-kv[1], kv[0]))
    major = [el for el, share in items if share >= min_share]
    if not major:
        major = [items[0][0]]
    return major[:max_elements]


def aggregate_bar_elements(
    resource_masses: dict[str, float],
    alloy_index: dict[str, dict[str, tuple[float, float, float]]],
    *,
    rules: pd.DataFrame | None = None,
    wheel: pd.DataFrame | None = None,
    min_share: float = 0.001,
    max_elements: int = 6,
) -> list[tuple[str, float]]:
    """
    Mass-weighted constituent chemical elements across a set of entering
    `{material_key: mass}` streams (excluding `'rest'`), returning
    `[(element_symbol, mass_fraction), ...]` sorted descending for elements
    above `min_share`.
    """
    elem_mass: dict[str, float] = {}
    for mat_key, mass_val in (resource_masses or {}).items():
        if not mat_key or str(mat_key).strip().lower() == 'rest' or mass_val <= 1e-12:
            continue
        comp, _ = lookup_alloy_elements(
            mat_key, alloy_index, rules=rules, wheel=wheel,
        )
        for el, vals in comp.items():
            if el.lower() == 'rest' or vals[1] <= 0.0:
                continue
            elem_mass[el] = elem_mass.get(el, 0.0) + float(mass_val) * float(vals[1])
    total = sum(elem_mass.values())
    if total <= 1e-12:
        return []
    ranked = sorted(
        ((el, m / total) for el, m in elem_mass.items()),
        key=lambda kv: (-kv[1], kv[0]),
    )
    major = [(el, sh) for el, sh in ranked if sh >= min_share]
    if not major:
        major = [ranked[0]]
    return major[:max_elements]


def _sample_triangular(rng: np.random.Generator, lo: float, md: float, hi: float, n: int) -> np.ndarray:
    """Vectorized triangular sampler safe when lo == hi."""
    if hi <= lo + 1e-12:
        return np.full(n, md, dtype=np.float64)
    return rng.triangular(lo, md, hi, size=n).astype(np.float64)


def _ring_num(ring_raw: str) -> int:
    r = _cell_text(ring_raw)
    if r.startswith('1_'):
        return 1
    if r.startswith('2_'):
        return 2
    if r.startswith('3_'):
        return 3
    return 4


@dataclass
class ElementWheelResult:
    """Element-level UNEP Metal Wheel evaluation across all active carrier systems."""
    year: str
    records: list[dict]
    has_alloy_expansion: bool

    def dataframe(self) -> pd.DataFrame:
        cols = [
            'Year', 'carrier system', 'process', 'element', 'wheel ring',
            'fate phase', 'tc type', 'tramp risk', 'basis', 'source alloys',
            'input mass', 'separately recovered', 'retained in alloy',
            'byproduct recovered', 'total circular', 'lost',
            'circular p2.5', 'circular p97.5', 'lost p2.5', 'lost p97.5',
            'effective circular %', 'mw typical %', 'mw status',
            'side stream', 'loss sink',
        ]
        if not self.records:
            return pd.DataFrame(columns=cols)
        rows = []
        for rec in self.records:
            rows.append({
                'Year': rec['year'],
                'carrier system': rec['carrier_system'],
                'process': rec['process'],
                'element': rec['element'],
                'wheel ring': rec['wheel_ring_label'],
                'fate phase': rec['fate_phase'],
                'tc type': rec['tc_type'],
                'tramp risk': rec['tramp_risk'],
                'basis': rec['basis'],
                'source alloys': '; '.join(sorted(rec['source_alloys'])),
                'input mass': rec['in_mean'],
                'separately recovered': rec['sep_rec_mean'],
                'retained in alloy': rec['ret_mean'],
                'byproduct recovered': rec['byproduct_mean'],
                'total circular': rec['circ_mean'],
                'lost': rec['lost_mean'],
                'circular p2.5': rec['circ_p2_5'],
                'circular p97.5': rec['circ_p97_5'],
                'lost p2.5': rec['lost_p2_5'],
                'lost p97.5': rec['lost_p97_5'],
                'effective circular %': rec['circ_pct'],
                'mw typical %': rec['mw_typical_pct'],
                'mw status': rec['mw_status'],
                'side stream': rec.get('side_stream', ''),
                'loss sink': rec.get('loss_sink', ''),
            })
        return pd.DataFrame(rows, columns=cols)


def evaluate_metal_wheel_elements(
    run,
    case: str,
    *,
    year: str | None = None,
    seed: int = 0,
    db_dir: str | Path = DEFAULT_DB_DIR,
) -> ElementWheelResult:
    """
    Evaluate every active carrier-system metallurgical stage in `run` at
    **element level** (exact per-draw Monte Carlo statistics):

      - Resources already resolved at Layer 4 (`element`) use their exact
        simulated draws from `run.values`.
      - Alloy resources at Layer 3 (`material`) are expanded via
        `alloy_compositions.csv` (EN/ISO/AA compositions from RAWCLICMaterials)
        and partitioned per draw through their carrier system's UNEP Metal Wheel
        Rings 1–4 distributions (`metal_wheel.csv`). Ring-1 carrier elements use
        the alloy's exact simulated smelter transfer ratio so alloy-level and
        element-level carrier yields match seamlessly.
    """
    from src.report import (
        _carrier_edges,
        _case_local_db,
        _leaf_rows,
        _resolve_tc_type_map,
        _tc_type_for_row,
        resource_of,
    )

    keys = getattr(run, 'keys', None)
    vals = getattr(run, 'values', None)
    if keys is None or keys.empty or vals is None or vals.size == 0:
        return ElementWheelResult(year='', records=[], has_alloy_expansion=False)

    local_db = _case_local_db(case)
    tc_type_map, flow_meta, wheel, rules = _resolve_tc_type_map(
        run.tcs, case, local_db=local_db,
    )
    edges = _carrier_edges(run.tcs, case, wheel, rules, local_db=local_db)
    if not edges or wheel.empty:
        return ElementWheelResult(year='', records=[], has_alloy_expansion=False)

    has_year = 'Year' in keys.columns and (keys['Year'].fillna('').astype(str) != '').any()
    if has_year:
        years = sorted({str(y) for y in keys['Year'].unique() if str(y).strip()})
        target_year = str(year) if year is not None and str(year) in years else years[-1]
        yr_mask = keys['Year'].astype(str).to_numpy() == target_year
    else:
        target_year = ''
        yr_mask = np.ones(len(keys), dtype=bool)

    rel_flows = {e['input_flow'] for e in edges} | {e['output_flow'] for e in edges}
    sub_mask = yr_mask & keys['Stock/Flow ID'].isin(rel_flows).to_numpy()
    if not sub_mask.any():
        return ElementWheelResult(year=target_year, records=[], has_alloy_expansion=False)

    pos_idx = np.flatnonzero(sub_mask)
    sub_df = keys.iloc[pos_idx].copy()
    sub_df['__pos'] = pos_idx
    leaves = _leaf_rows(sub_df)
    if leaves.empty:
        return ElementWheelResult(year=target_year, records=[], has_alloy_expansion=False)
    leaves['__res'] = resource_of(leaves)
    leaves = leaves[(leaves['__res'] != '') & (leaves['__res'].str.lower() != 'rest')].copy()
    if leaves.empty:
        return ElementWheelResult(year=target_year, records=[], has_alloy_expansion=False)

    n_draws = vals.shape[1]
    # Per-draw sum for every `(flow, resource)` present in target_year.
    flow_res_draws: dict[tuple[str, str], np.ndarray] = {}
    for (fid, res), grp in leaves.groupby(['Stock/Flow ID', '__res'], sort=False):
        arr = vals[grp['__pos'].to_numpy(dtype=int)].sum(axis=0).astype(np.float64)
        if float(arr.mean()) > 1e-12:
            flow_res_draws[(str(fid), str(res))] = arr

    alloy_df = read_alloy_compositions(db_dir=db_dir, local_db=local_db)
    alloy_index = _index_alloy_compositions(alloy_df)

    # Group carrier edges per carrier_system.
    by_carrier: dict[str, dict] = {}
    for e in edges:
        csys = e['carrier_system']
        b = by_carrier.setdefault(csys, {
            'in_flows': set(), 'rec_flows': set(), 'loss_flows': set(), 'procs': [],
        })
        b['in_flows'].add(e['input_flow'])
        if e['role'] == 'recovered':
            b['rec_flows'].add(e['output_flow'])
        else:
            b['loss_flows'].add(e['output_flow'])
        plbl = translate(e['process'], scope='process', local_db=local_db) if e['process'] else ''
        if plbl and plbl not in b['procs']:
            b['procs'].append(plbl)

    has_expansion = False
    records: list[dict] = []

    for csys in sorted(by_carrier):
        meta = by_carrier[csys]
        proc_name = meta['procs'][0] if meta['procs'] else csys

        # Identify which recovered flows are dedicated byproduct streams (for Ring 3).
        rec_stream_tokens: dict[str, set[str]] = {
            rf: set(re.split(r'[^a-z0-9]+', rf.lower())) for rf in meta['rec_flows']
        }

        # Entering draws per resource across this carrier's input flows.
        entering: dict[str, np.ndarray] = {}
        for in_f in meta['in_flows']:
            for (fk, rk), arr in flow_res_draws.items():
                if fk == in_f:
                    entering[rk] = entering.get(rk, np.zeros(n_draws)) + arr

        # Accumulators per element inside this carrier system.
        el_acc: dict[str, dict] = {}

        def _get_el(el_sym: str) -> dict:
            if el_sym not in el_acc:
                el_acc[el_sym] = {
                    'in': np.zeros(n_draws, dtype=np.float64),
                    'sep_rec': np.zeros(n_draws, dtype=np.float64),
                    'ret': np.zeros(n_draws, dtype=np.float64),
                    'byproduct': np.zeros(n_draws, dtype=np.float64),
                    'lost': np.zeros(n_draws, dtype=np.float64),
                    'alloys': set(),
                    'basis': set(),
                }
            return el_acc[el_sym]

        for res, in_arr in entering.items():
            if float(in_arr.mean()) <= 1e-12:
                continue
            # Check exact simulated recovered / retained / lost draws for `res`.
            sep_arr = np.zeros(n_draws, dtype=np.float64)
            ret_arr = np.zeros(n_draws, dtype=np.float64)
            for rf in meta['rec_flows']:
                arr = flow_res_draws.get((rf, res))
                if arr is None:
                    continue
                tt = _tc_type_for_row(rf, res, tc_type_map, flow_meta, wheel, rules)
                if tt == 'retention':
                    ret_arr += arr
                else:
                    sep_arr += arr
            loss_arr = np.zeros(n_draws, dtype=np.float64)
            for lf in meta['loss_flows']:
                arr = flow_res_draws.get((lf, res))
                if arr is not None:
                    loss_arr += arr

            comp, expanded = lookup_alloy_elements(
                res, alloy_index, carrier_system=csys, wheel=wheel, rules=rules,
            )

            if not expanded and len(comp) == 1:
                # Direct Layer-4 element (or unexpanded single-element fallback):
                # use exact simulated draws from `run.values`.
                el_sym = next(iter(comp))
                if el_sym == 'rest':
                    continue
                mw = lookup_metal_wheel(csys, el_sym, 'element', metal_wheel=wheel, rules=rules)
                ring_raw = _cell_text(mw.get('wheel_ring', '')) if mw else ''
                acc = _get_el(el_sym)
                acc['in'] += in_arr
                if ring_raw == '3_byproduct_dust_slag' and float(sep_arr.mean()) > 1e-12:
                    acc['byproduct'] += sep_arr
                else:
                    acc['sep_rec'] += sep_arr
                acc['ret'] += ret_arr
                acc['lost'] += loss_arr
                acc['alloys'].add(res)
                acc['basis'].add('simulated (Layer 4)' if res.lower() == el_sym.lower() else 'base metal')
                continue

            # Alloy-to-element expansion using RAWCLICMaterials + UNEP Metal Wheel!
            has_expansion = True
            with np.errstate(divide='ignore', invalid='ignore'):
                sim_circ_ratio = np.where(in_arr > 0, np.clip((sep_arr + ret_arr) / in_arr, 0.0, 1.0), 0.0)

            for el_sym, (_s_lo, s_md, _s_hi) in comp.items():
                if el_sym == 'rest' or s_md <= 1e-7:
                    continue
                el_in = in_arr * s_md
                if float(el_in.mean()) <= 1e-12:
                    continue
                mw = lookup_metal_wheel(csys, el_sym, 'element', metal_wheel=wheel, rules=rules)
                ring_raw = _cell_text(mw.get('wheel_ring', '')) if mw else '4_lost_slag_gas'
                main_rng, side_rng = metal_wheel_split_ranges(mw)
                m_lo, m_md, m_hi = main_rng
                s_lo, s_md, s_hi = side_rng

                acc = _get_el(el_sym)
                acc['in'] += el_in
                acc['alloys'].add(res)
                acc['basis'].add('alloy expanded (RAWCLICMaterials)')

                if ring_raw == '1_carrier':
                    # Use the alloy's exact simulated carrier smelter yield!
                    rec_el = el_in * sim_circ_ratio
                    acc['sep_rec'] += rec_el
                    acc['lost'] += (el_in - rec_el)
                elif ring_raw == '4_lost_slag_gas' or (m_hi <= 1e-12 and s_hi <= 1e-12):
                    acc['lost'] += el_in
                elif s_hi > 1e-12 and ring_raw in ('2_dissolve_refinable', '3_byproduct_dust_slag'):
                    # Separable side-stream recovery (anode slimes, electrolyte bleed,
                    # Waelz kiln dust, KRS oxide, Sn-Pb alloy, special-metals circuit).
                    # Non-functional trace carry-over in cathode/steel stays in loss.
                    key_hash = zlib.crc32(f'{csys}:{el_sym}:side'.encode('utf-8'))
                    gen = np.random.Generator(np.random.PCG64DXSM(
                        np.random.SeedSequence([int(seed), 2013, key_hash])
                    ))
                    frac = _sample_triangular(gen, s_lo, s_md, s_hi, n_draws)
                    if ring_raw == '2_dissolve_refinable':
                        acc['sep_rec'] += el_in * frac
                    else:
                        acc['byproduct'] += el_in * frac
                    acc['lost'] += el_in * (1.0 - frac)
                elif m_hi > 1e-12:
                    # Ring 2 alloy retention (functional alloying or tramp element in melt).
                    key_hash = zlib.crc32(f'{csys}:{el_sym}:main'.encode('utf-8'))
                    gen = np.random.Generator(np.random.PCG64DXSM(
                        np.random.SeedSequence([int(seed), 2013, key_hash])
                    ))
                    frac = _sample_triangular(gen, m_lo, m_md, m_hi, n_draws)
                    acc['ret'] += el_in * frac
                    acc['lost'] += el_in * (1.0 - frac)
                else:
                    acc['lost'] += el_in

        for el_sym, acc in el_acc.items():
            in_mean = float(acc['in'].mean())
            if in_mean <= 1e-12:
                continue
            sep_m = float(acc['sep_rec'].mean())
            ret_m = float(acc['ret'].mean())
            bp_m = float(acc['byproduct'].mean())
            circ_arr = acc['sep_rec'] + acc['ret'] + acc['byproduct']
            circ_m = float(circ_arr.mean())
            lost_m = float(acc['lost'].mean())
            c_lo, c_hi = (float(x) for x in np.percentile(circ_arr, [2.5, 97.5]))
            l_lo, l_hi = (float(x) for x in np.percentile(acc['lost'], [2.5, 97.5]))
            in_lo, in_hi = (float(x) for x in np.percentile(acc['in'], [2.5, 97.5]))

            mw = lookup_metal_wheel(csys, el_sym, 'element', metal_wheel=wheel, rules=rules)
            ring_raw = _cell_text(mw.get('wheel_ring', '')) if mw else '4_lost_slag_gas'
            rnum = _ring_num(ring_raw)
            ring_lbl = METAL_WHEEL_RING_LABELS.get(ring_raw, 'Ring 4 (Lost to slag/gas)')
            phase = _cell_text(mw.get('fate_phase', '')) if mw else 'slag_or_offgas'
            tramp = _cell_text(mw.get('tramp_risk', 'none')).lower() if mw else 'none'
            side_stream = _cell_text(mw.get('side_stream', '')) if mw else ''
            loss_sink = _cell_text(mw.get('loss_sink', '')) if mw else ''
            rng_t = metal_wheel_typical_range(mw) if mw else (0.0, 0.0, 0.0)
            typ_txt = (f'{rng_t[1] * 100:.1f}% [{rng_t[0] * 100:.0f}–{rng_t[2] * 100:.0f}%]'
                       if rng_t is not None else '')
            circ_pct = (100.0 * circ_m / in_mean) if in_mean > 0 else 0.0

            if sep_m >= max(ret_m, bp_m) and sep_m > 1e-12:
                tc_t = 'recovery'
            elif bp_m > 1e-12 and bp_m >= ret_m:
                tc_t = 'recovery'
            elif ret_m > 1e-12:
                tc_t = 'retention'
            else:
                tc_t = 'loss'

            if ring_raw == '4_lost_slag_gas' and circ_pct > 0.1:
                status = 'ring 4 violation'
            elif tramp == 'high' and ret_m > 1e-12:
                status = 'tramp element'
            elif rng_t is not None and circ_pct > 0.1:
                if circ_pct < rng_t[0] * 100.0 - 0.5:
                    status = 'below typical'
                elif circ_pct > rng_t[2] * 100.0 + 0.5:
                    status = 'above typical'
                else:
                    status = 'aligned'
            else:
                status = 'aligned'

            # Map to Sankey outcome bucket key
            if rnum == 1 and sep_m > 1e-12:
                outcome_key = 'R1_carrier'
            elif rnum == 3 and bp_m > 1e-12:
                outcome_key = 'R3_byproduct'
            elif rnum == 2 and sep_m > ret_m and sep_m > 1e-12:
                outcome_key = 'R2_refinable'
            elif ret_m > 1e-12:
                outcome_key = 'R2_tramp' if tramp == 'high' else 'R2_alloy'
            else:
                outcome_key = 'R4_metallurgical_loss'

            records.append({
                'year': target_year,
                'carrier_system': csys,
                'process': proc_name,
                'element': el_sym,
                'wheel_ring': ring_raw,
                'ring_num': rnum,
                'wheel_ring_label': ring_lbl,
                'fate_phase': phase,
                'tc_type': tc_t,
                'tramp_risk': tramp,
                'basis': '; '.join(sorted(acc['basis'])),
                'source_alloys': acc['alloys'],
                'in_mean': in_mean,
                'in_p2_5': in_lo,
                'in_p97_5': in_hi,
                'sep_rec_mean': sep_m,
                'ret_mean': ret_m,
                'byproduct_mean': bp_m,
                'circ_mean': circ_m,
                'circ_p2_5': c_lo,
                'circ_p97_5': c_hi,
                'lost_mean': lost_m,
                'lost_p2_5': l_lo,
                'lost_p97_5': l_hi,
                'circ_pct': circ_pct,
                'mw_typical_pct': typ_txt,
                'mw_status': status,
                'side_stream': side_stream,
                'loss_sink': loss_sink,
                'outcome_key': outcome_key,
                'in_draws': acc['in'],
                'sep_rec_draws': acc['sep_rec'],
                'ret_draws': acc['ret'],
                'byproduct_draws': acc['byproduct'],
                'circ_draws': circ_arr,
                'lost_draws': acc['lost'],
            })

    records.sort(key=lambda r: (r['carrier_system'], r['ring_num'], -r['in_mean'], r['element']))
    return ElementWheelResult(
        year=target_year,
        records=records,
        has_alloy_expansion=has_expansion,
    )


# Element-quality classes inside a recovered carrier metal stream (data-driven
# from `metal_wheel.csv` Rings 1-4 + `tramp_risk`).
QUALITY_CLASS_ORDER: dict[str, int] = {
    'base_metal': 0,
    'functional_alloying': 1,
    'residual': 2,
    'tramp': 3,
}
QUALITY_CLASS_LABELS: dict[str, str] = {
    'base_metal': 'Base metal',
    'functional_alloying': 'Functional alloying',
    'residual': 'Residual / tolerated',
    'tramp': 'Tramp / harmful',
}


@dataclass
class CarrierElementStream:
    """
    Post-smelter elemental mass balance and quality-class breakdown for one
    metallurgical carrier system (e.g. `Al_remelting`, `Fe_steel`, `Cu_smelting`).

    Exact mass conservation holds by construction:
      `total_main + total_side + total_loss == total_in`
    """
    carrier_system: str
    process_name: str
    process_num: str
    hub_element: str
    in_flows: tuple[str, ...]
    rec_flows: tuple[str, ...]
    loss_flows: tuple[str, ...]
    total_in: float
    total_main: float
    total_side: float
    total_loss: float
    rest_loss_mass: float
    elements: list[dict]

    def quality_totals(self) -> dict[str, float]:
        """Mass reporting to the recovered main stream per quality class."""
        out: dict[str, float] = {}
        for rec in self.elements:
            m = rec['main_mass']
            if m > 1e-12:
                qc = rec['quality_class']
                out[qc] = out.get(qc, 0.0) + m
        return out


def _classify_element_quality(ring_raw: str, tramp_risk: str) -> str:
    """Map `(wheel_ring, tramp_risk)` from `metal_wheel.csv` to a quality class."""
    r = _cell_text(ring_raw)
    tr = _cell_text(tramp_risk).lower()
    if r.startswith('1_'):
        return 'base_metal'
    if tr == 'high':
        return 'tramp'
    if r == '2_dissolve_alloy' and tr == 'none':
        return 'functional_alloying'
    return 'residual'


def partition_smelter_streams(
    flow_resources: dict[str, dict[str, float]],
    case_folder: str | Path | None,
    *,
    tcs: pd.DataFrame | None = None,
    db_dir: str | Path = DEFAULT_DB_DIR,
) -> dict[str, CarrierElementStream]:
    """
    Expand entering alloys/materials at every carrier-linked metallurgical
    process (`Al_remelting`, `Fe_steel`, `Cu_smelting`, ...) into constituent
    chemical elements via `alloy_compositions.csv` and partition each element
    across Main (recovered carrier metal), Side (separable co-products /
    byproducts), and Loss (slag / dross / off-gas) using `metal_wheel.csv`.

    Works identically for deterministic runs (`_terminal_resources_from_flows`)
    and Monte Carlo expected flows (`_terminal_resources_from_run`).
    Returns `{carrier_system: CarrierElementStream}`.
    """
    if not case_folder or not Path(case_folder).is_dir():
        return {}
    from src import case_tables
    from src.report import (
        _carrier_edges,
        _case_local_db,
        _resolve_tc_type_map,
    )

    folder_str = str(case_folder)
    if tcs is None and case_tables.exists(folder_str, 'TCs'):
        try:
            tcs = case_tables.read(folder_str, 'TCs')
        except Exception:
            tcs = pd.DataFrame()
    if tcs is None or tcs.empty:
        return {}

    local_db = _case_local_db(folder_str)
    _, _, wheel, rules = _resolve_tc_type_map(tcs, folder_str, local_db=local_db)
    edges = _carrier_edges(tcs, folder_str, wheel, rules, local_db=local_db)
    if not edges or wheel.empty:
        return {}

    alloy_df = read_alloy_compositions(db_dir=db_dir, local_db=local_db)
    alloy_index = _index_alloy_compositions(alloy_df)
    if not alloy_index:
        return {}

    flow_id_re = re.compile(r'^F(?P<a>\d+)-(?P<b>\d+)(?:_(?P<what>.+))?$')
    by_carrier: dict[str, dict] = {}
    for e in edges:
        csys = e['carrier_system']
        b = by_carrier.setdefault(csys, {
            'in_flows': [], 'rec_flows': [], 'loss_flows': [], 'procs': [], 'pnum': '',
        })
        if e['input_flow'] not in b['in_flows']:
            b['in_flows'].append(e['input_flow'])
        if e['role'] == 'recovered':
            if e['output_flow'] not in b['rec_flows']:
                b['rec_flows'].append(e['output_flow'])
        else:
            if e['output_flow'] not in b['loss_flows']:
                b['loss_flows'].append(e['output_flow'])
        plbl = translate(e['process'], scope='process', local_db=local_db) if e['process'] else ''
        if plbl and plbl not in b['procs']:
            b['procs'].append(plbl)
        if not b['pnum']:
            m = flow_id_re.match(str(e['output_flow']))
            if m and m['a'] != '0':
                b['pnum'] = m['a']

    out: dict[str, CarrierElementStream] = {}
    for csys, meta in sorted(by_carrier.items()):
        sub_w = wheel[wheel['carrier_system'].str.lower() == csys.lower()]
        r1 = sub_w[sub_w['wheel_ring'].astype(str).str.startswith('1_')]
        hub_el = _cell_text(r1.iloc[0]['element']) if not r1.empty else csys.split('_')[0]

        entering: dict[str, float] = {}
        for inf in meta['in_flows']:
            for rk, mv in (flow_resources.get(inf) or {}).items():
                if rk and mv > 1e-12:
                    entering[rk] = entering.get(rk, 0.0) + float(mv)
        if not entering:
            continue

        # Pre-compute simulated carrier yield per resource (used for Ring-1 carrier element
        # so alloy-level and element-level carrier yields stay consistent).
        sim_rec_by_res: dict[str, float] = {}
        for rk, in_m in entering.items():
            rec_m = sum(float((flow_resources.get(rf) or {}).get(rk, 0.0)) for rf in meta['rec_flows'])
            sim_rec_by_res[rk] = float(np.clip(rec_m / in_m, 0.0, 1.0)) if in_m > 1e-12 else 0.0

        el_acc: dict[str, dict] = {}
        rest_loss = 0.0

        for res, in_m in entering.items():
            if res.strip().lower() == 'rest':
                rest_loss += in_m
                continue
            comp, _ = lookup_alloy_elements(
                res, alloy_index, carrier_system=csys, wheel=wheel, rules=rules,
            )
            # Normalize mode shares to exact 1.0 so mass closure is bit-exact.
            tot_share = sum(v[1] for v in comp.values() if v[1] > 0.0)
            if tot_share <= 1e-12:
                rest_loss += in_m
                continue
            for el_sym, (_, s_md, _) in comp.items():
                if s_md <= 0.0:
                    continue
                el_in = in_m * (float(s_md) / tot_share)
                if el_sym.lower() == 'rest':
                    rest_loss += el_in
                    continue
                mw = lookup_metal_wheel(csys, el_sym, 'element', metal_wheel=wheel, rules=rules)
                ring_raw = _cell_text(mw.get('wheel_ring', '')) if mw else '4_lost_slag_gas'
                tramp = _cell_text(mw.get('tramp_risk', 'none')).lower() if mw else 'none'
                side_stream = _cell_text(mw.get('side_stream', '')) if mw else ''
                loss_sink = _cell_text(mw.get('loss_sink', '')) if mw else ''
                main_rng, side_rng = metal_wheel_split_ranges(mw)
                m_md = float(main_rng[1])
                s_side_md = float(side_rng[1])

                if ring_raw == '1_carrier':
                    # Use the metal wheel carrier mode (or simulated carrier yield when
                    # the input is a single-metal carrier alloy, not a composite PCB).
                    frac_main = m_md if 'rest' in comp else sim_rec_by_res.get(res, m_md)
                    frac_side = 0.0
                elif ring_raw == '4_lost_slag_gas':
                    frac_main, frac_side = 0.0, 0.0
                else:
                    tot_ms = m_md + s_side_md
                    if tot_ms > 1.0:
                        frac_main = m_md / tot_ms
                        frac_side = s_side_md / tot_ms
                    else:
                        frac_main = m_md
                        frac_side = s_side_md
                frac_loss = max(0.0, 1.0 - frac_main - frac_side)

                rec = el_acc.get(el_sym)
                if rec is None:
                    rec = {
                        'element': el_sym,
                        'in_mass': 0.0,
                        'main_mass': 0.0,
                        'side_mass': 0.0,
                        'loss_mass': 0.0,
                        'wheel_ring': ring_raw,
                        'ring_num': _ring_num(ring_raw),
                        'tramp_risk': tramp,
                        'quality_class': _classify_element_quality(ring_raw, tramp),
                        'side_stream': side_stream,
                        'loss_sink': loss_sink,
                    }
                    el_acc[el_sym] = rec
                rec['in_mass'] += el_in
                rec['main_mass'] += el_in * frac_main
                rec['side_mass'] += el_in * frac_side
                rec['loss_mass'] += el_in * frac_loss

        tot_in = sum(entering.values())
        tot_main = sum(r['main_mass'] for r in el_acc.values())
        tot_side = sum(r['side_mass'] for r in el_acc.values())
        tot_loss = sum(r['loss_mass'] for r in el_acc.values()) + rest_loss

        elem_list: list[dict] = []
        for rec in el_acc.values():
            rec['main_share'] = (rec['main_mass'] / tot_main) if tot_main > 1e-12 else 0.0
            rec['side_share'] = (rec['side_mass'] / tot_side) if tot_side > 1e-12 else 0.0
            rec['loss_share'] = (rec['loss_mass'] / tot_loss) if tot_loss > 1e-12 else 0.0
            rec['in_share'] = (rec['in_mass'] / tot_in) if tot_in > 1e-12 else 0.0
            elem_list.append(rec)
        elem_list.sort(key=lambda r: (QUALITY_CLASS_ORDER.get(r['quality_class'], 9), -r['main_mass'], -r['in_mass'], r['element']))

        out[csys] = CarrierElementStream(
            carrier_system=csys,
            process_name=meta['procs'][0] if meta['procs'] else csys,
            process_num=meta['pnum'],
            hub_element=hub_el,
            in_flows=tuple(meta['in_flows']),
            rec_flows=tuple(meta['rec_flows']),
            loss_flows=tuple(meta['loss_flows']),
            total_in=tot_in,
            total_main=tot_main,
            total_side=tot_side,
            total_loss=tot_loss,
            rest_loss_mass=rest_loss,
            elements=elem_list,
        )
    return out
