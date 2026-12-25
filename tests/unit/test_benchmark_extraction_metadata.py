import json
from pathlib import Path
from types import SimpleNamespace

from benchmarks import run_benchmark
from app.services.document_parser import DocumentExtraction, PageExtraction


def test_process_case_preserves_parse_metadata_and_routes_low_confidence_to_review(
    tmp_path: Path, monkeypatch
) -> None:
    case_dir = tmp_path / "case_999"
    case_dir.mkdir()
    for name in ("claim.pdf", "invoice.pdf", "policy.pdf"):
        (case_dir / name).write_bytes(b"%PDF-1.4\n")

    ground_truth = {
        "case_id": "EV-999",
        "category": "noisy_scan",
        "documents": {
            "claim": "claim.pdf",
            "invoice": "invoice.pdf",
            "policy": "policy.pdf",
        },
        "expected": {
            "decision": "REVIEW",
            "coverage_match": True,
            "extracted_fields": {"claim.claim_id": "SYN-999"},
        },
    }
    case_path = case_dir / "ground_truth.json"
    case_path.write_text(json.dumps(ground_truth), encoding="utf-8")

    extractions = {
        "claim": DocumentExtraction(
            text="Claim ID: SYN-999\nClaimed Amount: $1,250.00",
            source="rapidocr",
            elapsed_seconds=0.35,
            pages=[PageExtraction(1, "rapidocr", 41, 0.35, 0.61, True)],
            quality_flags=["LOW_CONFIDENCE_PAGE:1"],
        ),
        "invoice": DocumentExtraction(
            text="Stated total: $1,250.00",
            source="embedded_text",
            elapsed_seconds=0.02,
            pages=[PageExtraction(1, "embedded_text", 22, 0.02, None, False)],
            quality_flags=[],
        ),
        "policy": DocumentExtraction(
            text="Policy effective date: 2025-01-01",
            source="embedded_text",
            elapsed_seconds=0.03,
            pages=[PageExtraction(1, "embedded_text", 32, 0.03, None, False)],
            quality_flags=[],
        ),
    }
    monkeypatch.setattr(
        run_benchmark, "extract_document", lambda path: extractions[path.stem]
    )
    monkeypatch.setattr(
        run_benchmark.extraction,
        "extract_claim_json",
        lambda text: {"claim_id": "SYN-999", "claimed_amount": 1250},
    )
    monkeypatch.setattr(
        run_benchmark.extraction, "extract_invoice_json", lambda text: {"total_amount": 1250}
    )
    monkeypatch.setattr(
        run_benchmark.extraction, "extract_policy_json", lambda text: {"effective_date": "2025-01-01"}
    )
    monkeypatch.setattr(
        run_benchmark,
        "retrieve_policy_context",
        lambda **kwargs: SimpleNamespace(chunks=["policy excerpt"], method_used="hybrid"),
    )
    monkeypatch.setattr(
        run_benchmark,
        "run_agent_graph",
        lambda **kwargs: {
            "mediator_output": {
                "decision": "APPROVE",
                "coverage_violation": 0.1,
                "rationale": "Documents appear consistent.",
            }
        },
    )
    monkeypatch.setattr(run_benchmark.gemini_client, "start_request_metrics", lambda: object())
    monkeypatch.setattr(
        run_benchmark.gemini_client,
        "stop_request_metrics",
        lambda token: {"generation_successes": 4, "generation_fallbacks": 0},
    )

    row = run_benchmark.process_case(case_path)
    assert row["decision"] == "REVIEW"
    assert row["decision_match"] is True
    assert row["quality_gate_triggered"] is True
    assert row["extraction_quality_flags"] == ["claim:LOW_CONFIDENCE_PAGE:1"]
    assert "EXTRACTION_QUALITY_REVIEW" in row["triggered_rules_output"]
    assert "LOW_OCR_CONFIDENCE" in row["triggered_rules_output"]
    assert row["average_ocr_confidence"] == 0.61
    assert row["low_confidence_page_count"] == 1
    assert row["per_document_parse_seconds"] == {
        "claim": 0.35,
        "invoice": 0.02,
        "policy": 0.03,
    }
    assert row["extraction_metadata"]["claim"]["pages"][0]["low_confidence"] is True
    assert row["extraction_metadata"]["invoice"]["average_ocr_confidence"] is None
