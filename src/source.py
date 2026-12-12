"""
src/source.py
=============

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

What a case is, and where its numbers come from — declared by the case itself.

WHY THIS EXISTS
---------------
There is one recovery model per upstream stage: 04_01 gives components and
materials for a whole car, 04_02 gives electronics domains and their elements,
and 04_03 and 04_04 will each give something else again. They are different
studies with different networks, different coefficients and different layers.

Switching between them must not mean editing settings. A setting that has to be
changed to run the other case is a setting somebody forgets, and then a run
silently reads one stage's draws with another stage's coefficients.

So every case carries its own `source.csv`:

    data/<case>/input_data/
        source.csv      where the numbers come from, and how they map to layers
        processes.csv   the flow network
        TCs.csv         the coefficients

and running it is naming it:

    ./.venv/bin/python stages/02_run_model.py data/car_composition
    ./.venv/bin/python stages/02_run_model.py data/bev_electronics_wiring

Nothing in `src/params_schema.py` changes between those two.

WHAT source.csv SAYS
--------------------
Two columns, `key` and `value`. Everything is optional; anything absent falls
back to the matching `data.*` setting, so an older case with no source.csv
keeps working exactly as before.

    key               example                        what it is
    ----------------- ------------------------------ ------------------------
    upstream_dir      data/processed/element_draws   under upstream_root
    product           BEV;Diesel;Petrol              Layer 1; one or several
    inflow_flow_id    F_collected                    the flow the mass arrives in
    child_layer       element                        'element' or 'material'
    group_marker      __domain__                     how a group's own mass is named
    material_suffix   _mixed                         placeholder material, when needed
    groups            Wiring;Motors                  blank means all of them
    flow              {product}_collected            which upstream folder(s) to read
    draws             50000                          how many draws this case has
    scenario_alias    *=BAU                          what this case calls the
                                                     run's scenario; see below
    chemistries       Na_ion_layered;Na_ion_prussian_white
                                                     which sub-folders of
                                                     upstream_dir this case
                                                     reads and adds; see below

SEVERAL PRODUCTS IN ONE CASE
----------------------------
04_01 covers five drivetrains, and they are one study: the same shredder, the
same coefficient table, only the dismantling rows keyed per drivetrain. So the
case names all five, and `flow` says where each one's folder is:

    product   BEV;Diesel;HEV;PHEV;Petrol
    flow      {product}_collected

`{product}` is substituted per product, giving `BEV_collected`, `Diesel_collected`
and so on. Composition shares then close to 1 **within each product** -- a
component's share is a share of its own drivetrain, never of all five together.

With one product and no `{product}` in `flow`, this is the old single-folder
behaviour, which is what 04_02 uses.

SEVERAL CHEMISTRIES IN ONE CASE
-------------------------------
Added 2026-10-08. An upstream export may be written once per CHEMISTRY, as

    <upstream_dir>/<chemistry>/<scenario>/<flow>/<array>.npy

and a case says which of those folders it treats:

    chemistries   LFP                              one folder
    chemistries   Na_ion_layered;Na_ion_prussian_white   two, ADDED per draw

Several are added array by array, because they are one study -- the same
processes and the same coefficients -- and a recycler receives the mix. A file
one chemistry has and the other lacks counts as zero in the other.

THE CASE CLAIMS THE CHEMISTRIES, THE EXPORT DOES NOT ASSIGN THEM. A new
chemistry appearing in the export (an NMC grade, say) is therefore in no case
until somebody writes the case, and every run that reads the export refuses to
go on until that is done: its mass would otherwise be left out of every total
without a word. See `src/upstream.check_chemistries`.

A case with no `chemistries` reads `<upstream_dir>/<scenario>` as before.

CHILD LAYER — THE ONE THAT MATTERS
----------------------------------
Upstream files are `<child>__<parent>.npy`, but what the child *is* differs by
stage:

    04_02   the child is an ELEMENT      Cu within Wiring
            -> Layer 2 group, Layer 3 a placeholder material, Layer 4 element

    04_01   the child is a MATERIAL      calAHSS within elvBIW
            -> Layer 2 component, Layer 3 material, Layer 4 unused

Getting this wrong does not fail — it silently puts materials where elements
belong, and every coefficient keyed at the element layer then matches nothing.
Hence a named setting rather than a guess.
"""
from __future__ import annotations

