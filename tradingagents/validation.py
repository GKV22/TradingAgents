"""Decision controls shared by every entry point and offline replay."""
from tradingagents.dataflows.valuation import positive, scenarios

ACTIONS = {"Buy": ("Enter","Add"), "Overweight": ("Stage entry","Add gradually"),
           "Hold": ("Wait","Maintain"), "Underweight": ("Avoid","Trim"), "Sell": ("Avoid","Exit")}


def validate(f, d, research=None):
    warnings, changes = [], []
    result = {"warnings":warnings, "changes":changes}
    if not d:
        warnings.append("No typed decision. Review the original text.")
    for key in ("rating","new_buyer","existing_holder","size_pct_normal","entry_trigger","stop",
                "fundamental_invalidation","confidence","horizon_months"):
        if d.get(key) in (None,""):
            warnings.append("Missing "+key)
    if d.get("horizon_months") != f.get("horizon_months"):
        warnings.append("Horizon differs from run settings")
    if d.get("time_horizon"):
        import re
        stated = re.fullmatch(r"\s*(\d+)\s*[- ]?months?\s*",d["time_horizon"],re.I)
        if not stated or int(stated[1]) != f.get("horizon_months"):
            warnings.append("Free-text horizon conflicts or cannot be verified")
    if not f.get("basis"):
        warnings.append("No eligible valuation basis. Verify source data manually.")
    if d.get("rating") in ACTIONS:
        pair = ACTIONS[d["rating"]]
        if (d.get("new_buyer"),d.get("existing_holder")) != pair:
            warnings.append("Actions disagree with rating. Expected " + " / ".join(pair))
    price, stop, atr = f.get("price"), d.get("stop"), f.get("atr")
    if positive(stop) and positive(price):
        if stop >= price:
            warnings.append("Long invalidation must be below the reference price")
        elif positive(atr):
            result["stop_atr"] = (price-stop)/atr
            if result["stop_atr"] < 0.5:
                warnings.append("Invalidation is within half an ATR")
        else:
            warnings.append("ATR unavailable")
    try:
        result.update(scenarios(f, d.get("scenarios", [])))
        if d.get("rating") == "Buy" and not result["buy_test"]:
            warnings.append("Buy fails configured return or reward/risk test")
        if d.get("price_target") is not None and abs(d["price_target"]-result["targets"]["base"]) > .01:
            warnings.append("Reported target differs from calculated base")
        if positive(f.get("base_value")) and abs(f["base_value"]-result["targets"]["base"]) > .01:
            warnings.append("Base differs from constant-multiple reference. Verify justification.")
    except (ValueError,TypeError,KeyError) as exc:
        warnings.append("Scenario calculation unavailable. "+str(exc))
    if research is not None:
        try:
            earlier = scenarios(f, research.get("scenarios", []))
            old = {row["case"]:row for row in research["scenarios"]}
            for row in d.get("scenarios", []):
                k = row["case"]
                if old[k] != row and "targets" in result:
                    changes.append(f"{k} {earlier['targets'][k]:.2f} to {result['targets'][k]:.2f}, "
                                   f"weight {old[k]['probability']:g}% to {row['probability']:g}%")
        except (ValueError,KeyError,TypeError):
            warnings.append("Research scenarios unavailable for comparison")
    return result


def summary(state):
    audit = state.get("audit", {})
    f, d = audit.get("frame", {}), state.get("decision_data", {})
    v = state.get("validation", {})
    critic = state.get("critic_data",{}).get("run_summary",{})
    def fmt(x):
        return f"{x:,.2f}" if isinstance(x,(int,float)) else str(x or "Unavailable")
    lines = [f"**New buyer** {fmt(d.get('new_buyer'))} · **Existing holder** {fmt(d.get('existing_holder'))}",
             f"**Rating** {d.get('rating','Unverified')} · Confidence {d.get('confidence') or '–'}/5 · "
             f"Size {fmt(d.get('size_pct_normal'))}% of normal · {f.get('horizon_months','–')} months",
             f"Entry {fmt(d.get('entry_trigger'))} · Invalidation {fmt(d.get('stop'))} · "
             f"Fundamental trigger {fmt(d.get('fundamental_invalidation'))}",
             f"Mode {audit.get('mode','unknown')} · Critic {critic.get('overall_verdict','unavailable')}"]
    if v.get("targets"):
        lines += ["|Scenario|Basis|Multiple|Weight|Price|\n|---|---|---:|---:|---:|\n" +
                  "\n".join(f"|{r['case']}|{r['metric']}|{r['multiple']:g}|{r['probability']:g}%|"
                            f"{v['targets'][r['case']]:.2f}|" for r in d["scenarios"]),
                  f"Weighted value {v['weighted_value']:.2f} · Expected {v['expected_pct']:.1f}% · "
                  f"Reward/risk {fmt(v['reward_risk'])} · Hurdles {'met' if v['buy_test'] else 'unmet'}"]
    lines += ["|Verified input|Value|\n|---|---:|\n" + "\n".join(
        f"|{label}|{fmt(f.get(key))}|" for key,label in [
            ("price","Adjusted close"),("price_date","Session"),("atr","ATR"),
            ("trailing_eps","GAAP EPS"),("forward_eps","Street EPS, blended"),
            ("basis","Valuation basis"),("reference_multiple","Reference multiple"),("base_value","Constant-multiple value")])]
    if f.get("assumption"):
        lines.append(f["assumption"])
    lines.append("**Checks** " + " · ".join(v.get("warnings", [] ) or ["Passed"]))
    if v.get("changes"):
        lines.append("**Research to portfolio** " + " · ".join(v["changes"]))
    return "\n\n".join(lines)
