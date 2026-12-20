"""Recompute every saved run's rating from its raw figures, as a second opinion.

This file deliberately imports nothing from the product. A disagreement means one
of the two implementations has a bug. Usage: python scripts/check_ratings.py <folder>
"""

from __future__ import annotations

import json
import math
import re
import sys
from decimal import Decimal
from pathlib import Path

import yaml

SCALE = ["Sell", "Underweight", "Hold", "Overweight", "Buy"]
BASES = {
    "forward_pe": {"common_earnings", "forward_eps"},
    "price_tangible_book": {"tangible_book_per_share"},
    "ev_ebitda": {"ebitda"}, "ev_revenue": {"revenue"},
    "normalized_pe": {"normalized_eps"}, "price_affo": {"affo_per_share"},
    "dividend_discount": {"next_dividend_per_share"},
}
PEER_KEY = {"forward_pe": "forward_pe", "price_tangible_book": "price_book", "ev_ebitda": "ev_ebitda"}



def _num(value):
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return float(value) if ok else None


def _decimal(value):
    if _num(value) is None:
        raise ValueError("missing or invalid number")
    return Decimal(str(value))


def _positive(value):
    number = _decimal(value)
    if number <= 0:
        raise ValueError("nonpositive amount")
    return number


def _shares(facts, assumed):
    count = facts.get("diluted_shares")
    if count is None:
        vendor = ((facts.get("sources") or {}).get("Yahoo Finance") or {}).get("diluted_shares")
        if (_num(vendor) or 0) > 0:
            count = vendor
            assumed.add("diluted share count (Yahoo's figure, not reconciled)")
        else:
            count = facts.get("shares")
            assumed.add("diluted share count (ordinary shares used)")
    return _positive(count)


def _target(method, basis, case, facts, assumed):
    metric = _positive(case.get("metric"))
    if method == "dividend_discount":
        rate, growth = _positive(case.get("discount_rate")), _decimal(case.get("growth_rate"))
        if case.get("multiple") is not None or not -1 < growth < rate:
            raise ValueError("invalid dividend assumptions")
        return metric / (rate - growth)
    if any(case.get(k) is not None for k in ("discount_rate", "growth_rate")):
        raise ValueError("mixed methods")
    value = metric * _positive(case.get("multiple"))
    if method in ("ev_ebitda", "ev_revenue"):
        cash = facts.get("excess_cash")
        if cash is None:
            investments = facts.get("investments")
            if investments is None:
                assumed.add("short-term investments")
                investments = 0
            cash = _decimal(facts.get("cash")) + _decimal(investments)
            assumed.add("excess cash (all cash and short-term investments)")
        else:
            cash = _decimal(cash)
        claims = [_decimal(facts.get("debt"))]
        for key, label in (("preferred", "preferred stock"), ("minority", "minority interests")):
            if facts.get(key) is None:
                assumed.add(label)
            else:
                claims.append(_decimal(facts[key]))
        if min(cash, *claims) < 0:
            raise ValueError("negative cash or claim")
        value += cash - sum(claims)
    if basis in ("common_earnings", "ebitda", "revenue"):
        return value / _shares(facts, assumed)
    return value


def _evidence_step(evidence, problems):
    evidence = evidence or {}
    scores = []
    est = evidence.get("estimates")
    if est is not None:
        change = _num(est.get("change_pct"))
        old, new = _num(est.get("old")), _num(est.get("new"))
        if old is None or old <= 0 or new is None:
            problems.append("forecast change cannot be verified without old and new EPS")
        else:
            raw = round((new - old) * 100 / old, 9)
            if not _close(change, raw, 1e-8):
                problems.append("forecast change differs from raw EPS estimates")
            change = raw
        change = change or 0
        score = 1 if change >= 2 else -1 if change <= -2 else 0
        up, down = _num(est.get("up")), _num(est.get("down"))
        if up is not None and down is not None and score * (up - down) < 0:
            score = 0
        if _num(est.get("score")) != score:
            problems.append("forecast score mismatch")
        scores.append(score)
    sector = evidence.get("sector")
    if sector is not None:
        spreads = []
        closes = sector.get("closes") or {}
        if not closes:
            problems.append("sector returns cannot be verified without paired closes")
        for n in ("63", "126"):
            points = _num(sector.get("points_" + n))
            if closes:
                stock, fund = map(_positive, closes["0"])
                prior, benchmark = map(_positive, closes[n])
                spread = round(float((stock / prior - fund / benchmark) * 100), 6)
                if not _close(points, spread, 1e-6):
                    problems.append(f"sector spread mismatch over {n} sessions")
                points = spread
            spreads.append(points or 0)
        score = 1 if min(spreads) >= 5 else -1 if max(spreads) <= -5 else 0
        if _num(sector.get("score")) != score:
            problems.append("sector score mismatch")
        scores.append(score)
    total = sum(scores)
    step = (total > 0) - (total < 0)
    if evidence and _num(evidence.get("step")) != step:
        problems.append("net evidence step mismatch")
    return step


