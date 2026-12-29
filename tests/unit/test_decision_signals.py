from app.services.claim_pipeline import _apply_deterministic_decision_guardrails
from app.services.decision_signals import compute_deterministic_signals, detect_invoice_arithmetic_mismatch


def test_detects_invoice_arithmetic_mismatch_vertical_layout():
    text = """Repair and Service Invoice
Itemized Charges
Description
Quantity
Unit amount
Line amount
Replacement components
1
$12,850.00
$12,850.00
Labor and calibration
1
$12,850.00
$12,850.00
Stated total
$23,700.00
"""
    result = detect_invoice_arithmetic_mismatch(text)
    assert result["mismatch"] is True
    assert result["line_items_sum"] == 25700.0
    assert result["stated_total"] == 23700.0


def test_detects_no_mismatch_when_totals_match():
    text = """Repair and Service Invoice
Itemized Charges
Description
Quantity
Unit amount
Line amount
Materials
1
$100.00
$100.00
Labor
1
$50.00
$50.00
Stated total
$150.00
"""
    result = detect_invoice_arithmetic_mismatch(text)
    assert result["mismatch"] is False
    assert result["line_items_sum"] == 150.0


def test_clean_consistent_claim_signals():
    signals = compute_deterministic_signals(
        structured_claim={"claim_id": "C1", "policy_number": "P1", "incident_date": "2026-05-13", "claimed_amount": 25600},
        structured_invoice={"total_amount": 25600},
        structured_policy={"policy_number": "P1", "effective_date": "2025-07-18", "expiry_date": "2026-07-21", "deductible_amount": 1000, "max_payout": 145000},
        raw_invoice_text="Stated total\n$25,600.00\n",
    )
    assert signals["hard_violations"] == []
    assert signals["core_checks_passed"] is True
    assert signals["missing_critical_fields"] == []


def test_out_of_term_is_hard_violation():
    signals = compute_deterministic_signals(
        structured_claim={"claim_id": "C1", "policy_number": "P1", "incident_date": "2026-05-07", "claimed_amount": 1000},
        structured_invoice={"total_amount": 1000},
        structured_policy={"policy_number": "P1", "effective_date": "2026-10-18", "expiry_date": "2027-07-28", "deductible_amount": 100, "max_payout": 10000},
    )
    assert "INCIDENT_OUTSIDE_POLICY_TERM" in signals["hard_violations"]
    assert signals["core_checks_passed"] is False


def test_guardrail_promotes_clean_review_to_approve():
    signals = compute_deterministic_signals(
        structured_claim={"claim_id": "C1", "policy_number": "P1", "incident_date": "2026-05-13", "claimed_amount": 25600},
        structured_invoice={"total_amount": 25600},
        structured_policy={"policy_number": "P1", "effective_date": "2025-07-18", "expiry_date": "2026-07-21", "deductible_amount": 1000, "max_payout": 145000},
    )
    mediator = {"decision": "REVIEW", "coverage_violation": 0.2, "invoice_anomaly": 0.1, "timing_suspicion": 0.1, "missing_docs": 0.1, "uncertainty": 0.6, "triggered_rules": [], "rationale": "LLM uncertain."}
    changed = _apply_deterministic_decision_guardrails(mediator, signals)
    assert changed is True
    assert mediator["decision"] == "APPROVE"
    assert "no hard violations" in mediator["rationale"]


def test_guardrail_promotes_clean_case_even_with_noisy_llm_review():
    """LLM often defaults to REVIEW on clean cases; deterministic consistency should win when no exclusions/missing fields."""
    signals = compute_deterministic_signals(
        structured_claim={"claim_id": "C1", "policy_number": "P1", "incident_date": "2026-05-13", "claimed_amount": 25600},
        structured_invoice={"total_amount": 25600},
        structured_policy={"policy_number": "P1", "effective_date": "2025-07-18", "expiry_date": "2026-07-21", "deductible_amount": 1000, "max_payout": 145000},
    )
    mediator = {"decision": "REVIEW", "coverage_violation": 0.8, "invoice_anomaly": 0.1, "timing_suspicion": 0.1, "missing_docs": 0.1, "uncertainty": 0.6, "triggered_rules": [], "rationale": "Model uncertain."}
    changed = _apply_deterministic_decision_guardrails(mediator, signals)
    assert changed is True
    assert mediator["decision"] == "APPROVE"


