"""Integration tests for the current claim auditing orchestration path."""

import uuid
from contextlib import ExitStack
from unittest.mock import patch

import pytest

from app.agents.orchestrator import (
    build_claim_audit_graph_compiled,
    conditional_route_after_audit,
    run_claim_audit_workflow,
)
from app.db import crud
from app.services.celery_tasks import process_claim_audit_task


@pytest.mark.integration
class TestMultiAgentWorkflow:
    """LangGraph workflow wiring and conditional routing."""

    def test_graph_compiles_with_all_nodes(self):
        graph = build_claim_audit_graph_compiled()
        assert {"policy_analyst", "data_miner", "fraud_auditor", "judge"}.issubset(graph.nodes)

    def test_route_to_judge_when_evidence_is_sufficient(self, sample_audit_state):
        assert conditional_route_after_audit(sample_audit_state) == "judge"

    def test_run_workflow_returns_final_state(self, sample_audit_state):
        node_outputs = {
            "policy_analyst": {
                "extracted_clauses": {"is_covered": True},
                "policy_coverage_limits": 50000,
                "applicable_deductibles": 500,
                "rag_chunks": ["Covered"],
                "rag_method_used": "hybrid_graph",
            },
            "data_miner": {"database_alerts": [], "customer_history": {}},
            "fraud_auditor": {"suspicious_flags": [], "risk_assessment": {}},
            "judge": {
                "final_verdict": "APPROVED",
                "payout_amount": 4500,
                "risk_score": 10,
                "fraud_probability": 5,
                "decision_rationale": "Covered loss",
            },
        }
        node_function_names = {
            "policy_analyst": "policy_analyst_node",
            "data_miner": "data_miner_node",
            "fraud_auditor": "fraud_auditor_node",
            "judge": "judge_node",
        }
        with ExitStack() as stack:
            for name, result in node_outputs.items():
                stack.enter_context(
                    patch(
                        f"app.agents.orchestrator.{node_function_names[name]}",
                        return_value=result,
                    )
                )
            state = run_claim_audit_workflow(
                claim_id="EV-INT-001",
                user_id="test-user",
                policy_id="test-policy",
                structured_claim=sample_audit_state["structured_claim"],
                structured_invoice=sample_audit_state["structured_invoice"],
                structured_policy=sample_audit_state["structured_policy"],
            )

        assert state["final_verdict"] == "APPROVED"
        assert state["payout_amount"] == 4500
        assert state["errors"] == []


@pytest.mark.integration
class TestDatabaseIntegration:
    """CRUD helpers used by the claim pipeline."""

    def test_claim_creation_and_retrieval(self, db, sample_user):
        claim = crud.create_claim(
            db,
            owner_username=sample_user.username,
            claim_path="/tmp/claim.pdf",
            invoice_path="/tmp/invoice.pdf",
            policy_path="/tmp/policy.pdf",
        )
        assert crud.get_claim(db, claim.id) is not None
        assert crud.get_owned_claim(db, claim.id, sample_user.username) is not None
        assert crud.get_owned_claim(db, claim.id, "other-user") is None

    def test_append_log_and_adjuster_action(self, db, sample_claim):
        crud.append_log(db, sample_claim, "Document extraction complete")
        assert "Document extraction complete" in sample_claim.processing_logs

        updated = crud.set_adjuster_action(db, sample_claim, "approve")
        assert updated.adjuster_action == "approve"
        assert updated.adjuster_action_at is not None


@pytest.mark.integration
class TestAPIIntegration:
    """Trigger endpoint followed by status polling."""

    def test_audit_trigger_to_status_flow(self, client, sample_claim, auth_headers):
        with (
            patch("app.api.multi_agent_routes._trigger_celery_audit", return_value=None),
            patch("app.api.multi_agent_routes._trigger_multi_agent_audit_background"),
        ):
            trigger = client.post(
                f"/api/v2/audit/trigger?claim_id={sample_claim.id}",
                headers=auth_headers,
            )
        assert trigger.status_code == 200
        assert trigger.json()["status"] == "queued"

        status = client.get(
            f"/api/v2/audit/status/{sample_claim.id}",
            headers=auth_headers,
        )
        assert status.status_code == 200
        assert status.json()["status"] == "processing"


@pytest.mark.integration
class TestCeleryIntegration:
    """Celery task maps workflow output back to the claim record."""

    def test_process_claim_audit_task(self, db, sample_claim, sample_audit_state):
        claim_id = sample_claim.id
        fake_result = {
            "final_verdict": "APPROVED",
            "payout_amount": 4500,
            "risk_score": 10,
            "fraud_probability": 5,
            "decision_rationale": "Covered loss",
            "justification_matrix": {"coverage_match": 1.0},
        }
        with (
            patch("app.services.celery_tasks.session.new_db_session", return_value=db),
            patch("app.services.celery_tasks.run_claim_audit_workflow", return_value=fake_result),
        ):
            result = process_claim_audit_task(
                claim_id=str(sample_claim.id),
                user_id="test-user",
                policy_id="test-policy",
                structured_claim=sample_audit_state["structured_claim"],
                structured_invoice=sample_audit_state["structured_invoice"],
                structured_policy=sample_audit_state["structured_policy"],
            )

        assert result["status"] == "success"
        assert result["verdict"] == "APPROVED"
        reloaded = crud.get_claim(db, claim_id)
        assert reloaded.decision == "APPROVED"
        assert reloaded.status == "completed"


@pytest.mark.integration
class TestDataFlow:
    """Claim metadata survives persistence round-trips."""

    def test_claim_data_preservation(self, db, sample_user):
        claim_id = uuid.uuid4()
        crud.create_claim(
            db,
            claim_id=claim_id,
            owner_username=sample_user.username,
            claim_path="/tmp/claim.pdf",
            invoice_path="/tmp/invoice.pdf",
            policy_path="/tmp/policy.pdf",
        )
        claim = crud.get_claim(db, claim_id)
        claim.mediator_output = {
            "decision": "REVIEW",
            "quality_flags": ["claim:LOW_CONFIDENCE_PAGE:1"],
        }
        db.add(claim)
        db.commit()
        db.expire_all()

        reloaded = crud.get_claim(db, claim_id)
        assert reloaded.mediator_output["quality_flags"] == ["claim:LOW_CONFIDENCE_PAGE:1"]
