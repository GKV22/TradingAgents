"""SEC EDGAR vendor: configuration, host allowlist, point-in-time filtering."""

from datetime import date

import pytest

import tradingagents.dataflows.sec_edgar as edgar


def _fact(start, end, val, filed, form="10-Q"):
    e = {"end": end, "val": val, "filed": filed, "form": form}
    if start:
        e["start"] = start
    return e


FACTS = {"facts": {"us-gaap": {
    "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
        _fact("2024-08-01", "2025-07-31", 2_673.0, "2025-09-05", "10-K"),
        _fact("2025-08-01", "2025-10-31", 788.0, "2025-12-03"),
        _fact("2025-11-01", "2026-01-31", 816.0, "2026-02-27"),
        _fact("2026-02-01", "2026-04-30", 850.0, "2026-05-28"),
        _fact("2025-08-01", "2026-07-31", 3_352.0, "2026-09-03", "10-K"),
    ]}},
    "AccountsReceivableNetCurrent": {"units": {"USD": [
        _fact(None, "2026-04-30", 730.0, "2026-05-28"),
        _fact(None, "2026-07-31", 1_149.0, "2026-09-03", "10-K"),
    ]}},
}}}


def test_requires_user_agent(monkeypatch):
    monkeypatch.delenv("SEC_EDGAR_USER_AGENT", raising=False)
    with pytest.raises(edgar.EdgarNotConfiguredError):
        edgar._user_agent()
    monkeypatch.setenv("SEC_EDGAR_USER_AGENT", "no contact here")
    with pytest.raises(edgar.EdgarNotConfiguredError):
        edgar._user_agent()


@pytest.mark.parametrize("url", [
    "https://evil.example.com/x.json",
    "http://www.sec.gov/files/company_tickers.json",
    "https://www.sec.gov.evil.com/x",
])
def test_fetch_refuses_non_sec_urls(url, monkeypatch):
    monkeypatch.setenv("SEC_EDGAR_USER_AGENT", "TA test@example.com")
    with pytest.raises(ValueError):
        edgar._fetch(url)


def test_lookup_validates_ticker():
    with pytest.raises(ValueError):
        edgar.lookup_cik("../../etc")


def test_lookup_uses_sec_table(monkeypatch):
    table = {"0": {"cik_str": 1713683, "ticker": "ZS"}, "1": {"cik_str": 1067983, "ticker": "BRK-B"}}
    monkeypatch.setattr(edgar, "_cached_json", lambda *a, **k: table)
    assert edgar.lookup_cik("ZS") == 1713683
    assert edgar.lookup_cik("BRK.B") == 1067983
    assert edgar.lookup_cik("NOPE") is None


def test_q4_derived_from_annual_minus_three_quarters():
    qs = edgar.quarterly_revenue(FACTS, date(2026, 10, 1))
    q4 = qs[-1]
    assert (q4["start"], q4["end"]) == (date(2026, 5, 1), date(2026, 7, 31))
    assert q4["revenue"] == pytest.approx(3_352.0 - 788.0 - 816.0 - 850.0)


def test_point_in_time_excludes_later_filings():
    # Before the 10-K was filed (2026-09-03) the Q4 figure did not exist yet.
    qs = edgar.quarterly_revenue(FACTS, date(2026, 8, 15))
    assert qs[-1]["end"] == date(2026, 4, 30)
    ar = edgar._instants(FACTS, "AccountsReceivableNetCurrent", date(2026, 8, 15))
    assert date(2026, 7, 31) not in ar


def test_freshest_revenue_concept_wins():
    facts = {"facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
            _fact("2014-10-01", "2014-12-31", 1.0, "2015-02-01")]}},
        "RevenuesNetOfInterestExpense": {"units": {"USD": [
            _fact("2026-04-01", "2026-06-30", 2.0, "2026-08-01")]}},
    }}}
    assert edgar.quarterly_revenue(facts, date(2026, 10, 1))[-1]["revenue"] == 2.0


def test_wider_revenue_tag_wins_when_two_end_on_the_same_quarter():
    # Insurers (MET) tag contract revenue (fees only) beside total "Revenues"
    # (premiums included); both run to the latest quarter. The total is revenue.
    facts = {"facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
            _fact("2026-04-01", "2026-06-30", 728.0, "2026-08-01")]}},
        "Revenues": {"units": {"USD": [
            _fact("2026-04-01", "2026-06-30", 18_000.0, "2026-08-01")]}},
    }}}
    assert edgar.quarterly_revenue(facts, date(2026, 10, 1))[-1]["revenue"] == 18_000.0


