"""Configuration for the Employee Portal app. Values come from environment variables or the .env file,
the same .env the HR Portal reads (one AI key for both)."""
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


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-only-change-me")

    # Tuni (the loan policy chatbot): which AI answers, and how long an answer may take.
    AI_PROVIDER = os.getenv("AI_PROVIDER", "bedrock")  # bedrock (AWS Bedrock through the AI Gateway), gemini or claude
    AI_GATEWAY_URL = os.getenv("AI_GATEWAY_URL", "").strip()
    AI_GATEWAY_API_KEY = os.getenv("AI_GATEWAY_API_KEY", "").strip()
    AI_GATEWAY_MODEL = os.getenv("AI_GATEWAY_MODEL", "").strip()
    AI_GATEWAY_AUTH_HEADER = os.getenv("AI_GATEWAY_AUTH_HEADER", "Authorization").strip() or "Authorization"
    # With an Amazon Bedrock API key (ABSK...) and no AI_GATEWAY_URL, the app calls Bedrock in this AWS Region.
    AI_GATEWAY_REGION = os.getenv("AI_GATEWAY_REGION", "us-east-1").strip() or "us-east-1"
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
    AI_MODEL = os.getenv("AI_MODEL", "claude-sonnet-5-5")  # Claude model
    CHAT_TIMEOUT_SECONDS = _env_float("CHAT_TIMEOUT_SECONDS", 30.0)
