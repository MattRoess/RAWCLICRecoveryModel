"""
src/sampling.py
===============

**Copyright notice:** Copyright © 2026 Empa, Matthias Roesslein

Drawing transfer coefficients from their asymmetric triangular ranges.

This module is the whole of the "what value does a coefficient take on draw i"
question. It does not touch the flow network; `src/monte_carlo.py` does that.

THE DISTRIBUTION
----------------
A coefficient is given as three numbers -- `value_min` (a), `value` (c, the
mode) and `value_max` (b) -- with a <= c <= b. The mode sits off-centre, which
is the point: expert judgement about a recovery yield is rarely symmetric.

The triangular density is

    f(x) = 2(x - a) / ((b - a)(c - a))     a <= x <  c
    f(x) = 2(b - x) / ((b - a)(b - c))     c <= x <= b

and its distribution function is

    F(x) = (x - a)^2 / ((b - a)(c - a))            a <= x <= c
    F(x) = 1 - (b - x)^2 / ((b - a)(b - c))        c <  x <= b

Sampling is by inverse transform: draw u uniform on [0, 1) and invert F. With
F(c) = (c - a) / (b - a),

    x = a + sqrt(u (b - a)(c - a))            u <  F(c)
    x = b - sqrt((1 - u)(b - a)(b - c))       u >= F(c)

Inverse transform is used rather than numpy's `Generator.triangular` because
this way the value of draw i depends only on u_i, so it survives chunking and
reordering -- see SEEDING below. The two are checked against each other, and
against scipy's independent implementation, in `test_sampling.py`.

BOUNDS OUTSIDE [0, 1]
---------------------
A transfer coefficient is a fraction of a resource, so it cannot be negative
and cannot exceed one. An elicited range that runs past either end is not an
error in the judgement, it is the judgement bumping into the physical limit:
"somewhere around 0.05, could be nothing at all" is naturally written as
-0.02 to 0.15.

So a bound outside [0, 1] is pulled back to the boundary rather than refused.
`clamp_bounds` does it, and says what it changed. Note the consequence: pulling
a to 0 makes the distribution steeper on that side, because the same probability
mass now sits in a narrower interval. That is the correct reading of a bound
that was never physically reachable.

Ordering is still enforced after clamping. a <= c <= b is not a range problem
that a boundary can fix -- a mode outside its own bounds means the three numbers
disagree about what they describe, and that is refused.

SEEDING
-------
Draw i of a given coefficient is the same number no matter how the run is
chunked, how many draws are asked for, or what order the table is in. Two
things make that true:

  * each coefficient gets its own stream, keyed by a stable hash of its
    identity -- not by its position in the file, which changes when a row is
    added; and
  * a chunk starting at draw `start` advances that stream by exactly `start`
    before drawing, rather than continuing from wherever the last chunk left
    off.

This is what lets two scenarios be compared: the same draw index means the same
underlying u in both, so the difference between them is the scenario and not
noise.

THE SUM-TO-1 CONSTRAINT
-----------------------
Coefficients are constrained in groups: everything a single resource can turn
into, across all the output flows it reaches (`RESOURCE` in
`src/mass_balance.py`). Sampling each member independently does not respect it.

A group is treated as constrained **only if its modes already sum to 1**. That
is deliberate. In a table with explicit loss flows every group sums to 1 and
every group is constrained. In a table without them a group sums to whatever it
sums to -- 0.25, say -- and forcing that to 1 would not conserve mass, it would
invent recovery fourfold. Sum-to-1 is a property a well-formed table has, not
one this module may impose on a table that lacks it.

See documentation/DESIGN_monte_carlo.md section 4 for the two ways to enforce
it and what each costs.
"""
from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd

# A resource is where it comes from and what it becomes. Output_FlowID is
# absent on purpose: that is the axis a constrained group sums over. Imported
# rather than redefined so that the grouping the sampler constrains is the same
# one 01_check_inputs.py reports on.
from src.mass_balance import RESOURCE

# How close to 1 a group's modes must sum before it is treated as constrained.
# Loose enough for the rounding in a hand-written table, tight enough that a
# group summing to 0.99 by intent is not silently rescaled.
SUM_TOLERANCE = 1e-6

MIN_COLUMN = 'value_min'
MODE_COLUMN = 'value'
MAX_COLUMN = 'value_max'

# Optional column naming the row that absorbs the rounding in a constrained
# group -- normally the loss flow. See `enforce_sum_to_one`.
RESIDUAL_COLUMN = 'is_residual'

# Plain-English marker written into `value_min` and `value_max` on
# `is_residual = 1` rows in Excel workbooks so non-coders never see confusing
# empty white cells. Parsed identically to blank (derived as `1 - sum(others)`).
AUTO_BOUND_LABEL = 'auto (1 - others)'


def is_auto_bound(value) -> bool:
    """True for blank cells or plain-English auto-derived markers like 'auto (1 - others)'."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return True
    text = str(value).strip().lower()
    return text == '' or text.startswith('auto')

# How close a stated range has to sit to the one the constraint already implies
# before it counts as the same number rather than a second opinion. The bounds
# are written to two or three decimals, so this is loose on purpose.
SAME_AS_IMPLIED = 5e-3


def implied(low, mode, high, others):
    """
    What the sum-to-1 constraint alone says about one row, given the rest.

    Reversed at the ends: the row is largest when the others are smallest. Used
    both to report what a derived row would be and to recognise a range that
    merely restates the others -- filling that in counts one measurement twice,
    so the target becomes f(x)*f(x) rather than f(x).

    Lives here rather than in the tool that first needed it, so the validator
    and tools/tc_worklist.py cannot drift apart about what "already implied"
    means.
    """
    return (1.0 - high[others].sum(),
            1.0 - mode[others].sum(),
            1.0 - low[others].sum())


class SamplingError(ValueError):
    """Raised when a coefficient's three numbers cannot describe a distribution."""