def test_guardrail_promotes_clean_case_with_soft_exclusion_hint_rules():
    """Soft EXCLUSION_HINT_* notes must not block promotion on complete, consistent claims."""
    signals = compute_deterministic_signals(
        structured_claim={"claim_id": "C1", "policy_number": "P1", "incident_date": "2026-05-13", "claimed_amount": 25600},
        structured_invoice={"total_amount": 25600},
        structured_policy={"policy_number": "P1", "effective_date": "2025-07-18", "expiry_date": "2026-07-21", "deductible_amount": 1000, "max_payout": 145000},
    )
    mediator = {
        "decision": "REVIEW",
        "coverage_violation": 0.5,
        "invoice_anomaly": 0.1,
        "timing_suspicion": 0.1,
        "missing_docs": 0.1,
        "uncertainty": 0.6,
        "triggered_rules": [
            "EXCLUSION_HINT_REVIEW",
            "EXCLUSION_HINT_CAUSATION",
            "MAINTENANCE_EXCLUSION_CHECK",
            "MANDATORY_DEDUCTIBLE",
        ],
        "rationale": "Model uncertain.",
    }
    changed = _apply_deterministic_decision_guardrails(mediator, signals)
    assert changed is True
    assert mediator["decision"] == "APPROVE"
    assert "EXCLUSION_HINT_REVIEW" in mediator["triggered_rules"]


def test_guardrail_keeps_review_for_explicit_exclusion_rule_or_hint():
    signals = compute_deterministic_signals(
        structured_claim={"claim_id": "C1", "policy_number": "P1", "incident_date": "2026-05-13", "claimed_amount": 25600},
        structured_invoice={"total_amount": 25600},
        structured_policy={"policy_number": "P1", "effective_date": "2025-07-18", "expiry_date": "2026-07-21", "deductible_amount": 1000, "max_payout": 145000},
    )
    for rules, hints in (
        (["EXCLUSION_5.3_SURFACE_WATER"], []),
        ([], ["Surface water seepage is excluded."]),
    ):
        mediator = {
            "decision": "REVIEW",
            "coverage_violation": 0.8,
            "invoice_anomaly": 0.1,
            "timing_suspicion": 0.1,
            "missing_docs": 0.1,
            "uncertainty": 0.6,
            "triggered_rules": rules,
            "rationale": "Possible exclusion.",
        }
        signals_copy = {**signals, "relevant_exclusion_hints": hints}
        changed = _apply_deterministic_decision_guardrails(mediator, signals_copy)
        assert changed is False
        assert mediator["decision"] == "REVIEW"


def test_guardrail_rejects_hard_violation_even_if_llm_approved():
    signals = compute_deterministic_signals(
        structured_claim={"claim_id": "C1", "policy_number": "P1", "incident_date": "2026-05-07", "claimed_amount": 1000},
        structured_invoice={"total_amount": 1000},
        structured_policy={"policy_number": "P1", "effective_date": "2026-10-18", "expiry_date": "2027-07-28", "deductible_amount": 100, "max_payout": 10000},
    )
    mediator = {"decision": "APPROVE", "coverage_violation": 0.1, "invoice_anomaly": 0.1, "timing_suspicion": 0.1, "missing_docs": 0.1, "uncertainty": 0.1, "triggered_rules": [], "rationale": "Looks fine."}
    changed = _apply_deterministic_decision_guardrails(mediator, signals)
    assert changed is True
    assert mediator["decision"] == "REJECT"
    assert "INCIDENT_OUTSIDE_POLICY_TERM" in mediator["triggered_rules"]


def test_invoice_arithmetic_mismatch_rejects_without_coverage_violation():
    signals = compute_deterministic_signals(
        structured_claim={"claim_id": "C1", "policy_number": "P1", "incident_date": "2026-05-13", "claimed_amount": 23700},
        structured_invoice={"total_amount": 23700},
        structured_policy={"policy_number": "P1", "effective_date": "2025-07-18", "expiry_date": "2026-07-21", "deductible_amount": 1000, "max_payout": 145000},
        raw_invoice_text=(
            "Description\nQuantity\nUnit amount\nLine amount\n"
            "Replacement components\n1\n$12,850.00\n$12,850.00\n"
            "Labor and calibration\n1\n$12,850.00\n$12,850.00\n"
            "Stated total\n$23,700.00\n"
        ),
    )
    assert signals["hard_violations"] == ["INVOICE_ARITHMETIC_MISMATCH"]
    mediator = {
        "decision": "APPROVE",
        "coverage_violation": 0.7,
        "invoice_anomaly": 0.2,
        "timing_suspicion": 0.1,
        "missing_docs": 0.1,
        "uncertainty": 0.1,
        "triggered_rules": ["HARD_VIOLATION_PRESENT"],
        "rationale": "Looks fine.",
    }
    changed = _apply_deterministic_decision_guardrails(mediator, signals)
    assert changed is True
    assert mediator["decision"] == "REJECT"
    assert mediator["coverage_violation"] <= 0.35
    assert mediator["invoice_anomaly"] >= 0.9