import os


FILENAME = 'source.csv'

# In `flow`, replaced by each product in turn: '{product}_collected' reads
# BEV_collected, Diesel_collected, ... one folder per Layer 1 value.
PRODUCT_SLOT = '{product}'

# 'element' puts the child at Layer 4 with a placeholder material above it;
# 'material' puts it at Layer 3 and leaves Layer 4 empty.
CHILD_LAYERS = ('element', 'material')

# 'local' reads inputs.csv + composition.csv from `<case>/input_data/` (simple
# CSV/Excel tier); 'upstream' reads `.npy` draw exports under `upstream_root`
# (full Monte Carlo upstream tier). Blank auto-detects from `upstream_dir` and
# whether local CSVs exist.
INPUT_MODES = ('local', 'upstream')

# Keys whose value is one of a fixed set, rather than free text. The case
# workbook turns these into dropdowns.
VOCABULARY = {'child_layer': CHILD_LAYERS, 'input_mode': INPUT_MODES}

# Every key a case may set, and which `data.*` setting it falls back to.
FALLBACK = {
    'input_mode': None,                # blank: auto-detect ('local' vs 'upstream')
    'upstream_dir': 'inflow_draws_dir',
    'product': 'product',
    'inflow_flow_id': 'inflow_flow_id',
    'child_layer': None,               # defaults to 'element'
    'group_marker': 'group_marker',
    'material_suffix': 'material_suffix',
    'groups': 'groups',
    'flow': 'upstream_flow',
    'draws': 'draws',
    'improvement_start': None,
    'improvement_end': None,
    'improvement_after_end': None,
    'scenario_alias': None,
    'chemistries': None,
    'description': None,               # plain-English description for reports
    'resources': None,                 # optional focus resources for figures (';'-separated)
    'local_db': None,                  # optional path to private/local DB overlay
}

# What a key means when the case does not say and there is no setting behind it.
DEFAULTS = {
    'input_mode': '',
    'child_layer': 'element',
    'improvement_start': '',      # blank: this case does not improve over time
    'improvement_end': '',
    'improvement_after_end': 'hold',
    'scenario_alias': '',         # blank: this case's folders are named as the run is
    'chemistries': '',            # blank: <upstream_dir>/<scenario>, no chemistry level
    'description': '',
    'resources': '',
    'local_db': '',
}

AFTER_END = ('hold', 'continue')


class SourceError(ValueError):
    """Raised when a case's source.csv does not make sense."""


def path_for(case: str) -> str:
    """Where the source table is, for a message. Either format."""
    from src import case_tables
    found = case_tables.where(case, 'source')
    return found[1] if found else os.path.join(case, 'input_data', FILENAME)


def exists(case: str) -> bool:
    """Whether this case declares a `source` table."""
    from src import case_tables
    return case_tables.exists(case, 'source')


def _raw_entries(case: str) -> dict[str, str]:
    """Read raw `{key: value}` pairs from `source` without applying defaults."""
    if not exists(case):
        return {}
    from src import case_tables
    frame = case_tables.read(case, 'source')
    missing = {'key', 'value'} - set(frame.columns)
    if missing:
        raise SourceError(
            f"{path_for(case)} needs columns 'key' and 'value'; "
            f"missing {', '.join(sorted(missing))}.")
    unknown = sorted(set(frame['key']) - set(FALLBACK))
    if unknown:
        raise SourceError(
            f"{path_for(case)} sets {unknown}, which mean nothing here.\n"
            f"Known keys: {', '.join(sorted(FALLBACK))}.")
    return {str(k).strip(): str(v).strip()
            for k, v in zip(frame['key'], frame['value'])}


