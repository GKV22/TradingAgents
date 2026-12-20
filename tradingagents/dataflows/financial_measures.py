"""Reproducible SEC calculations. Monetary values are whole USD, ratios are fractions."""
import math
from datetime import date, timedelta

import pandas as pd

from . import sec_edgar as sec

FLOWS = {
    "revenue": sec.REVENUE_CONCEPTS, "earnings": sec.NET_INCOME_CONCEPTS,
    "gross_profit": ("GrossProfit",), "operating_income": ("OperatingIncomeLoss",),
    "da": ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization"),
    "interest": ("InterestExpenseNonOperating", "InterestExpense"),
    "tax": ("IncomeTaxExpenseBenefit",),
    "pretax": ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",),
    "ocf": sec.OCF_CONCEPTS, "sbc": sec.SBC_CONCEPTS, "buybacks": sec.BUYBACK_CONCEPTS,
    "dividends": ("PaymentsOfDividendsCommonStock",),
}
BALANCE = {
    "equity": "StockholdersEquity", "current_assets": "AssetsCurrent",
    "current_liabilities": "LiabilitiesCurrent", "cash": sec.CASH_CONCEPTS[0],
    "debt_current": "LongTermDebtCurrent", "debt_long": "LongTermDebtNoncurrent",
    "short_borrowings": "ShortTermBorrowings", "assets": "Assets",
    "shares": "CommonStockSharesOutstanding",
}
SHARES = "WeightedAverageNumberOfDilutedSharesOutstanding"


def freeze(facts, as_of):
    """Keep reproducible filed inputs, including tag, unit, period, filing and accession."""
    tags = {tag for group in FLOWS.values() for tag in group}
    tags.update(BALANCE.values(), sec.CAPEX_CONCEPTS, sec.SOFTWARE_CAPEX_CONCEPTS, (SHARES,))
    out = {}
    for tag in sorted(tags):
        unit = "shares" if tag in (SHARES, BALANCE["shares"]) else "USD"
        rows = [{k: row[k] for k in ("start", "end", "filed", "val", "accn") if k in row}
                for row in sec._entries(facts, tag, as_of, unit)
                if (as_of - date.fromisoformat(row["end"])).days <= 1100]
        if rows:
            out[tag] = {"units": {unit: rows}}
    return {"facts": {"us-gaap": out}}


def ratio(num, den):
    if num is not None and den is not None and den > 0:
        return num / den


def calculate(frozen, as_of, end, financial=False):
    """Match every trailing flow to the very same four fiscal windows."""
    if not end or not 0 <= (as_of - end).days <= 200:
        return {}
    flows = {name: sec.quarterly_flow(frozen, tags, as_of, prefer_larger=name == "revenue")
             for name, tags in FLOWS.items()}
    windows = sorted(flows["revenue"] or flows["earnings"], key=lambda p: p[1])[-4:]
    if not sec.valid_year(windows) or windows[-1][1] != end:
        return {}
    start = windows[0][0] - timedelta(days=1)
    m = {}
    for key, data in flows.items():
        periods = sorted(data, key=lambda p: p[1])
        if periods[-4:] != windows:
            continue
        m[key] = sum(data[p] for p in windows)
        prior = periods[-8:-4]
        if (key in ("revenue", "earnings") and sec.valid_year(prior)
                and prior[-1][1] == start and sum(data[p] for p in prior) > 0):
            m[key + "_growth"] = m[key] / sum(data[p] for p in prior) - 1

    def balances(day):
        return {name: row["val"] for name, tag in BALANCE.items()
                for row in sec._entries(frozen, tag, as_of, "shares" if name == "shares" else "USD")
                if not row.get("start") and row["end"] == day.isoformat()}

    old, now = balances(start), balances(end)
    m["equity"] = now.get("equity")
    if all(b.get("equity", 0) > 0 for b in (old, now)):
        m["roe"] = ratio(m.get("earnings"), (old["equity"] + now["equity"]) / 2)
    if old.get("shares", 0) > 0 and now.get("shares", 0) > 0:
        m["share_change_unadjusted"] = now["shares"] / old["shares"] - 1
    if financial:
        return m

    m["gross_margin"] = ratio(m.get("gross_profit"), m.get("revenue"))
    m["operating_margin"] = ratio(m.get("operating_income"), m.get("revenue"))
    m["interest_coverage"] = ratio(m.get("operating_income"), m.get("interest"))
    m["current_ratio"] = ratio(now.get("current_assets"), now.get("current_liabilities"))
    if "operating_income" in m and "da" in m:
        m["ebitda"] = m["operating_income"] + m["da"]
    if "earnings" in m and "ocf" in m:
        m["accruals"] = m["earnings"] - m["ocf"]
    fcf = sec.ttm_free_cash_flow(frozen, as_of)
    if fcf and fcf["end"] == end and "ocf" in m:
        m["fcf"] = fcf["fcf"]
        m["fcf_conversion"] = ratio(m["fcf"], m.get("earnings"))
    tax = ratio(m.get("tax"), m.get("pretax"))
    keys = ("equity", "debt_current", "debt_long", "short_borrowings", "cash")
    if (tax is not None and 0 <= tax <= 1 and "operating_income" in m
            and all(k in b for b in (old, now) for k in keys)):
        capital = [sum(b[k] for k in keys[:-1]) - b["cash"] for b in (old, now)]
        if min(capital) > 0:
            m["roic"] = m["operating_income"] * (1 - tax) / (sum(capital) / 2)
    return m


