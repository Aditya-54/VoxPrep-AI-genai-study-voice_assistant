"""Shared Groq model settings."""

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"

# Reasoning models spend completion tokens on hidden reasoning before the visible
# answer, so a tight limit returns an empty string. Leave room for both.
SHORT_ANSWER_MAX_TOKENS = 1024


def model_options(model_name: str) -> dict:
    """Extra request arguments needed by specific models."""
    if "gpt-oss" in model_name:
        return {"reasoning_effort": "low"}
    return {}
