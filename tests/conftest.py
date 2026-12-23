import os
import time

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.main import create_app
from tests.fakes import FakeLLM

DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://wiki:wiki@localhost:5433/wiki_test")
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(role: str | None = "admin", name: str | None = None, key=KEY, **changes) -> str:
    claims = {"iss": "http://localhost:8180/realms/wiki", "azp": "wiki-web", "typ": "Bearer", "exp": time.time() + 60,
              "sub": f"id-{name or role}", "preferred_username": name or role,
              "realm_access": {"roles": ["offline_access", *([role] if role else [])]}, **changes}
    return jwt.encode(claims, key, algorithm="RS256")


def auth(role: str | None = "admin", **kwargs) -> dict:
    return {"Authorization": f"Bearer {token(role, **kwargs)}"}


@pytest.fixture
def database():
    """DB sạch cho từng test. Từ chối chạy trên DB không phải để test, vì schema bị xoá."""
    assert psycopg.conninfo.conninfo_to_dict(DATABASE_URL)["dbname"].endswith("_test")
    with psycopg.connect(DATABASE_URL, autocommit=True) as con:
        con.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    return DATABASE_URL


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def make_app(tmp_path, monkeypatch, llm, database):
    for name in ("LLM_PROVIDER", "EMBEDDING_MODEL", "KEYCLOAK_URL", "KEYCLOAK_INTERNAL_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("TRACE_DIR", str(tmp_path / "logs"))
    apps = []

    def make(**kwargs):
        app = create_app(llm, start_worker=False, **kwargs)
        app.state.verifier.signing_key = lambda _: KEY.public_key()
        apps.append(app)
        return app
    yield make
    for app in apps:
        app.state.db.close()


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def client(app):
    """Gọi API với quyền admin; việc nền chạy bằng client.work()."""
    with TestClient(app, headers=auth()) as c:
        c.work = lambda: [None for _ in iter(app.state.worker.run_next, False)]
        yield c


@pytest.fixture
def upload(client):
    def send(path, name=None):
        with open(path, "rb") as f:
            return client.post("/api/documents", files={"file": (name or path.name, f)})
    return send
