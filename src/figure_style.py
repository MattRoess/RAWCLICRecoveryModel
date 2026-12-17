"""
src/figure_style.py
===================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

The rendering settings both plot scripts share: matplotlib configuration, the
two colour schemes, and the writer that turns one figure into every requested
format.

Kept in one place so that a structure diagram and a Sankey of the same case
cannot end up in different palettes or at different resolutions.

THE POINT-PER-UNIT CONVENTION
-----------------------------
Both scripts lay out in typographic points and build their axes so that one
data unit is exactly one point (`canvas()` below). That is what lets font sizes
and line widths be written as plain numbers that mean what they say, and what
makes the same drawing correct at any output resolution -- which is the whole
reason one figure can emit SVG, PNG and PDF.
"""
from __future__ import annotations

import os

import matplotlib

matplotlib.use('Agg')

# Keep text as text in both vector formats. Matplotlib's default converts every
# glyph to an outline, which makes the SVG an order of magnitude larger and the
# PDF unsearchable. Neither script measures a string -- every position is
# computed -- so a font substitution elsewhere changes glyphs, not layout.
matplotlib.rcParams['svg.fonttype'] = 'none'
matplotlib.rcParams['pdf.fonttype'] = 42

from pathlib import Path
from matplotlib import font_manager

# Register bundled Luciole readability fonts (CC BY 4.0) so every figure uses
# Luciole without relying on system font installation.
_FONT_DIR = Path(__file__).resolve().parent.parent / 'fonts' / 'Luciole'
if _FONT_DIR.is_dir():
    for _ttf in sorted(_FONT_DIR.glob('*.ttf')):
        try:
            font_manager.fontManager.addfont(str(_ttf))
        except Exception:
            pass
    matplotlib.rcParams['font.family'] = 'Luciole'
    matplotlib.rcParams['font.sans-serif'] = ['Luciole']
    matplotlib.rcParams['mathtext.fontset'] = 'custom'
    matplotlib.rcParams['mathtext.rm'] = 'Luciole'
    matplotlib.rcParams['mathtext.bf'] = 'Luciole:bold'
    matplotlib.rcParams['mathtext.it'] = 'Luciole'

import matplotlib.pyplot as plt  # noqa: E402  (after the backend & font are fixed)

# Verified colour-blind-safe qualitative palette (USWDS Grade 60 primary tones
# + Okabe-Ito accents; every pair passes FigureTests CAM02-UCS normal >= 21
# and protan/deutan/tritan CVD >= 10.5).
PALETTE = ['#005ea2', '#e69f00', '#146947', '#a72f10', '#56b4e9', '#cc79a7']

# USWDS Grade 60 opaque box header bands (all >= 4.5:1 contrast with white text)
# and matching light tinted box bodies (< 1.5:1 from white; dark ink text).
USWDS_BANDS = {
    'inflow': '#005ea2',
    'intermediate': '#005ea2',
    'recovered': '#146947',
    'loss': '#a72f10',
    'handoff': '#5c5c5c',
}
USWDS_TINTS = {
    'inflow': '#f0f5fa',
    'intermediate': '#f0f5fa',
    'recovered': '#eef6f1',
    'loss': '#fbf1ee',
    'handoff': '#f4f4f5',
}

MONO = ['Luciole', 'sans-serif']

# A rasterised figure cannot follow prefers-color-scheme the way the old
# hand-written SVG did, so the scheme is chosen when the figure is drawn.
# All light-theme text colours exceed WCAG AA (>= 7.0 : 1) on white and tints.
THEMES = {
    'light': dict(bg='#ffffff', title='#111111', sub='#333333', node='#111111',
                  edge='#222222', meta='#333333', tc='#222222',
                  box='#f5f5f5', box_line='#757575', arrow='#222222', rule='#e0e0e0'),
    'dark': dict(bg='#111111', title='#f5f5f5', sub='#d4d4d4', node='#f5f5f5',
                 edge='#e5e5e5', meta='#d4d4d4', tc='#e5e5e5',
                 box='#1c1c1c', box_line='#666666', arrow='#d4d4d4', rule='#2e2e2e'),
}


