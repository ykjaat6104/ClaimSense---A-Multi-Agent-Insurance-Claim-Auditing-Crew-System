"""
Pytest configuration and fixtures for ClaimSense testing.
Provides database fixtures, mock services, and test data generators.
"""

import asyncio
import uuid
from datetime import datetime, timedelta
from typing import AsyncGenerator, Generator
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.agents.state import ClaimAuditState
from app.api.deps import get_db
from app.config import get_settings
from app.db import crud
from app.db.models import Base, Claim, User
from app.db.session import get_session
from app.main import app
from app.services import gemini_client
from app.services.auth_token import create_access_token, hash_password
from app.services.web_search import WebSearchService


# ============================================================
# DATABASE FIXTURES
# ============================================================

@pytest.fixture(scope="session")
def test_database_url() -> str:
    """Create an in-memory SQLite database for testing."""
    return "sqlite:///:memory:"


@pytest.fixture(scope="session")
def engine(test_database_url: str):
    """Create SQLAlchemy engine for tests."""
    engine = create_engine(
        test_database_url,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)


@pytest.fixture(scope="session")
def SessionLocal(engine):
    """Create SessionLocal for tests."""
    return sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )


@pytest.fixture
def db(SessionLocal) -> Generator[Session, None, None]:
    """Database session fixture for individual tests."""
    session = SessionLocal()
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def override_get_session(db: Session):
    """Override get_session dependency for FastAPI tests."""
    def _override_get_session():
        yield db
    return _override_get_session


@pytest.fixture
def client(override_get_session):
    """FastAPI TestClient with database override."""
    def _override_get_db():
        yield from override_get_session()

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_db] = _override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


# ============================================================
# MOCK SERVICE FIXTURES
# ============================================================

@pytest.fixture
def mock_gemini_client() -> Mock:
    """Mock the synchronous Gemini client used by the current app."""
    mock = Mock()
    mock.generate_text.return_value = "Mock LLM response"
    mock.generate_json.return_value = {"mock": "json_response"}
    return mock


@pytest.fixture
def mock_web_search() -> Mock:
    """Mock web search service."""
    mock = Mock(spec=WebSearchService)
    mock.search_market_price.return_value = {
        "average_price": 150.00,
        "fair_market_value": 150.00,
        "data_quality": "HIGH",
        "results": [],
        "price_range": {"min": 120.0, "max": 180.0},
    }
    mock.search_repair_rates.return_value = {
        "average_cost": 150.00,
        "results": [{"vendor": "Shop A", "price": 160.00}],
    }
    mock.verify_vendor.return_value = {
        "is_legitimate": True,
        "red_flags": [],
    }
    return mock


@pytest.fixture
def mock_celery() -> Mock:
    """Mock Celery task queue."""
    mock = Mock()
    mock.delay.return_value = Mock(id="task-12345")
    return mock


# ============================================================
# TEST DATA GENERATORS
# ============================================================

@pytest.fixture
def sample_user(db: Session) -> User:
    """Create a user matching the current User model."""
    return crud.create_user(
        db,
        username=f"adjuster-{uuid.uuid4().hex[:8]}",
        hashed_password=hash_password("test-password"),
        email="adjuster@example.com",
        display_name="Test Adjuster",
    )


@pytest.fixture
def sample_claim(db: Session, sample_user: User) -> Claim:
    """Create a sample insurance claim owned by sample_user."""
    claim = Claim(
        id=uuid.uuid4(),
        owner_username=sample_user.username,
        status="uploaded",
        risk_score=45,
        fraud_probability=15,
        decision="REVIEW",
        structured_claim={
            "claim_id": "CLM-2024-001",
            "claimed_amount": 8500.00,
            "incident_description": "Car accident on highway",
            "incident_date": (datetime.utcnow() - timedelta(days=7)).isoformat(),
        },
        processing_logs=[],
    )
    db.add(claim)
    db.commit()
    db.refresh(claim)
    return claim


@pytest.fixture
def sample_claim_high_risk(db: Session, sample_user: User) -> Claim:
    """Create a high-risk sample claim owned by sample_user."""
    claim = Claim(
        id=uuid.uuid4(),
        owner_username=sample_user.username,
        status="uploaded",
        risk_score=85,
        fraud_probability=72,
        decision="REJECT",
        structured_claim={
            "claim_id": "CLM-2024-002",
            "claimed_amount": 45000.00,
            "incident_description": "Suspicious high-value claim",
            "incident_date": (datetime.utcnow() - timedelta(days=3)).isoformat(),
        },
        processing_logs=["High risk detection"],
    )
    db.add(claim)
    db.commit()
    db.refresh(claim)
    return claim


