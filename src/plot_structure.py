"""
Draw the STRUCTURE of a data folder: what connects to what, and what each
process does. Nothing is scaled by mass -- this is the diagram for
understanding the setup, not for reading quantities off.

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

    ./.venv/bin/python tools/plot_structure.py                    # the case in params_schema.py
    ./.venv/bin/python tools/plot_structure.py data/reference/basic_test
    ./.venv/bin/python tools/plot_structure.py --list

Everything about the output -- which formats, which resolution, which palette --
is a parameter in `src/params_schema.py`, not a flag. Change it there.

The argument, when given, may be a data folder, a folder containing
input_data/, or a TCs.csv anywhere on disk. Pass `--pick` to choose from a
list of the cases found.

Writes <out_dir>/<case>_structure.<fmt> in every format switched on by
`figures.png`, `figures.svg` and `figures.pdf`. Every box is a flow, every arrow is a process, and the transfer
coefficients behind each arrow are listed underneath so the whole configuration
is visible at once.

For mass-weighted Sankey diagrams instead, see plot_flows.py.
"""
import os

import pandas as pd
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Rectangle
from matplotlib.path import Path

from src.figure_style import (
    MONO,
    PALETTE,
    USWDS_BANDS,
    USWDS_TINTS,
    canvas,
    folder_for,
    label,
    plain_label,
    write,
)
from src.params_schema import Params, current

SEARCH_ROOTS = ('data', '.')


# --------------------------------------------------------------------------
# Input selection
# --------------------------------------------------------------------------

def find_cases(roots=SEARCH_ROOTS) -> list[str]:
    """
    Every folder under the roots that holds an input_data/TCs.csv.

    The roots overlap ('.' contains 'data'), so paths are normalised
    before de-duplicating or the same case is listed twice under two spellings.
    """
    found = set()
    for root in roots:
        if not os.path.isdir(root):
            continue
        for path, _, files in os.walk(root):
            if os.path.basename(path) != 'input_data':
                continue
            if 'TCs.csv' in files or 'case.xlsx' in files:
                found.add(os.path.normpath(os.path.dirname(path)))
    return sorted(found)


def resolve(target: str) -> tuple[str, str]:
    """
    Turn whatever was pointed at into (tcs_path, case_name).

    Accepts a TCs.csv, a folder containing input_data/TCs.csv, or an
    input_data folder itself.
    """
    target = target.rstrip('/')
    if os.path.isfile(target):
        case = os.path.basename(os.path.dirname(os.path.dirname(target)))
        return target, case or os.path.splitext(os.path.basename(target))[0]

    from src import case_tables

    # A case keeps its coefficients either in case.xlsx or in TCs.csv.
    found = case_tables.where(target, 'TCs')
    if found is not None:
        return found[1], os.path.basename(target)

    direct = os.path.join(target, 'TCs.csv')
    if os.path.isfile(direct):
        return direct, os.path.basename(os.path.dirname(target))

    raise SystemExit(
        f"No transfer coefficients for '{target}'.\n"
        f"Looked for a TCs sheet in {case_tables.workbook_path(target)}, "
        f"{case_tables.csv_path(target, 'TCs')} and {direct}.\n"
        f"Available: {', '.join(find_cases()) or 'none found'}"
    )


def choose() -> str:
    """List the discoverable cases and let the user pick one."""
    cases = find_cases()
    if not cases:
        raise SystemExit('No data folder with transfer coefficients found here.')
    if len(cases) == 1:
        print(f'Only one case found: {cases[0]}')
        return cases[0]

    print('\nData folders with a TC table:\n')
    for i, case in enumerate(cases, 1):
        print(f'  {i}. {case}')
    try:
        reply = input('\nSelect [1]: ').strip() or '1'
    except EOFError:
        raise SystemExit('\nNo selection given. Pass the folder as an argument instead.')
    if not reply.isdigit() or not 1 <= int(reply) <= len(cases):
        raise SystemExit(f'Not one of 1..{len(cases)}.')
    return cases[int(reply) - 1]


# --------------------------------------------------------------------------
# Layout
# --------------------------------------------------------------------------

def assign_columns(edges: list[tuple[str, str]], nodes: list[str]) -> dict[str, int]:
    """Place each flow one column to the right of its furthest upstream source."""
    column = {node: 0 for node in nodes}
    for _ in range(len(nodes)):
        changed = False
        for source, target in edges:
            if column[target] < column[source] + 1:
                column[target] = column[source] + 1
                changed = True
        if not changed:
            break
    return column


