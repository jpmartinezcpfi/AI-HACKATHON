import inspect
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from google.genai import errors as genai_errors

from policy_chat.chat_ai import (
    ChatTurn,
    ClaudeChatClient,
    GeminiChatClient,
    build_chat_client,
)
from policy_chat.errors import ChatConfigError, ChatServiceError

HISTORY = [ChatTurn("user", "a"), ChatTurn("assistant", "b")]
RATE_LIMIT_MESSAGE = "Tuni is answering a lot of questions right now. Try again in a minute."


class FakeGeminiModels:
    def __init__(self, text=" answer \n", error=None, finish_reason="STOP", errors_by_model=None):
        self.text, self.error, self.finish_reason, self.calls = text, error, finish_reason, []
        self.errors_by_model = errors_by_model or {}

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        error = self.errors_by_model.get(kwargs["model"], self.error)
        if error:
            raise error
        return SimpleNamespace(text=self.text, usage_metadata=None,
                               candidates=[SimpleNamespace(finish_reason=self.finish_reason)])


REAL_CLAUDE_CREATE = inspect.signature(anthropic.Anthropic(api_key="x").messages.create)


class FakeClaudeMessages:
    def __init__(self, text=" answer \n", error=None, stop_reason="end_turn"):
        self.text, self.error, self.stop_reason, self.calls = text, error, stop_reason, []

    def create(self, **kwargs):
        REAL_CLAUDE_CREATE.bind(**kwargs)  # fails like the real SDK on an unknown argument
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)], usage=None,
                               stop_reason=self.stop_reason)


def gemini(**kw):
    models = FakeGeminiModels(**kw)
    return GeminiChatClient(api_key="", model="m", client=SimpleNamespace(models=models)), models


def claude(**kw):
    messages = FakeClaudeMessages(**kw)
    return ClaudeChatClient(api_key="", model="m", client=SimpleNamespace(messages=messages)), messages


def anthropic_error(cls, status):
    response = httpx2.Response(status, request=httpx2.Request("POST", "https://example.test"))
    return cls(message="x", response=response, body=None)


def test_gemini_sends_system_history_and_message():
    client, models = gemini()
    assert client.reply("SYS", HISTORY, "c") == "answer"
    call = models.calls[0]
    assert call["config"].system_instruction == "SYS"
    assert call["config"].temperature == 0.2
    contents = call["contents"]
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[-1].parts[0].text == "c"


def test_claude_sends_system_history_and_message():
    client, messages = claude()
    assert client.reply("SYS", HISTORY, "c") == "answer"
    call = messages.calls[0]
    assert call["system"][0]["text"] == "SYS"
    assert [m["role"] for m in call["messages"]] == ["user", "assistant", "user"]
    assert call["messages"][-1]["content"] == "c"


def test_gemini_rate_limit_maps_to_friendly_error():
    client, _ = gemini(error=genai_errors.APIError(429, {"error": {"message": "quota", "status": "RESOURCE_EXHAUSTED"}}))
    with pytest.raises(ChatServiceError) as info:
        client.reply("SYS", [], "c")
    assert info.value.code == "rate_limited" and info.value.message == RATE_LIMIT_MESSAGE


def test_claude_rate_limit_maps_to_friendly_error():
    client, _ = claude(error=anthropic_error(anthropic.RateLimitError, 429))
    with pytest.raises(ChatServiceError) as info:
        client.reply("SYS", [], "c")
    assert info.value.code == "rate_limited" and info.value.message == RATE_LIMIT_MESSAGE


def test_claude_timeout_maps_to_friendly_error():
    client, _ = claude(error=anthropic.APITimeoutError(request=httpx2.Request("POST", "https://example.test")))
    with pytest.raises(ChatServiceError) as info:
        client.reply("SYS", [], "c")
    assert info.value.code == "ai_timeout"


def test_empty_reply_raises_no_answer():
    client, _ = gemini(text="")
    with pytest.raises(ChatServiceError) as info:
        client.reply("SYS", [], "c")
    assert info.value.code == "no_answer" and info.value.http_status == 502


