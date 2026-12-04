"""The seam between the app and any AI provider. Implement AIExtractor (reads salary cards) and AIExplainer
(puts a verdict into words, answers policy questions) to add a provider. Gemini and Claude ship."""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from ..schemas import AIExplanation, AIPolicyAnswer, PayslipExtraction
from ..services.normalizer import NormalizedDocument


@dataclass
class ExtractionResult:
    extraction: PayslipExtraction
    provider: str
    model: str
    attempts: int = 1
    input_tokens: int = 0
    output_tokens: int = 0


class AIExtractor(ABC):
    """Reads one normalized salary card and returns a validated PayslipExtraction.

    Implementations raise loan_evaluator.errors types (AIConfigError, AIServiceError,
    ExtractionFailedError, FileReadError) with messages written for HR users.
    """

    provider: str = "unknown"
    model: str = "unknown"

    @abstractmethod
    def extract(self, document: NormalizedDocument) -> ExtractionResult:
        raise NotImplementedError


@dataclass
class ExplanationResult:
    explanation: AIExplanation
    provider: str
    model: str
    note: str | None = None  # e.g. the fallback model wrote it


@dataclass
class PolicyAnswerResult:
    answer: AIPolicyAnswer
    provider: str
    model: str


class AIExplainer(ABC):
    """Words only. The verdict and every number come from the loan rules (services/affordability.py) and
    are checked again after the AI writes (services/explanation.py). The facts never hold names.

    Implementations raise loan_evaluator.errors types; the caller then shows the standard explanation.
    """

    provider: str = "unknown"
    model: str = "unknown"

    @abstractmethod
    def explain(self, facts: dict[str, Any], policy_text: str, language: str) -> ExplanationResult:
        raise NotImplementedError

    @abstractmethod
    def answer_question(self, question: str, policy_text: str, language: str) -> PolicyAnswerResult:
        raise NotImplementedError
