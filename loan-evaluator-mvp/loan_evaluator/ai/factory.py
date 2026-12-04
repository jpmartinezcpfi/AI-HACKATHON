"""Pick the AI provider from config. Add new providers here."""
import os
from typing import Any, Mapping

from flask import Flask

from ..errors import AIConfigError
from .base import AIExplainer, AIExtractor

EXTENSION_KEY = "loan_evaluator.extractor"
EXPLAINER_KEY = "loan_evaluator.explainer"


def _provider(settings: Mapping[str, Any]) -> str:
    provider = str(settings.get("AI_PROVIDER") or "gemini").strip().lower()
    if provider not in ("gemini", "claude"):
        raise AIConfigError(f"Unknown AI_PROVIDER '{provider}' in .env. Use gemini or claude.")
    return provider


def build_extractor(settings: Mapping[str, Any]) -> AIExtractor:
    if _provider(settings) == "gemini":
        from .gemini_extractor import GeminiExtractor

        return GeminiExtractor(
            api_key=settings.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY", ""),
            model=settings.get("GEMINI_MODEL") or "gemini-3.8-flash",
            timeout_seconds=float(settings.get("AI_TIMEOUT_SECONDS") or 120),
        )
    from .claude_extractor import ClaudeExtractor

    return ClaudeExtractor(
        api_key=settings.get("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_API_KEY", ""),
        model=settings.get("AI_MODEL") or "claude-sonnet-5-5",
        timeout_seconds=float(settings.get("AI_TIMEOUT_SECONDS") or 120),
        max_tokens=int(settings.get("AI_MAX_TOKENS") or 8000),
    )


def build_explainer(settings: Mapping[str, Any]) -> AIExplainer:
    """The same provider and model as the salary-card reader; explanations are short, so a shorter timeout."""
    timeout = min(float(settings.get("AI_TIMEOUT_SECONDS") or 120), 60.0)
    if _provider(settings) == "gemini":
        from .gemini_explainer import GeminiExplainer

        return GeminiExplainer(
            api_key=settings.get("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY", ""),
            model=settings.get("GEMINI_MODEL") or "gemini-3.8-flash",
            timeout_seconds=timeout,
        )
    from .claude_explainer import ClaudeExplainer

    return ClaudeExplainer(
        api_key=settings.get("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_API_KEY", ""),
        model=settings.get("AI_MODEL") or "claude-sonnet-5-5",
        timeout_seconds=timeout,
    )


def extractor_for_app(app: Flask) -> AIExtractor:
    """One extractor (and HTTP connection pool) per app. Tests can pre-set app.extensions[EXTENSION_KEY]."""
    extractor = app.extensions.get(EXTENSION_KEY)
    if extractor is None:
        extractor = build_extractor(app.config)
        app.extensions[EXTENSION_KEY] = extractor
    return extractor


def explainer_for_app(app: Flask) -> AIExplainer:
    """One explainer per app. Tests can pre-set app.extensions[EXPLAINER_KEY]."""
    explainer = app.extensions.get(EXPLAINER_KEY)
    if explainer is None:
        explainer = build_explainer(app.config)
        app.extensions[EXPLAINER_KEY] = explainer
    return explainer
