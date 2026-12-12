"""
Draw the flow network of a data folder as a Sankey diagram.

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

    ./.venv/bin/python plot_flows.py                       # the case in params_schema.py
    ./.venv/bin/python plot_flows.py data/reference/basic_test

Everything about the output -- which formats, which resolution, which palette,
whether the per-element figures are drawn -- is a parameter in
`src/params_schema.py`, not a flag. Change it there.

Writes <out_dir>/<case>/total.<fmt> plus one figure per element, in every
format switched on by `figures.png`, `figures.svg` and `figures.pdf`. Rendering goes through matplotlib, so all
formats come from one drawing and cannot disagree.

Two things this has to get right, both of which a naive script gets wrong:

  * Rows are NESTED. A row at element depth is part of its material row, not an
    addition to it, so summing a flow's Value column counts the same mass up to
    four times. Totals are taken at one depth only -- the shallowest depth the
    flow actually has, since flows are truncated at the layer their TC targeted
    (see documentation/MODEL_MECHANICS.md).

  * Edge magnitudes are not in the solution file, which records the state of
    each flow rather than the transfer between them. They are recomputed here
    by replaying the model's own process loop, so the picture cannot drift from
    what the model actually does.
"""
import os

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

LAYERS = ['Layer 1', 'Layer 2', 'Layer 3', 'Layer 4']
LAYER_NAMES = ['product', 'component', 'material', 'element']


def depth_of(frame: pd.DataFrame) -> pd.Series:
    """How many layer columns a row populates. 1 = product, 4 = element."""
    return (frame[LAYERS] != '').sum(axis=1)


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

    A Sankey is one snapshot, and a case can hold several years. The LAST is
    taken, not the first: every other output of a run is headlined on the last
    year of the selection, and a diagram quietly showing the first was the
    defect this replaced (DEFECTS.md section 3.7). Narrow `run.years` to draw a
    different one.
    """
    model = RecoveryModelOptimized(data_folder=folder, layer_names=LAYER_NAMES,
                                   tables=tables, scenario=scenario)
    return describe(model.input_data[-1]), len(model.input_data)


def unit_drawn(params: Params) -> str:
    """
    The unit the numbers on the figure are actually in.

    NOT the `Unit` column of the inputs table, which is the unit the source
    file declared -- kt, from upstream. The engine converts every inflow into
    `run.working_unit` on the way in, so a figure labelled from the source
    column was out by a factor of a million: aluminium in the 2030 electronics
    case printed as `887,760.1 kt` when it is 887,760 kg.
    """
    return params.run.working_unit


def replay(folder: str, tables: dict | None = None,
           scenario: str | None = None):
    """
    Re-run the model's process loop, recording the mass on every edge.

    Returns (edges, flows) where edges maps (source, target) -> dataframe of
    the transferred rows, and flows maps flow id -> dataframe of its contents.
    The combination replayed is the one `chosen_entry` names.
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


def finest_layer(frame: pd.DataFrame) -> str:
    """
    The deepest layer this case actually resolves.

    NOT always Layer 4, and assuming it was is why per-resource Sankeys were
    silently missing. `bev_electronics_wiring` stops at material -- copper,
    alalloy, fealloy at Layer 3, Layer 4 empty in every row -- so a set built
    from Layer 4 came back empty and the loop drew `total` and nothing else. No
    error, no warning, just one figure where there should have been four.
    `carcomposition_mockup` is material-keyed too and never had them either.

    `src/plot_monte_carlo.py` has the same function for the same reason. The fix
    was applied there and not here.

    ⚠️ ONE DEPTH FOR A WHOLE FRAME, which a mixed case does not have. Use
    `resource_of` to ask row by row.
    """
    for column in ('Layer 4', 'Layer 3', 'Layer 2'):
        if column in frame.columns and (frame[column].astype(str) != '').any():
            return column
    return 'Layer 2'


