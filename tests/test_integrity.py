from datetime import date
import json
import pytest

from tradingagents.agents.utils.rating import parse_rating


@pytest.mark.parametrize("text", ["Do not buy until margins recover.", "Rating: Buy\nRating: Hold",
                                  "Previous rating: Sell", "Rating: Buy or Hold"])
def test_ambiguous(text):
    assert parse_rating(text) == "Unknown"


def test_reconcile(tmp_path):
    from tradingagents.audit import reconcile
    p = tmp_path / "case.json"
    p.write_text(json.dumps(dict(original_action="BUY", final_decision_text="### Rating: **Hold**",
                                 outcomes={"a": 4})))
    assert reconcile(tmp_path) == 1
    assert reconcile(tmp_path) == 0
    data = json.loads(p.read_text())
    assert data["original_action"] == "Hold"
    assert data["critic_action"] == "BUY" and data["outcomes"] == {"a": 4}


def test_policy_category(tmp_path, monkeypatch):
    from web import evaluator
    monkeypatch.setattr(evaluator, "CANDIDATES_DIR", tmp_path)
    evaluator._write_policy_candidate(dict(category="arbitrary", correction="Use evidence"), "r", "ABC")
    assert not list(tmp_path.iterdir())


def test_valuation():
    from tradingagents.dataflows.valuation import frame, scenarios
    f = frame(dict(price=100, eps_current=4, eps_next=6, eps_following=8, year_fraction=.5))
    assert f["forward_eps"] == 5 and f["base_value"] == 140
    rows = [dict(case=k, probability=p, multiple=m, metric="forward_eps")
            for k, p, m in zip(("bear", "base", "bull"), (20, 50, 30), (16, 20, 30))]
    s = scenarios(f, rows)
    assert s["weighted_value"] == 111
    assert s["reward_risk"] == 2.5
    rows[0]["probability"] = 50
    with pytest.raises(ValueError):
        scenarios(f, rows)


def test_future_information():
    from tradingagents.audit import mode_for
    assert mode_for("2026-01-01", date(2026, 1, 2)) == "historical"
    with pytest.raises(ValueError):
        mode_for("2026-01-03", date(2026, 1, 2))


def test_drawdown():
    from tradingagents.outcomes import path_stats
    import pandas as pd
    prices = pd.DataFrame({"Close":[100,120,90,110],"High":[101,123,96,111],"Low":[96,112,88,101]})
    r = path_stats(prices, 89, 122)
    assert r["drawdown_pct"] == -25
    assert r["stop_hit"] and r["target_hit"]


def test_repeats():
    from tradingagents.outcomes import scoreboard
    case = dict(ticker="ABC",date="2025-01-01", original_action="Hold",
                outcomes={"2025-01-31":dict(excess_return_pct=2,return_pct=5)})
    board = scoreboard([case, case])
    assert board["runs"] == 2 and board["opportunities"] == 1
    assert board["by_rating"][0]["n"] == 1


def test_issuer_split():
    import pandas as pd
    from tradingagents.dataflows.snapshots import filing_multiples
    bars = pd.DataFrame({"Close":[25,25,25],"Stock Splits":[0,4,0]},
                        index=pd.to_datetime(["2025-01-01","2025-02-01","2025-03-01"]))
    values = filing_multiples(bars, [(date(2025,1,1),10),(date(2025,3,1),2.5)])
    assert [v["pe"] for v in values] == [10,10]


def test_daily_freeze_and_refresh(tmp_path):
    from tradingagents.dataflows.snapshots import dated_facts
    calls = []
    def build(*args,facts):
        calls.append(1)
        facts["price"]=len(calls)
        return "sheet"
    def fetch(refresh=False):
        return dated_facts(build,"ABC","2026-01-01","stock",tmp_path,refresh)[1]["price"]
    assert fetch()==fetch()==1
    assert fetch(True)==2


def test_history_has_no_live_context(tmp_path,monkeypatch):
    from tradingagents.graph import trading_graph as tg
    from tradingagents.graph.propagation import Propagator
    from tradingagents.dataflows import snapshots
    from types import SimpleNamespace
    from unittest.mock import Mock
    trap = Mock(side_effect=AssertionError("live lookup"))
    monkeypatch.setattr(tg,"resolve_instrument_identity",trap)
    monkeypatch.setattr(tg,"build_fact_sheet",lambda *a,**kw:"archived")
    monkeypatch.setattr(snapshots,"macro",lambda *a:{})
    fake = SimpleNamespace(propagator=Propagator(),memory_log=SimpleNamespace(get_past_context=trap),
                           selected_analysts=["market"],config=dict(data_cache_dir=tmp_path))
    state=tg.TradingAgentsGraph.build_initial_state(fake,"ABC","2020-01-01")
    assert state["past_context"]=="" and state["audit"]["mode"]=="historical"
    trap.assert_not_called()