def numeric_bounds(tcs: pd.DataFrame) -> pd.DataFrame:
    """
    Read the three columns as numbers, treating a blank bound as "no spread".

    A row derived as the residual of its group carries no range of its own --
    its spread follows from the rows it is derived from, so writing one would be
    asserting something twice. Blank therefore means "this value exactly", and
    the row becomes a point mass rather than an error.
    """
    tcs = tcs.copy()
    tcs[MODE_COLUMN] = pd.to_numeric(tcs[MODE_COLUMN], errors='coerce')
    for column in (MIN_COLUMN, MAX_COLUMN):
        if column in tcs.columns:
            tcs[column] = pd.to_numeric(
                tcs[column].astype(str).str.strip().replace('', None),
                errors='coerce').fillna(tcs[MODE_COLUMN])
    return tcs


def clamp_bounds(tcs: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """
    Pull every bound into [0, 1], and report what moved.

    A coefficient is a fraction, so a bound outside [0, 1] names a value the
    quantity cannot take. Clamping is the documented behaviour, not a silent
    repair, so the second return value lists every change in full.

    Returns:
        The table with bounds clamped, and one line per row that changed.
    """
    if MIN_COLUMN not in tcs.columns or MAX_COLUMN not in tcs.columns:
        return tcs, []

    tcs = numeric_bounds(tcs)
    notes: list[str] = []

    for column in (MIN_COLUMN, MODE_COLUMN, MAX_COLUMN):
        original = tcs[column].astype(float)
        clamped = original.clip(0.0, 1.0)
        for position in np.flatnonzero((original != clamped).to_numpy()):
            row = tcs.iloc[position]
            notes.append(
                f"{row['Input_FlowID']} {row['Input_layer_key']} -> "
                f"{row['Output_FlowID']} {row['TC_target_key']}: "
                f"{column} {original.iloc[position]:g} -> {clamped.iloc[position]:g}")
        tcs[column] = clamped

    return tcs, notes


def check_ordering(tcs: pd.DataFrame) -> None:
    """
    Refuse a row whose three numbers do not satisfy min <= mode <= max.

    Clamping cannot fix this. A mode above its own maximum is not a bound that
    overshot a physical limit, it is three numbers that disagree about what they
    describe, and guessing which one is wrong would be inventing data.
    """
    if MIN_COLUMN not in tcs.columns or MAX_COLUMN not in tcs.columns:
        return

    low = tcs[MIN_COLUMN].astype(float)
    mode = tcs[MODE_COLUMN].astype(float)
    high = tcs[MAX_COLUMN].astype(float)
    broken = tcs[(low > mode) | (mode > high)]
    if len(broken):
        lines = [f"  {row['Input_FlowID']} {row['Input_layer_key']} -> "
                 f"{row['Output_FlowID']} {row['TC_target_key']}: "
                 f"min {row[MIN_COLUMN]:g}, mode {row[MODE_COLUMN]:g}, max {row[MAX_COLUMN]:g}"
                 for _, row in broken.iterrows()]
        # THESE NUMBERS MAY APPEAR IN NO SHEET AT ALL. A case that improves over
        # time is solved at one table per year, each a mix of the TCs sheet and
        # the TCs_improved one, so a blend can be invalid where both ends are
        # fine -- a min and a max the wrong way round in one sheet does it. The
        # old message said "correct the three numbers in TCs.csv", which named a
        # file such a case does not have, printed numbers nobody had typed, and
        # left the reader hunting for something that was not there.
        raise SamplingError(
            f'{len(broken)} transfer coefficient(s) do not satisfy '
            f'min <= mode <= max, after bounds were clamped into [0, 1]:\n'
            + '\n'.join(lines)
            + '\n\nThese three numbers are what the model was handed. Where a '
              'case improves over time they are BLENDED -- each year is a mix '
              'of the TCs sheet and the TCs_improved one -- so they may appear '
              'in neither sheet as written. The fault is still in one of those '
              'sheets: blending interpolates min, mode and max together and '
              'cannot put them out of order on its own.\nRun '
              '01_check_inputs.py: it prints both sheets\' own numbers for '
              'each row it faults, and the first year that goes bad.')


def is_residual_mask(tcs: pd.DataFrame) -> np.ndarray:
    """
    Safe boolean mask for `is_residual` across string/numeric/boolean cells.

    Unlike `Series.astype(bool)` (which turns `'FALSE'` and `'0'` into True),
    this parses `'FALSE'`, `'0'`, `0`, `''`, and `False` as False, and `'1'`,
    `'1.0'`, `'TRUE'`, `'true'`, `True`, and `1` as True.
    """
    if RESIDUAL_COLUMN not in tcs.columns:
        return np.zeros(len(tcs), dtype=bool)
    from src.recovery_db import is_truthy_flag
    return np.fromiter(
        (is_truthy_flag(v) for v in tcs[RESIDUAL_COLUMN]),
        dtype=bool,
        count=len(tcs),
    )


def check_residual_bounds(tcs: pd.DataFrame) -> None:
    """
    Refuse a range written on a row that is derived rather than measured.

    A row marked `is_residual` is overwritten with 1 - the rest of its group on
    every draw, so a spread typed on it has no effect at all. The run used to
    read those two numbers and discard them without a word, which is worse than
    refusing them: nothing told you a measurement had been dropped.

    A bound EQUAL to the mode is not a range -- that is what a blank becomes
    once `numeric_bounds` has run -- so only a genuine spread is refused, and a
    table that has already been through that step reads the same as a raw one.
    """
    if RESIDUAL_COLUMN not in tcs.columns:
        return
    if MIN_COLUMN not in tcs.columns or MAX_COLUMN not in tcs.columns:
        return

    tcs = numeric_bounds(tcs)
    residual = is_residual_mask(tcs)
    mode = tcs[MODE_COLUMN].to_numpy(dtype=np.float64)
    spread = ((tcs[MIN_COLUMN].to_numpy(dtype=np.float64) < mode)
              | (tcs[MAX_COLUMN].to_numpy(dtype=np.float64) > mode))

    offending = tcs[residual & spread]
    if not len(offending):
        return

    lines = [f"  {row['Input_FlowID']} {row['Input_layer_key']} -> "
             f"{row['Output_FlowID']} {row['TC_target_key']}: "
             f"min {row[MIN_COLUMN]:g}, mode {row[MODE_COLUMN]:g}, "
             f"max {row[MAX_COLUMN]:g}"
             for _, row in offending.iterrows()]
    raise SamplingError(
        f'{len(offending)} row(s) marked {RESIDUAL_COLUMN} carry a range of '
        f'their own:\n' + '\n'.join(lines)
        + f'\n\nA {RESIDUAL_COLUMN} row is computed as 1 - the rest of its '
        f'group on every\ndraw, so this range would be discarded rather than '
        f'used. Either clear\n{MIN_COLUMN} and {MAX_COLUMN} (or write '
        f'"{AUTO_BOUND_LABEL}") to let the row be\nderived, or clear '
        f'{RESIDUAL_COLUMN} and let it be sampled from its own measurement '
        f'like any\nother row. See documentation/CASES.md.')


def _explicit_non_residual_mask(tcs: pd.DataFrame) -> np.ndarray:
    """
    True for rows where the author EXPLICITLY opted out of residual derivation
    by writing `0`, `FALSE`, or `no` in `is_residual` (meaning two independent
    measurements that should be conditioned rather than auto-complemented).
    Blank cells or an absent column return False.
    """
    if RESIDUAL_COLUMN not in tcs.columns:
        return np.zeros(len(tcs), dtype=bool)
    out = np.zeros(len(tcs), dtype=bool)
    for i, val in enumerate(tcs[RESIDUAL_COLUMN]):
        if val is None or (isinstance(val, float) and np.isnan(val)):
            continue
        if isinstance(val, bool):
            if not val:
                out[i] = True
            continue
        if isinstance(val, (int, float)):
            if float(val) == 0.0:
                out[i] = True
            continue
        text = str(val).strip().lower()
        if text in ('0', '0.0', 'false', 'no', 'n'):
            out[i] = True
    return out


def detect_mirror_residuals(
    tcs: pd.DataFrame,
    groups: dict[tuple, np.ndarray] | None = None,
    *,
    tol: float = 1e-6,
) -> tuple[np.ndarray, list[str]]:
    """
    Detect constrained 2-uncertain-row mirror splits where a user filled in
    mirror `[min, mode, max]` bounds on both outputs without setting
    `is_residual = 1` (and without explicitly opting out via `is_residual = 0`
    or `FALSE`).

    Example: recovery `[0.85, 0.90, 0.95]` + slag `[0.05, 0.10, 0.15]` with
    `is_residual` left blank. Without complement handling, conditioning would
    multiply the two mirror densities (`f(x)^2`), artificially narrowing the
    uncertainty interval. Returning the loss/complement row as an automatic
    residual preserves the exact triangular marginal on both rows without
    double-counting and stays 100% row-order invariant.
    """
    n = len(tcs)
    auto_res = np.zeros(n, dtype=bool)
    notes: list[str] = []
    if n == 0 or MIN_COLUMN not in tcs.columns or MAX_COLUMN not in tcs.columns:
        return auto_res, notes

    num = numeric_bounds(tcs)
    low = num[MIN_COLUMN].to_numpy(dtype=np.float64)
    mode = num[MODE_COLUMN].to_numpy(dtype=np.float64)
    high = num[MAX_COLUMN].to_numpy(dtype=np.float64)
    if groups is None:
        groups = constrained_groups(num)

    explicit_res = is_residual_mask(tcs)
    explicit_opt_out = _explicit_non_residual_mask(tcs)

    def _loss_score(idx: int) -> tuple[int, float, str]:
        """Higher score = better candidate to act as the derived complement."""
        row = tcs.iloc[idx]
        tc_t = str(row.get('tc_type', '')).strip().lower()
        out_f = str(row.get('Output_FlowID', '')).strip().lower()
        is_loss = int(
            tc_t == 'loss'
            or any(tok in out_f for tok in ('loss', 'slag', 'dross', 'dust', 'landfill', 'waste', 'residue'))
        )
        # Prefer loss flows first, then smaller mode, then canonical identity for tie-break.
        return (is_loss, -float(mode[idx]), _row_identity(row))

    for gkey, members in groups.items():
        if explicit_res[members].any():
            continue
        spread = high[members] - low[members]
        active_rel = np.flatnonzero(spread > 1e-12)
        if len(active_rel) != 2:
            continue
        a, b = int(members[active_rel[0]]), int(members[active_rel[1]])
        if explicit_opt_out[a] or explicit_opt_out[b]:
            continue
        fixed_rel = np.flatnonzero(spread <= 1e-12)
        fixed_sum = float(mode[members[fixed_rel]].sum()) if len(fixed_rel) else 0.0
        rem = 1.0 - fixed_sum
        if (abs(low[b] - (rem - high[a])) <= tol
                and abs(mode[b] - (rem - mode[a])) <= tol
                and abs(high[b] - (rem - low[a])) <= tol):
            chosen = a if _loss_score(a) >= _loss_score(b) else b
            kept = b if chosen == a else a
            auto_res[chosen] = True
            notes.append(
                f"{tcs.iloc[chosen]['Input_FlowID']} {tcs.iloc[chosen]['TC_target_key']}: "
                f"{tcs.iloc[chosen]['Output_FlowID']} derived as 1 - {tcs.iloc[kept]['Output_FlowID']}"
            )
    return auto_res, notes


def triangular_quantile(low, mode, high, u):
    """
    The inverse distribution function of the triangular distribution.

    Vectorised and shape-broadcasting: `low`, `mode` and `high` are per
    coefficient, `u` is per (coefficient, draw).

    Args:
        low:  a, the smallest value the coefficient can take
        mode: c, the most likely value
        high: b, the largest value
        u:    uniform variates on [0, 1)

    Returns:
        Values distributed Triangular(a, c, b), the same shape as `u`.
    """
    low = np.asarray(low, dtype=np.float64)
    mode = np.asarray(mode, dtype=np.float64)
    high = np.asarray(high, dtype=np.float64)
    u = np.asarray(u, dtype=np.float64)

    width = high - low
    # A zero-width range is a point mass, not a distribution. Guard the division
    # rather than special-casing afterwards, so the branch arithmetic below
    # never sees a divide by zero and never produces a NaN to clean up.
    safe_width = np.where(width > 0, width, 1.0)
    split = (mode - low) / safe_width          # F(c), the share of mass below the mode

    lower = low + np.sqrt(u * width * (mode - low))
    upper = high - np.sqrt((1.0 - u) * width * (high - mode))

    drawn = np.where(u < split, lower, upper)
    return np.where(width > 0, drawn, np.broadcast_to(low, np.shape(drawn)))


def _row_identity(row: pd.Series) -> str:
    """Canonical string identity for one coefficient row (order-independent)."""
    return '|'.join(str(row[column]) for column in
                    ('Input_FlowID', 'Input_layer', 'Input_layer_key',
                     'Output_FlowID', 'TC_target_layer', 'TC_target_key'))


def _blake_words(text: str) -> tuple[int, int, int, int]:
    """Stable 128-bit cryptographic hash split into four uint32 entropy words."""
    digest = hashlib.blake2b(text.encode('utf-8'), digest_size=16).digest()
    return (
        int.from_bytes(digest[0:4], 'big'),
        int.from_bytes(digest[4:8], 'big'),
        int.from_bytes(digest[8:12], 'big'),
        int.from_bytes(digest[12:16], 'big'),
    )


def _stream_key(row: pd.Series) -> int:
    """
    A stable 64-bit hash for one coefficient's own random stream.

    Built from the identity of the coefficient -- which resource, moving from
    where to where -- so that adding, removing or reordering rows in TCs.csv
    does not change the draws for any other row.

    Python's built-in hash() is deliberately not used: it is randomised per
    process, so it would give different numbers on every run.
    """
    digest = hashlib.blake2b(_row_identity(row).encode('utf-8'), digest_size=8).digest()
    return int.from_bytes(digest, 'big')


def uniforms(tcs: pd.DataFrame, draws: int, start: int = 0, seed: int = 0,
             scope: str = '') -> np.ndarray:
    """
    Uniform variates, one row per coefficient and one column per draw.

    Uses `numpy.random.PCG64DXSM` seeded via `SeedSequence` from deterministic
    128-bit BLAKE2b keys. Each coefficient draws from its own cryptographically
    separated stream, advanced to `start`, so that draw i is the same value
    whatever chunk it arrives in or how rows are ordered.

    EPISTEMIC VS ALEATORY STREAM SCOPING (`scope`):
      * Default `scope=''` shares process-coefficient streams across cases with
        identical `(Input_FlowID, ..., Output_FlowID, TC_target_key)` — the
        right model for **epistemic** (shared industrial-process) uncertainty,
        preventing false 1/sqrt(N) collapse when combining studies.
      * Pass `scope=<case>` for genuinely independent **aleatory** streams.

    Args:
        tcs:   the coefficient table, one row per coefficient
        draws: how many draws this chunk covers
        start: index of the first draw in this chunk
        seed:  shifts every stream together, for a genuinely independent repeat
        scope: optional stream-namespace prefix ('' = shared epistemic stream)

    Returns:
        Array of shape (len(tcs), draws), values on [0, 1).
    """
    out = np.empty((len(tcs), draws), dtype=np.float64)
    seed_u64 = int(seed) & 0xFFFFFFFFFFFFFFFF
    scope_prefix = f'{scope}::' if scope else ''
    for position, (_, row) in enumerate(tcs.iterrows()):
        words = _blake_words(f'{scope_prefix}{_row_identity(row)}')
        ss = np.random.SeedSequence([seed_u64, *words])
        bit_generator = np.random.PCG64DXSM(ss)
        if start:
            # Advance rather than generate-and-discard: same result, but O(1)
            # instead of O(start), which matters when start is 190,000.
            bit_generator = bit_generator.advance(start)
        out[position] = np.random.Generator(bit_generator).random(draws)
    return out


def constrained_groups(tcs: pd.DataFrame) -> dict[tuple, np.ndarray]:
    """
    Which coefficients must sum to 1 together, by row position.

    A group is everything one resource turns into, across the output flows it
    reaches. It is included **only if its modes already sum to 1** -- a table
    without explicit loss flows has groups summing to well under 1, and forcing
    those to 1 would invent recovery rather than conserve mass.

    Returns:
        {group key: array of row positions}, only for constrained groups.
    """
    positions = np.arange(len(tcs))
    groups: dict[tuple, np.ndarray] = {}
    for key, index in tcs.groupby(RESOURCE, sort=False).indices.items():
        members = positions[index] if index.dtype != np.intp else index
        if abs(float(tcs.iloc[members][MODE_COLUMN].sum()) - 1.0) <= SUM_TOLERANCE:
            groups[key] = np.asarray(members)
    return groups


def group_consistency(tcs: pd.DataFrame) -> pd.DataFrame:
    """
    Whether each constrained group's measured ranges agree with summing to 1.

    The modes of a constrained group sum to 1 by definition -- that is what
    makes it constrained. The MEANS need not. A triangular's mean is
    (min + mode + max) / 3, so a range whose mode sits off centre has a mean
    away from its mode, and a group of such rows lands somewhere other than 1
    when its rows are drawn independently.

    That gap is what forces the constraint to move the answer away from the
    numbers that were typed in, and it is reported here as `offset`: how many
    standard deviations of the independent sum separate 1 from where that sum
    actually lands. Near zero means the ranges already agree with the
    constraint and enforcing it changes almost nothing. Large means the
    measured distributions and sum-to-1 are pulling in different directions,
    and whichever rule is applied will have to override something.

    Rows with no range of their own -- the residuals -- are point masses, so
    they add their mode and no spread. The offset therefore measures exactly
    the skew of the rows that DO carry a measurement.

    Returns:
        One row per constrained group: its members, the sums, and the offset.
        Empty when nothing is constrained.
    """
    if MIN_COLUMN not in tcs.columns or MAX_COLUMN not in tcs.columns:
        return pd.DataFrame()

    tcs = numeric_bounds(tcs)
    low = tcs[MIN_COLUMN].to_numpy(dtype=np.float64)
    mode = tcs[MODE_COLUMN].to_numpy(dtype=np.float64)
    high = tcs[MAX_COLUMN].to_numpy(dtype=np.float64)

    # Closed form, so this costs nothing next to sampling the table.
    mean = (low + mode + high) / 3.0
    variance = (low ** 2 + mode ** 2 + high ** 2
                - low * mode - low * high - mode * high) / 18.0

    rows = []
    for key, members in constrained_groups(tcs).items():
        spread = float(np.sqrt(variance[members].sum()))
        sum_mean = float(mean[members].sum())
        rows.append({
            **dict(zip(RESOURCE, key)),
            'rows': len(members),
            'sum_mode': float(mode[members].sum()),
            'sum_mean': sum_mean,
            'sd': spread,
            # A group with no spread at all sits exactly where its modes put
            # it, so there is nothing for the constraint to move.
            'offset': 0.0 if spread == 0 else (sum_mean - 1.0) / spread,
        })
    return pd.DataFrame(rows)


# How many bins the variance share is estimated over. Enough that the shape of
# E[Y|X] is followed, few enough that each bin holds a stable mean: at 50,000
# draws this is a thousand per bin.
CONDITIONAL_BINS = 50


def _varies(values: np.ndarray) -> bool:
    """
    Whether a column has any spread worth dividing by.

    Not `var() > 0`. A thousand copies of 0.4 come back with a variance of
    3e-33 rather than zero -- the mean is accumulated in floating point -- so a
    test against zero passes a constant through and the share it produces is
    whatever that dust divides into. Judged against the values' own scale
    instead.
    """
    scale = max(abs(float(values.mean())), 1.0)
    return float(values.std()) > 1e-12 * scale


def variance_share(coefficient: np.ndarray, result: np.ndarray,
                   bins: int = CONDITIONAL_BINS) -> float:
    """
    The fraction of the result's variance this one coefficient accounts for.

    The first-order Sobol index, `Var(E[Y|X]) / Var(Y)`, which is exactly the
    share of the spread that would disappear if this coefficient were known
    exactly. That is the question a measurement answers, and it is not the same
    question as `|Spearman|`: a coefficient can track the answer closely and
    still be worth nothing to pin down, because its own range is already narrow.

    Estimated from ONE sample rather than by re-running: sort the draws by the
    coefficient, cut them into equal bins, and take the variance of the bin
    means. No extra solving, so it costs nothing beside the run that produced
    the draws.

    THE NOISE CORRECTION IS NOT OPTIONAL. Each bin mean carries sampling noise
    of `within-bin variance / bin size`, and the variance of the means picks
    that up whether or not the coefficient does anything. Left in, an input the
    result does not depend on scores a small positive number and looks worth
    measuring. Subtracted, it scores zero -- which `test_an_input_that_does
    _nothing_scores_zero` is there to hold.

    Returns 0.0 rather than a fraction when either side has no spread: a fixed
    coefficient explains nothing, and a fixed result has nothing to explain.
    """
    coefficient = np.asarray(coefficient, dtype=np.float64)
    result = np.asarray(result, dtype=np.float64)
    total = float(result.var())
    if not (_varies(coefficient) and _varies(result)) or len(result) < bins * 2:
        return 0.0

    order = np.argsort(coefficient, kind='stable')
    grouped = result[order]
    # Trim to a whole number of bins so every bin is the same size, which is
    # what lets the noise term be a single number rather than one per bin.
    per_bin = len(grouped) // bins
    grouped = grouped[:per_bin * bins].reshape(bins, per_bin)

    means = grouped.mean(axis=1)
    within = float(grouped.var(axis=1).mean())
    explained = float(means.var()) - within / per_bin
    return max(0.0, explained / total)


def triangular_density(low, mode, high, x):
    """
    The triangular pdf, vectorised, and zero outside [low, high].

    A degenerate row -- low == high -- has no density to speak of, so it
    returns zero everywhere and the caller must not use it as the derived row.
    """
    low = np.asarray(low, dtype=np.float64)
    mode = np.asarray(mode, dtype=np.float64)
    high = np.asarray(high, dtype=np.float64)
    x = np.asarray(x, dtype=np.float64)

    width = high - low
    out = np.zeros_like(x)
    if np.all(width <= 0):
        return out

    rising = (x >= low) & (x <= mode) & (mode > low)
    falling = (x >= mode) & (x <= high) & (high > mode)
    with np.errstate(divide='ignore', invalid='ignore'):
        out = np.where(rising, 2 * (x - low) / (width * (mode - low)), out)
        out = np.where(falling, 2 * (high - x) / (width * (high - mode)), out)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


def condition_on_sum(values: np.ndarray, groups: dict[tuple, np.ndarray],
                     low: np.ndarray, mode: np.ndarray, high: np.ndarray,
                     seed: int = 0,
                     labels: list[str] | None = None,
                     *,
                     start: int = 0,
                     row_keys: list[str] | None = None,
                     scope: str = '') -> tuple[np.ndarray, dict]:
    """
    Enforce sum-to-1 by exact conditional rejection sampling, keeping every
    row's own measurement with zero resampling duplicates and zero SIR bias.

    The target density for a constrained group summing to 1 is the product of
    every row's own triangular density restricted to the simplex sum(x) = 1:

        pi(x_{-d}) proportional to prod_{j != d} f_j(x_j) * f_d(1 - sum_{j != d} x_j)

    Because the widest member d has exact analytical peak density
    M_d = 2 / (high_d - low_d), exact von Neumann acceptance-rejection draws
    from the proposal prod_{j != d} f_j with acceptance probability
    p_acc = f_d(1 - sum_{j != d} x_j) / M_d in [0, 1] produce **exact i.i.d.**
    draws from the true conditional distribution:
      * 0% resampling duplicate runs (vs up to 33% under SIR systematic resampling),
      * ~0 lag-1 autocorrelation across draw indices,
      * 100% effective sample size on the returned draws,
      * zero O(1/N) SIR self-normalized bias,
      * 100% row-order invariance via per-group `PCG64DXSM` streams and
        canonical member ordering.

    `worst_ess` and `worst_acceptance_rate` report the lowest exact acceptance
    efficiency across all conditioned groups, flagging contradictory ranges
    cleanly (and raising `SamplingError` when no combination can sum to 1).
    """
    values = values.copy()
    draws = values.shape[1]
    if draws == 0:
        return values, {'conditioned': 0, 'worst_ess': 1.0, 'worst_acceptance_rate': 1.0}

    seed_u64 = int(seed) & 0xFFFFFFFFFFFFFFFF
    start_u64 = int(start) & 0xFFFFFFFFFFFFFFFF
    acceptance_rates: list[float] = []
    max_batch = 2_000_000
    max_proposals = max(5_000_000, draws * 200)

    for group_key, raw_members in groups.items():
        # Order members canonically so tie-breaking on `argmax(spread)` and
        # refill stream ordering are 100% invariant to table row permutations.
        if row_keys is not None:
            order = sorted(range(len(raw_members)), key=lambda i: row_keys[int(raw_members[i])])
        else:
            order = sorted(
                range(len(raw_members)),
                key=lambda i: (
                    float(low[int(raw_members[i])]),
                    float(mode[int(raw_members[i])]),
                    float(high[int(raw_members[i])]),
                    i,
                ),
            )
        members = np.asarray([int(raw_members[i]) for i in order], dtype=int)

        low_g = low[members]
        mode_g = mode[members]
        high_g = high[members]
        spread = high_g - low_g
        free = int(np.count_nonzero(spread > 0))
        if free == 0:
            continue          # every row is a point mass; nothing to condition

        if free == 1:
            named = ('\n'.join(f'    {labels[position]}' for position in members)
                     if labels else '')
            raise SamplingError(
                'A constrained group has only one row with a range of its '
                'own:\n' + named
                + f'\n\nThe others are single numbers, so summing to 1 fixes '
                f'that row exactly and\nevery draw would come out the same, '
                f'discarding the range written for it.\n\n'
                f'Either mark the fixed row {RESIDUAL_COLUMN}, which says '
                f'plainly that it is\nderived -- the answer is then the one '
                f'this group can support -- or give the\nother rows ranges of '
                f'their own.')

        if float(low_g.sum()) > 1.0 + 1e-12 or float(high_g.sum()) < 1.0 - 1e-12:
            raise SamplingError(
                'A constrained group has no draw with any weight at all: no '
                'combination of\nthe measured ranges can sum to 1. The ranges in '
                'that group contradict\neach other -- see the SUM TO 1 section of '
                '01_check_inputs.py.')

        # Widest row has the flattest density, maximising rejection efficiency.
        derived = int(np.argmax(spread))
        others = np.array([i for i in range(len(members)) if i != derived], dtype=int)

        low_d, mode_d, high_d = float(low_g[derived]), float(mode_g[derived]), float(high_g[derived])
        max_density = 2.0 / float(spread[derived])
        low_o = low_g[others][:, None]
        mode_o = mode_g[others][:, None]
        high_o = high_g[others][:, None]

        # Independent, row-order-invariant PCG64DXSM stream for this group.
        g_id = (
            f'{scope}::cond::' + '|'.join(str(x) for x in group_key)
            + '::' + ('|'.join(row_keys[m] for m in members) if row_keys is not None else str(len(members)))
        )
        g_words = _blake_words(g_id)
        rng = np.random.Generator(np.random.PCG64DXSM(
            np.random.SeedSequence([seed_u64, start_u64, *g_words, 0x5EED_C0FFEE])
        ))

        accepted = np.empty((len(members), draws), dtype=np.float64)
        filled = 0
        total_proposed = 0
        total_accepted = 0

        # Batch 0: test the initial i.i.d. draws already supplied in `values[members]`.
        block0 = values[members]
        forced0 = 1.0 - block0[others].sum(axis=0)
        dens0 = triangular_density(low_d, mode_d, high_d, forced0)
        p_acc0 = np.clip(dens0 / max_density, 0.0, 1.0)
        keep0 = rng.random(draws) < p_acc0
        n0 = int(keep0.sum())
        total_proposed += draws
        total_accepted += n0
        if n0 > 0:
            accepted[others, :n0] = block0[others][:, keep0]
            accepted[derived, :n0] = forced0[keep0]
            filled = n0

        # Vectorised exact rejection refills until all `draws` slots are filled.
        while filled < draws:
            remaining = draws - filled
            est_rate = (total_accepted / total_proposed) if total_accepted > 0 else 0.05
            batch = min(max_batch, max(remaining, int(np.ceil(remaining / max(est_rate, 0.005) * 1.25))))
            if total_proposed + batch > max_proposals:
                batch = max_proposals - total_proposed
                if batch <= 0:
                    raise SamplingError(
                        'A constrained group has no draw with any weight at all: '
                        'no combination of\nthe measured ranges can sum to 1 (or '
                        'overlap is below 1e-5). The ranges in\nthat group '
                        'contradict each other -- see the SUM TO 1 section of '
                        '01_check_inputs.py.')

            u_prop = rng.random((len(others), batch))
            x_others = triangular_quantile(low_o, mode_o, high_o, u_prop)
            forced = 1.0 - x_others.sum(axis=0)
            dens = triangular_density(low_d, mode_d, high_d, forced)
            p_acc = np.clip(dens / max_density, 0.0, 1.0)
            keep = rng.random(batch) < p_acc
            n_keep = int(keep.sum())
            total_proposed += batch
            total_accepted += n_keep
            if n_keep > 0:
                idx = np.flatnonzero(keep)
                take = min(remaining, n_keep)
                sel = idx[:take]
                accepted[others, filled:filled + take] = x_others[:, sel]
                accepted[derived, filled:filled + take] = forced[sel]
                filled += take

        values[members] = accepted
        acceptance_rates.append(total_accepted / total_proposed)

    worst_acc = min(acceptance_rates) if acceptance_rates else 1.0
    return values, {
        'conditioned': len(acceptance_rates),
        'worst_ess': worst_acc,
        'worst_acceptance_rate': worst_acc,
    }


def enforce_sum_to_one(values: np.ndarray, groups: dict[tuple, np.ndarray],
                       residual: np.ndarray | None = None) -> tuple[np.ndarray, int]:
    """
    Make each constrained group sum to exactly 1 on every draw.

    Two ways, per documentation/DESIGN_monte_carlo.md section 4:

    * **Residual** -- when the group names one row as the residual, the others
      keep the values they were drawn with and the residual takes 1 - their
      sum. This is the right causal direction where the residual is a loss
      flow: loss is whatever was not recovered, and it is the term with the
      weakest independent data. It leaves the marginals of the coefficients
      that *do* have data undistorted.

    * **Normalise** -- otherwise, divide the group by its own sum. This always
      works and needs nothing added to the table, at the cost of shifting every
      marginal off the triangular it was drawn from.

    A residual coming out negative means the sampled recovery fractions summed
    past 1, which is physically impossible and says the input ranges are wrong.
    It is counted and returned, never silently clipped.

    Args:
        values:   (n_coefficients, n_draws), as drawn
        groups:   from `constrained_groups`
        residual: boolean per row, True for a row that absorbs the remainder

    Returns:
        The corrected values, and how many (group, draw) pairs went negative.
    """
    values = values.copy()
    negatives = 0

    for members in groups.values():
        block = values[members]

        if residual is not None and residual[members].any():
            which = np.flatnonzero(residual[members])
            if len(which) > 1:
                raise SamplingError(
                    f'A constrained group names {len(which)} residual rows; '
                    f'at most one row per group may carry {RESIDUAL_COLUMN}.')
            others = np.setdiff1d(np.arange(len(members)), which)
            remainder = 1.0 - block[others].sum(axis=0)
            negatives += int((remainder < 0).sum())
            block[which[0]] = remainder
        else:
            total = block.sum(axis=0)
            # A group whose draws all came out zero cannot be normalised. It can
            # only happen if every member has max 0, which the mode sum check
            # above already excludes, but dividing by it would poison the array
            # with NaN rather than failing loudly, so it is guarded.
            block = np.divide(block, total, out=np.zeros_like(block),
                              where=total > 0)

        values[members] = block

    return values, negatives


# How a constrained group with no `is_residual` row is made to sum to 1.
#
# 'condition' is the default and the one to use: it keeps every row's own
# measurement, which is what sum-to-1 means probabilistically. See
# `condition_on_sum`.
#
# 'normalise' divides the group by its own sum. It is kept for two reasons and
# no others: reproducing a result computed before conditioning existed, and
# getting a number out of a group whose ranges CONTRADICT each other, which
# conditioning refuses. Note what the second one means -- normalising a
# contradictory group does not resolve it, it hides it.
#
# Groups that name a residual row are unaffected either way.
SUM_RULES = ('normalise', 'condition')


def sample(tcs: pd.DataFrame, draws: int, start: int = 0, seed: int = 0,
           rule: str = 'condition', scope: str = '') -> tuple[np.ndarray, dict]:
    """
    Draw every transfer coefficient, respecting the sum-to-1 groups.

    This is the entry point; the functions above are its steps, kept separate
    so each can be checked against the mathematics on its own.

    Args:
        tcs:   coefficient table, with value_min / value / value_max
        draws: how many draws this chunk covers
        start: index of the first draw, for chunked runs
        seed:  shifts every stream together
        rule:  'condition' (exact conditional rejection) or 'normalise'
        scope: optional stream namespace ('' = shared epistemic process streams)

    Returns:
        (n_coefficients, draws) of sampled values, and a report describing what
        was clamped, which groups are constrained, and any negative residuals.
    """
    if MIN_COLUMN not in tcs.columns or MAX_COLUMN not in tcs.columns:
        # A deterministic table. Every draw is the mode, which is the honest
        # answer: a coefficient given as one number has no spread to sample.
        modes = tcs[MODE_COLUMN].to_numpy(dtype=np.float64)
        return np.repeat(modes[:, None], draws, axis=1), {
            'uncertain': False, 'clamped': [], 'groups': 0, 'negative_residuals': 0,
            'conditioned': 0, 'worst_ess': 1.0, 'worst_acceptance_rate': 1.0}

    check_residual_bounds(tcs)
    tcs, clamped = clamp_bounds(tcs)
    check_ordering(tcs)

    values = triangular_quantile(
        tcs[MIN_COLUMN].to_numpy(dtype=np.float64),
        tcs[MODE_COLUMN].to_numpy(dtype=np.float64),
        tcs[MAX_COLUMN].to_numpy(dtype=np.float64),
        uniforms(tcs, draws, start=start, seed=seed, scope=scope).T,
    ).T

    groups = constrained_groups(tcs)
    explicit_residual = is_residual_mask(tcs) if RESIDUAL_COLUMN in tcs.columns else np.zeros(len(tcs), dtype=bool)
    mirror_residual, mirror_notes = detect_mirror_residuals(tcs, groups)
    effective_residual = explicit_residual | mirror_residual

    # A group naming a residual row (or an auto-detected 2-way mirror split where
    # `is_residual` was left blank) is settled by exact complement `1 - sum(others)`,
    # preserving the exact triangular marginal without double-counting densities.
    conditioning: dict = {
        'conditioned': 0, 'worst_ess': 1.0, 'worst_acceptance_rate': 1.0,
        'auto_mirror_groups': len(mirror_notes),
    }
    if rule == 'condition':
        named = {key: members for key, members in groups.items()
                 if effective_residual[members].any()}
        free = {key: members for key, members in groups.items() if key not in named}
        values, negatives = enforce_sum_to_one(values, named, effective_residual)
        labels = [f"{row['Input_FlowID']} {row['Input_layer_key']} -> "
                  f"{row['Output_FlowID']} {row['TC_target_key']}: "
                  f"min {row[MIN_COLUMN]:g}, mode {row[MODE_COLUMN]:g}, "
                  f"max {row[MAX_COLUMN]:g}"
                  for _, row in tcs.iterrows()]
        row_keys = [_row_identity(row) for _, row in tcs.iterrows()]
        values, cond_stats = condition_on_sum(
            values, free,
            tcs[MIN_COLUMN].to_numpy(dtype=np.float64),
            tcs[MODE_COLUMN].to_numpy(dtype=np.float64),
            tcs[MAX_COLUMN].to_numpy(dtype=np.float64),
            seed=seed, labels=labels, start=start, row_keys=row_keys, scope=scope)
        conditioning.update(cond_stats)
    elif rule == 'normalise':
        values, negatives = enforce_sum_to_one(values, groups, explicit_residual)
    else:
        raise SamplingError(
            f'rule={rule!r} is not one of {", ".join(SUM_RULES)}.')

    return values, {
        'uncertain': True,
        'clamped': clamped,
        'groups': len(groups),
        'unconstrained': len(tcs.groupby(RESOURCE, sort=False)) - len(groups),
        'negative_residuals': negatives,
        **conditioning,
    }
