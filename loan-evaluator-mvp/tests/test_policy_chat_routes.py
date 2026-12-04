"""Tuni's endpoint, POST /policy-chat/ask, on the Employee Portal app. Uses the `employee_app` and
`employee_client` fixtures from conftest.py and a fake chat client, so no test calls a real AI service."""
import pytest

from employee_app import create_app
from employee_app.config import Config
from policy_chat.chat_ai import CHAT_EXTENSION_KEY, ChatClient, ChatTurn
from policy_chat.errors import ChatServiceError
from policy_chat.routes import clean_history

ASK = "/policy-chat/ask"


class TestConfig(Config):
    TESTING = True


class FakeChat(ChatClient):
    provider = "fake"
    model = "fake"

    def __init__(self):
        self.calls = []
        self.error = None
        self.text = "reply text"

    def reply(self, system, history, message):
        self.calls.append((system, history, message))
        if self.error:
            raise self.error
        return self.text


@pytest.fixture
def fake_chat(employee_app):
    fake = FakeChat()
    employee_app.extensions[CHAT_EXTENSION_KEY] = fake
    return fake


def test_ask_returns_reply(employee_client, fake_chat):
    r = employee_client.post(ASK, json={"message": " Who can apply? ", "history": []})
    assert r.status_code == 200
    assert r.get_json() == {"ok": True, "reply": "reply text"}
    system, history, message = fake_chat.calls[0]
    assert message == "Who can apply?"
    assert "3.17.2.3" in system
    assert history == []


def test_ask_passes_cleaned_history(employee_client, fake_chat):
    history = [{"role": "user", "text": "a"}, {"role": "assistant", "text": "b"}]
    employee_client.post(ASK, json={"message": "c", "history": history})
    assert fake_chat.calls[0][1] == [ChatTurn("user", "a"), ChatTurn("assistant", "b")]


def test_ask_rejects_blank_message(employee_client, fake_chat):
    r = employee_client.post(ASK, json={"message": "   "})
    assert r.status_code == 400 and r.get_json()["code"] == "empty_message"
    assert r.get_json()["error"] == "Type a question for Tuni."
    r = employee_client.post(ASK, json={"message": 5})
    assert r.status_code == 400 and r.get_json()["code"] == "empty_message"
    assert fake_chat.calls == []


def test_ask_rejects_long_message(employee_client, fake_chat):
    r = employee_client.post(ASK, json={"message": "x" * 501})
    assert r.status_code == 400 and r.get_json()["code"] == "message_too_long"
    assert r.get_json()["error"] == "Keep your question under 500 characters."
    assert employee_client.post(ASK, json={"message": "x" * 500}).status_code == 200


def test_ask_rejects_non_json(employee_client, fake_chat):
    r = employee_client.post(ASK, data="hi", content_type="text/plain")
    assert r.status_code == 400 and r.get_json()["code"] == "bad_request"
    r = employee_client.post(ASK, json=["not", "an", "object"])
    assert r.status_code == 400 and r.get_json()["code"] == "bad_request"


def test_ask_maps_chat_errors(employee_client, fake_chat):
    fake_chat.error = ChatServiceError("Tuni is answering a lot of questions right now. Try again in a minute.",
                                       code="rate_limited")
    r = employee_client.post(ASK, json={"message": "hi"})
    assert r.status_code == 503
    assert r.get_json() == {"ok": False, "code": "rate_limited",
                            "error": "Tuni is answering a lot of questions right now. Try again in a minute."}


def test_ask_hides_unexpected_errors(employee_client, fake_chat):
    fake_chat.error = RuntimeError("secret")
    r = employee_client.post(ASK, json={"message": "hi"})
    assert r.status_code == 500 and r.get_json()["code"] == "internal_error"
    assert "secret" not in r.get_data(as_text=True)


def test_ask_without_key_returns_config_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    class NoKey(TestConfig):
        AI_PROVIDER = "gemini"
        GEMINI_API_KEY = ""

    client = create_app(NoKey).test_client()
    assert client.get("/").status_code == 200  # the portal still opens; only Tuni's answers need the key
    r = client.post(ASK, json={"message": "hi"})
    assert r.status_code == 500 and r.get_json()["code"] == "chat_not_configured"
    assert "GEMINI_API_KEY is not set" in r.get_json()["error"]


def test_clean_history_drops_bad_items():
    raw = [{"role": "system", "text": "x"}, {"role": "user", "text": 3}, {"role": "user", "text": "  "},
           "junk", None, {"role": "user", "text": "ok"}, {"role": "assistant", "text": "fine"}]
    assert clean_history(raw) == [ChatTurn("user", "ok"), ChatTurn("assistant", "fine")]


def test_clean_history_keeps_last_ten_and_trims_text():
    raw = [{"role": "user" if i % 2 == 0 else "assistant", "text": f"t{i}"} for i in range(50)]
    cleaned = clean_history(raw)
    assert len(cleaned) == 10 and cleaned[0] == ChatTurn("user", "t40")
    assert len(clean_history([{"role": "user", "text": "y" * 3000}])[0].text) == 2000


def test_clean_history_drops_leading_assistant():
    raw = [{"role": "assistant", "text": "a"}, {"role": "user", "text": "b"}, {"role": "assistant", "text": "c"}]
    assert clean_history(raw) == [ChatTurn("user", "b"), ChatTurn("assistant", "c")]


def test_clean_history_non_list():
    assert clean_history("x") == [] and clean_history(None) == [] and clean_history({}) == []
