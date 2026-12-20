import pandas as pd
import pytest
from yfinance.exceptions import YFRateLimitError

from tradingagents.dataflows import peers
from tradingagents.dataflows.valuation import peer_position, value

INFO = {"industryKey": "banks-regional", "marketCap": 1e9, "currency": "USD", "financialCurrency": "USD"}


def market(monkeypatch, companies, calls=None):
    """companies: {symbol: (market cap, forward P/E, reporting currency)}"""
    table = pd.DataFrame({"market weight": [c[0] / 1e12 for c in companies.values()]}, index=list(companies))

    def ticker(symbol):
        if calls is not None:
            calls.append(symbol)
        cap, pe, money = companies[symbol]
        if isinstance(pe, Exception):
            raise pe
        return type("T", (), {"info": {"marketCap": cap, "forwardPE": pe, "currency": "USD",
                                       "financialCurrency": money}})()
    monkeypatch.setattr(peers.yf, "Industry", lambda key: type("I", (), {"top_companies": table})())
    monkeypatch.setattr(peers.yf, "Ticker", ticker)


def test_eight_nearest_in_size_and_the_middle_half(monkeypatch):
    companies = {"ME": (1e9, 99, "USD")}
    companies |= {f"P{i}": (1e9 * (1 + i / 10), 10 + i, "USD") for i in range(1, 11)}
    market(monkeypatch, companies)
    out = peers.peer_multiples("ME", INFO)
    assert out["symbols"] == [f"P{i}" for i in range(1, 9)]
    assert out["forward_pe"] == {"n": 8, "median": 14.5, "low": 12.75, "high": 16.25}


def test_wrong_size_currency_and_unsafe_symbols_are_left_out(monkeypatch):
    calls = []
    market(monkeypatch, {"ME": (1e9, 9, "USD"), "BIG": (5.1e9, 9, "USD"), "TINY": (1.9e8, 9, "USD"),
                         "ADR": (1e9, 9, "TWD"), "../X": (1e9, 9, "USD"), "OK": (1e9, 9, "USD")}, calls)
    assert peers.peer_multiples("ME", INFO)["symbols"] == ["OK"]
    assert "../X" not in calls


def test_fewer_than_four_is_not_a_comparison(monkeypatch):
    market(monkeypatch, {"ME": (1e9, 9, "USD"), **{f"P{i}": (1e9, 9, "USD") for i in range(3)}})
    out = peers.peer_multiples("ME", INFO)
    assert len(out["symbols"]) == 3 and out["forward_pe"] is None


def test_a_rate_limit_stops_the_lookups(monkeypatch):
    calls = []
    companies = {"ME": (1e9, 9, "USD"), **{f"P{i}": (1e9, YFRateLimitError(), "USD") for i in range(9)}}
    market(monkeypatch, companies, calls)
    assert peers.peer_multiples("ME", INFO)["forward_pe"] is None
    assert len(calls) == 1


def test_no_industry_means_no_lookup(monkeypatch):
    monkeypatch.setattr(peers.yf, "Industry", lambda key: pytest.fail("looked up"))
    assert peers.peer_multiples("ME", {})["symbols"] == []


def test_a_failed_industry_lookup_gives_the_empty_result(monkeypatch):
    monkeypatch.setattr(peers.yf, "Industry", lambda key: 1 / 0)
    out = peers.peer_multiples("ME", INFO)
    assert out == {"symbols": [], "forward_pe": None, "ev_ebitda": None, "price_book": None}


def test_position():
    facts = {"peers": {"forward_pe": {"n": 8, "median": 14, "low": 12, "high": 16},
                       "price_book": {"n": 8, "median": 1.2, "low": 1.0, "high": 1.4}},
             "book_per_share": 30.0}
    assert peer_position("forward_pe", 18, facts, 90)["position"] == "above"
    assert peer_position("forward_pe", 16, facts, 90)["position"] == "inside"
    assert peer_position("forward_pe", 12, facts, 90)["position"] == "inside"
    assert peer_position("forward_pe", 11, facts, 90)["position"] == "below"
    bank = peer_position("price_tangible_book", 2.1, facts, 42)
    assert (bank["position"], bank["multiple"]) == ("inside", 1.4)
    assert peer_position("ev_ebitda", 20, facts, 90) is None
    assert peer_position("price_affo", 20, facts, 90) is None


@pytest.mark.parametrize("peers_value", [None, "x", {"forward_pe": "x"}, {"forward_pe": {"low": "a"}}, {}])
def test_malformed_peers_give_none(peers_value):
    assert peer_position("forward_pe", 15, {"peers": peers_value}, 90) is None
    assert peer_position("forward_pe", 15, {}, 90) is None
    assert peer_position("forward_pe", float("nan"), {"peers": {"forward_pe": {"low": 1, "high": 2}}}, 90) is None


def _model():
    case = lambda m, w: {"metric": 5.0, "multiple": m, "weight_pct": w}  # noqa: E731
    return {"method": "forward_pe", "basis": "forward_eps", "currency": "USD", "horizon_months": 12,
            "bear": case(10, 25), "base": case(15, 50), "bull": case(20, 25)}


def _facts(peer):
    return {"price": 60.0, "currency": "USD", "sector": "technology", "industry": "software",
            "metrics": {"eps": 3.0, "forward_eps": 5.0}, "diluted_shares": 1e8, "shares": 1e8,
            "peers": peer}


def test_value_reports_the_peer_position_and_survives_bad_peers():
    good = value(_model(), _facts({"forward_pe": {"n": 8, "median": 14, "low": 12, "high": 16}}))
    assert good["available"] and good["peer"]["position"] == "inside"
    for bad in (None, "x", {"forward_pe": {"low": "a", "high": None}}):
        out = value(_model(), _facts(bad))
        assert out["available"] and out["peer"] is None