def test_eps_uses_income_to_common_shareholders_when_net_income_tag_is_stale():
    # CAT: NetIncomeLoss stopped in 2011; later filings tag income to common holders.
    q = [("2025-10-01", "2025-12-31", 2.0, "2026-02-15"), ("2026-01-01", "2026-03-31", 2.0, "2026-05-01"),
         ("2026-04-01", "2026-06-30", 2.0, "2026-08-01"), ("2026-07-01", "2026-09-30", 2.0, "2026-11-01")]
    facts = {"facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": [_fact("2011-07-01", "2011-09-30", 1.0, "2011-11-01")]}},
        "NetIncomeLossAvailableToCommonStockholdersBasic": {"units": {"USD": [_fact(*f) for f in q]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            _fact("2026-07-01", "2026-09-30", 4.0, "2026-11-01")]}},
    }}}
    eps = edgar.ttm_gaap_eps(facts, date(2026, 12, 1))
    assert eps["end"] == date(2026, 9, 30) and eps["eps"] == pytest.approx(2.0)


def test_extract_outlook_handles_heading_variants():
    text = "Results\nRevenue grew.\nFinancial Outlook:\nRevenue of $935M.\n" \
           "These statements are forward-looking and may differ.\nMore."
    out = edgar.extract_outlook(text)
    assert out.startswith("Financial Outlook")
    assert "$935M" in out and "may differ" not in out
    assert edgar.extract_outlook("No guidance section here at all, sorry.") is None


def test_extract_outlook_skips_disclaimer_paragraph_under_heading():
    # Shopify style: the first paragraph cross-refers to "Forward-looking Statements".
    text = ("Results\n2026 Outlook\nThe outlook that follows is forward-looking information. "
            "See \"Forward-looking Statements\" at the end of this press release.\n"
            "For the third quarter of 2026, we expect:\n"
            "• Revenue to grow at a low-thirties percentage rate;\n"
            "Forward-looking Statements\nBoilerplate.")
    out = edgar.extract_outlook(text)
    assert "low-thirties" in out and "Boilerplate" not in out


def test_receivables_fall_back_to_other_tags(monkeypatch):
    facts = {"facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
            _fact("2026-04-01", "2026-06-30", 3_583.0, "2026-08-05")]}},
        "AccountsAndOtherReceivablesNetCurrent": {"units": {"USD": [
            _fact(None, "2026-06-30", 466.0, "2026-08-05")]}},
    }}}
    monkeypatch.setattr(edgar, "lookup_cik", lambda t: 1)
    monkeypatch.setattr(edgar, "_company_facts", lambda c: facts)
    monkeypatch.setattr(edgar, "_submissions", lambda c: {})
    monkeypatch.setattr(edgar, "latest_earnings_release", lambda c, d: None)
    snap = edgar.get_company_snapshot("SHOP", date(2026, 9, 1))
    assert snap["quarters"][-1]["receivables"] == 466.0


def test_html_to_text_strips_scripts_and_controls():
    raw = "<p>Hello</p><script>ignore()</script><div>W\x07orld&amp;</div>"
    assert edgar._html_to_text(raw) == "Hello\nW orld&"


def test_latest_earnings_release_respects_filed_date(monkeypatch):
    subs = {"filings": {"recent": {
        "form": ["8-K", "8-K", "10-Q"],
        "items": ["2.02,9.01", "2.02,9.01", ""],
        "filingDate": ["2026-09-03", "2026-05-26", "2026-06-01"],
        "accessionNumber": ["0001-26-000156", "0001-26-000095", "0001-26-000100"],
    }}}
    fetched = []
    monkeypatch.setattr(edgar, "_submissions", lambda cik: subs)

    def fake_fetch(url):
        fetched.append(url)
        if url.endswith("index.json"):
            return b'{"directory": {"item": [{"name": "zs-04302026_991.htm"}]}}'
        return b"<p>Exhibit 99.1 Q3 results</p><p>Outlook</p><p>Q4 revenue $875M.</p>"

    monkeypatch.setattr(edgar, "_fetch", fake_fetch)
    rel = edgar.latest_earnings_release(1713683, date(2026, 8, 1))
    assert rel["filed"] == date(2026, 5, 26)
    assert "000126000095" in fetched[0]
    assert "$875M" in rel["outlook"]


def test_latest_earnings_release_finds_spelled_out_exhibit_name(monkeypatch):
    subs = {"filings": {"recent": {"form": ["8-K"], "items": ["2.02"],
                                   "filingDate": ["2026-08-05"],
                                   "accessionNumber": ["0001-26-000046"]}}}
    monkeypatch.setattr(edgar, "_submissions", lambda cik: subs)
    names = ["shop-20260805.htm", "exhibit991pressreleaseq220.htm"]

    def fake_fetch(url):
        if url.endswith("index.json"):
            return ('{"directory": {"item": [%s]}}'
                    % ", ".join('{"name": "%s"}' % n for n in names)).encode()
        return b"<p>2026 Outlook</p><p>For Q3 we expect revenue growth in the low thirties.</p>"

    monkeypatch.setattr(edgar, "_fetch", fake_fetch)
    rel = edgar.latest_earnings_release(1594805, date(2026, 9, 1))
    assert rel["url"].endswith("exhibit991pressreleaseq220.htm")
    assert "low thirties" in rel["outlook"]


class _Resp:
    def __init__(self, chunks, redirect=False):
        self._chunks, self.is_redirect, self.closed = chunks, redirect, False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield from self._chunks

    def close(self):
        self.closed = True


