from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock

import fitz  # PyMuPDF
from PIL import Image, ImageOps
from docx import Document

from app.config import get_settings

logger = logging.getLogger(__name__)

_rapid_ocr = None
_rapid_ocr_lock = Lock()
_OCR_PDF_DPI = 150


@dataclass
class PageExtraction:
    page_number: int
    source: str
    text_chars: int
    elapsed_seconds: float
    ocr_confidence: float | None = None
    low_confidence: bool = False


@dataclass
class DocumentExtraction:
    text: str
    source: str
    elapsed_seconds: float
    pages: list[PageExtraction]
    quality_flags: list[str]

    @property
    def average_ocr_confidence(self) -> float | None:
        """Mean confidence of OCR pages only; digital text pages have no OCR score."""
        scores = [p.ocr_confidence for p in self.pages if p.ocr_confidence is not None]
        return round(sum(scores) / len(scores), 4) if scores else None

    @property
    def requires_review(self) -> bool:
        """True when extraction produced a low-confidence, sparse, or empty page signal."""
        return bool(self.quality_flags)

    def to_metadata(self) -> dict:
        return {
            "source": self.source,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
            "text_chars": len(self.text),
            "average_ocr_confidence": self.average_ocr_confidence,
            "quality_flags": self.quality_flags,
            "pages": [asdict(page) for page in self.pages],
        }


@dataclass
class OCRResult:
    text: str
    confidence: float | None
    elapsed_seconds: float


def _get_rapid_ocr():
    """Lazily initialize RapidOCR so text-only workloads do not load OCR models."""
    global _rapid_ocr
    if _rapid_ocr is None:
        with _rapid_ocr_lock:
            if _rapid_ocr is None:
                try:
                    from rapidocr import RapidOCR
                except ImportError as exc:
                    raise RuntimeError(
                        "RapidOCR is not installed. Install the app requirements to OCR images/scanned PDFs."
                    ) from exc
                _rapid_ocr = RapidOCR()
    return _rapid_ocr


def _ocr_image(img: Image.Image) -> OCRResult:
    """OCR one page and preserve confidence and wall-clock latency."""
    started = time.perf_counter()
    normalized = ImageOps.exif_transpose(img)
    if normalized.mode not in ("RGB", "L"):
        normalized = normalized.convert("RGB")
    max_dimension = max(normalized.size)
    if max_dimension > 2500:
        scale = 2500 / max_dimension
        normalized = normalized.resize(
            (max(1, int(normalized.width * scale)), max(1, int(normalized.height * scale))),
            Image.Resampling.LANCZOS,
        )

    result = _get_rapid_ocr()(normalized)
    texts = getattr(result, "txts", None)
    scores = getattr(result, "scores", None)
    if texts is None and isinstance(result, tuple):
        # Compatibility with earlier RapidOCR return tuples: (rows, elapsed).
        rows = result[0] if result else None
        texts = [row[1] for row in rows or [] if len(row) > 1]
        scores = [row[2] for row in rows or [] if len(row) > 2]
    clean_text = "\n".join(str(text).strip() for text in (texts or []) if str(text).strip())
    valid_scores: list[float] = []
    for score in scores or []:
        try:
            valid_scores.append(float(score))
        except (TypeError, ValueError):
            continue
    confidence = sum(valid_scores) / len(valid_scores) if valid_scores else None
    return OCRResult(
        text=clean_text,
        confidence=round(confidence, 4) if confidence is not None else None,
        elapsed_seconds=round(time.perf_counter() - started, 4),
    )


def _low_confidence_page(text: str, confidence: float | None, *, source: str, minimum_chars: int, minimum_confidence: float) -> bool:
    if len(text.strip()) < minimum_chars:
        return True
    if source == "embedded_text_sparse":
        return True
    return source == "rapidocr" and (confidence is None or confidence < minimum_confidence)