def resource_of(frame: pd.DataFrame) -> pd.Series:
    """
    What each row is a quantity OF: the value of its own deepest filled layer.

    A CASE CAN MIX DEPTHS. The traction motor resolves the magnet to elements
    at Layer 4 and copper, aluminium, steel and lamination to materials at
    Layer 3. `finest_layer` has to answer with one column for the frame, and
    for that case it answers Layer 4 -- so every metal row reads blank and
    silently leaves the figure. That is why 02 drew Nd, Pr, Dy, Tb and nothing
    else: no copper Sankey at all (2026-09-25).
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
    A mask for one resource's own rows: the shallowest depth it appears at.

    ⚠️ A RESOURCE CAN MATCH AT TWO DEPTHS AT ONCE, and then summing the matches
    counts its mass twice. `resource_of` gives each row the value of its own
    deepest filled layer, so a component called `copper` holding a material
    called `copper` answers `copper` on BOTH rows -- the parent and its only
    child -- and they carry the same mass by construction.

    That is not a corner case. Every traction motor case is built this way
    (copper, aluminium, steel, lamination, magnet) and so is the battery (all
    twelve components), because upstream names a component after the thing it
    is made of. Found 2026-09-28 by wiring the Monte Carlo Sankey into 03: the
    picture balanced within itself and then failed to match the model --
    F_collected read 141.0 M kg of copper against a true 70.5 M.

    The fix is the nesting rule this module already applies to a flow's
    aggregate (MODEL_MECHANICS §1): a deeper row is a SUB-QUANTITY of its
    parent, never an addition to it, so take the shallowest depth among the
    rows that match and leave the rest alone. Where a resource appears at one
    depth only -- every element case, and every recovered flow in all nine
    cases -- this changes nothing.

    `resource` of None means the flow's own total, which is the same rule with
    nothing to match on.
    """
    depths = depth_of(frame)
    if resource is None:
        return depths == depths.min()
    match = resource_of(frame) == resource
    if not match.any():
        return match
    return match & (depths == depths[match].min())


def mass(frame: pd.DataFrame, element: str | None) -> float:
    """
    Total mass in a set of rows, without double counting the nesting.

    For an element figure, that element's own rows; otherwise the shallowest
    depth present, which is that flow's own aggregate. Both go through
    `shallowest_of`, which is where the rule is written down.
    """
    if frame is None or len(frame) == 0:
        return 0.0
    frame = frame.copy()
    frame['Value'] = pd.to_numeric(frame['Value'])
    return float(frame.loc[shallowest_of(frame, element), 'Value'].sum())


def assign_columns(nodes: list[str], links: list[tuple]) -> dict[str, int]:
    """Place each flow in a column: one further right than its furthest source."""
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


# How much subtitle fits on one line, and how far apart the lines sit. 12.5pt
# DejaVu Sans on a 1180pt canvas with a 20pt margin each side takes about 170
# characters; 150 leaves room for the wide glyphs a resource name can bring.
SUBTITLE_CHARS = 150
SUBTITLE_STEP = 17


def _sankey_node_colour(node: str, roles: dict[str, str] | None,
                        sources: set[str]) -> str:
    """Role-based USWDS Grade 60 colour so even 30-flow Sankeys stay CVD-safe."""
    if roles and node in roles:
        return USWDS_BANDS.get(roles[node], USWDS_BANDS['intermediate'])
    low = node.lower()
    if 'loss' in low or 'slag' in low or 'dross' in low:
        return USWDS_BANDS['loss']
    if node not in sources:
        return USWDS_BANDS['recovered']
    return USWDS_BANDS['intermediate']


