"""The seam between the app and any AI provider. Implement AIExtractor to add a provider (Gemini and Claude ship)."""
from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..schemas import PayslipExtraction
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
