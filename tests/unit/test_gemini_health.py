from app.services.gemini_client import get_provider_status


def test_provider_status_never_exposes_key(monkeypatch):
    status = get_provider_status()
    serialized = str(status)
    assert "configured" in status
    assert "model" in status
    assert "status" in status
    assert "gemini_api_key" not in serialized.lower()
