"""Configuration for the demo host app. Values come from environment variables or the .env file."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-change-me")

    # Loan evaluator. The blueprint falls back to these same defaults if a host app leaves them out.
    # Which AI reads salary cards and writes explanations: bedrock (AWS Bedrock through the company's AI Gateway,
    # the default), gemini or claude.
    AI_PROVIDER = os.getenv("AI_PROVIDER", "bedrock")
    AI_GATEWAY_URL = os.getenv("AI_GATEWAY_URL", "").strip()  # from the AI Gateway portal, e.g. https://.../v1
    AI_GATEWAY_API_KEY = os.getenv("AI_GATEWAY_API_KEY", "").strip()
    AI_GATEWAY_MODEL = os.getenv("AI_GATEWAY_MODEL", "").strip()  # a Bedrock model name the portal lists
    AI_GATEWAY_AUTH_HEADER = os.getenv("AI_GATEWAY_AUTH_HEADER", "Authorization").strip() or "Authorization"
    # With an Amazon Bedrock API key (ABSK...) and no AI_GATEWAY_URL, the app calls Bedrock in this AWS Region.
    AI_GATEWAY_REGION = os.getenv("AI_GATEWAY_REGION", "us-east-1").strip() or "us-east-1"
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
    AI_MODEL = os.getenv("AI_MODEL", "claude-sonnet-5-5")  # Claude model
    AI_TIMEOUT_SECONDS = _env_float("AI_TIMEOUT_SECONDS", 120.0)
    AI_MAX_TOKENS = _env_int("AI_MAX_TOKENS", 8000)
    CHAT_TIMEOUT_SECONDS = _env_float("CHAT_TIMEOUT_SECONDS", 30.0)  # Tuni, the floating loan policy chat
    LOW_CONFIDENCE_THRESHOLD = _env_float("LOW_CONFIDENCE_THRESHOLD", 0.85)
    MAX_UPLOAD_MB = _env_int("MAX_UPLOAD_MB", 10)
    LOAN_EVALUATOR_DEBUG_PREVIEW = _env_flag("LOAN_EVALUATOR_DEBUG_PREVIEW")

    # Loan assessment. Blank paths use the SAMPLE policy in loan_evaluator/policy/ (from the pitch deck).
    LOAN_POLICY_RULES = os.getenv("LOAN_POLICY_RULES", "").strip()  # the numbers the math uses (.json)
    LOAN_POLICY_TEXT = os.getenv("LOAN_POLICY_TEXT", "").strip()  # the text the AI quotes (.md)
    EXPLANATION_LANGUAGE = os.getenv("EXPLANATION_LANGUAGE", "en").strip() or "en"  # en, or tl for Taglish

    # Flask rejects request bodies above this. The extra 256 KB covers multipart overhead,
    # so a file of exactly MAX_UPLOAD_MB still gets through; the route checks the file itself.
    MAX_CONTENT_LENGTH = MAX_UPLOAD_MB * 1024 * 1024 + 256 * 1024