def risk(frame, benchmark=None):
    """Use completed, aligned sessions. Never fill a missing benchmark close."""
    prices = frame.set_index("Date")["Close"].tail(253)
    values = {}
    if len(prices) == 253:
        returns = prices.pct_change(fill_method=None).iloc[1:]
        values["volatility"] = float(returns.std() * 252 ** .5)
        values["max_drawdown"] = float((prices / prices.cummax() - 1).min())
        if benchmark is not None:
            b = benchmark.set_index("Date")["Close"].reindex(prices.index)
            br = b.pct_change(fill_method=None).iloc[1:]
            if not br.isna().any() and br.var() > 0:
                values["beta"] = float(returns.cov(br) / br.var())
    if len(frame) >= 15:
        bars = frame.tail(15)
        previous = bars["Close"].shift()
        tr = (pd.concat([bars["High"], previous], axis=1).max(axis=1)
              - pd.concat([bars["Low"], previous], axis=1).min(axis=1))
        values["atr_simple_14"] = float(tr.iloc[1:].mean())
    return values


def revenue_alternatives(frozen, as_of, end):
    """Different filing concepts can refer to different definitions of revenue."""
    matches = {}
    for tag in sec.REVENUE_CONCEPTS:
        value = sec.ttm_flow(frozen, (tag,), as_of)
        if value and value["end"] == end:
            matches[tag] = value["value"]
    return matches if len(set(matches.values())) > 1 else {}


def evidence_panel(frozen, as_of, end, financial=False):
    """Only present comparable, dated supplemental measures. Never guess missing inputs."""
    metrics = calculate(frozen, as_of, end, financial)
    conflicts = revenue_alternatives(frozen, as_of, end)
    if conflicts:
        for key in ("revenue", "revenue_growth", "gross_margin", "operating_margin"):
            metrics.pop(key, None)
    labels = {
        "revenue_growth": "Revenue growth YoY",
        "earnings_growth": "Earnings growth YoY",
        "roe": "Return on average equity",
        "gross_margin": "Gross margin",
        "operating_margin": "Operating margin",
        "fcf_conversion": "FCF conversion",
    }
    amounts = {"earnings": "Net income", "revenue": "Revenue", "equity": "Period-end equity"}
    if not financial:
        amounts.update(ocf="Cash from operations", fcf="Free cash flow", sbc="Share-based compensation")
    values = {k: metrics[k] for k in {**labels, **amounts} if metrics.get(k) is not None}
    lines = [f"{label} {values[k]:.1%}" for k,label in labels.items() if k in values]
    lines.extend(f"{label} USD {values[k]/1e6:,.1f}m" for k,label in amounts.items() if k in values)
    return {"period_end":end.isoformat() if end else None,"basis":"US GAAP","values":values,"revenue_conflicts":conflicts,
            "summary":" | ".join(lines)}


def annual_ifrs(facts, as_of):
    """Keep foreign annual disclosures separate from USD TTM and ADR valuation."""
    result=[]
    for concept in ("Revenue","ProfitLoss","CashFlowsFromUsedInOperatingActivities"):
        units=facts.get("facts",{}).get("ifrs-full",{}).get(concept,{}).get("units",{})
        for currency,rows in units.items():
            if not isinstance(currency,str) or len(currency)!=3 or not currency.isalpha():
                continue
            eligible=[]
            for row in rows:
                start,end,filed=(sec._d(row.get(k)) for k in ("start","end","filed"))
                if (start and end and filed and end <= filed <= as_of and 364 <= (end-start).days+1 <= 371
                        and row.get("form") in ("20-F","20-F/A","40-F","40-F/A") and row.get("accn")
                        and type(row.get("val")) in (float,int) and math.isfinite(row["val"])):
                    eligible.append(row)
            if eligible:
                last=max(eligible,key=lambda r:(r["end"],r["filed"]))
                end=sec._d(last["end"])
                result.append({"concept":concept,"currency":currency,"amount":last["val"],
                               "period_end":last["end"],"filed":last["filed"],"accession":last["accn"],
                               "stale":(as_of-end).days>460})
    return result
