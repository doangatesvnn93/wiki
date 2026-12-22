import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.fakes import FakeLLM


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def app(tmp_path, monkeypatch, llm):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ADMIN_PASSWORD", "matkhau-admin")
    return create_app(llm, start_worker=False)


@pytest.fixture
def client(app):
    """Đã đăng nhập bằng admin; việc nền chạy bằng client.work()."""
    with TestClient(app) as c:
        c.work = lambda: [None for _ in iter(app.state.worker.run_next, False)]
        assert c.post("/api/login", json={"username": "admin", "password": "matkhau-admin"}).status_code == 200
        yield c


@pytest.fixture
def upload(client):
    def send(path, name=None):
        with open(path, "rb") as f:
            return client.post("/api/documents", files={"file": (name or path.name, f)})
    return send