def test_fetch_does_not_follow_redirects(monkeypatch):
    monkeypatch.setenv("SEC_EDGAR_USER_AGENT", "TA test@example.com")
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw)
        return _Resp([], redirect=True)

    monkeypatch.setattr(edgar.requests, "get", fake_get)
    with pytest.raises(ValueError, match="redirected"):
        edgar._fetch("https://data.sec.gov/x.json")
    assert seen["allow_redirects"] is False


def test_fetch_caps_response_size(monkeypatch):
    monkeypatch.setenv("SEC_EDGAR_USER_AGENT", "TA test@example.com")
    monkeypatch.setattr(edgar, "MAX_RESPONSE_BYTES", 10)
    monkeypatch.setattr(edgar.requests, "get", lambda url, **kw: _Resp([b"123456", b"789012"]))
    with pytest.raises(ValueError, match="exceeds"):
        edgar._fetch("https://data.sec.gov/x.json")
    monkeypatch.setattr(edgar.requests, "get", lambda url, **kw: _Resp([b"12345"]))
    assert edgar._fetch("https://data.sec.gov/x.json") == b"12345"


def test_ttm_gaap_eps_uses_annual_shares_for_fiscal_q4():
    facts = {"facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": [
            _fact("2025-08-01", "2025-10-31", -11.6, "2025-12-03"),
            _fact("2025-11-01", "2026-01-31", -34.3, "2026-02-27"),
            _fact("2026-02-01", "2026-04-30", -13.9, "2026-05-28"),
            _fact("2025-08-01", "2026-07-31", -63.2, "2026-09-03", "10-K"),
        ]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            _fact("2025-08-01", "2026-07-31", 160.2, "2026-09-03", "10-K"),
        ]}},
    }}}
    eps = edgar.ttm_gaap_eps(facts, date(2026, 10, 30))
    assert eps["end"] == date(2026, 7, 31)
    assert eps["net_income"] == pytest.approx(-63.2)
    assert eps["eps"] == pytest.approx(-63.2 / 160.2)
    # Before the 10-K, Q4 net income is unknown: no TTM figure.
    assert edgar.ttm_gaap_eps(facts, date(2026, 8, 15)) is None


# Cash-flow items: only year-to-date totals in 10-Qs (calendar fiscal year).
CASH_FACTS = {"facts": {"us-gaap": {
    "PaymentsForRepurchaseOfCommonStock": {"units": {"USD": [
        _fact("2025-01-01", "2025-06-30", 0.0, "2025-08-06"),
        _fact("2025-01-01", "2025-09-30", 0.0, "2025-11-05"),
        _fact("2025-01-01", "2025-12-31", 100.0, "2026-02-15", "10-K"),
        _fact("2026-01-01", "2026-03-31", 491.0, "2026-05-07"),
        _fact("2026-01-01", "2026-06-30", 1_911.0, "2026-08-06"),
    ]}},
    "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [
        _fact("2025-01-01", "2025-09-30", 1_200.0, "2025-11-05"),
        _fact("2025-01-01", "2025-12-31", 2_000.0, "2026-02-15", "10-K"),
        _fact("2026-01-01", "2026-03-31", 481.0, "2026-05-07"),
        _fact("2026-01-01", "2026-06-30", 1_139.0, "2026-08-06"),
    ]}},
    "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": [
        _fact("2025-01-01", "2025-09-30", 30.0, "2025-11-05"),
        _fact("2025-01-01", "2025-12-31", 40.0, "2026-02-15", "10-K"),
        _fact("2026-01-01", "2026-03-31", 5.0, "2026-05-07"),
        _fact("2026-01-01", "2026-06-30", 9.0, "2026-08-06"),
    ]}},
}}}


def test_quarters_derived_from_year_to_date_totals():
    q = edgar.quarterly_flow(CASH_FACTS, ("PaymentsForRepurchaseOfCommonStock",), date(2026, 9, 1))
    assert q[(date(2026, 4, 1), date(2026, 6, 30))] == pytest.approx(1_420.0)
    assert q[(date(2025, 10, 1), date(2025, 12, 31))] == pytest.approx(100.0)


def test_buybacks_ttm_built_from_10q_year_to_date():
    # FY2025 10-K shows only $100 of buybacks; H1 2026 10-Qs show $1,911 more.
    ttm = edgar._ttm_or_annual(CASH_FACTS, edgar.BUYBACK_CONCEPTS, date(2026, 9, 1))
    assert ttm == {"end": date(2026, 6, 30), "value": pytest.approx(2_011.0), "period": "ttm"}
    # Before the H1 10-Q only three quarters are derivable: the Q1 year-to-date
    # total is fresher than the FY2025 10-K, so it is shown (never "none").
    ytd = edgar._ttm_or_annual(CASH_FACTS, edgar.BUYBACK_CONCEPTS, date(2026, 6, 1))
    assert ytd == {"end": date(2026, 3, 31), "value": pytest.approx(491.0),
                   "period": "ytd", "months": 3}
    fy = edgar._ttm_or_annual(CASH_FACTS, edgar.BUYBACK_CONCEPTS, date(2026, 3, 1))
    assert fy["period"] == "fy" and fy["value"] == pytest.approx(100.0)