def _rate(upside, bull_gain, bear_loss, step):
    """Start rating from the expected return, then one evidence step; Buy needs 2-to-1."""
    passes = bear_loss <= 0 or bull_gain >= 2 * bear_loss
    if upside >= 15:
        start = "Buy" if passes else "Overweight"
    elif upside >= 10:
        start = "Overweight"
    elif upside >= 0:
        start = "Hold"
    elif upside >= -10:
        start = "Underweight"
    else:
        start = "Sell"
    final = SCALE[min(4, max(0, SCALE.index(start) + step))]
    if final == "Buy" and not passes:
        final = "Overweight"
    return start, final


def _expected_method(facts):
    industry = str(facts.get("industry", "")).lower()
    sector = str(facts.get("sector", "")).lower()
    sic = str(facts.get("sic", ""))
    if "reit" in industry or sic == "6798":
        return "price_affo"
    if "bank" in industry or sic[:3] in ("602", "603"):
        return "price_tangible_book"
    profile = facts.get("business_profile")
    if profile:
        return {"profitable_growth": "forward_pe", "industrial": "ev_ebitda",
                "bank": "price_tangible_book", "reit": "price_affo", "unprofitable_growth": "ev_revenue",
                "cyclical": "normalized_pe", "dividend": "dividend_discount"}.get(str(profile))
    if any(word in industry for word in ("steel", "oil & gas", "mining", "aluminum")):
        return "normalized_pe"
    fee = industry in ("insurance brokers", "asset management", "real estate services")
    if not fee and sector in ("financial services", "financials", "real estate"):
        return None
    metrics = facts.get("metrics") or {}

    def positive(key):
        return (_num(metrics.get(key)) or 0) > 0

    if "industrial" in sector and positive("ebitda"):
        return "ev_ebitda"
    if positive("eps"):
        return "forward_pe"
    loss = (_num(metrics.get("earnings")) or 0) < 0
    if loss and positive("revenue"):
        return "ev_revenue"
    if metrics.get("eps") is None and not loss and positive("forward_eps") and (fee or not positive("dividend_per_share")):
        return "forward_pe"
    return "dividend_discount" if positive("dividend_per_share") else None


def _valuation(run, step):
    facts, model = run.get("facts") or {}, (run.get("decision_data") or {}).get("valuation")
    if not model or run.get("asset_type", "stock") != "stock":
        return None
    method, basis = model.get("method"), model.get("basis")
    currency = facts.get("currency")
    if (basis not in BASES.get(method, ()) or model.get("horizon_months") != 12
            or not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha()
            or currency != model.get("currency")):
        return None
    if any("post-period share split" in str(r) for r in facts.get("reasons") or []) and basis != "forward_eps":
        return None
    assumed, targets, weights = set(), {}, {}
    try:
        price = _positive(facts.get("price"))
        for name in ("bear", "base", "bull"):
            case = model.get(name) or {}
            weights[name] = _decimal(case.get("weight_pct"))
            targets[name] = _target(method, basis, case, facts, assumed)
    except (ValueError, ArithmeticError):
        return None
    if min(weights.values()) < 0 or sum(weights.values()) != 100:
        return None
    if not 0 < targets["bear"] <= targets["base"] <= targets["bull"]:
        return None
    weighted = sum(targets[k] * weights[k] for k in targets) / 100
    bear_loss, bull_gain = price - targets["bear"], targets["bull"] - price
    ratio = float(bull_gain / bear_loss) if bear_loss > 0 and bull_gain > 0 else None
    upside = float((weighted - price) * 100 / price)
    start, rating = _rate(upside, bull_gain, bear_loss, step)
    return {"targets": {k: float(v) for k, v in targets.items()}, "weighted": float(weighted),
            "upside": upside, "start": start, "rating": rating, "step": step,
            "assumed": sorted(assumed), "ratio": ratio}


