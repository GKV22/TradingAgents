"""Shared policy store: paths + approved policy retrieval.

The policy_memory/ directory lives at the repo root:
  policy_memory/
    evaluation_log.jsonl   — one record per run
    candidates/            — pending YAML files (status: pending)
    policies/              — approved YAML files (status: approved)
    cases/                 — per-run case JSON for outcome tracking

Import from here in both tradingagents/ and web/ code so the root-relative
path calculation lives in exactly one place.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).parent.parent  # tradingagents/ → repo root
POLICY_MEMORY_DIR = _REPO_ROOT / "policy_memory"
POLICIES_DIR = POLICY_MEMORY_DIR / "policies"
CANDIDATES_DIR = POLICY_MEMORY_DIR / "candidates"
CASES_DIR = POLICY_MEMORY_DIR / "cases"
EVAL_LOG = POLICY_MEMORY_DIR / "evaluation_log.jsonl"

_SEVERITY_ORDER = {"critical": 0, "major": 1, "moderate": 2, "minor": 3}


def _rank(policy: dict) -> int:
    """Severity rank, whatever the case it was written in ("Critical" = critical)."""
    return _SEVERITY_ORDER.get(str(policy.get("severity") or "moderate").strip().lower(), 2)


def _priority(policy: dict) -> tuple[int, int]:
    """More severe first; at equal severity, a rule scoped to this instrument first."""
    return _rank(policy), 0 if policy.get("applies_to") else 1

# Tags derived from yfinance sector names (slugified).
SECTOR_TAGS = (
    "basic_materials",
    "communication_services",
    "consumer_cyclical",
    "consumer_defensive",
    "energy",
    "financial_services",
    "healthcare",
    "industrials",
    "real_estate",
    "technology",
    "utilities",
)

# Industry keyword -> extra tags. Matched case-insensitively against the
# yfinance industry string ("Banks - Regional", "Software - Infrastructure").
_INDUSTRY_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("bank", ("banks",)),
    ("software", ("software", "saas")),
    ("semiconductor", ("semiconductors",)),
    ("insurance", ("insurance",)),
    ("reit", ("reits",)),
    ("biotech", ("biotech",)),
    ("utilities", ("utilities",)),
)

# The closed vocabulary the Report Critic may use for ``policy_scope``.
POLICY_TAG_VOCABULARY = tuple(
    sorted(set(SECTOR_TAGS) | {t for _, tags in _INDUSTRY_ALIASES for t in tags} | {"crypto"})
)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def policy_tags_for_identity(
    identity: Mapping[str, str] | None,
    asset_type: str = "stock",
) -> list[str]:
    """Map a resolved instrument identity to policy scope tags.

    Returns the slugified sector, the slugified industry, and any industry
    aliases (e.g. ``Banks - Regional`` -> ``banks``). Empty when the identity
    could not be resolved, in which case only universal policies apply.
    """
    tags: set[str] = set()
    if asset_type == "crypto":
        tags.add("crypto")
    identity = identity or {}
    sector = identity.get("sector") or ""
    industry = identity.get("industry") or ""
    if sector:
        tags.add(_slug(sector))
    if industry:
        tags.add(_slug(industry))
        lowered = industry.lower()
        for keyword, extra in _INDUSTRY_ALIASES:
            if keyword in lowered:
                tags.update(extra)
    return sorted(tags)


def _select_diverse(policies: list[dict], max_policies: int) -> list[dict]:
    """Pick up to ``max_policies`` round-robin across categories.

    Within a category, higher severity wins. Round-robin stops one crowded
    category (e.g. eighteen ``critical`` missing-source rules) from taking
    every slot. Rules with identical text are kept once.
    """
    seen_rules: set[str] = set()
    by_category: dict[str, list[dict]] = {}
    for pol in sorted(policies, key=_priority):
        key = " ".join((pol.get("rule") or "").lower().split())
        if not key or key in seen_rules:
            continue
        seen_rules.add(key)
        by_category.setdefault(pol.get("category") or "other", []).append(pol)

    # Order categories by their best rule's severity so the first pass is stable.
    queues = sorted(
        by_category.values(),
        key=lambda q: _priority(q[0]),
    )
    selected: list[dict] = []
    while len(selected) < max_policies and any(queues):
        for queue in queues:
            if queue and len(selected) < max_policies:
                selected.append(queue.pop(0))
    return selected


@dataclass
class PolicySelection:
    """The approved rules chosen for one run, and what was left out."""

    text: str = ""                                       # the block added to prompts
    used: list[str] = field(default_factory=list)        # policy ids in ``text``
    dropped: list[str] = field(default_factory=list)     # applicable, but over the cap
    unreadable: list[str] = field(default_factory=list)  # rule files that failed to load


def _scope_of(policy: dict) -> list[str]:
    scope = policy.get("applies_to") or []
    if isinstance(scope, str):  # "banks" written instead of ["banks"]
        scope = [scope]
    return [str(t) for t in scope]


def select_approved_policies(
    applies_to: list[str] | None = None,
    max_policies: int = 25,
) -> PolicySelection:
    """Choose the approved rules for an instrument, and say what was left out.

    ``applies_to`` — scope tags from the ticker's resolved identity (see
    :func:`policy_tags_for_identity`). Universal policies (``applies_to: []``)
    always apply. Scoped policies apply only when one of their tags overlaps
    ``applies_to``; with no tags (identity unresolved) no scoped policy applies.

    Rules are picked round-robin across categories, so one crowded category
    cannot take every slot; within a category, and between categories, more
    severe rules come first and, at equal severity, rules scoped to this
    instrument come before universal ones. Rules beyond ``max_policies`` are named in
    ``dropped`` and logged, and rule files that cannot be read are named in
    ``unreadable`` and logged, so nothing leaves the prompt unnoticed.
    """
    selection = PolicySelection()
    if not POLICIES_DIR.exists():
        return selection

    wanted = set(applies_to or [])
    policies: list[dict] = []
    for p in sorted(POLICIES_DIR.glob("*.yaml")):
        try:
            with p.open(encoding="utf-8") as f:
                policy = yaml.safe_load(f)
            if not isinstance(policy, dict):
                raise ValueError("not a mapping")
        except Exception as exc:  # noqa: BLE001 — one bad file must not drop the rest
            logger.warning("Approved-rule file %s could not be read and was skipped: %s", p.name, exc)
            selection.unreadable.append(p.name)
            continue
        if policy.get("status") != "approved":
            continue
        scope = _scope_of(policy)
        if not scope or wanted.intersection(scope):
            policy.setdefault("policy_id", p.stem)
            policy["applies_to"] = scope
            policies.append(policy)

    if not policies:
        return selection

    chosen = _select_diverse(policies, max_policies)
    chosen_ids = {id(p) for p in chosen}
    # Duplicates of a chosen rule's text are not "dropped": they were merged.
    chosen_text = {" ".join((p.get("rule") or "").lower().split()) for p in chosen}
    selection.dropped = [
        str(p["policy_id"]) for p in policies
        if id(p) not in chosen_ids
        and " ".join((p.get("rule") or "").lower().split()) not in chosen_text
    ]
    if selection.dropped:
        logger.warning("Approved rules left out by the %d-rule cap: %s",
                       max_policies, ", ".join(selection.dropped))
    selection.used = [str(p["policy_id"]) for p in chosen]

    # Bullets, not numbers: a number depends on load order and means nothing to
    # the reader of a report, and numbered rules get cited ("per rule 13").
    lines = ["**Standing Research Quality Rules (approved from prior analyses):**",
             "Apply these rules in your work. Do not cite them by number "
             "('per rule 13'): say what you did and why in plain words.\n"]
    for pol in chosen:
        scope_str = ", ".join(pol["applies_to"]) or "all analyses"
        rule = (pol.get("rule") or "").strip()
        sev = str(pol.get("severity") or "").upper()
        lines.append(f"- [{sev}] {rule}  *(scope: {scope_str})*")
    selection.text = "\n".join(lines) + "\n"
    return selection


def load_approved_policies(
    applies_to: list[str] | None = None,
    max_policies: int = 25,
) -> str:
    """Approved policies for an instrument as a markdown block, or "" when none apply.

    See :func:`select_approved_policies`, which also reports what was left out.
    """
    return select_approved_policies(applies_to, max_policies).text