def plain_label(raw_name: str, scope: str = '', local_db=None) -> str:
    """
    Plain-English display label from `data/database/translations.csv` (plus
    optional `local_db`, defaulting to `data/raw/database_local` when present),
    guaranteed free of underscores or raw code casing.
    """
    from src.recovery_db import translate
    if local_db is None:
        candidate = Path(__file__).resolve().parent.parent / 'data' / 'raw' / 'database_local'
        if candidate.is_dir():
            local_db = candidate
    text = translate(str(raw_name or ''), scope=scope, local_db=local_db)
    return text.replace('_', ' ').strip() or str(raw_name or '')


def canvas(width: float, height: float, theme: str):
    """
    A figure whose data coordinates are points, with y increasing downward.

    Returns (figure, axes, colours). The inverted y axis means the layout maths
    in both scripts reads top-down, the way the diagrams are described.
    """
    colours = THEMES[theme]
    figure = plt.figure(figsize=(width / 72, height / 72))
    axes = figure.add_axes([0, 0, 1, 1])
    axes.set_xlim(0, width)
    axes.set_ylim(height, 0)
    axes.axis('off')
    figure.patch.set_facecolor(colours['bg'])
    return figure, axes, colours


def label(axes, x, y, text, size, colour, weight='normal', ha='left', family=None):
    """
    One line of text. `parse_math=False` because flow and resource names are
    arbitrary strings -- a stray '$' would otherwise be read as mathtext and
    swallow everything up to the next one.
    """
    axes.text(x, y, text, fontsize=size, color=colour, fontweight=weight,
              ha=ha, va='center', parse_math=False,
              **({'fontfamily': family} if family else {}))


def folder_for(out_dir: str, case: str, scenario: str = '') -> str:
    """
    Where one case's figures go: `<out_dir>/<case>/`, or
    `<out_dir>/<case>/<scenario>/` when the run names one.

    A FOLDER PER CASE, NOT A PREFIX. Two cases used to write `mc_pdf_Cu.png`
    into the same directory and the second run replaced the first's silently,
    leaving a figures/ directory holding half of one study and half of another
    with nothing but timestamps to tell them apart. A folder cannot collide, and
    it means the figure names say what the figure IS -- `total.png`,
    `structure.png`, `Cu.png` -- rather than repeating the case in every one.

    AND A FOLDER PER SCENARIO, 2026-09-17, for exactly the same reason. The
    battery is the first case with more than one -- S1, S2, S3 -- and a run is
    one scenario, so three of them wrote the same names to the same place. The
    result would have been the third scenario's figures under the first
    scenario's name, which is the failure above word for word.

    EVERY figure goes under the scenario, including ones that do not depend on
    it such as `structure.png`. One rule and no exceptions beats a rule nobody
    can remember the exceptions to; the cost is an identical drawing written
    three times.

    AND A FOLDER PER CHOICE, 2026-10-08, for the same reason a third time. A
    case that offers versions of its coefficients (`run.variants`, see
    src/case_tables.py) answers differently for each, so `own`, `BAU` and `REC`
    written to one place would be the last run's figures under every name. The
    choice comes after the scenario: `<out_dir>/<case>/<scenario>/<choice>/`.
    A case that offers none has no such folder, so every existing path stays
    exactly where it was.
    """
    path = os.path.join(out_dir, os.path.basename(os.path.normpath(case)))
    path = os.path.join(path, scenario) if scenario else path
    from src import case_tables
    choice = case_tables.label(case) if case else ''
    return os.path.join(path, choice) if choice else path


