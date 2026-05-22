import pytest
from fastapi.testclient import TestClient

from mlplatform.api.app import create_app


@pytest.fixture
def client(temp_artifacts, db_session):
    from mlplatform.database import init_db
    init_db()
    app = create_app()
    with TestClient(app) as c:
        yield c


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_readiness(client):
    resp = client.get("/readiness")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_data_status(client):
    resp = client.get("/api/v1/data/status")
    assert resp.status_code == 200
    assert "ready" in resp.json()


def test_architecture_models_endpoint(client):
    resp = client.get("/api/v1/architecture/models")
    assert resp.status_code == 200
    data = resp.json()
    assert "teacher" in data
    assert "student" in data
    assert data["student"]["params"]["total"] < data["teacher"]["params"]["total"]


def test_architecture_runs_empty(client):
    resp = client.get("/api/v1/architecture/runs")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


def test_distillation_runs_empty(client):
    resp = client.get("/api/v1/distillation/runs")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


def test_deployment_models_empty(client):
    resp = client.get("/api/v1/deployment/models")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


def test_architecture_run_not_found(client):
    resp = client.get("/api/v1/architecture/runs/nonexistent-id")
    assert resp.status_code == 404
