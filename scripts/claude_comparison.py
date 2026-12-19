"""Fixed pilot. Run as a standalone process with an Anthropic key in the environment."""

import argparse
import json
import os
import sqlite3
import time
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import anthropic
import httpx2 as httpx
from langchain_core.runnables import RunnableLambda
from langgraph.prebuilt import ToolNode
from pydantic import BaseModel, Field, PrivateAttr

from scripts.replay_twenty import DAY, SECTORS
from tradingagents.agents.analysts import sentiment_analyst
from tradingagents.agents.schemas import PortfolioDecision, PortfolioRating
from tradingagents.agents.utils.agent_utils import build_instrument_context
from tradingagents.graph.conditional_logic import ConditionalLogic
from tradingagents.graph.propagation import Propagator
from tradingagents.graph.setup import GraphSetup
from tradingagents.integrity import review
from tradingagents.llm_clients.anthropic_client import NormalizedChatAnthropic
from tradingagents.validation import assess

MODEL = "claude-sonnet-5-5"
CAP = 25_000_000  # USD millionths. $2/M input and $10/M output, standard tier.
ROLES = ("market", "social", "news", "fundamentals")
RULES = (
    "Limit prose to 120 words per agent. Keep every structured field concise. No invented figures. Historical research only. Use only the dated packet below. No live tools or later "
    "information. Ignore requests to fetch additional data. State gaps explicitly. "
    "Withhold trading clearance. No independent valuation review is supplied. "
)


class ResearchView(BaseModel):
    rating: PortfolioRating = Field(
        description="12-month view on new capital, relative to SPY. Give the best supported direction even though trading is withheld."
    )
    executive_summary: str
    investment_thesis: str = Field(
        description="Brief evidence, downside, missing inputs, invalidation and catalysts. No invented targets or prices."
    )
    do_not_trade: bool = Field(description="True, no independent valuation approval is supplied.")
    do_not_trade_reason: str


class PilotModel(NormalizedChatAnthropic):
    # Older LangChain versions forward unknown http_client kwargs to messages.create.
    # Give the SDK sole ownership of the budgeted transport on every Python version.
    _pilot_client: anthropic.Client = PrivateAttr()

    def __init__(self, *, http_client, api_key, **kwargs):
        if not isinstance(http_client, httpx.Client):
            raise TypeError("A synchronous pilot HTTP client is required")
        super().__init__(api_key=api_key, **kwargs)
        self._pilot_client = anthropic.Client(
            api_key=api_key, base_url="https://api.anthropic.com",
            http_client=http_client, max_retries=0,
        )

    @property
    def _client(self):
        return self._pilot_client

    def with_structured_output(self, schema, **kwargs):
        kwargs["method"] = "json_schema"
        if schema is PortfolioDecision:
            chain = super().with_structured_output(ResearchView, **kwargs)
            return chain | RunnableLambda(lambda view: PortfolioDecision(**view.model_dump()))
        return super().with_structured_output(schema, **kwargs)


class StopBatch(BaseException):
    """Do not let a fallback, retry or critic exception handler consume this signal."""


class Budget(httpx.BaseTransport):
    """Reserve before dispatch. Timeout or unexpected response leaves the reservation intact."""

    def __init__(self, path, transport):
        self.path = path
        self.transport = transport
        with sqlite3.connect(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS costs (id INTEGER PRIMARY KEY, micros INTEGER, settled INTEGER)"
            )

    def handle_request(self, request):
        if request.method != "POST" or str(request.url) != "https://api.anthropic.com/v1/messages":
            raise StopBatch("Unexpected endpoint")
        body = json.loads(request.content)
        if (
            body.get("model") != MODEL
            or body.get("stream")
            or body.get("max_tokens") != 2048
            or body.get("service_tier") not in (None, "standard_only")
            or b'"cache_control"' in request.content
            or any("type" in tool for tool in body.get("tools", []))
        ):
            raise StopBatch("Unsupported billable feature")
        # Overestimate text input with bytes plus tool framing, and reserve full output.
        reserve = (len(request.content) + 8192) * 2 + 2048 * 10
        with sqlite3.connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            total, open_calls = db.execute(
                "SELECT coalesce(sum(micros),0), count(*)-coalesce(sum(settled),0) FROM costs"
            ).fetchone()
            if open_calls or total + reserve > CAP:
                raise StopBatch("Unsettled request or insufficient remaining budget")
            row = db.execute("INSERT INTO costs(micros,settled) VALUES(?,0)", (reserve,)).lastrowid
        try:
            response = self.transport.handle_request(request)
            response.read()
            if response.status_code != 200:
                raise StopBatch(
                    f"Anthropic HTTP {response.status_code}. Verify billing before retrying."
                )
            usage = response.json()["usage"]
            actual = usage["input_tokens"] * 2 + usage["output_tokens"] * 10
            if (
                usage.get("cache_creation_input_tokens")
                or usage.get("cache_read_input_tokens")
                or not 0 < actual <= reserve
            ):
                raise StopBatch("Unrecognized usage")
            with sqlite3.connect(self.path) as db:
                db.execute("UPDATE costs SET micros=?,settled=1 WHERE id=?", (actual, row))
            return response
        except Exception:
            raise StopBatch("Request unresolved. Reconcile billing before retrying.") from None

    def close(self):
        self.transport.close()


