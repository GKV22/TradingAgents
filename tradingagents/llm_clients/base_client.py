import logging
import warnings
from abc import ABC, abstractmethod
from typing import Any

logger = logging.getLogger(__name__)


def _reason(value: Any) -> str:
    """A provider's finish/stop reason as a lower-case word ("MAX_TOKENS", enums too)."""
    name = getattr(value, "name", None) or str(value or "")
    return name.rsplit(".", 1)[-1].strip().lower()


def _cut_off_reason(meta: dict) -> str | None:
    """Why the reply stopped early, from any provider's response metadata, or None."""
    if _reason(meta.get("finish_reason")) in ("length", "max_tokens"):   # OpenAI chat, Gemini
        return "output limit reached"
    if _reason(meta.get("stop_reason") or meta.get("stopReason")) == "max_tokens":  # Claude, Bedrock
        return "output limit reached"
    if _reason(meta.get("status")) == "incomplete":                      # OpenAI Responses API
        details = meta.get("incomplete_details") or {}
        why = details.get("reason") if isinstance(details, dict) else None
        return "output limit reached" if why in (None, "max_output_tokens") else str(why)
    return None


def _mark_incomplete(response) -> None:
    """Say in the text itself when a reply was cut off or came back empty.

    Otherwise a truncated report reads as a finished one, and an empty step
    passes silently into the next agent's prompt.
    """
    if not isinstance(response.content, str):
        return
    meta = getattr(response, "response_metadata", None) or {}
    why = _cut_off_reason(meta)
    if why:
        logger.warning("Model reply was cut off before it finished (%s)", why)
        response.content += (f"\n\n> **Note:** this answer was cut off before the model "
                             f"finished ({why}), so it is incomplete.")
    elif (not response.content.strip()
          and not getattr(response, "tool_calls", None)
          and not getattr(response, "invalid_tool_calls", None)
          and (getattr(response, "additional_kwargs", None) or {}).get("parsed") is None):
        logger.warning("Model returned no text and no tool call")
        response.content = "> **Note:** the model returned no text for this step."


def normalize_content(response):
    """Normalize LLM response content to a plain string.

    Multiple providers (OpenAI Responses API, Google Gemini 3) return content
    as a list of typed blocks, e.g. [{'type': 'reasoning', ...}, {'type': 'text', 'text': '...'}].
    Downstream agents expect response.content to be a string. This extracts
    and joins the text blocks, discarding reasoning/metadata blocks.
    """
    content = response.content
    if isinstance(content, list):
        texts = [
            item.get("text", "") if isinstance(item, dict) and item.get("type") == "text"
            else item if isinstance(item, str) else ""
            for item in content
        ]
        response.content = "\n".join(t for t in texts if t)
    _mark_incomplete(response)
    return response


class BaseLLMClient(ABC):
    """Abstract base class for LLM clients."""

    def __init__(self, model: str, base_url: str | None = None, **kwargs):
        self.model = model
        self.base_url = base_url
        self.kwargs = kwargs

    def get_provider_name(self) -> str:
        """Return the provider name used in warning messages."""
        provider = getattr(self, "provider", None)
        if provider:
            return str(provider)
        return self.__class__.__name__.removesuffix("Client").lower()

    def warn_if_unknown_model(self) -> None:
        """Warn when the model is outside the known list for the provider."""
        if self.validate_model():
            return

        warnings.warn(
            (
                f"Model '{self.model}' is not in the known model list for "
                f"provider '{self.get_provider_name()}'. Continuing anyway."
            ),
            RuntimeWarning,
            stacklevel=2,
        )

    @abstractmethod
    def get_llm(self) -> Any:
        """Return the configured LLM instance."""
        pass

    @abstractmethod
    def validate_model(self) -> bool:
        """Validate that the model is supported by this client."""
        pass