def render(nodes, links, column, title, subtitle, theme: str,
           intervals=None, roles: dict[str, str] | None = None,
           link_intervals: dict[tuple[str, str], tuple[float, float]] | None = None):
    """
    Lay out and draw the Sankey. Node height and ribbon width represent mass.

    When `link_intervals` is provided (Monte Carlo mode), uncertain ribbons draw
    an Uncertainty-Halo Sankey (Lupton & Allwood style): a solid inner core for
    the 95% lower bound (`P2.5`) inside a translucent outer halo spanning the
    95% upper bound (`P97.5`), while deterministic flows stay crisp with no halo.
    """
    width = 1280 if intervals else 1100
    height = 760 if intervals else 600
    left, right, top, bottom = 24, (280 if intervals else 190), 86, 36
    node_width = 16
    gap = 46 if intervals else 30

    import textwrap
    lines = textwrap.wrap(subtitle, 115) or ['']
    top += SUBTITLE_STEP * (len(lines) - 1)

    sources_set = {s for s, _, _ in links}
    max_col = max(column.values(), default=0)
    columns = {}
    for node in nodes:
        col_idx = max_col if (max_col > 0 and node not in sources_set) else column[node]
        columns.setdefault(col_idx, []).append(node)

    order = {}
    for index in sorted(columns):
        if index == 0:
            columns[index].sort(key=lambda n: -nodes[n])
        else:
            def barycentre(node: str) -> float:
                sources_n = [order[s] for s, t, _ in links if t == node and s in order]
                return sum(sources_n) / len(sources_n) if sources_n else 0.0
            columns[index].sort(key=lambda n: (barycentre(n), -nodes[n]))
        for position, node in enumerate(columns[index]):
            order[node] = position

    usable = height - top - bottom
    tallest = max(sum(nodes[n] for n in group) for group in columns.values())
    busiest = max(len(group) for group in columns.values())
    scale = (usable - gap * (busiest - 1)) / tallest if tallest else 1

    span = (width - left - right - node_width) / max(1, max(columns) or 1)
    box, cursor = {}, {}
    for index, group in columns.items():
        y = top
        for node in group:
            size = max(nodes[node] * scale, 1.5)
            box[node] = (left + index * span, y, size)
            cursor[node] = {'out': y, 'in': y}
            y += size + gap

    figure, axes, colours = canvas(width, height, theme)
    label(axes, left, 24, title, 14.5, colours['title'], 'normal')
    sub_text = '\n'.join(lines)
    axes.text(left, 48, sub_text, fontsize=10, color=colours['sub'],
              fontweight='normal', ha='left', va='top', linespacing=1.3,
              parse_math=False)

    colour = {node: _sankey_node_colour(node, roles, sources_set) for node in nodes}

    # Ribbons first, so nodes and labels sit on top.
    for source, target, value in sorted(links, key=lambda l: -l[2]):
        if value <= 0:
            continue
        thickness = max(value * scale, 0.8)
        x0 = box[source][0] + node_width
        x1 = box[target][0]
        y0 = cursor[source]['out'] + thickness / 2
        y1 = cursor[target]['in'] + thickness / 2
        cursor[source]['out'] += thickness
        cursor[target]['in'] += thickness
        mid = (x0 + x1) / 2
        ribbon = Path([(x0, y0), (mid, y0), (mid, y1), (x1, y1)],
                      [Path.MOVETO, Path.CURVE4, Path.CURVE4, Path.CURVE4])
        band = link_intervals.get((source, target)) if link_intervals else None
        if band is not None and (band[1] - band[0]) > 1e-6 * max(value, 1e-12):
            lo_w = max(band[0] * scale, 0.6)
            hi_w = max(band[1] * scale, thickness)
            # Outer translucent 95% upper envelope (`P97.5`)
            axes.add_patch(PathPatch(ribbon, fill=False, edgecolor=colour[source],
                                     alpha=0.18, linewidth=hi_w,
                                     capstyle='butt', joinstyle='round'))
            # Inner solid core (`P2.5` guaranteed lower bound)
            axes.add_patch(PathPatch(ribbon, fill=False, edgecolor=colour[source],
                                     alpha=0.52, linewidth=lo_w,
                                     capstyle='butt', joinstyle='round'))
        else:
            axes.add_patch(PathPatch(ribbon, fill=False, edgecolor=colour[source],
                                     alpha=0.42, linewidth=thickness,
                                     capstyle='butt', joinstyle='round'))

    # Place node rectangles and ONE single multi-line text block per node
    # (plain English label + value + optional 95% interval, zero text_gap).
    text_fs = 9.5
    placed_nodes: list[tuple[float, float]] = []
    for node, (x, y, size) in box.items():
        axes.add_patch(Rectangle((x, y), node_width, size, facecolor=colour[node],
                                 edgecolor='none'))
        text_x = x + node_width + 8
        node_name = plain_label(node, 'flow')
        if intervals and node in intervals:
            low, high = intervals[node]
            node_text = f'{node_name}\n{nodes[node]:,.1f}  [{low:,.1f} – {high:,.1f}]'
        else:
            node_text = f'{node_name}\n{nodes[node]:,.1f}'

        # Optical capital-height vertical centering for Luciole: matplotlib's
        # descender-padded va='center' shifts lines with descenders (`gjpqy`)
        # more than lines without descenders (capitals/digits only).
        has_desc = any(ch in node_name for ch in 'gjpqy')
        cap_offset = (0.107 if has_desc else 0.050) * text_fs
        text_y = y + size / 2.0 + cap_offset
        while any(abs(text_x - px) < 120 and abs(text_y - py) < 30 for px, py in placed_nodes):
            text_y += 30
        placed_nodes.append((text_x, text_y))
        axes.text(text_x, text_y, node_text, fontsize=text_fs, color=colours['node'],
                  fontweight='normal', ha='left', va='center', linespacing=1.25,
                  parse_math=False,
                  bbox=dict(facecolor=colours['bg'], edgecolor='none', alpha=0.85, pad=1.5))

    return figure


