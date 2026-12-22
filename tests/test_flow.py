import json

import httpx
from fastapi.testclient import TestClient

from app.llm import LLMError
from tests.samples import make_docx, make_pdf
from tests.test_parsers import STORAGE


def pages(client):
    return {p["slug"]: p for p in client.get("/api/pages").json()}


def ask(client, question, conversation="cuoc-hoi-1"):
    r = client.post("/api/ask", json={"question": question, "conversation": conversation})
    return [json.loads(line) for line in r.text.splitlines()]


def test_upload_build_ask(client, upload, tmp_path):
    r = upload(make_docx(tmp_path / "Quy định.docx"))
    assert r.status_code == 200 and r.json()["job"]
    client.work()
    assert client.get("/api/jobs").json()[0]["status"] == "done"
    assert {s: p["status"] for s, p in pages(client).items()} == {
        "han-muc-chuyen-khoan": "published", "quy-trinh-nang-han-muc": "published"}
    page = client.get("/api/pages/han-muc-chuyen-khoan").json()
    assert "500.000.000" in page["body"] and page["sources"][0]["title"] == "Quy định"

    events = ask(client, "han muc goi nang cao")  # hỏi không dấu
    cites = [e for e in events if e["type"] == "cite"]
    assert events[-1]["answered"]
    doc = client.get(f"/api/documents/{next(c for c in cites if 'document_id' in c)['document_id']}").json()
    assert any("500.000.000" in c["text"] for c in doc["chunks"])


def test_citation_events_keep_source_kind(client, upload, tmp_path):
    """Giao diện phân biệt nguồn wiki/tài liệu qua các trường slug và document_id."""
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    cites = [e for e in ask(client, "hạn mức chuyển khoản") if "quote" in e]
    assert {c.get("source") for c in cites} == {"page", "chunk"}


def test_new_version_only_rewrites_affected_page(client, upload, llm, tmp_path):
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    llm.calls.clear()
    r = upload(make_docx(tmp_path / "b.docx", limit="700.000.000"), "a.docx").json()
    assert r["updated"] and (r["added"], r["removed"]) == (1, 1)
    client.work()
    assert [name for name, _ in llm.calls] == ["Plan", "Draft"]
    body = client.get("/api/pages/han-muc-chuyen-khoan").json()["body"]
    assert "700.000.000" in body and "500.000.000" not in body
    assert upload(tmp_path / "b.docx", "a.docx").json()["job"] is None  # không đổi thì không build


def test_delete_document_removes_its_pages_and_answers(client, upload, tmp_path):
    doc = upload(make_docx(tmp_path / "a.docx")).json()["id"]
    upload(make_pdf(tmp_path / "b.pdf"))
    client.work()
    client.delete(f"/api/documents/{doc}")
    client.work()
    assert "han-muc-chuyen-khoan" not in pages(client) and len(pages(client)) == 3
    assert all("hạn mức" not in json.dumps(e, ensure_ascii=False).lower() for e in ask(client, "phí sao kê"))


def test_invented_number_is_repaired_or_held_for_review(client, upload, llm, tmp_path):
    llm.corrupt = 1  # bản sửa sẽ sạch
    upload(make_docx(tmp_path / "a.docx"))
    client.app.state.worker.settings.__dict__["write_workers"] = 1
    client.work()
    assert all(p["status"] == "published" for p in pages(client).values())

    llm.corrupt = 99  # model không sửa được
    upload(make_docx(tmp_path / "b.docx", limit="1"), "a.docx")
    client.work()
    page = client.get("/api/pages/han-muc-chuyen-khoan").json()
    assert page["status"] == "review" and "987654" in page["issues"][0]
    assert not any(e.get("slug") == "han-muc-chuyen-khoan" for e in ask(client, "hạn mức chuyển khoản"))
    client.post("/api/pages/han-muc-chuyen-khoan/action", json={"action": "approve"})
    assert pages(client)["han-muc-chuyen-khoan"]["status"] == "published"


def test_forgotten_chunks_are_retried_then_reported(client, upload, llm, tmp_path):
    llm.forget = {2}
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    assert client.get("/api/documents").json()[0]["uncovered"] == 1
    assert [n for n, _ in llm.calls].count("Plan") == 2
    llm.forget = set()
    client.post("/api/build")
    client.work()
    assert client.get("/api/documents").json()[0]["uncovered"] == 0


