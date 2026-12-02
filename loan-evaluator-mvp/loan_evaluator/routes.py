"""HTTP layer. Thin on purpose: all logic lives in services/ and ai/."""
import logging
from dataclasses import dataclass

from flask import abort, current_app, jsonify, render_template, request
from werkzeug.exceptions import RequestEntityTooLarge

from . import loan_evaluator_bp as bp
from .ai.factory import extractor_for_app
from .errors import FileReadError, LoanEvaluatorError, UnsupportedFileError
from .services.extraction import ExtractionSettings, run_extraction
from .services.normalizer import ALLOWED_EXTENSIONS, normalize_upload

log = logging.getLogger("loan_evaluator")


@dataclass
class Upload:
    data: bytes
    filename: str


def _max_upload_mb() -> int:
    return int(current_app.config.get("MAX_UPLOAD_MB", 10))


def _preview_enabled() -> bool:
    return bool(current_app.debug or current_app.config.get("LOAN_EVALUATOR_DEBUG_PREVIEW"))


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


@bp.get("/")
def index():
    return render_template(
        "loan_evaluator/index.html",
        max_upload_mb=_max_upload_mb(),
        threshold=float(current_app.config.get("LOW_CONFIDENCE_THRESHOLD", 0.85)),
        debug_preview=_preview_enabled(),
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
    except LoanEvaluatorError:
        raise
    except Exception:  # never leak internals (or payslip data) to the browser
        log.exception("Unexpected error while extracting a salary card")
        return jsonify(ok=False, code="internal_error",
                       error="Something went wrong while reading the file. Try again."), 500
    return jsonify(summary)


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