def figure_for(case: str, edges, flows, element: str | None, unit: str, theme: str,
               shows: str = '', of_many: int = 1, roles: dict[str, str] | None = None):
    """Build one deterministic Sankey figure, for total mass or a single element."""
    nodes = {flow: mass(frame, element) for flow, frame in flows.items()}
    nodes = {flow: value for flow, value in nodes.items() if value > 1e-12}
    links = [(s, t, mass(frame, element)) for (s, t), frame in edges.items()
             if s in nodes and t in nodes and mass(frame, element) > 1e-12]
    if not links:
        return None

    which = f'{shows}. ' if shows else ''
    if of_many > 1:
        which = f'{shows} — one of {of_many} in this run. '

    case_disp = plain_label(case)
    if element:
        depth = max((layer_holding(frame, element) for frame in flows.values()
                     if frame is not None and len(frame)), default='Layer 3')
        elem_disp = plain_label(element, 'material')
        title = f'{case_disp} — {elem_disp} through the recovery system (deterministic)'
        subtitle = (f'{which}Single-value mode solve; {depth} rows only. '
                    f'Mass in {unit} ({len(nodes)} flows, {len(links)} transfers).')
    else:
        title = f'{case_disp} — material flows (deterministic)'
        subtitle = (f'{which}Single-value mode solve; each flow totalled at its shallowest depth. '
                    f'Mass in {unit} ({len(nodes)} flows, {len(links)} transfers).')
    return render(nodes, links, assign_columns(list(nodes), links), title,
                  subtitle, theme, roles=roles)


def draws_for(run, flow: str, resource: str | None, year) -> np.ndarray | None:
    """
    The draws behind one node: a flow's mass, for one resource, in one year.

    Returns (draws,) or None when the flow holds nothing there. Rows are summed
    PER DRAW, which is the whole point -- the interval of a sum is not the sum
    of its parts' intervals.
    """
    keys = run.keys
    same_year = keys['Year'].astype(str).to_numpy() == str(year)
    is_flow = (keys['Stock/Flow ID'] == flow).to_numpy()
    here = np.flatnonzero(is_flow & same_year)
    if not here.size:
        return None
    # The shallowest depth, for the aggregate AND for a named resource: a
    # component called `copper` and the material inside it both answer
    # `copper`, and adding them counts the same mass twice. See
    # `shallowest_of`, which states the rule and where it came from.
    rows = here[shallowest_of(keys.iloc[here], resource).to_numpy()]
    if not rows.size:
        return None
    return run.values[rows].sum(axis=0)


