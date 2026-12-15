"""Local audit helpers. No network calls during replay or reconciliation."""
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from tradingagents.agents.utils.rating import parse_rating


def now():
    return datetime.now(timezone.utc).isoformat()


def mode_for(day, today=None):
    day = date.fromisoformat(str(day))
    today = today or date.today()
    if day > today:
        raise ValueError("Decision date is in the future")
    return "live" if day == today else "historical"


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False, default=str)
    with NamedTemporaryFile("w", encoding="utf8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def reconcile(folder, log=None):
    """Leave ambiguous legacy records under review, never infer from prose."""
    verdicts = {}
    if log:
        for line in Path(log).read_text(encoding="utf8").splitlines():
            if line.strip():
                entry = json.loads(line)
                verdicts[entry["run_id"]] = entry.get("overall_verdict","unknown")
    count = 0
    for path in sorted(Path(folder).glob("*.json")):
        case = json.loads(path.read_text(encoding="utf8"))
        if "rating_source" in case:
            continue
        rating = parse_rating(case["final_decision_text"])
        if case.get("case_id") in verdicts:
            case["verdict"] = verdicts[case["case_id"]]
        case.update(critic_action=case.get("original_action"), original_action=rating,
                    rating_source="legacy_pm_label" if rating != "Unknown" else "unresolved",
                    reconciled_at=now(), mode="legacy")
        atomic(path, case)
        count += 1
    return count
