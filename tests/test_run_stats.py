# ruff: noqa: E402
import pytest

pytest.importorskip("pandas")
pytest.importorskip("yfinance")

import json

import run_stats

FULL = {"regime_ok": True, "factor_percentile": 0.8, "sentiment": 0.1, "earnings": "next earnings 2026-12-01", "persona": "buy",
        "blocked": []}
RECORD = {
    "trade_date": "2026-11-12", "dry_run": False, "cash": 98765.43, "positions": {"AAPL": 4321.0},
    "votes": {"AAPL": ["Buy", "Buy", "Buy"], "MSFT": ["Buy", "Hold", "Hold"]},
    "gate": {
        "AAPL": FULL,
        "NVDA": {**FULL, "factor_percentile": 0.2, "blocked": ["factor score 20% < 50%"]},
        "TSLA": {"regime_ok": True, "factor_percentile": None, "sentiment_error": "x", "persona_error": "timeout",
                 "earnings": "calendar unavailable: x", "blocked": []},
    },
    "orders": [{"symbol": "AAPL", "result": {"status": "accepted"}}, {"symbol": "V", "error": "rejected"}],
    "errors": {"JPM": "timeout"},
}


def test_summary_counts_votes_gate_and_orders():
    s = run_stats.summarise([RECORD])
    assert (s["tickers_voted"], s["unanimous"], s["first_vote_overruled"]) == (2, 1, 1)
    assert (s["buys_checked"], s["buys_blocked"]) == (3, 1)
    assert s["blocked_by"] == {"factor score": 1}
    assert (s["orders_planned"], s["orders_accepted"], s["orders_failed"], s["analysis_errors"]) == (2, 1, 1, 1)


def test_buys_that_passed_without_data_are_visible():
    s = run_stats.summarise([RECORD])
    assert s["passed_with_missing_data"] == 1
    assert s["missing_data"] == {"factor score": 1, "news sentiment": 1, "earnings date": 1, "persona check": 1}


def test_skipped_persona_check_is_not_missing_data():
    blocked = {**FULL, "blocked": ["market below 200d average"]}
    del blocked["persona"]
    assert run_stats.missing_checks(blocked) == []


def test_output_has_no_account_data_and_dry_runs_are_opt_in(tmp_path, capsys):
    (tmp_path / "a.json").write_text(json.dumps(RECORD))
    (tmp_path / "b.json").write_text(json.dumps({**RECORD, "dry_run": True}))
    (tmp_path / "c.json").write_text("{broken")
    paths = [str(p) for p in sorted(tmp_path.glob("*.json"))]
    assert run_stats.main(paths) == 0
    captured = capsys.readouterr()
    assert "Runs: 1," in captured.out and "Skipped 1 file" in captured.err
    for private in ("AAPL", "TSLA", "98765", "4321"):
        assert private not in captured.out
    run_stats.main([*paths, "--include-dry-runs"])
    assert "Runs: 2," in capsys.readouterr().out


def test_no_records(tmp_path, monkeypatch):
    monkeypatch.setattr(run_stats, "RUNS_DIR", tmp_path)
    assert run_stats.main([]) == 1