def test_ttm_free_cash_flow():
    facts = {"facts": {"us-gaap": {
        k: {"units": {"USD": [
            _fact("2025-07-01", "2025-09-30", v[0], "2025-11-05"),
            _fact("2025-10-01", "2025-12-31", v[1], "2026-02-15", "10-K"),
            _fact("2026-01-01", "2026-03-31", v[2], "2026-05-07"),
            _fact("2026-01-01", "2026-06-30", v[2] + v[3], "2026-08-06"),
        ]}} for k, v in (("NetCashProvidedByUsedInOperatingActivities", (500.0, 738.0, 481.0, 658.0)),
                         ("PaymentsToAcquirePropertyPlantAndEquipment", (8.0, 8.0, 5.0, 4.0)))
    }}}
    fcf = edgar.ttm_free_cash_flow(facts, date(2026, 9, 1))
    assert fcf["end"] == date(2026, 6, 30)
    assert fcf["ocf"] == pytest.approx(2_377.0)
    assert fcf["fcf"] == pytest.approx(2_377.0 - 25.0)


@pytest.mark.parametrize("capex_tag", ["PaymentsToAcquireProductiveAssets",
                                       "PaymentsForCapitalImprovements"])
def test_free_cash_flow_reads_other_common_capex_tags(capex_tag):
    # Large filers (e.g. Amazon) tag capex as productive assets; REITs as capital improvements.
    facts = {"facts": {"us-gaap": {
        k: {"units": {"USD": [
            _fact("2025-07-01", "2025-09-30", v[0], "2025-11-05"),
            _fact("2025-10-01", "2025-12-31", v[1], "2026-02-15", "10-K"),
            _fact("2026-01-01", "2026-03-31", v[2], "2026-05-07"),
            _fact("2026-01-01", "2026-06-30", v[2] + v[3], "2026-08-06"),
        ]}} for k, v in (("NetCashProvidedByUsedInOperatingActivities", (500.0, 738.0, 481.0, 658.0)),
                         (capex_tag, (8.0, 8.0, 5.0, 4.0)))
    }}}
    assert edgar.ttm_free_cash_flow(facts, date(2026, 9, 1))["fcf"] == pytest.approx(2_377.0 - 25.0)


def test_headline_shortened_at_sentence_boundary():
    text = "Shopify reports results. " + "AI representation grew strongly " * 20
    out = edgar._shorten(text, limit=100)
    assert out == "Shopify reports results. [shortened by TradingAgents]"
    assert edgar._shorten("Short headline") == "Short headline"


# ONTO-style: new convertible notes with a conversion price tagged at the same date.
CONVERT_FACTS = {"facts": {"us-gaap": {
    "ConvertibleLongTermNotesPayable": {"units": {"USD": [
        _fact(None, "2026-06-30", 1_471.7e6, "2026-08-06"),
    ]}},
    "ConvertibleNotesPayableCurrent": {"units": {"USD": [
        _fact(None, "2026-06-30", 10.0e6, "2026-08-06"),
    ]}},
    "DebtInstrumentConvertibleConversionPrice1": {"units": {"USD/shares": [
        _fact(None, "2024-07-31", 150.8, "2024-09-10", "10-K"),
        _fact(None, "2026-06-30", 254.53, "2026-08-06"),
    ]}},
    "PaymentsForProceedsFromHedgeFinancingActivities": {"units": {"USD": [
        _fact("2026-01-04", "2026-06-30", 88.9e6, "2026-08-06"),
    ]}},
}}}


def test_convertible_notes_sum_parts_and_take_same_date_conversion_price():
    notes = edgar.convertible_notes(CONVERT_FACTS, date(2026, 10, 30))
    assert notes["end"] == date(2026, 6, 30)
    assert notes["value"] == pytest.approx(1_481.7e6)
    assert notes["conversion_price"] == 254.53
    assert notes["hedge_payments"]["value"] == pytest.approx(88.9e6)


def test_convertible_conversion_price_from_older_notes_is_not_reused():
    facts = {"facts": {"us-gaap": {
        "ConvertibleLongTermNotesPayable": CONVERT_FACTS["facts"]["us-gaap"]["ConvertibleLongTermNotesPayable"],
        "DebtInstrumentConvertibleConversionPrice1": {"units": {"USD/shares": [
            _fact(None, "2024-07-31", 150.8, "2024-09-10", "10-K")]}},
    }}}
    notes = edgar.convertible_notes(facts, date(2026, 10, 30))
    assert notes["conversion_price"] is None


def test_convertible_notes_point_in_time_and_zero_balance():
    assert edgar.convertible_notes(CONVERT_FACTS, date(2026, 8, 1)) is None  # not yet filed
    zero = {"facts": {"us-gaap": {"ConvertibleDebtCurrent": {"units": {"USD": [
        _fact(None, "2025-12-31", 0.0, "2026-02-15", "10-K")]}}}}}
    assert edgar.convertible_notes(zero, date(2026, 10, 30)) is None


