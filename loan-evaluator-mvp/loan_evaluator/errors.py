"""Errors whose message is written for HR users and safe to show in the UI."""


class LoanEvaluatorError(Exception):
    http_status = 400
    code = "error"

    def __init__(self, message: str, *, code: str | None = None, http_status: int | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if http_status:
            self.http_status = http_status


class UnsupportedFileError(LoanEvaluatorError):
    http_status = 415
    code = "unsupported_file"


class FileReadError(LoanEvaluatorError):
    http_status = 422
    code = "unreadable_file"


class AIConfigError(LoanEvaluatorError):
    http_status = 500
    code = "ai_not_configured"


class AIServiceError(LoanEvaluatorError):
    http_status = 503
    code = "ai_unavailable"


class ExtractionFailedError(LoanEvaluatorError):
    http_status = 502
    code = "extraction_failed"