@pytest.fixture
def sample_audit_state() -> ClaimAuditState:
    """Create a claim audit state matching the current ClaimAuditState TypedDict."""
    return ClaimAuditState(
        claim_id="test-claim-001",
        user_id="test-user-001",
        policy_id="test-policy-001",
        tenant_id="default",
        created_at=datetime.utcnow().isoformat(),
        raw_claim_text="Claim ID: CLM-2024-TEST",
        raw_invoice_text="Stated total: $5,000.00",
        raw_policy_text="Coverage limit $50,000 with $500 deductible.",
        evidence_files=[],
        structured_claim={
            "claim_id": "CLM-2024-TEST",
            "incident_date": "2024-05-01",
            "claimed_amount": 5000.00,
            "damage_type": "collision",
            "claim_description": "Car accident on highway",
        },
        structured_invoice={
            "total_amount": 5000.00,
            "vendor_name": "Summit Restoration",
            "item_name": "rear bumper",
        },
        structured_policy={
            "policy_number": "POL-2024-TEST",
            "effective_date": "2024-01-01",
            "expiry_date": "2025-01-01",
            "max_payout": 50000.00,
            "deductible_amount": 500.00,
        },
        past_claims_meta={},
        extracted_clauses={"is_covered": True, "coverage_limit": 50000},
        policy_coverage_limits=50000,
        policy_exclusions=[],
        applicable_deductibles=500,
        rag_chunks=["Coverage includes collision and comprehensive."],
        rag_method_used="hybrid_graph",
        clause_relationships={},
        customer_history={},
        claims_frequency=0,
        payment_status="ACTIVE",
        policy_active_date="2024-01-01",
        previous_claims=[],
        database_alerts=[],
        risk_assessment={},
        suspicious_flags=[],
        web_search_results=[],
        market_price_analysis={},
        anomaly_detection={},
        iteration_count=0,
        requires_clause_clarification=False,
        retry_queries=[],
        loop_history=[],
        final_verdict="PENDING",
        payout_amount=0,
        risk_score=0,
        fraud_probability=0,
        justification_matrix={},
        decision_rationale="",
        processing_timestamp="",
        errors=[],
        warnings=[],
        processing_logs=[],
    )


# ============================================================
# ASYNC TEST FIXTURES
# ============================================================

@pytest.fixture
def event_loop():
    """Create event loop for async tests."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
async def async_db(SessionLocal) -> AsyncGenerator[Session, None]:
    """Async database session fixture."""
    session = SessionLocal()
    yield session
    session.close()


# ============================================================
# ENVIRONMENT FIXTURES
# ============================================================

@pytest.fixture
def test_env(monkeypatch):
    """Set up test environment variables."""
    test_env_vars = {
        "ENVIRONMENT": "testing",
        "DATABASE_URL": "sqlite:///:memory:",
        "GEMINI_API_KEY": "test-gemini-key",
        "CLAIMSENSE_AUTH_SECRET": "test-secret",
        "DEBUG": "true",
        "LOG_LEVEL": "DEBUG",
    }
    for key, value in test_env_vars.items():
        monkeypatch.setenv(key, value)
    return test_env_vars


# ============================================================
# PYTEST CONFIGURATION HOOKS
# ============================================================

def pytest_configure(config):
    """Configure pytest with custom markers."""
    for marker, description in (
        ("unit", "mark test as a unit test"),
        ("integration", "mark test as an integration test"),
        ("e2e", "mark test as an end-to-end test"),
        ("slow", "mark test as slow running"),
        ("async", "mark test as async"),
    ):
        config.addinivalue_line("markers", f"{marker}: {description}")


@pytest.fixture(autouse=True)
def reset_mocks():
    """Reset all mocks after each test."""
    yield


# ============================================================
# PERFORMANCE TESTING FIXTURES
# ============================================================

@pytest.fixture
def benchmark_timer():
    """Simple timer for benchmarking."""
    class Timer:
        def __enter__(self):
            import time
            self.start = time.time()
            return self

        def __exit__(self, *args):
            import time
            self.duration = time.time() - self.start
            print(f"\nExecution time: {self.duration:.4f}s")

    return Timer()


# ============================================================
# UTILITY FIXTURES
# ============================================================

@pytest.fixture
def auth_headers(sample_user: User) -> dict:
    """Generate valid JWT authorization headers for the sample user."""
    token = create_access_token(
        subject=sample_user.username,
        secret=get_settings().claimsense_auth_secret,
    )
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


@pytest.fixture
def api_base_url() -> str:
    """Get API base URL for tests."""
    return "http://testserver/api"
