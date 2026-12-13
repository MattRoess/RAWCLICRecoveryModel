"""
src/wizard_intelligence.py
==========================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Data-driven intelligence for the New Study Wizard (Steps 2 & 3):
  1. `build_process_catalog()`: Reads `processes.csv`, `transfer_coefficients.csv`,
     and `metal_wheel.csv` (public + optional local overlay) to provide every
     reusable process, its non-placeholder TC count, its observed output streams,
     and its competing alternative technologies/routes.
  2. `analyze_inflow_materials()`: Classifies materials detected from any
     Stock-and-Flow inflow (Tier A CSV or Tier B `.npy` folder) strictly
     metals-first via `material_rules.csv`, quantifies Common DB TC coverage,
     and synthesizes a ready-to-edit starter flowsheet with alternative routes.

Zero product names or material lists are hardcoded here: all rules come from
`material_rules.csv`, `metal_wheel.csv`, `processes.csv`, and
`transfer_coefficients.csv`.
"""
from __future__ import annotations

from pathlib import Path
import re

import pandas as pd

from src.recovery_db import (
    DEFAULT_DB_DIR,
    classify_material_detail,
    read_full_database,
    read_metal_wheel,
)


def _slug(text: str) -> str:
    return re.sub(r'[^a-z0-9]+', '_', str(text or '').strip().lower()).strip('_')


def _merged_db(db_dir: Path = DEFAULT_DB_DIR, local_db: Path | None = None):
    """Load public DB and merge optional local overlay using canonical composite keys."""
    loc = local_db if (local_db is not None and Path(local_db).exists()) else None
    return read_full_database(db_dir=db_dir, local_db=loc)


def build_process_catalog(
    *,
    db_dir: Path = DEFAULT_DB_DIR,
    local_db: Path | None = None,
) -> list[dict]:
    """
    Return every process from `processes.csv` enriched with:
      - `tc_count`: count of real (non-placeholder) TC rows in `transfer_coefficients.csv`
      - `typical_outputs`: distinct `(output_stream, output_role)` pairs seen in DB
      - `covered_targets`: sample target materials/elements covered by this process
      - `alternatives`: sibling `process_id`s sharing the same `process` or `carrier_system`
    """
    db = _merged_db(db_dir, local_db)
    procs = db.processes.fillna('').astype(str)
    tcs = db.tcs.fillna('').astype(str)

    # Index real TCs by process_id
    tc_by_pid: dict[str, list[dict]] = {}
    if not tcs.empty and 'process_id' in tcs.columns:
        for rec in tcs.to_dict(orient='records'):
            pid = str(rec.get('process_id', '')).strip()
            if not pid:
                continue
            orig = str(rec.get('source_origin', '')).strip().lower()
            stat = str(rec.get('status', '')).strip().lower()
            if orig == 'placeholder' or stat == 'placeholder':
                continue
            tc_by_pid.setdefault(pid, []).append(rec)

    items: list[dict] = []
    for rec in procs.to_dict(orient='records'):
        pid = str(rec.get('process_id', '')).strip()
        if not pid:
            continue
        p_tcs = tc_by_pid.get(pid, [])
        seen_out: dict[tuple[str, str], int] = {}
        targets: set[str] = set()
        for t in p_tcs:
            stream = str(t.get('output_stream', '')).strip()
            role = str(t.get('output_role', '')).strip()
            if stream and role:
                seen_out[(stream, role)] = seen_out.get((stream, role), 0) + 1
            tk = str(t.get('target_key', '')).strip()
            if tk and tk.lower() != 'rest':
                targets.add(tk)

        # Rank outputs: recovered/intermediate first, then loss, capped cleanly
        role_rank = {'recovered': 0, 'intermediate': 1, 'handoff': 2, 'loss': 3}
        typical_outputs = [
            {'output_stream': s, 'output_role': r, 'count': cnt}
            for (s, r), cnt in sorted(
                seen_out.items(),
                key=lambda kv: (role_rank.get(kv[0][1], 9), -kv[1], kv[0][0]),
            )
        ][:6]

        # If a newly added process has no TCs yet, infer clean default outputs from output_roles
        if not typical_outputs:
            roles_raw = [
                r.strip()
                for r in str(rec.get('output_roles', '')).split(';')
                if r.strip()
            ]
            if not roles_raw:
                roles_raw = ['recovered', 'loss']
            p_slug = _slug(rec.get('process', pid)) or 'out'
            for role in roles_raw:
                suffix = 'loss' if role == 'loss' else (role if role != 'recovered' else p_slug)
                typical_outputs.append({'output_stream': suffix, 'output_role': role, 'count': 0})

        keyed_raw = [k.strip() for k in str(rec.get('default_keyed_at', '')).split(';') if k.strip()]
        primary_keyed = keyed_raw[0] if keyed_raw else 'material'

        items.append({
            'process_id': pid,
            'process': str(rec.get('process', '')).strip(),
            'technology': str(rec.get('technology', '')).strip(),
            'display_name': str(rec.get('display_name', '')).strip() or pid,
            'carrier_system': str(rec.get('carrier_system', '')).strip(),
            'default_keyed_at': primary_keyed,
            'default_keyed_at_all': keyed_raw,
            'default_input_layer': str(rec.get('default_input_layer', '')).strip() or 'component',
            'output_roles': [r.strip() for r in str(rec.get('output_roles', '')).split(';') if r.strip()],
            'seen_in_cases': str(rec.get('seen_in_cases', '')).strip(),
            'notes': str(rec.get('notes', '')).strip(),
            'tc_count': len(p_tcs),
            'typical_outputs': typical_outputs,
            'covered_targets': sorted(targets)[:20],
            'alternatives': [],
        })

    # Link competing alternative technologies/routes (same `process` OR same `carrier_system`)
    by_proc: dict[str, list[str]] = {}
    by_carrier: dict[str, list[str]] = {}
    for it in items:
        if it['process']:
            by_proc.setdefault(it['process'].lower(), []).append(it['process_id'])
        if it['carrier_system']:
            by_carrier.setdefault(it['carrier_system'].lower(), []).append(it['process_id'])

    for it in items:
        alts: list[str] = []
        for pid in by_proc.get(it['process'].lower(), []):
            if pid != it['process_id'] and pid not in alts:
                alts.append(pid)
        if it['carrier_system']:
            for pid in by_carrier.get(it['carrier_system'].lower(), []):
                if pid != it['process_id'] and pid not in alts:
                    alts.append(pid)
        it['alternatives'] = alts

    items.sort(key=lambda x: (-x['tc_count'], 0 if x['carrier_system'] else 1, x['display_name'].lower()))
    return items


