"""Unit tests for the multi-agent LangGraph nodes and conditional routing."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.agents.nodes import (
    data_miner_node,
    fraud_auditor_node,
    judge_node,
    policy_analyst_node,
)
from app.agents.orchestrator import conditional_route_after_audit


@pytest.mark.unit
class TestPolicyAnalystNode:
    """Coverage analysis backed by hybrid RAG and JSON extraction."""

    def test_extracts_coverage_and_rag_metadata(self, sample_audit_state):
        with (
            patch(
                "app.services.hybrid_rag_service.retrieve_policy_context",
                return_value=SimpleNamespace(
                    chunks=["Section 4.1 covers collision damage"],
                    method_used="hybrid_graph",
                    clause_relationships={"edges": []},
                ),
            ),
            patch(
                "app.agents.nodes.gemini_client.generate_json",
                side_effect=[
                    {
                        "coverage_limit": 50000,
                        "deductible": 500,
                        "exclusions": ["wear and tear"],
                        "is_covered": True,
                    },
                    {"has_fraud_exclusion": True, "timeline_days": 24},
                ],
            ),
        ):
            result = policy_analyst_node(sample_audit_state)

        assert result["policy_coverage_limits"] == 50000
        assert result["applicable_deductibles"] == 500
        assert result["policy_exclusions"] == ["wear and tear"]
        assert result["rag_chunks"] == ["Section 4.1 covers collision damage"]
        assert result["rag_method_used"] == "hybrid_graph"
        assert result["clause_relationships"] == {"edges": []}

    def test_handles_retrieval_error_gracefully(self, sample_audit_state):
        with patch(
            "app.services.hybrid_rag_service.retrieve_policy_context",
            side_effect=RuntimeError("policy index unavailable"),
        ):
            result = policy_analyst_node(sample_audit_state)

        assert result["rag_method_used"] == "failed"
        assert result["rag_chunks"] == []
        assert result["policy_coverage_limits"] == 0


@pytest.mark.unit
class TestDataMinerNode:
    """Data miner compiles customer history and database alerts."""

    def test_compiles_customer_history_and_alerts(self, sample_audit_state):
        with (
            patch(
                "app.agents.nodes.get_user_claims_history",
                return_value={
                    "total_claims_12m": 3,
                    "claims_last_30_days": 2,
                    "claim_ids": ["CLM-1", "CLM-2"],
                },
            ),
            patch(
                "app.agents.nodes.get_payment_status",
                return_value={"current_status": "LAPSED", "policy_active_since": "2024-01-01"},
            ),
            patch(
                "app.agents.nodes.get_policy_recent_changes",
                return_value={"suspicious_timing": True, "time_since_last_change_days": 4},
            ),
            patch(
                "app.agents.nodes.check_duplicate_claims",
                return_value={"flagged_as_duplicate": True, "matching_score": 0.85},
            ),
        ):
            result = data_miner_node(sample_audit_state)

        assert result["claims_frequency"] == 3
        assert result["payment_status"] == "LAPSED"
        assert result["previous_claims"] == ["CLM-1", "CLM-2"]
        assert len(result["database_alerts"]) == 4
        assert any("Multiple claims" in alert for alert in result["database_alerts"])
        assert any("85.0%" in alert for alert in result["database_alerts"])

    def test_handles_tool_error_gracefully(self, sample_audit_state):
        with patch(
            "app.agents.nodes.get_user_claims_history",
            side_effect=RuntimeError("db unavailable"),
        ):
            result = data_miner_node(sample_audit_state)

        assert result["payment_status"] == "UNKNOWN"
        assert result["database_alerts"] == []


@pytest.mark.unit
class TestFraudAuditorNode:
    """Fraud auditor flags amount discrepancies and coverage-limit breaches."""

    def test_flags_discrepancy_and_limit_breach(self, sample_audit_state):
        state = dict(sample_audit_state)
        state["structured_invoice"] = {"total_amount": 1000.0}
        state["policy_coverage_limits"] = 4000

        with (
            patch("app.agents.nodes.search_market_price", return_value={}),
            patch("app.agents.nodes.verify_invoice_authenticity", return_value={}),
            patch("app.agents.nodes.search_regional_repair_rates", return_value={}),
            patch("app.services.fraud_detection_v2.FraudDetectionEngine", side_effect=RuntimeError("ml off")),
        ):
            result = fraud_auditor_node(state)

        assert any("differ by" in flag for flag in result["suspicious_flags"])
        assert any("exceeds policy limit" in flag for flag in result["suspicious_flags"])
        assert result["anomaly_detection"]["total_flags_raised"] >= 2
        assert result["fraud_detection_result"] is None

    def test_market_price_and_vendor_red_flags(self, sample_audit_state):
        with (
            patch(
                "app.agents.nodes.search_market_price",
                return_value={"fair_market_value": 1000.0, "data_quality": "HIGH"},
            ),
            patch(
                "app.agents.nodes.verify_invoice_authenticity",
                return_value={"red_flags": ["Unregistered vendor"]},
            ),
            patch("app.agents.nodes.search_regional_repair_rates", return_value={}),
            patch("app.services.fraud_detection_v2.FraudDetectionEngine", side_effect=RuntimeError("ml off")),
        ):
            result = fraud_auditor_node(sample_audit_state)

        assert "Unregistered vendor" in result["suspicious_flags"]
        assert any("fair market value" in flag for flag in result["suspicious_flags"])
        assert "rear bumper" in result["market_price_analysis"]
        assert result["risk_assessment"]["pricing_verification_status"] == "COMPLETED"


@pytest.mark.unit
class TestJudgeNode:
    """Judge maps LLM decision output to final verdict fields."""

    def test_returns_structured_verdict(self, sample_audit_state):
        decision = {
            "verdict": "APPROVED",
            "payout_amount": 4500,
            "risk_score": 12,
            "fraud_probability": 5,
            "justification": "Covered loss with verified invoice.",
            "decision_factors": {"coverage_match": 1.0},
        }
        with (
            patch("app.agents.nodes.gemini_client.generate_json", return_value=decision),
            patch("app.services.fraud_detection_v2.FraudDetectionEngine", side_effect=RuntimeError("ml off")),
        ):
            result = judge_node(sample_audit_state)

        assert result["final_verdict"] == "APPROVED"
        assert result["payout_amount"] == 4500
        assert result["justification_matrix"] == {"coverage_match": 1.0}
        assert result["decision_rationale"] == "Covered loss with verified invoice."

    def test_handles_llm_error_as_escalation(self, sample_audit_state):
        with patch(
            "app.agents.nodes.gemini_client.generate_json",
            side_effect=RuntimeError("provider unavailable"),
        ):
            result = judge_node(sample_audit_state)

        assert result["final_verdict"] == "ESCALATED"
        assert result["payout_amount"] == 0
        assert "Error during judgment" in result["decision_rationale"]


@pytest.mark.unit
class TestConditionalRouting:
    """Reflection loop and iteration limit."""

    def test_high_severity_flags_loop_back_for_clarification(self, sample_audit_state):
        state = {
            **sample_audit_state,
            "suspicious_flags": ["Coverage void", "Loss excluded by policy"],
            "extracted_clauses": {"is_covered": False},
            "iteration_count": 1,
        }
        assert conditional_route_after_audit(state) == "policy_analyst"

    def test_iteration_breaker_routes_to_judge(self, sample_audit_state):
        state = {
            **sample_audit_state,
            "suspicious_flags": ["Coverage void", "Loss excluded by policy"],
            "extracted_clauses": {"is_covered": False},
            "iteration_count": 3,
        }
        assert conditional_route_after_audit(state) == "judge"
