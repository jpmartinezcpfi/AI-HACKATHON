"""HTTP layer. Thin on purpose: all logic lives in services/ and ai/."""
import logging
from dataclasses import dataclass
from typing import Any

from flask import abort, current_app, jsonify, render_template, request
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from . import loan_evaluator_bp as bp
from .ai.factory import explainer_for_app, extractor_for_app
from .errors import FileReadError, LoanEvaluatorError, UnsupportedFileError
from .schemas import AssessRequest
from .services.explanation import answer_question
from .services.extraction import ExtractionSettings, run_extraction
from .services.loan_assessment import (
    AssessmentSettings, assessment_response, explanation_response, monthly_figures_for, run_assessment,
)
from .services.monthly_figures import (
    government_json, monthly_json, payslip_from_summary, prefill_from_summary, reconcile,
)
from .services.normalizer import ALLOWED_EXTENSIONS, normalize_upload

log = logging.getLogger("loan_evaluator")
MAX_QUESTION_CHARS = 300
_FIELD_NAMES = {
    "amount": "the loan amount", "term_months": "the term", "date_hired": "the date hired", "status": "the status",
    "pay_base": "the monthly pay figure", "existing_deductions": "the monthly existing deductions",
    "basic_salary": "the basic salary", "gross_pay": "gross pay", "net_pay": "net pay",
    "total_deductions": "total deductions", "pay_frequency": "the pay frequency",
    "basic_salary_basis": "the basic salary basis", "language": "the explanation language",
    "balance": "a loan balance", "job_level": "the job level",
}


@dataclass
class Upload:
    data: bytes
    filename: str


def _max_upload_mb() -> int:
    return int(current_app.config.get("MAX_UPLOAD_MB", 10))


def _preview_enabled() -> bool:
    return bool(current_app.debug or current_app.config.get("LOAN_EVALUATOR_DEBUG_PREVIEW"))


def _assessment_settings() -> AssessmentSettings:
    return AssessmentSettings.from_config(current_app.config)


def _read_upload() -> Upload:
    file = request.files.get("file")
    if file is None or not file.filename:
        raise LoanEvaluatorError("Choose a salary card to upload.", code="no_file")
    if not file.filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise UnsupportedFileError("Upload an Excel (.xlsx or .xls), CSV or PDF file.")
    data = file.read()
    if len(data) > _max_upload_mb() * 1024 * 1024:
        raise FileReadError(f"The file is larger than {_max_upload_mb()} MB.", code="file_too_large",
                            http_status=413)
    return Upload(data=data, filename=file.filename)


def _json_body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise LoanEvaluatorError("The page sent something the server couldn't read. Reload the page and try again.",
                                 code="bad_request")
    return data


def _assess_request() -> AssessRequest:
    try:
        return AssessRequest.model_validate(_json_body())
    except ValidationError as exc:
        raise LoanEvaluatorError(_form_problem(exc), code="invalid_form") from exc


def _form_problem(exc: ValidationError) -> str:
    """One short sentence about the first bad value, without echoing what was typed."""
    first = exc.errors()[0] if exc.errors() else {}
    names = [str(part) for part in first.get("loc", ()) if not isinstance(part, int)]
    known = next((_FIELD_NAMES[name] for name in reversed(names) if name in _FIELD_NAMES), None)
    if known:
        return f"Check {known}: it doesn't look like a valid value."
    return "Some values in the form aren't valid numbers or dates. Check them and try again."


def _job_level(summary: dict[str, Any], policy) -> dict[str, Any] | None:
    """The job level the salary card's position or job grade points to (sets the loan maximums)."""
    if not policy.job_levels:
        return None
    fields = summary.get("fields") or {}
    texts = {name: (fields.get(name) or {}).get("value") for name in ("position", "job_grade")}
    level, words = policy.detect_job_level(texts["position"], texts["job_grade"])
    if level is None:
        return {"key": None, "label": None, "source": None, "matched": None}
    source = "position" if texts["position"] and words.casefold() in texts["position"].casefold() else "salary card"
    return {"key": level.key, "label": level.label, "source": source, "matched": words}


def _language(value: Any) -> str:
    return value if value in ("en", "tl") else current_app.config.get("EXPLANATION_LANGUAGE", "en")


@bp.get("/")
def index():
    policy = _assessment_settings().policy
    return render_template(
        "loan_evaluator/index.html",
        max_upload_mb=_max_upload_mb(),
        threshold=float(current_app.config.get("LOW_CONFIDENCE_THRESHOLD", 0.85)),
        debug_preview=_preview_enabled(),
        policy=policy,
    )


