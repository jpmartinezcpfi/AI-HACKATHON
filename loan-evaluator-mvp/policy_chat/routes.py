"""HTTP layer for Tuni. Stateless: the browser sends the recent conversation with each question."""
import logging

from flask import current_app, jsonify, request

from . import policy_chat_bp as bp
from .chat_ai import ChatTurn, chat_client_for_app
from .errors import PolicyChatError
from .prompt import build_system_prompt

log = logging.getLogger("policy_chat")

MAX_MESSAGE_CHARS = 500
MAX_HISTORY_ITEMS = 10
MAX_HISTORY_TEXT_CHARS = 2000


def clean_history(raw: object) -> list[ChatTurn]:
    """Keep well-formed user/assistant turns, trimmed, the last 10, starting with a user turn."""
    if not isinstance(raw, list):
        return []
    turns = [
        ChatTurn(item["role"], item["text"].strip()[:MAX_HISTORY_TEXT_CHARS])
        for item in raw
        if isinstance(item, dict)
        and item.get("role") in ("user", "assistant")
        and isinstance(item.get("text"), str)
        and item["text"].strip()
    ][-MAX_HISTORY_ITEMS:]
    while turns and turns[0].role == "assistant":
        turns.pop(0)
    return turns


@bp.post("/ask")
def ask():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise PolicyChatError("Send your question as JSON.", code="bad_request")
    message = body.get("message")
    message = message.strip() if isinstance(message, str) else ""
    if not message:
        raise PolicyChatError("Type a question for Tuni.", code="empty_message")
    if len(message) > MAX_MESSAGE_CHARS:
        raise PolicyChatError(f"Keep your question under {MAX_MESSAGE_CHARS} characters.", code="message_too_long")
    history = clean_history(body.get("history"))

    client = chat_client_for_app(current_app._get_current_object())
    try:
        reply = client.reply(build_system_prompt(), history, message)
    except PolicyChatError:
        raise
    except Exception:  # never leak internals (or what the employee typed) to the browser or logs
        log.exception("Unexpected error while answering a Tuni question")
        return jsonify(ok=False, code="internal_error", error="Something went wrong. Try again."), 500
    return jsonify(ok=True, reply=reply)


@bp.errorhandler(PolicyChatError)
def handle_chat_error(error: PolicyChatError):
    return jsonify(ok=False, code=error.code, error=error.message), error.http_status
