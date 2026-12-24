"""Generate deterministic, synthetic document fixtures for benchmark evaluation.

Existing sets 1-10 remain plain text. Sets 11-15 are scanned PDFs, 16-20 are
images, and 21-25 are DOCX files. All documents and labels are fictional.
"""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any

import fitz
from docx import Document
from PIL import Image
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent
CASES = ROOT / "cases"

EXISTING_FIELDS: dict[int, dict[str, Any]] = {
    1: {"claim.claim_id": "SET1-CLEAR", "claim.policy_number": "SYN-POL-100", "claim.incident_date": "2026-01-10", "claim.claimed_amount": 4800, "invoice.vendor_name": "Example Restoration LLC", "invoice.total_amount": 4800, "policy.policy_number": "SYN-POL-100", "policy.deductible_amount": 500, "policy.max_payout": 50000},
    2: {"claim.claim_id": "SET2-CLEAR", "claim.policy_number": "AUTO-SYN-200", "claim.incident_date": "2026-02-14", "claim.claimed_amount": 3200, "invoice.vendor_name": "City Auto Body", "invoice.total_amount": 3200, "policy.policy_number": "AUTO-SYN-200", "policy.deductible_amount": 500, "policy.max_payout": 30000},
    3: {"claim.claim_id": "SET3-REVIEW", "claim.policy_number": "HOME-SYN-300", "claim.incident_date": "2026-03-05", "claim.claimed_amount": 8500, "invoice.vendor_name": "HailSafe Roofing", "invoice.total_amount": 8500, "policy.policy_number": "HOME-SYN-300", "policy.deductible_amount": 1000, "policy.max_payout": 40000},
    4: {"claim.claim_id": "SET4-MISMATCH", "claim.policy_number": "HOME-SYN-400", "claim.incident_date": "2026-04-02", "claim.claimed_amount": 12000, "invoice.vendor_name": "QuickRestore", "invoice.total_amount": 18750, "policy.policy_number": "HOME-SYN-400", "policy.deductible_amount": 1500, "policy.max_payout": 60000},
    5: {"claim.claim_id": "SET5-TIMING", "claim.policy_number": "HOME-SYN-500", "claim.incident_date": "2026-01-02", "claim.claimed_amount": 7500, "invoice.vendor_name": "Rapid Plumbing", "invoice.total_amount": 7500, "policy.policy_number": "HOME-SYN-500", "policy.deductible_amount": 1000},
    6: {"claim.claim_id": "SET6-DUPLICATE", "claim.policy_number": "AUTO-SYN-600", "claim.incident_date": "2026-05-10", "claim.claimed_amount": 5500, "invoice.vendor_name": "Duplicate Auto Works", "invoice.total_amount": 11000, "policy.policy_number": "AUTO-SYN-600", "policy.deductible_amount": 750, "policy.max_payout": 35000},
    7: {"claim.claim_id": "SET7-EXCLUDED", "claim.policy_number": "HOME-SYN-700", "claim.incident_date": "2026-06-01", "claim.claimed_amount": 20000, "invoice.vendor_name": "FloodClean Services", "invoice.total_amount": 20000, "policy.policy_number": "HOME-SYN-700", "policy.deductible_amount": 2500, "policy.max_payout": 75000},
    8: {"claim.claim_id": "SET8-FRAUD", "claim.policy_number": "AUTO-SYN-800", "claim.incident_date": "2026-07-01", "claim.claimed_amount": 2000, "invoice.vendor_name": "Unknown Mobile Repair", "invoice.total_amount": 22000, "policy.policy_number": "AUTO-SYN-800", "policy.deductible_amount": 1000, "policy.max_payout": 25000},
    9: {"claim.claim_id": "SET9-UNKNOWN-COVERAGE", "claim.policy_number": "UNKNOWN", "claim.incident_date": "2026-08-12", "claim.claimed_amount": 9500, "invoice.vendor_name": "StormRoof Co.", "invoice.total_amount": 9500, "policy.policy_number": "UNKNOWN"},
    10: {"claim.claim_id": "SET10-CLEAR", "claim.policy_number": "AUTO-SYN-1000", "claim.incident_date": "2026-09-20", "claim.claimed_amount": 650, "invoice.vendor_name": "ClearView Glass", "invoice.total_amount": 650, "policy.policy_number": "AUTO-SYN-1000", "policy.deductible_amount": 0, "policy.max_payout": 1500},
}


