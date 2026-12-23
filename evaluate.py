"""Walk-forward check of past Buy/Overweight decisions, net of trading costs.

Prices only: no LLM calls and no broker. It answers two questions that a plain average hides:
does the result survive costs, and does the scorecard sizing rule help on decisions it had not
seen? Each later fold is sized with a scorecard built only from positions already closed before
that fold starts.

Usage: python evaluate.py [trading_memory.md ...] [--window 10] [--cost-bps 5] [--folds 4]
                          [--model-cutoff YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import glob
import math
import sys
from datetime import date

import numpy as np
import pandas as pd
import yfinance as yf

from rescore import BENCHMARK, decisions, forward_alpha
from signals import LOG_GLOBS, size_factor

LONG_RATINGS = ("Buy", "Overweight")
MIN_DATES = 5  # fewer distinct decision dates than this gives no interval


def outcomes(rows: list[tuple[str, str, str]], closes: pd.DataFrame, window: int, cost_bps: float) -> pd.DataFrame:
    """One line per scored long decision: gross alpha, and alpha after costs, in percent.

    `cost_bps` is charged on the stock twice (entry and exit). The benchmark is charged nothing.
    """
    found = []
    for day, ticker, rating in rows:
        if rating not in LONG_RATINGS or ticker not in closes:
            continue
        gross = forward_alpha(closes, ticker, day, window)
        if gross is None or not math.isfinite(gross):  # window still open, or a missing price
            continue
        exit_day = closes.index[closes.index > pd.Timestamp(day)][window]
        found.append({"day": pd.Timestamp(day), "exit": exit_day, "ticker": ticker, "rating": rating,
                      "gross": gross, "net": gross - 2 * cost_bps / 100})
    return pd.DataFrame(found, columns=["day", "exit", "ticker", "rating", "gross", "net"])


def split_at_cutoff(df: pd.DataFrame, cutoff: date | None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(decisions the model may have seen the outcome of in training, decisions after its cutoff)."""
    if cutoff is None:
        return df.iloc[0:0], df
    seen = df["day"] <= pd.Timestamp(cutoff)
    return df[seen], df[~seen]


def scorecard_before(df: pd.DataFrame, start: pd.Timestamp) -> dict[str, dict]:
    """The scorecard as it would have looked at `start`: only positions closed before that day."""
    past = df[df["exit"] < start]
    return {rating: {"n": len(g), "mean_alpha_pct": round(float(g["gross"].mean()), 2)}
            for rating, g in past.groupby("rating")}


def walk_forward(df: pd.DataFrame, folds: int) -> list[dict]:
    """Score each fold after the first at full size, and at the size the earlier scorecard gives."""
    out = []
    for days in np.array_split(np.array(sorted(df["day"].unique())), folds)[1:]:
        if not len(days):
            continue
        test = df[df["day"].isin(days)]
        card = scorecard_before(df, pd.Timestamp(days[0]))
        sizes = test["rating"].map(lambda r: size_factor(r, card))
        out.append({"start": pd.Timestamp(days[0]), "end": pd.Timestamp(days[-1]), "n": len(test),
                    "gross": float(test["gross"].mean()), "net": float(test["net"].mean()),
                    "sized": float((test["net"] * sizes).mean()),
                    "halved": sorted(set(test["rating"][sizes < 1]))})
    return out


def date_interval(df: pd.DataFrame, reps: int = 2000, seed: int = 0) -> tuple[float, float] | None:
    """90% bootstrap interval for mean net alpha, resampling whole decision dates.

    Decisions made on one day share the same market move, so they are not independent samples.
    """
    groups = [g.to_numpy() for _, g in df.groupby("day")["net"]]
    if len(groups) < MIN_DATES:
        return None
    rng = np.random.default_rng(seed)
    means = [np.concatenate([groups[i] for i in rng.integers(0, len(groups), len(groups))]).mean()
             for _ in range(reps)]
    low, high = np.percentile(means, [5, 95])
    return float(low), float(high)


def describe(label: str, df: pd.DataFrame) -> str:
    if df.empty:
        return f"{label}: no scored decisions"
    interval = date_interval(df)
    spread = (f"90% interval {interval[0]:+.2f}% to {interval[1]:+.2f}%" if interval
              else f"no interval, needs {MIN_DATES} decision dates")
    return (f"{label}: n={len(df)} on {df['day'].nunique()} dates, mean gross {df['gross'].mean():+.2f}%, "
            f"net {df['net'].mean():+.2f}% ({spread}), {(df['net'] > 0).mean():.0%} above {BENCHMARK} after costs")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Walk-forward check of past long decisions, net of costs.")
    parser.add_argument("paths", nargs="*", help="trading_memory.md files (default: the TradingAgents logs)")
    parser.add_argument("--window", type=int, default=10, help="trading days held (default 10)")
    parser.add_argument("--cost-bps", type=float, default=5.0, help="cost per side in basis points (default 5)")
    parser.add_argument("--folds", type=int, default=4, help="time-ordered folds (default 4)")
    parser.add_argument("--model-cutoff", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="training cutoff of the LLM; earlier decisions are kept out of the walk-forward")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.window < 1 or args.folds < 2 or not (math.isfinite(args.cost_bps) and args.cost_bps >= 0):
        parser.error("--window must be at least 1, --folds at least 2 and --cost-bps 0 or more")
    rows = decisions(args.paths or [p for g in LOG_GLOBS for p in glob.glob(g)])
    if not rows:
        print("No decisions found. Pass one or more trading_memory.md files.")
        return 1
    tickers = sorted({t for _, t, _ in rows} | {BENCHMARK})
    closes = yf.download(tickers, start=min(d for d, _, _ in rows), auto_adjust=True, progress=False)["Close"]
    df = outcomes(rows, closes, args.window, args.cost_bps)
    seen, unseen = split_at_cutoff(df, args.model_cutoff)

    print(f"Long decisions, {args.window} trading days, alpha vs {BENCHMARK}, {args.cost_bps:g} bps per side")
    if args.model_cutoff:
        print(describe(f"up to model cutoff {args.model_cutoff} (possible look-ahead)", seen))
        print(describe("after model cutoff", unseen))
    else:
        print("No --model-cutoff given: the LLM may already know the outcome of older decisions.")
        print(describe("all decisions", unseen))
    print("\nWalk-forward: each fold sized by the scorecard known when it starts")
    results = walk_forward(unseen, args.folds)
    if not results:
        print("  not enough decision dates")
    for f in results:
        print(f"  {f['start']:%Y-%m-%d} to {f['end']:%Y-%m-%d}  n={f['n']:<3} gross {f['gross']:+6.2f}%  "
              f"net {f['net']:+6.2f}%  net with scorecard sizing {f['sized']:+6.2f}%  "
              f"halved: {', '.join(f['halved']) or 'none'}")
    print("\nPast decisions only; holding windows overlap, so the interval is likely too narrow. Not a forecast.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
