"""
src/monte_carlo.py
==================

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

Solving the flow network for many draws at once.

THE IDEA
--------
`solve_model` in the deterministic engine is a chain of joins, multiplications
and group-sums. Across Monte Carlo draws the *joins never change* -- the flow
network, the layer keys and which coefficient applies to which row are all
fixed by the input tables. Only the numbers move.

So the structure is computed once and the arithmetic is done on arrays:

    deterministic:   value  = inflow_value * coefficient          (two scalars)
    Monte Carlo:     values = inflow_values * coefficient_values  (two rows of draws)

Every row of the result carries `(draws,)` numbers instead of one. The joins
themselves come from `src/process_join.py`, the same function the deterministic
engine calls, so the two cannot pair rows differently.

WHY NOT A LOOP OVER DRAWS
-------------------------
Measured: `solve_model` takes 0.5 s on a mid-sized case, so 200,000 sequential
draws is 29 hours for one scenario. The arithmetic here is the same total
number of multiplications, but done as a few thousand large array operations
instead of a few million small ones.

MEMORY
------
`n_rows x n_draws x 8 bytes` is the whole story. 734,000 rows at 200,000 draws
is 1.17 TB, so draws are processed in chunks and reduced as they go -- see
`run_chunked`. Chunking is safe because draw i is the same number in every
chunk (`src/sampling.py`, SEEDING).

WHAT IS AND IS NOT UNCERTAIN HERE
---------------------------------
Transfer coefficients are drawn. Inflows and composition are held at their
stated values, because the tables have no ranges for them yet: composition
arrives as a single share per row, and the real per-draw inflows are the
upstream arrays this project cannot read yet (HANDOVER.md section 8). Both are
already arrays in the arithmetic below, so supplying draws for them later is a
change of input, not of engine.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.process_join import INFLOW_POSITION, LAYERS, TC_POSITION, process_pairs
from src.recovery_model_optimized import RecoveryModelOptimized

KEY_COLUMNS = ['Stock/Flow ID'] + LAYERS

BYTES_PER_VALUE = 8          # float64

# Everything that is not the result array or the chunk: the interpreter, numpy,
# pandas, scipy, matplotlib, the figures while they are being drawn, and the
# workbook. MEASURED rather than guessed -- two runs of the same case at
# different chunk sizes give both constants:
#
#   chunk  20,000 -> 2.75 GB peak
#   chunk 159,027 -> 3.46 GB peak      600 rows, 200,000 draws, result 0.96 GB
#
# The difference over the change in chunk gives the transient factor (~1.0 x
# rows x chunk x 8), and either point then gives the fixed part.
OVERHEAD_GB = 1.8
TRANSIENT_FACTOR = 1.0


class MemoryBudgetExceeded(MemoryError):
    """Raised before allocating, when the result would not fit the budget."""


def _shape_of(entry) -> tuple:
    """
    What a year's tables look like, ignoring their numbers.

    Two years with the same shape produce the same index arrays, so they can
    share one `Structure`. Hashed rather than compared row by row: this runs
    once per year and must not cost what it saves.
    """
    from pandas.util import hash_pandas_object

    def digest(frame, columns):
        present = [c for c in columns if c in frame.columns]
        if not present:
            return (len(frame),)
        return (len(frame),
                int(hash_pandas_object(frame[present], index=False).sum()))

    return (digest(entry['inflows_df'], ['Stock/Flow ID'] + LAYERS),
            digest(entry['composition_df'], ['Stock/Flow ID'] + LAYERS),
            digest(entry['tcs_df'], ['Input_FlowID', 'Input_layer',
                                     'Input_layer_key', 'Output_FlowID',
                                     'TC_target_layer', 'TC_target_key']))


def _result_array(total_rows: int, draws: int, budget_gb: float,
                  data_folder: str, quiet: bool):
    """
    The per-draw result: in memory when it fits, ON DISK when it does not.

    THE YEARS ARE INDEPENDENT AND THE ARRAY IS FILLED ONE YEAR AT A TIME, so
    nothing ever needs every year's draws at once -- but the finished result is
    indexed across years by the figures, which is why it was held whole. Held
    whole in RAM it grows with the year count: the boards case at every year
    and 200,000 draws is 16.6 GB, and the machine has 17.

    Memory-mapping it moves that growth to disk. The solve writes one year's
    block at a time and the operating system keeps in memory only the pages
    being touched, so the resident set is bounded by the block rather than by
    the run. A figure that reads one year's rows pages in that year and no
    more. Nothing above this function changes, and no figure knows.

    The file is deleted as soon as the run is finished with (`MonteCarloRun.
    close`) AND WHEN THE RUN STOPS: `solve_draws` removes it if the solve fails
    or is interrupted, and the stage closes the run in a `finally`. Two of them,
    16.6 GB each, sat in the boards case's output folder from the 4th and the 7th
    of September to 2026-10-09 because a run that was stopped left its file
    behind. Only a process killed outright (power off, SIGKILL) can still leave
    one, and it lives beside the case's own output so that one is somewhere a
    person would look rather than in a system temp folder.

    Returns (array, backing) where `backing` is the path to delete, or None
    when the result fitted in memory and there is nothing to clean up.
    """
    import tempfile

    result_gb = total_rows * draws * BYTES_PER_VALUE / 1e9
    if result_gb + OVERHEAD_GB <= budget_gb:
        return np.zeros((total_rows, draws), dtype=np.float64), None

    folder = os.path.join(data_folder, 'output_data')
    os.makedirs(folder, exist_ok=True)
    handle, path = tempfile.mkstemp(prefix='monte_carlo_', suffix='.f8',
                                    dir=folder)
    os.close(handle)
    if not quiet:
        print(f'Memory    : {result_gb:.2f} GB result is above the '
              f'{budget_gb:.1f} GB budget, so it is memory-mapped to disk')
        print(f'            {path}')
    try:
        result = np.memmap(path, dtype=np.float64, mode='w+',
                           shape=(total_rows, draws))
    except BaseException:
        _remove(path)
        raise
    return result, path


def _remove(path: str) -> None:
    """Delete a scratch file. A file that is already gone is not an error."""
    try:
        os.remove(path)
    except OSError:
        pass


def plan(total_rows: int, draws: int, budget_gb: float,
         chunk: int = 0) -> tuple[int, str]:
    """
    Decide the chunk size, and refuse a run that cannot fit.

    The result array is rows x draws x 8 bytes and is unavoidable if exact
    percentiles are wanted. Everything else is transient and is what the chunk
    bounds, so the chunk is sized from whatever budget is left over rather than
    guessed at a round number.

    Raises before anything is allocated. A run that cannot fit should say so in
    a second, not after ten minutes of swapping.
    """
    result_gb = total_rows * draws * BYTES_PER_VALUE / 1e9
    floor_gb = result_gb + OVERHEAD_GB

    # A result above the budget is memory-mapped rather than refused
    # (`_result_array`), so what has to fit here is the transient working set:
    # the sampled coefficients and the block being evaluated.
    if floor_gb > budget_gb:
        spare_gb = max(budget_gb - OVERHEAD_GB, budget_gb * 0.25)
        per_draw = max(1, total_rows * BYTES_PER_VALUE) * TRANSIENT_FACTOR
        sized = int(min(draws, max(1_000, spare_gb * 1e9 / per_draw)))
        return (chunk or sized,
                f'{chunk or sized:,} draws per chunk, result on disk')

    if False:
        halved = result_gb / 2 + OVERHEAD_GB
        raise MemoryBudgetExceeded(
            f'This run needs about {floor_gb:.1f} GB and the budget is '
            f'{budget_gb:.1f} GB.\n'
            f'  {result_gb:.2f} GB  the result: {total_rows:,} rows x {draws:,} draws\n'
            f'  {OVERHEAD_GB:.2f} GB  the libraries and the figures\n\n'
            f'Nothing has been allocated. Pull one of these in '
            f'src/params_schema.py:\n'
            f'  data.draws                 halving it -> about {halved:.1f} GB\n'
            f'  run.years                  fewer years, proportionally fewer rows\n'
            f'  data.groups        fewer domains, fewer rows\n'
            f'  monte_carlo.memory_budget_gb  raise it if the machine has the memory')

    if chunk:
        return chunk, f'{chunk:,} draws per chunk (set by hand)'

    # Whatever the budget has left over goes to the chunk. Never more than the
    # draw count, and never so small that per-chunk overhead dominates.
    spare_gb = budget_gb - floor_gb
    per_draw = max(1, total_rows * BYTES_PER_VALUE) * TRANSIENT_FACTOR
    sized = int(min(draws, max(1_000, spare_gb * 1e9 / per_draw)))
    return sized, (f'{sized:,} draws per chunk, {floor_gb:.1f} of '
                   f'{budget_gb:.1f} GB budget')



class Structure:
    """
    The shape of one solve: which rows exist, and what produces each of them.

    Built once from the input tables, then evaluated as often as wanted with
    different coefficient values. Holding the two apart is the whole reason the
    Monte Carlo is affordable.
    """

    def __init__(self, inflows_df: pd.DataFrame, composition_df: pd.DataFrame,
                 tcs_df: pd.DataFrame):
        self.tcs = tcs_df.reset_index(drop=True)
        self.inflows = inflows_df.reset_index(drop=True)

        # Step 1 -- the inflow expanded through composition, as index pairs.
        self.keys, self.initial = self._initial_structure(composition_df)

        # Step 2 -- each process in turn. Every step says which existing rows it
        # reads, which coefficients it multiplies them by, and where the results
        # land in the growing table.
        self.steps: list[dict] = []
        self._process_structure()

        # Step 3 -- where each row of the working table lands in the final,
        # grouped result.
        self.result_keys, self.group_of_row = self._grouping()

    # ------------------------------------------------------------------
    #  Building the structure
    # ------------------------------------------------------------------

    def _initial_structure(self, composition_df: pd.DataFrame):
        """
        The inflow rows, and the composition cascade that expands them.

        Mirrors `RecoveryModelOptimized.create_initial_flows` exactly, including
        that composition is joined per flow -- 'Stock/ID' names the flow the
        material sits in, and dropping it applied one flow's composition to
        every flow carrying the same parent (DEFECTS.md 2.1).
        """
        inflow_keys = pd.DataFrame({
            'Stock/Flow ID': self.inflows['Stock/Flow ID'],
            'Layer 1': self.inflows['Substance_main_parent'],
            'Layer 2': '', 'Layer 3': '', 'Layer 4': '',
        })

        composition = composition_df.reset_index(drop=True).rename(
            columns={'Stock/ID': 'Stock/Flow ID'})
        composition = composition.assign(__comp=np.arange(len(composition)))

        keys = inflow_keys.copy()
        # Rows produced directly by the inflow: no composition factor.
        cascade = [{'kind': 'inflow', 'inflow_row': np.arange(len(inflow_keys))}]

        depth_filters = [
            (composition['Layer 2'] != '') & (composition['Layer 3'] == '') & (composition['Layer 4'] == ''),
            (composition['Layer 2'] != '') & (composition['Layer 3'] != '') & (composition['Layer 4'] == ''),
            (composition['Layer 2'] != '') & (composition['Layer 3'] != '') & (composition['Layer 4'] != ''),
        ]
        join_on = [['Stock/Flow ID', 'Layer 1'],
                   ['Stock/Flow ID', 'Layer 1', 'Layer 2'],
                   ['Stock/Flow ID', 'Layer 1', 'Layer 2', 'Layer 3']]

        # Each depth expands the rows produced by the depth above it.
        parent_start, parent_stop = 0, len(inflow_keys)
        for depth, (mask, on) in enumerate(zip(depth_filters, join_on)):
            level = composition[mask]
            if level.empty:
                cascade.append({'kind': 'composition', 'parent': np.array([], dtype=int),
                                'factor': np.array([], dtype=int)})
                continue

            parents = keys.iloc[parent_start:parent_stop].copy()
            parents['__parent'] = np.arange(parent_start, parent_stop)
            merged = level.merge(parents[on + ['__parent']], on=on, how='inner')

            produced = merged[['Stock/Flow ID'] + LAYERS].reset_index(drop=True)
            keys = pd.concat([keys, produced], ignore_index=True)
            cascade.append({'kind': 'composition',
                            'parent': merged['__parent'].to_numpy(),
                            'factor': merged['__comp'].to_numpy()})
            parent_start, parent_stop = parent_stop, len(keys)

        self.composition_values = composition['Value'].to_numpy(dtype=float)
        return keys, cascade

    def for_values(self, composition: "pd.DataFrame") -> "Structure":
        """
        The same structure with another year's composition values.

        A shallow copy: the index arrays -- which row multiplies which -- are
        shared, because they are identical by construction (see `_shape_of`).
        Only `composition_values` is replaced, and `evaluate` takes the inflow
        and the coefficients as arguments anyway.
        """
        import copy

        twin = copy.copy(self)
        twin.composition_values = composition['Value'].to_numpy(dtype=float)
        return twin

    def _process_structure(self) -> None:
        """
        Each process, in an order that lets them be solved one at a time.

        The order and the cycle refusal come from the deterministic engine, so
        a network it cannot solve is not silently solvable here.
        """
        tcs = self.tcs.assign(**{TC_POSITION: np.arange(len(self.tcs))})
        sequence = RecoveryModelOptimized.get_process_sequence_from_tcs(self.tcs)

        for _, step in sequence.iterrows():
            source, target = step['Input_FlowID'], step['Output_FlowID']

            is_source = (self.keys['Stock/Flow ID'] == source).to_numpy()
            source_rows = np.flatnonzero(is_source)
            if source_rows.size == 0:
                continue

            inflow = self.keys.iloc[source_rows][LAYERS].reset_index(drop=True)
            inflow[INFLOW_POSITION] = np.arange(len(source_rows))

            process_tcs = tcs[(tcs['Input_FlowID'] == source)
                              & (tcs['Output_FlowID'] == target)]
            pairs = process_pairs(process_tcs, inflow)
            if pairs.empty:
                continue

            produced = pairs[LAYERS].copy()
            produced.insert(0, 'Stock/Flow ID', target)
            first_new_row = len(self.keys)
            self.keys = pd.concat([self.keys, produced], ignore_index=True)

            self.steps.append({
                # Positions in the working values array that this step reads ...
                'reads': source_rows[pairs[INFLOW_POSITION].to_numpy()],
                # ... the coefficient each of those is multiplied by ...
                'coefficient': pairs[TC_POSITION].to_numpy(),
                # ... and where each product is written.
                'writes': np.arange(first_new_row, len(self.keys)),
            })

    def _grouping(self):
        """
        Where each working row lands in the final result.

        The deterministic engine finishes with a groupby-sum over the key
        columns; the same collapse is done here with an index, so it costs one
        scatter-add per chunk instead of a pandas group operation per draw.
        """
        codes, uniques = pd.MultiIndex.from_frame(self.keys[KEY_COLUMNS]).factorize()
        result_keys = pd.DataFrame(list(uniques), columns=KEY_COLUMNS)
        return result_keys, np.asarray(codes)

    # ------------------------------------------------------------------
    #  Evaluating it
    # ------------------------------------------------------------------

    def evaluate(self, inflow_values: np.ndarray, tc_values: np.ndarray,
                 composition_values: np.ndarray | None = None,
                 out: np.ndarray | None = None) -> np.ndarray:
        """
        Solve for a block of draws.

        Args:
            inflow_values: (n_inflow_rows, n_draws)
            tc_values:     (n_coefficients, n_draws)
            composition_values: (n_composition_rows, n_draws), or None to use
                the single share stated in the table for every draw

        Returns:
            (n_result_rows, n_draws), aligned with `self.result_keys`.
        """
        draws = inflow_values.shape[1]
        if composition_values is None:
            composition_values = np.broadcast_to(
                self.composition_values[:, None], (len(self.composition_values), draws))

        values = np.zeros((len(self.keys), draws), dtype=np.float64)

        # Step 1 -- inflows, then the composition cascade.
        written = 0
        for stage in self.initial:
            if stage['kind'] == 'inflow':
                count = len(stage['inflow_row'])
                values[written:written + count] = inflow_values[stage['inflow_row']]
                written += count
            else:
                count = len(stage['parent'])
                if count:
                    values[written:written + count] = (
                        values[stage['parent']] * composition_values[stage['factor']])
                written += count

        # Step 2 -- the processes, in order.
        for step in self.steps:
            values[step['writes']] = values[step['reads']] * tc_values[step['coefficient']]

        # Step 3 -- collapse duplicate keys, straight into the caller's array
        # when one is given. Returning a fresh array and letting the caller copy
        # it meant a second full-size allocation for nothing.
        if out is None:
            result = np.zeros((len(self.result_keys), draws), dtype=np.float64)
        else:
            result = out
            result[:] = 0.0
        np.add.at(result, self.group_of_row, values)
        return result


@dataclass
class MonteCarloRun:
    """
    Everything one Monte Carlo run produced.

    The sampled coefficients are kept, not just the results. Sensitivity
    analysis needs to correlate an output against the coefficient draws that
    produced it, and re-drawing them afterwards would answer a different
    question than the one the results came from.
    """

    keys: pd.DataFrame          # Year + the five key columns, one row per result row
    values: np.ndarray          # (n_rows, draws)
    report: dict                # aggregated sampler report across ALL solved years
    tcs: pd.DataFrame           # the coefficient table for `tc_year` (headline/final year)
    tc_values: np.ndarray       # (n_coefficients, draws) for `tc_year`
    upstream: object = None     # src.upstream.Draws, for the flows the
                                # case does not solve: inflow, outflow
    case: str = ''              # the folder it was solved from
    backing: str | None = None  # the memory-map file to delete, when on disk
    tc_year: str = ''           # exact year string matching `tcs` and `tc_values`
    tcs_by_year: dict = field(default_factory=dict)
    tc_values_by_year: dict = field(default_factory=dict)

    @property
    def draws(self) -> int:
        return self.values.shape[1]

    def close(self) -> None:
        """
        Release the result, and delete its file when it had one.

        A memory-mapped result leaves a file behind that is worthless the
        moment the run is over -- it is one run's draws, and re-solving is
        cheaper than trusting a stale one. Called by the stage that solved;
        harmless when the result was in memory, and harmless twice.
        """
        path, self.backing = self.backing, None
        if path is None:
            return
        flush = getattr(self.values, 'flush', None)
        if flush is not None:
            flush()
        self.values = np.empty((0, 0))
        _remove(path)




def upstream_values(draws_source, entry, structure, start: int, stop: int):
    """
    One year's inflow and composition, PER DRAW, for a block of draws.

    Returns (inflow_values, composition_values) shaped as `Structure.evaluate`
    wants them, or (None, None) when this case cannot supply them -- in which
    case the caller broadcasts the means, exactly as it did before 2026-09-03.

    THE SHARES ARE PER DRAW TOO, and they have to be. The cascade computes a
    child's mass as inflow x share, so a per-draw inflow with a mean share would
    scale copper's mass by the fleet's variation while holding copper's share of
    that fleet fixed -- neither the mean answer nor the draw's. Taking both from
    the same draw reproduces the exported child array exactly, which is the
    check `test_monte_carlo.py` makes.

    A `rest` row takes what its siblings leave, per draw: the same rule
    src/rest.py applies to the means. It is derived rather than looked up
    because upstream never exported it -- it IS the part nobody itemised.
    """
    if draws_source is None or not draws_source.propagates:
        return None, None

    width = stop - start
    inflows, composition = entry['inflows_df'], entry['composition_df']
    year = entry['Year']

    # ---- the inflow, one row per product ---------------------------------
    products = list(inflows['Substance_main_parent'])
    stated = inflows['Value'].to_numpy(dtype=float)
    # The domains this case keeps, read off the frame rather than assumed: the
    # export folder holds every domain 04_02 wrote and `groups` narrows it.
    kept = {product: sorted(composition.loc[(composition['Layer 1'] == product)
                                            & (composition['Layer 3'] == ''),
                                            'Layer 2'].unique())
            for product in set(products)}

    inflow_values = np.empty((len(inflows), width))
    raw: dict[str, np.ndarray] = {}
    for position, product in enumerate(products):
        # EVERY SHARE IS A RATIO IN THE ARRAYS' OWN UNIT. The arrays are
        # kilotonnes and the run is in kilograms, so `raw` keeps the unscaled
        # total for the divisions below; only what the model receives is
        # converted. Dividing a kilotonne parent into a kilogram whole gave
        # every component a share of 1e-6 and a result of zero.
        raw[product] = draws_source.inflow(
            product, year, kept[product], start, stop)
        average = draws_source.mean_inflow(product, year, kept[product])
        scale = stated[position] / average if average > 0 else 0.0
        inflow_values[position] = raw[product] * scale

    layer1 = composition['Layer 1'].to_numpy()
    layer2 = composition['Layer 2'].to_numpy()
    layer3 = composition['Layer 3'].to_numpy()
    layer4 = (composition['Layer 4'].to_numpy() if 'Layer 4' in composition.columns
              else np.array([''] * len(composition)))
    composition_values = np.zeros((len(composition), width))
    derived: list[int] = []

    # ONE PASS PER LEVEL, NOT TWO. A material-keyed case fills two layers and
    # an element-keyed one fills three -- component, the material inside it,
    # the element inside that -- and each row is a share of the level above.
    # Walking two levels treated an element-keyed case's Layer 4 rows as
    # children of the product's component, looked them up under the
    # placeholder material's name, found nothing, and handed every one of them
    # to the leftover rule. The levels are walked in order so that each one's
    # parent is already known when it is reached.
    #
    # `parent` is keyed by the row's own path, so a level asks for exactly the
    # row above it: ('BEV',) for a component, ('BEV', 'anode') for a material.
    parent: dict[tuple, np.ndarray] = {(product,): array
                                       for product, array in raw.items()}
    levels = [
        (np.flatnonzero((layer3 == '') & (layer4 == '')),
         lambda i: (layer1[i],),
         lambda i: (layer1[i], layer2[i]),
         lambda i: (layer2[i], '', '')),
        (np.flatnonzero((layer3 != '') & (layer4 == '')),
         lambda i: (layer1[i], layer2[i]),
         lambda i: (layer1[i], layer2[i], layer3[i]),
         lambda i: (layer2[i], layer3[i], '')),
        (np.flatnonzero(layer4 != ''),
         lambda i: (layer1[i], layer2[i], layer3[i]),
         lambda i: (layer1[i], layer2[i], layer3[i], layer4[i]),
         lambda i: (layer2[i], layer3[i], layer4[i])),
    ]

    for positions, above_key, own_key, lookup in levels:
        for position in positions:
            position = int(position)
            own = draws_source.mass(layer1[position], year,
                                    *lookup(position)[:2], start, stop,
                                    lookup(position)[2])
            above = parent.get(above_key(position))
            if own is None or above is None:
                derived.append(position)      # `rest`, and anything unexported
                continue
            parent[own_key(position)] = own
            composition_values[position] = np.divide(
                own, above, out=np.zeros(width), where=above > 0)

    # ---- whatever is left of each parent ---------------------------------
    # SIBLINGS ARE THE ROWS AT THE SAME LEVEL UNDER THE SAME PARENT. Matching
    # on the component alone put an element-keyed case's elements and its
    # materials in one pool, so a placeholder's remainder was computed against
    # rows one level down from it.
    depth = np.where(layer4 != '', 3, np.where(layer3 != '', 2, 1))
    for position in derived:
        same = ((layer1 == layer1[position])
                & (depth == depth[position])
                & (np.arange(len(composition)) != position))
        if depth[position] >= 2:
            same &= (layer2 == layer2[position])
        if depth[position] >= 3:
            same &= (layer3 == layer3[position])
        siblings = np.flatnonzero(same)
        known = composition_values[siblings].sum(axis=0) if siblings.size \
            else np.zeros(width)
        composition_values[position] = np.clip(1.0 - known, 0.0, None)

    return inflow_values, composition_values


def solve_draws(data_folder: str, layer_names: list[str], draws: int,
                start: int = 0, seed: int = 0, scenario: str | None = None,
                years: str | None = None, tables: dict | None = None,
                chunk: int | None = None, budget_gb: float = 1e9,
                quiet: bool = True, rule: str = 'condition') -> MonteCarloRun:
    """
    Run the model over `draws` draws, for every year in the selection.

    Draws are processed in blocks of `chunk`, so the transient arrays -- the
    sampled coefficients, the working values, the group-sum scratch -- are
    bounded by the chunk rather than by the full draw count. Only the result
    itself is held at full width.

    Chunking cannot change the answer, under either rule. That is why the
    coefficients are drawn at FULL WIDTH here, once per year, rather than a
    block at a time: under `rule='condition'` the group is resampled within
    whatever set it is handed, so drawing per block would make the answer
    depend on the block size -- and the block size comes from
    `memory_budget_gb`, a setting whose whole point is that it does not.
    test_monte_carlo.py checks both rules against both extremes of `chunk`.

    What `condition` does cost is composing SEPARATE calls. Under 'normalise'
    draw i is fixed by its own stream and its index, so a run split into two
    calls reproduces an unsplit one value for value. Resampling cannot do that:
    a 100-draw call and a 200-draw call are each a valid sample, but they are
    not the two halves of a 300-draw one. Nothing here splits a run that way,
    and what the stable index is actually for still holds -- the same width and
    seed repeat exactly, so two scenarios differ by the scenario and not by
    noise.
    """
    from src.sampling import sample

    model = RecoveryModelOptimized(data_folder=data_folder, layer_names=layer_names,
                                   scenario=scenario, years=years, tables=tables)

    # Preallocated once and filled per year. Collecting per-year blocks and
    # stacking them at the end held every block AND the stacked copy live at the
    # same time -- two full-size arrays for no reason.
    # The upstream arrays, when this case has them. Without this the inflow is
    # one number broadcast across every draw and the intervals are coefficient
    # uncertainty only -- which they were until 2026-09-03, and which made every
    # published interval too narrow.
    upstream_draws = (tables or {}).get('draws')

    key_frames, report = [], {}
    sampled_tcs, sampled_values = None, None

    # BUILD THE STRUCTURE ONCE, NOT ONCE A YEAR. It is pure bookkeeping -- which
    # row multiplies which, as integer indices -- and the network does not
    # change with the year: only the inflow, the composition VALUES and the
    # coefficient values do, and all three arrive as arguments to `evaluate`.
    # Rebuilding it per year was 73% of the run at 51 years: seven seconds of
    # pandas joins to produce the same index arrays fifty-one times.
    #
    # Reused only when the KEYS match. A case whose composition or coefficient
    # rows differ by year gets its own structure for that year, so this is a
    # cache and never an assumption -- `_shape_of` is what it is keyed on.
    structures, cache = [], {}
    for entry in model.input_data:
        shape = _shape_of(entry)
        structure = cache.get(shape)
        if structure is None:
            structure = Structure(entry['inflows_df'], entry['composition_df'],
                                  entry['tcs_df'])
            cache[shape] = structure
        else:
            structure = structure.for_values(entry['composition_df'])
        structures.append((entry, structure))
    total_rows = sum(len(s.result_keys) for _, s in structures)
    block, how = plan(total_rows, draws, budget_gb, chunk or 0)
    if not quiet:
        print(f'Memory    : {total_rows * draws * BYTES_PER_VALUE / 1e9:.2f} GB result, '
              f'{how}')
    values, backing = _result_array(total_rows, draws, budget_gb, data_folder,
                                    quiet)

    # FROM HERE THE RESULT HAS A FILE AND NOTHING OWNS IT: `MonteCarloRun.close`
    # deletes it, and that object does not exist until the very end. A solve that
    # fails or is stopped (Ctrl-C, the stop button) must not leave the result
    # behind -- two stopped runs of the boards case left 16.6 GB each.
    try:
        agg_report: dict = {
            'uncertain': False,
            'clamped': [],
            'groups': 0,
            'unconstrained': 0,
            'negative_residuals': 0,
            'conditioned': 0,
            'worst_ess': 1.0,
            'worst_acceptance_rate': 1.0,
            'worst_ess_year': '',
            'years_solved': len(structures),
        }
        seen_clamped: set[str] = set()
        tcs_by_year: dict[str, pd.DataFrame] = {}
        tc_values_by_year: dict[str, np.ndarray] = {}
        total_tc_bytes = sum(len(e['tcs_df']) * draws * BYTES_PER_VALUE for e, _ in structures)
        keep_all_years_tcs = total_tc_bytes <= max(0.15 * budget_gb * 1e9, 1e8)

        written = 0
        sampled_tcs = pd.DataFrame()
        sampled_values = np.empty((0, draws), dtype=np.float64)
        tc_year = ''
        multi_year = len(structures) > 1

        for entry, structure in structures:
            rows = len(structure.result_keys)
            year_label = '' if entry['Year'] is None else str(entry['Year'])
            tc_values, yr_report = sample(entry['tcs_df'], draws=draws,
                                          start=start, seed=seed, rule=rule)
            inflow = entry['inflows_df']['Value'].to_numpy(dtype=float)[:, None]

            # Aggregate sampler diagnostics across ALL years (never silently overwrite).
            agg_report['uncertain'] = agg_report['uncertain'] or bool(yr_report.get('uncertain', False))
            agg_report['groups'] = max(agg_report['groups'], int(yr_report.get('groups', 0)))
            agg_report['unconstrained'] = max(agg_report['unconstrained'], int(yr_report.get('unconstrained', 0)))
            agg_report['negative_residuals'] += int(yr_report.get('negative_residuals', 0))
            agg_report['conditioned'] = max(agg_report['conditioned'], int(yr_report.get('conditioned', 0)))
            yr_ess = float(yr_report.get('worst_ess', 1.0))
            if yr_ess < agg_report['worst_ess'] or not agg_report['worst_ess_year']:
                agg_report['worst_ess'] = min(agg_report['worst_ess'], yr_ess)
                agg_report['worst_ess_year'] = year_label
            yr_acc = float(yr_report.get('worst_acceptance_rate', yr_ess))
            agg_report['worst_acceptance_rate'] = min(agg_report['worst_acceptance_rate'], yr_acc)
            for note in yr_report.get('clamped', ()):
                tagged = f'[{year_label}] {note}' if (multi_year and year_label) else note
                if tagged not in seen_clamped:
                    seen_clamped.add(tagged)
                    agg_report['clamped'].append(tagged)

            for offset in range(0, draws, block):
                width = min(block, draws - offset)
                target = values[written:written + rows, offset:offset + width]
                # The upstream draws, cut for this block. Falls back to the mean
                # broadcast where the case cannot supply them (src/upstream.Draws).
                per_draw_inflow, per_draw_shares = upstream_values(
                    upstream_draws, entry, structure, start + offset,
                    start + offset + width)
                if per_draw_inflow is None:
                    per_draw_inflow = np.broadcast_to(
                        inflow, (len(entry['inflows_df']), width))
                structure.evaluate(per_draw_inflow,
                                   tc_values[:, offset:offset + width],
                                   composition_values=per_draw_shares, out=target)

            written += rows
            tcs_by_year[year_label] = entry['tcs_df']
            if keep_all_years_tcs:
                tc_values_by_year[year_label] = tc_values
            sampled_tcs = entry['tcs_df']
            sampled_values = tc_values
            tc_year = year_label

        for entry, structure in structures:
            keys = structure.result_keys.copy()
            keys.insert(0, 'Year', '' if entry['Year'] is None else entry['Year'])
            key_frames.append(keys)

        if not key_frames:
            raise ValueError(f'{data_folder} produced no years to solve.')

        return MonteCarloRun(keys=pd.concat(key_frames, ignore_index=True),
                             values=values, report=agg_report,
                             tcs=sampled_tcs, tc_values=sampled_values,
                             case=data_folder, upstream=upstream_draws,
                             backing=backing, tc_year=tc_year,
                             tcs_by_year=tcs_by_year,
                             tc_values_by_year=tc_values_by_year)
    except BaseException:
        if backing is not None:
            _remove(backing)
        raise
