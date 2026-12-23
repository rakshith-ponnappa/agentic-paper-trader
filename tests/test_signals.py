# ruff: noqa: E402
import pytest

pytest.importorskip("pandas")
pytest.importorskip("yfinance")

from datetime import date
from unittest.mock import patch

import signals
from autotrader import plan_orders
from signals import buy_gate, majority, missing_checks, size_factor

GOOD = {"regime_ok": True, "earnings_soon": False, "earnings": "next earnings 2026-12-30",
        "factor_percentile": 0.7, "sentiment": 0.1, "persona": "buy"}


def test_majority_is_median_of_votes():
    assert majority(["Buy", "Buy", "Sell"]) == "Buy"
    assert majority(["Overweight", "Hold", "Overweight"]) == "Overweight"
    assert majority(["Buy", "Hold", "Sell"]) == "Hold"
    assert majority(["Overweight", "REVIEW", "Underweight"]) == "Hold"


def test_buy_gate_reasons():
    assert buy_gate(GOOD, persona_due=True) == []
    blocked = buy_gate({"regime_ok": False, "earnings_soon": True, "earnings": "earnings 2026-11-16",
                        "factor_percentile": 0.2,
                        "sentiment": -0.6, "persona": "avoid"})
    assert len(blocked) == 5


@pytest.mark.parametrize(("change", "name"), [
    ({"regime_ok": None}, "market regime"),
    ({"factor_percentile": None}, "factor score"),
    ({"sentiment": None}, "news sentiment"),
    ({"earnings": "next earnings unknown"}, "earnings date"),
    ({"earnings": "calendar unavailable: timeout"}, "earnings date"),
    ({"persona": None}, "persona check"),
])
def test_missing_data_blocks_the_buy(change, name):
    assert buy_gate(GOOD | change, persona_due=True) == [f"no data: {name}"]


def test_no_checks_at_all_blocks():
    assert len(buy_gate({}, persona_due=True)) == 5


def test_persona_is_only_required_once_it_is_due():
    free = {k: v for k, v in GOOD.items() if k != "persona"}
    assert buy_gate(free) == []  # the free checks passed, so the persona call goes ahead
    assert missing_checks(free, persona_due=True) == ["persona check"]


@pytest.mark.parametrize("reply", ["no json here", '{"reason": "unclear"}', '{"verdict": "maybe"}'])
def test_unusable_persona_reply_is_an_error_not_a_pass(reply, monkeypatch):
    openai = pytest.importorskip("openai")
    for k in ("TRADINGAGENTS_LLM_BACKEND_URL", "OPENAI_API_KEY", "TRADINGAGENTS_DEEP_THINK_LLM"):
        monkeypatch.setenv(k, "test")
    with patch.object(signals.yf, "Ticker") as t, patch.object(openai, "OpenAI") as client:
        t.return_value.info = {}
        client.return_value.chat.completions.create.return_value.choices[0].message.content = reply
        with pytest.raises(ValueError, match="no usable verdict"):
            signals.persona_verdict("X", {})


def test_size_factor_halves_only_proven_losers():
    card = {"Overweight": {"n": 45, "mean_alpha_pct": -0.4}, "Buy": {"n": 3, "mean_alpha_pct": -5.0}}
    assert size_factor("Overweight", card) == 0.5
    assert size_factor("Buy", card) == 1.0  # too few decisions to judge
    assert size_factor("Hold", card) == 1.0


def test_cap_scale_halves_buy_size():
    [o] = plan_orders({"AAPL": "Buy"}, {}, 1000, 1000, True, cap_scale={"AAPL": 0.5})
    assert o["notional"] == 50


def test_earnings_guard_window():
    cal = {"Earnings Date": [date(2026, 11, 16)]}
    with patch.object(signals.yf, "Ticker") as t:
        t.return_value.calendar = cal
        assert signals.earnings_soon("X", date(2026, 11, 13))[0] is True
        assert signals.earnings_soon("X", date(2026, 11, 1))[0] is False