# MNTN-style: capex tagged only as capitalised software; cash newer than the vendor.
SOFTWARE_FACTS = {"facts": {"us-gaap": {
    "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [
        _fact("2025-07-01", "2025-09-30", 9.3, "2025-11-05"),
        _fact("2025-01-01", "2025-12-31", 60.0, "2026-02-20", "10-K"),
        _fact("2025-01-01", "2025-09-30", 30.4, "2025-11-05"),
        _fact("2026-01-01", "2026-03-31", 7.1, "2026-05-07"),
        _fact("2026-01-01", "2026-06-30", 34.0, "2026-08-06"),
        _fact("2026-01-01", "2026-09-30", 43.5, "2026-11-10"),
    ]}},
    "PaymentsToDevelopSoftware": {"units": {"USD": [
        _fact("2025-07-01", "2025-09-30", 3.0, "2025-11-05"),
        _fact("2025-01-01", "2025-12-31", 12.0, "2026-02-20", "10-K"),
        _fact("2025-01-01", "2025-09-30", 8.7, "2025-11-05"),
        _fact("2026-01-01", "2026-03-31", 3.4, "2026-05-07"),
        _fact("2026-01-01", "2026-06-30", 7.0, "2026-08-06"),
        _fact("2026-01-01", "2026-09-30", 9.4, "2026-11-10"),
    ]}},
    "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [
        _fact(None, "2026-06-30", 237.3, "2026-08-06"),
        _fact(None, "2026-09-30", 252.3, "2026-11-10"),
    ]}},
    "MarketableSecuritiesCurrent": {"units": {"USD": [
        _fact(None, "2026-09-30", 10.0, "2026-11-10"),
    ]}},
}}}


def test_fcf_counts_capitalised_software_as_capex():
    fcf = edgar.ttm_free_cash_flow(SOFTWARE_FACTS, date(2026, 11, 11))
    # OCF TTM: Q4'25 (60.0-30.4) + 43.5 = 73.1; software: (12.0-8.7) + 9.4 = 12.7
    assert fcf["end"] == date(2026, 9, 30)
    assert fcf["ocf"] == pytest.approx(73.1)
    assert fcf["capex_parts"] == {"capitalised software": pytest.approx(12.7)}
    assert fcf["fcf"] == pytest.approx(60.4)


def test_latest_liquidity_is_point_in_time():
    assert edgar.latest_liquidity(SOFTWARE_FACTS, date(2026, 11, 11)) == {
        "end": date(2026, 9, 30), "cash": 252.3, "sti": 10.0}
    before = edgar.latest_liquidity(SOFTWARE_FACTS, date(2026, 11, 9))  # Q3 10-Q not yet filed
    assert before == {"end": date(2026, 6, 30), "cash": 237.3, "sti": None}


# ── Earnings release: locating the exhibit ──────────────────────────────────
# Layouts below are modelled on real 8-K filings checked on sec.gov (2026-12).

_SUBS_ONE_8K = {"filings": {"recent": {"form": ["8-K"], "items": ["2.02,9.01"],
                                       "filingDate": ["2026-10-21"],
                                       "accessionNumber": ["0001-26-000052"]}}}


def _headers_page(*docs):
    """The filing's ``-index-headers.html``: SGML document list, HTML-escaped."""
    body = "".join(f"&lt;DOCUMENT&gt;\n&lt;TYPE&gt;{t}\n&lt;SEQUENCE&gt;{i}\n&lt;FILENAME&gt;{n}\n"
                   f"&lt;DESCRIPTION&gt;{t}\n&lt;/DOCUMENT&gt;\n" for i, (t, n) in enumerate(docs, 1))
    return f"<html><body><pre>{body}</pre></body></html>".encode()


def _release_fetch(monkeypatch, headers, names, release=b"<p>Outlook</p><p>Revenue $8.6B.</p>"):
    fetched = []
    monkeypatch.setattr(edgar, "_submissions", lambda cik: _SUBS_ONE_8K)

    def fake_fetch(url):
        fetched.append(url)
        if url.endswith("-index-headers.html"):
            if headers is None:
                raise RuntimeError("404")
            return headers
        if url.endswith("index.json"):
            return ('{"directory": {"item": [%s]}}'
                    % ", ".join('{"name": "%s"}' % n for n in names)).encode()
        return release

    monkeypatch.setattr(edgar, "_fetch", fake_fetch)
    return fetched


def test_release_found_by_document_type_when_file_name_gives_no_clue(monkeypatch):
    # Names such as "q3fy27pr.htm" or "lrcx_exhibitx991xq1x2027.htm" carry no
    # recognisable "ex99.1"; the filing's own document list says which file it is.
    headers = _headers_page(("8-K", "co-20261021.htm"), ("EX-99.1", "q3fy27pr.htm"),
                            ("EX-99.2", "q3fy27cfocommentary.htm"))
    fetched = _release_fetch(monkeypatch, headers, ["co-20261021.htm", "q3fy27pr.htm"])
    rel = edgar.latest_earnings_release(1, date(2026, 12, 14))
    assert rel["url"].endswith("/q3fy27pr.htm")
    assert rel["exhibit"] == "q3fy27pr.htm"
    assert "$8.6B" in rel["outlook"]
    assert "000126000052/0001-26-000052-index-headers.html" in fetched[0]


