"""Errors whose message is written for employees and safe to show in the chat."""


class PolicyChatError(Exception):
    http_status = 400
    code = "error"

    def __init__(self, message: str, *, code: str | None = None, http_status: int | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if http_status:
            self.http_status = http_status


class ChatConfigError(PolicyChatError):
    http_status = 500
    code = "chat_not_configured"


class ChatServiceError(PolicyChatError):
    http_status = 503
    code = "chat_unavailable"