def analyze_inflow_materials(
    items: list[str],
    *,
    layer: str = 'material',
    inflow_flow_id: str = 'F1_collected',
    components: list[str] | None = None,
    db_dir: Path = DEFAULT_DB_DIR,
    local_db: Path | None = None,
) -> dict:
    """
    Classify detected materials strictly metals-first via `material_rules.csv`,
    score Common DB TC coverage, and synthesize a ready-to-edit starter flowsheet
    plus competing alternative routes from `processes.csv` & `metal_wheel.csv`.
    """
    db = _merged_db(db_dir, local_db)
    rules = db.material_rules
    wheel = db.metal_wheel if not db.metal_wheel.empty else read_metal_wheel(db_dir)
    tcs = db.tcs.fillna('').astype(str)
    catalog = build_process_catalog(db_dir=db_dir, local_db=local_db)
    cat_by_id = {c['process_id']: c for c in catalog}

    # Build real TC lookup counts by exact target_key and canonical_resource
    exact_tc_counts: dict[str, int] = {}
    canon_tc_counts: dict[str, int] = {}
    if not tcs.empty:
        real_mask = (
            (tcs['source_origin'].str.lower() != 'placeholder')
            & (tcs['status'].str.lower() != 'placeholder')
        )
        for tk in tcs.loc[real_mask, 'target_key'].astype(str):
            k = tk.strip()
            if not k or k.lower() == 'rest':
                continue
            exact_tc_counts[k.lower()] = exact_tc_counts.get(k.lower(), 0) + 1
            info = classify_material_detail(k, layer, rules=rules)
            c_res = str(info['canonical_resource']).lower()
            if c_res:
                canon_tc_counts[c_res] = canon_tc_counts.get(c_res, 0) + 1

    # Map canonical carrier_resource & Ring-1/2 elements -> carrier_systems from metal_wheel.csv
    carrier_by_resource: dict[str, list[str]] = {}
    wheel_elements: set[str] = set()
    if not wheel.empty:
        for rec in wheel.to_dict(orient='records'):
            csys = str(rec.get('carrier_system', '')).strip()
            cres = str(rec.get('carrier_resource', '')).strip().lower()
            elem = str(rec.get('element', '')).strip().lower()
            ring = str(rec.get('wheel_ring', '')).strip()
            if elem:
                wheel_elements.add(elem)
            if csys and cres:
                carrier_by_resource.setdefault(cres, [])
                if csys not in carrier_by_resource[cres]:
                    carrier_by_resource[cres].append(csys)
            if csys and elem and ring.startswith(('1_', '2_')):
                carrier_by_resource.setdefault(elem, [])
                if csys not in carrier_by_resource[elem]:
                    carrier_by_resource[elem].append(csys)

    # Classify every unique input item (metals strictly first!)
    clean_items = sorted({str(x).strip() for x in items if str(x).strip() and str(x).strip().lower() != 'rest'})
    classified: list[dict] = []
    for raw in clean_items:
        info = classify_material_detail(raw, layer, rules=rules)
        canon = str(info['canonical_resource']).lower()
        n_exact = exact_tc_counts.get(raw.lower(), 0)
        n_canon = canon_tc_counts.get(canon, 0)
        matched_tcs = n_exact if n_exact > 0 else n_canon
        classified.append({
            'raw_name': raw,
            'display_name': info['display_name'],
            'priority_rank': int(info['priority_rank']),
            'material_group': info['material_group'],
            'is_metal': bool(info['is_metal']),
            'canonical_resource': info['canonical_resource'],
            'db_tc_count': matched_tcs,
            'match_level': 'exact' if n_exact > 0 else ('canonical' if n_canon > 0 else 'none'),
            'in_metal_wheel': (raw.lower() in wheel_elements) or (canon in carrier_by_resource),
        })
    classified.sort(key=lambda x: (0 if x['is_metal'] else 1, x['priority_rank'], x['raw_name'].lower()))

    # Group into metals-first summary buckets
    group_map: dict[str, dict] = {}
    for m in classified:
        gkey = m['material_group']
        if gkey not in group_map:
            group_map[gkey] = {
                'material_group': gkey,
                'priority_rank': m['priority_rank'],
                'is_metal': m['is_metal'],
                'canonical_resources': [],
                'materials': [],
                'matched_count': 0,
            }
        grp = group_map[gkey]
        grp['materials'].append(m)
        if m['canonical_resource'] not in grp['canonical_resources']:
            grp['canonical_resources'].append(m['canonical_resource'])
        if m['db_tc_count'] > 0:
            grp['matched_count'] += 1

    groups = sorted(group_map.values(), key=lambda g: (0 if g['is_metal'] else 1, g['priority_rank'], g['material_group']))

    metals = [m for m in classified if m['is_metal']]
    non_metals = [m for m in classified if not m['is_metal']]
    metals_covered = sum(1 for m in metals if m['db_tc_count'] > 0)
    total_covered = sum(1 for m in classified if m['db_tc_count'] > 0)

    # Match candidate recovery processes per detected metal group
    suggested_processes: list[dict] = []
    alternative_routes: list[dict] = []
    recommended_process_ids: list[str] = []

    entry = str(inflow_flow_id or 'F1_collected').strip() or 'F1_collected'
    has_components = bool(components)
    # Pick a clean pre-treatment / sorting process from DB if available
    pretreat = cat_by_id.get('dismantling__manual') or cat_by_id.get('disassembly__manual')
    pretreat_proc = pretreat['process'] if pretreat else 'pre_treatment'
    pretreat_tech = pretreat['technology'] if pretreat else 'manual'

    # Find metal groups that map to real recovery processes in `processes.csv`
    metal_streams: list[tuple[dict, dict, list[dict]]] = []
    used_carriers: set[str] = set()
    for grp in groups:
        if not grp['is_metal']:
            continue
        candidate_carriers: list[str] = []
        for cres in grp['canonical_resources']:
            for csys in carrier_by_resource.get(cres.lower(), []):
                if csys not in candidate_carriers:
                    candidate_carriers.append(csys)
        for m in grp['materials']:
            for csys in carrier_by_resource.get(m['raw_name'].lower(), []):
                if csys not in candidate_carriers:
                    candidate_carriers.append(csys)

        # Find processes linked to those carrier systems that have 'recovered' output
        matches = [
            p for p in catalog
            if p['carrier_system'] in candidate_carriers and 'recovered' in p['output_roles']
        ]
        # Fallback: processes whose covered_targets directly overlap this group's raw materials
        if not matches:
            raw_set = {m['raw_name'].lower() for m in grp['materials']}
            matches = [
                p for p in catalog
                if 'recovered' in p['output_roles']
                and any(t.lower() in raw_set for t in p['covered_targets'])
            ]
        if matches:
            # Prefer a process with a carrier system & highest real TC count
            matches.sort(key=lambda p: (0 if p['carrier_system'] else 1, -p['tc_count'], p['process_id']))
            best = matches[0]
            if best['carrier_system'] and best['carrier_system'] in used_carriers:
                continue
            if best['carrier_system']:
                used_carriers.add(best['carrier_system'])
            metal_streams.append((grp, best, matches))
            for m_proc in matches:
                if m_proc['process_id'] not in recommended_process_ids:
                    recommended_process_ids.append(m_proc['process_id'])

    # Build clean DAG starting from `entry`
    sort_node = 'F2_sorted'
    suggested_processes.append({
        'Input_FlowID': entry,
        'Output_FlowID': sort_node,
        'process': pretreat_proc,
        'technology': pretreat_tech,
        'keyed_at': 'component' if has_components else layer,
        'role': 'intermediate',
        'carrier_system': '',
    })
    suggested_processes.append({
        'Input_FlowID': entry,
        'Output_FlowID': 'F2_loss_pretreat',
        'process': pretreat_proc,
        'technology': pretreat_tech,
        'keyed_at': 'component' if has_components else layer,
        'role': 'loss',
        'carrier_system': '',
    })

    if metal_streams:
        for idx, (grp, best, matches) in enumerate(metal_streams, start=1):
            canon_slug = _slug(grp['canonical_resources'][0]) or f'stream_{idx}'
            mid_flow = f'F3_{canon_slug}'
            rec_flow = f'F4_{canon_slug}_recovered'
            loss_flow = f'F4_{canon_slug}_loss'
            suggested_processes.append({
                'Input_FlowID': sort_node,
                'Output_FlowID': mid_flow,
                'process': 'shredding_and_sorting',
                'technology': 'mechanical_sorting',
                'keyed_at': layer,
                'role': 'intermediate',
                'carrier_system': '',
            })
            suggested_processes.append({
                'Input_FlowID': mid_flow,
                'Output_FlowID': rec_flow,
                'process': best['process'],
                'technology': best['technology'],
                'keyed_at': layer,
                'role': 'recovered',
                'carrier_system': best['carrier_system'],
            })
            suggested_processes.append({
                'Input_FlowID': mid_flow,
                'Output_FlowID': loss_flow,
                'process': best['process'],
                'technology': best['technology'],
                'keyed_at': layer,
                'role': 'loss',
                'carrier_system': best['carrier_system'],
            })
            if len(matches) > 1:
                alternative_routes.append({
                    'stream_node': mid_flow,
                    'material_group': grp['material_group'],
                    'canonical_resource': grp['canonical_resources'][0],
                    'selected': best['process_id'],
                    'options': [
                        {
                            'process_id': opt['process_id'],
                            'display_name': opt['display_name'],
                            'process': opt['process'],
                            'technology': opt['technology'],
                            'carrier_system': opt['carrier_system'],
                            'tc_count': opt['tc_count'],
                        }
                        for opt in matches[:6]
                    ],
                })
        suggested_processes.append({
            'Input_FlowID': sort_node,
            'Output_FlowID': 'F3_sorting_loss',
            'process': 'shredding_and_sorting',
            'technology': 'mechanical_sorting',
            'keyed_at': layer,
            'role': 'loss',
            'carrier_system': '',
        })
    else:
        suggested_processes.append({
            'Input_FlowID': sort_node,
            'Output_FlowID': 'F3_recovered',
            'process': 'refining',
            'technology': 'metallurgical',
            'keyed_at': layer,
            'role': 'recovered',
            'carrier_system': '',
        })
        suggested_processes.append({
            'Input_FlowID': sort_node,
            'Output_FlowID': 'F3_loss',
            'process': 'refining',
            'technology': 'metallurgical',
            'keyed_at': layer,
            'role': 'loss',
            'carrier_system': '',
        })

    return {
        'inflow_flow_id': entry,
        'layer': layer,
        'total_materials': len(classified),
        'total_covered': total_covered,
        'metals_total': len(metals),
        'metals_covered': metals_covered,
        'non_metals_total': len(non_metals),
        'db_coverage_pct': round(100.0 * total_covered / len(classified), 1) if classified else 0.0,
        'metals_coverage_pct': round(100.0 * metals_covered / len(metals), 1) if metals else 0.0,
        'groups': groups,
        'materials': classified,
        'unmatched_materials': [m['raw_name'] for m in classified if m['db_tc_count'] == 0],
        'recommended_process_ids': recommended_process_ids,
        'alternative_routes': alternative_routes,
        'suggested_processes': suggested_processes,
    }