def test_release_found_when_exhibit_type_is_unnumbered_ex99(monkeypatch):
    headers = _headers_page(("8-K", "co-20261021.htm"), ("EX-99", "erq3.htm"))
    _release_fetch(monkeypatch, headers, ["co-20261021.htm", "erq3.htm"])
    assert edgar.latest_earnings_release(1, date(2026, 12, 14))["exhibit"] == "erq3.htm"


def test_release_falls_back_to_file_names_when_document_list_unavailable(monkeypatch):
    _release_fetch(monkeypatch, None, ["co-20261021.htm", "exhibit991pressrelease.htm"])
    rel = edgar.latest_earnings_release(1, date(2026, 12, 14))
    assert rel["exhibit"] == "exhibit991pressrelease.htm"


def test_release_not_located_is_reported_as_such(monkeypatch):
    headers = _headers_page(("8-K", "co-20261021.htm"), ("EX-99.1", "slides.pdf"))
    _release_fetch(monkeypatch, headers, ["co-20261021.htm", "slides.pdf"])
    rel = edgar.latest_earnings_release(1, date(2026, 12, 14))
    assert rel["exhibit"] is None and rel["outlook"] is None


def test_release_file_name_from_document_list_cannot_leave_the_filing_folder(monkeypatch):
    headers = _headers_page(("EX-99.1", "../../evil.htm"))
    fetched = _release_fetch(monkeypatch, headers, ["co-20261021.htm"])
    rel = edgar.latest_earnings_release(1, date(2026, 12, 14))
    assert rel["exhibit"] is None
    assert not any("evil" in u for u in fetched)


# ── Earnings release: which 8-K is the latest release ───────────────────────
# The EDGAR index can list an earnings 8-K under Item 9.01 only although the
# filing itself says "Item 2.02" (seen on a real Q3 2026 release, 2026-12).

_Q2_RELEASE = ("2026-08-06", "8-K", "2.02,8.01", "0001-26-000072", "2026-08-06")
_Q2_10Q = ("2026-08-06", "10-Q", "", "0001-26-000074", "2026-06-30")
_Q3_RELEASE_UNTAGGED = ("2026-11-05", "8-K", "9.01", "0002-26-070471", "2026-11-05")
_Q3_10Q = ("2026-11-05", "10-Q", "", "0002-26-070475", "2026-09-30")


def _index(*rows):
    """EDGAR index rows: (filing date, form, items, accession, report date)."""
    keys = ("filingDate", "form", "items", "accessionNumber", "reportDate")
    return {"filings": {"recent": {k: [r[i] for r in rows] for i, k in enumerate(keys)}}}


def _filings_fetch(monkeypatch, subs, main_docs):
    """Serve each filing's document list, 8-K text and press release.

    ``main_docs`` maps a filing folder (accession digits) to its 8-K text."""
    fetched = []
    monkeypatch.setattr(edgar, "_submissions", lambda cik: subs)

    def fake_fetch(url):
        fetched.append(url)
        folder = url.split("/")[-2]
        if url.endswith("-index-headers.html"):
            return _headers_page(("8-K", "main.htm"), ("EX-99.1", "release.htm"))
        if url.endswith("/main.htm"):
            return main_docs[folder].encode()
        return f"<p>Outlook</p><p>Guidance from filing {folder}.</p>".encode()

    monkeypatch.setattr(edgar, "_fetch", fake_fetch)
    return fetched


def test_release_found_when_index_omits_item_2_02(monkeypatch):
    subs = _index(_Q3_10Q, _Q3_RELEASE_UNTAGGED, _Q2_10Q, _Q2_RELEASE)
    _filings_fetch(monkeypatch, subs, {
        "000226070471": "<p>Item&#160;2.02. Results of Operations and Financial Condition.</p>"
                        "<p>Item 9.01 - Financial Statements and Exhibits</p>"})
    rel = edgar.latest_earnings_release(1, date(2026, 12, 14))
    assert rel["filed"] == date(2026, 11, 5)
    assert "000226070471" in rel["outlook"]


def test_exhibit_8k_that_does_not_report_results_is_passed_over(monkeypatch):
    # A newer 8-K carrying a press release about something else (Item 8.01).
    other = ("2026-08-20", "8-K", "8.01,9.01", "0001-26-000080", "2026-08-20")
    fetched = _filings_fetch(monkeypatch, _index(other, _Q2_10Q, _Q2_RELEASE),
                             {"000126000080": "<p>Item 8.01 Other Events.</p>"})
    rel = edgar.latest_earnings_release(1, date(2026, 9, 1))
    assert any(u.endswith("000126000080/main.htm") for u in fetched)  # it was checked
    assert rel["filed"] == date(2026, 8, 6)
    assert "000126000072" in rel["outlook"]