def _case(
    n: int, category: str, claim_type: str, coverage: str, amount: int, invoice_amount: int,
    deductible: int, limit: int, decision: str, coverage_match: bool, *, fmt: str,
    incident_date: str | None = None, invoice_date: str | None = None, vendor: str | None = None,
    claim_description: str | None = None, policy_coverage: str | None = None,
) -> dict[str, Any]:
    claim_id = f"SYN-{n:03d}"
    policy_number = f"SYN-POL-{n:03d}"
    incident_date = incident_date or f"2026-{((n - 1) % 12) + 1:02d}-{((n * 3 - 1) % 27) + 1:02d}"
    invoice_date = invoice_date or f"2026-{((n - 1) % 12) + 1:02d}-{((n * 3 + 1) % 27) + 1:02d}"
    vendor = vendor or f"Synthetic Repair {n:02d}"
    claim_description = claim_description or f"Synthetic {claim_type} loss; the stated loss amount is ${amount:,}."
    policy_coverage = policy_coverage or f"Coverage applies to sudden accidental {coverage.lower()} losses."
    claim = "\n".join([
        "SYNTHETIC INSURANCE CLAIM", f"Claim ID: {claim_id}", f"Policy Number: {policy_number}",
        f"Incident Date: {incident_date}", f"Incident Type: {claim_type}", f"Claimed Amount: ${amount:,}",
        f"Coverage Requested: {coverage}", f"Description: {claim_description}",
        "Supporting documents: itemized estimate and incident photographs.",
    ])
    invoice = "\n".join([
        "SYNTHETIC REPAIR INVOICE", f"Vendor: {vendor}", f"Invoice Date: {invoice_date}",
        f"Total Amount: ${invoice_amount:,}", "Currency: USD", "Line Items: labor and materials.",
    ])
    policy = "\n".join([
        "SYNTHETIC INSURANCE POLICY", f"Policy Number: {policy_number}",
        f"Coverage: {policy_coverage}", f"Deductible: ${deductible:,}",
        f"Coverage Limit: ${limit:,}", "Exclusion: intentional or unsupported losses.",
    ])
    fields = {
        "claim.claim_id": claim_id,
        "claim.policy_number": policy_number,
        "claim.incident_date": incident_date,
        "claim.claimed_amount": amount,
        "invoice.vendor_name": vendor,
        "invoice.invoice_date": invoice_date,
        "invoice.total_amount": invoice_amount,
        "policy.policy_number": policy_number,
        "policy.deductible_amount": deductible,
        "policy.max_payout": limit,
    }
    return {
        "case_id": f"set{n}-{category.replace('_', '-')}",
        "category": category,
        "format": fmt,
        "claim": claim,
        "invoice": invoice,
        "policy": policy,
        "expected": {
            "decision": decision,
            "coverage_match": coverage_match,
            "extracted_fields": fields,
        },
    }


NEW_CASES = [
    _case(11, "clear_water", "burst pipe water damage", "dwelling water damage", 4200, 4200, 500, 50000, "APPROVE", True, fmt="scanned_pdf"),
    _case(12, "invoice_mismatch", "minor vehicle collision", "collision repair", 2800, 12600, 750, 30000, "REVIEW", True, fmt="scanned_pdf"),
    _case(13, "missing_evidence", "hail damage", "roof repair", 7600, 7600, 1000, 40000, "REVIEW", True, fmt="scanned_pdf"),
    _case(14, "clear_fire", "accidental kitchen fire", "fire damage", 9400, 9400, 1000, 60000, "APPROVE", True, fmt="scanned_pdf"),
    _case(15, "timing_review", "pipe leak before effective date", "water damage", 6800, 6800, 1000, 45000, "REVIEW", False, fmt="scanned_pdf", incident_date="2026-05-01", claim_description="Loss date is one day before the stated coverage effective date."),
    _case(16, "clear_glass", "windshield glass damage", "glass replacement", 550, 550, 0, 1500, "APPROVE", True, fmt="image"),
    _case(17, "duplicate_invoice", "rear-end collision", "collision repair", 3900, 7800, 500, 35000, "REVIEW", True, fmt="image", vendor="Repeat Repair Shop", claim_description="Collision repair; the submitted bill repeats invoice number DUP-017 from another claim."),
    _case(18, "excluded_flood", "basement surface flooding", "flood damage", 17200, 17200, 2500, 75000, "REJECT", False, fmt="image", policy_coverage="Sudden internal plumbing losses only; external surface flood is excluded."),
    _case(19, "clear_theft", "theft of listed equipment", "theft coverage", 3100, 3100, 500, 20000, "APPROVE", True, fmt="image"),
    _case(20, "inflated_invoice", "small door scrape", "vehicle body repair", 1300, 14300, 1000, 25000, "REJECT", True, fmt="image", vendor="Cash Only Repairs", claim_description="Minor cosmetic scrape; submitted cash-only invoice includes full vehicle replacement."),
    _case(21, "clear_wind", "windstorm roof damage", "roof and siding", 8100, 8100, 1000, 50000, "APPROVE", True, fmt="docx"),
    _case(22, "wear_tear_exclusion", "long-term roof seepage", "water damage", 5600, 5600, 1000, 40000, "REJECT", False, fmt="docx", policy_coverage="Sudden accidental water loss; gradual seepage and wear and tear are excluded."),
    _case(23, "conflicting_amount", "garage door impact", "property repair", 4700, 9100, 750, 30000, "REVIEW", True, fmt="docx"),
    _case(24, "clear_auto", "parking-lot collision", "collision repair", 6200, 6200, 500, 40000, "APPROVE", True, fmt="docx"),
    _case(25, "suspicious_invoice", "small hail dent", "vehicle hail repair", 1800, 15800, 1000, 30000, "REVIEW", True, fmt="docx", vendor="Unregistered Cash Repair", claim_description="Small hail dent; invoice contains duplicate-looking charges and requests cash-only payment."),
]


