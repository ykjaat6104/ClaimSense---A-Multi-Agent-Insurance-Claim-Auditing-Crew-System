from app.services.claim_pipeline import _apply_extraction_quality_gate, _source_contains_labeled_amount


def test_low_confidence_extraction_forces_review():
    mediator = {
        "decision": "APPROVE",
        "rationale": "The documents appear consistent.",
        "triggered_rules": ["EXISTING_RULE"],
        "uncertainty": 0.1,
    }
    triggered = _apply_extraction_quality_gate(mediator, ["claim:LOW_CONFIDENCE_PAGE:1"])
    assert triggered is True
    assert mediator["decision"] == "REVIEW"
    assert mediator["decision_before_quality_gate"] == "APPROVE"
    assert mediator["quality_gate"] == "manual_review_required"
    assert mediator["triggered_rules"] == [
        "EXISTING_RULE",
        "EXTRACTION_QUALITY_REVIEW",
        "LOW_OCR_CONFIDENCE",
    ]
    assert mediator["uncertainty"] >= 0.65


def test_unreadable_extraction_forces_review_with_explicit_rule():
    mediator = {"decision": "APPROVE"}
    triggered = _apply_extraction_quality_gate(
        mediator, ["invoice:DOCUMENT_TEXT_EMPTY", "invoice:EMBEDDED_TEXT_SPARSE"]
    )
    assert triggered is True
    assert mediator["decision"] == "REVIEW"
    assert "DOCUMENT_TEXT_UNREADABLE" in mediator["triggered_rules"]
    assert "EXTRACTION_QUALITY_REVIEW" in mediator["triggered_rules"]


def test_unconfirmed_source_amount_forces_review_with_explicit_rule():
    mediator = {"decision": "APPROVE"}
    triggered = _apply_extraction_quality_gate(
        mediator,
        ["claim:CLAIM_AMOUNT_NOT_CONFIRMED_IN_SOURCE", "invoice:REQUIRED_FIELD_NOT_EXTRACTED:total_amount"],
    )
    assert triggered is True
    assert mediator["decision"] == "REVIEW"
    assert "REQUIRED_FACT_NOT_IN_SOURCE" in mediator["triggered_rules"]


def test_no_quality_flags_preserves_decision():
    mediator = {"decision": "REJECT"}
    triggered = _apply_extraction_quality_gate(mediator, [])
    assert triggered is False
    assert mediator["decision"] == "REJECT"


def test_total_is_only_accepted_when_source_labels_the_amount():
    assert _source_contains_labeled_amount("Stated total\n$1,250.00", ("stated total",))
    assert not _source_contains_labeled_amount(
        "Line amount\n$1,250.00\nStated total\n", ("stated total",)
    )


def test_total_labeled_after_amount_on_noisy_scan():
    """RapidOCR can read a right-aligned total before its left-aligned label."""
    assert _source_contains_labeled_amount(
        "Finishing and disposal\n1\n$1,700.00\n$1,700.00\n$10,200.00\nStated total",
        ("stated total",),
    )
    assert not _source_contains_labeled_amount(
        "Line amount\n$1,250.00\nStated total\nNo total shown", ("stated total",)
    )
    # Two consecutive amounts are the last line item's unit/line pair, not a stated total.
    assert not _source_contains_labeled_amount(
        "Finishing and disposal\n1\n$3,867.00\n$3,867.00\nStated total", ("stated total",)
    )
