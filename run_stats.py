"""Summarise run records (runs/*.json): do the votes agree, and what does the buy gate really do?

Read-only and offline: no LLM, prices or broker. It prints counts only, never tickers, positions
or cash, so the output shows nothing about the account.

Usage: python run_stats.py [run.json ...] [--include-dry-runs]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from autotrader import RUNS_DIR
from signals import majority


def reason_name(text: str) -> str:
    """Group gate reasons that carry a number, e.g. 'factor score 20% < 50%' -> 'factor score'."""
    for prefix in ("factor score", "news sentiment"):
        if text.startswith(prefix):
            return prefix
    return text


def missing_checks(checks: dict) -> list[str]:
    """Gate inputs that had no data. The gate lets a buy through when an input is missing."""
    missing = []
    if checks.get("factor_percentile") is None:
        missing.append("factor score")
    if checks.get("sentiment") is None:
        missing.append("news sentiment")
    if str(checks.get("earnings", "")).startswith("calendar unavailable") or checks.get("earnings") == "next earnings unknown":
        missing.append("earnings date")
    # The persona check is skipped on purpose once a free check has blocked the buy.
    if "persona" not in checks and ("persona_error" in checks or not checks.get("blocked")):
        missing.append("persona check")
    return missing


def summarise(records: list[dict]) -> dict:
    votes = [v for r in records for v in r.get("votes", {}).values() if v]
    gates = [g for r in records for g in r.get("gate", {}).values()]
    orders = [o for r in records for o in r.get("orders", [])]
    return {
        "runs": len(records),
        "tickers_voted": len(votes),
        "unanimous": sum(len(set(v)) == 1 for v in votes),
        "first_vote_overruled": sum(majority(v) != v[0] for v in votes),
        "buys_checked": len(gates),
        "buys_blocked": sum(bool(g.get("blocked")) for g in gates),
        "blocked_by": Counter(reason_name(b) for g in gates for b in g.get("blocked") or []),
        "missing_data": Counter(m for g in gates for m in missing_checks(g)),
        "passed_with_missing_data": sum(not g.get("blocked") and bool(missing_checks(g)) for g in gates),
        "orders_planned": len(orders),
        "orders_accepted": sum("result" in o for o in orders),
        "orders_failed": sum("error" in o for o in orders),
        "analysis_errors": sum(len(r.get("errors", {})) for r in records),
    }


def load_records(paths: list[Path], include_dry: bool) -> tuple[list[dict], int]:
    """(run records, number of files that are not readable run records)."""
    records, bad = [], 0
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bad += 1
            continue
        if not isinstance(record, dict) or "trade_date" not in record:
            bad += 1
        elif include_dry or not record.get("dry_run"):
            records.append(record)
    return records, bad


def _of(part: int, whole: int) -> str:
    return f"{part} of {whole}" + (f" ({part / whole:.0%})" if whole else "")


def render(s: dict) -> str:
    lines = [
        f"Runs: {s['runs']}, ticker analyses that failed: {s['analysis_errors']}",
        f"Votes: {_of(s['unanimous'], s['tickers_voted'])} unanimous; the vote overruled the first answer "
        f"{_of(s['first_vote_overruled'], s['tickers_voted'])}",
        f"Buy gate: blocked {_of(s['buys_blocked'], s['buys_checked'])}",
        *(f"  blocked by {name}: {n}" for name, n in s["blocked_by"].most_common()),
        f"Buys that passed with a check missing its data: {s['passed_with_missing_data']}",
        *(f"  no data for {name}: {n}" for name, n in s["missing_data"].most_common()),
        f"Paper orders: {s['orders_planned']} planned, {s['orders_accepted']} accepted, {s['orders_failed']} failed",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Count votes, gate blocks and missing data in run records.")
    parser.add_argument("paths", nargs="*", type=Path, help="run records (default: $TA_HOME/runs/*.json)")
    parser.add_argument("--include-dry-runs", action="store_true")
    args = parser.parse_args(argv)
    records, bad = load_records(args.paths or sorted(RUNS_DIR.glob("*.json")), args.include_dry_runs)
    if bad:
        print(f"Skipped {bad} file(s) that are not run records.", file=sys.stderr)
    if not records:
        print("No run records found. Dry runs are counted only with --include-dry-runs.")
        return 1
    print(render(summarise(records)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