# ⚠️ THE FEW WORTH OPENING FIRST. A traction motor run wrote 512 figures --
# 16 folders of 32 -- and finding the answer in them meant knowing which
# filename to look for. Said on 2026-09-28: *"I want to be able to see what is
# essential and not diluted by hundreds of other figures."*
#
# These six stay in the case's own folder. EVERYTHING ELSE GOES TO `detail/`
# beside them. Nothing stops being drawn: what changes is that the folder you
# open answers the question, and the rest is one directory further in for when
# a number needs chasing.
#
#     structure                the network: what flows where
#     structure_coefficients   the number on every one of its arrows
#     over_time      what comes back per year, with its 95% band
#     recovery_rate  the share of what was collected
#     account        the whole account -- in, out, recovered, lost, never collected
#     losses         why it does not come back, and how much of each reason
#     fleet          the total mass in the fleet, and when recovery counts
#     total          the Sankey: where the mass actually went
#     pdf_all        every resource's distribution on one page
#
# ⚠️ `structure` WAS IN `detail/` AND THAT WAS WRONG. It is the schema -- the
# picture of what the case IS -- so it is the first thing to look at and not
# something to go one directory deeper for. Said on 2026-09-29: *"why the hell
# do you not show the schema in the top level figures."*
#
# A stem not named here is detail, so a new figure lands in `detail/` unless
# somebody decides it belongs in the six.
ESSENTIAL = ('structure', 'structure_coefficients', 'over_time',
             'recovery_rate', 'material_fate', 'metal_wheel',
             'metal_wheel_elements', 'metal_wheel_sankey',
             'metal_wheel_sankey_elements', 'metal_wheel_sankey_alloying',
             'element_quality_sankey', 'total', 'pdf_all')

# The same, one file per resource: `account_Nd`, `losses_copper`. A grid of six
# was unreadable, so each resource gets its own figure and they all belong at
# the top -- they ARE the answer for the resource they name.
ESSENTIAL_PER_RESOURCE = ('account_', 'losses_', 'fleet_')


def write(figure, out_dir: str, stem: str, formats, dpi: int,
          essential: bool | None = None) -> list[str]:
    """
    Write one figure to every requested format. Returns the paths written.

    The essential ones land in `out_dir`; everything else in `out_dir/detail`.

    `essential=True` overrides the rule, for a figure written outside a case
    folder -- a comparison across cases has no detail to be separated from, so
    burying half of it would be sorting a folder into itself.
    """
    if essential is None:
        essential = (stem in ESSENTIAL
                     or stem.startswith(ESSENTIAL_PER_RESOURCE))
    if not essential:
        out_dir = os.path.join(out_dir, 'detail')
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for fmt in formats:
        path = os.path.join(out_dir, f'{stem}.{fmt}')
        figure.savefig(path, format=fmt, dpi=dpi,
                       bbox_inches='tight', pad_inches=0.14,
                       facecolor=figure.get_facecolor(), edgecolor='none')
        written.append(path)
    return written


# The manifest each stage leaves behind, so the next run can tell its own
# leftovers from another stage's current work. Text, one line per file, so it
# diffs and can be read without a tool.
MANIFEST = '_written.txt'


def _manifest_path(root: str) -> str:
    return os.path.join(root, MANIFEST)


def _read_manifest(root: str) -> dict[str, str]:
    try:
        with open(_manifest_path(root)) as handle:
            pairs = [line.rstrip('\n').split('\t', 1) for line in handle
                     if '\t' in line]
    except FileNotFoundError:
        return {}
    return {name: stage for stage, name in pairs}


