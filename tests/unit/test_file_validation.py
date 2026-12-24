from fastapi import HTTPException

from app.api.claims import _validate_file_signature


def test_pdf_signature_validation():
    _validate_file_signature("claim.pdf", b"%PDF-1.7 sample")
    try:
        _validate_file_signature("claim.pdf", b"plain text")
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Invalid PDF signature was accepted")


def test_png_signature_validation():
    _validate_file_signature("invoice.png", b"\x89PNG\r\n\x1a\nimage")
    try:
        _validate_file_signature("invoice.png", b"not an image")
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Invalid image signature was accepted")


def test_docx_signature_validation():
    _validate_file_signature("policy.docx", b"PK\x03\x04docx")
    try:
        _validate_file_signature("policy.docx", b"plain text")
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Invalid DOCX signature was accepted")
