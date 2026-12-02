import pytest

from hr_app import create_app
from hr_app.config import Config
from policy_chat.chat_ai import CHAT_EXTENSION_KEY, ChatClient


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
def app():
    return create_app(TestConfig)


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def fake_chat(app):
    fake = FakeChat()
    app.extensions[CHAT_EXTENSION_KEY] = fake
    return fake