def test_macro_vintage_and_reuse(tmp_path,monkeypatch):
    from tradingagents.dataflows import fred, snapshots
    calls=[]
    def fake(path,params):
        assert params["realtime_end"]==params["realtime_start"]=="2025-01-01"
        calls.append(params["series_id"])
        return {"observations":[dict(date="2024-12-30",value="3"),dict(date="2024-12-29",value="2")]}
    monkeypatch.setenv("FRED_API_KEY","test")
    monkeypatch.setattr(fred,"_request",fake)
    for _ in range(2):
        assert snapshots.macro("2025-01-01",tmp_path)["DFEDTARU"]["change"]==1
    assert len(calls)==5


def test_safety_and_dashboard(monkeypatch,tmp_path):
    from fastapi.testclient import TestClient
    from web.server import app
    from tradingagents import evaluator,run_record
    monkeypatch.setattr(evaluator,"CASES_DIR",tmp_path)
    monkeypatch.setattr(run_record,"POLICY_MEMORY_DIR",tmp_path)
    client = TestClient(app, base_url="http://localhost")
    assert client.get("/api/performance",headers={"host":"unexpected.example"}).status_code==400
    assert client.post("/api/stop",headers={"origin":"https://localhost"}).status_code==403
    assert client.get("/api/performance?days=-1").status_code==422
    assert client.get("/api/performance").json()["runs"]==0


def test_price_path_uses_entry_session_and_rescales_levels(monkeypatch):
    from tradingagents.dataflows import snapshots
    import pandas as pd
    rows = pd.DataFrame(dict(Date=pd.to_datetime(["2025-01-03","2025-01-06","2025-01-07"]),
                             Close=[50,54,56],Low=[40,49,51],High=[58,55,57]))
    monkeypatch.setattr(snapshots,"prices",lambda *a:rows)
    case = dict(date="2025-01-04",ticker="ABC",decision_price=100,decision_data={"stop":90},
                horizon_date="2025-01-07",validation={"targets":{"bear":90,"base":110,"bull":120}})
    result = snapshots.performance_path(case,"2025-01-07")
    assert result["decision_session"]=="2025-01-03"
    assert result["target_hit"] and not result["stop_hit"] and result["inside_range"]


def test_embedded_call_reference_does_not_drop_numbers():
    from tradingagents.dataflows.sec_edgar import extract_outlook
    text="Outlook\nDisclaimer follows.\nRevenue of $500 million, as discussed on the conference call."
    assert "$500 million" in extract_outlook(text)


def test_role_scoped_policy(monkeypatch,tmp_path):
    from tradingagents import policy_store
    monkeypatch.setattr(policy_store,"POLICIES_DIR",tmp_path)
    (tmp_path/"TEST.yaml").write_text("status: approved\nroles: [market]\nrule: Check prices\n")
    ids=[]
    assert "Check prices" in policy_store.load_approved_policies(role="market",ids=ids)
    assert ids==["TEST"]
    assert not policy_store.load_approved_policies(role="news")


def test_unpriced_review_does_not_erase_another(tmp_path,monkeypatch):
    from tradingagents import evaluator
    monkeypatch.setattr(evaluator,"CASES_DIR",tmp_path)
    p=tmp_path/"sample.json"
    p.write_text(json.dumps(dict(ticker="ABC",date="2025-01-01",review_dates=["2025-01-31","2025-04-01"])))
    def fetch(symbol,day):
        if day=="2025-04-01":
            raise ValueError("missing")
        return 100
    assert evaluator.record_due_outcomes(date(2025,4,2),fetch)==1
    assert list(json.loads(p.read_text())["outcomes"])==["2025-01-31"]


def test_consistent_duplicate_conclusion():
    assert parse_rating("Rating: Hold\n- **Rating:** Hold (Maintain exposure).")=="Hold"
    assert parse_rating("Rating: Hold\nRating: Sell or Buy")=="Unknown"
    assert parse_rating("Rating: Hold (or Sell)")=="Unknown"
