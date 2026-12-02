"""Pick the AI provider from config. Add new providers here."""
import os
from typing import Any, Mapping

from flask import Flask

from ..errors import AIConfigError
from .base import AIExtractor

EXTENSION_KEY = "loan_evaluator.extractor"


def build_extractor(settings: Mapping[str, Any]) -> AIExtractor:
    provider = str(settings.get("AI_PROVIDER") or "gemini").strip().lower()
    if provider == "gemini":
        from .gemini_extractor import GeminiExtractor

        return GeminiExtractor(
            api_key=settings.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY", ""),
            model=settings.get("GEMINI_MODEL") or "gemini-3.8-flash",
            timeout_seconds=float(settings.get("AI_TIMEOUT_SECONDS") or 120),
        )
    if provider == "claude":
        from .claude_extractor import ClaudeExtractor

        return ClaudeExtractor(
            api_key=settings.get("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_API_KEY", ""),
            model=settings.get("AI_MODEL") or "claude-sonnet-5-5",
            timeout_seconds=float(settings.get("AI_TIMEOUT_SECONDS") or 120),
            max_tokens=int(settings.get("AI_MAX_TOKENS") or 8000),
        )
    raise AIConfigError(f"Unknown AI_PROVIDER '{provider}' in .env. Use gemini or claude.")


def extractor_for_app(app: Flask) -> AIExtractor:
    """One extractor (and HTTP connection pool) per app. Tests can pre-set app.extensions[EXTENSION_KEY]."""
    extractor = app.extensions.get(EXTENSION_KEY)
    if extractor is None:
        extractor = build_extractor(app.config)
        app.extensions[EXTENSION_KEY] = extractor
    return extractor