def test_older_untagged_8k_is_not_read_when_the_tagged_release_is_newer(monkeypatch):
    older = ("2026-07-01", "8-K", "8.01,9.01", "0001-26-000060", "2026-07-01")
    fetched = _filings_fetch(monkeypatch, _index(_Q2_10Q, _Q2_RELEASE, older), {})
    edgar.latest_earnings_release(1, date(2026, 9, 1))
    assert not any("000126000060" in u for u in fetched)


def test_release_older_than_latest_reported_quarter_is_not_quoted(monkeypatch):
    # The Q3 10-Q is public but no Q3 release can be found. The Q2 release's
    # guidance is out of date and must not be presented as the latest.
    fetched = _filings_fetch(monkeypatch, _index(_Q3_10Q, _Q2_10Q, _Q2_RELEASE), {})
    rel = edgar.latest_earnings_release(1, date(2026, 12, 14))
    assert rel["filed"] == date(2026, 8, 6)
    assert rel.get("predates_period") == date(2026, 9, 30)
    assert rel["outlook"] is None and rel["headline"] is None
    assert not any(u.endswith("release.htm") for u in fetched)


# ── Earnings release: finding the outlook section ───────────────────────────

_OPENING = ("CITY, October 21, 2026 - Example Corp today announced financial results for the "
            "quarter ended September 27, 2026, with revenue, margins and earnings per share "
            "described below together with highlights for the quarter and the fiscal year.")


def test_outlook_ignores_summary_bullets_that_mention_guidance():
    text = (f"Example Corp Reports Results\n{_OPENING}\n"
            "• Raised FY27 revenue and EPS guidance\n• Record revenue\n"
            "Financial Results\nRevenue was $14.9B.\n"
            "Guidance\nQ2 revenue of $15.0B to $15.2B.\nForward-Looking Statements\nLegal.")
    out = edgar.extract_outlook(text)
    assert out.startswith("Guidance")
    assert "$15.0B" in out and "Record revenue" not in out


def test_outlook_ignores_title_lines_above_the_opening_paragraph():
    text = ("Example Corp Announces Third Quarter Results\nUpdates Fiscal 2026 Guidance\n"
            f"{_OPENING}\nSales were $41B.\n"
            "Fiscal 2026 Guidance\n• Total sales growth of approximately 4.5%\n"
            "Forward-Looking Statements\nLegal.")
    out = edgar.extract_outlook(text)
    assert out.startswith("Fiscal 2026 Guidance")
    assert "4.5%" in out and "today announced" not in out


def test_outlook_heading_may_carry_words_after_the_keyword():
    for heading in ("CFO Outlook Commentary", "Guidance for Q3 FY 2027"):
        text = (f"Example Corp Reports Results\n{_OPENING}\nRevenue was $50B.\n"
                f"{heading}\nWe expect revenue of $56B to $59B.\n"
                "Forward-Looking Statements\nLegal.")
        out = edgar.extract_outlook(text)
        assert out is not None and out.startswith(heading), heading
        assert "$56B" in out


def test_outlook_prose_mention_of_guidance_is_not_a_heading():
    text = (f"Example Corp Reports Results\n{_OPENING}\n"
            "Management will discuss guidance on the call.\nRevenue was $50B.")
    assert edgar.extract_outlook(text) is None


def test_outlook_keeps_guidance_table_rows():
    text = (f"Example Corp Reports Results\n{_OPENING}\n"
            "Outlook\nFor the quarter ending December 27, 2026, the company is providing "
            "the following guidance:\nU.S. GAAP Reconciling Items Non-GAAP\n"
            "Revenue $8.60 Billion +/- $400 Million — $8.60 Billion +/- $400 Million\n"
            "Gross margin 52.5% +/- 1% $ 2.7 Million 52.5% +/- 1%\n"
            "Use of Non-GAAP Financial Results\nLegal.")
    out = edgar.extract_outlook(text)
    assert "Gross margin 52.5% +/- 1%" in out
    assert out.splitlines()[-1].startswith("Gross margin")


def test_outlook_title_line_still_used_when_nothing_better_exists():
    # Hard-wrapped releases have no long opening paragraph; and some releases
    # only mention guidance in the title block. Keep what was found before.
    wrapped = "Example Corp Results\nFull-Year 2026 Financial Outlook\nSales $66.8B to $67.3B.\nMore."
    assert edgar.extract_outlook(wrapped).startswith("Full-Year 2026 Financial Outlook")
    title_only = f"Example Corp Results\n• Raises 2026 Guidance\n{_OPENING}\nRevenue was $9B."
    assert edgar.extract_outlook(title_only).startswith("• Raises 2026 Guidance")


# ── Earnings release: where quoted text is cut ──────────────────────────────

