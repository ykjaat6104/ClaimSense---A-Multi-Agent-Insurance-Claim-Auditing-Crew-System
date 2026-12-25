from io import BytesIO
from pathlib import Path

import fitz
from docx import Document
from PIL import Image
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.services import document_parser
from app.services.document_parser import (
    OCRResult,
    extract_document,
    extract_text_auto,
    quality_flags_for_documents,
)


def _digital_pdf(path: Path, text: str) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 14)
    c.drawString(60, 720, text)
    c.save()


def _scanned_pdf(digital_pdf: Path, destination: Path) -> Image.Image:
    digital = fitz.open(digital_pdf)
    pix = digital[0].get_pixmap(dpi=170, alpha=False)
    image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    image_buffer = BytesIO()
    image.save(image_buffer, format="PNG")
    scan = fitz.open()
    page = scan.new_page(width=letter[0], height=letter[1])
    page.insert_image(page.rect, stream=image_buffer.getvalue())
    scan.save(destination)
    scan.close()
    digital.close()
    return image


def test_extract_plain_text_without_ocr(tmp_path: Path) -> None:
    source = tmp_path / "claim.txt"
    source.write_text("Claim reference: CLM-TEST-001 and sufficient ordinary text.")
    result = extract_document(source)
    assert "CLM-TEST-001" in result.text
    assert result.source == "plain_text"


def test_extract_native_pdf_text_without_ocr(tmp_path: Path) -> None:
    source = tmp_path / "digital.pdf"
    _digital_pdf(source, "Claim reference CLM-DIGITAL-001; policy record and loss date are listed.")
    result = extract_document(source)
    assert "CLM-DIGITAL-001" in result.text
    assert result.pages[0].source == "embedded_text"
    assert result.pages[0].ocr_confidence is None


def test_extract_scanned_pdf_with_rapidocr_and_page_metrics(tmp_path: Path) -> None:
    digital = tmp_path / "source.pdf"
    _digital_pdf(digital, "Claim reference CLM-SCAN-026; insured reports roof damage after windstorm.")
    scanned = tmp_path / "scanned.pdf"
    _scanned_pdf(digital, scanned)
    result = extract_document(scanned)
    assert "CLM-SCAN-026" in result.text
    assert result.pages[0].source == "rapidocr"
    assert result.pages[0].ocr_confidence is not None
    assert result.pages[0].elapsed_seconds > 0
    assert result.to_metadata()["pages"][0]["ocr_confidence"] == result.pages[0].ocr_confidence


def test_extract_image_with_rapidocr(tmp_path: Path) -> None:
    digital = tmp_path / "source.pdf"
    _digital_pdf(digital, "Claim reference CLM-IMAGE-016; windshield glass damage recorded.")
    image = _scanned_pdf(digital, tmp_path / "temporary.pdf")
    png = tmp_path / "claim.png"
    image.save(png)
    result = extract_text_auto(png)
    assert "CLM-IMAGE-016" in result


def test_extract_docx_without_ocr(tmp_path: Path) -> None:
    path = tmp_path / "claim.docx"
    document = Document()
    document.add_paragraph("Claim reference CLM-DOCX-021")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Claimed amount"
    table.rows[0].cells[1].text = "$8,100"
    document.save(path)
    text = extract_text_auto(path)
    assert "CLM-DOCX-021" in text
    assert "$8,100" in text


def test_low_confidence_ocr_marks_page_and_requires_review(
    tmp_path: Path, monkeypatch
) -> None:
    digital = tmp_path / "source.pdf"
    _digital_pdf(digital, "Claim reference CLM-LOW-CONF-026; storm damage reported.")
    scanned = tmp_path / "scanned.pdf"
    _scanned_pdf(digital, scanned)

    monkeypatch.setattr(
        document_parser,
        "_ocr_image",
        lambda image: OCRResult(text="CLM-LOW-CONF-026", confidence=0.42, elapsed_seconds=0.12),
    )
    result = extract_document(scanned)
    assert result.pages[0].source == "rapidocr"
    assert result.pages[0].low_confidence is True
    assert result.pages[0].ocr_confidence == 0.42
    assert result.pages[0].elapsed_seconds > 0
    assert result.average_ocr_confidence == 0.42
    assert "LOW_CONFIDENCE_PAGE:1" in result.quality_flags
    assert result.requires_review is True
    assert quality_flags_for_documents({"claim": result}) == ["claim:LOW_CONFIDENCE_PAGE:1"]


def test_empty_ocr_text_flags_unreadable_document(tmp_path: Path, monkeypatch) -> None:
    digital = tmp_path / "source.pdf"
    _digital_pdf(digital, "Claim reference CLM-BLANK-027")
    scanned = tmp_path / "scanned.pdf"
    _scanned_pdf(digital, scanned)

    monkeypatch.setattr(
        document_parser,
        "_ocr_image",
        lambda image: OCRResult(text="", confidence=0.31, elapsed_seconds=0.08),
    )
    result = extract_document(scanned)
    assert result.text == ""
    assert "LOW_CONFIDENCE_PAGE:1" in result.quality_flags
    assert "DOCUMENT_TEXT_EMPTY" in result.quality_flags
    assert result.requires_review is True
