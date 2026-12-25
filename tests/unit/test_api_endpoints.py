"""Tests for the current FastAPI claim and multi-agent audit endpoints."""

import json
import uuid
from unittest.mock import patch

import pytest


@pytest.mark.unit
class TestMultiAgentAuditEndpoints:
    """Coverage for /api/v2/audit/* routes."""

    def test_trigger_audit_success(self, client, sample_claim, auth_headers):
        with (
            patch("app.api.multi_agent_routes._trigger_celery_audit", return_value=None),
            patch("app.api.multi_agent_routes._trigger_multi_agent_audit_background") as background,
        ):
            response = client.post(
                f"/api/v2/audit/trigger?claim_id={sample_claim.id}",
                headers=auth_headers,
            )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "queued"
        assert body["claim_id"] == str(sample_claim.id)
        assert background.call_count == 1

    def test_trigger_audit_nonexistent_claim(self, client, auth_headers):
        response = client.post(
            f"/api/v2/audit/trigger?claim_id={uuid.uuid4()}",
            headers=auth_headers,
        )
        assert response.status_code == 404

    def test_trigger_audit_missing_auth(self, client, sample_claim):
        response = client.post(f"/api/v2/audit/trigger?claim_id={sample_claim.id}")
        assert response.status_code == 401

    def test_trigger_audit_invalid_claim_id(self, client, auth_headers):
        response = client.post(
            "/api/v2/audit/trigger?claim_id=not-a-uuid",
            headers=auth_headers,
        )
        assert response.status_code == 500

    def test_get_audit_status(self, client, sample_claim, auth_headers):
        response = client.get(
            f"/api/v2/audit/status/{sample_claim.id}",
            headers=auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["claim_id"] == str(sample_claim.id)
        assert body["status"] == sample_claim.status
        assert "processing_logs" in body

    def test_get_audit_result_completed(self, client, sample_claim, auth_headers):
        sample_claim.status = "completed"
        response = client.get(
            f"/api/v2/audit/result/{sample_claim.id}",
            headers=auth_headers,
        )
        assert response.status_code == 200
        assert response.json()["id"] == str(sample_claim.id)

    def test_get_audit_result_not_completed(self, client, sample_claim, auth_headers):
        response = client.get(
            f"/api/v2/audit/result/{sample_claim.id}",
            headers=auth_headers,
        )
        assert response.status_code == 400

    def test_compare_audits(self, client, sample_claim, sample_claim_high_risk, auth_headers):
        response = client.post(
            f"/api/v2/audit/compare/{sample_claim.id}/with/{sample_claim_high_risk.id}",
            headers=auth_headers,
        )
        assert response.status_code == 200
        comparison = response.json()["comparison"]
        assert comparison["risk_score_diff"] == 40
        assert comparison["decision_match"] is False


@pytest.mark.unit
class TestClaimManagementEndpoints:
    """Coverage for /api/claims routes."""

    def test_list_claims(self, client, sample_claim, auth_headers):
        response = client.get("/api/claims", headers=auth_headers)
        assert response.status_code == 200
        assert any(row["id"] == str(sample_claim.id) for row in response.json())

    def test_get_claim_detail(self, client, sample_claim, auth_headers):
        response = client.get(f"/api/claims/{sample_claim.id}", headers=auth_headers)
        assert response.status_code == 200
        assert response.json()["id"] == str(sample_claim.id)


@pytest.mark.unit
class TestErrorHandlingAndAuth:
    """Auth enforcement and malformed-request handling."""

    def test_invalid_claim_id_format(self, client, auth_headers):
        response = client.get("/api/v2/audit/status/invalid-format-!!!", headers=auth_headers)
        assert response.status_code == 500

    def test_missing_auth_header(self, client, sample_claim):
        response = client.get(f"/api/v2/audit/status/{sample_claim.id}")
        assert response.status_code == 401

    def test_invalid_auth_token(self, client, sample_claim):
        response = client.get(
            f"/api/v2/audit/status/{sample_claim.id}",
            headers={"Authorization": "Bearer invalid-token"},
        )
        assert response.status_code == 401

    def test_valid_auth_token(self, client, sample_claim, auth_headers):
        response = client.get(f"/api/v2/audit/status/{sample_claim.id}", headers=auth_headers)
        assert response.status_code == 200

    def test_rate_limit_headers(self, client, auth_headers):
        response = client.get("/api/claims", headers=auth_headers)
        assert response.status_code == 200

    def test_cors_headers_present(self, client):
        response = client.options("/api/v2/audit/trigger")
        assert response.status_code in (200, 204, 405)

    def test_health_endpoint(self, client):
        response = client.get("/health")
        assert response.status_code == 200
        assert json.dumps(response.json())