def tc_blocks(tcs: pd.DataFrame, edges, has_range, process_col, technology_col):
    """The per-process TC listing that goes below the diagram."""
    blocks = []
    for source, target in edges:
        rows = tcs[(tcs['Input_FlowID'] == source) & (tcs['Output_FlowID'] == target)]
        head = f'{plain_label(source, "flow")}  →  {plain_label(target, "flow")}'
        layers = f"{rows['Input_layer'].iloc[0]} → {rows['TC_target_layer'].iloc[0]}"
        tag = ''
        if process_col and rows[process_col].iloc[0]:
            tag = plain_label(rows[process_col].iloc[0], 'process')
            if technology_col and rows[technology_col].iloc[0]:
                tag += f" / {plain_label(rows[technology_col].iloc[0], 'technology')}"
        lines = []
        from src.recovery_db import is_truthy_flag
        for _, row in rows.iterrows():
            in_k = plain_label(row['Input_layer_key'], row['Input_layer']) if row['Input_layer_key'] else 'Any'
            tg_k = plain_label(row['TC_target_key'], row['TC_target_layer'])
            text = f"{in_k} → {tg_k}:  {row['value']:g}"
            if has_range:
                if is_truthy_flag(row.get('is_residual', '')):
                    text += "  [auto (1 − others)]"
                else:
                    text += f"  [{row['value_min']:g}–{row['value_max']:g}]"
            lines.append(text)
        blocks.append((head, f'{layers}{"  ·  " + tag if tag else ""}', lines))
    return blocks


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------

ROLE_LABEL = {
    'recovered': 'Recovered here',
    'loss': 'Lost',
    'handoff': 'Handed on (separate model)',
}
ROLE_COLOUR = {
    'recovered': USWDS_BANDS['recovered'],
    'loss': USWDS_BANDS['loss'],
    'handoff': USWDS_BANDS['handoff'],
}

# Luciole capital-letter height ratio (horiBearingY('H') / units_per_EM = 0.763).
_LUCIOLE_CAP = 0.763