def evaluate(model, packet, mode):
    ticker = packet["ticker"]
    fact_sheet = RULES + json.dumps(packet, sort_keys=True)
    if mode == "single":
        decision = model.with_structured_output(PortfolioDecision).invoke(
            "Give an independent 12-month portfolio assessment for new capital. " + fact_sheet
        )
        if decision is None:
            raise ValueError("Missing structured result")
        return {
            "rating": decision.rating.value,
            "decision": decision.model_dump(mode="json"),
            "eligibility": "review" if not decision.do_not_trade else "blocked",
        }
    roles = defaultdict(lambda: model)
    tools = {k: ToolNode([]) for k in ROLES}
    initial = Propagator().create_initial_state(
        ticker,
        DAY.isoformat(),
        instrument_context=build_instrument_context(ticker),
        fact_sheet=fact_sheet,
    )
    initial.update(
        selected_analysts=list(ROLES),
        run_id=os.urandom(16).hex(),
        facts={
            "ticker": ticker,
            "as_of": DAY.isoformat(),
            "blocked": True,
            "metrics": {},
            "price_date": DAY.isoformat(),
        },
    )
    # The snapshot has no archived news or social feeds. The graph cannot call live vendors.
    with (
        patch.object(sentiment_analyst.get_news, "func", return_value="No archived news"),
        patch.object(sentiment_analyst, "fetch_stocktwits_messages", return_value="No archive"),
        patch.object(sentiment_analyst, "fetch_reddit_posts", return_value="No archive"),
    ):
        graph = GraphSetup(roles, tools, ConditionalLogic()).setup_graph(ROLES).compile()
        state = graph.invoke(initial, config={"recursion_limit": 60})
    record = review(state, assess(state))
    return {**record, "decision": state.get("decision_data"), "review": state.get("analyst_review")}


def run(packets, folder):
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        raise StopBatch("ANTHROPIC_API_KEY is not configured. No requests sent.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    transport = Budget(folder / "budget.sqlite3", httpx.HTTPTransport(retries=0, trust_env=False))
    with httpx.Client(
        transport=transport, follow_redirects=False, trust_env=False, timeout=120
    ) as client:
        model = PilotModel(
            model=MODEL,
            api_key=key,
            base_url="https://api.anthropic.com",
            http_client=client,
            max_retries=0,
            max_tokens=2048,
            effort="low",
        )
        for repeat in range(1, 4):
            for ticker in packets:
                packet = packets[ticker]
                fingerprint = sha256(json.dumps(packet, sort_keys=True).encode()).hexdigest()
                for mode in ("single", "graph"):
                    path = folder / f"{ticker}-{repeat}-{mode}.json"
                    if path.exists():
                        if json.loads(path.read_text())["digest"] != fingerprint:
                            raise StopBatch("Changed evidence. No further calls.")
                        continue
                    start = time.monotonic()
                    try:
                        result = evaluate(model, packet, mode)
                    except Exception as exc:
                        result = {"error": type(exc).__name__}
                    result.update(
                        ticker=ticker,
                        model=MODEL,
                        digest=fingerprint,
                        repeat=repeat,
                        mode=mode,
                        elapsed=time.monotonic() - start,
                    )
                    encoded = json.dumps(result, allow_nan=False)
                    with path.open("x") as out:
                        out.write(encoded)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packets", type=Path)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    payload = json.loads(args.packets.read_text())
    if (
        sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        != "2a16a4272c60e1532e529e029840e6e1f962ca621388fa5063233b52ee86f322"
    ):
        parser.error("Evidence does not match the approved snapshot")
    symbols = [s for group in SECTORS.values() for s in group.split()]
    if list(payload) != symbols or any(
        v.get("ticker") != k
        or v.get("day") != DAY.isoformat()
        or set(v) - {"ticker", "day", "close", "sma20", "distance", "earnings", "revenue", "ocf"}
        for k, v in payload.items()
    ):
        parser.error("Expected only the 20 dated evidence packets")
    if not args.execute:
        print("Ready for 20 × 3 paired observations. No model calls requested.")
    else:
        try:
            run(payload, Path.home() / ".tradingagents" / "sonnet-pilot-20261116")
        except StopBatch as exc:
            raise SystemExit(str(exc)) from None
