"""File bytes in, form-ready summary out. Routes and scripts call run_extraction; the future
loan-eligibility service can call it too and read the same summary."""
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..ai.base import AIExtractor
from .evidence_check import check_pay_period, verify_evidence
from .normalizer import NormalizeLimits, normalize_upload
from .payslip_summary import build_summary

log = logging.getLogger("loan_evaluator")


@dataclass(frozen=True)
class ExtractionSettings:
    low_confidence_threshold: float = 0.85
    limits: NormalizeLimits = field(default_factory=NormalizeLimits)

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "ExtractionSettings":
        return cls(low_confidence_threshold=float(config.get("LOW_CONFIDENCE_THRESHOLD", 0.85)))


def run_extraction(data: bytes, filename: str, *, settings: ExtractionSettings,
                   extractor: AIExtractor) -> dict[str, Any]:
    started = time.perf_counter()
    document = normalize_upload(data, filename, settings.limits)
    result = extractor.extract(document)
    checks = {**verify_evidence(result.extraction, document), **check_pay_period(result.extraction)}
    summary = build_summary(result.extraction, checks=checks, threshold=settings.low_confidence_threshold,
                            extra_notes=document.notes)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    summary["meta"] = {
        "source_format": document.source_format,
        "provider": result.provider,
        "model": result.model,
        "attempts": result.attempts,
        "elapsed_ms": elapsed_ms,
        "evidence_checked": bool(checks),
    }
    to_review = sum(1 for f in summary["fields"].values() if f["low_confidence"])
    # Metadata only: never the file name (often the employee's name), contents or extracted values.
    log.info("extracted format=%s size_kb=%d status=%s to_review=%d attempts=%d tokens_in=%d tokens_out=%d ms=%d",
             document.source_format, len(data) // 1024, summary["status"], to_review, result.attempts,
             result.input_tokens, result.output_tokens, elapsed_ms)
    return summary
