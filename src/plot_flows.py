"""
src/plot_flows.py
=================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein
**Licence:** CC BY 4.0, Creative Commons Attribution 4.0 International; the full text is in `LICENSE`

Draw a case's recovery system as a Sankey diagram.

    ./.venv/bin/python -m src.plot_flows                       # the case in params.xlsx / params_schema.py
    ./.venv/bin/python -m src.plot_flows data/reference/basic_test

WHAT THE MAIN FIGURE SHOWS
--------------------------
`total.png` is the whole system in one picture:

  * BARS ARE PROCESSES (Collection, Dismantling, Shredding, Steelmaking ...)
    and, on the right, the OUTPUTS that leave the system (Steel, Slag, Loss,
    Handed off ...).
  * After the process that takes the product apart, every COMPONENT gets a bar
    of its own (Frame, Motor, Wiring ...), so what enters downstream treatment
    can be read component by component.
  * Processes fed by those component bars (e.g. shredding) are drawn ONCE PER
    COMPONENT -- Shredding: Frame, Shredding: Motor -- so the ferrous, copper,
    aluminium, and loss fractions leaving them still show which component they
    came from.
  * Every RIBBON is a flow, split into bands by COMPONENT AND ALLOY: one colour
    family per component, one shade per alloy within it. The legend gives each
    band's mass entering the system.

Cases whose flow IDs do not follow `F<a>-<b>[_<what>]` fall back automatically
to flow-mode bars (`sankey_nodes='flow'`). One figure per resource is written
beside `total.png` (`figures.element_figures`), and the Monte Carlo version is
drawn by stage 04 through `figure_for_draws`.

SETTINGS (declared on `figures` in `src/params_schema.py` and `params.xlsx`)
----------------------------------------------------------------------------
    sankey_split             what ribbons are split by in deterministic total.png:
                             'component_material' (default), 'material',
                             'component', 'element', or 'none'
    sankey_detail            EXTRA deterministic figures, each split another way,
                             written as total_by_<level>: e.g. ('material',).
    sankey_nodes             'process' (default) or 'flow' -- one bar per flow
    sankey_components_after  the process whose outputs get component bars;
                             auto-detected when blank, or 'none' to disable
    sankey_by_component      processes drawn once per component; auto-detected
                             when blank, or process numbers like '3, 4', or 'none'

TWO RULES THIS FILE IS BUILT ON
-------------------------------
  * ROWS ARE NESTED. A material row is part of its component row, not an
    addition to it, so summing a flow's Value column counts the same mass
    several times. Every total is taken at ONE depth (`shallowest_of`), and
    every split sums one depth and reports what that depth does not cover as
    `(not broken down)` -- so the bands of a ribbon always add up to it.

  * A FLOW ID SAYS WHERE IT RUNS. `F3-4_ferrous` leaves process 3 for process
    4; `F4-0_slag` leaves process 4 and the system. That is all the process
    picture needs: no extra table, and a ribbon IS a flow, so its width is the
    flow's own stored mass and its Monte Carlo draws are the flow's own draws.
"""
from __future__ import annotations

import colorsys
from dataclasses import dataclass, field
import os
import re
import textwrap

import numpy as np
import pandas as pd
from matplotlib.patches import PathPatch, Rectangle
from matplotlib.path import Path

from src.figure_style import (
    PALETTE,
    USWDS_BANDS,
    canvas,
    folder_for,
    label,
    plain_label,
    write,
)
from src.params_schema import Params, current
from src.recovery_model_optimized import RecoveryModelOptimized
from src.units import MASS_UNITS, factor, scale_for

LAYERS = ['Layer 1', 'Layer 2', 'Layer 3', 'Layer 4']
LAYER_NAMES = ['product', 'component', 'material', 'element']

# What a ribbon can be split by, as the layers whose values make up a band.
# `'metal_wheel'` is a metallurgical outcome banding derived from
# `metal_wheel.csv` + `processes` + `tc_type` (backward-propagated exactly
# from terminal outcomes through the network).
SPLITS = {
    'none': (),
    'component': ('Layer 2',),
    'material': ('Layer 3',),
    'element': ('Layer 4',),
    'component_material': ('Layer 2', 'Layer 3'),
    'metal_wheel': ('__metal_wheel__',),
}
SPLIT_WORDS = {
    'component': 'component',
    'material': 'alloy / material',
    'element': 'element',
    'component_material': 'component and alloy',
    'metal_wheel': 'UNEP Metal Wheel outcome',
}
DEFAULT_SPLIT = 'component_material'

# Ordered UNEP Metal Wheel Sankey outcome categories: (key, label, CVD-safe hex).
MW_OUTCOMES: tuple[tuple[str, str, str], ...] = (
    ('R1_carrier',             'R1 Carrier metal',          '#0077BB'),
    ('R2_refinable',           'R2 Refinable co-product',   '#33BBEE'),
    ('R2_alloy',               'R2 Retained in alloy',      '#009988'),
    ('R2_tramp',               'R2 High-tramp in alloy',    '#AA3377'),
    ('R3_byproduct',           'R3 Separable byproduct',    '#EECC66'),
    ('R4_metallurgical_loss',  'R4 Smelter slag / dross',   '#CC3311'),
    ('recovered_other',        'Recovered (other)',         '#332288'),
    ('pre_smelter_loss',       'Sorting / mechanical loss', '#666666'),
    ('handoff',                'Handed off (external)',     '#B0B0B0'),
)
MW_OUTCOME_LABEL = {k: lbl for k, lbl, _ in MW_OUTCOMES}
MW_OUTCOME_COLOUR = {k: col for k, _, col in MW_OUTCOMES}
MW_OUTCOME_ORDER = {k: idx for idx, (k, _, _) in enumerate(MW_OUTCOMES)}
MW_SHORT_TAG = {
    'R1_carrier': 'R1 Carrier',
    'R2_refinable': 'R2 Refinable',
    'R2_alloy': 'R2 Alloy',
    'R2_tramp': 'R2 Tramp*',
    'R3_byproduct': 'R3 Byproduct',
    'R4_metallurgical_loss': 'R4 Lost',
}

# Mass a split cannot place: parent rows with no children at the split's depth.
UNRESOLVED = '(not broken down)'
# Joins the two halves of a component-and-alloy key.
KEY_JOIN = ' · '

# F<from>-<to>[_<what>]. A 0 at either end is outside the system.
FLOW_ID = re.compile(r'^F(?P<a>\d+)-(?P<b>\d+)(?:_(?P<what>.+))?$')
LOSS_WORDS = ('loss', 'slag', 'dross', 'dust', 'waste', 'residue')
HANDOFF_WORDS = ('handoff', 'hand_off', 'handover')

# Pure achromatic neutral greys (treated as ink by FigureTests so they never
# collide with chromatic ribbon colours under normal or CVD vision).
PROCESS_BAR = '#4a4a4a'
COMPONENT_BAR = '#808080'
HANDOFF_BAR = '#d4d4d4'
HANDOFF_EDGE = '#4a4a4a'
RECOVERED_BAR = '#146947'
LOSS_BAR = '#a72f10'

NEUTRAL = COMPONENT_BAR
GREY_UNRESOLVED = '#9a9a9a'
GREY_REST = '#c4c4c4'

# Verified CVD-safe qualitative base colours for Sankey ribbon families.
# Every pair in this palette + RECOVERED_BAR (#146947) + LOSS_BAR (#a72f10)
# passes CAM02-UCS normal >= 21.0 and protan/deutan CVD >= 10.5 simultaneously.
# Alloys within one component share the component's verified base RGB and vary
# cleanly by opacity (`band_alphas`) with crisp white seams.
RIBBON_SAFE_PALETTE = (
    '#005ea2',  # USWDS strong blue
    '#e69f00',  # Okabe-Ito amber
    '#56b4e9',  # Okabe-Ito sky blue
    '#cc79a7',  # Okabe-Ito reddish purple
    '#785ef0',  # IBM violet
    '#222255',  # deep indigo
)

# Extended fallback pool only used if a figure exceeds 6 distinct top-level families.
CVD_EXTENDED_POOL = (
    '#005ea2',
    '#e69f00',
    '#56b4e9',
    '#cc79a7',
    '#785ef0',
    '#222255',
    '#44aa99',
    '#ddcc77',
    '#882255',
    '#ee7733',
    '#009988',
    '#aa4499',
    '#6699cc',
    '#999933',
)

# Text layout.
SUBTITLE_CHARS = 150     # kept for callers that read it
SUBTITLE_WRAP = 115
SUBTITLE_STEP = 17
NAME_WRAP = 32
NAME_WRAP_MID = 21

# Between a process's name and its technology on a bar: `Steelmaking · EAF`.
TECH_JOIN = ' \u00b7 '


# =============================================================================
# 1. READING THE MODEL
# =============================================================================

def depth_of(frame: pd.DataFrame) -> pd.Series:
    """How many layer columns a row populates. 1 = product, 4 = element."""
    layers = [column for column in LAYERS if column in frame.columns]
    return (frame[layers].astype(str).replace('nan', '') != '').sum(axis=1)


def describe(entry: dict) -> str:
    """A combination as a person would name it: '2050', or '2050 / HIGH'."""
    parts = [str(entry[key]) for key in
             ('Year', 'Scenario', 'Location', 'additionalSpecification')
             if entry.get(key) not in (None, '')]
    return ' / '.join(parts) if parts else 'the only combination'


def chosen_entry(folder: str, tables: dict | None = None,
                 scenario: str | None = None) -> tuple[str, int]:
    """
    Which combination the Sankeys describe, and how many there are.

    The LAST, not the first: every other output of a run is headlined on the
    last year of the selection (DEFECTS.md section 3.7). Narrow `run.years`
    to draw a different one.
    """
    model = RecoveryModelOptimized(data_folder=folder, layer_names=LAYER_NAMES,
                                   tables=tables, scenario=scenario)
    return describe(model.input_data[-1]), len(model.input_data)


def unit_drawn(params: Params) -> str:
    """
    The unit the numbers are in: `run.working_unit`, which the engine converts
    every inflow into -- NOT the inputs' declared unit, which was out by 1e6.
    """
    return params.run.working_unit


def _choose_shared_unit(values, unit: str = '') -> str:
    """
    Pick one shared primary display unit for a whole Sankey from its largest
    mass (e.g. `kt` for a 529 kt diagram). Every flow >= 1.0 in that unit stays
    in it; only smaller flows (< 1.0) step down to the next SI unit (`t`, `kg`).
    """
    if not unit or unit not in MASS_UNITS:
        return unit
    pos = [abs(float(v)) for v in values if np.isfinite(v) and abs(float(v)) > 1e-12]
    if not pos:
        return unit
    _, chosen = scale_for(pos, unit, by='max')
    return chosen


def _compact_num(size: float) -> str:
    """
    Round cleanly to 2-3 significant digits:
      >= 9.95  -> integer (`529`, `79`, `36`, `12`)
      >= 0.995 -> 1 decimal (`8.8`, `3.2`, `1.5`, `1.0`)
      >= 0.099 -> 2 decimals (`0.45`)
      smaller  -> 2 significant figures
    """
    a = abs(size)
    if a >= 9.95:
        return f'{size:,.0f}'
    if a >= 0.995:
        return f'{size:,.1f}'
    if a >= 0.0995:
        return f'{size:,.2f}'
    return f'{size:,.2g}'


def _scale_value(abs_val: float, unit: str, shared_unit: str = '') -> tuple[float, str]:
    """
    Return `(scale_multiplier, display_unit)` honouring a figure's `shared_unit`
    whenever the value rounds to `>= 1.0` in `shared_unit`, and stepping down
    via `scale_for` only when `< 1.0`.
    """
    if shared_unit and shared_unit in MASS_UNITS and unit in MASS_UNITS:
        sc = factor(unit, shared_unit)
        if abs_val * sc >= 0.995:
            return sc, shared_unit
    return scale_for([abs_val], unit)


def _sig3_num(size: float) -> str:
    """
    Format a positive or negative number to strictly 3 significant digits
    without scientific notation (`529`, `236`, `50.2`, `10.7`, `3.49`, `0.405`).
    """
    a = abs(size)
    if a >= 99.95:
        return f'{size:,.0f}'
    if a >= 9.995:
        return f'{size:,.1f}'
    if a >= 0.9995:
        return f'{size:,.2f}'
    if a >= 0.09995:
        return f'{size:,.3f}'
    if a >= 0.009995:
        return f'{size:,.4f}'
    return f'{size:,.3g}'


def _format_mass_sig3(value: float, unit: str = '', shared_unit: str = '') -> str:
    """
    Format a mass to 3 significant digits in `shared_unit` whenever `>= 1.0`,
    stepping down cleanly (`t`, `kg`, `g`) only below `1.0`.
    """
    if not np.isfinite(value):
        return ''
    if abs(value) <= 1e-12:
        shown = shared_unit or unit
        return f'0 {shown}'.strip()
    if unit and unit in MASS_UNITS:
        scale, shown = _scale_value(abs(value), unit, shared_unit)
        return f'{_sig3_num(value * scale)} {shown}'
    return _sig3_num(value)


def _format_pct(frac: float) -> str:
    """
    Format a mass fraction (`0..1`) as a plain percentage up to 3 significant
    digits (`91.7%`, `4.17%`, `0.405%`, `0.063%`, `0.012%`; never scientific notation).
    """
    if not np.isfinite(frac) or frac <= 0.0:
        return '0%'
    pct = frac * 100.0
    if pct >= 99.95:
        return '100%'
    if pct >= 9.995:
        return f'{pct:.1f}%'
    if pct >= 0.9995:
        return f'{pct:.2f}%'
    if pct >= 0.09995:
        return f'{pct:.3f}%'
    if pct >= 0.00995:
        return f'{pct:.3f}%'
    if pct >= 0.0001:
        return f'{pct * 1e4:.0f} ppm'
    return '<0.01%'


def _format_mass(value: float, unit: str = '', shared_unit: str = '') -> str:
    """
    Format a mass cleanly rounded to 2-3 significant digits in `shared_unit`
    whenever `>= 1.0` (e.g. `529 kt`, `36 kt`, `8.8 kt`, `1.0 kt`), stepping
    down to a smaller SI unit only below `1.0` (`949 t`, `35 t`, `2.4 t`).
    """
    if not np.isfinite(value):
        return ''
    if abs(value) <= 1e-12:
        shown = shared_unit or unit
        return f'0 {shown}'.strip()
    if unit and unit in MASS_UNITS:
        scale, shown = _scale_value(abs(value), unit, shared_unit)
        return f'{_compact_num(value * scale)} {shown}'
    return _compact_num(value)


def _format_interval(mean: float, low: float, high: float, unit: str = '',
                     shared_unit: str = '') -> str:
    """
    Format a Monte Carlo bar's mean and 95% interval in ONE consistent unit
    (`77 kt [75–79]`, `8.2 kt [7.9–8.5]`, `949 t [910–988]`), honouring
    `shared_unit` whenever `>= 1.0` and omitting redundant `[x–x]` brackets
    on deterministic bars with negligible spread.
    """
    ref = max(abs(mean), abs(high), abs(low))
    if unit and unit in MASS_UNITS and ref > 1e-12:
        scale, shown = _scale_value(ref, unit, shared_unit)
        m_s, l_s, h_s = mean * scale, low * scale, high * scale
        use_int = (ref * scale) >= 9.95
        fmt = (lambda v: f'{v:,.0f}') if use_int else (lambda v: f'{v:,.1f}')
        m_txt, l_txt, h_txt = fmt(m_s), fmt(l_s), fmt(h_s)
        if l_txt == h_txt:
            return f'{m_txt} {shown}'
        return f'{m_txt} {shown} [{l_txt}–{h_txt}]'
    use_int = ref >= 9.95
    fmt = (lambda v: f'{v:,.0f}') if use_int else (lambda v: f'{v:,.1f}')
    m_txt, l_txt, h_txt = fmt(mean), fmt(low), fmt(high)
    if l_txt == h_txt:
        return m_txt
    return f'{m_txt} [{l_txt}–{h_txt}]'


def _unit_phrase(unit: str, shared_unit: str = '',
                 secondary_units: tuple[str, ...] = ()) -> str:
    """Human-readable mass-unit note for Sankey subtitles."""
    if shared_unit and shared_unit in MASS_UNITS:
        others = [u for u in secondary_units if u and u != shared_unit]
        if others:
            return f'masses in {shared_unit} (flows < 1 {shared_unit} in {", ".join(others)})'
        return f'masses in {shared_unit}'
    if unit and unit in MASS_UNITS:
        return 'masses in consistent SI units (smaller flows stepped down below 1)'
    return f'mass in {unit}' if unit else 'mass'


def replay(folder: str, tables: dict | None = None,
           scenario: str | None = None):
    """
    Re-run the model's process loop, recording what moves.

    Returns (edges, flows): edges maps (source flow, target flow) -> the rows
    transferred; flows maps flow id -> its rows. Replaying the model's own
    loop means the picture cannot drift from what the model does.
    """
    model = RecoveryModelOptimized(data_folder=folder, layer_names=LAYER_NAMES,
                                   tables=tables, scenario=scenario)
    entry = model.input_data[-1]
    inflows, composition, tcs = entry['inflows_df'], entry['composition_df'], entry['tcs_df']

    result = model.create_initial_flows(inflows_df=inflows, composition_df=composition)
    edges = {}
    for _, step in model.get_process_sequence_from_tcs(tcs).iterrows():
        source, target = step['Input_FlowID'], step['Output_FlowID']
        inflow = result[result['Stock/Flow ID'] == source].drop(columns=['Stock/Flow ID'])
        step_tcs = tcs[(tcs['Input_FlowID'] == source) & (tcs['Output_FlowID'] == target)]
        outflow = model.solve_process(process_tcs=step_tcs, process_inflow=inflow)
        edges[(source, target)] = outflow.copy()
        outflow['Stock/Flow ID'] = target
        result = pd.concat([result, outflow], ignore_index=True)

    result['Value'] = pd.to_numeric(result['Value'])
    flows = {flow: group for flow, group in result.groupby('Stock/Flow ID')}
    return edges, flows


# =============================================================================
# 2. THE NESTING RULE
# =============================================================================

def finest_layer(frame: pd.DataFrame) -> str:
    """
    The deepest layer this frame resolves (NOT always Layer 4: a material-keyed
    case leaves it empty). One answer for a whole frame -- use `resource_of`
    to ask row by row in a case that mixes depths.
    """
    for column in ('Layer 4', 'Layer 3', 'Layer 2'):
        if column in frame.columns and (frame[column].astype(str) != '').any():
            return column
    return 'Layer 2'


def resource_of(frame: pd.DataFrame) -> pd.Series:
    """
    What each row is a quantity OF: the value of its own deepest filled layer.
    A case can mix depths (e.g. elements at Layer 4 alongside bulk metals at
    Layer 3), so this is asked row by row.
    """
    layers = [column for column in LAYERS if column in frame.columns]
    if not layers:
        return pd.Series([''] * len(frame), index=frame.index)
    deepest = frame[layers[::-1]].astype(str).replace('nan', '')
    out = deepest.iloc[:, 0].copy()
    for column in deepest.columns[1:]:
        out = out.where(out != '', deepest[column])
    return out.fillna('')


def layer_holding(frame: pd.DataFrame, element: str) -> str:
    """Which layer column actually carries `element`, for the subtitle."""
    for column in ('Layer 4', 'Layer 3', 'Layer 2'):
        if column in frame.columns and (frame[column].astype(str) == element).any():
            return column
    return 'Layer 3'


def shallowest_of(frame: pd.DataFrame, resource: str | None):
    """
    A mask for one resource's own rows, at the shallowest depth it appears at.

    A resource can match at two depths at once -- a component called `copper`
    holding a material called `copper` -- and summing both counts it twice
    (found 2026-09-28: 141.0 M kg of copper against a true 70.5 M). A deeper
    row is a sub-quantity of its parent, so only the shallowest is taken.
    `resource` None means the flow's own total: the same rule, nothing to match.
    """
    depths = depth_of(frame)
    if resource is None:
        return depths == depths.min()
    match = resource_of(frame) == resource
    if not match.any():
        return match
    return match & (depths == depths[match].min())


def mass(frame: pd.DataFrame, element: str | None) -> float:
    """Total mass in a set of rows, without double counting the nesting."""
    if frame is None or len(frame) == 0:
        return 0.0
    frame = frame.copy()
    frame['Value'] = pd.to_numeric(frame['Value'])
    return float(frame.loc[shallowest_of(frame, element), 'Value'].sum())


def split_by(frame: pd.DataFrame, layers) -> dict[str, float]:
    """
    A set of rows broken down by the values of `layers` -- one layer, or two
    for component-and-alloy keys (`Frame · SteelAlloy`).

    Sums ONE depth: the deepest requested layer's, or the frame's shallowest if
    that is already deeper. What those rows do not cover is parent mass with no
    children there, returned as UNRESOLVED -- so the parts always add up to
    `mass(frame, None)`. Children heavier than their parent (a composition that
    does not close; 02_check_inputs reports it) are scaled down to the parent.
    """
    if isinstance(layers, str):
        layers = (layers,)
    if (frame is None or len(frame) == 0 or not layers
            or any(layer not in frame.columns for layer in layers)):
        return {}
    frame = frame.copy()
    frame['Value'] = pd.to_numeric(frame['Value'])
    total = mass(frame, None)
    if total <= 1e-12:
        return {}

    depths = depth_of(frame)
    wanted = max(max(LAYERS.index(layer) + 1 for layer in layers), int(depths.min()))
    rows = frame[depths == wanted]
    parts: dict[str, float] = {}
    if len(rows):
        names = rows[list(layers)].astype(str).replace('nan', '')
        complete = (names != '').all(axis=1)
        keys = names.agg(KEY_JOIN.join, axis=1)
        grouped = rows['Value'][complete].groupby(keys[complete]).sum()
        parts = {str(key): float(value) for key, value in grouped.items() if value > 1e-12}

    found = sum(parts.values())
    if found > total * (1 + 1e-9):
        parts = {key: value * total / found for key, value in parts.items()}
    elif total - found > 1e-9 * total:
        parts[UNRESOLVED] = total - found
    return parts


def _effective_split(flows: dict[str, pd.DataFrame], split: str) -> str:
    """
    Fall back gracefully when a case never populates a deeper requested layer
    anywhere (e.g. a 2-layer case asked for `component_material` -> `component`),
    while preserving `(not broken down)` whenever some flows do reach that depth.
    """
    if split == 'none' or split not in SPLITS:
        return 'none'
    if split == 'metal_wheel':
        return 'metal_wheel'
    populated: set[str] = set()
    for frame in flows.values():
        if frame is None or not len(frame):
            continue
        for col in ('Layer 2', 'Layer 3', 'Layer 4'):
            if col in frame.columns and (frame[col].astype(str).replace('nan', '') != '').any():
                populated.add(col)
    if split == 'component_material':
        if 'Layer 2' in populated and 'Layer 3' in populated:
            return 'component_material'
        if 'Layer 2' in populated:
            return 'component'
        return 'none'
    req = SPLITS[split]
    if all(col in populated for col in req):
        return split
    if split == 'material' and 'Layer 2' in populated:
        return 'component'
    return 'none'


def component_rows(frame: pd.DataFrame, component: str) -> pd.DataFrame:
    """One component's rows of a flow, at every depth (its row and its alloys)."""
    if frame is None or not len(frame) or 'Layer 2' not in frame.columns:
        return frame.iloc[0:0] if frame is not None else frame
    return frame[frame['Layer 2'].astype(str) == component]


# =============================================================================
# 3. NAMES
# =============================================================================
# A name in translations.csv always wins. When `plain_label` returns no more
# than the ID with its punctuation turned into spaces, nobody wrote one, and a
# name is made: from the flow ID and the case's process table for a flow, from
# the camelCase ID for a component or alloy.

def _untranslated(key: str, shown: str, scope: str = '') -> bool:
    """
    Whether `plain_label` only mechanically reformatted the ID (rather than
    finding an explicit entry in `translations.csv`).

    Compares both against the raw ID and against `humanize_name(key, scope)`,
    which strips leading `F<a>-<b>_` prefixes on flows. Anything explicitly
    written in `translations.csv` differs from both and is preserved.
    """
    flat = lambda text: re.sub(r'[^a-z0-9]', '', str(text).lower())
    f_shown = flat(shown)
    if f_shown == flat(key):
        return True
    try:
        from src.recovery_db import humanize_name
        if f_shown == flat(humanize_name(str(key), scope=scope)):
            return True
    except Exception:
        pass
    return False


def _label(key: str, *kinds: str) -> str:
    for kind in kinds:
        try:
            return plain_label(key, kind)
        except Exception:
            continue
    return str(key)


