from collections import Counter

from app.services import gemini_client
from scripts.generate_eval_dataset import scenarios
from benchmarks.run_benchmark import (
    _classify_model_mode,
    average_ocr_confidence,
    score_document_text_facts,
    score_extracted_fields,
    summarize,
)


def test_eval_generator_has_requested_30_case_distribution() -> None:
    generated = scenarios()
    assert len(generated) == 30
    assert Counter(case.group for case in generated) == {
        "clean_valid": 10,
        "subtle_conflict": 10,
        "incomplete": 5,
        "noisy_scan": 5,
    }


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


def test_ocr_confidence_average_excludes_digital_pages() -> None:
    from types import SimpleNamespace

    docs = {
        "claim": SimpleNamespace(pages=[SimpleNamespace(ocr_confidence=0.9)]),
        "invoice": SimpleNamespace(
            pages=[SimpleNamespace(ocr_confidence=None), SimpleNamespace(ocr_confidence=0.7)]
        ),
    }
    assert average_ocr_confidence(docs) == 0.8


def test_summary_reports_parse_metadata_and_low_confidence_review_rate() -> None:
    rows = [
        {
            "decision_match": True,
            "policy_match_proxy_match": True,
            "field_count": 2,
            "fields_correct": 2,
            "facts_present": 2,
            "document_text_fact_count": 2,
            "document_text_facts_matched": 2,
            "total_seconds": 3.0,
            "parse_seconds": 0.5,
            "per_document_parse_seconds": {"claim": 0.1, "invoice": 0.2, "policy": 0.2},
            "average_ocr_confidence": 0.9,
            "quality_gate_triggered": False,
            "extraction_seconds": 0.5,
            "rag_seconds": 0.5,
            "audit_seconds": 1.5,
            "risk_score": 10,
            "fraud_probability": 8,
            "generation_calls": 4,
            "generation_fallbacks": 0,
            "embedding_fallbacks": 0,
            "model_mode": "llm",
        },
        {
            "decision_match": True,
            "policy_match_proxy_match": False,
            "field_count": 2,
            "fields_correct": 1,
            "facts_present": 1,
            "document_text_fact_count": 2,
            "document_text_facts_matched": 1,
            "total_seconds": 5.0,
            "parse_seconds": 1.5,
            "per_document_parse_seconds": {"claim": 0.3, "invoice": 0.6, "policy": 0.6},
            "average_ocr_confidence": 0.5,
            "quality_gate_triggered": True,
            "extraction_seconds": 0.5,
            "rag_seconds": 0.5,
            "audit_seconds": 2.5,
            "risk_score": 40,
            "fraud_probability": 30,
            "generation_calls": 4,
            "generation_fallbacks": 1,
            "embedding_fallbacks": 0,
            "model_mode": "mixed",
        },
    ]
    summary = summarize(rows)
    assert summary["average_ocr_confidence"] == 0.7
    assert summary["low_confidence_review_rate"] == 0.5
    assert summary["quality_gate_triggered_cases"] == 1
    assert summary["average_per_document_parse_seconds"] == {
        "claim": 0.2,
        "invoice": 0.4,
        "policy": 0.4,
    }
    assert summary["model_mode_case_counts"]["llm"] == 1
    assert summary["model_mode_case_counts"]["mixed"] == 1