def test_manual_edit_is_never_overwritten(client, upload, tmp_path):
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    client.put("/api/pages/han-muc-chuyen-khoan", json={"body": "Bản BA sửa"})
    upload(make_docx(tmp_path / "b.docx", limit="9"), "a.docx")
    client.work()
    page = client.get("/api/pages/han-muc-chuyen-khoan").json()
    assert page["body"] == "Bản BA sửa" and page["locked"] and page["dirty"]
    client.post("/api/pages/han-muc-chuyen-khoan/action", json={"action": "unlock"})
    client.work()
    assert "Bản BA sửa" not in client.get("/api/pages/han-muc-chuyen-khoan").json()["body"]


def test_llm_outage_fails_job_and_next_build_resumes(client, upload, llm, tmp_path):
    real = llm.structured
    llm.structured = lambda s, p, schema, e: (_ for _ in ()).throw(LLMError("hết hạn mức")) if schema.__name__ == "Draft" else real(s, p, schema, e)
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    job = client.get("/api/jobs").json()[0]
    assert job["status"] == "failed" and "hết hạn mức" in job["log"]
    llm.structured = real
    llm.calls.clear()
    client.post("/api/build")
    client.work()
    assert "Plan" not in [n for n, _ in llm.calls]  # không phân trang lại
    assert all(p["status"] == "published" for p in pages(client).values())


def test_confluence_import(tmp_path, monkeypatch, llm):
    from app.main import create_app
    for key, value in dict(DATA_DIR=tmp_path, ADMIN_PASSWORD="matkhau-admin", CONFLUENCE_BASE_URL="https://x.atlassian.net",
                           CONFLUENCE_EMAIL="a", CONFLUENCE_TOKEN="t").items():
        monkeypatch.setenv(key, str(value))
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={
        "id": "5", "title": "Tra soát thẻ", "body": {"storage": {"value": STORAGE}}, "_links": {"webui": "/x"}}))
    app = create_app(llm, start_worker=False, confluence_transport=transport)
    with TestClient(app) as c:
        c.post("/api/login", json={"username": "admin", "password": "matkhau-admin"})
        c.post("/api/confluence", json={"url": "https://x.atlassian.net/wiki/spaces/A/pages/5/T"})
        while app.state.worker.run_next():
            pass
        assert [j["status"] for j in c.get("/api/jobs").json()] == ["done", "done"]
        assert [p["title"] for p in c.get("/api/pages").json()] == ["Tra soát"]


def test_unanswered_question_becomes_a_gap(client, upload, tmp_path):
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    assert ask(client, "thời tiết khách hàng hôm nay")[-1]["answered"] is False
    assert ask(client, "xyzzy")[-1]["answered"] is False  # không tìm thấy nguồn nào
    assert len(client.get("/api/gaps").json()) == 2


def test_roles(client, upload, app, tmp_path):
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    for name, role in (("xem", "viewer"), ("ba", "editor")):
        assert client.post("/api/users", json={"username": name, "password": "matkhau-dai", "role": role}).status_code == 200
    anonymous = TestClient(app)
    assert anonymous.get("/api/pages").status_code == 401
    assert anonymous.get("/api/documents/1/file").status_code == 401
    viewer, ba = TestClient(app), TestClient(app)
    viewer.post("/api/login", json={"username": "xem", "password": "matkhau-dai"})
    ba.post("/api/login", json={"username": "ba", "password": "matkhau-dai"})
    assert viewer.get("/api/pages").status_code == 200 and ask(viewer, "hạn mức")[-1]["type"] == "done"
    for method, path in (("post", "/api/build"), ("delete", "/api/documents/1"), ("get", "/api/gaps"), ("get", "/api/jobs"), ("get", "/api/users")):
        assert getattr(viewer, method)(path).status_code == 403, path
    assert ba.post("/api/build").status_code == 200 and ba.get("/api/users").status_code == 403
    # Hội thoại của người này không lộ sang người khác dù trùng mã
    assert client.app.state.db and not [e for e in ask(ba, "hạn mức") if e["type"] == "error"]
    uid = next(u["id"] for u in client.get("/api/users").json() if u["username"] == "xem")
    client.delete(f"/api/users/{uid}")
    assert viewer.get("/api/pages").status_code == 401


def test_login_is_rate_limited(app):
    c = TestClient(app)
    codes = [c.post("/api/login", json={"username": "admin", "password": "sai"}).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