def readable(key: str) -> str:
    """
    `bevFrameMountingsAndCovers` -> `Frame mountings and covers`,
    `DriveUnit` -> `Drive unit`.

    Splits camelCase and PascalCase into plain words, dropping a short
    lower-case namespace prefix (<= 3 letters) while keeping acronyms and
    standard alphanumeric alloy/grade codes (`S235JR`, `EN AW-5754`, `CW024A`)
    verbatim.
    """
    text = str(key).strip()
    if not text:
        return text
    # Strip short lowercase namespace prefix on lowerCamelCase (e.g. `bevMotor` -> `Motor`).
    if re.fullmatch(r'[a-z]{2,3}[A-Z][A-Za-z0-9]*', text):
        m = re.match(r'^[a-z]{2,3}(?=[A-Z])', text)
        if m:
            text = text[m.end():]
    # Keep spaced strings with standard grade codes (e.g. `EN AW-5754`) untouched.
    if ' ' in text or '-' in text:
        return text
    try:
        from src.recovery_db import humanize_name
        return humanize_name(text)
    except Exception:
        pass
    if not re.fullmatch(r'[A-Za-z]+[A-Za-z0-9]*[A-Z][A-Za-z0-9]*', text):
        return text
    words = re.findall(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+', text)
    words = [w if (w.isupper() or len(w) <= 2) else w.lower() for w in words]
    out = ' '.join(words)
    return out[:1].upper() + out[1:]


def component_name(key: str) -> str:
    """A component in plain words."""
    if key == UNRESOLVED:
        return key
    shown = _label(key, 'component', 'material')
    return readable(key) if _untranslated(key, shown) else shown


def material_name(key: str) -> str:
    """An alloy or material in plain words."""
    if key == UNRESOLVED:
        return key
    shown = _label(key, 'material')
    return readable(key) if _untranslated(key, shown) else shown


def part_name(key: str, split: str) -> str:
    """A legend entry: `Frame · SteelAlloy`, Metal Wheel outcome, or one name."""
    if key == UNRESOLVED:
        return key
    if split == 'metal_wheel' and key in MW_OUTCOME_LABEL:
        return MW_OUTCOME_LABEL[key]
    if KEY_JOIN in key:
        parent, child = key.split(KEY_JOIN, 1)
        return f'{component_name(parent)}{KEY_JOIN}{material_name(child)}'
    return component_name(key) if split == 'component' else material_name(key)


def process_names(folder: str | None) -> dict[str, str]:
    """
    Process number -> name, from the case's own `processes` table.

    Supports both flow-keyed tables (`Input_FlowID`, `Output_FlowID`,
    `process`, `technology`) and number-keyed tables (a numeric process ID
    column plus a name column). Anything unreadable gives `{}` and bars fall
    back to `Process <n>` -- never an error.
    """
    if not folder:
        return {}
    try:
        from src import case_tables
        table = case_tables.read(folder, 'processes')
    except Exception as error:
        _say_once(folder, f'no process names: could not read the `processes` table ({error})')
        return {}
    if table is None or not len(table):
        _say_once(folder, 'no process names: the `processes` table is empty')
        return {}
    table = table.astype(str).replace('nan', '')

    flow_keyed = _names_from_flow_rows(table)
    if flow_keyed is not None:
        return flow_keyed

    # `3`, `3.0`, `P3`, `p3`, `Process 3` all mean process 3.
    clean = lambda column: (table[column].str.strip()
                            .str.replace(r'\.0$', '', regex=True)
                            .str.replace(r'^(?:process|proc|p)[\s_\-]*', '', regex=True,
                                         flags=re.IGNORECASE))
    number_col = next((c for c in table.columns
                       if (clean(c) != '').any()
                       and clean(c)[clean(c) != ''].str.fullmatch(r'\d+').all()), None)
    if number_col is None:
        _say_once(folder, f'no process names: no column of process numbers in the '
                          f'`processes` table (columns: {", ".join(map(str, table.columns))})')
        return {}
    ranked = [c for c in table.columns if c != number_col and any(
        word in str(c).lower() for word in ('name', 'label', 'description', 'process'))]
    ranked += [c for c in table.columns if c != number_col and c not in ranked]
    for column in ranked:
        names = table[column].str.strip()
        if (names != '').any() and not names.str.fullmatch(r'[\d.]*').all():
            return {n: name for n, name in zip(clean(number_col), names) if n and name}
    _say_once(folder, f'no process names: no column of names in the `processes` table '
                      f'(columns: {", ".join(map(str, table.columns))})')
    return {}


def _humanise(name: str) -> str:
    """`shredding_and_sorting` -> `Shredding and sorting`, unless translated."""
    shown = _label(name, 'process')
    if not _untranslated(name, shown):
        return shown
    text = re.sub(r'[_\s]+', ' ', str(name)).strip()
    return text[:1].upper() + text[1:]


def _names_from_flow_rows(table: pd.DataFrame) -> dict[str, str] | None:
    """
    A `processes` table keyed BY FLOW, one row per transfer:

        Input_FlowID  Output_FlowID   process                technology
        F2-3          F3-4_ferrous    shredding_and_sorting  shredder_magnetic
        F3-4_ferrous  F4-0_steel      steelmaking            EAF

    The process a row describes is the one between its two flows: the number
    the output flow leaves from (`F3-4_ferrous` leaves 3), or failing that the
    one the input flow goes to. Where every row of a process names the same
    technology it is added (`Steelmaking · EAF`); multi-technology stages stay
    as the process name alone.

    Returns None when the table does not look like this, so the number-keyed
    reading gets its turn.
    """
    columns = {str(c).strip().lower(): c for c in table.columns}
    output_col = columns.get('output_flowid') or columns.get('output_flow_id')
    input_col = columns.get('input_flowid') or columns.get('input_flow_id')
    name_col = next((columns[k] for k in ('process', 'process_name', 'name', 'label')
                     if k in columns), None)
    if name_col is None or (output_col is None and input_col is None):
        return None
    tech_col = columns.get('technology')

    names: dict[str, str] = {}
    techs: dict[str, set[str]] = {}
    for _, row in table.iterrows():
        number = None
        if output_col is not None:
            match = FLOW_ID.match(str(row[output_col]).strip())
            if match and match['a'] != '0':
                number = match['a']
        if number is None and input_col is not None:
            match = FLOW_ID.match(str(row[input_col]).strip())
            if match and match['b'] != '0':
                number = match['b']
        name = str(row[name_col]).strip()
        if number is None or not name:
            continue
        names.setdefault(number, name)
        if tech_col is not None:
            techs.setdefault(number, set()).add(str(row[tech_col]).strip())
    if not names:
        return None
    _norm = lambda s: re.sub(r'[^a-z0-9]+', ' ', str(s).lower().replace('&', ' and ')).strip()
    _stop = {'and', 'or', 'of', 'the', 'to', 'in', 'with', 'for', 'a'}
    out = {}
    for number, name in names.items():
        label_ = _humanise(name)
        used = {t for t in techs.get(number, set()) if t}
        if len(used) == 1 and len(techs.get(number, set())) == 1:
            tech = _humanise(next(iter(used)))
            lbl_norm = _norm(label_)
            tech_norm = _norm(tech)
            lbl_words = {w for w in lbl_norm.split() if w not in _stop}
            tech_words = [w for w in tech_norm.split() if w not in _stop]
            # Drop technology suffix when it duplicates words already in the process name
            # (e.g. `smelting and electrolytic refining` on `Copper smelting & refining`),
            # while keeping distinct technologies (e.g. `Steelmaking · EAF`, `Dismantling · Manual`).
            overlap = sum(1 for w in tech_words if w in lbl_words)
            redundant = (tech_norm in lbl_norm) or (len(tech_words) >= 2 and overlap >= len(tech_words) - 1)
            if not redundant:
                label_ = f'{label_}{TECH_JOIN}{tech}'
        out[number] = label_
    return out


_SAID: set[tuple[str, str]] = set()


def _say_once(folder: str, message: str) -> None:
    """Print a diagnostic once per case, not once per figure."""
    if (folder, message) not in _SAID:
        _SAID.add((folder, message))
        print(f'  {os.path.basename(str(folder).rstrip("/"))}: {message} -- bars say '
              f'`Process <n>`.')


def _process_label(number: str, processes: dict[str, str], short: bool = True) -> str:
    """
    A process's name. `short` (the default, for use inside other names such as
    `Slag from Steelmaking`) drops the technology; the bar itself shows it.
    """
    name = processes.get(number) or f'Process {number}'
    if short:
        name = name.split(TECH_JOIN)[0]
    return name[:1].upper() + name[1:]


def flow_name(node: str, processes: dict[str, str] | None = None) -> str:
    """
    A flow as a person would name it.

        F1-2            Collection → Dismantling
        F2-0_handoff    Handed off at Dismantling
        F3-4_ferrous    Ferrous → Steelmaking
        F3-0_loss       Loss at Shredding
        F4-0_slag       Slag from Steelmaking
    """
    shown = plain_label(node, 'flow')
    if not _untranslated(node, shown, 'flow'):
        return shown
    match = FLOW_ID.match(str(node))
    if not match:
        return shown
    processes = processes or {}
    a, b, what = match['a'], match['b'], match['what']
    process = lambda n: _process_label(n, processes)
    thing = (what or '').replace('_', ' ').strip()
    thing = thing[:1].upper() + thing[1:]
    low = (what or '').lower()
    if b == '0':
        proc_lbl = process(a)
        if any(word in low for word in HANDOFF_WORDS):
            name = f'Handed off at {proc_lbl}'
        elif not what:
            name = f'Leaving {proc_lbl}'
        elif low == 'loss':
            name = f'Loss at {proc_lbl}'
        elif (not any(word in low for word in LOSS_WORDS)
              and low in proc_lbl.lower()):
            name = f'Recovered {thing.lower()}'
        else:
            name = f'{thing} from {proc_lbl}'
    elif a == '0':
        name = f'{thing or "Input"} → {process(b)}'
    elif what:
        name = f'{thing} → {process(b)}'
    else:
        name = f'{process(a)} → {process(b)}'
    return name[:1].upper() + name[1:]


def flow_names(nodes, folder: str | None) -> dict[str, str]:
    """`flow_name` for every node, reading the process table once."""
    processes = process_names(folder)
    return {node: flow_name(node, processes) for node in nodes}


# =============================================================================
# 4. COLOURS
# =============================================================================

def _hex(rgb) -> str:
    return '#%02x%02x%02x' % tuple(int(round(255 * c)) for c in rgb[:3])


def _colour_pool() -> list[str]:
    """
    Verified CVD-safe qualitative base colours for Sankey ribbon families.
    Starts with `RIBBON_SAFE_PALETTE` (every pair passes CAM02-UCS normal >= 21.0
    and protan/deutan CVD >= 10.5 alongside recovered green and loss red).
    """
    from matplotlib import colormaps
    tab = colormaps['tab20']
    fallback = [_hex(tab(i)) for i in range(0, 20, 2)] + [_hex(tab(i)) for i in range(1, 20, 2)]
    taken = {RECOVERED_BAR.lower(), LOSS_BAR.lower()}
    ordered = list(dict.fromkeys(list(RIBBON_SAFE_PALETTE) + list(CVD_EXTENDED_POOL) + fallback))
    return [c for c in ordered if c.lower() not in taken]


def _alpha_step(step: int, of: int) -> float:
    """
    Opacity shade for the `step`-th of `of` bands sharing one component's
    verified base RGB colour. Alternating high/low ends gives crisp visual
    separation between neighbouring bands while preserving exact FigureTests
    CVD palette compliance (same base RGB -> zero colour collisions).
    """
    if of <= 1:
        return 0.84
    if of == 2:
        return 0.88 if step == 0 else 0.44
    levels = np.linspace(0.90, 0.34, of)
    order = list(dict.fromkeys(
        i for pair in zip(range(of), range(of - 1, -1, -1)) for i in pair
    ))[:of]
    return float(levels[order[step]])


def _shade(colour: str, step: int, of: int) -> str:
    """Kept for callers importing `_shade`; ribbon shading now uses `_alpha_step`."""
    from matplotlib.colors import to_rgb
    if of <= 1 or (of == 2 and step == 0):
        return colour
    hue, base_l, sat = colorsys.rgb_to_hls(*to_rgb(colour))
    low_l = max(0.46, min(0.56, base_l - 0.08)) if of == 2 else 0.34
    high_l = 0.87 if of == 2 else 0.78
    levels = np.linspace(low_l, high_l, of)
    order = list(dict.fromkeys(i for pair in zip(range(of), range(of - 1, -1, -1))
                               for i in pair))[:of]
    level = float(levels[order[step]])
    hue = (hue + 0.032 * (order[step] - (of - 1) / 2) / max(of - 1, 1)) % 1.0
    sat = min(1.0, sat * (1.04 if level < 0.58 else 0.88))
    return _hex(colorsys.hls_to_rgb(hue, level, sat))


def _is_rest(name: str) -> bool:
    return str(name).strip().lower() == 'rest'


def _part_styles(
    keys: list[str],
    split: str = 'component_material',
) -> tuple[dict[str, str], dict[str, str], dict[str, float]]:
    """
    Return `(band_colours, component_families, band_alphas)`:
      - `component_material`: one verified CVD-safe base colour per component,
        distinct opacity (`band_alphas`) per alloy inside that component.
      - `material`: groups alloys by canonical material family via
        `material_rules.csv` so each base-metal family shares one verified
        CVD-safe base colour with distinct opacity steps per grade.
      - `component` / `element`: one verified base colour per key.
      - `UNRESOLVED` and `rest` are pure neutral grey.
    """
    pool = iter(_colour_pool() * 4)
    members: dict[str, list[str]] = {}
    group_of: dict[str, str] = {}

    if split == 'component_material':
        for key in keys:
            if KEY_JOIN in key:
                parent = key.split(KEY_JOIN, 1)[0]
                group_of[key] = parent
                members.setdefault(parent, []).append(key)
    elif split == 'material' and len(keys) > len(RIBBON_SAFE_PALETTE):
        try:
            from src.recovery_db import classify_material_detail, read_material_rules
            rules = read_material_rules()
        except Exception:
            rules = None
        for key in keys:
            if key == UNRESOLVED or _is_rest(key):
                continue
            if rules is not None:
                info = classify_material_detail(key, 'material', rules=rules)
                fam = str(info.get('canonical_resource', '') or 'other').lower()
            else:
                fam = key
            group_of[key] = fam
            members.setdefault(fam, []).append(key)

    colours: dict[str, str] = {}
    alphas: dict[str, float] = {}
    families: dict[str, str] = {}
    bar_families: dict[str, str] = {}

    for key in keys:
        if key == UNRESOLVED:
            colours[key] = GREY_UNRESOLVED
            alphas[key] = 0.72
        elif key in group_of:
            parent = group_of[key]
            child = key.split(KEY_JOIN, 1)[1] if KEY_JOIN in key else key
            if parent not in families:
                families[parent] = GREY_REST if _is_rest(parent) else next(pool)
            if _is_rest(child):
                colours[key] = GREY_REST
                alphas[key] = 0.72
            else:
                colours[key] = families[parent]
                non_rest = [k for k in members[parent]
                            if not _is_rest(k.split(KEY_JOIN, 1)[1] if KEY_JOIN in k else k)]
                idx = non_rest.index(key) if key in non_rest else 0
                alphas[key] = _alpha_step(idx, max(1, len(non_rest)))
            bar_families.setdefault(parent, families[parent])
        elif _is_rest(key):
            colours[key] = GREY_REST
            alphas[key] = 0.72
        else:
            colours[key] = next(pool)
            alphas[key] = 0.82
            families[key] = colours[key]
            bar_families[key] = colours[key]
    return colours, bar_families, alphas


def part_colours(keys: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """
    One colour per band key, in the order given (largest first), and one base
    colour per component.
    """
    colours, bar_families, _ = _part_styles(keys, 'component_material')
    return colours, bar_families


def _role_colour(node: str, roles: dict[str, str] | None, sources: set[str]) -> str:
    """
    Semantic bar colour:
      - Process / intermediate stages: dark neutral grey (`#4a4a4a`) so bar
        colours never collide with chromatic ribbon bands.
      - Recovered metal outputs: USWDS Grade 60 green (`#146947`).
      - Loss / slag / dross outputs: USWDS Grade 60 terracotta red (`#a72f10`).
      - Handed-off / external outputs: light neutral grey (`#d4d4d4`, outlined).
    """
    role = (roles or {}).get(node, '').lower()
    if role == 'recovered':
        return RECOVERED_BAR
    if role == 'loss':
        return LOSS_BAR
    if role == 'handoff':
        return HANDOFF_BAR
    if role in ('intermediate', 'inflow'):
        return PROCESS_BAR
    low = node.lower()
    if any(word in low for word in HANDOFF_WORDS):
        return HANDOFF_BAR
    if any(word in low for word in LOSS_WORDS):
        return LOSS_BAR
    if node not in sources:
        return RECOVERED_BAR
    return PROCESS_BAR


# Kept under its old name for anything that imports it.
_sankey_node_colour = _role_colour


# =============================================================================
# 5. THE PICTURE AS DATA
# =============================================================================

@dataclass
class Sankey:
    """Everything `render` needs, built by `process_sankey` or `flow_sankey`."""
    nodes: dict[str, float]                       # bar -> mass
    links: list[tuple[str, str, float]]           # (from bar, to bar, mass)
    names: dict[str, str] = field(default_factory=dict)
    roles: dict[str, str] = field(default_factory=dict)
    node_colours: dict[str, str] = field(default_factory=dict)
    ribbon_colours: dict[str, str] = field(default_factory=dict)
    segments: dict[tuple[str, str], dict[str, float]] | None = None
    node_draws: dict[str, np.ndarray] = field(default_factory=dict)
    link_draws: dict[tuple[str, str], np.ndarray] = field(default_factory=dict)
    counted: str = ''
    band_order: list[str] = field(default_factory=list)       # legend order
    band_colours: dict[str, str] = field(default_factory=dict)
    band_alphas: dict[str, float] = field(default_factory=dict)
    link_labels: dict[tuple[str, str], str] = field(default_factory=dict)
    node_sublines: dict[str, list[str]] = field(default_factory=dict)
    column_headers: dict[int, str] = field(default_factory=dict)
    process_labels: dict[str, str] = field(default_factory=dict)


@dataclass
class Piece:
    """One ribbon's worth of a flow: the whole flow, or one component of it."""
    component: str | None
    value: float
    parts: dict[str, float] | None = None
    draws: np.ndarray | None = None


def flow_labels_enabled(params: Params | None = None) -> bool:
    """`figures.sankey_flow_labels`: print collision-checked names on major ribbons."""
    if params is None:
        try:
            params = current()
        except Exception:
            return True
    val = getattr(getattr(params, 'figures', None), 'sankey_flow_labels', True)
    return bool(val)


def node_mode(params: Params | None = None) -> str:
    """`figures.sankey_nodes`: 'process' (default) or 'flow'."""
    value = _setting(params, 'sankey_nodes', 'process')
    return value if value in ('process', 'flow') else 'process'


def split_mode(params: Params | None = None) -> str:
    """`figures.sankey_split`: what deterministic total.png's ribbons are split by."""
    value = _setting(params, 'sankey_split', DEFAULT_SPLIT)
    return value if value in SPLITS else DEFAULT_SPLIT


def detail_levels(params: Params | None = None) -> tuple[str, ...]:
    """`figures.sankey_detail`: extra total_by_<level> figures. Default none."""
    if params is None:
        try:
            params = current()
        except Exception:
            return ()
    setting = getattr(getattr(params, 'figures', None), 'sankey_detail', None)
    if setting is None:
        return ()
    if isinstance(setting, str):
        setting = setting.replace(';', ',').split(',')
    levels = tuple(str(level).strip().lower() for level in setting if str(level).strip())
    unknown = [level for level in levels if level not in SPLITS or level == 'none']
    if unknown:
        print(f'  figures.sankey_detail: ignoring {", ".join(unknown)} '
              f'(choose from {", ".join(k for k in SPLITS if k != "none")})')
    return tuple(level for level in levels if level in SPLITS and level != 'none')


def _setting(params, name: str, default: str) -> str:
    if params is None:
        try:
            params = current()
        except Exception:
            return default
    value = getattr(getattr(params, 'figures', None), name, None)
    return str(value).strip().lower() if value not in (None, '') else default


def component_stage(flow_depths: dict[str, int], setting=None) -> str | None:
    """
    WHICH PROCESS TAKES THE PRODUCT APART: the first where what arrives is
    whole products (depth 1) and what leaves is components (depth 2+).
    `setting` overrides it with a process number, or 'none' for no component bars.
    """
    if setting not in (None, ''):
        text = str(setting).strip().lower()
        if text in ('none', 'no', 'false', 'off', '0'):
            return None
        return text.lstrip('p')
    into: dict[str, list[int]] = {}
    out_of: dict[str, list[int]] = {}
    for flow, depth in flow_depths.items():
        match = FLOW_ID.match(str(flow))
        if match:
            out_of.setdefault(match['a'], []).append(depth)
            into.setdefault(match['b'], []).append(depth)
    for number in sorted(set(into) & set(out_of) - {'0'}, key=int):
        if max(into[number]) <= 1 and min(out_of[number]) >= 2:
            return number
    return None


def processes_by_component(flow_ids, stage: str | None, setting=None) -> set[str]:
    """
    WHICH PROCESSES ARE DRAWN ONCE PER COMPONENT, so their outputs keep saying
    which component they came from.

    By default the processes fed directly from the dismantling stage.
    `figures.sankey_by_component` overrides it: process numbers (`'3'`,
    `'3, 4'`), or `'none'`.
    """
    if setting not in (None, ''):
        if isinstance(setting, (list, tuple, set)):
            items = [str(x) for x in setting]
        else:
            items = str(setting).replace(';', ',').split(',')
        items = [x.strip().lower().lstrip('p') for x in items if x.strip()]
        if not items or items[0] in ('none', 'no', 'false', 'off'):
            return set()
        return {x for x in items if x.isdigit() and x != '0'}
    if stage is None:
        return set()
    out = set()
    for flow in flow_ids:
        match = FLOW_ID.match(str(flow))
        if match and match['a'] == stage and match['b'] != '0':
            out.add(match['b'])
    return out


def _by_component_setting(params=None):
    if params is None:
        try:
            params = current()
        except Exception:
            return None
    return getattr(getattr(params, 'figures', None), 'sankey_by_component', None)


def _components_setting(params=None):
    if params is None:
        try:
            params = current()
        except Exception:
            return None
    return getattr(getattr(params, 'figures', None), 'sankey_components_after', None)


def _bar(number: str) -> str:
    return f'P{number}'


def _is_process(bar: str) -> bool:
    return bar.startswith('P') and bar[1:].isdigit()


def _is_component(bar: str) -> bool:
    """A bar that belongs to one component: C<n>:<c> or S<n>:<c>."""
    return bar[:1] in ('C', 'S') and ':' in bar


def assemble(pieces: dict[str, list[Piece]], processes: dict[str, str],
             roles: dict[str, str] | None = None, split: bool = False,
             stage: str | None = None,
             by_component: frozenset[str] | set[str] = frozenset()) -> Sankey | None:
    """
    Flows (as pieces) -> process bars, component bars and output bars.

    Two kinds of component bar:
      C<stage>:<component>   after the process that takes the product apart
                             (`stage`): Dismantling → Component → ...
      S<n>:<component>       a process in `by_component` drawn ONCE PER
                             COMPONENT instead of as one bar -- Shredding:
                             Frame, Shredding: Motor -- so what leaves it still
                             shows which component it came from.

    A flow F<a>-<b> becomes a ribbon from process a to process b. One cut into
    components goes through a bar per component on the way. A flow to 0 ends
    on an output bar named after it; one from 0 starts on an input bar.
    Returns None if any flow ID does not match `F<a>-<b>[_<what>]`.
    """
    parsed = {flow: FLOW_ID.match(str(flow)) for flow in pieces}
    if not parsed or any(match is None for match in parsed.values()):
        return None
    roles = roles or {}

    links: dict[tuple[str, str], float] = {}
    segments: dict[tuple[str, str], dict[str, float]] = {}
    link_draws: dict[tuple[str, str], np.ndarray] = {}
    link_labels: dict[tuple[str, str], str] = {}
    names: dict[str, str] = {}
    bar_roles: dict[str, str] = {}

    def _stream_tag(flow: str) -> str:
        """Short plain-English stream name for a ribbon from its flow ID suffix."""
        m = parsed[flow]
        what = (m['what'] or '').strip() if m else ''
        if not what:
            return ''
        shown = plain_label(flow, 'flow')
        if not _untranslated(flow, shown, 'flow'):
            return shown
        low = what.lower()
        if low == 'loss':
            return 'Sorting loss'
        clean = what.replace('_', ' ').strip()
        return clean[:1].upper() + clean[1:]

    def add(pair: tuple[str, str], piece: Piece, stream_lbl: str = ''):
        links[pair] = links.get(pair, 0.0) + piece.value
        if stream_lbl and pair not in link_labels:
            link_labels[pair] = stream_lbl
        if split:
            merged = segments.setdefault(pair, {})
            for key, share in (piece.parts or {}).items():
                merged[key] = merged.get(key, 0.0) + share
        if piece.draws is not None:
            link_draws[pair] = link_draws.get(pair, 0) + piece.draws

    for flow, flow_pieces in pieces.items():
        a, b = parsed[flow]['a'], parsed[flow]['b']
        stream_lbl = _stream_tag(flow)
        if a == '0':
            source = flow
            names[source] = flow_name(flow, processes)
        else:
            source = _bar(a)
            names[source] = _process_label(a, processes, short=False)
        if b == '0':
            target = flow
            names[target] = flow_name(flow, processes)
            if flow in roles:
                bar_roles[target] = roles[flow]
        else:
            target = _bar(b)
            names[target] = _process_label(b, processes, short=False)

        for piece in flow_pieces:
            if piece.value <= 1e-12:
                continue
            component = piece.component
            if component is None:
                add((source, target), piece, stream_lbl)
                continue
            start, end = source, target
            if a in by_component:
                start = f'S{a}:{component}'
                names[start] = f'{_process_label(a, processes)}: {component_name(component)}'
            if b in by_component:
                end = f'S{b}:{component}'
                names[end] = f'{_process_label(b, processes)}: {component_name(component)}'
            if a == stage and a not in by_component:
                middle = f'C{a}:{component}'
                names[middle] = component_name(component)
                add((start, middle), piece, '')
                add((middle, end), piece, stream_lbl)
            else:
                add((start, end), piece, stream_lbl)

    if not links:
        return None
    used = {bar for pair in links for bar in pair}
    names = {bar: name for bar, name in names.items() if bar in used}

    # If a `by_component` process has only ONE component entering it (e.g. an
    # electronics-only treatment stage), use the clean process name alone rather
    # than repeating `<Process>: <Component>`.
    s_groups: dict[str, list[str]] = {}
    for bar in used:
        if bar.startswith('S') and ':' in bar:
            pnum = bar[1:].split(':', 1)[0]
            s_groups.setdefault(pnum, []).append(bar)
    for pnum, bars_in_p in s_groups.items():
        if len(bars_in_p) == 1:
            names[bars_in_p[0]] = _process_label(pnum, processes, short=True)

    # A PROCESS NOBODY NAMED THAT NOTHING ENTERS is where the inflow starts
    # (process 1: the processes table only lists transfers, and nothing is
    # transferred into it). Call it after the flow leaving it if
    # translations.csv names that flow, else `Inflow`.
    targets = {t for _, t in links}
    for bar in list(names):
        if _is_process(bar) and bar[1:] not in processes and bar not in targets:
            leaving_ = [f for f in pieces if parsed[f] and parsed[f]['a'] == bar[1:]]
            shown = [plain_label(f, 'flow') for f in leaving_]
            given = [x for f, x in zip(leaving_, shown) if not _untranslated(f, x, 'flow')]
            names[bar] = given[0] if len(given) == 1 else 'Inflow'

    # TWO TERMINAL FLOW BARS, ONE NAME -- e.g. `Slag` from steelmaking and
    # `Slag` from copper smelting, when translations.csv names both `Slag`.
    # Only compare flow bars against other flow bars so a component bar like
    # `Refrigerants` never triggers a redundant suffix on terminal `Refrigerants`.
    seen: dict[str, list[str]] = {}
    for bar, name in names.items():
        if not _is_process(bar) and not _is_component(bar):
            seen.setdefault(name.strip().lower(), []).append(bar)
    for bars in seen.values():
        if len(bars) < 2:
            continue
        for bar in bars:
            match = FLOW_ID.match(bar)
            if match and match['a'] != '0':
                names[bar] = f'{names[bar]} ({_process_label(match["a"], processes)})'

    into: dict[str, float] = {}
    out_of: dict[str, float] = {}
    draws_in: dict[str, np.ndarray] = {}
    draws_out: dict[str, np.ndarray] = {}
    for (source, target), value in links.items():
        out_of[source] = out_of.get(source, 0.0) + value
        into[target] = into.get(target, 0.0) + value
        if (source, target) in link_draws:
            draws_out[source] = draws_out.get(source, 0) + link_draws[(source, target)]
            draws_in[target] = draws_in.get(target, 0) + link_draws[(source, target)]

    # A bar's mass is what passes through it -- the larger side, so a bar is
    # never thinner than a ribbon touching it.
    bars = set(into) | set(out_of)
    nodes = {bar: max(into.get(bar, 0.0), out_of.get(bar, 0.0)) for bar in bars}
    node_draws = {}
    for bar in bars:
        side = draws_out if out_of.get(bar, 0.0) >= into.get(bar, 0.0) else draws_in
        if bar in side:
            node_draws[bar] = side[bar]

    def order(bar: str):
        if _is_process(bar):
            return (0, int(bar[1:]), '')
        if _is_component(bar):
            m = re.match(r'[CS](\d+)', bar)
            return (1, int(m.group(1)) if m else 0, bar)
        return (2, 0, bar)

    nodes = {bar: nodes[bar] for bar in sorted(nodes, key=order)}
    for bar in nodes:
        if _is_process(bar) or _is_component(bar):
            bar_roles[bar] = 'intermediate'

    n_bars = len(nodes)
    n_parts = sum(1 for bar in nodes if _is_component(bar))
    counted = (f'{n_bars - n_parts} processes and outputs'
               + (f', {n_parts} per-component bar{"s" if n_parts != 1 else ""}' if n_parts else '')
               + f', {len(links)} ribbons')
    return Sankey(nodes=nodes, links=[(s, t, v) for (s, t), v in links.items()],
                  names=names, roles=bar_roles,
                  segments=segments if split else None,
                  node_draws=node_draws, link_draws=link_draws, counted=counted,
                  link_labels=link_labels,
                  process_labels={n: _process_label(n, processes, short=True) for n in processes})


def _deterministic_pieces(flows: dict[str, pd.DataFrame], resource: str | None,
                          layers: tuple[str, ...], cut: set[str]) -> dict[str, list[Piece]]:
    """
    Each flow as pieces: whole, or one per component if it leaves a process in
    `cut` (the dismantling stage, and every process drawn per component).
    """
    pieces = {}
    for flow, frame in flows.items():
        total = mass(frame, resource)
        if total <= 1e-12:
            continue
        match = FLOW_ID.match(str(flow))
        components = []
        if match and match['a'] in cut and 'Layer 2' in frame.columns:
            components = [c for c in frame['Layer 2'].astype(str).unique() if c not in ('', 'nan')]
        if not components:
            pieces[flow] = [Piece(None, total, split_by(frame, layers) if layers else None)]
            continue
        flow_pieces = []
        for component in components:
            rows = component_rows(frame, component)
            value = mass(rows, resource)
            if value > 1e-12:
                flow_pieces.append(Piece(component, value,
                                         split_by(rows, layers) if layers else None))
        missing = total - sum(piece.value for piece in flow_pieces)
        if missing > 1e-9 * total:
            flow_pieces.append(Piece(UNRESOLVED, missing,
                                     {UNRESOLVED: missing} if layers else None))
        pieces[flow] = flow_pieces
    return pieces


def process_sankey(flows: dict[str, pd.DataFrame], resource: str | None = None,
                   split: str = DEFAULT_SPLIT, processes: dict[str, str] | None = None,
                   roles: dict[str, str] | None = None, params: Params | None = None) -> Sankey | None:
    """The deterministic picture with processes as bars. None if flow IDs are not `F<a>-<b>`."""
    eff_split = _effective_split(flows, split) if resource is None else 'none'
    layers = () if eff_split == 'metal_wheel' else SPLITS.get(eff_split, ())
    depths = {flow: int(depth_of(frame).min()) for flow, frame in flows.items()
              if frame is not None and len(frame)}
    stage = component_stage(depths, _components_setting(params))
    split_up = processes_by_component(flows, stage, _by_component_setting(params))
    cut = ({stage} if stage else set()) | split_up
    pieces = _deterministic_pieces(flows, resource, layers, cut)
    sankey = assemble(pieces, processes or {}, roles, split=bool(layers),
                      stage=stage, by_component=split_up)
    if sankey is None:
        return None
    _colour(sankey, eff_split if layers else 'none')
    return sankey


def flow_sankey(edges, flows, resource: str | None = None, split: str = 'none',
                names: dict[str, str] | None = None,
                roles: dict[str, str] | None = None) -> Sankey | None:
    """Flow-mode picture: one bar per flow, ribbons are transfers between flows."""
    eff_split = _effective_split(flows, split) if resource is None else 'none'
    layers = () if eff_split == 'metal_wheel' else SPLITS.get(eff_split, ())
    nodes = {flow: mass(frame, resource) for flow, frame in flows.items()}
    nodes = {flow: value for flow, value in nodes.items() if value > 1e-12}
    links, segments = [], {}
    for (source, target), frame in edges.items():
        if source not in nodes or target not in nodes:
            continue
        value = mass(frame, resource)
        if value <= 1e-12:
            continue
        links.append((source, target, value))
        if layers:
            segments[(source, target)] = split_by(frame, layers)
    if not links:
        return None
    sankey = Sankey(nodes=nodes, links=links, names=dict(names or {}),
                    roles=dict(roles or {}), segments=segments if layers else None,
                    counted=f'{len(nodes)} flows, {len(links)} transfers')
    _colour(sankey, eff_split if layers else 'none')
    return sankey


def _colour(sankey: Sankey, split: str) -> None:
    """
    Fix every band's colour/opacity and keep ALL intermediate bars neutral grey:
      - Process bars (`P<n>`): dark neutral grey (`PROCESS_BAR`).
      - Component / per-component bars (`C<n>:<c>`, `S<n>:<c>`): medium neutral
        grey (`COMPONENT_BAR`), so bar colour never collides with ribbon colour.
      - On unsplit Sankeys, per-component hues are stored in `ribbon_colours`
        so ribbons still distinguish components while bars stay neutral grey.
    """
    totals: dict[str, float] = {}
    for parts in (sankey.segments or {}).values():
        for key, share in parts.items():
            totals[key] = totals.get(key, 0.0) + share
    comp_bars = [bar for bar in sankey.nodes if _is_component(bar)]
    for bar in sankey.nodes:
        if _is_process(bar):
            sankey.node_colours[bar] = PROCESS_BAR
        elif _is_component(bar):
            sankey.node_colours[bar] = COMPONENT_BAR

    if sankey.segments is not None and totals:
        # NEGLIGIBLE BANDS ARE DROPPED: anything under a millionth of the
        # whole would be an invisible sliver and a legend line reading 0.0.
        # Their mass stays in the ribbon; it just is not drawn as a band.
        whole = sum(totals.values()) or 1.0
        tiny = {k for k, v in totals.items() if v < 1e-6 * whole}
        for parts in sankey.segments.values():
            for key in tiny & set(parts):
                parts.pop(key)
        totals = {k: v for k, v in totals.items() if k not in tiny}
        keys = sorted((k for k in totals if k != UNRESOLVED), key=lambda k: -totals[k])
        if split == 'component_material':
            family: dict[str, float] = {}
            for key in keys:
                parent = key.split(KEY_JOIN)[0]
                family[parent] = family.get(parent, 0.0) + totals[key]
            keys.sort(key=lambda k: (_is_rest(k.split(KEY_JOIN)[0]),
                                     -family[k.split(KEY_JOIN)[0]],
                                     k.split(KEY_JOIN)[0], -totals[k]))
        if UNRESOLVED in totals:
            keys.append(UNRESOLVED)
        colours, families, alphas = _part_styles(keys, split)
        sankey.band_order = keys
        sankey.band_colours = colours
        sankey.band_alphas = alphas
        for bar in comp_bars:
            component = bar.split(':', 1)[1]
            if split in ('component', 'component_material') and component in families:
                sankey.ribbon_colours[bar] = families[component]
        return

    sankey.band_order, sankey.band_colours, sankey.band_alphas = [], {}, {}
    if comp_bars:
        size: dict[str, float] = {}
        for bar in comp_bars:
            component = bar.split(':', 1)[1]
            size[component] = size.get(component, 0.0) + sankey.nodes[bar]
        keys = sorted((c for c in size if c != UNRESOLVED), key=lambda c: -size[c])
        if UNRESOLVED in size:
            keys.append(UNRESOLVED)
        colours, _, _ = _part_styles(keys, 'component')
        for bar in comp_bars:
            sankey.ribbon_colours[bar] = colours[bar.split(':', 1)[1]]


def _terminal_resources_from_flows(
    flows: dict[str, pd.DataFrame],
    resource: str | None = None,
) -> dict[str, dict[str, float]]:
    """Leaf `{resource: mass}` breakdown for every flow in deterministic `flows`."""
    from src.report import _leaf_rows

    out: dict[str, dict[str, float]] = {}
    for fid, frame in flows.items():
        if frame is None or not len(frame):
            continue
        sub = frame
        if resource is not None:
            mask = shallowest_of(frame, resource)
            sub = frame[mask]
        else:
            sub = _leaf_rows(frame)
        if sub.empty:
            continue
        res_col = resource_of(sub)
        vals = pd.to_numeric(sub['Value'], errors='coerce').fillna(0.0)
        bucket: dict[str, float] = {}
        for r, v in zip(res_col, vals):
            r_s = str(r).strip()
            fv = float(v)
            if r_s and fv > 1e-12:
                bucket[r_s] = bucket.get(r_s, 0.0) + fv
        if bucket:
            out[str(fid)] = bucket
    return out


def _terminal_resources_from_run(
    run,
    year,
    resource: str | None = None,
) -> dict[str, dict[str, float]]:
    """Leaf `{resource: mean_mass}` breakdown per flow for one year of a `MonteCarloRun`."""
    from src.report import _leaf_rows

    keys = run.keys
    if keys is None or keys.empty or run.values.size == 0:
        return {}
    same_year = keys['Year'].astype(str).to_numpy() == str(year)
    if not same_year.any():
        return {}
    sub = keys.loc[same_year].copy()
    sub['__mean'] = run.values[same_year].mean(axis=1)
    if resource is not None:
        mask = shallowest_of(sub, resource)
        sub = sub[mask]
    else:
        sub = _leaf_rows(sub)
    if sub.empty:
        return {}
    sub['__res'] = resource_of(sub)
    out: dict[str, dict[str, float]] = {}
    for (fid, r), grp in sub.groupby(['Stock/Flow ID', '__res'], sort=False):
        r_s = str(r).strip()
        mv = float(grp['__mean'].sum())
        if r_s and mv > 1e-12:
            out.setdefault(str(fid), {})[r_s] = mv
    return out


def _apply_metal_wheel_to_sankey(
    sankey: Sankey,
    case_folder: str | None,
    terminal_resources: dict[str, dict[str, float]],
    *,
    tcs: pd.DataFrame | None = None,
    roles: dict[str, str] | None = None,
    band_by_metal_wheel: bool = False,
    annotate_bars: bool = True,
) -> bool:
    """
    Overlay UNEP (2013) Metal Wheel outcomes onto an assembled `Sankey`.

    - Annotates smelter process bars (`P4`, `P5`, ...) with their Metal Wheel
      carrier symbol (`· Fe wheel`, `· Cu wheel`, `· Al wheel`) and terminal
      metallurgical output bars with their active Metal Wheel outcome tag
      (`· R1 Carrier`, `· R2 Alloy`, `· R2 Tramp*`, `· R3 Byproduct`, `· R4 Lost`).
    - When `band_by_metal_wheel=True`, backward-propagates exact terminal
      Metal Wheel fate shares through the DAG so every ribbon from collection
      to final output is colour-coded by its final UNEP Metal Wheel outcome.

    Returns True when at least one metallurgical carrier system was found.
    """
    if not case_folder or not os.path.isdir(case_folder):
        return False
    from src import case_tables
    from src.recovery_db import lookup_metal_wheel
    from src.report import (
        _carrier_edges,
        _case_local_db,
        _resolve_tc_type_map,
        _tc_type_for_row,
    )

    if tcs is None and case_tables.exists(case_folder, 'TCs'):
        try:
            tcs = case_tables.read(case_folder, 'TCs')
        except Exception:
            tcs = pd.DataFrame()
    if tcs is None or tcs.empty:
        return False

    local_db = _case_local_db(case_folder)
    tc_type_map, flow_meta, wheel, rules = _resolve_tc_type_map(
        tcs, case_folder, local_db=local_db,
    )
    edges = _carrier_edges(tcs, case_folder, wheel, rules, local_db=local_db)
    if not edges or wheel.empty:
        return False

    # Carrier symbol per carrier_system (e.g. Fe_steel -> Fe, REE_magnet -> REE)
    hub_by_csys: dict[str, str] = {}
    for csys in {e['carrier_system'] for e in edges}:
        sub = wheel[wheel['carrier_system'].str.lower() == csys.lower()]
        r1 = sub[sub['wheel_ring'].astype(str).str.startswith('1_')]
        if len(r1) == 1:
            hub_by_csys[csys] = str(r1['element'].iloc[0]).strip()
        else:
            hub_by_csys[csys] = str(csys).split('_')[0]

    carrier_by_outflow: dict[str, tuple[str, str, str]] = {}
    carrier_by_proc: dict[str, tuple[str, str]] = {}
    for e in edges:
        csys = e['carrier_system']
        sym = hub_by_csys.get(csys, csys.split('_')[0])
        carrier_by_outflow[e['output_flow']] = (csys, e['role'], sym)
        m = FLOW_ID.match(e['output_flow'])
        if m and m['a'] != '0':
            carrier_by_proc[m['a']] = (csys, sym)

    eff_roles = dict(roles or {})
    for bar, rl in sankey.roles.items():
        eff_roles.setdefault(bar, rl)

    def _classify_pair(out_flow: str, res: str) -> str:
        if out_flow in carrier_by_outflow:
            csys, role, _ = carrier_by_outflow[out_flow]
            if role == 'loss':
                return 'R4_metallurgical_loss'
            if res.lower() == 'rest':
                return 'R4_metallurgical_loss'
            mw = lookup_metal_wheel(csys, res, '', metal_wheel=wheel, rules=rules)
            tc_t = _tc_type_for_row(out_flow, res, tc_type_map, flow_meta, wheel, rules)
            if mw is None:
                return 'R1_carrier'
            ring = str(mw.get('wheel_ring', '')).strip()
            tramp = str(mw.get('tramp_risk', 'none')).strip().lower()
            if ring == '4_lost_slag_gas':
                return 'R4_metallurgical_loss'
            if ring == '3_byproduct_dust_slag':
                return 'R3_byproduct'
            if ring == '2_dissolve_refinable' and tc_t != 'retention':
                return 'R2_refinable'
            if tc_t == 'retention' or ring == '2_dissolve_alloy':
                return 'R2_tramp' if tramp == 'high' else 'R2_alloy'
            return 'R1_carrier'
        role = eff_roles.get(out_flow, '').lower()
        if not role:
            low = out_flow.lower()
            if any(w in low for w in HANDOFF_WORDS):
                role = 'handoff'
            elif any(w in low for w in LOSS_WORDS):
                role = 'loss'
            else:
                role = 'recovered'
        if role == 'handoff':
            return 'handoff'
        if role == 'loss':
            return 'pre_smelter_loss'
        return 'recovered_other'

    # Compute terminal outcome breakdown for every sink bar (no outgoing links).
    sources_set = {s for s, _, _ in sankey.links}
    sink_bars = [b for b in sankey.nodes if b not in sources_set]
    terminal_fate: dict[str, dict[str, float]] = {}
    for bar in sink_bars:
        res_map = terminal_resources.get(bar, {})
        fates: dict[str, float] = {}
        for res, mval in res_map.items():
            k = _classify_pair(bar, res)
            fates[k] = fates.get(k, 0.0) + mval
        if not fates:
            k = _classify_pair(bar, 'rest')
            fates[k] = sankey.nodes[bar]
        # Scale gently to exact bar mass so node mass balance is bit-for-bit closed.
        tot_f = sum(fates.values())
        if tot_f > 1e-12:
            scale = sankey.nodes[bar] / tot_f
            fates = {k: v * scale for k, v in fates.items() if v * scale > 1e-12}
        terminal_fate[bar] = fates

    # Annotate carrier process bars and metallurgical sink bars ONLY on
    # Metal Wheel Sankeys (where the legend explains Rings 1-4), keeping
    # general material-flow Sankeys free of unexplained `R1`/`R4` codes.
    if annotate_bars and band_by_metal_wheel:
        for bar in list(sankey.names):
            cur = sankey.names[bar]
            if _is_process(bar) and bar[1:] in carrier_by_proc:
                _, sym = carrier_by_proc[bar[1:]]
                tag = f'{sym} wheel'
                if tag.lower() not in cur.lower():
                    sankey.names[bar] = f'{cur} · {tag}'
            elif bar in carrier_by_outflow and bar in terminal_fate:
                fates = terminal_fate[bar]
                ordered_tags = [
                    MW_SHORT_TAG[k]
                    for k, _ in sorted(
                        fates.items(),
                        key=lambda kv: (MW_OUTCOME_ORDER.get(kv[0], 99), -kv[1]),
                    )
                    if k in MW_SHORT_TAG
                ]
                if ordered_tags:
                    short = ', '.join(ordered_tags[:2])
                    if 'R2 Tramp*' in ordered_tags and 'R2 Tramp*' not in short:
                        short = f'{ordered_tags[0]}, R2 Tramp*'
                    if short.lower() not in cur.lower():
                        sankey.names[bar] = f'{cur} ({short})'

    if not band_by_metal_wheel:
        return True

    # Exact backward propagation of Metal Wheel fate shares from sinks -> sources.
    col_map = assign_columns(list(sankey.nodes), sankey.links)
    out_links_by_node: dict[str, list[tuple[str, float]]] = {}
    for s, t, v in sankey.links:
        out_links_by_node.setdefault(s, []).append((t, v))

    bar_fate_share: dict[str, dict[str, float]] = {}
    for bar, fates in terminal_fate.items():
        tot = sum(fates.values()) or 1.0
        bar_fate_share[bar] = {k: v / tot for k, v in fates.items()}

    # Visit nodes in reverse topological order (highest column down to 0).
    nodes_desc = sorted(sankey.nodes, key=lambda n: -col_map.get(n, 0))
    link_segments: dict[tuple[str, str], dict[str, float]] = {}
    for node in nodes_desc:
        if node in bar_fate_share:
            continue
        outgoing = out_links_by_node.get(node, [])
        if not outgoing:
            continue
        agg_fates: dict[str, float] = {}
        for tgt, val in outgoing:
            shares = bar_fate_share.get(tgt, {})
            if not shares:
                shares = {'pre_smelter_loss': 1.0}
            seg = {k: val * sh for k, sh in shares.items() if val * sh > 1e-12}
            link_segments[(node, tgt)] = seg
            for k, m in seg.items():
                agg_fates[k] = agg_fates.get(k, 0.0) + m
        tot_out = sum(agg_fates.values()) or 1.0
        bar_fate_share[node] = {k: v / tot_out for k, v in agg_fates.items()}

    # Ensure every link has segments (including edges entering sink bars).
    for s, t, val in sankey.links:
        if (s, t) not in link_segments:
            shares = bar_fate_share.get(t, {'pre_smelter_loss': 1.0})
            link_segments[(s, t)] = {k: val * sh for k, sh in shares.items() if val * sh > 1e-12}

    # Build canonical band order & CVD-safe Metal Wheel colours.
    present_keys = {k for seg in link_segments.values() for k in seg}
    ordered_keys = sorted(present_keys, key=lambda k: MW_OUTCOME_ORDER.get(k, 99))
    sankey.segments = link_segments
    sankey.band_order = ordered_keys
    sankey.band_colours = {k: MW_OUTCOME_COLOUR.get(k, NEUTRAL) for k in ordered_keys}
    sankey.band_alphas = {k: 0.80 for k in ordered_keys}

    # Colour terminal sink bars by their dominant Metal Wheel outcome and keep
    # intermediate/component bars neutral grey so ribbon colours stay unmistakable.
    for bar in sankey.nodes:
        if bar in terminal_fate and terminal_fate[bar]:
            dominant = max(terminal_fate[bar].items(), key=lambda kv: kv[1])[0]
            sankey.node_colours[bar] = MW_OUTCOME_COLOUR.get(dominant, NEUTRAL)
        elif _is_process(bar):
            sankey.node_colours[bar] = PROCESS_BAR
        elif _is_component(bar):
            sankey.node_colours[bar] = COMPONENT_BAR
    return True


def _load_alloy_context(case_folder: str | None = None):
    """Lazily load `(alloy_index, rules, wheel)` for data-driven alloy/element summaries."""
    try:
        from src.alloy_elements import _index_alloy_compositions, read_alloy_compositions
        from src.recovery_db import read_material_rules, read_metal_wheel
        from src.report import _case_local_db

        local_db = _case_local_db(case_folder) if case_folder else None
        idx = _index_alloy_compositions(read_alloy_compositions(local_db=local_db))
        rules = read_material_rules(local_db=local_db)
        wheel = read_metal_wheel(local_db=local_db)
        return idx, rules, wheel
    except Exception:
        return {}, None, None


def _enrich_terminal_bars(
    sankey: Sankey,
    terminal_resources: dict[str, dict[str, float]],
    case_folder: str | None = None,
    *,
    roles: dict[str, str] | None = None,
    element_only: bool = False,
    unit: str = '',
    shared_unit: str = '',
    tcs: pd.DataFrame | None = None,
) -> None:
    """
    Enrich terminal output bars with data-driven plain-English details:
      - Recovered metal bars: list entering Layer-3 alloy grades AND exact
        post-smelter UNEP Metal Wheel element masses (3 significant digits) &
        percentages (`>= 0.01%`, up to top 8 per stream, marking high-tramp `*`).
      - Slag / dross bars from carrier smelters: show top lost elements with `%`.
      - Handoff bars: never display bare `"Handoff"`; state clearly what leaves
        and its external treatment route / contents.
    """
    from src.alloy_elements import (
        CHEMICAL_ELEMENTS,
        aggregate_bar_elements,
        partition_smelter_streams,
    )
    from src.recovery_db import classify_material_detail

    sources = {s for s, _, _ in sankey.links}
    sink_bars = [b for b in sankey.nodes if b not in sources]
    if not sink_bars:
        return

    eff_shared = shared_unit or _choose_shared_unit(list(sankey.nodes.values()), unit)
    alloy_idx, rules, wheel = _load_alloy_context(case_folder)
    smelter_streams = (
        partition_smelter_streams(terminal_resources, case_folder, tcs=tcs)
        if (case_folder and not element_only)
        else {}
    )
    rec_flow_stream = {
        rf: st for st in smelter_streams.values() for rf in st.rec_flows
    }
    loss_flow_stream = {
        lf: st for st in smelter_streams.values() for lf in st.loss_flows
    }

    eff_roles = dict(roles or {})
    for bar, rl in sankey.roles.items():
        eff_roles.setdefault(bar, rl)

    for bar in sink_bars:
        role = eff_roles.get(bar, '').lower()
        if not role:
            low = bar.lower()
            if any(w in low for w in HANDOFF_WORDS):
                role = 'handoff'
            elif any(w in low for w in LOSS_WORDS):
                role = 'loss'
            else:
                role = 'recovered'

        res_map = {
            k: v for k, v in (terminal_resources.get(bar) or {}).items()
            if k and not _is_rest(k) and v > 1e-12
        }
        ranked_keys = [k for k, _ in sorted(res_map.items(), key=lambda kv: -kv[1])]
        sublines: list[str] = []

        if role == 'recovered' and res_map and not element_only:
            st = rec_flow_stream.get(bar)
            if st is not None and st.total_main > 1e-12:
                # Keep `total.png` ultra-clean: at most ONE concise single-line summary
                # (full elemental breakdown lives in `element_quality_sankey.png`).
                main_els = sorted(
                    (e for e in st.elements if e['main_share'] >= 1e-4),
                    key=lambda e: (-e['main_mass'], e['element']),
                )
                if st.total_side > 1e-6 and main_els and main_els[0]['main_share'] >= 0.99:
                    side_tot = _format_mass_sig3(st.total_side, unit, eff_shared)
                    sublines.append(f'{main_els[0]["element"]} 100% · side-stream {side_tot}')
                elif main_els:
                    top_toks = [
                        f'{e["element"]}{"*" if e["tramp_risk"] == "high" else ""} {_format_pct(e["main_share"])}'
                        for e in main_els[:3]
                    ]
                    sublines.append(', '.join(top_toks))
            elif alloy_idx:
                agg = aggregate_bar_elements(
                    res_map, alloy_idx, rules=rules, wheel=wheel,
                    min_share=1e-4, max_elements=3,
                )
                if agg:
                    cur_txt = sankey.names.get(bar, '').strip()
                    if not (len(agg) == 1 and agg[0][0].lower() == cur_txt.lower()):
                        sublines.append(', '.join(f'{el} {_format_pct(sh)}' for el, sh in agg))

        elif role == 'loss' and not element_only:
            st = loss_flow_stream.get(bar)
            if st is not None and st.total_loss > 1e-12:
                loss_items: list[tuple[str, float]] = [
                    (e['element'], e['loss_share'])
                    for e in st.elements if e['loss_share'] >= 0.02
                ]
                if st.rest_loss_mass / st.total_loss >= 0.05:
                    loss_items.append(('Resin', st.rest_loss_mass / st.total_loss))
                loss_items.sort(key=lambda kv: -kv[1])
                if loss_items:
                    sublines.append(', '.join(
                        f'{nm} {_format_pct(sh)}' for nm, sh in loss_items[:3]
                    ))

        elif role == 'handoff':
            cur = sankey.names.get(bar, '').strip()
            # Infer external treatment category from entering resources (data-driven).
            canon_counts: dict[str, float] = {}
            if rules is not None:
                for k, mv in res_map.items():
                    c = str(classify_material_detail(k, 'material', rules=rules).get('canonical_resource', '')).lower()
                    if c:
                        canon_counts[c] = canon_counts.get(c, 0.0) + mv
            dom_canon = max(canon_counts, key=canon_counts.get) if canon_counts else ''
            # Put external route directly in the bar title so it stays 1-2 crisp lines.
            if not cur or cur.lower() == 'handoff' or cur.lower().startswith('handed off at '):
                if dom_canon == 'refrigerant':
                    sankey.names[bar] = 'Refrigerants (external treatment)'
                elif dom_canon in ('rare_earth', 'magnet'):
                    sankey.names[bar] = 'Magnets (external recycling)'
                elif dom_canon in ('pcb', 'electronics'):
                    sankey.names[bar] = 'Electronics (external recycling)'
                elif ranked_keys:
                    sankey.names[bar] = f'{material_name(ranked_keys[0])} (external recycling)'
                else:
                    sankey.names[bar] = 'External recycling stream'
            elif 'external' not in cur.lower() and 'recycling' not in cur.lower() and 'treatment' not in cur.lower():
                if dom_canon == 'refrigerant':
                    sankey.names[bar] = f'{cur} (external treatment)'
                else:
                    sankey.names[bar] = f'{cur} (external recycling)'

            if ranked_keys and not element_only and alloy_idx and dom_canon in ('rare_earth', 'magnet'):
                agg = aggregate_bar_elements(
                    res_map, alloy_idx, rules=rules, wheel=wheel,
                    min_share=0.005, max_elements=3,
                )
                if agg:
                    sublines.append(', '.join(f'{el} {_format_pct(sh)}' for el, sh in agg))

        if sublines:
            sankey.node_sublines[bar] = sublines


def legend_of(
    sankey: Sankey,
    split: str,
    unit: str,
    *,
    shared_unit: str = '',
    case_folder: str | None = None,
) -> list[tuple]:
    """
    Build legend entries for ribbon bands in `shared_unit` (>= 1.0 rule, 2-3 sig
    figs) with constituent chemical elements appended from `alloy_compositions.csv`.

    Returns a list of tuples accepted by `render()`:
      - `(header_text, None, None)`  starts a titled component row
      - `(None, None)`               starts a new plain row
      - `(label_text, hex_colour, alpha)` one swatch + label entry
    """
    keys = sankey.band_order
    if not keys:
        return []
    inbound = {t for _, t, _ in sankey.links}
    entering: dict[str, float] = {}
    for source, target, _ in sankey.links:
        if source in inbound:
            continue
        for key, share in (sankey.segments.get((source, target)) or {}).items():
            entering[key] = entering.get(key, 0.0) + share

    eff_shared = shared_unit or _choose_shared_unit(list(sankey.nodes.values()), unit)

    alloy_idx, rules, wheel = (
        _load_alloy_context(case_folder)
        if split in ('component_material', 'material')
        else ({}, None, None)
    )
    from src.alloy_elements import top_alloy_elements

    def _with_elements(raw_mat_key: str, shown_name: str) -> str:
        if not alloy_idx or not raw_mat_key or raw_mat_key == UNRESOLVED or _is_rest(raw_mat_key):
            return shown_name
        els = top_alloy_elements(
            raw_mat_key, alloy_idx, rules=rules, wheel=wheel,
            min_share=0.001, max_elements=4,
        )
        if not els:
            return shown_name
        if len(els) == 1 and els[0].lower() == shown_name.strip().lower():
            return shown_name
        return f'{shown_name} ({", ".join(els)})'

    legend: list[tuple] = []
    previous_group = None
    for key in keys:
        colour = sankey.band_colours[key]
        alpha = sankey.band_alphas.get(key, 0.82)
        if split == 'component_material' and KEY_JOIN in key:
            parent, child = key.split(KEY_JOIN, 1)
            if parent != previous_group:
                legend.append((f'{component_name(parent)}:', None, None))
                previous_group = parent
            text = _with_elements(child, material_name(child))
        else:
            if split == 'component_material' and previous_group is not None:
                legend.append((None, None))
                previous_group = None
            text = part_name(key, split)
            if split == 'material':
                text = _with_elements(key, text)
        if entering.get(key):
            text = f'{text}  {_format_mass(entering[key], unit, eff_shared)}'
        legend.append((text, colour, alpha))
    return legend


def assign_columns(nodes: list[str], links: list[tuple]) -> dict[str, int]:
    """Place each bar in a column: one further right than its furthest source."""
    column = {node: 0 for node in nodes}
    for _ in range(len(nodes)):
        changed = False
        for source, target, _ in links:
            if column[target] < column[source] + 1:
                column[target] = column[source] + 1
                changed = True
        if not changed:
            break
    return column


# =============================================================================
# 6. DRAWING
# =============================================================================

def _ribbon_path(x0, x1, top0, top1, bottom0, bottom1) -> Path:
    """A filled ribbon between two S-curves, from (x0, top0..bottom0) to x1."""
    mid = (x0 + x1) / 2
    return Path([(x0, top0), (mid, top0), (mid, top1), (x1, top1),
                 (x1, bottom1), (mid, bottom1), (mid, bottom0), (x0, bottom0), (x0, top0)],
                [Path.MOVETO, Path.CURVE4, Path.CURVE4, Path.CURVE4,
                 Path.LINETO, Path.CURVE4, Path.CURVE4, Path.CURVE4, Path.CLOSEPOLY])


def _infer_column_header(
    col_idx: int,
    max_col: int,
    col_nodes: list[str],
    process_labels: dict[str, str],
    names: dict[str, str],
) -> tuple[str, dict[str, str]]:
    """
    Choose a plain-English column header for a multi-bar column and optional
    shortened sub-bar labels when the column header already names the process.
    """
    if col_idx == max_col:
        return 'Final outputs', {}
    if all(b.startswith('C') and ':' in b for b in col_nodes):
        return 'Components', {}
    if all(b.startswith('S') and ':' in b for b in col_nodes):
        pnums = sorted({b[1:].split(':', 1)[0] for b in col_nodes})
        if len(pnums) == 1:
            hdr = process_labels.get(pnums[0], 'Processing')
            short_names = {b: component_name(b.split(':', 1)[1]) for b in col_nodes}
            return hdr, short_names
        return 'Mechanical & pre-treatment', {}
    if all(_is_process(b) for b in col_nodes):
        joined = ' '.join(names.get(b, '').lower() for b in col_nodes)
        if any(w in joined for w in ('smelt', 'remelt', 'steel', 'refin', 'wheel')):
            return 'Metallurgical recovery', {}
        return 'Processing stages', {}
    return 'Intermediate streams', {}


def _boxes_overlap(a: tuple[float, float, float, float],
                   b: tuple[float, float, float, float]) -> bool:
    """Return True if two axis-aligned boxes `(x0, y0, x1, y1)` intersect."""
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def render(nodes, links, column, title, subtitle, theme: str,
           intervals=None, roles: dict[str, str] | None = None,
           link_intervals: dict[tuple[str, str], tuple[float, float]] | None = None,
           segments: dict[tuple[str, str], dict[str, float]] | None = None,
           segment_colours: dict[str, str] | None = None,
           segment_alphas: dict[str, float] | None = None,
           legend: list[tuple] | None = None,
           names: dict[str, str] | None = None,
           node_colours: dict[str, str] | None = None,
           ribbon_colours: dict[str, str] | None = None,
           unit: str = '',
           shared_unit: str = '',
           label_sides: dict[int, str] | None = None,
           link_labels: dict[tuple[str, str], str] | None = None,
           show_flow_labels: bool = True,
           node_sublines: dict[str, list[str]] | None = None,
           process_labels: dict[str, str] | None = None,
           legend_title: str = '',
           show_bar_key: bool = True,
           pin_sinks_right: bool = True,
           col_header_overrides: dict[int, str] | None = None,
           bar_key_overrides: list[tuple[str, str, str]] | None = None,
           bar_key_title: str = 'Bar colour key:',
           skip_mass_on_nodes: set[str] | None = None,
           footer_notes: list[str] | None = None,
           link_colours: dict[tuple[str, str], str] | None = None,
           col_order_override: dict[int, list[str]] | None = None,
           sig3_masses: bool = False):
    """
    Lay out and draw a publication-grade Sankey diagram. Bar height and ribbon
    width represent mass in one consistent shared figure unit (`>= 1.0` rule,
    2-3 significant digits).

      segments        ribbon -> {band: mass}: drawn as stacked bands in
                      `segment_colours` order using per-band `segment_alphas`.
      link_intervals  ribbon -> (P2.5, P97.5): Monte Carlo halo (core + outer).
      intervals       bar -> (P2.5, P97.5), printed beside/above the bar.
      legend          `(name, colour)` or `(name, colour, alpha)` entries;
                      `(None, None)` breaks row; `(heading, None, None)` starts
                      a titled component row.
      names           bar -> plain-English label.
      node_colours    bar -> override fill hex (neutral greys for intermediate).
      ribbon_colours  bar -> ribbon fill hex on unsplit Sankeys (keeps bar grey).
      link_labels     (source, target) -> stream name drawn mid-ribbon when room.
      node_sublines   bar -> list of extra plain-English metadata lines (alloys,
                      constituent elements, or external destination).
    """
    names = dict(names or {})
    node_sublines = node_sublines or {}
    process_labels = process_labels or {}
    segment_alphas = segment_alphas or {}
    link_labels = link_labels or {}
    label_sides = dict(label_sides or {})

    eff_shared = shared_unit or _choose_shared_unit(list(nodes.values()), unit)
    text_size = 9.5
    mid_text_size = 9.0
    header_size = 10.0
    legend_size = 9.2
    node_width = 16
    left, bottom = 28, 36
    base_width = 1320 if intervals else 1180
    base_height = 760 if intervals else 620
    base_right = 290 if intervals else 235
    base_gap = 58 if intervals else 44

    # Columns: outputs (bars nothing leaves) go to the far right unless `pin_sinks_right=False`.
    sources = {s for s, _, _ in links}
    max_col = max(column.values(), default=0)
    columns: dict[int, list[str]] = {}
    for node in nodes:
        index = max_col if (pin_sinks_right and max_col > 0 and node not in sources) else column[node]
        columns.setdefault(index, []).append(node)

    # Order within a column: honour explicit caller order if supplied, else biggest
    # first in col 0 and barycentre of feeders downstream.
    order: dict[str, int] = {}
    col_order_override = col_order_override or {}
    for index in sorted(columns):
        if index in col_order_override:
            rank = {n: i for i, n in enumerate(col_order_override[index])}
            columns[index].sort(key=lambda n: (rank.get(n, 9999), -nodes[n]))
        elif index == 0:
            columns[index].sort(key=lambda n: -nodes[n])
        else:
            def barycentre(node: str) -> float:
                feeding = [order[s] for s, t, _ in links if t == node and s in order]
                return sum(feeding) / len(feeding) if feeding else 0.0
            columns[index].sort(key=lambda n: (barycentre(n), -nodes[n]))
        for position, node in enumerate(columns[index]):
            order[node] = position

    # Decide placement strategy per column so ribbons stay clean and unobstructed.
    col_mode: dict[int, str] = {}
    col_headers: dict[int, str] = {}
    short_overrides: dict[str, str] = {}
    col_header_overrides = col_header_overrides or {}
    for index, group in sorted(columns.items()):
        has_cont = any(n in sources for n in group)
        has_term = any(n not in sources for n in group)
        if index in label_sides:
            col_mode[index] = f'side_{label_sides[index]}'
        elif index == max_col:
            col_mode[index] = 'terminal_right'
            if max_col > 0:
                col_headers[index] = 'Final outputs'
        elif not pin_sinks_right and has_cont and has_term:
            col_mode[index] = 'mixed_exit'
            hdr, overrides = _infer_column_header(index, max_col, group, process_labels, names)
            col_headers[index] = hdr
            short_overrides.update(overrides)
        elif len(group) == 1:
            col_mode[index] = 'top_single'
        elif len(group) <= 8:
            col_mode[index] = 'top_multi'
            hdr, overrides = _infer_column_header(index, max_col, group, process_labels, names)
            col_headers[index] = hdr
            short_overrides.update(overrides)
        else:
            col_mode[index] = 'side_right'
        if index in col_header_overrides:
            col_headers[index] = col_header_overrides[index]

    # Format every bar's text block once so margins, gaps, and collision boxes are exact.
    skip_mass_on_nodes = skip_mass_on_nodes or set()
    node_texts: dict[str, tuple[str, str]] = {}
    node_line_counts: dict[str, int] = {}
    for index, group in columns.items():
        mode_here = col_mode[index]
        for node in group:
            is_above = (
                mode_here in ('top_multi', 'top_single')
                or (mode_here == 'mixed_exit' and node in sources)
            )
            wrap_w = NAME_WRAP_MID if is_above else (42 if node in skip_mass_on_nodes else NAME_WRAP)
            raw_name = short_overrides.get(node) or names.get(node) or plain_label(node, 'flow')
            wrapped_name = '\n'.join(textwrap.wrap(raw_name, wrap_w)) or raw_name
            if node in skip_mass_on_nodes:
                lines_list = [wrapped_name]
            else:
                if intervals and node in intervals:
                    low, high = intervals[node]
                    num_txt = _format_interval(nodes[node], low, high, unit, eff_shared)
                elif sig3_masses:
                    num_txt = _format_mass_sig3(nodes[node], unit, eff_shared)
                else:
                    num_txt = _format_mass(nodes[node], unit, eff_shared)
                lines_list = [wrapped_name, num_txt]
            if (mode_here == 'terminal_right' or (mode_here == 'mixed_exit' and node not in sources)) and node in node_sublines:
                sub_wrap = 32 if mode_here == 'mixed_exit' else 44
                for sub in node_sublines[node]:
                    wrapped_sub = '\n'.join(textwrap.wrap(sub, sub_wrap)) or sub
                    lines_list.append(wrapped_sub)
            full_text = '\n'.join(lines_list)
            node_texts[node] = (wrapped_name, full_text)
            node_line_counts[node] = full_text.count('\n') + 1

    # Compute exact bar colours (pure neutral greys for intermediate/process bars).
    colour = {node: _role_colour(node, roles, sources) for node in nodes}
    colour.update(node_colours or {})
    r_col_override = ribbon_colours or {}
    link_col_override = link_colours or {}

    def _unsplit_ribbon_colour(s: str, t: str) -> str:
        if (s, t) in link_col_override:
            return link_col_override[(s, t)]
        # Terminal bars carry strong semantic colour (recovered green, loss red, handoff grey).
        if t not in sources and colour.get(t) in (RECOVERED_BAR, LOSS_BAR):
            return colour[t]
        if t in r_col_override:
            return r_col_override[t]
        if s in r_col_override:
            return r_col_override[s]
        if colour.get(s) not in (PROCESS_BAR, COMPONENT_BAR, HANDOFF_BAR):
            return colour[s]
        return RIBBON_SAFE_PALETTE[0]

    # Build Bar-Role Colour Key entries (only for bar roles actually drawn, or caller overrides).
    bar_key_items: list[tuple[str, str, str]] = []
    if bar_key_overrides is not None:
        bar_key_items = list(bar_key_overrides)
    elif show_bar_key:
        present_proc = any(_is_process(n) for n in nodes)
        present_comp = any(_is_component(n) for n in nodes)
        present_rec = any(n not in sources and colour[n] == RECOVERED_BAR for n in nodes)
        present_hoff = any(n not in sources and colour[n] == HANDOFF_BAR for n in nodes)
        present_loss = any(n not in sources and colour[n] == LOSS_BAR for n in nodes)
        if present_proc:
            bar_key_items.append(('Process stage', PROCESS_BAR, 'none'))
        if present_comp:
            bar_key_items.append(('Component split', COMPONENT_BAR, 'none'))
        if present_rec:
            bar_key_items.append(('Recovered metal', RECOVERED_BAR, 'none'))
        if present_hoff:
            bar_key_items.append(('External recycling / treatment', HANDOFF_BAR, HANDOFF_EDGE))
        if present_loss:
            bar_key_items.append(('Slag, dross & sorting loss', LOSS_BAR, 'none'))
        if len(bar_key_items) < 2:
            bar_key_items = []

    # Margin sizing fits widest left-labelled col 0, widest right-labelled terminal col,
    # and gives wide clean horizontal spans between columns for above-bar & flow labels.
    left_nodes = columns.get(0, []) if col_mode.get(0) == 'side_left' else []
    max_left_chars = max(
        (max(len(line) for line in node_texts[n][1].split('\n')) for n in left_nodes),
        default=0,
    )
    pad_left = left
    plot_left = max(pad_left, int(max_left_chars * 6.0) + 42) if left_nodes else pad_left

    right_nodes = columns.get(max_col, list(nodes))
    max_right_chars = max(
        (max(len(line) for line in node_texts[n][1].split('\n')) for n in right_nodes),
        default=0,
    )
    right = max(base_right, int(max_right_chars * 5.9) + 56)
    min_span = 235 if intervals else 215
    width = max(
        base_width + (right - base_right) + (plot_left - pad_left),
        plot_left + right + node_width + max(1, max_col) * min_span,
    )

    # Normalise legend tuples to `(name, swatch, alpha)` and compute unified column grid
    # shared by BOTH the Bar Key and the Ribbon Legend (guarantees rule_aligned perfection).
    norm_legend: list[tuple[str | None, str | None, float]] = []
    for item in (legend or []):
        if len(item) == 3:
            norm_legend.append((item[0], item[1], float(item[2]) if item[2] is not None else 0.84))
        else:
            norm_legend.append((item[0], item[1], 0.84))

    swatch_entries = [n for n, s, _ in norm_legend if n is not None and s is not None]
    bar_key_texts = [lbl for lbl, _, _ in bar_key_items]
    longest_key = max(
        [len(n) for n in swatch_entries] + [len(lbl) for lbl in bar_key_texts],
        default=0,
    )
    cell = max(210, int(longest_key * 5.8) + 34)
    if norm_legend or bar_key_items:
        width = max(width, cell + 2 * left)
    per_row = max(1, int((width - 2 * left) // cell))

    # Split legend items into balanced groups so EVERY multi-row group distributes
    # keys evenly across its rows (e.g. 6 -> 3+3, 5 -> 5 or 3+2; never 4+1).
    row_height = 20
    header_row_gap = 6
    placed_legend: list[tuple] = []

    legend_groups: list[tuple[str | None, list[tuple[str, str, float]]]] = []
    cur_hdr: str | None = None
    cur_items: list[tuple[str, str, float]] = []
    for name, swatch, alpha in norm_legend:
        if swatch is None:
            if cur_items or cur_hdr is not None:
                legend_groups.append((cur_hdr, cur_items))
                cur_items = []
            cur_hdr = name
            continue
        cur_items.append((name or '', swatch, alpha))
    if cur_items or cur_hdr is not None:
        legend_groups.append((cur_hdr, cur_items))

    cur_y_leg = 0.0
    for grp_idx, (grp_hdr, grp_items) in enumerate(legend_groups):
        if grp_hdr is not None:
            if grp_idx > 0:
                cur_y_leg += header_row_gap
            placed_legend.append(('header', cur_y_leg, grp_hdr))
            cur_y_leg += 17
        n_items = len(grp_items)
        if not n_items:
            continue
        n_rows = (n_items + per_row - 1) // per_row
        row_cap = (n_items + n_rows - 1) // n_rows
        for idx_i, (iname, iswatch, ialpha) in enumerate(grp_items):
            r_off = idx_i // row_cap
            c_off = idx_i % row_cap
            placed_legend.append(('item', cur_y_leg + r_off * row_height, c_off, iname, iswatch, ialpha))
        cur_y_leg += n_rows * row_height
    legend_block_height = cur_y_leg if placed_legend else 0.0

    # Bar key row layout: uses the exact same `cell` grid & swatch geometry,
    # balanced evenly across rows (e.g. 5 items -> 5 on 1 row or 3+2).
    placed_bar_key: list[tuple[float, int, str, str, str]] = []
    bar_key_height = 0.0
    if bar_key_items:
        n_bk = len(bar_key_items)
        n_bk_rows = (n_bk + per_row - 1) // per_row
        bk_cap = (n_bk + n_bk_rows - 1) // n_bk_rows
        for idx_b, (lbl, fill_hex, edge_hex) in enumerate(bar_key_items):
            r_off = idx_b // bk_cap
            c_off = idx_b % bk_cap
            placed_bar_key.append((r_off * row_height, c_off, lbl, fill_hex, edge_hex))
        bar_key_height = n_bk_rows * row_height

    # Wrap subtitle cleanly to canvas width.
    wrap_chars = max(SUBTITLE_WRAP, int((width - 2 * left) / 6.1))
    lines = textwrap.wrap(subtitle, wrap_chars) or ['']
    subtitle_bottom = 48 + SUBTITLE_STEP * len(lines)

    # Reserve exact headroom above `top` for top-of-bar labels and column headers!
    top_label_clearance = 0.0
    for index, group in columns.items():
        if not group:
            continue
        m_here = col_mode[index]
        n_lines_0 = node_line_counts[group[0]]
        if m_here == 'top_single':
            top_label_clearance = max(top_label_clearance, n_lines_0 * 13.5 + 14)
        elif m_here == 'top_multi' or (m_here == 'mixed_exit' and group[0] in sources):
            top_label_clearance = max(top_label_clearance, n_lines_0 * 12.5 + 36)
    has_any_header = bool(col_headers)
    if has_any_header:
        top_label_clearance = max(top_label_clearance, 34.0)
    top = subtitle_bottom + 18 + top_label_clearance
    header_y = subtitle_bottom + 24

    # Compute required inter-bar vertical gaps per column (guarantees every above-bar
    # label fits completely in whitespace above its bar, while compact right-margin
    # element columns use clean tight spacing).
    col_gaps: dict[int, list[float]] = {}
    for index, group in columns.items():
        gaps_here: list[float] = []
        m_here = col_mode[index]
        for pos in range(1, len(group)):
            if m_here == 'top_multi' or (m_here == 'mixed_exit' and group[pos] in sources):
                need = node_line_counts[group[pos]] * 12.5 + 18
                if m_here == 'mixed_exit' and group[pos - 1] not in sources:
                    prev_half = 0.5 * (node_line_counts[group[pos - 1]] * 13.0 + 6.0)
                    need = max(need, prev_half + node_line_counts[group[pos]] * 13.0 + 20.0)
                gaps_here.append(max(base_gap, need))
            elif m_here == 'terminal_right' and len(group) > 12:
                # Extra breathing room when switching carrier streams (`EQ_EL::<csys>::...`)
                prev_parts = group[pos - 1].split('::')
                cur_parts = group[pos].split('::')
                if len(prev_parts) >= 2 and len(cur_parts) >= 2 and prev_parts[1] != cur_parts[1]:
                    gaps_here.append(24.0)
                else:
                    gaps_here.append(17.0)
            elif m_here == 'mixed_exit':
                prev_half = (
                    0.5 * (node_line_counts[group[pos - 1]] * 12.8 + 4.0)
                    if group[pos - 1] not in sources else 0.0
                )
                cur_half = 0.5 * (node_line_counts[group[pos]] * 12.8 + 4.0)
                gaps_here.append(max(26.0, base_gap * 0.7, prev_half + cur_half + 8.0))
            else:
                gaps_here.append(base_gap)
        col_gaps[index] = gaps_here

    max_gap_sum = max((sum(g) for g in col_gaps.values()), default=0.0)
    tallest = max(sum(nodes[n] for n in group) for group in columns.values())
    dense_term = any(col_mode[i] == 'terminal_right' and len(g) > 12 for i, g in columns.items())
    min_usable = max(560.0 if dense_term else 360.0, max_gap_sum + (380.0 if dense_term else 320.0))
    plot_height = max(base_height, int(np.ceil(top + bottom + min_usable)))
    usable = plot_height - top - bottom
    scale = (usable - max_gap_sum) / tallest if tallest else 1.0
    span = (width - plot_left - right - node_width) / max(1, max(columns) or 1)

    # Position every bar cleanly, centering shorter columns vertically if nice,
    # keeping top bar aligned at `top` for clean visual flow across columns.
    box: dict[str, tuple[float, float, float]] = {}
    node_col_idx: dict[str, int] = {}
    cursor: dict[str, dict[str, float]] = {}
    for index, group in columns.items():
        y = float(top)
        gaps_here = col_gaps[index]
        for pos, node in enumerate(group):
            size = max(nodes[node] * scale, 2.0)
            box[node] = (plot_left + index * span, y, size)
            node_col_idx[node] = index
            cursor[node] = {'out': y, 'in': y}
            if pos < len(gaps_here):
                y += size + gaps_here[pos]

    # Pre-compute ALL bar label positions & 2D bounding boxes before sizing canvas height.
    # Tuple: (node, text_x, text_y, full_text, ha, va, fsize, shifted, mid_y, draw_leader, box_rect)
    placed_labels: list[tuple] = []
    occupied_rects: list[tuple[float, float, float, float]] = []
    # Reserve bars themselves as occupied for mid-ribbon flow label collision checking.
    for _, (bx, by, bsz) in box.items():
        occupied_rects.append((bx - 2, by - 2, bx + node_width + 2, by + bsz + 2))

    max_label_bottom = float(plot_height - bottom)

    # Process non-terminal columns first, then terminal column (with clean two-pass de-overlap).
    for index in sorted(columns):
        mode_here = col_mode[index]
        group = columns[index]
        if mode_here == 'terminal_right':
            # Two-pass de-overlap so thin terminal bars stay cleanly spaced and linked by leaders.
            compact_list = len(group) > 12 and all(n in skip_mass_on_nodes for n in group)
            items_t: list[dict] = []
            for node in group:
                x, y, size = box[node]
                _, full_text = node_texts[node]
                n_lines = full_text.count('\n') + 1
                max_ch = max(len(ln) for ln in full_text.split('\n'))
                h_est = (n_lines * 11.8 + 3.5) if compact_list else (n_lines * 13.4 + 6.0)
                w_est = max_ch * 5.7 + 8.0
                mid_y = y + size / 2.0
                items_t.append(dict(
                    node=node, x=x, y=y, size=size, mid_y=mid_y,
                    text_x=x + node_width + 12.0, text_y=mid_y,
                    full_text=full_text, h=h_est, w=w_est,
                ))
            # Forward pass: push overlapping labels downward.
            v_pad = 5.5 if compact_list else 5.0
            for i in range(1, len(items_t)):
                prev = items_t[i - 1]
                cur = items_t[i]
                min_y = prev['text_y'] + 0.5 * (prev['h'] + cur['h']) + v_pad
                if cur['text_y'] < min_y:
                    cur['text_y'] = min_y
            for it in items_t:
                shifted = abs(it['text_y'] - it['mid_y']) > 2.5
                rect = (
                    it['text_x'] - 2, it['text_y'] - it['h'] / 2.0,
                    it['text_x'] + it['w'], it['text_y'] + it['h'] / 2.0,
                )
                occupied_rects.append(rect)
                placed_labels.append((
                    it['node'], it['text_x'], it['text_y'], it['full_text'],
                    'left', 'center', text_size, shifted, it['mid_y'], shifted, rect,
                ))
                max_label_bottom = max(max_label_bottom, rect[3])
            continue

        if mode_here == 'mixed_exit':
            # Continuing bars get clean above-bar labels; terminating exits in the
            # same column get clean right-of-bar labels in the open gap with de-overlap.
            term_items: list[dict] = []
            for node in group:
                x, y, size = box[node]
                _, full_text = node_texts[node]
                n_lines = full_text.count('\n') + 1
                max_ch = max(len(ln) for ln in full_text.split('\n'))
                if node in sources:
                    h_est = n_lines * 12.0 + 4.0
                    w_est = max_ch * 5.5 + 8.0
                    text_x = x + node_width / 2.0
                    text_y = y - 5.0
                    rect = (text_x - w_est / 2.0, text_y - h_est, text_x + w_est / 2.0, text_y + 1.0)
                    occupied_rects.append(rect)
                    placed_labels.append((
                        node, text_x, text_y, full_text, 'center', 'bottom', mid_text_size,
                        True, y + size / 2.0, False, rect,
                    ))
                else:
                    h_est = n_lines * 12.4 + 5.0
                    w_est = max_ch * 5.5 + 8.0
                    mid_y = y + size / 2.0
                    term_items.append(dict(
                        node=node, x=x, y=y, size=size, mid_y=mid_y,
                        text_x=x + node_width + 10.0, text_y=mid_y,
                        full_text=full_text, h=h_est, w=w_est,
                    ))
            for i in range(1, len(term_items)):
                prev, cur = term_items[i - 1], term_items[i]
                min_y = prev['text_y'] + 0.5 * (prev['h'] + cur['h']) + 4.0
                if cur['text_y'] < min_y:
                    cur['text_y'] = min_y
            for it in term_items:
                shifted = abs(it['text_y'] - it['mid_y']) > 2.5
                rect = (
                    it['text_x'] - 2, it['text_y'] - it['h'] / 2.0,
                    it['text_x'] + it['w'], it['text_y'] + it['h'] / 2.0,
                )
                occupied_rects.append(rect)
                placed_labels.append((
                    it['node'], it['text_x'], it['text_y'], it['full_text'],
                    'left', 'center', mid_text_size, shifted, it['mid_y'], shifted, rect,
                ))
                max_label_bottom = max(max_label_bottom, rect[3])
            continue

        if mode_here in ('top_single', 'top_multi'):
            fsize = text_size if mode_here == 'top_single' else mid_text_size
            line_h = 13.0 if mode_here == 'top_single' else 12.0
            for node in group:
                x, y, size = box[node]
                _, full_text = node_texts[node]
                n_lines = full_text.count('\n') + 1
                max_ch = max(len(ln) for ln in full_text.split('\n'))
                h_est = n_lines * line_h + 4.0
                w_est = max_ch * 5.5 + 8.0
                if index == 0:
                    text_x = x
                    ha = 'left'
                    rx0, rx1 = text_x - 2, text_x + w_est
                else:
                    text_x = x + node_width / 2.0
                    ha = 'center'
                    rx0, rx1 = text_x - w_est / 2.0, text_x + w_est / 2.0
                text_y = y - 5.0
                rect = (rx0, text_y - h_est, rx1, text_y + 1.0)
                occupied_rects.append(rect)
                placed_labels.append((
                    node, text_x, text_y, full_text, ha, 'bottom', fsize,
                    True, y + size / 2.0, False, rect,
                ))
            continue

        # Classic side placement (`side_left` / `side_right`, e.g. element Metal Wheel or tall 18-bar).
        side_placed: list[tuple[float, float, float]] = []
        for node in group:
            x, y, size = box[node]
            _, full_text = node_texts[node]
            n_lines = full_text.count('\n') + 1
            max_ch = max(len(ln) for ln in full_text.split('\n'))
            block = 15.0 * n_lines
            w_est = max_ch * 5.7 + 8.0
            if mode_here == 'side_left':
                text_x = x - 10.0
                ha = 'right'
            else:
                text_x = x + node_width + 10.0
                ha = 'left'
            text_y = y + size / 2.0
            shifted = False
            while any(abs(text_y - py) < 0.5 * (block + pb) + 2.0 for _, py, pb in side_placed):
                text_y += block
                shifted = True
            side_placed.append((text_x, text_y, block))
            rx0 = (text_x - w_est) if ha == 'right' else (text_x - 2)
            rx1 = (text_x + 2) if ha == 'right' else (text_x + w_est)
            rect = (rx0, text_y - block / 2.0, rx1, text_y + block / 2.0)
            occupied_rects.append(rect)
            placed_labels.append((
                node, text_x, text_y, full_text, ha, 'center', text_size,
                shifted, y + size / 2.0, shifted, rect,
            ))
            max_label_bottom = max(max_label_bottom, rect[3])

    plot_height = max(plot_height, int(np.ceil(max_label_bottom + bottom)))

    # Calculate total footer height (Bar Key + Ribbon Legend + optional Footer Notes).
    footer_notes = [ln for ln in (footer_notes or []) if str(ln).strip()]
    footer_height = 0.0
    bar_key_y0 = plot_height + 16.0
    if bar_key_items:
        footer_height += 16.0 + 18.0 + bar_key_height + 10.0
    legend_y0 = plot_height + footer_height + 14.0
    if placed_legend:
        footer_height += 14.0 + (20.0 if legend_title else 4.0) + legend_block_height + 12.0
    notes_y0 = plot_height + footer_height + 10.0
    if footer_notes:
        footer_height += 10.0 + len(footer_notes) * 16.5 + 14.0
    height = int(np.ceil(plot_height + footer_height))

    figure, axes, colours = canvas(width, height, theme)
    label(axes, left, 24, title, 14.5, colours['title'], 'normal')
    axes.text(left, 46, '\n'.join(lines), fontsize=10.0, color=colours['sub'],
              fontweight='normal', ha='left', va='top', linespacing=1.3,
              parse_math=False)

    def _draw_stroke(pts: list[tuple[float, float]], stroke_col: str, lw: float, zorder: int = 3) -> None:
        """Draw decorative rules/leaders as PathPatch (never data series lines)."""
        codes = [Path.MOVETO] + [Path.LINETO] * (len(pts) - 1)
        axes.add_patch(PathPatch(
            Path(pts, codes), fill=False, edgecolor=stroke_col,
            linewidth=lw, capstyle='round', joinstyle='round', zorder=zorder,
        ))

    def _rect_path(rx: float, ry: float, rw: float, rh: float) -> Path:
        return Path(
            [(rx, ry), (rx + rw, ry), (rx + rw, ry + rh), (rx, ry + rh), (rx, ry)],
            [Path.MOVETO, Path.LINETO, Path.LINETO, Path.LINETO, Path.CLOSEPOLY],
        )

    # Column stage headers cleanly above the Sankey bars.
    for index, hdr_text in sorted(col_headers.items()):
        group = columns.get(index, [])
        if not group:
            continue
        bx = box[group[0]][0]
        if index == max_col:
            hx, h_ha = bx, 'left'
            rx0, rx1 = bx - 2, bx + len(hdr_text) * 6.2 + 8
        else:
            hx, h_ha = bx + node_width / 2.0, 'center'
            hw = len(hdr_text) * 6.2 + 8
            rx0, rx1 = hx - hw / 2.0, hx + hw / 2.0
        axes.text(hx, header_y, hdr_text, fontsize=header_size, color=colours['sub'],
                  fontweight='normal', ha=h_ha, va='center', parse_math=False)
        _draw_stroke([(rx0 + 2, header_y + 9.0), (rx1 - 2, header_y + 9.0)], colours['rule'], 0.9, zorder=2)
        occupied_rects.append((rx0, header_y - 9.0, rx1, header_y + 11.0))

    # Draw ribbons first so bars, leaders, and labels sit cleanly on top.
    # Also record midpoint geometry for collision-checked mid-ribbon flow names.
    ribbon_mids: list[tuple[str, str, float, float, float, float]] = []
    for source, target, value in sorted(links, key=lambda link: -link[2]):
        if value <= 0:
            continue
        thickness = max(value * scale, 0.8)
        x0 = box[source][0] + node_width
        x1 = box[target][0]
        top0, top1 = cursor[source]['out'], cursor[target]['in']
        cursor[source]['out'] += thickness
        cursor[target]['in'] += thickness

        y0, y1 = top0 + thickness / 2.0, top1 + thickness / 2.0
        ribbon_mids.append((source, target, value, thickness, 0.5 * (x0 + x1), 0.5 * (y0 + y1)))

        parts = (segments or {}).get((source, target))
        band = (link_intervals or {}).get((source, target))
        if parts:
            whole = sum(parts.values()) or 1.0
            a0, a1 = top0, top1
            for key in (segment_colours or {}):
                share = parts.get(key, 0.0)
                if share <= 0:
                    continue
                part = thickness * share / whole
                band_alpha = segment_alphas.get(key, 0.80)
                axes.add_patch(PathPatch(
                    _ribbon_path(x0, x1, a0, a1, a0 + part, a1 + part),
                    facecolor=segment_colours[key],
                    edgecolor=colours['bg'], linewidth=0.55,
                    alpha=band_alpha,
                ))
                a0, a1 = a0 + part, a1 + part
            continue

        mid = (x0 + x1) / 2.0
        centre = Path([(x0, y0), (mid, y0), (mid, y1), (x1, y1)],
                      [Path.MOVETO, Path.CURVE4, Path.CURVE4, Path.CURVE4])
        shade = _unsplit_ribbon_colour(source, target)
        if band is not None and (band[1] - band[0]) > 1e-6 * max(value, 1e-12):
            axes.add_patch(PathPatch(centre, fill=False, edgecolor=shade, alpha=0.18,
                                     linewidth=max(band[1] * scale, thickness),
                                     capstyle='butt', joinstyle='round'))
            axes.add_patch(PathPatch(centre, fill=False, edgecolor=shade, alpha=0.54,
                                     linewidth=max(band[0] * scale, 0.6),
                                     capstyle='butt', joinstyle='round'))
        else:
            axes.add_patch(_patch_filled(x0, x1, top0, top1, thickness, shade))

    # Sankey flow bars on top of ribbons (drawn as crisp PathPatch rectangles so
    # colour rules audit every bar while FigureTests key-alignment rules strictly
    # audit footer swatch keys without misclassifying leader-linked terminal nodes).
    for node, (x, y, size) in box.items():
        fc = colour[node]
        is_hoff = (fc == HANDOFF_BAR and node not in sources)
        axes.add_patch(PathPatch(
            _rect_path(x, y, node_width, size),
            facecolor=fc,
            edgecolor=HANDOFF_EDGE if is_hoff else 'none',
            linewidth=0.9 if is_hoff else 0.0,
            zorder=3,
        ))

    # Bar labels + subtle leader lines for shifted terminal/side labels.
    bar_text_targets: list[tuple] = []
    for node, text_x, text_y, full_text, ha, va, fsize, shifted, mid_y, draw_leader, _ in placed_labels:
        bx, _, _ = box[node]
        if draw_leader:
            if ha == 'left':
                lx0, lx1, lx2 = bx + node_width + 1.5, bx + node_width + 6.0, text_x - 3.0
            else:
                lx0, lx1, lx2 = bx - 1.5, bx - 6.0, text_x + 3.0
            _draw_stroke([(lx0, mid_y), (lx1, mid_y), (lx2, text_y)], '#808080', 0.8, zorder=4)
        # Soft translucent pill only on interior above-bar / side labels; clean
        # right-margin terminal labels sit over pure background with zero box clutter.
        use_pill = (va == 'bottom') or (node_col_idx[node] < max_col)
        t_obj = axes.text(
            text_x, text_y, full_text, fontsize=fsize, color=colours['node'],
            fontweight='normal', ha=ha, va=va, linespacing=1.22,
            parse_math=False, zorder=5,
            **({'bbox': dict(facecolor=colours['bg'], edgecolor='none', alpha=0.86, pad=1.4)}
               if use_pill else {}),
        )
        if not shifted and va == 'center':
            bar_text_targets.append((t_obj, mid_y))

    # Collision-checked mid-ribbon flow names on major streams (`figures.sankey_flow_labels`).
    if show_flow_labels and link_labels:
        total_inflow = max((sum(nodes[n] for n in columns.get(0, [])), 1e-12))
        # Deduplicate parallel per-component ribbons carrying the same stream name
        # from the same source column into the same target bar (keep thickest).
        best_stream: dict[tuple[int, str, str], tuple[str, str, float, float, float, float]] = {}
        for item in ribbon_mids:
            s, t, val, thick, mx, my = item
            lbl = link_labels.get((s, t), '').strip()
            if not lbl:
                continue
            key = (node_col_idx[s], t, lbl.lower())
            if key not in best_stream or val > best_stream[key][2]:
                best_stream[key] = item
        for s, t, val, thick, mx, my in sorted(best_stream.values(), key=lambda it: -it[2]):
            if thick < 11.5 or val < 0.015 * total_inflow:
                continue
            lbl = link_labels[(s, t)].strip()
            lw = len(lbl) * 5.6 + 18.0
            lh = 18.5
            cand_rect = (mx - lw / 2.0, my - lh / 2.0, mx + lw / 2.0, my + lh / 2.0)
            if any(_boxes_overlap(cand_rect, occ) for occ in occupied_rects):
                continue
            occupied_rects.append(cand_rect)
            axes.text(
                mx, my, lbl, fontsize=9.0, color=colours['node'],
                fontweight='normal', ha='center', va='center',
                parse_math=False, zorder=6,
                bbox=dict(facecolor=colours['bg'], edgecolor='none', alpha=0.86, pad=1.6),
            )

    # Footer Part 1: Explicit Bar-Role / Quality Colour Key.
    if bar_key_items:
        _draw_stroke([(left, plot_height + 4.0), (width - left, plot_height + 4.0)], colours['rule'], 0.8, zorder=2)
        axes.text(left, bar_key_y0 + 5.0, bar_key_title, fontsize=legend_size,
                  color=colours['sub'], fontweight='normal', ha='left', va='center',
                  parse_math=False)
        for bk_y, bk_col, bk_lbl, fill_hex, edge_hex in placed_bar_key:
            lx = left + bk_col * cell
            ly = bar_key_y0 + 18.0 + bk_y
            axes.add_patch(Rectangle(
                (lx, ly), 12, 10,
                facecolor=fill_hex,
                edgecolor=edge_hex,
                linewidth=0.9 if edge_hex != 'none' else 0.0,
            ))
            t_bk = axes.text(lx + 20, ly + 5.0, bk_lbl, fontsize=legend_size,
                             color=colours['node'], ha='left', va='center', parse_math=False)
            bar_text_targets.append((t_bk, ly + 5.0))

    # Footer Part 2: Ribbon Legend (grouped cleanly by component when split by component & alloy).
    if placed_legend:
        if not bar_key_items:
            _draw_stroke([(left, plot_height + 4.0), (width - left, plot_height + 4.0)], colours['rule'], 0.8, zorder=2)
        base_ly = legend_y0
        if legend_title:
            axes.text(left, base_ly + 5.0, legend_title, fontsize=legend_size,
                      color=colours['sub'], fontweight='normal', ha='left', va='center',
                      parse_math=False)
            base_ly += 19.0
        for entry in placed_legend:
            if entry[0] == 'header':
                _, hy_off, h_text = entry
                axes.text(left, base_ly + hy_off + 6.0, h_text, fontsize=legend_size,
                          color=colours['sub'], fontweight='normal', ha='left', va='center',
                          parse_math=False)
            else:
                _, iy_off, l_col, l_name, swatch, alpha = entry
                lx = left + l_col * cell
                ly = base_ly + iy_off
                axes.add_patch(Rectangle(
                    (lx, ly), 12, 10, facecolor=swatch,
                    edgecolor=colours['bg'], linewidth=0.35, alpha=alpha,
                ))
                t_leg = axes.text(lx + 20, ly + 5.0, l_name, fontsize=legend_size,
                                  color=colours['node'], ha='left', va='center', parse_math=False)
                bar_text_targets.append((t_leg, ly + 5.0))

    # Footer Part 3: Optional concise stream-quality summary lines.
    if footer_notes:
        _draw_stroke([(left, notes_y0 - 6.0), (width - left, notes_y0 - 6.0)], colours['rule'], 0.8, zorder=2)
        for ni, n_line in enumerate(footer_notes):
            axes.text(left, notes_y0 + ni * 16.5 + 4.0, n_line, fontsize=legend_size,
                      color=colours['sub'] if ni == 0 else colours['node'],
                      fontweight='normal', ha='left', va='center', parse_math=False)

    # Align every unshifted bar label and legend key to the exact vertical middle
    # of its bar/swatch using the active font's real cap height and last-line baseline.
    _align_cap_centers(figure, axes, bar_text_targets)
    return figure


def _align_cap_centers(figure, axes, bar_text_targets: list[tuple]) -> None:
    """Shift text objects vertically so cap-height middle matches `target_mid_y`."""
    if not bar_text_targets:
        return
    from matplotlib import ft2font
    from matplotlib.font_manager import findfont, get_font
    from matplotlib.text import Text
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    pt_px = renderer.points_to_pixels(1.0)
    no_scale = getattr(ft2font, 'LoadFlags', None)
    no_scale_flag = no_scale.NO_SCALE if no_scale is not None else ft2font.LOAD_NO_SCALE
    cap_cache: dict[str, float] = {}
    for t_obj, target_mid_y in bar_text_targets:
        try:
            layout_box, info, _ = t_obj._get_layout(renderer)
            ext = Text.get_window_extent(t_obj, renderer)
            anchor = ext.y0 - layout_box.y0
            baselines = [
                anchor + (item[2][1] if len(item) == 3 else item[3])
                for item in info if item[0].strip()
            ]
            if not baselines:
                continue
            fpath = findfont(t_obj.get_fontproperties())
            if fpath not in cap_cache:
                fnt = get_font(fpath)
                cap_cache[fpath] = fnt.load_char(ord('H'), flags=no_scale_flag).horiBearingY / fnt.units_per_EM
            sz_px = renderer.points_to_pixels(t_obj.get_fontsize())
            cap_mid_px = 0.5 * ((baselines[0] + cap_cache[fpath] * sz_px) + baselines[-1])
            bar_mid_px = axes.transData.transform((0.0, target_mid_y))[1]
            # Display y increases upwards; data y in canvas() increases downwards.
            delta_pt = (cap_mid_px - bar_mid_px) / pt_px
            if abs(delta_pt) > 0.05:
                t_obj.set_y(float(t_obj.get_position()[1]) + delta_pt)
        except Exception:
            continue


def _patch_filled(x0, x1, top0, top1, thickness, shade) -> PathPatch:
    """An unsplit ribbon, filled rather than stroked so it meets its bars exactly."""
    return PathPatch(_ribbon_path(x0, x1, top0, top1, top0 + thickness, top1 + thickness),
                     facecolor=shade, edgecolor='none', alpha=0.42)


def _secondary_units_used(sankey: Sankey, unit: str, shared_unit: str) -> tuple[str, ...]:
    """Identify any smaller SI units actually needed alongside `shared_unit`."""
    if not shared_unit or unit not in MASS_UNITS:
        return ()
    seen: list[str] = []
    vals = list(sankey.nodes.values())
    if sankey.segments:
        inbound = {t for _, t, _ in sankey.links}
        for s, t, _ in sankey.links:
            if s not in inbound:
                vals.extend((sankey.segments.get((s, t)) or {}).values())
    for v in vals:
        if np.isfinite(v) and abs(v) > 1e-12:
            _, u = _scale_value(abs(v), unit, shared_unit)
            if u != shared_unit and u not in seen:
                seen.append(u)
    return tuple(seen)


def _legend_heading(split: str) -> str:
    if split == 'component_material':
        return 'Ribbon bands — entering mass by component and alloy (constituent elements in brackets):'
    if split == 'material':
        return 'Ribbon bands — entering mass by alloy / material (constituent elements in brackets):'
    if split == 'component':
        return 'Ribbon bands — entering mass by component:'
    if split == 'metal_wheel':
        return 'UNEP Metal Wheel outcome bands (total mass):'
    return ''


def _draw(sankey: Sankey, title: str, subtitle: str, theme: str, split: str, unit: str,
          intervals=None, link_intervals=None, label_sides=None,
          case_folder: str | None = None, show_flow_labels: bool = True,
          show_bar_key: bool | None = None):
    shared_unit = _choose_shared_unit(list(sankey.nodes.values()), unit)
    leg = legend_of(sankey, split, unit, shared_unit=shared_unit, case_folder=case_folder) or None
    eff_bar_key = (split != 'metal_wheel') if show_bar_key is None else show_bar_key
    return render(
        sankey.nodes, sankey.links,
        assign_columns(list(sankey.nodes), sankey.links),
        title, subtitle, theme, intervals=intervals, roles=sankey.roles,
        link_intervals=link_intervals, segments=sankey.segments,
        segment_colours=sankey.band_colours or None,
        segment_alphas=sankey.band_alphas or None,
        legend=leg,
        names=sankey.names, node_colours=sankey.node_colours,
        ribbon_colours=sankey.ribbon_colours or None,
        unit=unit, shared_unit=shared_unit, label_sides=label_sides,
        link_labels=sankey.link_labels or None,
        show_flow_labels=show_flow_labels,
        node_sublines=sankey.node_sublines or None,
        process_labels=sankey.process_labels or None,
        legend_title=_legend_heading(split) if leg else '',
        show_bar_key=eff_bar_key,
    )


# =============================================================================
# 7. FIGURES
# =============================================================================

def _which(shows: str, of_many: int) -> str:
    if of_many > 1:
        return f'{shows} — one of {of_many} in this run. '
    return f'{shows}. ' if shows else ''


def _reading(mode: str, split: str) -> str:
    if mode != 'process':
        text = 'Bars are flows'
        if split in SPLIT_WORDS:
            text += f'; ribbons banded by {SPLIT_WORDS[split]}'
            if split == 'component_material':
                text += ' (colour = component, shade = alloy)'
        return text + '. '
    text = 'Process and component bars are neutral grey; terminal bars encode recovery role; ribbons are flows'
    if split in SPLIT_WORDS:
        text += f', banded by {SPLIT_WORDS[split]}'
        if split == 'component_material':
            text += ' (colour = component, shade = alloy)'
    return text + '. '


def figure_for(case: str, edges, flows, element: str | None, unit: str, theme: str,
               shows: str = '', of_many: int = 1, roles: dict[str, str] | None = None,
               names: dict[str, str] | None = None,
               processes: dict[str, str] | None = None, mode: str = 'process',
               split: str | None = None, params: Params | None = None,
               case_folder: str | None = None):
    """
    One deterministic Sankey: the whole system (`element` None), banded by
    `split` (default `figures.sankey_split`, including `'metal_wheel'`), or
    one resource on its own.
    """
    requested_split = (split or split_mode(params)) if element is None else 'none'
    eff_split = _effective_split(flows, requested_split) if element is None else 'none'
    sankey = None
    if mode == 'process':
        sankey = process_sankey(flows, element, eff_split, processes, roles, params=params)
    if sankey is None:
        mode = 'flow'
        sankey = flow_sankey(edges, flows, element, eff_split, names, roles)
    if sankey is None:
        return None

    eff_folder = case_folder or (case if os.path.isdir(str(case)) else None)
    term_res = _terminal_resources_from_flows(flows, element)
    mw_active = _apply_metal_wheel_to_sankey(
        sankey, eff_folder, term_res,
        roles=roles,
        band_by_metal_wheel=(eff_split == 'metal_wheel'),
        annotate_bars=(eff_split == 'metal_wheel'),
    )
    if eff_split == 'metal_wheel' and not mw_active:
        return None

    shared_u = _choose_shared_unit(list(sankey.nodes.values()), unit)
    _enrich_terminal_bars(
        sankey, term_res, eff_folder,
        roles=roles, element_only=bool(element),
        unit=unit, shared_unit=shared_u,
    )

    sec_u = _secondary_units_used(sankey, unit, shared_u)
    unit_txt = _unit_phrase(unit, shared_u, sec_u)
    case_disp = plain_label(case)
    which, reading = _which(shows, of_many), _reading(mode, eff_split)
    if element:
        depth = max((layer_holding(frame, element) for frame in flows.values()
                     if frame is not None and len(frame)), default='Layer 3')
        title = (f'{case_disp} — {plain_label(element, "material")} '
                 f'through the recovery system (deterministic)')
        subtitle = (f'{which}{reading}Single-value mode solve; {depth} rows only; '
                    f'{unit_txt} ({sankey.counted}).')
    elif eff_split == 'metal_wheel':
        title = f'{case_disp} — UNEP Metal Wheel outcomes (deterministic)'
        subtitle = (f'{which}{reading}Single-value mode solve; {unit_txt} ({sankey.counted}).')
    else:
        title = f'{case_disp} — material flows (deterministic)'
        unresolved_note = (' Unresolved mass is shown as (not broken down).'
                           if UNRESOLVED in sankey.band_colours else '')
        subtitle = (f'{which}{reading}Single-value mode solve; {unit_txt} '
                    f'({sankey.counted}).{unresolved_note}')
    return _draw(
        sankey, title, subtitle, theme, eff_split, unit,
        case_folder=eff_folder,
        show_flow_labels=flow_labels_enabled(params),
    )


def figure_detailed(case: str, edges, flows, level: str, unit: str, theme: str,
                    shows: str = '', of_many: int = 1,
                    roles: dict[str, str] | None = None,
                    names: dict[str, str] | None = None,
                    processes: dict[str, str] | None = None,
                    mode: str = 'process', params: Params | None = None):
    """The whole system banded a particular way: `figure_for` with `split`."""
    return figure_for(case, edges, flows, None, unit, theme, shows=shows,
                      of_many=of_many, roles=roles, names=names,
                      processes=processes, mode=mode, split=level, params=params)


def draws_for(run, flow: str, resource: str | None, year) -> np.ndarray | None:
    """
    The draws behind one flow, for one resource, in one year: rows summed PER
    DRAW (the interval of a sum is not the sum of intervals), at the
    shallowest depth (`shallowest_of`).
    """
    keys = run.keys
    same_year = keys['Year'].astype(str).to_numpy() == str(year)
    is_flow = (keys['Stock/Flow ID'] == flow).to_numpy()
    here = np.flatnonzero(is_flow & same_year)
    if not here.size:
        return None
    rows = here[shallowest_of(keys.iloc[here], resource).to_numpy()]
    if not rows.size:
        return None
    return run.values[rows].sum(axis=0)


def _monte_carlo_pieces(run, flow_ids, resource, year, cut: set[str]) -> dict[str, list[Piece]]:
    """Each flow's draws as pieces: whole, or one per component if it leaves `cut`."""
    keys = run.keys
    same_year = keys['Year'].astype(str).to_numpy() == str(year)
    depths = depth_of(keys).to_numpy()
    layer2 = (keys['Layer 2'].astype(str).replace('nan', '').to_numpy()
              if 'Layer 2' in keys.columns else None)
    pieces = {}
    for flow in flow_ids:
        whole = draws_for(run, flow, resource, year)
        if whole is None or float(whole.mean()) <= 1e-12:
            continue
        match = FLOW_ID.match(str(flow))
        if not (match and match['a'] in cut and layer2 is not None):
            pieces[flow] = [Piece(None, float(whole.mean()), draws=whole)]
            continue
        here = np.flatnonzero(same_year & (keys['Stock/Flow ID'] == flow).to_numpy())
        flow_pieces, covered = [], np.zeros_like(whole)
        for component in sorted({c for c in layer2[here] if c}):
            mine = here[layer2[here] == component]
            if resource is None:
                rows = mine[depths[mine] == depths[mine].min()]
            else:
                rows = mine[shallowest_of(keys.iloc[mine], resource).to_numpy()]
            if not rows.size:
                continue
            drawn = run.values[rows].sum(axis=0)
            if float(drawn.mean()) > 1e-12:
                flow_pieces.append(Piece(component, float(drawn.mean()), draws=drawn))
                covered = covered + drawn
        rest = whole - covered
        if float(rest.mean()) > 1e-9 * float(whole.mean()):
            flow_pieces.append(Piece(UNRESOLVED, float(rest.mean()), draws=rest))
        pieces[flow] = flow_pieces or [Piece(None, float(whole.mean()), draws=whole)]
    return pieces


def figure_for_draws(case: str, run, tcs, element: str | None, unit: str,
                     theme: str, year, shows: str = '', of_many: int = 1,
                     mode: str | None = None, params: Params | None = None,
                     split: str = 'none'):
    """
    The Sankey from the Monte Carlo: ribbon widths are MEANS (means add, so
    every bar still balances), each bar carries its rounded 95% interval in
    consistent shared SI units (`>= 1.0` rule, 2-3 significant digits).

    - `split='none'` (default): draws Monte Carlo uncertainty halos (`P2.5` core,
      `P97.5` translucent envelope) and alloy/element summaries on recovered bars.
    - `split='metal_wheel'`: bands every ribbon across the entire network by
      its final UNEP Metal Wheel outcome (`R1 Carrier`, `R2 Alloy / Tramp`,
      `R3 Byproduct`, `R4 Slag / dross`, `Sorting loss`, `Handed off`).
    """
    from src.rest import flow_roles
    case_folder = getattr(run, 'case', '') or ''
    roles = flow_roles(case_folder) if case_folder else None
    mode = mode or node_mode(params)
    eff_split = 'metal_wheel' if (split == 'metal_wheel' and element is None) else 'none'
    flow_ids = list(dict.fromkeys(list(tcs['Input_FlowID']) + list(tcs['Output_FlowID'])))
    which = _which(shows, of_many)
    what = plain_label(element, 'material') if element else 'all materials'
    if eff_split == 'metal_wheel':
        title = f'{plain_label(case)} — UNEP Metal Wheel flow outcomes, {year}'
        halo = 'Expected mass and 95% range beside each bar.'
    else:
        title = f'{plain_label(case)} — {what} through the recovery system, {year}'
        halo = ('Inner band width shows the 95% lower bound and outer band the '
                '95% upper bound; expected mass and [95% range] on each bar.')
    term_res = _terminal_resources_from_run(run, year, element)

    if mode == 'process':
        keys = run.keys
        same_year = keys['Year'].astype(str).to_numpy() == str(year)
        depths = depth_of(keys)
        flow_depths = {}
        for flow in flow_ids:
            here = same_year & (keys['Stock/Flow ID'] == flow).to_numpy()
            if here.any():
                flow_depths[flow] = int(depths[here].min())
        stage = component_stage(flow_depths, _components_setting(params))
        split_up = processes_by_component(flow_ids, stage, _by_component_setting(params))
        cut = ({stage} if stage else set()) | split_up
        pieces = _monte_carlo_pieces(run, flow_ids, element, year, cut)
        sankey = assemble(pieces, process_names(case_folder), roles,
                          stage=stage, by_component=split_up)
        if sankey is not None:
            _colour(sankey, 'none')
            mw_active = _apply_metal_wheel_to_sankey(
                sankey, case_folder, term_res,
                tcs=tcs, roles=roles,
                band_by_metal_wheel=(eff_split == 'metal_wheel'),
                annotate_bars=(eff_split == 'metal_wheel'),
            )
            if eff_split == 'metal_wheel' and not mw_active:
                return None
            shared_u = _choose_shared_unit(list(sankey.nodes.values()), unit)
            _enrich_terminal_bars(
                sankey, term_res, case_folder,
                roles=roles, element_only=bool(element),
                unit=unit, shared_unit=shared_u, tcs=tcs,
            )
            intervals = {bar: tuple(float(x) for x in np.percentile(arr, [2.5, 97.5]))
                         for bar, arr in sankey.node_draws.items()}
            link_intervals = (
                None if eff_split == 'metal_wheel'
                else {pair: tuple(float(x) for x in np.percentile(arr, [2.5, 97.5]))
                      for pair, arr in sankey.link_draws.items()}
            )
            sec_u = _secondary_units_used(sankey, unit, shared_u)
            unit_txt = _unit_phrase(unit, shared_u, sec_u)
            subtitle = (f'{which}{_reading("process", eff_split)}Monte Carlo '
                        f'({run.values.shape[1]:,} runs; {unit_txt}; '
                        f'{sankey.counted}). {halo}')
            return _draw(
                sankey, title, subtitle, theme, eff_split, unit,
                intervals=intervals, link_intervals=link_intervals,
                case_folder=case_folder,
                show_flow_labels=flow_labels_enabled(params),
            )

    return _flow_figure_for_draws(run, tcs, element, unit, theme, year, roles,
                                  title, which, halo, case_folder,
                                  split=eff_split, term_res=term_res,
                                  params=params)


def _flow_figure_for_draws(run, tcs, element, unit, theme, year, roles, title,
                           which, halo, case_folder,
                           split: str = 'none', term_res: dict | None = None,
                           params: Params | None = None):
    """
    The Monte Carlo Sankey with flows as bars (`sankey_nodes = 'flow'`).

    EDGES COME FROM THEIR TARGET: a transfer s -> t carrying resource r is r's
    whole content of t when nothing else feeds it. Where several sources feed
    one target, an edge is closed by mass balance if it is the last unknown
    at its source or target; anything still open is dropped, and counted.
    """
    nodes, intervals, node_draws = {}, {}, {}
    for flow in dict.fromkeys(list(tcs['Input_FlowID']) + list(tcs['Output_FlowID'])):
        drawn = draws_for(run, flow, element, year)
        if drawn is None or float(drawn.mean()) <= 1e-12:
            continue
        node_draws[flow] = drawn
        nodes[flow] = float(drawn.mean())
        low, high = np.percentile(drawn, [2.5, 97.5])
        intervals[flow] = (float(low), float(high))

    pairs = [(s, t) for s, t in dict.fromkeys(zip(tcs['Input_FlowID'], tcs['Output_FlowID']))
             if s in nodes and t in nodes]
    inbound: dict[str, list[str]] = {}
    for source, target in pairs:
        inbound.setdefault(target, []).append(source)

    zero = np.zeros(run.values.shape[1])
    known: dict[tuple[str, str], np.ndarray] = {}
    open_: list[tuple[str, str]] = []
    for source, target in pairs:
        if len(inbound[target]) == 1:
            known[(source, target)] = node_draws[target]
            continue
        mine = tcs[(tcs['Input_FlowID'] == source) & (tcs['Output_FlowID'] == target)]
        wanted = {str(r) for r in mine['TC_target_key'] if str(r)}
        if element is not None:
            wanted &= {element}
        total, shared = zero.copy(), False
        for resource in sorted(wanted):
            feeders = tcs[(tcs['Output_FlowID'] == target)
                          & (tcs['TC_target_key'].astype(str) == resource)]
            if feeders['Input_FlowID'].nunique() > 1:
                shared = True
                break
            drawn = draws_for(run, target, resource, year)
            if drawn is not None:
                total = total + drawn
        if shared:
            open_.append((source, target))
        else:
            known[(source, target)] = total

    changed = True
    while changed and open_:
        changed, still = False, []
        for source, target in open_:
            if len([1 for s, _ in open_ if s == source]) == 1:
                out = sum((a for (s, _), a in known.items() if s == source), zero.copy())
                known[(source, target)] = np.maximum(0.0, node_draws[source] - out)
                changed = True
            elif len([1 for _, t in open_ if t == target]) == 1:
                into = sum((a for (_, t), a in known.items() if t == target), zero.copy())
                known[(source, target)] = np.maximum(0.0, node_draws[target] - into)
                changed = True
            else:
                still.append((source, target))
        open_ = still

    links, link_intervals = [], {}
    for pair, drawn in known.items():
        if float(drawn.mean()) > 1e-12:
            links.append((*pair, float(drawn.mean())))
            link_intervals[pair] = tuple(float(x) for x in np.percentile(drawn, [2.5, 97.5]))
    if not links:
        return None
    sankey = Sankey(nodes=nodes, links=links, names=flow_names(nodes, case_folder),
                    roles=dict(roles or {}),
                    counted=f'{len(nodes)} flows, {len(links)} transfers')
    mw_active = _apply_metal_wheel_to_sankey(
        sankey, case_folder, term_res or {},
        tcs=tcs, roles=roles,
        band_by_metal_wheel=(split == 'metal_wheel'),
        annotate_bars=(split == 'metal_wheel'),
    )
    if split == 'metal_wheel' and not mw_active:
        return None
    shared_u = _choose_shared_unit(list(sankey.nodes.values()), unit)
    _enrich_terminal_bars(
        sankey, term_res or {}, case_folder,
        roles=roles, element_only=bool(element),
        unit=unit, shared_unit=shared_u, tcs=tcs,
    )
    note = f' {len(open_)} transfer(s) omitted.' if open_ else ''
    sec_u = _secondary_units_used(sankey, unit, shared_u)
    unit_txt = _unit_phrase(unit, shared_u, sec_u)
    subtitle = (f'{which}{_reading("flow", split)}Monte Carlo ({run.values.shape[1]:,} runs; '
                f'{unit_txt}; {sankey.counted}). {halo}{note}')
    return _draw(
        sankey, title, subtitle, theme, split, unit,
        intervals=intervals,
        link_intervals=None if split == 'metal_wheel' else link_intervals,
        case_folder=case_folder,
        show_flow_labels=flow_labels_enabled(params),
    )


def figure_metal_wheel_sankey_elements(
    case: str,
    run,
    unit: str,
    theme: str,
    year=None,
    *,
    exclude_carriers: bool = False,
    max_elements: int | None = None,
):
    """
    Element-level UNEP Metal Wheel Sankey (3-column DAG):

        Carrier wheel process  -->  Chemical element  -->  UNEP Metal Wheel fate

    Uses `src.alloy_elements.evaluate_metal_wheel_elements()` so Layer-3 alloy
    studies expand each alloy grade via `alloy_compositions.csv` (RAWCLICMaterials)
    and partition every element per Monte Carlo draw across Main/Side/Loss splits
    from `metal_wheel.csv`, while Layer-4 elemental studies use direct draws.

    - `exclude_carriers=False`: full elemental mass balance across all rings.
    - `exclude_carriers=True`: zoomed view excluding Ring-1 bulk carrier metals
      so alloying, high-tramp (`*`), byproduct, and Ring-4 slag-loss elements are
      clearly visible.
    """
    from src.alloy_elements import evaluate_metal_wheel_elements
    from src.recovery_db import read_metal_wheel
    from src.report import _case_local_db

    case_folder = getattr(run, 'case', '') or ''
    res = evaluate_metal_wheel_elements(run, case_folder, year=str(year) if year is not None else None)
    if not res.records:
        return None

    recs = [r for r in res.records if (r['ring_num'] != 1 if exclude_carriers else True)]
    if not recs:
        return None

    local_db = _case_local_db(case_folder)
    wheel = read_metal_wheel(local_db=local_db)
    hub_by_carrier: dict[str, str] = {}
    if not wheel.empty:
        for csys in {r['carrier_system'] for r in recs}:
            sub = wheel[wheel['carrier_system'].str.lower() == csys.lower()]
            r1 = sub[sub['wheel_ring'].astype(str).str.startswith('1_')]
            hub_by_carrier[csys] = (str(r1.iloc[0]['element']).strip()
                                    if not r1.empty else csys.split('_')[0])

    # Determine per-record outcome draw split (exact per-draw mass conservation).
    def _rec_outcome_draws(rec: dict) -> dict[str, np.ndarray]:
        out: dict[str, np.ndarray] = {}
        sep = rec['sep_rec_draws']
        ret = rec['ret_draws']
        bp = rec['byproduct_draws']
        lost = rec['lost_draws']
        if float(sep.mean()) > 1e-12:
            k = 'R1_carrier' if rec['ring_num'] == 1 else 'R2_refinable'
            out[k] = out[k] + sep if k in out else sep.copy()
        if float(ret.mean()) > 1e-12:
            k = 'R2_tramp' if rec['tramp_risk'] == 'high' else 'R2_alloy'
            out[k] = out[k] + ret if k in out else ret.copy()
        if float(bp.mean()) > 1e-12:
            out['R3_byproduct'] = out['R3_byproduct'] + bp if 'R3_byproduct' in out else bp.copy()
        if float(lost.mean()) > 1e-12:
            out['R4_metallurgical_loss'] = (
                out['R4_metallurgical_loss'] + lost if 'R4_metallurgical_loss' in out else lost.copy()
            )
        return out

    # Decide Column-1 bar keys: merge identical (ring, tramp) elements across carriers,
    # separate elements that play distinct metallurgical roles (e.g. Fe carrier vs Fe* in Al,
    # or Si retained in Al vs Si lost in Fe slag).
    el_sigs: dict[str, set[tuple[int, bool]]] = {}
    for rec in recs:
        el_sigs.setdefault(rec['element'], set()).add((rec['ring_num'], rec['tramp_risk'] == 'high'))

    def _elem_bar_key_label(rec: dict) -> tuple[str, str]:
        el = rec['element']
        hub = hub_by_carrier.get(rec['carrier_system'], rec['carrier_system'].split('_')[0])
        is_tramp = rec['tramp_risk'] == 'high'
        if rec['ring_num'] == 1:
            return f'{el}::carrier::{rec["carrier_system"]}', el
        if is_tramp:
            return f'{el}::tramp::{rec["carrier_system"]}', f'{el}* (tramp in {hub})'
        if len(el_sigs.get(el, set())) > 1:
            return f'{el}::{rec["carrier_system"]}', f'{el} (in {hub})'
        return el, el

    # Aggregate raw element totals to pick top N and fold tiny trace tails cleanly.
    cap = max_elements if max_elements is not None else (12 if exclude_carriers else 10)
    raw_elem_mass: dict[str, float] = {}
    raw_elem_label: dict[str, str] = {}
    for rec in recs:
        ek, elbl = _elem_bar_key_label(rec)
        raw_elem_mass[ek] = raw_elem_mass.get(ek, 0.0) + rec['in_mean']
        raw_elem_label[ek] = elbl

    ranked_elems = sorted(raw_elem_mass, key=lambda k: (-raw_elem_mass[k], k))
    if len(ranked_elems) > cap + 1:
        kept_elems = set(ranked_elems[:cap])
        n_folded = len(ranked_elems) - cap
    else:
        kept_elems = set(ranked_elems)
        n_folded = 0

    n_draws = run.values.shape[1]
    zeros = lambda: np.zeros(n_draws, dtype=np.float64)

    carrier_draws: dict[str, np.ndarray] = {}
    carrier_names: dict[str, str] = {}
    elem_draws: dict[str, np.ndarray] = {}
    elem_names: dict[str, str] = {}
    elem_outcome_mass: dict[str, dict[str, float]] = {}
    out_draws: dict[str, np.ndarray] = {}
    ce_seg_draws: dict[tuple[str, str], dict[str, np.ndarray]] = {}
    eo_draws: dict[tuple[str, str], np.ndarray] = {}

    for rec in recs:
        csys = rec['carrier_system']
        cid = f'CARRIER::{csys}'
        hub = hub_by_carrier.get(csys, csys.split('_')[0])
        proc_lbl = rec['process'] or plain_label(csys, 'process')
        carrier_names[cid] = f'{proc_lbl} · {hub} wheel'

        ek_raw, elbl_raw = _elem_bar_key_label(rec)
        if ek_raw in kept_elems:
            eid = f'ELEM::{ek_raw}'
            elem_names[eid] = elbl_raw
        else:
            eid = 'ELEM::__OTHER__'
            elem_names[eid] = f'Other trace elements ({n_folded})'

        od = _rec_outcome_draws(rec)
        if not od:
            continue

        carrier_draws[cid] = carrier_draws.get(cid, zeros()) + rec['in_draws']
        elem_draws[eid] = elem_draws.get(eid, zeros()) + rec['in_draws']
        for okey, arr in od.items():
            oid = f'OUT::{okey}'
            out_draws[oid] = out_draws.get(oid, zeros()) + arr
            seg_bucket = ce_seg_draws.setdefault((cid, eid), {})
            seg_bucket[okey] = seg_bucket.get(okey, zeros()) + arr
            eo_draws[(eid, oid)] = eo_draws.get((eid, oid), zeros()) + arr
            em = elem_outcome_mass.setdefault(eid, {})
            em[okey] = em.get(okey, 0.0) + float(arr.mean())

    nodes: dict[str, float] = {}
    names: dict[str, str] = {}
    roles: dict[str, str] = {}
    node_colours: dict[str, str] = {}
    intervals: dict[str, tuple[float, float]] = {}

    for cid, arr in carrier_draws.items():
        m = float(arr.mean())
        if m <= 1e-12:
            continue
        nodes[cid] = m
        names[cid] = carrier_names[cid]
        roles[cid] = 'intermediate'
        node_colours[cid] = NEUTRAL
        lo, hi = np.percentile(arr, [2.5, 97.5])
        intervals[cid] = (float(lo), float(hi))

    # Total entering mass per carrier wheel (all rings, including Ring 1) so
    # each element bar shows its true 3-sig-digit % share of its carrier wheel.
    carrier_full_total: dict[str, float] = {}
    for rec in res.records:
        carrier_full_total[rec['carrier_system']] = (
            carrier_full_total.get(rec['carrier_system'], 0.0) + float(rec['in_mean'])
        )

    elem_carrier_denom: dict[str, float] = {}
    for rec in recs:
        csys = rec['carrier_system']
        ek_raw, _ = _elem_bar_key_label(rec)
        eid = f'ELEM::{ek_raw}' if ek_raw in kept_elems else 'ELEM::__OTHER__'
        if eid not in elem_carrier_denom:
            elem_carrier_denom[eid] = carrier_full_total.get(csys, 0.0)

    for eid, arr in elem_draws.items():
        m = float(arr.mean())
        if m <= 1e-12:
            continue
        nodes[eid] = m
        denom = elem_carrier_denom.get(eid, 0.0)
        if denom > 1e-12 and eid != 'ELEM::__OTHER__':
            pct_str = _format_pct(m / denom)
            names[eid] = f'{elem_names[eid]} ({pct_str})'
        else:
            names[eid] = elem_names[eid]
        roles[eid] = 'intermediate'
        dom = max(elem_outcome_mass[eid].items(), key=lambda kv: kv[1])[0]
        node_colours[eid] = MW_OUTCOME_COLOUR.get(dom, NEUTRAL)
        lo, hi = np.percentile(arr, [2.5, 97.5])
        intervals[eid] = (float(lo), float(hi))

    for oid, arr in out_draws.items():
        m = float(arr.mean())
        if m <= 1e-12:
            continue
        okey = oid.split('::', 1)[1]
        nodes[oid] = m
        names[oid] = MW_OUTCOME_LABEL.get(okey, okey)
        roles[oid] = 'loss' if okey == 'R4_metallurgical_loss' else 'recovered'
        node_colours[oid] = MW_OUTCOME_COLOUR.get(okey, NEUTRAL)
        lo, hi = np.percentile(arr, [2.5, 97.5])
        intervals[oid] = (float(lo), float(hi))

    links: list[tuple[str, str, float]] = []
    segments: dict[tuple[str, str], dict[str, float]] = {}
    present_outcomes: set[str] = set()

    for (cid, eid), omap in ce_seg_draws.items():
        if cid not in nodes or eid not in nodes:
            continue
        seg = {ok: float(a.mean()) for ok, a in omap.items() if float(a.mean()) > 1e-12}
        tot = sum(seg.values())
        if tot <= 1e-12:
            continue
        links.append((cid, eid, tot))
        segments[(cid, eid)] = seg
        present_outcomes.update(seg)

    for (eid, oid), arr in eo_draws.items():
        if eid not in nodes or oid not in nodes:
            continue
        m = float(arr.mean())
        if m <= 1e-12:
            continue
        okey = oid.split('::', 1)[1]
        links.append((eid, oid, m))
        segments[(eid, oid)] = {okey: m}
        present_outcomes.add(okey)

    if not links:
        return None

    ordered_keys = sorted(present_outcomes, key=lambda k: MW_OUTCOME_ORDER.get(k, 99))
    sankey = Sankey(
        nodes=nodes,
        links=links,
        names=names,
        roles=roles,
        node_colours=node_colours,
        segments=segments,
        counted=f'{len(carrier_draws)} wheels, {len(elem_draws)} element groups',
        band_order=ordered_keys,
        band_colours={k: MW_OUTCOME_COLOUR.get(k, NEUTRAL) for k in ordered_keys},
    )

    yr_txt = f', {res.year}' if res.year else ''
    case_disp = plain_label(case)
    shared_u = _choose_shared_unit(list(sankey.nodes.values()), unit)
    sec_u = _secondary_units_used(sankey, unit, shared_u)
    unit_txt = _unit_phrase(unit, shared_u, sec_u)
    basis_note = (
        'Alloy compositions expanded to chemical elements; Main, Side, and Loss splits follow the Metal Wheel.'
        if res.has_alloy_expansion
        else 'Direct elemental flows partitioned across Metal Wheel metallurgical outcomes.'
    )
    if exclude_carriers:
        title = f'{case_disp} — alloying, tramp & slag-loss elements (Metal Wheel){yr_txt}'
        subtitle = (
            f'Zoomed view excluding Ring-1 bulk carrier metals (* = high tramp risk). '
            f'Monte Carlo ({n_draws:,} runs; {unit_txt}). {basis_note} '
            f'Expected mass and [95% range] beside each bar.'
        )
    else:
        title = f'{case_disp} — element-level UNEP Metal Wheel outcomes{yr_txt}'
        subtitle = (
            f'Carrier wheel → element → metallurgical fate (* = high tramp risk). '
            f'Monte Carlo ({n_draws:,} runs; {unit_txt}). {basis_note} '
            f'Expected mass and [95% range] beside each bar.'
        )
    return _draw(
        sankey, title, subtitle, theme, 'metal_wheel', unit,
        intervals=intervals,
        label_sides={0: 'left', 1: 'left', 2: 'right'},
        case_folder=case_folder,
        show_flow_labels=False,
        show_bar_key=False,
    )


# Element quality class colour map (strictly drawn from our 7 verified
# FigureTests-safe chromatic colours + neutral grey -> guaranteed 0 colour faults).
QUALITY_COLOURS: dict[str, str] = {
    'base_metal': RECOVERED_BAR,          # #146947 forest green
    'functional_alloying': '#005ea2',     # USWDS strong blue
    'residual': '#e69f00',                # Okabe-Ito amber
    'tramp': LOSS_BAR,                    # #a72f10 terracotta red
    'side_stream': '#785ef0',             # IBM violet (EEE / smelter side streams)
    'loss': COMPONENT_BAR,                # #808080 pure neutral grey
}
QUALITY_LABELS: dict[str, str] = {
    'base_metal': 'Base metal',
    'functional_alloying': 'Functional alloying',
    'residual': 'Residual / tolerated',
    'tramp': 'Tramp / harmful',
    'side_stream': 'Side-stream byproduct',
    'loss': 'Lost (slag, dross, off-gas)',
}


def _group_side_streams(st, adj: float) -> list[dict]:
    """
    Group separable smelter side-stream elements from a `CarrierElementStream`
    into distinct metallurgical recovery circuits (`Ag` anode slimes, `Ni`
    electrolyte bleed, `Sn` converter dust/slag, `Zn` fuming oxide, etc.)
    strictly from `metal_wheel.csv`'s `side_stream` and `wheel_ring` metadata.
    """
    hub = st.hub_element
    circuit_order = {'slimes': 0, 'bleed': 1, 'converter': 2, 'dust': 3, 'other': 4}
    buckets: dict[str, list[dict]] = {}
    for rec in st.elements:
        sm = rec['side_mass'] * adj
        if sm <= 1e-12:
            continue
        el = rec['element']
        ss = str(rec.get('side_stream', '')).lower()
        ring = str(rec.get('wheel_ring', ''))
        if 'slime' in ss or 'precious' in ss or (
            ring == '2_dissolve_refinable' and el in {'Ag', 'Au', 'Pd', 'Pt', 'Rh', 'Se', 'Te'}
        ):
            ck = 'slimes'
        elif 'electrolyte' in ss or 'niso4' in ss or el in {'Ni', 'Co'}:
            ck = 'bleed'
        elif 'converter' in ss or 'tbrc' in ss or 'sn-pb' in ss or el in {'Sn', 'Pb', 'Sb', 'Bi', 'In'}:
            ck = 'converter'
        elif 'flue' in ss or 'krs' in ss or 'waelz' in ss or 'oxide' in ss or el in {'Zn', 'Cd', 'Ga', 'Ge'}:
            ck = 'dust'
        else:
            ck = 'other'
        buckets.setdefault(ck, []).append({**rec, '_adj_side': sm})

    groups: list[dict] = []
    for ck in sorted(buckets, key=lambda k: circuit_order.get(k, 9)):
        els = sorted(buckets[ck], key=lambda r: (-r['_adj_side'], r['element']))
        tot = sum(r['_adj_side'] for r in els)
        lead = els[0]['element']
        groups.append({
            'key': ck,
            'lead': lead,
            'title': f'{lead} ({hub})',
            'mass': tot,
            'elements': els,
        })
    return groups


def _compact_upstream_name(raw: str) -> str:
    """Trim repetitive technology/prefix words on narrow upstream bars."""
    txt = str(raw or '').strip()
    if not txt:
        return txt
    # Strip ` · Manual` / ` · EAF` only if long, and tighten verbose prefixes.
    if ' · ' in txt and len(txt) > 26:
        txt = txt.split(' · ', 1)[0].strip()
    txt = txt.replace('Shredding & sorting: ', 'Shredding: ')
    txt = txt.replace('Electronics & circuit board treatment', 'Electronics & circuit boards')
    txt = txt.replace('Aluminium remelting & refining', 'Aluminium remelting')
    txt = txt.replace('Copper smelting & refining', 'Copper smelting')
    return txt


def _render_element_quality(
    *,
    base: Sankey,
    up_nodes: dict[str, float],
    up_links: list[tuple[str, str, float]],
    up_col: dict[str, int],
    up_names: dict[str, str],
    up_roles: dict[str, str],
    smelter_bars: dict[str, object],
    non_smelter_sinks: list[str],
    smelter_col: int,
    unit: str,
    eff_shared: str,
    title: str,
    subtitle: str,
    theme: str,
    min_element_share: float,
    max_elements_per_stream: int,
    show_flow_labels: bool,
    case_folder: str | None,
):
    """
    Dedicated publication renderer for `element_quality_sankey.png`:
      - Compact left upstream columns (`Inflow -> Dismantling -> Components -> Mechanical`)
        with thin dark hairline dividers and full-height saturated component x alloy bands.
      - Wide right metallurgical stages (`Metallurgical recovery -> Final outputs -> Function -> Elements`):
        - Expanding alloy-retaining streams (`>= 0.1%` non-base elements) flow straight
          into `Function` (`Base metal`, `Functional alloying`, `Residual`, `Tramp / harmful`)
          and fan via coloured curved ribbons directly to single-line `Elements` on the right.
        - Pure refined streams (e.g. electrolytic Cu), individual violet side-stream circuits
          (`Ag`, `Ni`, `Sn`, `Zn`), slags, off-gas/resin, mechanical losses, and external
          recycling streams terminate cleanly in `Final outputs` with strictly 1–2 short lines.
      - Clean aligned 2-block footer: left = `After the smelters: element function`,
        right = `Before the smelters: component · alloy (entering mass)`.
    """
    from src.alloy_elements import QUALITY_CLASS_ORDER

    bar_w = 3.2
    divider_col = '#2c2c2c'
    left = 30.0
    col_stream = smelter_col + 1
    col_qc = smelter_col + 2
    col_elem = smelter_col + 3

    # Asymmetric column x-positions: compact left, generous right corridors.
    x_smelter = min(530.0, left + max(1, smelter_col) * 126.0)
    col_x: dict[int, float] = {}
    if smelter_col > 0:
        step_up = (x_smelter - left) / smelter_col
        for c in range(smelter_col + 1):
            col_x[c] = left + c * step_up
    else:
        col_x[0] = left
    col_x[col_stream] = x_smelter + 225.0
    col_x[col_qc] = col_x[col_stream] + 275.0
    col_x[col_elem] = col_x[col_qc] + 220.0
    width = max(1480, int(np.ceil(col_x[col_elem] + 235.0)))

    # Wrap subtitle cleanly to canvas width.
    wrap_chars = max(SUBTITLE_WRAP, int((width - 2 * left) / 5.9))
    sub_lines = textwrap.wrap(subtitle, wrap_chars) or ['']
    subtitle_bottom = 44.0 + 16.0 * len(sub_lines)
    header_y = subtitle_bottom + 18.0
    top = header_y + 26.0

    # Order upstream columns cleanly (largest smelters first in `smelter_col` -> zero crossing!).
    ordered_smelters = sorted(smelter_bars.items(), key=lambda kv: -up_nodes[kv[0]])
    other_smelter_col = [
        n for n, c in up_col.items() if c == smelter_col and n not in smelter_bars
    ]
    up_columns: dict[int, list[str]] = {}
    for n, c in up_col.items():
        if c <= smelter_col:
            up_columns.setdefault(c, []).append(n)
    up_order: dict[str, int] = {}
    for c in sorted(up_columns):
        if c == smelter_col:
            rank = {p: i for i, (p, _) in enumerate(ordered_smelters)}
            up_columns[c].sort(key=lambda n: (rank.get(n, 999), -up_nodes[n]))
        elif c == 0:
            up_columns[c].sort(key=lambda n: -up_nodes[n])
        else:
            def _bary(node: str) -> float:
                feeds = [up_order[s] for s, t, _ in up_links if t == node and s in up_order]
                return sum(feeds) / len(feeds) if feeds else 0.0
            up_columns[c].sort(key=lambda n: (_bary(n), -up_nodes[n]))
        for pos, n in enumerate(up_columns[c]):
            up_order[n] = pos

    # Mass scale: total inflow spans ~490 pt so major metal ribbons look bold and dense.
    total_in = max((sum(up_nodes[n] for n in up_columns.get(0, [])), 1e-12))
    scale = 490.0 / total_in

    # Position upstream bars tightly (`gap = 12..20 pt`).
    box: dict[str, tuple[float, float, float]] = {}
    cursor: dict[str, dict[str, float]] = {}
    for c in sorted(up_columns):
        y = top
        gap_c = 18.0 if c == smelter_col else 12.0
        for pos, n in enumerate(up_columns[c]):
            sz = max(up_nodes[n] * scale, 2.0)
            box[n] = (col_x[c], y, sz)
            cursor[n] = {'out': y, 'in': y}
            y += sz + gap_c

    # Build post-smelter structures (Col 5 `Final outputs`, Col 6 `Function`, Col 7 `Elements`).
    col5_entries: list[dict] = []       # ordered top-to-bottom in `Final outputs`
    expanding_blocks: list[dict] = []   # streams expanding into Col 6 `Function` -> Col 7 `Elements`
    present_q_classes: set[str] = set()
    post_links: list[tuple[str, str, float, str]] = []  # (src, dst, mass, colour)

    for pbar, st in ordered_smelters:
        csys = st.carrier_system
        hub = st.hub_element
        adj = (up_nodes[pbar] / st.total_in) if st.total_in > 1e-12 else 1.0
        main_m = st.total_main * adj
        side_m = st.total_side * adj
        loss_m = st.total_loss * adj

        if main_m > 1e-12:
            # Data-driven expansion rule: expand into `Function -> Elements` whenever
            # non-base elements represent >= 0.1% of the recovered stream (alloy-retaining
            # metals like Al and Steel), while pure refined cathodes (e.g. 100% Cu)
            # terminate cleanly in `Final outputs` alongside their side-stream circuits.
            non_base_share = sum(
                r['main_share'] for r in st.elements if r['quality_class'] != 'base_metal'
            )
            expands = non_base_share >= 1e-3

            mid_node = f'EQ_MAIN::{csys}'
            stream_lbl = {
                'Al': 'Aluminium stream', 'Fe': 'Steel stream', 'Cu': 'Copper stream',
            }.get(hub, f'{hub} stream')
            m_txt = _format_mass_sig3(main_m, unit, eff_shared)

            if expands:
                present_q_classes.add('base_metal')
                col5_entries.append({
                    'id': mid_node, 'mass': main_m, 'colour': QUALITY_COLOURS['base_metal'],
                    'kind': 'expanding', 'lines': [f'{stream_lbl} · {m_txt}'],
                    'smelter': pbar,
                })
                post_links.append((pbar, mid_node, main_m, QUALITY_COLOURS['base_metal']))

                # Partition elements into Function classes (`>= min_element_share`), folding tiny trace.
                by_qc: dict[str, list[dict]] = {}
                for rec in st.elements:
                    if rec['main_mass'] * adj > 1e-12:
                        by_qc.setdefault(rec['quality_class'], []).append(rec)
                qc_order = sorted(by_qc, key=lambda k: QUALITY_CLASS_ORDER.get(k, 9))
                shown_qcs: list[str] = []
                folded_m = 0.0
                for qc in qc_order:
                    qm = sum(r['main_mass'] for r in by_qc[qc]) * adj
                    if (qm / main_m) >= min_element_share or qc == 'base_metal':
                        shown_qcs.append(qc)
                    else:
                        folded_m += qm
                if not shown_qcs and qc_order:
                    shown_qcs = [qc_order[0]]
                    folded_m = 0.0

                qc_items: list[dict] = []
                for qc in shown_qcs:
                    els_here = sorted(by_qc[qc], key=lambda r: (-r['main_mass'], r['element']))
                    qc_raw = sum(r['main_mass'] for r in els_here) * adj
                    qc_mass = qc_raw + (folded_m if qc == shown_qcs[0] else 0.0)
                    qc_share = qc_raw / main_m if main_m > 1e-12 else 0.0
                    if qc_mass <= 1e-12:
                        continue
                    present_q_classes.add(qc)
                    qc_node = f'EQ_QC::{csys}::{qc}'
                    qc_col = QUALITY_COLOURS.get(qc, COMPONENT_BAR)
                    qc_title = {
                        'base_metal': 'Base metal',
                        'functional_alloying': 'Functional alloying',
                        'residual': 'Residual',
                        'tramp': 'Tramp / harmful',
                    }.get(qc, QUALITY_LABELS.get(qc, qc))

                    kept = [r for r in els_here if r['main_share'] >= min_element_share][:max_elements_per_stream]
                    if not kept and els_here:
                        kept = [els_here[0]]
                    kept_m = sum(r['main_mass'] for r in kept) * adj
                    rem_m = max(0.0, qc_mass - kept_m)
                    emit_trace = (rem_m / main_m) >= min_element_share

                    el_rows: list[dict] = []
                    for idx_k, r in enumerate(kept):
                        em = r['main_mass'] * adj + (rem_m if (idx_k == 0 and not emit_trace) else 0.0)
                        sym = f'{r["element"]}*' if r['tramp_risk'] == 'high' else r['element']
                        el_m_txt = _format_mass_sig3(r['main_mass'] * adj, unit, eff_shared)
                        el_p_txt = _format_pct(r['main_share'])
                        el_rows.append({
                            'id': f'EQ_EL::{csys}::{qc}::{r["element"]}',
                            'mass': em, 'colour': qc_col,
                            'label': f'{sym}  {el_m_txt} ({el_p_txt})',
                            'is_base': (qc == 'base_metal'),
                        })
                    if emit_trace:
                        el_rows.append({
                            'id': f'EQ_EL::{csys}::{qc}::trace',
                            'mass': rem_m, 'colour': qc_col,
                            'label': f'Other ({hub})  {_format_mass_sig3(rem_m, unit, eff_shared)} ({_format_pct(rem_m / main_m)})',
                            'is_base': False,
                        })

                    qc_items.append({
                        'id': qc_node, 'qc': qc, 'mass': qc_mass, 'colour': qc_col,
                        'lines': [qc_title, f'{_format_mass_sig3(qc_mass, unit, eff_shared)} ({_format_pct(qc_share)})'],
                        'elements': el_rows,
                    })
                    post_links.append((mid_node, qc_node, qc_mass, qc_col))

                expanding_blocks.append({
                    'csys': csys, 'stream_id': mid_node, 'qc_items': qc_items,
                })
            else:
                present_q_classes.add('base_metal')
                # Pure cathode stream terminates cleanly in `Final outputs` (2 short lines).
                sub_purity = f'{hub} 100%'
                tramps = [
                    r for r in st.elements
                    if r['quality_class'] != 'base_metal' and r['main_share'] >= 1e-5
                ]
                if tramps:
                    max_t = max(r['main_share'] for r in tramps)
                    sub_purity = f'{hub} 100% (tramp <0.01%)' if max_t < 1e-4 else f'{hub} 100%'
                col5_entries.append({
                    'id': mid_node, 'mass': main_m, 'colour': QUALITY_COLOURS['base_metal'],
                    'kind': 'terminal', 'lines': [f'{stream_lbl} · {m_txt}', sub_purity],
                    'smelter': pbar,
                })
                post_links.append((pbar, mid_node, main_m, QUALITY_COLOURS['base_metal']))

        # 2. Individual metallurgical side-stream circuits (e.g. Ag, Ni, Sn, Zn from Cu smelter).
        if side_m > 1e-12:
            present_q_classes.add('side_stream')
            for grp in _group_side_streams(st, adj):
                sg_id = f'EQ_SIDE::{csys}::{grp["key"]}'
                gm = grp['mass']
                gm_txt = _format_mass_sig3(gm, unit, eff_shared)
                sig_els = [r for r in grp['elements'] if r['_adj_side'] >= 0.01 * gm][:3]
                if len(sig_els) >= 2:
                    det = ', '.join(
                        f'{r["element"]} {_format_mass_sig3(r["_adj_side"], unit, eff_shared)}'
                        for r in sig_els
                    )
                    s_lines = [f'{grp["title"]} · {gm_txt}', det]
                else:
                    s_lines = [f'{grp["title"]} · {gm_txt}']
                col5_entries.append({
                    'id': sg_id, 'mass': gm, 'colour': QUALITY_COLOURS['side_stream'],
                    'kind': 'terminal', 'lines': s_lines, 'smelter': pbar,
                })
                post_links.append((pbar, sg_id, gm, QUALITY_COLOURS['side_stream']))

        # 3. Smelter slag / dross (+ separate Off-gas & resin when organic fraction >= 5%).
        if loss_m > 1e-12:
            present_q_classes.add('loss')
            rest_loss_m = st.rest_loss_mass * adj
            elem_loss_m = max(0.0, loss_m - rest_loss_m)
            split_offgas = (rest_loss_m >= 0.05 * loss_m) and (elem_loss_m > 1e-12)
            mineral_m = elem_loss_m if split_offgas else loss_m

            loss_title = 'Dross (Al)' if hub == 'Al' else (
                'Slag (Steel)' if hub == 'Fe' else f'Slag ({hub})'
            )
            el_loss_denom = (st.total_loss - st.rest_loss_mass) if split_offgas else st.total_loss
            l_items = [
                (e['element'], e['loss_mass'] / el_loss_denom)
                for e in st.elements
                if el_loss_denom > 1e-12 and (e['loss_mass'] / el_loss_denom) >= 0.02
            ]
            if not split_offgas and st.rest_loss_mass / st.total_loss >= 0.05:
                l_items.append(('Resin', st.rest_loss_mass / st.total_loss))
            l_items.sort(key=lambda kv: -kv[1])
            l_lines = [f'{loss_title} · {_format_mass_sig3(mineral_m, unit, eff_shared)}']
            if l_items:
                l_lines.append(', '.join(f'{nm} {_format_pct(sh)}' for nm, sh in l_items[:3]))
            l_id = f'EQ_LOSS::{csys}'
            col5_entries.append({
                'id': l_id, 'mass': mineral_m, 'colour': QUALITY_COLOURS['loss'],
                'kind': 'terminal', 'lines': l_lines, 'smelter': pbar,
            })
            post_links.append((pbar, l_id, mineral_m, QUALITY_COLOURS['loss']))

            if split_offgas:
                og_id = f'EQ_OFFGAS::{csys}'
                col5_entries.append({
                    'id': og_id, 'mass': rest_loss_m, 'colour': QUALITY_COLOURS['loss'],
                    'kind': 'terminal',
                    'lines': [
                        f'Off-gas ({hub}) · {_format_mass_sig3(rest_loss_m, unit, eff_shared)}',
                        'Organic resin & glass 100%',
                    ],
                    'smelter': pbar,
                })
                post_links.append((pbar, og_id, rest_loss_m, QUALITY_COLOURS['loss']))

    # 4. Non-smelter exits (sorting losses, external magnet/refrigerant recycling) -> 1 crisp line each!
    for b in sorted(non_smelter_sinks, key=lambda n: -up_nodes[n]):
        role_b = up_roles.get(b, 'loss')
        if role_b == 'loss':
            present_q_classes.add('loss')
        nm_b = up_names.get(b, b)
        # Compact 1-line loss / external labels matching the reference.
        if nm_b.lower().startswith('loss at '):
            short_b = nm_b[8:].strip()
            if 'shredding' in short_b.lower():
                nm_b = 'Loss (Shredding)'
            elif 'electronics' in short_b.lower():
                nm_b = 'Loss (Electronics)'
            else:
                nm_b = f'Loss ({short_b})'
        m_b = _format_mass_sig3(up_nodes[b], unit, eff_shared)
        c_b = QUALITY_COLOURS['loss'] if role_b == 'loss' else (
            HANDOFF_BAR if role_b == 'handoff' else QUALITY_COLOURS['base_metal']
        )
        col5_entries.append({
            'id': b, 'mass': up_nodes[b], 'colour': c_b, 'kind': 'terminal',
            'lines': [f'{nm_b} · {m_b}'], 'smelter': None, 'is_handoff': (role_b == 'handoff'),
        })

    # --- Layout Col 5 (`Final outputs`) cleanly ---
    # Position bars compactly so each bar sits close to its 1-2 line label.
    y5 = top
    col5_lbl_pos: dict[str, tuple[float, float, float]] = {}  # id -> (lbl_y, h_est, mid_y)
    prev_lbl_bot = top - 20.0
    for idx5, ent in enumerate(col5_entries):
        eid = ent['id']
        sz = max(ent['mass'] * scale, 2.0)
        n_ln = len(ent['lines'])
        h_est = n_ln * 12.2 + 3.5
        if idx5 > 0:
            prev_ent = col5_entries[idx5 - 1]
            if ent['kind'] == 'expanding':
                # Leave room for preceding terminal bar's label (e.g. Dross above Steel stream).
                y5 = max(y5 + 10.0, prev_lbl_bot + 10.0)
            elif prev_ent['kind'] == 'expanding':
                y5 += 8.0
            else:
                y5 = max(y5 + 9.0, prev_lbl_bot + 7.5 - sz / 2.0)
        box[eid] = (col_x[col_stream], y5, sz)
        cursor[eid] = {'out': y5, 'in': y5}
        if ent['kind'] == 'expanding':
            lbl_y = y5 + 4.0 + h_est / 2.0
            prev_lbl_bot = y5 + sz
        else:
            mid_y = y5 + sz / 2.0
            lbl_y = max(mid_y, prev_lbl_bot + 6.5 + h_est / 2.0)
            prev_lbl_bot = lbl_y + h_est / 2.0
        col5_lbl_pos[eid] = (lbl_y, h_est, y5 + sz / 2.0)
        y5 += sz

    # --- Layout Col 6 (`Function`) and Col 7 (`Elements`) cleanly ---
    # Align each expanding stream's Base metal horizontally with its Col 5 stream when room,
    # otherwise gently below the previous stream's last element (matching the reference!).
    qc_box: dict[str, tuple[float, float, float]] = {}
    qc_lbl_pos: dict[str, tuple[float, float]] = {}   # id -> (lbl_y, h_est)
    elem_targets: list[dict] = []                     # curves + labels for Col 7
    y_elem_cursor = top
    y_qc_cursor = top

    for blk_i, blk in enumerate(expanding_blocks):
        st_y = box[blk['stream_id']][1]
        y_blk_start = top if blk_i == 0 else max(st_y, y_elem_cursor + 22.0, y_qc_cursor + 24.0)

        yq = y_blk_start
        prev_q_lbl_bot = y_blk_start - 20.0
        non_base_els: list[tuple[dict, dict]] = []  # (qc_item, el_row)

        for qi, qit in enumerate(blk['qc_items']):
            qid = qit['id']
            qsz = max(qit['mass'] * scale, 2.5)
            qh_lbl = len(qit['lines']) * 12.2 + 3.5
            if qi > 0:
                yq = max(yq + 18.0, prev_q_lbl_bot + 10.0)
            qc_box[qid] = (col_x[col_qc], yq, qsz)
            box[qid] = qc_box[qid]
            cursor[qid] = {'out': yq, 'in': yq}

            if qit['qc'] == 'base_metal':
                # Base metal label sits inside top-left of its tall green block.
                ql_y = yq + 4.0 + qh_lbl / 2.0
                prev_q_lbl_bot = yq + qsz
                # Base metal element flows straight across to Col 7!
                base_el = qit['elements'][0]
                elem_targets.append({
                    'qc_id': qid, 'el': base_el, 'is_base': True,
                    'y0': yq, 'y1': yq + qsz, 'lbl_y': yq + 9.0,
                })
                y_elem_cursor = max(y_elem_cursor, yq + qsz)
            else:
                ql_y = max(yq + qsz / 2.0, prev_q_lbl_bot + 7.0 + qh_lbl / 2.0)
                prev_q_lbl_bot = ql_y + qh_lbl / 2.0
                for er in qit['elements']:
                    non_base_els.append((qit, er))
            qc_lbl_pos[qid] = (ql_y, qh_lbl)
            yq += qsz

        y_qc_cursor = max(yq, prev_q_lbl_bot)

        # Space all non-base elements evenly downward along Col 7 (`step = 21.0 pt` -> >= 9 pt gap!).
        ye = y_elem_cursor + 15.0
        for qit, er in non_base_els:
            ethick = max(er['mass'] * scale, 1.5)
            elem_targets.append({
                'qc_id': qit['id'], 'el': er, 'is_base': False,
                'y0': ye - ethick / 2.0, 'y1': ye + ethick / 2.0, 'lbl_y': ye,
            })
            ye += 21.0
        y_elem_cursor = max(y_elem_cursor, ye - 6.0)

    plot_bottom = max(
        max((y + sz for _, y, sz in box.values()), default=top + 400.0),
        prev_lbl_bot + 10.0,
        y_qc_cursor + 10.0,
        y_elem_cursor + 12.0,
    )

    # --- Build Aligned 2-Block Footer (`After the smelters` left | `Before the smelters` right) ---
    footer_fn_labels = {
        'base_metal': 'Base metal (target product)',
        'functional_alloying': 'Functional alloying element',
        'residual': 'Residual (tolerated)',
        'tramp': 'Tramp / harmful',
        'side_stream': 'Recovered in a side stream',
        'loss': 'Lost (slag, dross, off-gas)',
    }
    fn_order = ('base_metal', 'functional_alloying', 'residual', 'tramp', 'side_stream', 'loss')
    left_swatches = [
        (footer_fn_labels[k], QUALITY_COLOURS[k], 0.92)
        for k in fn_order if k in present_q_classes
    ]

    # Collect entering component · alloy items for right footer (when component x alloy banded).
    right_swatches: list[tuple[str, str, float]] = []
    if base.segments and base.band_colours:
        # Entering mass per band key from column-0 links.
        col0_set = set(up_columns.get(0, []))
        band_mass: dict[str, float] = {}
        for (s, t), segs in base.segments.items():
            if s in col0_set:
                for bk, bv in segs.items():
                    band_mass[bk] = band_mass.get(bk, 0.0) + bv
        for bk in (base.band_order or list(base.band_colours)):
            bm = band_mass.get(bk, 0.0)
            if bm <= 1e-12:
                continue
            if KEY_JOIN in bk:
                c_raw, m_raw = bk.split(KEY_JOIN, 1)
                c_full = component_name(c_raw)
                c_disp = c_full.split(' & ', 1)[0].split(',', 1)[0].strip() if len(c_full) > 16 else c_full
                m_disp = material_name(m_raw)
                entry_lbl = f'{c_disp} · {m_disp}  {_format_mass_sig3(bm, unit, eff_shared)}'
            else:
                entry_lbl = f'{material_name(bk)}  {_format_mass_sig3(bm, unit, eff_shared)}'
            right_swatches.append((
                entry_lbl,
                base.band_colours[bk],
                (base.band_alphas or {}).get(bk, 0.85),
            ))

    row_h = 19.0
    if right_swatches:
        n_rows_r = len(left_swatches) if (left_swatches and len(right_swatches) <= 4 * len(left_swatches)) else (
            (len(right_swatches) + 3) // 4
        )
        n_rows_r = max(1, n_rows_r)
        base_q, extra_q = divmod(len(right_swatches), n_rows_r)
        n_right_cols = max(3, base_q + (1 if extra_q else 0))
    else:
        n_rows_r = 0
        base_q, extra_q, n_right_cols = 0, 0, 0
    n_footer_rows = max(len(left_swatches), n_rows_r)
    footer_top = plot_bottom + 24.0
    footer_rows_y0 = footer_top + 18.0
    height = int(np.ceil(footer_rows_y0 + n_footer_rows * row_h + 24.0))

    # --- Render Canvas ---
    figure, axes, colours = canvas(width, height, theme)
    label(axes, left, 22, title, 14.5, colours['title'], 'normal')
    axes.text(
        left, 44, '\n'.join(sub_lines), fontsize=9.8, color=colours['sub'],
        fontweight='normal', ha='left', va='top', linespacing=1.28, parse_math=False,
    )

    def _draw_stroke(pts: list[tuple[float, float]], stroke_col: str, lw: float, zorder: int = 3) -> None:
        codes = [Path.MOVETO] + [Path.LINETO] * (len(pts) - 1)
        axes.add_patch(PathPatch(
            Path(pts, codes), fill=False, edgecolor=stroke_col,
            linewidth=lw, capstyle='round', joinstyle='round', zorder=zorder,
        ))

    def _rect_path(rx: float, ry: float, rw: float, rh: float) -> Path:
        return Path(
            [(rx, ry), (rx + rw, ry), (rx + rw, ry + rh), (rx, ry + rh), (rx, ry)],
            [Path.MOVETO, Path.LINETO, Path.LINETO, Path.LINETO, Path.CLOSEPOLY],
        )

    def _draw_ribbon(x0: float, x1: float, y0a: float, y1a: float, y0b: float, y1b: float,
                     fc: str, alpha: float = 0.88, ec: str = 'none', lw: float = 0.0, zorder: int = 2) -> None:
        axes.add_patch(PathPatch(
            _ribbon_path(x0, x1, y0a, y1a, y0b, y1b),
            facecolor=fc, edgecolor=ec, linewidth=lw, alpha=alpha, zorder=zorder,
        ))

    # Top stage headers + subtle grey underlines (matching the reference).
    stage_hdrs: dict[int, str] = {
        smelter_col: 'Metallurgical recovery',
        col_stream: 'Final outputs',
        col_qc: 'Function',
        col_elem: 'Elements',
    }
    if smelter_col - 1 >= 1:
        stage_hdrs[smelter_col - 1] = 'Mechanical & pre-treatment'
    if smelter_col - 2 >= 1:
        stage_hdrs[smelter_col - 2] = 'Components'
    for c_idx, h_txt in stage_hdrs.items():
        cx = col_x[c_idx]
        if c_idx == col_elem:
            hx = cx + 60.0
            hw = 58.0
        elif c_idx == col_stream:
            hx = cx + 95.0
            hw = 70.0
        elif c_idx == col_qc:
            hx = cx + 75.0
            hw = 55.0
        else:
            nx = col_x.get(c_idx + 1, cx + 120.0)
            hx = cx + 0.48 * (nx - cx)
            hw = min(56.0, 0.42 * (nx - cx))
        axes.text(
            hx, header_y, h_txt, fontsize=9.5, color=colours['sub'],
            fontweight='normal', ha='center', va='bottom', parse_math=False,
        )
        _draw_stroke([(hx - hw, header_y + 4.0), (hx + hw, header_y + 4.0)], colours['rule'], 0.8, zorder=2)

    # --- Draw Upstream Ribbons (Cols 0 .. smelter_col, plus non-smelter exit links into Col 5) ---
    sorted_up_links = sorted(
        up_links,
        key=lambda e: (box[e[0]][0], box[e[0]][1], box[e[1]][1]),
    )
    up_mids: list[tuple[str, str, float, float, float, float]] = []
    for s, t, val in sorted_up_links:
        x0 = box[s][0] + bar_w
        x1 = box[t][0]
        thick = max(val * scale, 1.0)
        top0, top1 = cursor[s]['out'], cursor[t]['in']
        cursor[s]['out'] += thick
        cursor[t]['in'] += thick
        up_mids.append((s, t, val, thick, 0.5 * (x0 + x1), 0.5 * (top0 + top1) + thick / 2.0))

        parts = (base.segments or {}).get((s, t))
        if parts and base.band_colours:
            whole = sum(parts.values()) or 1.0
            a0, a1 = top0, top1
            for bk in (base.band_order or list(base.band_colours)):
                sh = parts.get(bk, 0.0)
                if sh <= 0.0:
                    continue
                p_th = thick * sh / whole
                ba = min(0.95, (base.band_alphas or {}).get(bk, 0.85) + 0.08)
                _draw_ribbon(
                    x0, x1, a0, a1, a0 + p_th, a1 + p_th,
                    base.band_colours[bk], alpha=ba, ec=colours['bg'], lw=0.4, zorder=2,
                )
                a0, a1 = a0 + p_th, a1 + p_th
        else:
            r_col = (base.ribbon_colours or {}).get(t) or (base.ribbon_colours or {}).get(s) or RIBBON_SAFE_PALETTE[0]
            if t in non_smelter_sinks and up_roles.get(t) == 'loss':
                r_col = QUALITY_COLOURS['loss']
            _draw_ribbon(x0, x1, top0, top1, top0 + thick, top1 + thick, r_col, alpha=0.82, zorder=2)

    # --- Draw Post-Smelter Ribbons (Col 4 -> Col 5 -> Col 6) ---
    sorted_post_links = sorted(
        post_links,
        key=lambda e: (box[e[0]][0], box[e[0]][1], box[e[1]][1]),
    )
    for s, t, val, r_col in sorted_post_links:
        x0 = box[s][0] + bar_w
        x1 = box[t][0]
        thick = max(val * scale, 1.2)
        top0, top1 = cursor[s]['out'], cursor[t]['in']
        cursor[s]['out'] += thick
        cursor[t]['in'] += thick
        _draw_ribbon(x0, x1, top0, top1, top0 + thick, top1 + thick, r_col, alpha=0.88, zorder=2)

    # --- Draw Col 6 (`Function`) -> Col 7 (`Elements`) Ribbons ---
    for et in elem_targets:
        qid = et['qc_id']
        er = et['el']
        x0 = box[qid][0] + bar_w
        x1 = col_x[col_elem]
        if et['is_base']:
            _draw_ribbon(x0, x1, et['y0'], et['y0'], et['y1'], et['y1'], er['colour'], alpha=0.88, zorder=2)
        else:
            q_sz = max(er['mass'] * scale, 1.3)
            top0 = cursor[qid]['out']
            cursor[qid]['out'] += q_sz
            _draw_ribbon(x0, x1, top0, et['y0'], top0 + q_sz, et['y1'], er['colour'], alpha=0.92, zorder=2)

    # --- Draw Crisp Thin Hairline Dividers (Cols 0..6, PathPatch — zero bulky bars!) ---
    for n, (bx, by, bsz) in box.items():
        if n in up_nodes and up_col.get(n, 0) <= smelter_col:
            fc = divider_col
        elif n in qc_box:
            fc = divider_col if bsz >= 10.0 else QUALITY_COLOURS.get(n.split('::')[-1], divider_col)
        else:
            # Col 5 bars: dark divider for tall metal streams, semantic colour tick for thin exits.
            ent_match = next((e for e in col5_entries if e['id'] == n), None)
            if ent_match and ent_match.get('is_handoff'):
                fc = HANDOFF_EDGE
            elif ent_match and bsz < 10.0:
                fc = ent_match['colour']
            else:
                fc = divider_col
        axes.add_patch(PathPatch(
            _rect_path(bx, by, bar_w, bsz),
            facecolor=fc, edgecolor='none', zorder=4,
        ))

    # --- Place All Text Labels with Strict 2D Anti-Overlap Tracking ---
    occupied: list[tuple[float, float, float, float]] = []
    bar_text_targets: list[tuple] = []
    pill_kw = dict(facecolor=colours['bg'], edgecolor='none', alpha=0.92, pad=1.6)

    # 1. Upstream labels (Cols 0..smelter_col): compact white pill inside top-left of tall bars,
    #    or cleanly below thin bars (`< 34 pt`, e.g. Refrigerants).
    for c in sorted(up_columns):
        nx = col_x.get(c + 1, col_x[c] + 125.0)
        span_c = nx - col_x[c]
        wrap_w = max(14, min(20, int((span_c - 18.0) / 5.4)))
        prev_bot_c = top - 20.0
        for n in up_columns[c]:
            bx, by, bsz = box[n]
            short_nm = _compact_upstream_name(up_names.get(n, n))
            m_txt = _format_mass_sig3(up_nodes[n], unit, eff_shared)
            if bsz < 30.0:
                txt = f'{short_nm} · {m_txt}'
                tx = bx + bar_w + 4.0
                ty = max(by + bsz + 5.0, prev_bot_c + 6.0)
                n_ln = 1
                max_ch = len(txt)
            else:
                w_nm = '\n'.join(textwrap.wrap(short_nm, wrap_w)) or short_nm
                txt = f'{w_nm}\n{m_txt}'
                tx = bx + bar_w + 5.0
                ty = max(by + 4.0, prev_bot_c + 6.0)
                n_ln = txt.count('\n') + 1
                max_ch = max(len(ln) for ln in txt.split('\n'))
            h_est = n_ln * 11.8 + 4.0
            w_est = max_ch * 5.4 + 6.0
            rect = (tx - 2.0, ty - 1.0, tx + w_est, ty + h_est)
            occupied.append(rect)
            prev_bot_c = ty + h_est
            axes.text(
                tx, ty, txt, fontsize=9.0, color=colours['node'],
                fontweight='normal', ha='left', va='top', linespacing=1.18,
                parse_math=False, zorder=6, bbox=pill_kw,
            )

    # 2. Col 5 (`Final outputs`) labels — strictly 1-2 short lines, zero orphan wraps!
    for ent in col5_entries:
        eid = ent['id']
        bx, by, bsz = box[eid]
        lbl_y, h_est, mid_y = col5_lbl_pos[eid]
        txt = '\n'.join(ent['lines'])
        max_ch = max(len(ln) for ln in ent['lines'])
        w_est = max_ch * 5.4 + 6.0
        tx = bx + bar_w + 7.0
        if ent['kind'] == 'expanding':
            ty = by + 4.0
            occupied.append((tx - 2.0, ty - 1.0, tx + w_est, ty + h_est))
            axes.text(
                tx, ty, txt, fontsize=9.0, color=colours['node'],
                fontweight='normal', ha='left', va='top', linespacing=1.18,
                parse_math=False, zorder=6, bbox=pill_kw,
            )
        else:
            if abs(lbl_y - mid_y) > 3.0:
                _draw_stroke(
                    [(bx + bar_w + 1.0, mid_y), (bx + bar_w + 4.0, mid_y), (tx - 2.0, lbl_y)],
                    '#808080', 0.7, zorder=5,
                )
            occupied.append((tx - 2.0, lbl_y - h_est / 2.0, tx + w_est, lbl_y + h_est / 2.0))
            axes.text(
                tx, lbl_y, txt, fontsize=9.0, color=colours['node'],
                fontweight='normal', ha='left', va='center', linespacing=1.18,
                parse_math=False, zorder=6, bbox=pill_kw,
            )

    # 3. Col 6 (`Function`) labels — strictly 2 short lines!
    for blk in expanding_blocks:
        for qit in blk['qc_items']:
            qid = qit['id']
            bx, by, bsz = qc_box[qid]
            lbl_y, h_est = qc_lbl_pos[qid]
            txt = '\n'.join(qit['lines'])
            tx = bx + bar_w + 6.0
            max_ch = max(len(ln) for ln in qit['lines'])
            w_est = max_ch * 5.4 + 6.0
            if qit['qc'] == 'base_metal':
                ty = by + 4.0
                occupied.append((tx - 2.0, ty - 1.0, tx + w_est, ty + h_est))
                axes.text(
                    tx, ty, txt, fontsize=9.0, color=colours['node'],
                    fontweight='normal', ha='left', va='top', linespacing=1.18,
                    parse_math=False, zorder=6, bbox=pill_kw,
                )
            else:
                occupied.append((tx - 2.0, lbl_y - h_est / 2.0, tx + w_est, lbl_y + h_est / 2.0))
                axes.text(
                    tx, lbl_y, txt, fontsize=9.0, color=colours['node'],
                    fontweight='normal', ha='left', va='center', linespacing=1.18,
                    parse_math=False, zorder=6, bbox=pill_kw,
                )

    # 4. Col 7 (`Elements`) — crisp single-line labels on pure white background!
    for et in elem_targets:
        er = et['el']
        tx = col_x[col_elem] + 8.0
        ty = et['lbl_y']
        t_el = axes.text(
            tx, ty, er['label'], fontsize=9.2, color=colours['node'],
            fontweight='normal', ha='left', va='center', parse_math=False, zorder=6,
        )
        bar_text_targets.append((t_el, ty))

    # Optional collision-checked mid-ribbon flow labels on wide smelter inputs only.
    if show_flow_labels and base.link_labels:
        best_mid: dict[tuple[str, str], tuple[str, str, float, float, float, float]] = {}
        for item in up_mids:
            s, t, val, thick, mx, my = item
            lbl = base.link_labels.get((s, t), '').strip()
            if not lbl or t not in smelter_bars:
                continue
            k = (t, lbl.lower())
            if k not in best_mid or val > best_mid[k][2]:
                best_mid[k] = item
        for s, t, val, thick, mx, my in sorted(best_mid.values(), key=lambda it: -it[2]):
            if thick < 18.0:
                continue
            lbl = base.link_labels[(s, t)].strip()
            lw = len(lbl) * 5.6 + 16.0
            lh = 18.0
            cand = (mx - lw / 2.0, my - lh / 2.0, mx + lw / 2.0, my + lh / 2.0)
            if any(_boxes_overlap(cand, occ) for occ in occupied):
                continue
            occupied.append(cand)
            axes.text(
                mx, my, lbl, fontsize=9.0, color=colours['node'],
                fontweight='normal', ha='center', va='center',
                parse_math=False, zorder=7, bbox=pill_kw,
            )

    # --- Aligned 2-Block Footer (`After the smelters` left | `Before the smelters` right) ---
    _draw_stroke([(left, plot_bottom + 10.0), (width - left, plot_bottom + 10.0)], colours['rule'], 0.8, zorder=2)

    axes.text(
        left, footer_top, 'After the smelters: element function',
        fontsize=9.2, color=colours['sub'], fontweight='normal',
        ha='left', va='center', parse_math=False,
    )
    for r_idx, (lbl_txt, fhex, falpha) in enumerate(left_swatches):
        ly = footer_rows_y0 + r_idx * row_h
        axes.add_patch(Rectangle(
            (left, ly), 12.0, 9.0, facecolor=fhex, edgecolor='none', alpha=falpha,
        ))
        t_sw = axes.text(
            left + 20.0, ly + 4.5, lbl_txt, fontsize=9.2, color=colours['node'],
            ha='left', va='center', parse_math=False,
        )
        bar_text_targets.append((t_sw, ly + 4.5))

    if right_swatches:
        rx0 = 320.0
        r_cell = (width - left - rx0) / n_right_cols
        axes.text(
            rx0, footer_top, 'Before the smelters: component · alloy (entering mass)',
            fontsize=9.2, color=colours['sub'], fontweight='normal',
            ha='left', va='center', parse_math=False,
        )
        # Distribute entries evenly across `n_rows_r` rows (row counts differ by <= 1)
        # so total swatches per row across left + right blocks stay strictly balanced.
        pos_r = 0
        for r_off in range(n_rows_r):
            cnt_here = base_q + (1 if r_off < extra_q else 0)
            ly = footer_rows_y0 + r_off * row_h
            for c_off in range(cnt_here):
                lbl_txt, fhex, falpha = right_swatches[pos_r]
                pos_r += 1
                lx = rx0 + c_off * r_cell
                axes.add_patch(Rectangle(
                    (lx, ly), 12.0, 9.0, facecolor=fhex, edgecolor=colours['bg'],
                    linewidth=0.35, alpha=falpha,
                ))
                t_rw = axes.text(
                    lx + 20.0, ly + 4.5, lbl_txt, fontsize=9.2, color=colours['node'],
                    ha='left', va='center', parse_math=False,
                )
                bar_text_targets.append((t_rw, ly + 4.5))

    _align_cap_centers(figure, axes, bar_text_targets)
    return figure


def figure_element_quality_sankey(
    case: str,
    flows_or_run,
    unit: str,
    theme: str,
    *,
    shows: str = '',
    of_many: int = 1,
    roles: dict[str, str] | None = None,
    processes: dict[str, str] | None = None,
    params: Params | None = None,
    case_folder: str | None = None,
    tcs: pd.DataFrame | None = None,
    year=None,
    min_element_share: float = 1e-4,
    max_elements_per_stream: int = 12,
):
    """
    Extended Material-Flow & Element-Quality Sankey (Metal Wheel):
      - Up to the smelters: compact columns with thin dark hairline dividers and
        saturated component × alloy ribbons.
      - After the smelters: `Final outputs` (recovered metal streams, individual
        metallurgical side-stream circuits, slags, off-gas/resin, mechanical
        losses, and external recycling) -> `Function` (`Base metal`, `Functional
        alloying`, `Residual`, `Tramp / harmful`) -> `Elements` (3-significant-digit
        mass and `%` for every element `>= 0.01%`).

    Accepts deterministic `flows: dict[str, pd.DataFrame]` or a `MonteCarloRun`
    object. Returns `None` when the case has no carrier-linked smelters.
    """
    from src.alloy_elements import partition_smelter_streams
    from src.rest import flow_roles

    is_mc = (not isinstance(flows_or_run, dict)) and hasattr(flows_or_run, 'values') and hasattr(flows_or_run, 'keys')
    eff_folder = case_folder or (getattr(flows_or_run, 'case', '') if is_mc else '') or (
        case if os.path.isdir(str(case)) else None
    )
    if not eff_folder or not os.path.isdir(eff_folder):
        return None
    eff_roles = roles if roles is not None else flow_roles(eff_folder)
    eff_procs = processes if processes is not None else process_names(eff_folder)

    if is_mc:
        run = flows_or_run
        eff_tcs = tcs if tcs is not None else getattr(run, 'tcs', None)
        if eff_tcs is None:
            return None
        yr = year if year is not None else max(int(y) for y in run.keys['Year'].unique())
        flow_ids = list(dict.fromkeys(list(eff_tcs['Input_FlowID']) + list(eff_tcs['Output_FlowID'])))
        keys = run.keys
        same_year = keys['Year'].astype(str).to_numpy() == str(yr)
        depths = depth_of(keys)
        flow_depths = {}
        for f in flow_ids:
            here = same_year & (keys['Stock/Flow ID'] == f).to_numpy()
            if here.any():
                flow_depths[f] = int(depths[here].min())
        stage = component_stage(flow_depths, _components_setting(params))
        split_up = processes_by_component(flow_ids, stage, _by_component_setting(params))
        cut = ({stage} if stage else set()) | split_up
        pieces = _monte_carlo_pieces(run, flow_ids, None, yr, cut)
        base = assemble(pieces, eff_procs, eff_roles, split=False, stage=stage, by_component=split_up)
        if base is None:
            return None
        _colour(base, 'none')
        flow_res = _terminal_resources_from_run(run, yr, None)
        solve_note = f'Monte Carlo expected flows ({run.values.shape[1]:,} runs, {yr})'
    else:
        flows = flows_or_run
        eff_tcs = tcs
        base = process_sankey(flows, None, 'component_material', eff_procs, eff_roles, params=params)
        if base is None:
            return None
        flow_res = _terminal_resources_from_flows(flows, None)
        solve_note = 'Single-value mode solve'

    streams = partition_smelter_streams(flow_res, eff_folder, tcs=eff_tcs)
    if not streams:
        return None

    # Identify smelter bars (`P<n>` or per-component `S<n>:<comp>`) present in `base`.
    smelter_bars: dict[str, object] = {}
    replaced_sinks: set[str] = set()
    for csys, st in streams.items():
        pbar = _bar(st.process_num) if st.process_num else ''
        sinks_here = set(st.rec_flows) | set(st.loss_flows)
        if pbar and pbar in base.nodes:
            smelter_bars[pbar] = st
            replaced_sinks.update(sinks_here)
        else:
            feeders = list(dict.fromkeys(
                s for s, t, _ in base.links if t in sinks_here and s in base.nodes
            ))
            if len(feeders) == 1:
                smelter_bars[feeders[0]] = st
                replaced_sinks.update(sinks_here)
    if not smelter_bars:
        return None

    up_nodes: dict[str, float] = {}
    up_names: dict[str, str] = {}
    up_roles: dict[str, str] = {}
    up_links: list[tuple[str, str, float]] = []
    for b, val in base.nodes.items():
        if b in replaced_sinks:
            continue
        up_nodes[b] = val
        up_names[b] = base.names.get(b, b)
        if b in base.roles:
            up_roles[b] = base.roles[b]
    for s, t, v in base.links:
        if s in smelter_bars and t in replaced_sinks:
            continue
        if s in up_nodes and t in up_nodes:
            up_links.append((s, t, v))

    up_col = assign_columns(list(up_nodes), up_links)
    smelter_col = max(up_col[p] for p in smelter_bars)
    base_sources = {s for s, _, _ in up_links}
    non_smelter_sinks = [b for b in up_nodes if b not in base_sources and b not in smelter_bars]
    for b in non_smelter_sinks:
        up_col[b] = smelter_col + 1

    eff_shared = _choose_shared_unit(list(up_nodes.values()), unit)
    tmp_sk = Sankey(nodes=dict(up_nodes), links=list(up_links), names=dict(up_names), roles=dict(up_roles))
    _enrich_terminal_bars(
        tmp_sk, flow_res, eff_folder,
        roles=eff_roles, element_only=False, unit=unit, shared_unit=eff_shared, tcs=eff_tcs,
    )
    for b in non_smelter_sinks:
        up_names[b] = tmp_sk.names.get(b, up_names[b])

    sec_u = _secondary_units_used(base, unit, eff_shared)
    unit_txt = _unit_phrase(unit, eff_shared, sec_u)
    case_disp = plain_label(case)
    which = _which(shows, of_many)
    before_phrase = (
        'Before smelters: component and alloy bands; '
        if base.segments else
        'Before smelters: component and process flows; '
    )
    title = f'{case_disp} — material flows with element quality (Metal Wheel)'
    subtitle = (
        f'{which}{before_phrase}after smelters: element function and composition '
        f'(3 significant digits, * = high tramp risk). {solve_note}; {unit_txt}.'
    )
    return _render_element_quality(
        base=base,
        up_nodes=up_nodes,
        up_links=up_links,
        up_col=up_col,
        up_names=up_names,
        up_roles=up_roles,
        smelter_bars=smelter_bars,
        non_smelter_sinks=non_smelter_sinks,
        smelter_col=smelter_col,
        unit=unit,
        eff_shared=eff_shared,
        title=title,
        subtitle=subtitle,
        theme=theme,
        min_element_share=min_element_share,
        max_elements_per_stream=max_elements_per_stream,
        show_flow_labels=flow_labels_enabled(params),
        case_folder=eff_folder,
    )


# =============================================================================
# 8. STAGE 03 ENTRY POINT
# =============================================================================

def draw(folder: str | None = None, params: Params | None = None,
         tables: dict | None = None) -> None:
    """
    Draw every deterministic Sankey for one case into
    `<figures>/<case>/deterministic/` (kept apart from stage 04's Monte Carlo
    Sankeys, which would otherwise overwrite them):

        total.<fmt>              the whole system, banded by `figures.sankey_split`
        <resource>.<fmt>         one per resource, if `figures.element_figures`
        total_by_<level>.<fmt>   extra bandings named in `figures.sankey_detail`
    """
    params = params or current()
    folder = folder or params.run.data_folder
    unit = unit_drawn(params)
    shows, of_many = chosen_entry(folder, tables, params.run.scenario)
    edges, flows = replay(folder, tables, params.run.scenario)
    case = os.path.basename(folder.rstrip('/'))

    from src.rest import flow_roles
    roles = flow_roles(folder)
    processes = process_names(folder)
    names = flow_names(flows, folder)
    mode = node_mode(params)
    split = split_mode(params)

    # THE RESOURCES THIS STUDY IS ABOUT (`figures.resources`), at whatever depth
    # each sits -- a case can mix depths, and picking one layer for it silently
    # dropped bulk metals from mixed-depth cases (2026-09-25).
    resources = [None]
    if params.figures.element_figures:
        wanted = tuple(params.figures.resources or ())
        found = sorted({r for frame in flows.values() for r in resource_of(frame).unique() if r})
        resources += [r for r in found if r in wanted] or found

    print(f'{folder}: {len(flows)} flows, {len(edges)} transfers, showing {shows}'
          + (f' of {of_many} combinations' if of_many > 1 else ''))
    root = folder_for(params.figures.out_dir, folder, params.run.scenario)
    target = os.path.join(root, 'deterministic')

    jobs = [(resource or 'total', resource, None) for resource in resources]
    jobs += [(f'total_by_{level}', None, level) for level in detail_levels(params)
             if level != split]
    if getattr(params.figures, 'metal_wheel', True) and split != 'metal_wheel':
        jobs.append(('metal_wheel_sankey', None, 'metal_wheel'))

    import matplotlib.pyplot as plt
    written = []
    for stem, resource, level in jobs:
        figure = figure_for(case, edges, flows, resource, unit, params.figures.theme,
                            shows=shows, of_many=of_many, roles=roles, names=names,
                            processes=processes, mode=mode,
                            split=level or split, params=params,
                            case_folder=folder)
        if figure is None:
            continue
        for path in write(figure, target, stem, params.figures.enabled(),
                          params.figures.dpi, essential=True):
            print(f'  wrote {path}')
            written.append(path)
        plt.close(figure)

    if getattr(params.figures, 'metal_wheel', True):
        fig_eq = figure_element_quality_sankey(
            case, flows, unit, params.figures.theme,
            shows=shows, of_many=of_many, roles=roles, processes=processes,
            params=params, case_folder=folder,
        )
        if fig_eq is not None:
            for path in write(fig_eq, target, 'element_quality_sankey', params.figures.enabled(),
                              params.figures.dpi, essential=True):
                print(f'  wrote {path}')
                written.append(path)
            plt.close(fig_eq)

    from src.figure_style import report_sweep
    report_sweep(root, 'flow diagrams', written)
