"""Tests for agent tools, Gemini client wrappers, and fraud detection helpers."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.agents import tools
from app.services import gemini_client
from app.services.fraud_detection_v2 import FraudDetectionEngine


@pytest.mark.unit
class TestDatabaseTools:
    """Current tool signatures return deterministic dictionaries."""

    def test_get_user_claims_history(self):
        result = tools.get_user_claims_history("user-001")
        assert result["user_id"] == "user-001"
        assert result["total_claims_12m"] == 0
        assert result["claim_ids"] == []

    def test_get_payment_status(self):
        result = tools.get_payment_status("user-001", "policy-001")
        assert result["user_id"] == "user-001"
        assert result["policy_id"] == "policy-001"
        assert result["current_status"] == "ACTIVE"
        assert result["payments_in_arrears"] == 0

    def test_get_policy_recent_changes(self):
        result = tools.get_policy_recent_changes("policy-001")
        assert result["policy_id"] == "policy-001"
        assert result["suspicious_timing"] is False

    def test_check_duplicate_claims(self):
        result = tools.check_duplicate_claims("user-001", "roof damage after windstorm")
        assert result["flagged_as_duplicate"] is False
        assert result["potential_duplicates"] == []


@pytest.mark.unit
class TestToolRegistry:
    """Tool lookup by name."""

    @pytest.mark.parametrize(
        "name",
        [
            "get_user_claims_history",
            "get_payment_status",
            "get_policy_recent_changes",
            "check_duplicate_claims",
            "search_market_price",
            "search_regional_repair_rates",
            "verify_invoice_authenticity",
            "extract_coverage_limits_from_text",
            "check_fraud_exclusions",
        ],
    )
    def test_known_tool_resolves(self, name):
        assert tools.get_tool_by_name(name) is not None

    def test_unknown_tool_returns_none(self):
        assert tools.get_tool_by_name("missing_tool") is None


@pytest.mark.unit
class TestWebSearchTools:
    """Web search tools wrap WebSearchService results."""

    def test_search_market_price_success(self, mock_web_search):
        with patch("app.services.web_search.get_web_search_service", return_value=mock_web_search):
            result = tools.search_market_price("rear bumper", "auto")
        assert result["fair_market_value"] == 150.0
        assert result["item_name"] == "rear bumper"

    def test_search_regional_repair_rates(self, mock_web_search):
        with patch("app.services.web_search.get_web_search_service", return_value=mock_web_search):
            result = tools.search_regional_repair_rates("bumper repair", "NY")
        assert result["average_cost"] == 150.0
        assert result["location"] == "NY"

    def test_verify_invoice_authenticity(self, mock_web_search):
        with patch("app.services.web_search.get_web_search_service", return_value=mock_web_search):
            result = tools.verify_invoice_authenticity("Summit Restoration")
        assert result["is_legitimate"] is True
        assert result["red_flags"] == []

    def test_web_search_error_returns_error_dict(self):
        with patch("app.services.web_search.get_web_search_service", side_effect=RuntimeError("offline")):
            result = tools.search_market_price("rear bumper")
        assert "error" in result


@pytest.mark.unit
class TestGeminiClient:
    """Sync Gemini client returns provider JSON/text and records metrics."""

    def test_generate_json_success(self):
        client = Mock()
        client.models.generate_content.return_value = SimpleNamespace(
            text='{"decision": "APPROVE", "confidence": 0.9}'
        )
        token = gemini_client.start_request_metrics()
        try:
            with patch("app.services.gemini_client.configure_genai", return_value=client):
                result = gemini_client.generate_json("Analyze this claim")
            metrics = gemini_client.stop_request_metrics(token)
        except Exception:
            gemini_client.stop_request_metrics(token)
            raise
        assert result["decision"] == "APPROVE"
        assert metrics["generation_successes"] == 1
        assert metrics["generation_fallbacks"] == 0

    def test_generate_text_success(self):
        client = Mock()
        client.models.generate_content.return_value = SimpleNamespace(text="Covered under section 4.1")
        with patch("app.services.gemini_client.configure_genai", return_value=client):
            result = gemini_client.generate_text("Explain coverage")
        assert result == "Covered under section 4.1"

    def test_provider_error_uses_fallback(self):
        with patch("app.services.gemini_client.configure_genai", side_effect=RuntimeError("no key")):
            result = gemini_client.generate_json("Extract claim fields")
        assert isinstance(result, dict)


@pytest.mark.unit
class TestPolicyAnalysisTools:
    """Policy text helpers return structured data."""

    def test_extract_coverage_limits_from_text(self):
        result = tools.extract_coverage_limits_from_text("Coverage limit $50,000", "collision")
        assert result["damage_type"] == "collision"
        assert result["is_covered"] is False

    def test_check_fraud_exclusions(self):
        result = tools.check_fraud_exclusions("Misrepresentation voids coverage")
        assert result["has_fraud_exclusion"] is True


@pytest.mark.unit
class TestFraudDetectionEngine:
    """Fraud detection engine returns a structured analysis."""

    def test_clean_claim_analysis(self):
        engine = FraudDetectionEngine()
        result = engine.analyze_claim(
            claim_data={
                "claim_id": "CLM-CLEAN-001",
                "claimed_amount": 1200.0,
                "invoice_amount": 1200.0,
                "incident_date": "2026-01-10",
                "policy_start": "2025-01-01",
                "policy_end": "2027-01-01",
                "vendor_issues": [],
                "avg_claim_amount": 5000.0,
            }
        )
        assert result.claim_id == "CLM-CLEAN-001"
        assert 0 <= result.risk_score <= 100