def extract_document(path: Path, min_chars_per_page: int | None = None) -> DocumentExtraction:
    """Extract a document with per-page source, OCR confidence, and latency metadata."""
    settings = get_settings()
    threshold = min_chars_per_page if min_chars_per_page is not None else settings.min_text_chars_per_page
    minimum_chars = settings.ocr_min_text_chars
    minimum_confidence = settings.ocr_min_confidence
    started = time.perf_counter()
    suffix = path.suffix.lower()
    pages: list[PageExtraction] = []
    parts: list[str] = []
    flags: list[str] = []

    if suffix == ".pdf":
        document = fitz.open(path)
        try:
            for page_index, page in enumerate(document):
                if page_index >= settings.ocr_page_limit:
                    flags.append(f"PDF_PAGE_LIMIT_REACHED:{settings.ocr_page_limit}")
                    logger.warning("PDF page limit reached (%s pages): %s", settings.ocr_page_limit, path.name)
                    break
                page_started = time.perf_counter()
                embedded = (page.get_text("text") or "").strip()
                if len(embedded) >= threshold:
                    source = "embedded_text"
                    text = embedded
                    confidence = None
                    page_elapsed = time.perf_counter() - page_started
                else:
                    pixmap = page.get_pixmap(dpi=_OCR_PDF_DPI, alpha=False)
                    image = Image.frombytes("RGB", [pixmap.width, pixmap.height], pixmap.samples)
                    ocr = _ocr_image(image)
                    text = ocr.text or embedded
                    source = "rapidocr" if ocr.text else "embedded_text_sparse"
                    confidence = ocr.confidence
                    page_elapsed = time.perf_counter() - page_started
                low = _low_confidence_page(
                    text,
                    confidence,
                    source=source,
                    minimum_chars=minimum_chars,
                    minimum_confidence=minimum_confidence,
                )
                pages.append(PageExtraction(page_index + 1, source, len(text), round(page_elapsed, 4), confidence, low))
                if low:
                    flags.append(f"LOW_CONFIDENCE_PAGE:{page_index + 1}")
                if source.startswith("embedded_text"):
                    logger.info("PDF extraction %s page %s source=%s chars=%s elapsed=%.4fs", path.name, page_index + 1, source, len(text), page_elapsed)
                else:
                    logger.info("PDF OCR %s page %s confidence=%s chars=%s elapsed=%.4fs", path.name, page_index + 1, confidence, len(text), page_elapsed)
                if text:
                    parts.append(text)
        finally:
            document.close()
        source = "mixed" if len({p.source for p in pages}) > 1 else (pages[0].source if pages else "empty_pdf")

    elif suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"}:
        with Image.open(path) as image:
            ocr = _ocr_image(image.copy())
        low = _low_confidence_page(ocr.text, ocr.confidence, source="rapidocr", minimum_chars=minimum_chars, minimum_confidence=minimum_confidence)
        pages.append(PageExtraction(1, "rapidocr", len(ocr.text), ocr.elapsed_seconds, ocr.confidence, low))
        if low:
            flags.append("LOW_CONFIDENCE_PAGE:1")
        logger.info("Image OCR %s page 1 confidence=%s chars=%s elapsed=%.4fs", path.name, ocr.confidence, len(ocr.text), ocr.elapsed_seconds)
        parts.append(ocr.text)
        source = "rapidocr"

    elif suffix == ".docx":
        word = Document(path)
        paragraphs = [p.text.strip() for p in word.paragraphs if p.text.strip()]
        for table in word.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    paragraphs.append(" | ".join(cells))
        text = "\n".join(paragraphs)
        pages.append(PageExtraction(1, "docx_text", len(text), round(time.perf_counter() - started, 4), None, len(text) < minimum_chars))
        if len(text) < minimum_chars:
            flags.append("LOW_TEXT_VOLUME:1")
        parts.append(text)
        source = "docx_text"

    else:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        pages.append(PageExtraction(1, "plain_text", len(text), round(time.perf_counter() - started, 4), None, len(text) < minimum_chars))
        if len(text) < minimum_chars:
            flags.append("LOW_TEXT_VOLUME:1")
        parts.append(text)
        source = "plain_text"

    extracted = "\n\n".join(part for part in parts if part)
    if not extracted.strip():
        flags.append("DOCUMENT_TEXT_EMPTY")
    return DocumentExtraction(
        text=extracted,
        source=source,
        elapsed_seconds=round(time.perf_counter() - started, 4),
        pages=pages,
        quality_flags=sorted(set(flags)),
    )


def extract_text_from_pdf(path: Path, min_chars_per_page: int | None = None) -> str:
    return extract_document(path, min_chars_per_page).text


def extract_text_from_image(path: Path) -> str:
    return extract_document(path).text


def extract_text_from_docx(path: Path) -> str:
    return extract_document(path).text


def extract_text_auto(path: Path) -> str:
    """Compatibility wrapper for callers that only need extracted text."""
    return extract_document(path).text


def quality_flags_for_documents(documents: dict[str, DocumentExtraction]) -> list[str]:
    """Collect labeled quality flags across parsed documents."""
    flags: list[str] = []
    for label, result in documents.items():
        flags.extend(f"{label}:{flag}" for flag in result.quality_flags)
    return sorted(set(flags))