def test_missing_key_raises_config_error():
    with pytest.raises(ChatConfigError, match="GEMINI_API_KEY"):
        GeminiChatClient(api_key="", model="m")
    with pytest.raises(ChatConfigError, match="ANTHROPIC_API_KEY"):
        ClaudeChatClient(api_key="", model="m")


def test_build_chat_client_picks_provider():
    client = build_chat_client({"AI_PROVIDER": "claude", "ANTHROPIC_API_KEY": "k", "CHAT_TIMEOUT_SECONDS": 12})
    assert isinstance(client, ClaudeChatClient)
    assert client.model == "claude-sonnet-5-5"
    assert client.timeout_seconds == 12
    client = build_chat_client({"AI_PROVIDER": "gemini", "GEMINI_API_KEY": "k"})
    assert isinstance(client, GeminiChatClient) and client.model == "gemini-3.8-flash"
    assert client.timeout_seconds == 30


def test_build_chat_client_rejects_unknown_provider():
    with pytest.raises(ChatConfigError, match="openai"):
        build_chat_client({"AI_PROVIDER": "openai"})


def test_gemini_cut_off_reply_is_not_shown():
    client, _ = gemini(text="- Department Manager: PHP 7", finish_reason="MAX_TOKENS")
    with pytest.raises(ChatServiceError) as info:
        client.reply("SYS", [], "c")
    assert info.value.code == "cut_off" and info.value.http_status == 502


def test_claude_cut_off_reply_is_not_shown():
    client, _ = claude(text="- Department Manager: PHP 7", stop_reason="max_tokens")
    with pytest.raises(ChatServiceError) as info:
        client.reply("SYS", [], "c")
    assert info.value.code == "cut_off"


def test_claude_does_not_retry():
    assert ClaudeChatClient(api_key="k", model="m").client.max_retries == 0


def test_gemini_total_wait_stays_within_timeout():
    # The main model and the backup each get one attempt; both together fit in CHAT_TIMEOUT_SECONDS.
    options = GeminiChatClient(api_key="k", model="m", timeout_seconds=30).client._api_client._http_options
    assert options.retry_options.attempts == 1
    assert 2 * options.timeout <= 30_000


def busy_error():
    return genai_errors.ServerError(503, {"error": {"message": "high demand", "status": "UNAVAILABLE"}})


def gemini_with_backup(**kw):
    models = FakeGeminiModels(**kw)
    client = GeminiChatClient(api_key="", model="main", fallback_model="lite", client=SimpleNamespace(models=models))
    return client, models


def test_gemini_switches_to_backup_when_busy():
    client, models = gemini_with_backup(errors_by_model={"main": busy_error()})
    assert client.reply("SYS", [], "c") == "answer"
    assert [call["model"] for call in models.calls] == ["main", "lite"]
    assert models.calls[1]["config"].system_instruction == "SYS"


def test_gemini_backup_also_busy_shows_busy_message():
    client, models = gemini_with_backup(error=busy_error())
    with pytest.raises(ChatServiceError) as info:
        client.reply("SYS", [], "c")
    assert info.value.code == "ai_busy"
    assert [call["model"] for call in models.calls] == ["main", "lite"]


def test_gemini_does_not_switch_on_rate_limit():
    client, models = gemini_with_backup(error=genai_errors.APIError(429, {"error": {"message": "quota"}}))
    with pytest.raises(ChatServiceError) as info:
        client.reply("SYS", [], "c")
    assert info.value.code == "rate_limited"
    assert [call["model"] for call in models.calls] == ["main"]


def test_build_chat_client_backup_model_settings():
    default = build_chat_client({"AI_PROVIDER": "gemini", "GEMINI_API_KEY": "k"})
    assert default.fallback_model == "gemini-3.5-flash-lite"
    custom = build_chat_client({"AI_PROVIDER": "gemini", "GEMINI_API_KEY": "k", "GEMINI_FALLBACK_MODEL": "x-lite"})
    assert custom.fallback_model == "x-lite"
    same = build_chat_client({"AI_PROVIDER": "gemini", "GEMINI_API_KEY": "k",
                              "GEMINI_MODEL": "gemini-3.5-flash-lite"})
    assert same.fallback_model is None
