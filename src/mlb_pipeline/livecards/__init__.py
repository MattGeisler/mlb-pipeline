"""Live matchup-card push.

Reads the pregame scorecards the warehouse already precomputes
(``lake.agg_matchup_game_card``), renders one as a PNG, and pushes it to a
phone over ntfy as each plate appearance starts.

The split across modules follows the one constraint that shapes all of
this: **nothing here may touch the warehouse while a game is on.** DuckDB
is single-writer, Dagster's in-window tick holds that writer every two
minutes, and a poller that opened the file would either block the tick or
fail. So ``bundle`` runs once before first pitch and freezes everything a
card could need into a JSON file; ``render`` and ``watch`` read only that
file.
"""
