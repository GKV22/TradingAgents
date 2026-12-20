"""Offline checks for credential boundaries. All credentials are synthetic."""
import asyncio
import os
import traceback
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from tradingagents.dataflows import fred
from tradingagents.llm_clients.factory import create_llm_client
from tradingagents.privacy import redact, validate_endpoint


class EndpointTests(unittest.TestCase):
    def test_local_only_prevents_hosted_fallback(self):
        with patch.dict(os.environ, {"OLLAMA_BASE_URL": "https://remote.example/v1"}):
            for provider in ("openai", "google", "anthropic", "azure", "ollama"):
                with self.subTest(provider=provider), self.assertRaises(ValueError):
                    create_llm_client(provider, "example", local_only=True)
        self.assertEqual(validate_endpoint("ollama", "http://localhost:11434/v1", True),
                         "http://127.0.0.1:11434/v1")
        self.assertEqual(validate_endpoint("ollama", "http://[::1]:11434/v1", True),
                         "http://[::1]:11434/v1")

    def test_local_transport_has_no_proxy_or_redirects(self):
        client = create_llm_client("ollama", "example", "http://localhost:11434/v1",
                                   local_only=True)
        sync = client.kwargs["http_client"]
        async_client = client.kwargs["http_async_client"]
        try:
            for transport in (sync, async_client):
                self.assertFalse(transport.trust_env)
                self.assertFalse(transport.follow_redirects)
        finally:
            sync.close()
            asyncio.run(async_client.aclose())

    def test_provider_binding(self):
        for url in ("http://api.openai.com", "https://api.openai.com.example",
                    "https://api.openai.com:8443", "https://user@api.openai.com",
                    "https://api.openai.com/v1?api_key=dummy", "http://localhost:1234/v1",
                    "https://api.openai.com\\@example", "https://api.openai.com:bad"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_endpoint("openai", url)
        self.assertEqual(validate_endpoint("openai", "https://api.openai.com/v1"),
                         "https://api.openai.com/v1")
        with self.assertRaises(ValueError):
            validate_endpoint("glm", "https://open.bigmodel.cn/api/paas/v4")
        with patch.dict(os.environ, {"OPENAI_API_BASE": "https://untrusted.example"}), \
                self.assertRaises(ValueError):
            create_llm_client("openai", "example")

    def test_explicit_custom_trust_is_provider_specific(self):
        url = "https://gateway.example/ai"
        with patch.dict(os.environ, {"TRADINGAGENTS_TRUSTED_OPENAI_URL": url}):
            self.assertEqual(validate_endpoint("openai", url), url)
            with self.assertRaises(ValueError):
                validate_endpoint("anthropic", url)
            with self.assertRaises(ValueError):
                validate_endpoint("openai", url + "/other")
            with self.assertRaises(ValueError):
                validate_endpoint("openai", url, True)

    def test_model_refresh_blocks_remote_before_key_lookup(self):
        from web import model_list

        with patch.object(model_list, "_key") as lookup, self.assertRaises(model_list.ModelListError):
            model_list.fetch_models("openai", local_only=True)
        lookup.assert_not_called()


class CredentialTests(unittest.TestCase):
    def test_secret_redaction(self):
        with patch.dict(os.environ, {"FRED_API_KEY": "secret/value"}):
            text = redact("secret/value secret%2Fvalue Bearer fakeValue\n"
                          "Cookie: user=private; token=other\n"
                          "postgres://name:credential@host ?api_key=hideMe&n=5 "
                          'X-Goog-Api-Key: fake2 {"access_token": "fake3"}')
            for value in ("secret", "fake", "private", "other", "credential", "hideMe"):
                self.assertNotIn(value, text)
            self.assertIn("n=5", text)

    @patch.dict(os.environ, {"FRED_API_KEY": "synthetic-only"})
    def test_fred_errors_hide_body_and_url(self):
        response = Mock(status_code=400, text="synthetic-only")
        for effect in (response, requests.RequestException("url?api_key=synthetic-only"),
                       Mock(status_code=200, json=Mock(side_effect=ValueError("synthetic-only")))):
            with patch.object(fred.requests, "get", side_effect=[effect]) as get:
                try:
                    fred._request("series", {})
                except RuntimeError:
                    self.assertNotIn("synthetic-only", traceback.format_exc())
                else:
                    self.fail("Expected FRED error")
                self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_build_context_is_allowlisted(self):
        root = Path(__file__).resolve().parents[1]
        rules = [line for line in (root / ".dockerignore").read_text().splitlines()
                 if line and not line.startswith("#")]
        self.assertEqual(rules[0], "**")
        for dummy in ("reports/a.pdf", "ibd-profile/Cookies", ".env.enterprise",
                      "tradingagents/memory.json", "cli/static/policies.yaml"):
            self.assertFalse(any(Path(dummy).match(rule[1:]) for rule in rules[1:]))
        self.assertNotIn("COPY . .", (root / "Dockerfile").read_text())
