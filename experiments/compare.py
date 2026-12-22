"""Relaxed result comparison (EX-R), used next to the strict Phase 3 comparison (EX).

Strict (evaluation/run_dev_eval.compare): values must be identical after JSON serialisation, so
ROUND(AVG(x), 2) against an unrounded reference, or COUNT(...) (integer) against SUM(condition)
(MySQL DECIMAL, serialised as "5"), count as wrong although they answer the question.

Relaxed: the same column and row matching rules (column names ignored, extra model columns allowed,
row order only when the question asks for it), but numbers are compared as numbers and two numeric
values are equal when they agree to the coarser of their two precisions, i.e. one is the other
correctly rounded: 2752.51 matches 2752.508182 and 24.3 matches 24.3333, while 2752.6 does not
match 2752.508. Non-numeric values (text, dates, NULL) are still compared exactly.
"""

import itertools
import json
from decimal import Decimal, InvalidOperation


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, str):
        text = value.strip()
        if not text or text[0] not in "+-0123456789." or any(c not in "+-0123456789.eE" for c in text):
            return None
        try:
            return Decimal(text)
        except InvalidOperation:
            return None
    return None


def _decimals(d: Decimal) -> int:
    exp = d.normalize().as_tuple().exponent if d != 0 else 0
    return max(0, -exp) if isinstance(exp, int) else 0


def values_equal(model, reference) -> bool:
    m, r = _num(model), _num(reference)
    if m is None or r is None:
        return json.dumps(model) == json.dumps(reference)
    if m == r:
        return True
    places = min(_decimals(m), _decimals(r))
    tolerance = Decimal(5) * Decimal(10) ** (-(places + 1))
    return abs(m - r) <= tolerance + Decimal("1e-9")


def _rows_equal(model_rows, ref_rows, order_matters: bool) -> bool:
    if len(model_rows) != len(ref_rows):
        return False
    if order_matters:
        return all(all(values_equal(a, b) for a, b in zip(mr, rr)) for mr, rr in zip(model_rows, ref_rows))
    # unordered: greedy matching of each reference row to an unused equal model row
    unused = list(range(len(model_rows)))
    for rr in ref_rows:
        hit = next((i for i in unused if all(values_equal(a, b) for a, b in zip(model_rows[i], rr))), None)
        if hit is None:
            return False
        unused.remove(hit)
    return True


def compare_relaxed(model, reference, order_matters: bool) -> tuple[str, str]:
    """Return (verdict, detail) like run_dev_eval.compare, with numeric tolerance."""
    if model.truncated or reference.truncated:
        return "mismatch", "a result was truncated by the row cap; cannot compare"
    width = len(reference.columns)
    ref_rows = [tuple(row) for row in reference.rows]
    if len(model.columns) < width or len(model.rows) != len(ref_rows):
        return "mismatch", f"model {model.row_count} x {len(model.columns)} vs reference {reference.row_count} x {width}"
    for subset in itertools.permutations(range(len(model.columns)), width):
        model_rows = [tuple(row[i] for i in subset) for row in model.rows]
        if _rows_equal(model_rows, ref_rows, order_matters):
            return ("match" if len(model.columns) == width else "match_extra_columns"), "relaxed numeric match"
    return "mismatch", "no column assignment matches (relaxed)"
