"""A PDF for a chat API that takes text and images but not PDF files (the AI Gateway): the text of each
page, and a picture of each page. Gemini and Claude read the PDF itself and see both; this gives the model
behind the gateway the same two things, so scans need no separate OCR.
"""
import base64
import io
from dataclasses import dataclass, field

from ..errors import AIConfigError, FileReadError

MAX_IMAGE_SIDE = 1600  # pixels on the long side; enough for small print, light on the request


@dataclass
class PdfPages:
    page_count: int = 0
    texts: list[str] = field(default_factory=list)  # every page's text layer ("" on a scan)
    images: list[str] = field(default_factory=list)  # base64 PNG of the first pages only

    @property
    def has_text(self) -> bool:
        return any(text.strip() for text in self.texts)


def pdf_pages(data: bytes, max_image_pages: int = 5) -> PdfPages:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:  # installed with requirements.txt
        raise AIConfigError("Reading PDFs needs the pypdfium2 package. Run: "
                            ".venv\\Scripts\\python -m pip install -r requirements.txt", code="missing_package") from exc
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise FileReadError("This PDF couldn't be opened. It may be password-protected or damaged; open it and use "
                            "Print > Save as PDF to make a clean copy, then upload that.") from exc
    try:
        pages = [pdf[index] for index in range(len(pdf))]
        texts = [page.get_textpage().get_text_range().replace("\r\n", "\n").replace("\r", "\n") for page in pages]
        images = []
        for page in pages[:max_image_pages]:
            width, height = page.get_size()
            scale = min(150 / 72, MAX_IMAGE_SIDE / max(width, height, 1))
            buffer = io.BytesIO()
            page.render(scale=scale).to_pil().save(buffer, format="PNG")
            images.append(base64.b64encode(buffer.getvalue()).decode("ascii"))
        return PdfPages(page_count=len(pages), texts=texts, images=images)
    finally:
        pdf.close()