def render(tcs: pd.DataFrame, case: str, theme: str = 'light',
           roles: dict[str, str] | None = None):
    """
    Build the flow-structure diagram using USWDS Grade 60 header bands over
    light tinted bodies, Luciole regular typography, and exact cap-height
    alignment (FigureTests v0.11.0 compliant).
    """
    has_range = {'value_min', 'value_max'}.issubset(tcs.columns)
    process_col = 'process' if 'process' in tcs.columns else None
    technology_col = 'technology' if 'technology' in tcs.columns else None

    nodes = sorted(set(tcs['Input_FlowID']) | set(tcs['Output_FlowID']))
    edges = list(dict.fromkeys(zip(tcs['Input_FlowID'], tcs['Output_FlowID'])))
    column = assign_columns(edges, nodes)

    columns: dict[int, list[str]] = {}
    for node in nodes:
        columns.setdefault(column[node], []).append(node)

    roles = roles or {}
    shown_roles = {flow: role for flow, role in roles.items() if role in ROLE_LABEL}

    # Exact cap-height box geometry so band title is vertically centered and
    # body text has identical left, top (below band), and bottom padding.
    band_h = 24.0
    title_fs = 10.5
    body_fs = 9.5
    body_pad = 10.0
    body_h = 2.0 * body_pad + _LUCIOLE_CAP * body_fs
    box_w = 228.0
    box_h = band_h + body_h
    gap_y = 34.0
    col_gap, left, top = 140.0, 28.0, 96.0
    tallest = max(len(group) for group in columns.values())
    diagram_h = top + tallest * (box_h + gap_y)

    width = max(left * 2 + max(columns) * (box_w + col_gap) + box_w, 980.0)
    height = diagram_h + 24.0

    figure, axes, colours = canvas(width, height, theme)

    parents: dict[str, list[str]] = {}
    for source, target in edges:
        parents.setdefault(target, []).append(source)

    position = {}
    placed_col: dict[str, int] = {}
    for index, group in sorted(columns.items()):
        group.sort(key=lambda node: (
            min((placed_col[p] for p in parents.get(node, []) if p in placed_col),
                default=0), node))
        offset = (tallest - len(group)) * (box_h + gap_y) / 2
        for i, node in enumerate(group):
            placed_col[node] = i
            position[node] = (left + index * (box_w + col_gap), top + offset + i * (box_h + gap_y))

    case_label = plain_label(case)
    label(axes, left, 24, f'{case_label} — how the flows connect', 15, colours['title'], 'normal')
    label(axes, left, 52,
          f'Page 1 of 2. Structure only, nothing scaled by mass. '
          f'{len(nodes)} flows, {len(edges)} processes, {len(tcs)} transfer coefficients.',
          10.5, colours['sub'], 'normal')

    placed_labels: list[tuple[float, float]] = []
    for source, target in edges:
        x0, y0 = position[source][0] + box_w, position[source][1] + box_h / 2
        x1, y1 = position[target][0], position[target][1] + box_h / 2
        mid = (x0 + x1) / 2
        curve = Path([(x0, y0), (mid, y0), (mid, y1), (x1 - 3, y1)],
                     [Path.MOVETO, Path.CURVE4, Path.CURVE4, Path.CURVE4])
        axes.add_patch(FancyArrowPatch(path=curve, arrowstyle='-|>', mutation_scale=11,
                                       linewidth=1.5, color=colours['arrow'],
                                       shrinkA=0, shrinkB=0, joinstyle='round'))

        rows = tcs[(tcs['Input_FlowID'] == source) & (tcs['Output_FlowID'] == target)]
        raw_proc = rows[process_col].iloc[0] if process_col and rows[process_col].iloc[0] else ''
        text = (plain_label(raw_proc, 'process') if raw_proc
                else f"{rows['Input_layer'].iloc[0]} → {rows['TC_target_layer'].iloc[0]}")

        label_y = (y0 + y1) / 2 - 10
        while any(abs(mid - px) < 96 and abs(label_y - py) < 18 for px, py in placed_labels):
            label_y += 19
        placed_labels.append((mid, label_y))
        axes.text(mid, label_y, text, fontsize=9.5, color=colours['edge'],
                  fontweight='normal', ha='center', va='center', parse_math=False,
                  bbox=dict(facecolor=colours['bg'], edgecolor='none', pad=1.8))

    sources_set = {s for s, _ in edges}
    for node in nodes:
        x, y = position[node]
        if node in shown_roles:
            role = shown_roles[node]
        elif node not in sources_set:
            low = str(node).lower()
            role = 'loss' if any(tok in low for tok in ('loss', 'slag', 'waste', 'dross', 'tailing')) else 'recovered'
        else:
            role = 'intermediate'
        band_colour = USWDS_BANDS.get(role, USWDS_BANDS['intermediate'])
        tint_colour = (USWDS_TINTS.get(role, USWDS_TINTS['intermediate'])
                       if theme == 'light' else colours['box'])

        # Full tinted box body + opaque USWDS Grade 60 header band at top.
        axes.add_patch(Rectangle((x, y), box_w, box_h,
                                 facecolor=tint_colour, edgecolor=band_colour,
                                 linewidth=1.2))
        axes.add_patch(Rectangle((x, y), box_w, band_h,
                                 facecolor=band_colour, edgecolor=band_colour,
                                 linewidth=1.2))

        expressed = tcs.loc[tcs['Output_FlowID'] == node, 'TC_target_layer']
        depth = str(expressed.iloc[0]) if len(expressed) else 'inflow'
        node_title = plain_label(node, 'flow')
        band_base_y = y + (band_h + _LUCIOLE_CAP * title_fs) / 2.0
        axes.text(x + body_pad, band_base_y, node_title, fontsize=title_fs,
                  color='#ffffff', fontweight='normal', ha='left', va='baseline',
                  parse_math=False)

        body_line = (f'{ROLE_LABEL[role]} · {depth}' if node in shown_roles
                     else f'Layer: {depth}')
        body_base_y = y + band_h + body_pad + _LUCIOLE_CAP * body_fs
        axes.text(x + body_pad, body_base_y, body_line, fontsize=body_fs,
                  color=colours['node'], fontweight='normal', ha='left', va='baseline',
                  parse_math=False)

    return figure


TABLE_COLUMNS = 2


