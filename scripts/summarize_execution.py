"""Compare completed runs offline, without loading model clients or emitting prompts.

Example: python scripts/summarize_execution.py results/*/TradingAgentsStrategy_logs/run_*.json
Costs estimate observed model usage only. Transport retries inside an SDK and
failed attempts absent from a resumed checkpoint may be invisible. The span
includes pauses between nodes, including across process restarts.
"""

import argparse
import json
from collections import defaultdict
from pathlib import Path


def _sum_known(rows, field):
    return sum(row[field] for row in rows) if rows and all(
        row.get(field) is not None for row in rows
    ) else None


def _totals(rows):
    active = [r for r in rows if r["llm_calls"]]
    return {
        "agent_seconds": round(sum(r["elapsed_s"] for r in rows), 6),
        "estimated_usd": _sum_known(active, "cost_usd"),
        "input_tokens": _sum_known(active, "input_tokens"),
        "output_tokens": _sum_known(active, "output_tokens"),
        **{key: sum(r.get(key, 0) for r in rows) for key in (
            "llm_calls", "observed_retries", "llm_errors", "tool_calls", "vendor_calls",
            "vendor_fallbacks", "cache_hits",
        )},
    }


def summarize(states):
    """Deduplicate repeated log paths and split results by execution settings."""
    groups = {}
    seen = set()
    for state in states:
        run_id = state["run_id"]
        if run_id in seen:
            continue
        seen.add(run_id)
        stamp = state.get("run_stamp") or state.get("run") or {}
        settings = {k: stamp.get(k) for k in (
            "code_version", "models", "parallel_analysts", "debate_opener", "max_debate_rounds",
        )}
        key = json.dumps(settings, sort_keys=True)
        group = groups.setdefault(key, {
            "settings": settings, "runs": 0, "eligible": 0, "unmeasured": 0,
            "span_s": [], "rows": [],
        })
        group["runs"] += 1
        record = state.get("run_record") or {}
        group["eligible"] += int(record.get("eligibility") == "eligible" and not record.get("error"))
        rows = state.get("execution_metrics") or []
        if not rows:
            group["unmeasured"] += 1
            continue
        group["rows"].extend(rows)
        if all("started_at" in r for r in rows):
            span = max(r["started_at"] + r["elapsed_s"] for r in rows) - min(r["started_at"] for r in rows)
            group["span_s"].append(round(span, 6))

    for group in groups.values():
        rows = group.pop("rows")
        roles = defaultdict(list)
        for row in rows:
            roles[row["role"]].append(row)
        group["by_role"] = {role: _totals(values) for role, values in sorted(roles.items())}
        group["measured"] = _totals(rows)
        cost = group["measured"]["estimated_usd"]
        group["estimated_usd_per_eligible"] = (
            cost / group["eligible"] if cost is not None and group["eligible"] and not group["unmeasured"]
            else None
        )
    return list(groups.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(p.read_text(encoding="utf-8")) for p in args.logs),
                     indent=2, allow_nan=False))
