# ruff: noqa: E402
import pytest

pytest.importorskip("pandas")
pytest.importorskip("yfinance")

from datetime import date
from unittest.mock import patch

import numpy as np
import pandas as pd

import evaluate

DAYS = pd.bdate_range("2026-01-01", periods=80)


def _closes(step: float = 1.0) -> pd.DataFrame:
    """SPY is flat; AAPL moves by `step` percent a day, compounded."""
    return pd.DataFrame({"SPY": 100.0, "AAPL": 100 * (1 + step / 100) ** np.arange(len(DAYS))}, index=DAYS)


def _frame(rows) -> pd.DataFrame:
    return pd.DataFrame([{"day": pd.Timestamp(d), "exit": pd.Timestamp(e), "ticker": "AAPL", "rating": r,
                          "gross": g, "net": g} for d, e, r, g in rows])


def test_costs_are_charged_on_entry_and_exit():
    df = evaluate.outcomes([("2026-01-05", "AAPL", "Buy")], _closes(), window=1, cost_bps=10)
    assert df["gross"].iloc[0] == pytest.approx(1.0)
    assert df["net"].iloc[0] == pytest.approx(0.8)
    assert df["exit"].iloc[0] == pd.Timestamp("2026-01-07")  # enter on the 6th, leave one day later


def test_only_scored_long_decisions_count():
    closes = _closes()
    closes.loc[pd.Timestamp("2026-01-13"), "AAPL"] = np.nan
    rows = [("2026-01-05", "AAPL", "Sell"), ("2026-01-05", "MSFT", "Buy"),
            (DAYS[-1].date().isoformat(), "AAPL", "Buy"),  # window still open
            ("2026-01-12", "AAPL", "Buy")]                 # entry price missing
    assert evaluate.outcomes(rows, closes, 5, 0).empty


def test_scorecard_uses_only_positions_already_closed():
    df = _frame([("2026-01-05", "2026-01-12", "Buy", -1.0), ("2026-01-06", "2026-01-20", "Buy", 9.0),
                 ("2026-01-07", "2026-01-15", "Buy", 9.0)])
    # The second is still open on the 15th and the third closes on that very day.
    assert evaluate.scorecard_before(df, pd.Timestamp("2026-01-15")) == {"Buy": {"n": 1, "mean_alpha_pct": -1.0}}


def test_walk_forward_halves_after_bad_history_without_peeking():
    early = [(d, d + pd.Timedelta(days=1), "Buy", -2.0) for d in DAYS[:12]]
    late = [(d, d + pd.Timedelta(days=1), "Buy", 4.0) for d in DAYS[20:32]]
    [fold] = evaluate.walk_forward(_frame(early + late), folds=2)
    assert fold["n"] == 12 and fold["halved"] == ["Buy"]
    assert fold["net"] == pytest.approx(4.0) and fold["sized"] == pytest.approx(2.0)
    # Good history first: the later losses must not shrink their own size.
    early, late = [(d, e, r, 2.0) for d, e, r, _ in early], [(d, e, r, -4.0) for d, e, r, _ in late]
    [fold] = evaluate.walk_forward(_frame(early + late), folds=2)
    assert fold["halved"] == [] and fold["sized"] == pytest.approx(-4.0)


def test_cutoff_day_itself_counts_as_seen():
    df = _frame([("2026-01-05", "2026-01-12", "Buy", 1.0), ("2026-01-06", "2026-01-13", "Buy", 1.0)])
    seen, unseen = evaluate.split_at_cutoff(df, date(2026, 1, 5))
    assert (len(seen), len(unseen)) == (1, 1)
    assert len(evaluate.split_at_cutoff(df, None)[1]) == 2


def test_interval_resamples_dates_not_decisions():
    one_day = _frame([("2026-01-05", "2026-01-12", "Buy", float(i)) for i in range(50)])
    assert evaluate.date_interval(one_day) is None
    many = _frame([(d, d, "Buy", float(i % 5)) for i, d in enumerate(DAYS[:20])])
    low, high = evaluate.date_interval(many)
    assert low < 2.0 < high and (low, high) == evaluate.date_interval(many)


def test_main_reports_from_a_log_file(tmp_path, capsys):
    log = tmp_path / "trading_memory.md"
    log.write_text("\n".join(f"[{d.date()} | AAPL | Buy | pending]" for d in DAYS[:40:4]))
    with patch.object(evaluate.yf, "download", return_value={"Close": _closes()}):
        assert evaluate.main([str(log), "--window", "5", "--model-cutoff", DAYS[8].date().isoformat()]) == 0
    out = capsys.readouterr().out
    assert "possible look-ahead): n=3 on 3 dates" in out and "after model cutoff: n=7" in out
    assert "net with scorecard sizing" in out


def test_main_rejects_bad_arguments_and_empty_logs(tmp_path, capsys):
    for bad in (["--folds", "1"], ["--cost-bps", "-1"], ["--cost-bps", "nan"], ["--window", "0"]):
        with pytest.raises(SystemExit):
            evaluate.main(bad)
    empty = tmp_path / "trading_memory.md"
    empty.write_text("nothing here")
    assert evaluate.main([str(empty)]) == 1
