"""Shared credential redaction and model destination policy.

Custom remote gateways must be approved outside the web settings in
TRADINGAGENTS_TRUSTED_<PROVIDER>_URL (uppercase, replace '-' with '_').
The value is the complete HTTPS base URL, including any gateway prefix.
"""
from __future__ import annotations

import os
import re
from urllib.parse import quote, quote_plus, urlsplit

# Only first-party origins receive the corresponding account key by default.
_HOSTS = {
    "openai": "api.openai.com", "anthropic": "api.anthropic.com",
    "google": "generativelanguage.googleapis.com", "xai": "api.x.ai",
    "deepseek": "api.deepseek.com", "qwen": "dashscope-intl.aliyuncs.com",
    "qwen-cn": "dashscope.aliyuncs.com", "glm": "api.z.ai",
    "glm-cn": "open.bigmodel.cn", "minimax": "api.minimax.io",
    "minimax-cn": "api.minimaxi.com", "openrouter": "openrouter.ai",
    "perplexity": "api.perplexity.ai", "mistral": "api.mistral.ai",
    "kimi": "api.moonshot.ai", "groq": "api.groq.com", "nvidia": "integrate.api.nvidia.com",
}
_LOCAL = {"ollama", "openai_compatible"}
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_SECRETS = re.compile(r"(?:API_?KEY|PASSWORD|PASSWD|SECRET|TOKEN|PRIVATE_KEY|DSN)$", re.I)
_AUTH = re.compile(r"(?i)\b(Bearer|Basic)[ \t]+[^\s,;\"'<>]+")
_PARAM = re.compile(
    r"""(?ix)(\b(?:[\w-]+[_-])?(?:api[_-]?key|token|secret|password|passwd|signature|sig|key|authorization)"""
    r"""\b["']?\s*[:=]\s*["']?)(?!\[REDACTED\])[^&\s'"<>;,}\]]+"""
)
_COOKIE = re.compile(r"(?im)\b((?:set-)?cookie\s*:\s*)[^\r\n]+")
_USERINFO = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^/@\s]+@")


def redact(text: object) -> str:
    """Mask credential values without disclosing malformed URLs in errors."""
    result = str(text)
    secrets = {v for k, v in os.environ.items() if _SECRETS.search(k) and len(v) >= 4}
    for secret in sorted(secrets, key=len, reverse=True):
        for form in {secret, quote(secret, safe=""), quote_plus(secret)}:
            result = result.replace(form, "[REDACTED]")
    result = _USERINFO.sub(r"\1[REDACTED]@", result)
    result = _COOKIE.sub(r"\1[REDACTED]", result)
    result = _AUTH.sub(r"\1 [REDACTED]", result)
    return _PARAM.sub(r"\1[REDACTED]", result)


def validate_endpoint(provider: str, url: str | None, local_only: bool = False) -> str | None:
    """Resolve the effective endpoint or fail before constructing an SDK client."""
    if not isinstance(provider, str):
        raise ValueError("Missing model provider")
    provider = provider.lower()
    if provider not in _HOSTS and provider not in _LOCAL and provider not in {"azure", "bedrock"}:
        raise ValueError("Unsupported LLM provider")
    if local_only and provider not in _LOCAL:
        raise ValueError("Local-only mode requires Ollama or a local OpenAI-compatible server")
    if not url:
        if provider == "ollama":
            url = os.getenv("OLLAMA_BASE_URL") or "http://localhost:11434/v1"
        elif provider == "openai_compatible":
            raise ValueError("Provider 'openai_compatible' requires a base_url")
        elif provider == "openai":
            url = os.getenv("OPENAI_API_BASE") or os.getenv("OPENAI_BASE_URL")
        elif provider == "anthropic":
            url = os.getenv("ANTHROPIC_BASE_URL")
        elif provider == "azure":
            url = os.getenv("AZURE_OPENAI_ENDPOINT")
        if not url:
            return None
    if not isinstance(url, str) or re.search(r"[\x00-\x20\x7f\\?#]", url):
        raise ValueError("Malformed model endpoint")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("Malformed model endpoint") from None
    if (parts.scheme not in {"http", "https"} or not host or parts.username is not None
            or port == 0 or "%" in parts.netloc or not parts.netloc.isascii()):
        raise ValueError("Invalid model endpoint origin")
    if host in _LOOPBACK and provider in _LOCAL:
        # Avoid name resolution during a local-only run, even for localhost.
        if local_only and host == "localhost":
            return parts._replace(netloc="127.0.0.1" + (f":{port}" if port else "")).geturl()
        return url
    if local_only:
        raise ValueError("Local-only mode requires a loopback model endpoint")
    if parts.scheme != "https":
        raise ValueError("Remote model endpoints require HTTPS")
    if port in (None, 443) and (host == _HOSTS.get(provider) or (
        provider == "azure" and host.endswith(".openai.azure.com")
    )):
        return url
    key = "TRADINGAGENTS_TRUSTED_" + provider.upper().replace("-", "_") + "_URL"
    if url.rstrip("/") != os.getenv(key, "").rstrip("/"):
        raise ValueError(f"Unapproved model endpoint. Configure {key} for a trusted gateway")
    return url