def render_coefficients(tcs: pd.DataFrame, case: str, theme: str = 'light'):
    """
    Every transfer coefficient behind every arrow, as a page of its own.
    """
    import textwrap

    has_range = {'value_min', 'value_max'}.issubset(tcs.columns)
    process_col = 'process' if 'process' in tcs.columns else None
    technology_col = 'technology' if 'technology' in tcs.columns else None
    edges = list(dict.fromkeys(zip(tcs['Input_FlowID'], tcs['Output_FlowID'])))
    raw_blocks = tc_blocks(tcs, edges, has_range, process_col, technology_col)

    max_chars = 66
    blocks = []
    for head, meta, lines in raw_blocks:
        w_head = textwrap.wrap(head, max_chars) or [head]
        w_meta = textwrap.wrap(meta, max_chars) or [meta]
        w_lines = []
        for ln in lines:
            w_lines.extend(textwrap.wrap(f'  {ln}', max_chars, subsequent_indent='    ') or [f'  {ln}'])
        blocks.append((w_head, w_meta, w_lines))

    left, top = 28, 96
    per_col = max(1, -(-len(blocks) // TABLE_COLUMNS))
    line_step = 15.0
    tallest = max((sum((len(b[0]) + len(b[1]) + len(b[2]) + 1) * line_step + 14
                       for b in blocks[i * per_col:(i + 1) * per_col])
                   for i in range(TABLE_COLUMNS)), default=0)
    width = 1280
    height = max(360, top + tallest + 36)
    figure, axes, colours = canvas(width, height, theme)

    case_label = plain_label(case)
    label(axes, left, 24,
          f'{case_label} — transfer coefficients behind each process', 15,
          colours['title'], 'normal')
    label(axes, left, 52,
          f'Page 2 of 2. Same case and {len(edges)} processes; '
          f'{len(tcs)} transfer coefficients listed by flow.',
          10.5, colours['sub'], 'normal')

    span = (width - 2 * left) / TABLE_COLUMNS
    for c in range(TABLE_COLUMNS):
        x, y = left + c * span, top
        for w_head, w_meta, w_lines in blocks[c * per_col:(c + 1) * per_col]:
            all_lines = w_head + w_meta + w_lines
            block_text = '\n'.join(all_lines)
            axes.text(x, y, block_text, fontsize=9.5, color=colours['tc'],
                      fontweight='normal', ha='left', va='top', linespacing=1.42,
                      parse_math=False, fontfamily=MONO)
            y += (len(all_lines) + 1) * line_step + 14
    return figure


# --------------------------------------------------------------------------

def draw(target: str | None = None, params: Params | None = None) -> None:
    params = params or current()
    folder = target or params.run.data_folder
    # Say which case, first thing. Every other tool does, and this one not
    # doing it made a redrawn diagram of the OLD case look like a broken
    # drawing of the new one: pressing Run passes no argument, so the case
    # comes from run.data_folder rather than from whatever was worked on last.
    print(f'Case      : {folder}'
          + ('' if target else '   (from params.xlsx / src/params_schema.py)'))
    tcs_path, case = resolve(folder)
    from src import case_tables
    tcs = (case_tables.active(folder, 'TCs') if case_tables.exists(folder, 'TCs')
           else pd.read_csv(tcs_path, keep_default_na=False, na_values=[]))
    # A row derived as its group's residual has blank bounds, and a blank read as
    # a string breaks the ':g' formatting in tc_blocks. Read blank as "no range",
    # which is what a derived row has, before anything formats it.
    if {'value_min', 'value_max'}.issubset(tcs.columns):
        from src.sampling import numeric_bounds
        tcs = numeric_bounds(tcs)
    from src.rest import flow_roles
    # The FOLDER, not its name -- see plot_flows.draw.
    root = folder_for(params.figures.out_dir, folder, params.run.scenario)
    import matplotlib.pyplot as plt

    written = []
    for stem, figure in (
            ('structure', render(tcs, case, theme=params.figures.theme,
                                 roles=flow_roles(folder))),
            ('structure_coefficients',
             render_coefficients(tcs, case, theme=params.figures.theme))):
        written += write(figure, root, stem,
                         params.figures.enabled(), params.figures.dpi)
        plt.close(figure)
    for path in written:
        print(f'wrote {path}')

    # Claims `structure.png` in the folder's manifest, so the sweep the other
    # two stages run knows it is current work and not somebody's leftover.
    # See `figure_style.sweep`.
    from src.figure_style import report_sweep
    report_sweep(root, 'structure', written)

    import matplotlib.pyplot as plt
    plt.close(figure)