def _peer(run, facts, calc):
    model = (run.get("decision_data") or {}).get("valuation") or {}
    method = model.get("method")
    data = (facts.get("peers") or {}).get(PEER_KEY.get(method))
    multiple = _num((model.get("base") or {}).get("multiple"))
    if not data or not calc or multiple is None:
        return None
    if method == "price_tangible_book":
        book = _num(facts.get("book_per_share"))
        if not book or book <= 0:
            return None
        multiple = calc["targets"]["base"] / book
    return "inside" if data["low"] <= multiple <= data["high"] else "below" if multiple < data["low"] else "above"


class _UniqueYaml(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError("unexpected alias")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ValueError("ambiguous critic record")
        return mapping


def _critic(run):
    blocks = re.findall(r"`{3}ya?ml\s+(.*?)`{3}", run.get("analyst_review") or "", re.S | re.I)
    if run.get("critic_error") or len(blocks) != 1 or len(blocks[0]) > 100_000:
        return "unreadable"
    try:
        data = yaml.load(blocks[0], Loader=_UniqueYaml)
        verdict = data["run_summary"]["overall_verdict"]
        errors = data["errors"]
        checks = data.get("decision", {}).get("required_before_upgrade", [])
        if not isinstance(checks, list) or not all(isinstance(x, str) and x.strip() for x in checks):
            return "unreadable"
        severities = {e["severity"] for e in errors}
        if not isinstance(errors, list) or severities - {"critical", "major", "moderate", "minor"}:
            return "unreadable"
        if verdict not in ("clean", "minor_issues", "needs_revision", "do_not_trade"):
            return "unreadable"
    except (yaml.YAMLError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return "unreadable"
    if verdict == "do_not_trade" or "critical" in severities:
        return "critical"
    return "serious" if verdict == "needs_revision" or severities & {"major", "moderate"} else "clean"


def _review_agrees(run, weighted, problems):
    record = run["run_record"]["valuation"]
    review, facts = record.get("independent_review"), run["facts"]
    if not review:
        if record.get("cross_check_value") is not None or record.get("cross_check_gap_pct") is not None:
            problems.append("independent valuation lacks source inputs")
        return False
    model = run["decision_data"]["valuation"]
    if (review.get("as_of") != facts.get("as_of") or review.get("currency") != facts.get("currency")
            or review.get("horizon_months") != 12):
        problems.append("independent review metadata mismatch")
        return False
    inputs = review["inputs"]
    method = model["method"]
    expected_review = {"price_tangible_book": "residual income", "price_affo": "net asset value",
                       "normalized_pe": "midcycle EV/EBITDA", "dividend_discount": "free cash flow yield",
                       "ev_revenue": "revenue and margin path to profit"}.get(method, "discounted cash flow")
    if review.get("method") != expected_review:
        problems.append("independent review method mismatch")
        return False
    if method in ("forward_pe", "ev_ebitda", "price_tangible_book"):
        bank = method == "price_tangible_book"
        flows = inputs["residual_income_per_share" if bank else "fcfe_per_share"]
        rate, growth = _positive(inputs["discount_rate"]), _decimal(inputs["terminal_growth"])
        if not -1 < growth < rate or not isinstance(flows, list) or not 1 <= len(flows) <= 30:
            raise ValueError("invalid review projections")
        value = _decimal(flows[-1]) * (1 + growth) / (rate - growth)
        for flow in reversed(flows):
            value = (value + _decimal(flow)) / (1 + rate)
        if bank:
            value += _decimal(inputs["book_per_share"])
    elif method == "price_affo":
        value = (_decimal(inputs["asset_value"]) - _decimal(inputs["liabilities"])
                 - _decimal(inputs["other_claims"])) / _positive(facts["diluted_shares"])
    elif method == "dividend_discount":
        value = _positive(inputs["fcf_per_share"]) / _positive(inputs["fcf_yield"])
    elif method == "normalized_pe":
        case = {"metric": inputs["midcycle_ebitda"], "multiple": inputs["ev_ebitda"]}
        value = _target("ev_ebitda", "ebitda", case, facts, set())
    else:
        value = (_positive(inputs["revenue"]) * _positive(inputs["net_margin"])
                 * _positive(inputs["pe"]) / _positive(facts["diluted_shares"]))
    gap = abs(float(value) / weighted - 1) * 100
    if (not _close(_num(record.get("cross_check_value")), float(value), 1e-6)
            or not _close(_num(record.get("cross_check_gap_pct")), gap, 1e-6)):
        problems.append("independent valuation differs from its inputs")
    return gap <= 10


def _confidence(run, calc, peer, problems):
    facts = run.get("facts") or {}
    gap, critic = _num(facts.get("eps_gap_pct")), _critic(run)
    model = (run.get("decision_data") or {}).get("valuation") or {}
    period = model.get("period_end")
    mismatch = period and facts.get("period_end") and period != facts["period_end"]
    try:
        agrees = calc and _review_agrees(run, calc["weighted"], problems)
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        problems.append("incomplete independent review inputs")
        agrees = False
    if (not calc or facts.get("reasons") or mismatch or (gap is not None and abs(gap) > 5)
            or critic in ("critical", "unreadable")):
        return "Low"
    if agrees and gap is not None and abs(gap) <= 1 and peer == "inside" and critic == "clean":
        return "High"
    return "Moderate"


def _figures(text):
    # Match thousands separators and insignificant decimal zeros across reports.
    return {Decimal(n.replace(",", "")) for n in re.findall(
        r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", text
    )}


def _unverified(run):
    known = set()
    for key in ("market_report", "sentiment_report", "news_report", "fundamentals_report", "fact_sheet"):
        known.update(_figures(str(run.get(key) or "")))
    sentences = re.split(r"(?<=[.!?])\s+|\n+", str(run.get("investment_plan") or ""))
    return [sentence.strip() for sentence in sentences
            if re.search(r"\bunverified\b", sentence, re.I) and _figures(sentence) & known]


def _check_presentation(run, calc, problems):
    """Compare the displayed decision with the reconstructed result and ledger."""
    text = str(run.get("final_trade_decision") or "")
    record = run.get("run_record") or {}
    expected = calc["rating"] if calc else record.get("rating")
    first = text.strip().split("\n", 1)[0].replace("*", "").strip()
    label = re.fullmatch(r"rating\s*:\s*(\w+)", first, re.I)
    if (calc or label) and (not label or label[1].casefold() != str(expected).casefold()):
        problems.append("displayed rating missing or inconsistent")
    targets = re.findall(r"(?im)^\*\*Price Target\*\*:[ \t]*(.*)$", text)
    # Compact legacy records may only have the rating. The full method report
    # includes a calculated basis and a separate price target.
    if calc and "**Rating basis**:" in text:
        fields = re.search(
            r"(?im)^\*\*Rating basis\*\*:\s*method\s+[-\u2013\u2014]\s+weighted value ([\d,.]+)"
            r" against price ([\d,.]+) \(upside ([+-]?[\d.]+)%\); starting rating (\w+), evidence step ([+-]?\d+)\.",
            text,
        )
        expected_fields = (f"{calc['weighted']:,.2f}", f"{run['facts']['price']:,.2f}",
                           f"{calc['upside']:+.1f}", calc["start"], f"{calc['step']:+d}")
        if not fields or fields.groups() != expected_fields:
            problems.append("displayed valuation basis differs from recomputed inputs")
        if not targets:
            problems.append("displayed price target missing")
    if targets:
        try:
            displayed = float(targets[0].replace(",", ""))
        except ValueError:
            displayed = None
        if len(targets) != 1 or not calc or not _close(displayed, round(calc["weighted"], 2), 1e-8):
            problems.append("displayed price target inconsistent")
    if record.get("eligibility") == "eligible" and re.search(
            r"(?im)^\**do not trade\**:\s*yes\b", text):
        problems.append("eligible despite displayed restriction")


def _check_clearance(run, calc, problems):
    """Detect contradictions in an eligible record. Never grant eligibility."""
    record, decision = run["run_record"], run["decision_data"]
    valuation = record["valuation"]
    review = valuation.get("independent_review") or {}
    if (decision.get("entry_status") != "ready" or record.get("entry_status") != "ready"
            or record.get("restricted") or decision.get("do_not_trade_reason")
            or run.get("run_error") or valuation.get("reasons")):
        problems.append("eligible despite conflicting entry or restriction")
    if decision.get("manager_rating") != calc["rating"] or calc["start"] != calc["rating"]:
        problems.append("eligible despite manager disagreement or evidence adjustment")
    if (not str(review.get("reviewer") or "").strip() or not str(review.get("source") or "").strip()
            or review.get("period_end") != run["facts"].get("period_end")
            or (_num(valuation.get("cross_check_gap_pct")) or 0) > 10 + 1e-9
            or calc["assumed"]):
        problems.append("eligible without reconciled independent review")
    if calc["upside"] >= 15 and (calc["ratio"] is None or calc["ratio"] < 2):
        problems.append("eligible without required reward/risk")
    if (10 <= calc["upside"] < 15 or calc["rating"] == "Overweight") and review.get("risk_approved") is not True:
        problems.append("eligible without risk approval")
    if calc["rating"] in ("Buy", "Overweight"):
        entry, stop = _num(decision.get("entry_price")), _num(decision.get("stop_loss"))
        if not entry or not stop or not 0 < stop < entry or not str(decision.get("invalidation") or "").strip():
            problems.append("eligible despite invalid long entry or stop")
    for answer in (decision.get("manager_answers") or [])[:1]:
        original = answer.get("price_target")
        if original is not None and not _close(original, calc["weighted"], .01):
            problems.append("eligible despite conflicting original target")


def _close(a, b, tol):
    return a is None and b is None or (_num(a) is not None and _num(b) is not None and abs(a - b) <= tol)


def check(run: dict) -> dict:
    try:
        return _check(run)
    except (KeyError, ValueError, ArithmeticError, TypeError, AttributeError, IndexError) as exc:
        return {"ticker": "?", "upside": None, "rating": None, "target": None,
                "confidence": "-", "eligibility": None, "peer": None, "unverified": [],
                "problems": [f"invalid saved run: {exc}"]}


def _check(run):
    facts, decision = run.get("facts") or {}, run.get("decision_data") or {}
    record = run.get("run_record") or {}
    saved = record.get("valuation") or {}
    problems = []
    if not facts.get("ticker") or not record or record.get("rating") not in SCALE:
        problems.append("missing instrument, run record or rating")
    if not run.get("trade_date"):
        problems.append("missing trade date")
    if record.get("eligibility") not in ("blocked", "review", "eligible"):
        problems.append("missing or invalid eligibility")
    if (facts.get("ticker") != run.get("company_of_interest") or facts.get("as_of") != run.get("trade_date")
            or not record.get("run_id") or record["run_id"] != run.get("run_id")):
        problems.append("run identity or date mismatch")
    if record.get("eligibility") == "eligible":
        answers = decision.get("manager_answers") or []
        if (record.get("do_not_trade") is not False or saved.get("blocked") is not False or facts.get("blocked") is not False
                or decision.get("do_not_trade") is not False or any(a.get("do_not_trade") for a in answers)
                or _critic(run) != "clean" or record.get("reasons")):
            problems.append("eligible despite a restriction or missing clearance")
    step = _evidence_step(facts.get("evidence"), problems)
    calc = _valuation(run, step)
    model = decision.get("valuation") or {}
    if calc and model.get("method") != _expected_method(facts):
        if decision.get("rating_basis") == "method":
            problems.append("method incompatible with company profile")
        else:
            calc = None
    target = round(calc["weighted"], 2) if calc else None
    rating = calc["rating"] if calc else None
    if calc is None:
        if decision and decision.get("rating") != record.get("rating"):
            problems.append("unchecked manager rating differs from ledger")
        if (decision.get("price_target") is not None or saved.get("targets")
                or any(saved.get(k) is not None for k in ("expected_pct", "weighted_value", "reward_risk"))):
            problems.append("a figure is saved but the valuation cannot be recomputed from the saved inputs")
        if record.get("eligibility") == "eligible":
            problems.append("eligible without a valuation")
        if decision.get("rating_basis") == "method" or record.get("rating_basis") != "unchecked":
            problems.append("rating is marked as method-checked but no upside can be recomputed")
    else:
        if decision.get("rating_basis") != "method" or record.get("rating_basis") != "method":
            problems.append("an upside can be recomputed but the rating is not marked method-checked")
        elif decision.get("rating") != rating:
            problems.append(f"rating {decision.get('rating')} but recomputed {rating}")
        if record.get("rating") != rating:
            problems.append(f"run record rating {record.get('rating')} but recomputed {rating}")
        if not _close(_num(decision.get("price_target")), target, 1e-8):
            problems.append(f"price target {decision.get('price_target')} but recomputed {target}")
        if not _close(_num(saved.get("expected_pct")), calc["upside"], 1e-7):
            problems.append(f"upside {saved.get('expected_pct')} but recomputed {calc['upside']:.1f}")
        if not _close(_num(saved.get("weighted_value")), calc["weighted"], 1e-7):
            problems.append(f"weighted value {saved.get('weighted_value')} but recomputed {calc['weighted']:.2f}")
        for name, value in calc["targets"].items():
            if not _close(_num((saved.get("targets") or {}).get(name)), value, 1e-7):
                problems.append(f"{name} target {(saved.get('targets') or {}).get(name)} but recomputed {value:.2f}")
        if _num(saved.get("evidence_step")) != step:
            problems.append("saved evidence step mismatch")
        for key, expected in (("start_rating", calc["start"]), ("suggested_rating", rating)):
            if saved.get(key) != expected:
                problems.append(f"{key} differs from recomputed {expected}")
        if "reward_risk" not in saved or not _close(saved.get("reward_risk"), calc["ratio"], 1e-8):
            problems.append("reward/risk ratio mismatch")
        if set(saved.get("assumed") or []) != set(calc["assumed"]):
            problems.append("assumed inputs do not match the calculation")
        if record.get("eligibility") == "eligible":
            _check_clearance(run, calc, problems)
    _check_presentation(run, calc, problems)
    if saved.get("available") is not bool(calc):
        problems.append("saved availability differs from recomputed valuation")
    peer = _peer(run, facts, calc)
    if peer not in (None, "inside") and not str(model.get("peer_reason") or "").strip():
        problems.append(f"peer check: base multiple is {peer} the peer range and no reason is given")
    shown = (saved.get("peer") or {}).get("position")
    if peer != shown:
        problems.append(f"peer position {shown} but recomputed {peer}")
    confidence = _confidence(run, calc, peer, problems)
    saved_level = (record.get("evidence_confidence") or {}).get("level")
    if saved_level != confidence:
        problems.append(f"evidence confidence {saved_level} but recomputed {confidence}")
    return {"ticker": str(run.get("company_of_interest") or facts.get("ticker") or "?"),
            "upside": calc["upside"] if calc else None, "rating": rating, "target": target,
            "confidence": confidence, "eligibility": record.get("eligibility"),
            "peer": peer, "unverified": _unverified(run), "problems": problems}


def main(argv):
    if len(argv) != 2 or not Path(argv[1]).is_dir():
        print("usage: python scripts/check_ratings.py <folder of run_*.json>")
        return 2
    rows, failed = [], False
    for path in sorted(Path(argv[1]).rglob("run_*.json")):
        try:
            out = check(json.loads(path.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001 - an unreadable file is a problem, not a crash
            out = {"ticker": "?", "upside": None, "rating": None, "target": None, "confidence": "-",
                   "eligibility": None, "peer": None, "unverified": [], "problems": [f"unreadable: {exc}"]}
        failed |= bool(out["problems"])
        rows.append((path, out))
    print(f"{'ticker':8}{'upside':>9}  {'rating':12}{'target':>9}  {'confidence':11}{'eligible':10}{'peer':8}problems")
    for path, o in rows:
        ticker = re.sub(r"[^A-Za-z0-9.^=-]", "", o["ticker"])[:8] or "?"
        upside = "n/a" if o["upside"] is None else f"{o['upside']:+.1f}%"
        target = "n/a" if o["target"] is None else f"{o['target']:.2f}"
        print(f"{ticker:8}{upside:>9}  {str(o['rating']):12}{target:>9}  {o['confidence']:11}"
              f"{str(o['eligibility']):10}{str(o['peer']):8}{len(o['problems'])}")
        for problem in o["problems"]:
            print(f"    PROBLEM {path.name}: {problem}")
        for sentence in o["unverified"]:
            print(f"    unverified (for a person to read): {sentence}")
    if not rows:
        print("No run_*.json files found.", file=sys.stderr)
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
