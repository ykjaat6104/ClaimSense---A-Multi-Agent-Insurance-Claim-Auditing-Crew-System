from __future__ import annotations

import logging
from pathlib import Path
from threading import Lock

import fitz  # PyMuPDF
from PIL import Image, ImageOps
from docx import Document

from app.config import get_settings

logger = logging.getLogger(__name__)

_rapid_ocr = None
_rapid_ocr_lock = Lock()
_OCR_PAGE_LIMIT = 30
_PDF_OCR_DPI = 200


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


def _ocr_image(img: Image.Image) -> str:
    """OCR one image with RapidOCR's CPU/ONNX engine."""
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
    if texts is None and isinstance(result, tuple):
        # Compatibility with older RapidOCR result tuples.
        rows = result[0] if result else None
        texts = [row[1] for row in rows or [] if len(row) > 1]
    return "\n".join(str(text).strip() for text in (texts or []) if str(text).strip())


def extract_text_from_pdf(path: Path, min_chars_per_page: int | None = None) -> str:
    """Prefer the embedded text layer; OCR pages where the text layer is sparse."""
    settings = get_settings()
    threshold = min_chars_per_page if min_chars_per_page is not None else settings.min_text_chars_per_page
    parts: list[str] = []
    doc = fitz.open(path)
    try:
        for page_number, page in enumerate(doc):
            if page_number >= _OCR_PAGE_LIMIT:
                logger.warning("PDF OCR page limit reached (%s pages): %s", _OCR_PAGE_LIMIT, path.name)
                break
            text = (page.get_text("text") or "").strip()
            if len(text) >= threshold:
                parts.append(text)
                continue
            pix = page.get_pixmap(dpi=_PDF_OCR_DPI, alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            ocr_text = _ocr_image(img)
            if ocr_text:
                parts.append(ocr_text)
            elif text:
                # Preserve any thin digital text if OCR returns no words.
                parts.append(text)
    finally:
        doc.close()
    return "\n\n".join(part for part in parts if part)


def extract_text_from_image(path: Path) -> str:
    with Image.open(path) as img:
        return _ocr_image(img.copy())


def extract_text_from_docx(path: Path) -> str:
    """Extract Word paragraphs and table cells without OCR."""
    document = Document(path)
    parts = [paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def extract_text_auto(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"}:
        return extract_text_from_image(path)
    if suffix == ".pdf":
        return extract_text_from_pdf(path)
    if suffix == ".docx":
        return extract_text_from_docx(path)
    # Plain text / csv fallback
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