def figure_for_draws(case: str, run, tcs, element: str | None, unit: str,
                     theme: str, year, shows: str = '', of_many: int = 1):
    """
    The same Sankey, drawn from the Monte Carlo instead of one point solve.

    ⚠️ WHAT A SANKEY CANNOT DO. A ribbon's width is a single number, so this
    figure shows MEANS and prints each node's 95% interval beside it. It is also
    ONE YEAR out of eleven. Both limits are the figure's, not the model's, and
    2026-09-25 is when they were said out loud: "they are only good for 1 year
    and they do not show uncertainties".

    MEANS ARE THE RIGHT CENTRAL VALUE HERE, and the only one that would work:
    means add, so what enters a node still equals what leaves it and the picture
    balances exactly. Medians would not -- the ribbons into a node would not sum
    to the node -- and the deterministic run this replaces is every coefficient
    at its mode, which is neither.

    EDGES COME FROM THEIR TARGET. A transfer s -> t carrying resource r is that
    resource's whole content of t, because nothing else feeds it: checked across
    all four traction motor cases, every node fed from several places separates
    by resource. Where that does not hold the edge is dropped rather than
    guessed, and the subtitle says how many.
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

    inbound = {}
    outbound = {}
    unique_edges = list(dict.fromkeys(zip(tcs['Input_FlowID'], tcs['Output_FlowID'])))
    for source, target in unique_edges:
        if source in nodes and target in nodes:
            inbound.setdefault(target, []).append(source)
            outbound.setdefault(source, []).append(target)

    known_link_draws: dict[tuple[str, str], np.ndarray] = {}
    unresolved: list[tuple[str, str]] = []
    for (source, target) in unique_edges:
        if source not in nodes or target not in nodes:
            continue
        if len(inbound[target]) == 1:
            known_link_draws[(source, target)] = node_draws[target]
        else:
            mine = tcs[(tcs['Input_FlowID'] == source)
                       & (tcs['Output_FlowID'] == target)]
            wanted = {str(r) for r in mine['TC_target_key'] if str(r)}
            if element is not None:
                wanted &= {element}
            acc = np.zeros(run.values.shape[1], dtype=np.float64)
            has_shared = False
            for resource in sorted(wanted):
                others = tcs[(tcs['Output_FlowID'] == target)
                             & (tcs['TC_target_key'].astype(str) == resource)]
                if others['Input_FlowID'].nunique() > 1:
                    has_shared = True
                    break
                drawn = draws_for(run, target, resource, year)
                if drawn is not None:
                    acc = acc + drawn
            if has_shared:
                unresolved.append((source, target))
            else:
                known_link_draws[(source, target)] = acc

    # Exact per-draw mass-conservation closure for multi-parent nodes: whenever
    # a source or target has only ONE unresolved edge left, compute its exact
    # per-draw flow array so its 95% halo band is also exact.
    changed = True
    while changed and unresolved:
        changed = False
        still_open = []
        for source, target in unresolved:
            open_from_src = [t for s, t in unresolved if s == source]
            open_to_tgt = [s for s, t in unresolved if t == target]
            if len(open_from_src) == 1:
                known_out = sum(
                    (arr for (s, _), arr in known_link_draws.items() if s == source),
                    np.zeros(run.values.shape[1], dtype=np.float64),
                )
                known_link_draws[(source, target)] = np.maximum(0.0, node_draws[source] - known_out)
                changed = True
            elif len(open_to_tgt) == 1:
                known_in = sum(
                    (arr for (_, t), arr in known_link_draws.items() if t == target),
                    np.zeros(run.values.shape[1], dtype=np.float64),
                )
                known_link_draws[(source, target)] = np.maximum(0.0, node_draws[target] - known_in)
                changed = True
            else:
                still_open.append((source, target))
        unresolved = still_open

    ambiguous = len(unresolved)
    links = []
    link_intervals: dict[tuple[str, str], tuple[float, float]] = {}
    for (s, t), arr in known_link_draws.items():
        m = float(arr.mean())
        if m > 1e-12:
            links.append((s, t, m))
            lo, hi = np.percentile(arr, [2.5, 97.5])
            link_intervals[(s, t)] = (float(lo), float(hi))
    if not links:
        return None

    from src.rest import flow_roles
    roles = flow_roles(run.case) if getattr(run, 'case', '') else None

    which = f'{shows}. ' if shows else ''
    if of_many > 1:
        which = f'{shows} — one of {of_many} in this run. '
    case_disp = plain_label(case)
    what = plain_label(element, 'material') if element else 'all materials'
    note = (f' {ambiguous} transfer(s) omitted.' if ambiguous else '')
    title = f'{case_disp} — {what} through the recovery system, {year}'
    subtitle = (
        f'{which}Monte Carlo ({run.values.shape[1]:,} model runs; mass in {unit}, '
        f'{len(nodes)} flows, {len(links)} transfers). '
        f'Inner band width shows the 95% lower bound (P2.5) and outer band shows '
        f'the 95% upper bound (P97.5); expected mass and [P2.5 – P97.5] appear beside each node.{note}'
    )
    return render(nodes, links, assign_columns(list(nodes), links), title,
                  subtitle, theme, intervals=intervals, roles=roles,
                  link_intervals=link_intervals)


def draw(folder: str | None = None, params: Params | None = None,
         tables: dict | None = None) -> None:
    params = params or current()
    folder = folder or params.run.data_folder

    # The inflow may be handed over in memory rather than read from a CSV --
    # that is how the upstream draws reach the model, with nothing written in
    # between (src/upstream.py).
    # The unit the values are in, not the one the source file declared.
    # See unit_drawn: reading it from the inputs column was out by 1e6.
    unit = unit_drawn(params)

    shows, of_many = chosen_entry(folder, tables, params.run.scenario)
    edges, flows = replay(folder, tables, params.run.scenario)
    case = os.path.basename(folder.rstrip('/'))

    elements = [None]
    if params.figures.element_figures:
        # THE RESOURCES THIS STUDY IS ABOUT, not every one in the data. 02 drew
        # a Sankey for all nine traction resources while 03 redrew only the six
        # named in `figures.resources`, so three of 02's point-solve pictures
        # stayed on disk beside six Monte Carlo ones, indistinguishable except
        # by their subtitles. Narrowing here keeps the two stages in step.
        wanted = tuple(params.figures.resources or ())
        # EVERY RESOURCE, AT WHATEVER DEPTH IT SITS. The old code picked one
        # layer for the case and fell back to Layer 4 when flows disagreed.
        # That fallback was read as protecting the "no output flow is written
        # at mixed layers" check, but that check forbids ONE FLOW mixing
        # layers, not a case whose different flows sit at different depths --
        # which is what the traction motor is. The fallback silently dropped
        # copper, aluminium, steel and lamination from every figure.
        found = sorted({e for f in flows.values()
                        for e in resource_of(f).unique() if e})
        elements += [e for e in found if e in wanted] or found

    print(f'{folder}: {len(flows)} flows, {len(edges)} transfers, '
          f'showing {shows}' + (f' of {of_many} combinations' if of_many > 1 else ''))
    # The FOLDER, not its name: the choice a case offers (run.variants) is read from the
    # case's own tables, and a bare name cannot be opened. `folder_for` takes the name from it.
    from src.rest import flow_roles
    roles = flow_roles(folder)
    root = folder_for(params.figures.out_dir, folder, params.run.scenario)
    # Keep deterministic Sankeys in `deterministic/` so Stage 04 Monte Carlo
    # uncertainty-halo Sankeys (`total.png` + `detail/<metal>.png`) never overwrite them!
    det_dir = os.path.join(root, 'deterministic')
    written = []
    for element in elements:
        figure = figure_for(case, edges, flows, element, unit,
                            params.figures.theme, shows=shows, of_many=of_many,
                            roles=roles)
        if figure is None:
            continue
        stem = element or 'total'
        for path in write(figure, det_dir, stem,
                          params.figures.enabled(), params.figures.dpi,
                          essential=True):
            print(f'  wrote {path}')
            written.append(path)
        import matplotlib.pyplot as plt
        plt.close(figure)

    from src.figure_style import report_sweep
    report_sweep(root, 'flow diagrams', written)

