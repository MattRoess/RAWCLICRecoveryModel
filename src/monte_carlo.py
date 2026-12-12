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
COLLAPSED_PRODUCT = 'All products'

BYTES_PER_VALUE = 8          # float64
SAFE_RAM_FRACTION = 0.65     # never allocate past 65% of physical RAM (prevents OS paging)

# Percentile grids shared with `04_run_monte_carlo.py` so streaming mode computes
# the exact same summary columns in a single sort per row with < 64 MB peak RAM.
SUMMARY_PERCENTILES = (2.5, 25.0, 50.0, 75.0, 97.5)
SUMMARY_GRID = (1, 2.5, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80,
                85, 90, 95, 97.5, 99)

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
    """Raised before allocating, when the result would not fit strictly in RAM."""


def physical_ram_gb() -> float:
    """Return total installed physical RAM in gigabytes (cross-platform)."""
    try:
        if hasattr(os, 'sysconf') and 'SC_PHYS_PAGES' in os.sysconf_names:
            pages = int(os.sysconf('SC_PHYS_PAGES'))
            page_size = int(os.sysconf('SC_PAGE_SIZE'))
            if pages > 0 and page_size > 0:
                return (pages * page_size) / 1e9
    except (ValueError, OSError):
        pass
    if os.name == 'nt':
        try:
            import ctypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ('dwLength', ctypes.c_ulong),
                    ('dwMemoryLoad', ctypes.c_ulong),
                    ('ullTotalPhys', ctypes.c_ulonglong),
                    ('ullAvailPhys', ctypes.c_ulonglong),
                    ('ullTotalPageFile', ctypes.c_ulonglong),
                    ('ullAvailPageFile', ctypes.c_ulonglong),
                    ('ullTotalVirtual', ctypes.c_ulonglong),
                    ('ullAvailVirtual', ctypes.c_ulonglong),
                    ('sullAvailExtendedVirtual', ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return stat.ullTotalPhys / 1e9
        except Exception:
            pass
    return 16.0


def effective_ram_budget_gb(requested_gb: float) -> tuple[float, float]:
    """
    Cap `requested_gb` at `SAFE_RAM_FRACTION * physical_ram_gb()` so the engine
    NEVER triggers OS disk paging. Returns `(effective_gb, phys_gb)`.
    """
    phys_gb = physical_ram_gb()
    ram_cap = max(2.0, SAFE_RAM_FRACTION * phys_gb)
    return min(float(requested_gb), ram_cap), phys_gb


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


def _scratch_dir(data_folder: str) -> str:
    """Kept for diagnostic cleanup checks; the engine no longer pages to disk."""
    import tempfile
    folder = os.path.join(tempfile.gettempdir(), 'rawclic_recovery_mc')
    os.makedirs(folder, exist_ok=True)
    return folder


def _remove(path: str) -> None:
    """Delete a scratch file. A file that is already gone is not an error."""
    try:
        os.remove(path)
    except OSError:
        pass


def _quantile_indices(n: int, q: float) -> tuple[int, int, float]:
    """Exact Bahadur / Hall-Sheather order-statistic indices for `mcse_quantile`."""
    k = int(round(q * (n - 1)))
    m = max(1, int(round(0.6 * (n ** (2.0 / 3.0)) * ((q * (1.0 - q)) ** (1.0 / 3.0)))))
    m = min(m, k, (n - 1) - k)
    if m < 1:
        lo = max(0, k - 1)
        hi = min(n - 1, k + 1)
        dp = (hi - lo) / float(n)
    else:
        lo = k - m
        hi = k + m
        dp = (2 * m) / float(n)
    return lo, hi, dp


def _sorted_percentiles(sorted_block: np.ndarray, percentiles) -> dict[float, np.ndarray]:
    """
    Compute exact linear-interpolated percentiles directly from an already-sorted
    `(rows, draws)` block in O(rows) time and zero extra full-array allocations.
    Matches `np.percentile(..., method='linear')` bit-for-bit.
    """
    n = sorted_block.shape[1]
    out: dict[float, np.ndarray] = {}
    if n == 0:
        for p in percentiles:
            out[float(p)] = np.full(sorted_block.shape[0], np.nan, dtype=np.float64)
        return out
    for p in percentiles:
        pos = (float(p) / 100.0) * (n - 1)
        lo = int(np.floor(pos))
        hi = int(np.ceil(pos))
        if lo == hi:
            out[float(p)] = sorted_block[:, lo].copy()
        else:
            frac = pos - lo
            out[float(p)] = sorted_block[:, lo] + frac * (sorted_block[:, hi] - sorted_block[:, lo])
    return out


def summarise_block(keys: pd.DataFrame, values: np.ndarray,
                    *, batch_mb: float = 32.0, bins: int = 64) -> pd.DataFrame:
    """
    Compute mean, mode, sd, headline percentiles, MCSE (`mean`, `P2.5`, `P50`,
    `P97.5`), split-half `W1 / IQR`, and the 23-point quantile grid in ONE sort
    per small row-batch (`<= batch_mb` peak extra RAM — zero OS paging).
    """
    import math

    n_rows, n = values.shape
    all_ps = sorted({float(p) for p in SUMMARY_PERCENTILES} | {float(p) for p in SUMMARY_GRID})

    mean_arr = np.empty(n_rows, dtype=np.float64)
    mode_arr = np.empty(n_rows, dtype=np.float64)
    sd_arr = np.zeros(n_rows, dtype=np.float64)
    mcse_mean_arr = np.zeros(n_rows, dtype=np.float64)
    mcse_q_arrs = {q: np.zeros(n_rows, dtype=np.float64) for q in (0.025, 0.50, 0.975)}
    w1_iqr_arr = np.zeros(n_rows, dtype=np.float64)
    pct_arrs = {p: np.empty(n_rows, dtype=np.float64) for p in all_ps}

    q_specs = ({q: _quantile_indices(n, q) for q in (0.025, 0.50, 0.975)}
               if n >= 8 else {})
    half = n // 2
    batch_rows = max(1, min(n_rows, int((batch_mb * 1e6) / max(1, n * BYTES_PER_VALUE))))

    for r0 in range(0, n_rows, batch_rows):
        r1 = min(n_rows, r0 + batch_rows)
        blk = np.asarray(values[r0:r1], dtype=np.float64)

        b_mean = blk.mean(axis=1)
        mean_arr[r0:r1] = b_mean
        if n > 1:
            b_sd = blk.std(axis=1, ddof=1)
            sd_arr[r0:r1] = b_sd
            mcse_mean_arr[r0:r1] = b_sd / math.sqrt(n)

        # Single full sort of the small <= 32 MB slice serves ALL 23+ quantiles & MCSEs.
        sblk = np.sort(blk, axis=1)
        b_min = sblk[:, 0]
        b_max = sblk[:, -1]

        for i in range(r1 - r0):
            lo_v, hi_v = float(b_min[i]), float(b_max[i])
            if not np.isfinite(lo_v) or hi_v <= lo_v:
                mode_arr[r0 + i] = lo_v
            else:
                counts, edges = np.histogram(sblk[i], bins=bins, range=(lo_v, hi_v))
                peak = int(counts.argmax())
                mode_arr[r0 + i] = 0.5 * (edges[peak] + edges[peak + 1])

        p_map = _sorted_percentiles(sblk, all_ps)
        for p, arr in p_map.items():
            pct_arrs[p][r0:r1] = arr

        spread = b_max - b_min
        scale = np.maximum(np.abs(b_mean), 1.0)
        is_const = spread <= 1e-12 * scale
        for q, (lo_idx, hi_idx, dp) in q_specs.items():
            inv_f = np.maximum(0.0, sblk[:, hi_idx] - sblk[:, lo_idx]) / dp
            se = math.sqrt(q * (1.0 - q) / float(n)) * inv_f
            mcse_q_arrs[q][r0:r1] = np.where(is_const, 0.0, se)

        if half >= 2:
            first = np.sort(blk[:, :half], axis=1)
            second = np.sort(blk[:, half:2 * half], axis=1)
            w1 = np.mean(np.abs(first - second), axis=1)
            iqr = p_map[75.0] - p_map[25.0]
            q_scale = np.maximum(np.abs(p_map[50.0]), 1.0)
            w1_iqr_arr[r0:r1] = np.where(
                iqr > 1e-12 * q_scale,
                w1 / np.where(iqr > 0, iqr, 1.0),
                0.0,
            )

    summary = keys.reset_index(drop=True).copy()
    summary['mean'] = mean_arr
    summary['mode'] = mode_arr
    summary['sd'] = sd_arr
    for p, col in zip(SUMMARY_PERCENTILES, ('p2_5', 'p25', 'p50', 'p75', 'p97_5')):
        summary[col] = pct_arrs[float(p)]
    summary['mcse_mean'] = mcse_mean_arr
    summary['mcse_p2_5'] = mcse_q_arrs[0.025]
    summary['mcse_p50'] = mcse_q_arrs[0.50]
    summary['mcse_p97_5'] = mcse_q_arrs[0.975]
    summary['split_half_w1_iqr'] = w1_iqr_arr
    for p in SUMMARY_GRID:
        summary[f'q{p:g}'.replace('.', '_')] = pct_arrs[float(p)]
    return summary


def plan(total_rows: int, draws: int, budget_gb: float,
         chunk: int = 0) -> tuple[int, str]:
    """
    Decide the in-RAM chunk size and refuse ANY allocation that would exceed
    safe physical RAM and cause OS disk paging.
    """
    eff_budget, phys_gb = effective_ram_budget_gb(budget_gb)
    result_gb = total_rows * draws * BYTES_PER_VALUE / 1e9
    floor_gb = result_gb + OVERHEAD_GB

    if floor_gb > eff_budget:
        halved = result_gb / 2 + OVERHEAD_GB
        raise MemoryBudgetExceeded(
            f'This run needs about {floor_gb:.2f} GB in RAM, which exceeds the '
            f'safe zero-paging budget of {eff_budget:.2f} GB '
            f'(installed RAM: {phys_gb:.1f} GB; requested limit: {budget_gb:.2f} GB).\n'
            f'  {result_gb:.2f} GB  the result: {total_rows:,} rows x {draws:,} draws\n'
            f'  {OVERHEAD_GB:.2f} GB  the libraries and the figures\n\n'
            f'Stopped immediately before allocating (no disk paging).\n'
            f'Adjust one of these in params.xlsx:\n'
            f'  data.draws                   halving it -> about {halved:.2f} GB\n'
            f'  run.years                    fewer years -> proportionally fewer rows\n'
            f'  data.groups                  fewer domains -> fewer rows\n'
            f'  monte_carlo.memory_budget_gb raise it (up to ~{SAFE_RAM_FRACTION * phys_gb:.1f} GB on this machine)'
        )

    if chunk:
        return chunk, f'{chunk:,} draws per chunk (set by hand)'

    # Whatever safe RAM budget has left over goes to the evaluation chunk.
    spare_gb = max(0.05, eff_budget - floor_gb)
    per_draw = max(1, total_rows * BYTES_PER_VALUE) * TRANSIENT_FACTOR
    sized = int(min(draws, max(1_000, spare_gb * 1e9 / per_draw)))
    return sized, (f'{sized:,} draws per chunk, {floor_gb:.2f} of '
                   f'{eff_budget:.2f} GB RAM budget (0 disk paging)')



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
        # Skip guaranteed-zero TC edges (value == 0, min == 0 or blank, max == 0
        # or blank, and not `is_residual`): they can never carry mass on any draw
        # and pruning them keeps memory & runtime lean on multi-product models.
        from src.sampling import is_residual_mask
        val_ser = pd.to_numeric(tcs['value'], errors='coerce').fillna(0.0)
        vmin_num = (pd.to_numeric(tcs['value_min'], errors='coerce').fillna(val_ser).to_numpy()
                    if 'value_min' in tcs.columns else val_ser.to_numpy())
        vmax_num = (pd.to_numeric(tcs['value_max'], errors='coerce').fillna(val_ser).to_numpy()
                    if 'value_max' in tcs.columns else val_ser.to_numpy())
        val_num = val_ser.to_numpy()
        res_mask = is_residual_mask(tcs)
        active_tc_mask = (np.abs(val_num) > 0) | (np.abs(vmin_num) > 0) | (np.abs(vmax_num) > 0) | res_mask
        tcs_active = tcs.loc[active_tc_mask]
        sequence = RecoveryModelOptimized.get_process_sequence_from_tcs(self.tcs)

        for _, step in sequence.iterrows():
            source, target = step['Input_FlowID'], step['Output_FlowID']

            is_source = (self.keys['Stock/Flow ID'] == source).to_numpy()
            source_rows = np.flatnonzero(is_source)
            if source_rows.size == 0:
                continue

            inflow = self.keys.iloc[source_rows][LAYERS].reset_index(drop=True)
            inflow[INFLOW_POSITION] = np.arange(len(source_rows))

            process_tcs = tcs_active[(tcs_active['Input_FlowID'] == source)
                                     & (tcs_active['Output_FlowID'] == target)]
            if process_tcs.empty:
                continue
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
    summary_frame: pd.DataFrame | None = None
    collapsed_products: bool = False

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


def _collapsed_year_keys(result_keys: pd.DataFrame) -> tuple[pd.DataFrame, dict[tuple, int]]:
    """
    Collapse `Layer 1` across multiple products into `COLLAPSED_PRODUCT` while
    preserving exact hierarchy depth (`Layer 1..4`) and `(Stock/Flow ID, Layer 2..4)`.
    """
    collapsed = result_keys[KEY_COLUMNS].copy()
    collapsed['Layer 1'] = np.where(collapsed['Layer 1'].astype(str) != '', COLLAPSED_PRODUCT, '')
    _, uniques = pd.MultiIndex.from_frame(collapsed[KEY_COLUMNS]).factorize()
    compact_keys = pd.DataFrame(list(uniques), columns=KEY_COLUMNS)
    lookup = {
        tuple(row): idx
        for idx, row in enumerate(compact_keys[KEY_COLUMNS].itertuples(index=False, name=None))
    }
    return compact_keys, lookup


def _partition_products(inflows_df: pd.DataFrame, max_products: int) -> list[list[str]]:
    """Split products in stable order into small RAM-bounded batches."""
    prods = list(dict.fromkeys(inflows_df['Substance_main_parent'].astype(str).tolist()))
    step = max(1, int(max_products))
    return [prods[i:i + step] for i in range(0, len(prods), step)]


def solve_draws(data_folder: str, layer_names: list[str], draws: int,
                start: int = 0, seed: int = 0, scenario: str | None = None,
                years: str | None = None, tables: dict | None = None,
                chunk: int | None = None, budget_gb: float = 1e9,
                quiet: bool = True, rule: str = 'condition',
                collapse_products: bool | None = None) -> MonteCarloRun:
    """
    Run the model over `draws` draws, for every year in the selection —
    strictly in RAM with ZERO OS disk paging.

    When the full `(total_rows, draws)` array fits inside the safe RAM ceiling,
    it is allocated directly in RAM. When a multi-product case would exceed the
    RAM budget, it automatically switches to **in-RAM streaming product-collapsed
    mode**: evaluating one year and small product batch at a time, streaming
    100% exact per-product summary rows into `run.summary_frame`, and accumulating
    exact per-draw sums across `Layer 1` into a compact in-RAM `run.values`.

    If even the compact array cannot fit strictly in physical RAM, raises
    `MemoryBudgetExceeded` immediately before allocating (never pages to disk).
    """
    from src.sampling import sample

    model = RecoveryModelOptimized(data_folder=data_folder, layer_names=layer_names,
                                   scenario=scenario, years=years, tables=tables)
    upstream_draws = (tables or {}).get('draws')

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
    eff_budget, phys_gb = effective_ram_budget_gb(budget_gb)
    full_result_gb = total_rows * draws * BYTES_PER_VALUE / 1e9
    max_n_prods = max(
        (int(e['inflows_df']['Substance_main_parent'].nunique()) for e, _ in structures),
        default=1,
    )

    # Decide full in-RAM vs. streaming product-collapsed in-RAM (never disk memmap!).
    use_streaming = False
    compact_meta: list[tuple[pd.DataFrame, dict[tuple, int]]] = []
    compact_total_rows = total_rows

    if collapse_products is True:
        use_streaming = True
    elif collapse_products is None and (full_result_gb + OVERHEAD_GB > eff_budget) and max_n_prods > 1:
        use_streaming = True

    if use_streaming:
        for _, structure in structures:
            ck, clookup = _collapsed_year_keys(structure.result_keys)
            compact_meta.append((ck, clookup))
        compact_total_rows = sum(len(ck) for ck, _ in compact_meta)
        compact_gb = compact_total_rows * draws * BYTES_PER_VALUE / 1e9
        # Only stay in streaming mode if it fits strictly inside safe RAM!
        if compact_gb + OVERHEAD_GB > eff_budget:
            # Raise a crystal-clear MemoryBudgetExceeded before allocating anything!
            plan(compact_total_rows, draws, budget_gb, chunk or 0)
        if not quiet:
            print(
                f'Memory    : full per-product array would need {full_result_gb:.2f} GB '
                f'(> {eff_budget:.2f} GB safe RAM budget); switching to zero-paging in-RAM '
                f'streaming mode ({compact_gb:.2f} GB collapsed across {max_n_prods} products; '
                f'all {total_rows:,} exact per-product rows preserved in summary)'
            )
        values = np.zeros((compact_total_rows, draws), dtype=np.float64)
        spare_gb = max(0.15, eff_budget - (compact_gb + OVERHEAD_GB))
    else:
        block, how = plan(total_rows, draws, budget_gb, chunk or 0)
        if not quiet:
            print(f'Memory    : {full_result_gb:.2f} GB result, {how}')
        values = np.zeros((total_rows, draws), dtype=np.float64)
        spare_gb = max(0.15, eff_budget - (full_result_gb + OVERHEAD_GB))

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
    keep_all_years_tcs = total_tc_bytes <= max(0.15 * eff_budget * 1e9, 1e8)

    written = 0
    sampled_tcs = pd.DataFrame()
    sampled_values = np.empty((0, draws), dtype=np.float64)
    tc_year = ''
    multi_year = len(structures) > 1
    summary_parts: list[pd.DataFrame] = []
    sub_structure_cache: dict[tuple, Structure] = {}

    for yr_idx, (entry, structure) in enumerate(structures):
        year_label = '' if entry['Year'] is None else str(entry['Year'])
        tc_values, yr_report = sample(entry['tcs_df'], draws=draws,
                                      start=start, seed=seed, rule=rule)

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

        if not use_streaming:
            rows = len(structure.result_keys)
            inflow = entry['inflows_df']['Value'].to_numpy(dtype=float)[:, None]
            for offset in range(0, draws, block):
                width = min(block, draws - offset)
                target = values[written:written + rows, offset:offset + width]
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
        else:
            compact_keys, compact_lookup = compact_meta[yr_idx]
            c_rows = len(compact_keys)
            year_target = values[written:written + c_rows]
            # Size product batch so transient RAM stays comfortably <= min(0.6 GB, 0.45 * spare_gb).
            n_prods_yr = max(1, int(entry['inflows_df']['Substance_main_parent'].nunique()))
            rows_per_prod = max(1, len(structure.keys) // n_prods_yr)
            batch_cap_bytes = max(64e6, min(600e6, 0.45 * spare_gb * 1e9))
            prods_per_batch = max(1, int(batch_cap_bytes / max(1, rows_per_prod * draws * BYTES_PER_VALUE * 2)))
            batches = _partition_products(entry['inflows_df'], prods_per_batch)
            yr_shape = _shape_of(entry)

            for batch_prods in batches:
                sub_in = entry['inflows_df'][
                    entry['inflows_df']['Substance_main_parent'].astype(str).isin(batch_prods)
                ].reset_index(drop=True)
                sub_comp = entry['composition_df'][
                    entry['composition_df']['Layer 1'].astype(str).isin(batch_prods)
                ].reset_index(drop=True)
                sub_entry = {
                    'Year': entry['Year'],
                    'inflows_df': sub_in,
                    'composition_df': sub_comp,
                    'tcs_df': entry['tcs_df'],
                }
                cache_key = (yr_shape, tuple(batch_prods))
                sub_struct = sub_structure_cache.get(cache_key)
                if sub_struct is None:
                    sub_struct = Structure(sub_in, sub_comp, entry['tcs_df'])
                    sub_structure_cache[cache_key] = sub_struct
                else:
                    sub_struct = sub_struct.for_values(sub_comp)

                sub_rows = len(sub_struct.result_keys)
                sub_vals = np.zeros((sub_rows, draws), dtype=np.float64)
                sub_inflow_const = sub_in['Value'].to_numpy(dtype=float)[:, None]
                sub_block = chunk or int(min(
                    draws,
                    max(1_000, batch_cap_bytes / max(1, len(sub_struct.keys) * BYTES_PER_VALUE)),
                ))
                for offset in range(0, draws, sub_block):
                    width = min(sub_block, draws - offset)
                    per_draw_inflow, per_draw_shares = upstream_values(
                        upstream_draws, sub_entry, sub_struct, start + offset,
                        start + offset + width)
                    if per_draw_inflow is None:
                        per_draw_inflow = np.broadcast_to(
                            sub_inflow_const, (len(sub_in), width))
                    sub_struct.evaluate(
                        per_draw_inflow,
                        tc_values[:, offset:offset + width],
                        composition_values=per_draw_shares,
                        out=sub_vals[:, offset:offset + width],
                    )

                # Stream exact per-product summary rows right now before freeing `sub_vals`!
                sub_keys_yr = sub_struct.result_keys.copy()
                sub_keys_yr.insert(0, 'Year', year_label)
                summary_parts.append(summarise_block(sub_keys_yr, sub_vals))

                # Scatter-add exact per-draw totals into compact product-collapsed RAM array.
                target_idx = np.fromiter(
                    (
                        compact_lookup[(
                            r[0],
                            COLLAPSED_PRODUCT if str(r[1]) != '' else '',
                            r[2], r[3], r[4],
                        )]
                        for r in sub_struct.result_keys[KEY_COLUMNS].itertuples(index=False, name=None)
                    ),
                    dtype=np.intp,
                    count=sub_rows,
                )
                np.add.at(year_target, target_idx, sub_vals)
                del sub_vals

            written += c_rows

        tcs_by_year[year_label] = entry['tcs_df']
        if keep_all_years_tcs:
            tc_values_by_year[year_label] = tc_values
        sampled_tcs = entry['tcs_df']
        sampled_values = tc_values
        tc_year = year_label

    key_frames = []
    if use_streaming:
        for (entry, _), (ck, _) in zip(structures, compact_meta):
            keys = ck.copy()
            keys.insert(0, 'Year', '' if entry['Year'] is None else str(entry['Year']))
            key_frames.append(keys)
    else:
        for entry, structure in structures:
            keys = structure.result_keys.copy()
            keys.insert(0, 'Year', '' if entry['Year'] is None else str(entry['Year']))
            key_frames.append(keys)

    if not key_frames:
        raise ValueError(f'{data_folder} produced no years to solve.')

    summary_frame = (pd.concat(summary_parts, ignore_index=True)
                     if summary_parts else None)

    return MonteCarloRun(keys=pd.concat(key_frames, ignore_index=True),
                         values=values, report=agg_report,
                         tcs=sampled_tcs, tc_values=sampled_values,
                         case=data_folder, upstream=upstream_draws,
                         backing=None, tc_year=tc_year,
                         tcs_by_year=tcs_by_year,
                         tc_values_by_year=tc_values_by_year,
                         summary_frame=summary_frame,
                         collapsed_products=use_streaming)
