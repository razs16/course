import os

import anthropic
from dotenv import load_dotenv

load_dotenv()

DEFAULT_MODEL = "claude-sonnet-5"


class AgentServiceError(Exception):
    """Raised when the AI assistant cannot produce a response."""


class ConfigError(AgentServiceError):
    """Raised when required Anthropic configuration is missing or invalid."""


def _debug_enabled() -> bool:
    return os.environ.get("DEBUG", "").strip().lower() in ("1", "true", "yes")


def is_debug_enabled() -> bool:
    """Public entry point for callers outside this module (e.g. the UI) that
    need to gate developer-only affordances behind the same DEBUG flag used
    for verbose API error messages."""

    return _debug_enabled()


def get_config() -> tuple[str, str]:
    """
    Reads and validates ANTHROPIC_API_KEY and ANTHROPIC_MODEL from the
    environment. Returns (api_key, model_name).

    Falls back to DEFAULT_MODEL if ANTHROPIC_MODEL is unset or blank -
    raises ConfigError only when the API key itself is missing, since
    there is no reasonable default for that.
    """

    api_key = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    model_name = (os.environ.get("ANTHROPIC_MODEL") or "").strip() or DEFAULT_MODEL

    if not api_key:
        raise ConfigError(
            "Missing ANTHROPIC_API_KEY. Add it to a .env file or set it as an "
            "environment variable before running the app."
        )

    return api_key, model_name


def _validate_alternating_messages(messages: list[dict]) -> None:
    """
    The Anthropic API requires the conversation to start with a "user"
    message and to strictly alternate roles from there. Checking this
    up front turns a confusing 400 from the API into a precise local error.
    """

    if not messages:
        raise AgentServiceError("Cannot send an empty conversation to the AI assistant.")

    if messages[0]["role"] != "user":
        raise AgentServiceError(
            "Invalid conversation history: the first message must have role 'user'."
        )

    for previous, current in zip(messages, messages[1:]):
        if previous["role"] == current["role"]:
            raise AgentServiceError(
                "Invalid conversation history: messages must strictly alternate "
                "between 'user' and 'assistant'."
            )


def send_message(
    system_prompt: str,
    messages: list[dict],
    tools: list[dict] | None = None,
):
    """
    Sends one request to Claude and returns the raw SDK response (not just
    its text) so the caller can inspect stop_reason and content blocks.

    This is the single point where the app talks to Anthropic - used both
    for plain replies and as the building block of the agent's multi-turn
    tool-calling loop (see study_agent_runtime.run_agent_turn). messages
    must start with a "user" message and strictly alternate roles.
    """

    api_key, model_name = get_config()
    _validate_alternating_messages(messages)

    client = anthropic.Anthropic(api_key=api_key)

    request = {
        "model": model_name,
        "max_tokens": 1500,
        "system": system_prompt,
        "messages": messages,
    }
    if tools:
        request["tools"] = tools

    try:
        return client.messages.create(**request)
    except anthropic.APIError as error:
        if _debug_enabled():
            # Development mode: surface the real Anthropic error instead of
            # masking it, so a bad model name / key / request is obvious.
            raise AgentServiceError(f"Anthropic API error: {error}") from error

        raise AgentServiceError(
            "The AI assistant is unavailable right now. Please try again in a moment."
        ) from error
