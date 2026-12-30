"""Fit the matchup model's shrinkage constants against held-out log loss.

The constants (``matchup_batter_shrinkage_k``, ``matchup_pitcher_shrinkage_k``)
started life as the prototype's placeholders - chosen to make it run, never
fitted - and they are the direct cause of the model's under-dispersion: its
projected spread across players is far narrower than reality's, because the
league prior outvotes each player's own evidence.

This sweeps them against out-of-sample log loss, which is the only way to
choose them honestly. Fitting them against the same games they are then
evaluated on would fit that season's noise and the improvement would be an
artifact.

It also sweeps the BASELINE's shrinkage (``matchup_baseline_shrinkage_pa``).
That is not a courtesy - it is required for the comparison to mean anything.
The first backtest gave the model shrinkage and the baseline none, and the
model duly "won" by 3%; with a shrunk baseline the result reversed. A model
tuned to its best against a baseline frozen at an arbitrary value would be
the same mistake wearing a lab coat. Both sides get their best shot, and
because both are tuned on the same holdout, the winner's margin is
optimistic for both - see the note printed with the results.

Run it against a COPY of the warehouse, never production: it rebuilds the
component and projection tables on every iteration, with a training cutoff
applied, so the tables it leaves behind are backtest artifacts rather than
anything that should be served.

    python scripts/tune_matchup_shrinkage.py \\
        --warehouse /srv/mlb/tmp/bt/warehouse.duckdb \\
        --project-dir /srv/mlb/tmp/bt/proj/dbt \\
        --cutoff 2026-08-15
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import duckdb


def run_dbt(project_dir: Path, warehouse: str, select: str, dbt_vars: dict, dbt_bin: str) -> None:
    cmd = [
        dbt_bin, "run",
        "--profiles-dir", ".",
        "--select", *select.split(),
        "--exclude", "agg_matchup_card",
        "--vars", json.dumps(dbt_vars),
    ]
    result = subprocess.run(
        cmd,
        cwd=project_dir,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "HOME": "/tmp",
            "MLB_WAREHOUSE_PATH": warehouse,
            "MLB_DUCKDB_THREADS": "4",
            "MLB_DUCKDB_MEMORY_LIMIT": "8GB",
        },
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stdout[-4000:])
        raise SystemExit(f"dbt failed for vars {dbt_vars}")


def read_scores(warehouse: str) -> dict:
    con = duckdb.connect(warehouse, read_only=True)
    try:
        row = con.sql(
            """
            select log_loss_model, log_loss_b1, log_loss_b2, brier_model, brier_b2,
                   mean_paired_gain_vs_b2, paired_se, n_plate_appearances
            from lake.agg_matchup_calibration
            where slice_type = 'overall'
            """
        ).fetchone()
        k_row = con.sql(
            """
            select log_loss_model, log_loss_b2
            from lake.agg_matchup_calibration
            where slice_type = 'outcome_class' and slice_value = 'K'
            """
        ).fetchone()
    finally:
        con.close()
    return {
        "log_loss_model": row[0], "log_loss_b1": row[1], "log_loss_b2": row[2],
        "brier_model": row[3], "brier_b2": row[4],
        "gain_vs_b2": row[5], "paired_se": row[6], "n": row[7],
        "k_log_loss_model": k_row[0] if k_row else None,
        "k_log_loss_b2": k_row[1] if k_row else None,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--warehouse", required=True)
    ap.add_argument("--project-dir", required=True)
    ap.add_argument("--cutoff", required=True, help="train through this date, e.g. 2026-08-15")
    ap.add_argument("--dbt-bin", default="/srv/mlb/repo/.venv/bin/dbt")
    ap.add_argument("--batter-k", default="10,25,50,100,150,300")
    ap.add_argument("--pitcher-k", default="25,50,100,200,400")
    ap.add_argument("--baseline-pa", default="25,50,100,200,400")
    args = ap.parse_args()

    project_dir = Path(args.project_dir)
    base_vars = {"matchup_train_through_date": args.cutoff}

    # Stage 1: give the baseline its best shot, holding the model fixed.
    # Cheap - only the baseline and the two scoring models rebuild.
    print("=== stage 1: baseline shrinkage (B2's best case) ===")
    print(f"{'baseline_pa':>12} {'log_loss_b2':>12}")
    baseline_results = []
    for pa in [int(x) for x in args.baseline_pa.split(",")]:
        run_dbt(project_dir, args.warehouse, "agg_matchup_baseline+",
                {**base_vars, "matchup_baseline_shrinkage_pa": pa}, args.dbt_bin)
        s = read_scores(args.warehouse)
        baseline_results.append((pa, s["log_loss_b2"]))
        print(f"{pa:>12} {s['log_loss_b2']:>12.5f}")
    best_baseline_pa = min(baseline_results, key=lambda r: r[1])[0]
    print(f"-> strongest baseline at matchup_baseline_shrinkage_pa={best_baseline_pa}\n")

    # Stage 2: sweep the model against that strongest baseline.
    print("=== stage 2: model shrinkage, against the strongest baseline ===")
    header = (f"{'batter_k':>9} {'pitcher_k':>10} {'log_loss':>10} {'vs_b2_%':>9} "
              f"{'K_vs_b2_%':>10} {'verdict':>26}")
    print(header)
    results = []
    for bk in [int(x) for x in args.batter_k.split(",")]:
        for pk in [int(x) for x in args.pitcher_k.split(",")]:
            t0 = time.time()
            run_dbt(project_dir, args.warehouse, "agg_league_pitch_rates+",
                    {**base_vars,
                     "matchup_baseline_shrinkage_pa": best_baseline_pa,
                     "matchup_batter_shrinkage_k": bk,
                     "matchup_pitcher_shrinkage_k": pk},
                    args.dbt_bin)
            s = read_scores(args.warehouse)
            pct = 100.0 * s["gain_vs_b2"] / s["log_loss_b2"]
            k_pct = (100.0 * (s["k_log_loss_b2"] - s["k_log_loss_model"]) / s["k_log_loss_b2"]
                     if s["k_log_loss_b2"] else float("nan"))
            lo = s["gain_vs_b2"] - 1.96 * s["paired_se"]
            hi = s["gain_vs_b2"] + 1.96 * s["paired_se"]
            verdict = ("better than B2" if lo > 0 else
                       "worse than B2" if hi < 0 else "no detectable difference")
            results.append({"batter_k": bk, "pitcher_k": pk,
                            "log_loss_model": s["log_loss_model"],
                            "log_loss_b2": s["log_loss_b2"],
                            "pct_vs_b2": pct, "k_pct_vs_b2": k_pct,
                            "verdict": verdict, "n": s["n"],
                            "seconds": round(time.time() - t0, 1)})
            print(f"{bk:>9} {pk:>10} {s['log_loss_model']:>10.5f} {pct:>9.2f} "
                  f"{k_pct:>10.2f} {verdict:>26}")

    best = min(results, key=lambda r: r["log_loss_model"])
    print("\n=== best model configuration ===")
    print(json.dumps(best, indent=2))
    print(f"\nbaseline held at matchup_baseline_shrinkage_pa={best_baseline_pa} "
          f"(its own best on this holdout)")
    print(
        "\nNOTE: both the model and the baseline were tuned on the SAME holdout, so\n"
        "both scores are optimistic and the margin between them is the honest part.\n"
        "A configuration that only wins by a hair here has not been shown to win at\n"
        "all - the selection itself used up the holdout. Confirm any positive result\n"
        "on a second, untouched period before believing it."
    )


if __name__ == "__main__":
    main()
