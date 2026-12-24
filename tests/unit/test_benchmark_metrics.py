from pathlib import Path

from app.services import gemini_client
from benchmarks.run_benchmark import (
    CASES,
    _classify_model_mode,
    score_document_text_facts,
    score_extracted_fields,
    validate_case_files,
)


def test_benchmark_discovers_all_25_valid_cases() -> None:
    case_files = sorted(CASES.glob("**/ground_truth.json"))
    validate_case_files(case_files)
    assert len(case_files) == 25


def test_extraction_field_accuracy_and_fact_coverage() -> None:
    expected = {"claim.claim_id": "SYN-001", "claim.claimed_amount": 1250}
    scores = score_extracted_fields(
        expected,
        {"claim_id": "SYN-001", "claimed_amount": 1250},
        {},
        {},
    )
    assert scores["field_accuracy"] == 1.0
    assert scores["fact_coverage"] == 1.0


def test_document_fact_recovery_is_measured_before_llm_extraction() -> None:
    scores = score_document_text_facts(
        {"claim.claim_id": "SYN-001", "invoice.total_amount": 1250},
        {"claim": "Claim ID: SYN-001", "invoice": "Total Amount: $1,250"},
    )
    assert scores["document_text_fact_recovery"] == 1.0


def test_gemini_call_mode_counts_mixed_success_and_fallback() -> None:
    token = gemini_client.start_request_metrics()
    gemini_client._record_request_metric("generation_successes")
    gemini_client._record_request_metric("generation_fallbacks")
    metrics = gemini_client.stop_request_metrics(token)
    assert _classify_model_mode(metrics) == "mixed"
