"""Leverage index lookup for a live at-bat.

The table is lake.agg_leverage_index, frozen into each bundle (bundle.py),
keyed the way dim_win_expectancy keys a state: half inning, inning capped
at 9, outs, base state as a 3-bit number (1B*4 + 2B*2 + 3B) and the batting
side's lead capped at +-5. Which at-bats post to X is decided on this
(account owner, 2026-10-03: post the high-leverage at-bats, all of MLB).
"""
from __future__ import annotations

SCORE_CAP = 5        # dbt var we_score_diff_cap
INNING_CAP = 9


def key(state: dict, half: str | None) -> str | None:
    if not state or not half:
        return None
    bases = set(state.get("bases") or ())
    base_state = 4 * ("1B" in bases) + 2 * ("2B" in bases) + ("3B" in bases)
    lead = max(min(int(state.get("lead") or 0), SCORE_CAP), -SCORE_CAP)
    inning = min(int(state.get("inning") or 1), INNING_CAP)
    return "%s|%d|%d|%d|%d" % (str(half).lower(), inning, int(state.get("outs") or 0),
                              base_state, lead)


def index(bundle: dict, state: dict | None, half: str | None) -> float | None:
    """This state's leverage index, or None when the bundle has no table
    or the state was never observed."""
    table = bundle.get("leverage") or {}
    k = key(state or {}, half)
    return table.get(k) if (table and k) else None
