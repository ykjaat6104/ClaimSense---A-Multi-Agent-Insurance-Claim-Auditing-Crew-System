from pathlib import Path

from app.services.document_parser import extract_text_auto


ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "benchmarks" / "cases"


def test_extract_plain_text_without_ocr() -> None:
    text = extract_text_auto(CASES / "set1" / "claim.txt")
    assert "SET1-CLEAR" in text


def test_extract_text_from_scanned_pdf_with_rapidocr() -> None:
    text = extract_text_auto(CASES / "set11" / "claim.pdf")
    assert "SYN-011" in text
    assert "Claimed Amount" in text


def test_extract_text_from_image_with_rapidocr() -> None:
    text = extract_text_auto(CASES / "set16" / "claim.png")
    assert "SYN-016" in text
    assert "windshield glass damage" in text.lower()


def test_extract_text_from_docx_without_ocr() -> None:
    text = extract_text_auto(CASES / "set21" / "claim.docx")
    assert "SYN-021" in text
    assert "windstorm roof damage" in text.lower()
