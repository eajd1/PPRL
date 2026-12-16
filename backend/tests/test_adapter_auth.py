import importlib.util
from pathlib import Path

from fastapi.testclient import TestClient


def test_adapter_requires_local_credential(tmp_path, monkeypatch):
    from app.main import app
    original_middleware = list(app.user_middleware)
    original_stack = app.middleware_stack
    app.middleware_stack = None
    original_routes = list(app.router.routes)
    monkeypatch.setattr(app, "docs_url", app.docs_url)
    monkeypatch.setattr(app, "redoc_url", app.redoc_url)
    monkeypatch.setattr(app, "openapi_url", app.openapi_url)
    secret = "a" * 40
    token_file = tmp_path / "token"
    token_file.write_text(secret)
    monkeypatch.setenv("HOSPITAL_ID", "1")
    monkeypatch.setenv("PPRL_E2EE_MODE", "legacy")
    monkeypatch.setenv("PPRL_ENFORCE_HOSPITAL_ID", "1")
    monkeypatch.setenv("PPRL_ADAPTER_TOKEN_FILE", str(token_file))
    path = Path(__file__).resolve().parents[2] / "hospital_adapter" / "main.py"
    spec = importlib.util.spec_from_file_location("test_adapter_entrypoint", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = TestClient(module.app)
    try:
        assert client.get("/api/health").status_code == 401
        assert client.post("/api/patients", json={"local_patient_id": "synthetic"}).status_code == 401
        assert client.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/api/health", headers={"Authorization": f"Bearer {secret}"}).status_code == 200
    finally:
        app.user_middleware[:] = original_middleware
        app.middleware_stack = original_stack
        app.router.routes[:] = original_routes


def test_adapter_rejects_other_hospital_input(tmp_path, monkeypatch):
    import pytest
    from src.hospital.pipeline import prepare_file
    monkeypatch.setenv("PPRL_ENFORCE_HOSPITAL_ID", "1")
    source = tmp_path / "hospital2.csv"
    source.write_text("hospital_id,local_patient_id,first_name,last_name,date_of_birth,postcode,phone,fake_medicare_id,private_healthcare,email\n"
                      "2,p1,Alice,Example,1990-01-01,2000,0412345678,1234567890,1234567890,a@example.test\n")
    with pytest.raises(ValueError, match="does not match"):
        prepare_file(source, tmp_path / "output")


def test_connectivity_checks_authenticated_broker_without_returning_payload(monkeypatch):
    from app import main
    monkeypatch.setenv("HOSPITAL_ID", "1")
    monkeypatch.setenv("PPRL_E2EE_MODE", "legacy")
    seen = []
    def request(site, method, suffix, body=None):
        seen.append((site, method, suffix))
        return {"incoming": [{"patient_id": "synthetic-private"}]}
    monkeypatch.setattr(main.broker_client, "information_request", request)
    assert main.connectivity() == {"broker": "connected"}
    assert seen == [("1", "GET", "?limit=1")]


def test_adapter_rejects_other_hospitals_broker_credentials(monkeypatch):
    import pytest
    from app import main
    monkeypatch.setattr(main.pipeline, "validate_configuration", lambda: b"x" * 32)
    monkeypatch.setenv("HOSPITAL_ID", "1")
    monkeypatch.setenv("PPRL_ENFORCE_HOSPITAL_ID", "1")
    monkeypatch.setenv("PPRL_BROKER_URL", "https://broker.example.test")
    monkeypatch.setenv("PPRL_BROKER_CREDENTIALS", '{"1":"own", "2":"other"}')
    with pytest.raises(ValueError, match="only this hospital"):
        with TestClient(main.app):
            pass


def test_scope_credentials_allow_read_without_write(tmp_path, monkeypatch):
    import hashlib
    import json
    from app.main import app
    original_middleware, original_stack = list(app.user_middleware), app.middleware_stack
    app.middleware_stack = None
    original_routes = list(app.router.routes)
    for attr in ("docs_url", "redoc_url", "openapi_url"):
        monkeypatch.setattr(app, attr, getattr(app, attr))
    token = "read-test-" + "a" * 32
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps([{"sha256": hashlib.sha256(token.encode()).hexdigest(), "scopes": ["read"]}]))
    monkeypatch.setenv("HOSPITAL_ID", "1")
    monkeypatch.setenv("PPRL_E2EE_MODE", "legacy")
    monkeypatch.setenv("PPRL_ENFORCE_HOSPITAL_ID", "1")
    monkeypatch.delenv("PPRL_ADAPTER_TOKEN_FILE", raising=False)
    monkeypatch.setenv("PPRL_ADAPTER_CREDENTIALS_FILE", str(path))
    entry = Path(__file__).resolve().parents[2] / "hospital_adapter/main.py"
    spec = importlib.util.spec_from_file_location("test_scoped_adapter_entrypoint", entry)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        client = TestClient(module.app)
        headers = {"Authorization": "Bearer " + token}
        assert client.get("/api/health", headers=headers).status_code == 200
        assert client.post("/api/jobs", headers=headers).status_code == 403
        assert client.post("/api/patients", headers=headers, json={"local_patient_id": "synthetic"}).status_code == 403
        assert client.post("/api/patients/lookup", headers=headers).status_code == 422
        assert client.get("/api/health", headers={"Authorization": "Bearer invalid"}).status_code == 401
    finally:
        app.user_middleware[:] = original_middleware
        app.middleware_stack = original_stack
        app.router.routes[:] = original_routes