@bp.post("/extract")
def extract():
    upload = _read_upload()
    try:
        summary = run_extraction(
            upload.data,
            upload.filename,
            settings=ExtractionSettings.from_config(current_app.config),
            extractor=extractor_for_app(current_app._get_current_object()),
        )
        if summary.get("status") == "ok":
            settings = _assessment_settings()
            summary["monthly_prefill"] = prefill_from_summary(summary, settings.policy, settings.threshold)
            payslip = payslip_from_summary(summary)
            summary["government"] = government_json(payslip, settings.policy)
            summary["reconciliation"] = reconcile(payslip, settings.policy, settings.threshold)
            summary["job_level"] = _job_level(summary, settings.policy)
    except LoanEvaluatorError:
        raise
    except Exception:  # never leak internals (or payslip data) to the browser
        log.exception("Unexpected error while extracting a salary card")
        return jsonify(ok=False, code="internal_error",
                       error="Something went wrong while reading the file. Try again."), 500
    return jsonify(summary)


@bp.post("/monthly-figures")
def monthly_figures():
    """The monthly figures for the form as it is now. No AI; the page calls it as HR edits."""
    payload, settings = _assess_request(), _assessment_settings()
    figures = monthly_figures_for(payload, settings)
    return jsonify(ok=True, monthly=monthly_json(figures), government=government_json(payload.payslip, settings.policy),
                   reconciliation=reconcile(payload.payslip, settings.policy, settings.threshold))


@bp.post("/assess")
def assess():
    """The verdict, worked out by the loan rules, with the standard explanation. No AI."""
    payload = _assess_request()
    settings = _assessment_settings()
    run = run_assessment(payload, settings)
    return jsonify(assessment_response(run, settings, _language(payload.language)))


@bp.post("/assess/explanation")
def assess_explanation():
    """The AI's explanation of the same verdict. The verdict is worked out again here, never taken from
    the browser; if the AI is unavailable or its words fail the checks, the standard explanation comes back."""
    payload = _assess_request()
    settings = _assessment_settings()
    run = run_assessment(payload, settings)
    app = current_app._get_current_object()
    return jsonify(explanation_response(run, settings, _language(payload.language), lambda: explainer_for_app(app)))


@bp.post("/policy-question")
def policy_question():
    data = _json_body()
    question = " ".join(str(data.get("question") or "").split())
    if len(question) < 3 or len(question) > MAX_QUESTION_CHARS:
        raise LoanEvaluatorError(f"Type a question about the loan policy (up to {MAX_QUESTION_CHARS} characters).",
                                 code="invalid_question")
    settings = _assessment_settings()
    app = current_app._get_current_object()
    answer = answer_question(question, settings.policy, settings.policy_text, _language(data.get("language")),
                             lambda: explainer_for_app(app))
    log.info("policy question answered source=%s covered=%s", answer["source"], answer["covered"])
    return jsonify(ok=True, **answer)


@bp.post("/preview")
def preview():
    """Dev only: shows the normalized text the AI receives for spreadsheets."""
    if not _preview_enabled():
        abort(404)
    upload = _read_upload()
    document = normalize_upload(upload.data, upload.filename)
    if document.kind == "pdf":
        pages = f"{document.pdf_pages} page(s), " if document.pdf_pages else ""
        text = f"PDF, {pages}{len(upload.data) // 1024} KB. Sent to the AI as-is (text layer + page images)."
    else:
        text = document.text
    return jsonify(ok=True, kind=document.kind, source_format=document.source_format, text=text,
                   notes=document.notes)


@bp.errorhandler(LoanEvaluatorError)
def handle_known_error(error: LoanEvaluatorError):
    return jsonify(ok=False, code=error.code, error=error.message), error.http_status


@bp.errorhandler(RequestEntityTooLarge)
def handle_too_large(_error):
    return jsonify(ok=False, code="file_too_large",
                   error=f"The file is larger than {_max_upload_mb()} MB."), 413


@bp.errorhandler(Exception)
def handle_unexpected(error: Exception):
    """Anything unexpected: log it on the server, show a plain message, never the details (or payslip data)."""
    if isinstance(error, HTTPException):
        return error
    log.exception("Unexpected error in the loan evaluator")
    return jsonify(ok=False, code="internal_error", error="Something went wrong. Try again."), 500