def is_upstream(case: str, params=None) -> bool:
    """
    Whether `case` reads upstream `.npy` draw exports (True) or local CSV
    tables `inputs.csv` + `composition.csv` from `<case>/input_data/` (False).

    Decouples `source` metadata (improvement window, draws, focus resources,
    description, local_db) from upstream `.npy` reading: a local CSV/Excel case
    can now carry a full `source` sheet without being forced onto upstream draws.
    """
    if not exists(case):
        return False
    described = _raw_entries(case)
    mode = described.get('input_mode', '').strip().lower()
    if mode == 'local':
        return False
    if mode == 'upstream':
        return True
    if mode:
        raise SourceError(
            f"{path_for(case)}: input_mode is {mode!r}, but must be one of "
            f"{', '.join(INPUT_MODES)} (or blank to auto-detect).")

    # Auto-detect when `input_mode` is blank:
    #   - Explicit non-blank `upstream_dir` in `source` -> upstream `.npy` case.
    #   - Local `inputs.csv` and `composition.csv` present without `upstream_dir` -> local CSV case.
    #   - Otherwise -> upstream only when `params.data.inflow_draws_dir` is set.
    if described.get('upstream_dir', '').strip():
        return True
    input_dir = os.path.join(case, 'input_data')
    has_local_csvs = (os.path.isfile(os.path.join(input_dir, 'inputs.csv'))
                      and os.path.isfile(os.path.join(input_dir, 'composition.csv')))
    if has_local_csvs:
        return False
    if params is not None and str(getattr(params.data, 'inflow_draws_dir', '') or '').strip():
        return True
    return False