def sweep(root: str, stage: str, written) -> tuple[list[str], list[str]]:
    """
    Delete this stage's OWN leftovers from a case's figure folder.

    ⚠️ A RENAMED FIGURE DOES NOT DISAPPEAR, IT BECOMES A LIE. `trapped.png` was
    split into one file per resource, `fleet_<resource>.png`, and the shaded
    band in it -- `the gap: what the fleet absorbs` -- was removed on
    2026-09-28 because only what is recycled can be used again. Nothing deleted
    the old file. Eleven days later `figures/battery/S1/trapped.png` was still
    sitting in the folder, a six-resource poster with the band still on it,
    dated like everything around it and indistinguishable from current work. It
    was opened and read as this model's answer. It was not: no code in the
    project draws it any more.

    Figures are DERIVED -- `.gitignore` says so and refuses to track them -- so
    a figure nothing produces is not a record of anything, and leaving it is
    worse than having no figure at all.

    ONLY WHAT THIS STAGE WROTE BEFORE. 02 draws the structure and the
    point-solve Sankeys into the same folder 03 then writes its own figures to,
    and 03 deleting what it did not write would delete 02's work on every run.
    Each stage records its own files and clears only those.

    Files nobody has ever recorded -- everything written before this manifest
    existed -- are REPORTED, NOT DELETED. Which stage made them is not knowable
    from the folder, and guessing wrong throws away a figure somebody wanted.
    One full pass records them and they stop being unclaimed.

    Returns (deleted, unclaimed), both as paths relative to `root`.
    """
    if not os.path.isdir(root):
        return [], []
    kept = _read_manifest(root)
    mine = {os.path.relpath(path, root) for path in written}

    here = []
    for folder, _sub, files in os.walk(root):
        for name in files:
            if name == MANIFEST:
                continue
            here.append(os.path.relpath(os.path.join(folder, name), root))

    deleted = sorted(name for name in here
                     if kept.get(name) == stage and name not in mine)
    for name in deleted:
        os.remove(os.path.join(root, name))

    unclaimed = sorted(name for name in here
                       if name not in kept and name not in mine)

    kept = {name: who for name, who in kept.items() if name not in deleted}
    kept.update({name: stage for name in mine})
    with open(_manifest_path(root), 'w') as handle:
        handle.write(f'# which stage wrote each figure here. '
                     f'{os.path.basename(root)}\n')
        for name in sorted(kept):
            handle.write(f'{kept[name]}\t{name}\n')
    return deleted, unclaimed


def report_sweep(root: str, stage: str, written) -> None:
    """`sweep`, and say out loud what it did. Silent when there was nothing."""
    deleted, unclaimed = sweep(root, stage, written)
    for name in deleted:
        print(f'  removed {os.path.join(root, name)} -- {stage} no longer '
              f'draws it')
    if unclaimed:
        print(f'  ⚠️ {len(unclaimed)} file(s) in {root} were written before '
              f'this manifest existed and no stage claims them. They may be '
              f'from a figure that no longer exists -- check them, then delete '
              f'or re-run:')
        for name in unclaimed:
            print(f'       {name}')


def chart(width: float, height: float, theme: str, rows: int = 1, columns: int = 1,
          height_ratios=None):
    """
    Ordinary axes for a statistical chart, themed to match the diagrams.

    `canvas` above is for the flow diagrams: its coordinates are points and its
    y axis runs downward, which suits a hand-laid-out drawing and suits nothing
    else. A histogram wants real data coordinates and a y axis the right way up.

    Returns (figure, axes, colours). `axes` is a single Axes when one panel is
    asked for, and an array of them otherwise.

    `height_ratios` gives the rows unequal heights, for a figure whose second
    row is a strip under a full panel rather than a second full panel. Left
    alone, every row is the same height, as before.
    """
    colours = THEMES[theme]
    figure, axes = plt.subplots(
        rows, columns, figsize=(width / 72, height / 72),
        gridspec_kw=None if height_ratios is None
        else {'height_ratios': list(height_ratios)})
    figure.patch.set_facecolor(colours['bg'])

    for panel in (axes.ravel() if hasattr(axes, 'ravel') else [axes]):
        panel.set_facecolor(colours['bg'])
        for side in ('top', 'right'):
            panel.spines[side].set_visible(False)
        for side in ('left', 'bottom'):
            panel.spines[side].set_color(colours['box_line'])
        panel.tick_params(colors=colours['meta'], labelsize=9)
        panel.grid(True, axis='y', color=colours['rule'], linewidth=0.7, alpha=0.9)
        panel.set_axisbelow(True)

    return figure, axes, colours
