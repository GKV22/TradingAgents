"""Entry point: python -m web [--dev] [--host HOST] [--port PORT]"""
import argparse
import os
import webbrowser

from dotenv import load_dotenv

load_dotenv()
load_dotenv(".env.enterprise", override=False)

# Before any HTTPS client is created: trust the OS certificate store so
# antivirus HTTPS scanning (Norton Web/Mail Shield) doesn't break API calls.
from tradingagents.tls import use_system_trust_store  # noqa: E402

use_system_trust_store()


def main() -> None:
    parser = argparse.ArgumentParser(description="TradingAgents Web UI")
    parser.add_argument("--dev", action="store_true", help="Enable CORS for Vite dev server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7860)
    args = parser.parse_args()

    if args.dev:
        os.environ["TRADINGAGENTS_WEB_DEV"] = "1"
    # The server answers only to this machine's own names. A specific --host is
    # added to them; with 0.0.0.0 list the names other machines will use in
    # TRADINGAGENTS_WEB_ALLOWED_HOSTS (comma-separated).
    if args.host not in ("0.0.0.0", "::", ""):
        extra = os.environ.get("TRADINGAGENTS_WEB_ALLOWED_HOSTS", "")
        os.environ["TRADINGAGENTS_WEB_ALLOWED_HOSTS"] = ",".join(filter(None, [extra, args.host]))

    import uvicorn

    url = f"http://{args.host}:{args.port}"
    print(f"TradingAgents Web UI -> {url}")
    if not args.dev:
        webbrowser.open(url)

    uvicorn.run(
        "web.server:app",
        host=args.host,
        port=args.port,
        reload=False,
    )


if __name__ == "__main__":
    main()