def test_outlook_ends_on_a_whole_line_before_boilerplate():
    text = ("Current Outlook\nFor Q4 we expect:\nRevenue of about $9.0B.\nGross margin about 55%.\n"
            "Teleconference\nThe company will hold a conference call at 5:00 p.m.\nMore.")
    out = edgar.extract_outlook(text)
    assert "will hold" not in out
    assert out.splitlines()[-1] == "Teleconference"
    assert "shortened" not in out


def test_outlook_cut_inside_a_paragraph_ends_at_a_sentence_and_says_so():
    text = ("Guidance\nFor Q4 we expect:\nRevenue of $10B is expected. Our guidance includes "
            "GAAP and non-GAAP financial measures. More detail follows.\nTable.")
    out = edgar.extract_outlook(text)
    assert out.endswith("Revenue of $10B is expected. [shortened by TradingAgents]")


def test_outlook_over_length_cap_ends_at_a_sentence_and_says_so():
    text = "Outlook\nFor Q4 we expect:\n" + "Revenue is expected to grow in every segment. " * 120
    out = edgar.extract_outlook(text)
    assert out.endswith("every segment. [shortened by TradingAgents]")
    assert len(out) <= edgar.OUTLOOK_MAX_CHARS + 40


def test_headline_keeps_reported_results_beyond_the_old_400_char_cut(monkeypatch):
    intro = "Example Corp today announced results for the quarter. " * 12  # ~650 chars
    release = (f"<p>Exhibit 99.1</p><p>{intro}</p><p>GAAP diluted EPS was $1.18 and non-GAAP "
               "diluted EPS was $1.23.</p><p>Outlook</p><p>Revenue $8.6B.</p>").encode()
    _release_fetch(monkeypatch, _headers_page(("EX-99.1", "pr.htm")), ["pr.htm"], release)
    rel = edgar.latest_earnings_release(1, date(2026, 12, 14))
    assert "non-GAAP diluted EPS was $1.23." in rel["headline"]


def test_headline_without_sentence_ends_is_cut_at_a_line_end():
    text = "\n".join(f"Revenue item {i} of ${i} billion" for i in range(40))
    out = edgar._shorten(text, limit=100)
    assert out.endswith("billion [shortened by TradingAgents]")


def test_headline_taken_from_top_when_release_has_no_exhibit_label(monkeypatch):
    # About half of the real releases checked do not contain the words "Exhibit 99.1".
    release = b"<p>Example Corp Reports Record Revenue of $57.0 Billion</p><p>Outlook</p><p>Up.</p>"
    _release_fetch(monkeypatch, _headers_page(("EX-99.1", "pr.htm")), ["pr.htm"], release)
    rel = edgar.latest_earnings_release(1, date(2026, 12, 14))
    assert rel["headline"].startswith("Example Corp Reports Record Revenue of $57.0 Billion")


# ── Lookup failures are reported, not mistaken for answers ──────────────────

def test_8k_that_could_not_be_opened_is_reported_not_skipped(monkeypatch):
    # The newer Q3 8-K's text cannot be fetched: the Q2 release must not be
    # quoted as if it were the latest without saying a newer one went unchecked.
    other = ("2026-08-20", "8-K", "9.01", "0001-26-000080", "2026-08-20")
    _filings_fetch(monkeypatch, _index(other, _Q2_10Q, _Q2_RELEASE), {})  # main.htm missing -> KeyError
    rel = edgar.latest_earnings_release(1, date(2026, 9, 1))
    assert rel["filed"] == date(2026, 8, 6)
    assert rel["unchecked_8ks"] == 1


def test_financial_targets_heading_is_read_as_guidance():
    text = ("Example Corp reports record revenue\n" + "x" * 250 + "\n"
            "Financial Targets\nQ1 revenue of $6.25 billion to $6.30 billion.\n"
            "Forward-Looking Statements\nThis release contains...")
    out = edgar.extract_outlook(text)
    assert out and "$6.25 billion" in out


def test_corrupt_cache_file_is_fetched_again(tmp_path, monkeypatch):
    monkeypatch.setattr(edgar, "_cache_dir", lambda: tmp_path)
    (tmp_path / "facts_1.json").write_text('{"facts": {"us-gaap"', encoding="utf-8")  # cut short
    monkeypatch.setattr(edgar, "_fetch", lambda url: b'{"facts": {}}')
    assert edgar._cached_json("https://data.sec.gov/x", "facts_1.json", edgar._FACTS_TTL) == {"facts": {}}
    assert (tmp_path / "facts_1.json").read_text(encoding="utf-8") == '{"facts": {}}'
    assert not list(tmp_path.glob("*.tmp"))


def test_fund_without_company_facts_is_not_an_operating_filer(monkeypatch):
    # SPY has a CIK but no XBRL company facts (404): a clear "no data", not an error.
    import requests

    def not_found(cik):
        resp = requests.Response()
        resp.status_code = 404
        raise requests.HTTPError("404 Client Error", response=resp)

    monkeypatch.setattr(edgar, "lookup_cik", lambda t: 884394)
    monkeypatch.setattr(edgar, "_company_facts", not_found)
    assert edgar.get_company_snapshot("SPY", date(2026, 12, 14)) is None