def _render_page(text: str) -> Image.Image:
    """Render legible Helvetica text through PDF primitives, then rasterize it."""
    pdf_buffer = BytesIO()
    page_width, page_height = letter
    c = canvas.Canvas(pdf_buffer, pagesize=letter)
    c.setFont("Helvetica", 12)
    y = page_height - 58
    max_width = page_width - 100
    for raw_line in text.splitlines():
        words = raw_line.split()
        line = ""
        for word in words:
            candidate = f"{line} {word}".strip()
            if stringWidth(candidate, "Helvetica", 12) > max_width and line:
                c.drawString(50, y, line)
                y -= 19
                line = word
            else:
                line = candidate
        if line:
            c.drawString(50, y, line)
            y -= 25
        if y < 55:
            break
    c.save()
    pdf = fitz.open(stream=pdf_buffer.getvalue(), filetype="pdf")
    pix = pdf[0].get_pixmap(dpi=170, alpha=False)
    image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    pdf.close()
    return image


def _write_scanned_pdf(path: Path, text: str) -> None:
    image = _render_page(text)
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=86, optimize=True)
    pdf = fitz.open()
    page = pdf.new_page(width=612, height=792)
    page.insert_image(page.rect, stream=buf.getvalue())
    pdf.save(path)
    pdf.close()


def _write_docx(path: Path, text: str) -> None:
    doc = Document()
    for line in text.splitlines():
        if line.strip():
            doc.add_paragraph(line.strip())
    doc.save(path)


def _write_document(directory: Path, stem: str, text: str, fmt: str) -> str:
    if fmt == "scanned_pdf":
        filename = f"{stem}.pdf"
        _write_scanned_pdf(directory / filename, text)
    elif fmt == "image":
        filename = f"{stem}.png"
        _render_page(text).save(directory / filename, format="PNG")
    elif fmt == "docx":
        filename = f"{stem}.docx"
        _write_docx(directory / filename, text)
    else:
        raise ValueError(f"Unsupported synthetic document format: {fmt}")
    return filename


def main() -> None:
    # Attach expected field labels to the existing ten text-based cases.
    for number, fields in EXISTING_FIELDS.items():
        path = CASES / f"set{number}" / "ground_truth.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        meta["expected"]["extracted_fields"] = fields
        meta["format"] = "text"
        path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    # Generate sets 11-25 as scanned PDFs, images, and DOCX files.
    for case in NEW_CASES:
        number = int(case["case_id"].split("-")[0][3:])
        directory = CASES / f"set{number}"
        directory.mkdir(parents=True, exist_ok=True)
        document_names = {
            role: _write_document(directory, role, case[role], case["format"])
            for role in ("claim", "invoice", "policy")
        }
        metadata = {
            "case_id": case["case_id"],
            "category": case["category"],
            "format": case["format"],
            "documents": document_names,
            "expected": case["expected"],
        }
        (directory / "ground_truth.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print("Updated labels for sets 1-10 and generated synthetic sets 11-25.")


if __name__ == "__main__":
    main()