def read(case: str, params=None) -> dict:
    """
    The case's source description, with anything unstated taken from settings.

    Returns a plain dict rather than a dataclass: it is a small bag of strings
    read from a two-column table, and giving it a type would suggest it is
    validated more than it is.
    """
    if params is None:
        from src.params_schema import Params
        params = Params()
    described = _raw_entries(case)

    # A key that is PRESENT settles the matter, blank or not. Blank is a real
    # answer -- `groups` blank means every group, `material_suffix` blank means
    # no placeholder is wanted -- and treating it as "unstated" would quietly
    # substitute another case's setting. Only a key that is absent falls back.
    out = {}
    for key, fallback in FALLBACK.items():
        if key in described:
            out[key] = described[key]
        elif fallback is not None:
            out[key] = getattr(params.data, fallback)
        else:
            out[key] = DEFAULTS[key]

    mode = str(out['input_mode']).strip().lower()
    if mode and mode not in INPUT_MODES:
        raise SourceError(
            f"{path_for(case)}: input_mode is {out['input_mode']!r}, but must "
            f"be one of {', '.join(INPUT_MODES)} (or blank to auto-detect).")
    out['input_mode'] = mode or ('upstream' if is_upstream(case, params) else 'local')
    out['resources'] = tuple(r.strip() for r in str(out['resources']).split(';') if r.strip())

    # WHAT THIS CASE CALLS THE RUN'S SCENARIO, as `S1=BAU;S2=BAU;S3=BAU`, or
    # `*=BAU` for every scenario at once. Semicolon-separated, like `groups`.
    #
    # WHY A CASE NEEDS THIS. A run is one scenario and the setting applies to
    # every case in it, but the upstream stages do not share a vocabulary:
    # 04_02 writes `element_draws/BAU` and 04_04 writes
    # `battery_recovery_draws/S1|S2|S3`. Combining electronics with a battery
    # was therefore impossible in either direction -- name BAU and the battery
    # has no such folder, name S1 and the electronics have none.
    #
    # IT IS MEANT TO BE DELETED. A case whose upstream exports the run's own
    # scenario names does not need a line here, and the day 04_02 exports
    # S1/S2/S3 this line comes out of the electronics cases. It maps a NAME to
    # a FOLDER and nothing else -- it cannot make one scenario's numbers stand
    # in for another's without saying so in the case's own file.
    alias = out['scenario_alias']
    if isinstance(alias, str):
        pairs = {}
        for entry in alias.split(';'):
            entry = entry.strip()
            if not entry:
                continue
            if '=' not in entry:
                raise SourceError(
                    f"{path_for(case)}: scenario_alias is {alias!r}. Each entry "
                    f"reads <run scenario>=<folder>, for example 'S1=BAU', and "
                    f"'*=BAU' stands for every scenario.")
            name, folder = entry.split('=', 1)
            pairs[name.strip()] = folder.strip()
        out['scenario_alias'] = pairs

    # Which chemistry folders this case reads, as a tuple. Semicolon-separated
    # like `groups`; blank is none, and then there is no chemistry level at all.
    out['chemistries'] = tuple(c.strip() for c in str(out['chemistries']).split(';')
                               if c.strip())
    if len(set(out['chemistries'])) != len(out['chemistries']):
        raise SourceError(
            f"{path_for(case)}: chemistries names the same folder twice "
            f"({'; '.join(out['chemistries'])}), which would add it twice.")

    # `groups` is a list either way: 'Wiring;Motors' from a file, a tuple from
    # settings. Semicolon-separated because a comma would need quoting in CSV.
    if isinstance(out['groups'], str):
        out['groups'] = tuple(g.strip() for g in out['groups'].split(';') if g.strip())
    else:
        out['groups'] = tuple(out['groups'])

    # How wide this case's arrays are is a fact about the case, not about the
    # machine: 04_01 exported 50,000 and 04_02 exported 200,000, and running the
    # coefficients at a width the inflow does not have is a mismatch nothing
    # downstream reports. A shared setting could only ever be right for one.
    try:
        out['draws'] = int(out['draws'])
    except (TypeError, ValueError):
        raise SourceError(
            f"{path_for(case)}: draws is {out['draws']!r}, which is not a whole number.")
    if out['draws'] <= 0:
        raise SourceError(f'{path_for(case)}: draws must be above zero.')

    out['products'] = tuple(x.strip() for x in str(out['product']).split(';') if x.strip())
    if out['input_mode'] == 'upstream':
        if not out['products']:
            raise SourceError(f'{path_for(case)}: product is blank; Layer 1 needs a name.')

        # Several products must read several folders, or they are all the same
        # numbers under different Layer 1 labels -- which balances, plots, and is
        # wrong. Caught here because nothing downstream could tell.
        if len(out['products']) > 1 and PRODUCT_SLOT not in out['flow']:
            raise SourceError(
                f"{path_for(case)}: product names {len(out['products'])} products "
                f"but flow is {out['flow']!r}, which is one folder.\n"
                f"Write the folder pattern instead, e.g. flow = {PRODUCT_SLOT}_collected.")

    # Absent means the 04_02 shape; present-but-blank means somebody meant to
    # say something and did not, so say so rather than picking for them.
    # The improvement window: either both years or neither, and start before
    # end. A window without a TCs_improved table, or that table without a
    # window, is refused in src/case_tables.py -- which is where both are in
    # view. Here it is only the pair of numbers that has to make sense.
    window = []
    for key in ('improvement_start', 'improvement_end'):
        text = str(out[key]).strip()
        if not text:
            out[key] = None
            continue
        try:
            out[key] = int(float(text))
        except ValueError:
            raise SourceError(
                f'{path_for(case)}: {key} is {text!r}, which is not a year.')
        window.append(key)
    if len(window) == 1:
        raise SourceError(
            f'{path_for(case)}: {window[0]} is set and the other is not. An '
            f'improvement needs a year to start and a year to finish.')
    if (out['improvement_start'] is not None
            and out['improvement_start'] >= out['improvement_end']):
        raise SourceError(
            f"{path_for(case)}: improvement_start {out['improvement_start']} is "
            f"not before improvement_end {out['improvement_end']}. A ramp needs "
            f"somewhere to go.")

    after = str(out['improvement_after_end']).strip().lower() or 'hold'
    if after not in AFTER_END:
        raise SourceError(
            f"{path_for(case)}: improvement_after_end is "
            f"{out['improvement_after_end']!r}, but must be one of "
            f"{', '.join(AFTER_END)}.\n"
            f"  hold      the improved table applies from improvement_end on\n"
            f"  continue  the same annual rate of change carries on past it")
    out['improvement_after_end'] = after

    if out['child_layer'] not in CHILD_LAYERS:
        raise SourceError(
            f"{path_for(case)}: child_layer is {out['child_layer']!r}, "
            f"but must be one of {', '.join(CHILD_LAYERS)}.\n"
            f"  element   the upstream child is an element within a group\n"
            f"  material  the upstream child is a material within a component")

    return out


def flow_for(source: dict, product: str) -> str:
    """The upstream folder holding this product's arrays."""
    return source['flow'].replace(PRODUCT_SLOT, product)


def describe(source: dict) -> str:
    """One line naming what this case reads, for a run to print."""
    products = source['products']
    named = products[0] if len(products) == 1 else f'{len(products)} products'
    return (f"{named} / {source['flow']} / child at the "
            f"{source['child_layer']} layer"
            + (f" / groups {', '.join(source['groups'])}" if source['groups'] else ''))
