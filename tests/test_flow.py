import json

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.config import load_settings
from app.harness import Draft, Plan, PlannedPage, WikiBuilder
from app.ingest import save_document
from app.llm import LLMError, Truncated
from app.parsers import Block, Parsed
from app.qa import LISTING, Assistant, heading_patterns
from app.search import Search, fold, fuse
from tests.conftest import auth
from tests.fakes import DOAN, FakeEmbedder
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


def test_confluence_import(monkeypatch, make_app):
    for key, value in dict(CONFLUENCE_BASE_URL="https://x.atlassian.net", CONFLUENCE_EMAIL="a", CONFLUENCE_TOKEN="t").items():
        monkeypatch.setenv(key, value)
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={
        "id": "5", "title": "Tra soát thẻ", "body": {"storage": {"value": STORAGE}}, "_links": {"webui": "/x"}}))
    app = make_app(confluence_transport=transport)
    with TestClient(app, headers=auth()) as c:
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
    anonymous, viewer, ba = TestClient(app), TestClient(app, headers=auth("viewer")), TestClient(app, headers=auth("editor"))
    for path in ("/api/pages", "/api/documents/1/file", "/api/me"):
        assert anonymous.get(path).status_code == 401
    assert viewer.get("/api/me").json() == {"id": "id-viewer", "username": "viewer", "role": "viewer"}
    assert viewer.get("/api/pages").status_code == 200 and ask(viewer, "hạn mức")[-1]["type"] == "done"
    for method, path in (("post", "/api/build"), ("delete", "/api/documents/1"), ("get", "/api/gaps"), ("get", "/api/jobs")):
        assert getattr(viewer, method)(path).status_code == 403, path
    assert ba.post("/api/build").status_code == 200


def test_tokens_that_must_be_rejected(app):
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    c = TestClient(app)
    for case, status in ((dict(exp=1), 401), (dict(iss="http://evil/realms/wiki"), 401), (dict(azp="app-khac"), 401),
                         (dict(typ="ID"), 401), (dict(key=other_key), 401), (dict(role=None), 403)):
        assert c.get("/api/me", headers=auth(**case)).status_code == status, case
    assert c.get("/api/me", headers={"Authorization": "Bearer rac"}).status_code == 401


def test_history_is_private_to_each_user(client, upload, app, llm, tmp_path):
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    ask(client, "hạn mức bí mật")
    llm.calls.clear()
    ask(TestClient(app, headers=auth("viewer")), "hạn mức")  # trùng mã hội thoại
    assert all("bí mật" not in prompt for _, prompt in llm.calls)


def test_semantic_search_finds_synonyms_and_survives_outage(make_app, tmp_path):
    embedder = FakeEmbedder()
    app = make_app(embedder=embedder)
    with TestClient(app, headers=auth()) as c:
        with open(make_docx(tmp_path / "a.docx"), "rb") as f:
            c.post("/api/documents", files={"file": ("a.docx", f)})
        while app.state.worker.run_next():
            pass
        assert ask(c, "trần")[-1]["answered"]  # chữ "trần" không có trong tài liệu
        embedder.query = lambda _: 1 / 0
        assert ask(c, "hạn mức")[-1]["answered"]


def test_long_sources_are_split_not_cut(client, upload, llm, tmp_path):
    llm.max_chars = 150
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    drafts = [p for name, p in llm.calls if name == "Draft"]
    assert len(drafts) == 2 and all(p["status"] == "published" for p in pages(client).values())
    assert [e for e in ask(client, "hạn mức") if e["type"] == "done"]


def test_reset_rewrites_everything_but_manual_edits(client, upload, app, llm, tmp_path):
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    client.put("/api/pages/han-muc-chuyen-khoan", json={"body": "Bản của BA."})
    builder = WikiBuilder(app.state.db, llm, Search(app.state.db, None), load_settings())
    assert builder.reset() == 1
    assert list(pages(client)) == ["han-muc-chuyen-khoan"]
    builder.build()
    assert pages(client)["quy-trinh-nang-han-muc"]["status"] == "published"
    assert client.get("/api/pages/han-muc-chuyen-khoan").json()["body"] == "Bản của BA."


def test_model_without_links_is_not_shown_other_pages(client, upload, llm, tmp_path):
    llm.links = False
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    drafts = [prompt for name, prompt in llm.calls if name == "Draft"]
    assert drafts and not any("<trang_khac>" in prompt for prompt in drafts)


def test_strong_match_beats_weak_matches_in_both_lists():
    """Đứng đầu theo ngữ nghĩa phải thắng mục đứng giữa cả hai danh sách mà chỉ trùng vài từ phổ biến."""
    meaning = [(1, 1.0), *((i, 1.0) for i in [20, 21, 22, 23, 24, 10, 11, 12])]
    keywords = [(i, 0.15) for i in (10, 11, 12)]
    assert fuse([(1.0, keywords), (1.0, meaning)], 3)[0] == 1
    assert fuse([(1.0, [(7, 0.9)]), (1.0, [(8, 1.0), (9, 1.0), (7, 1.0)])], 3)[0] == 7  # khớp trọn mã


@pytest.mark.parametrize("setting, first", [("followup", 0), ("always", 1)])
def test_first_question_is_searched_as_is(make_app, llm, tmp_path, monkeypatch, setting, first):
    monkeypatch.setenv("EXPAND_QUESTIONS", setting)
    embedder = FakeEmbedder()
    app = make_app(embedder=embedder)

    def rewrites():
        return sum(name == "Queries" for name, _ in llm.calls)

    with TestClient(app, headers=auth()) as c:
        with open(make_docx(tmp_path / "a.docx"), "rb") as f:
            c.post("/api/documents", files={"file": ("a.docx", f)})
        while app.state.worker.run_next():
            pass
        assert ask(c, "hạn mức chuyển khoản")[-1]["answered"] and rewrites() == first
        ask(c, "còn gói nâng cao thì sao")  # câu tiếp phải viết lại theo hội thoại
        assert rewrites() == first + 1
        embedder.query = lambda _: 1 / 0
        ask(c, "xyzzy", "cuoc-hoi-2")  # không tìm thấy gì thì viết lại rồi tìm thêm một lần, không lặp mãi
        assert rewrites() == first + 2


def test_small_model_cannot_dump_documents_into_an_unrelated_page(client, upload, llm, tmp_path):
    """Qwen từng xếp mọi đoạn của 18 tài liệu vào cả hai trang có sẵn."""
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    llm.small, real = True, llm.structured

    def dump(system, prompt, schema, effort):
        if schema is not Plan:
            return real(system, prompt, schema, effort)
        ids = [int(i) for i, _, _ in DOAN.findall(prompt)]
        assert len({h.split(" > ")[0] for _, h, _ in DOAN.findall(prompt)}) == 1  # mỗi lần chỉ một tài liệu
        return Plan(skipped=[], pages=[PlannedPage(slug=s, title=t, category="Quy định", summary="x", chunk_ids=ids) for s, t in (
            ("han-muc-chuyen-khoan", "Hạn mức chuyển khoản"), ("quy-trinh-nang-han-muc", "Quy trình nâng hạn mức"))])
    llm.structured = dump
    upload(make_pdf(tmp_path / "Tiền gửi.pdf"))
    upload(make_docx(tmp_path / "Hạn mức chuyển khoản 2.docx"))
    client.work()
    found = pages(client)
    assert set(found) == {"han-muc-chuyen-khoan", "quy-trinh-nang-han-muc", "tien-gui"}
    titles = {s["title"] for s in client.get("/api/pages/han-muc-chuyen-khoan").json()["sources"]}
    assert titles == {"a", "Hạn mức chuyển khoản 2"}  # cùng chủ đề thì vẫn gộp
    assert {s["title"] for s in client.get("/api/pages/quy-trinh-nang-han-muc").json()["sources"]} == {"a"}


def test_text_the_model_leaves_out_is_quoted_in_the_page(client, upload, llm, tmp_path):
    real = llm.structured
    llm.structured = lambda s, p, schema, e: Draft(body="") if schema is Draft else real(s, p, schema, e)
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    page = client.get("/api/pages/han-muc-chuyen-khoan").json()
    assert page["status"] == "published" and "500.000.000" in page["body"]
    assert "chép nguyên văn" in client.get("/api/jobs").json()[0]["log"]


def test_cut_off_draft_is_written_again_in_halves(client, upload, llm, tmp_path):
    real, sizes = llm.structured, []

    def limited(system, prompt, schema, effort):
        count = len(DOAN.findall(prompt))
        if schema is Draft:
            sizes.append(count)
            if count > 1:
                raise Truncated("dài")
        if schema is Plan:
            return Plan(skipped=[], pages=[PlannedPage(slug="mot-trang", title="Một trang", category="Quy định", summary="x",
                                                       chunk_ids=[int(i) for i, _, _ in DOAN.findall(prompt)])])
        return real(system, prompt, schema, effort)
    llm.structured = limited
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    assert sizes[0] > 1 and sizes[-1] == 1
    assert client.get("/api/pages/mot-trang").json()["status"] == "published"


def test_empty_portal_says_so_without_calling_the_model(client, llm):
    events = ask(client, "các bước duyệt đơn là gì")
    assert "chưa có tài liệu nào" in events[0]["text"] and not events[-1]["answered"] and not llm.calls


def test_steps_and_numbered_sections_reach_the_model_whole_and_in_order(make_app, llm, tmp_path):
    """Bảng quy trình bị cắt nhiều đoạn: hỏi các bước phải đưa đủ và đúng thứ tự; hỏi "4.4" phải có đúng mục 4.4."""
    app = make_app(embedder=FakeEmbedder())
    llm.max_chunks = 3
    steps = [["STT", "Bước", "Mô tả"]] + [[str(i), f"Bước số {i} duyệt đơn", "hệ thống xử lý hồ sơ " * 25] for i in range(1, 19)]
    blocks = [Block("heading", "Quy trình duyệt đơn", level=1), Block("table", rows=steps),
              Block("table", rows=[["", ""], ["Từ chối", "Bỏ"]], caption="4.4 .Gọi khách"),
              Block("table", rows=[["", ""], ["Từ chối", "Thêm mới"]], caption="4.4.b Phê duyệt"),
              Block("table", rows=[["", ""], ["Từ chối", "Khác"]], caption="4.4.1 Tính lại")]
    with TestClient(app, headers=auth()):
        save_document(app.state.db, Parsed("BRD", blocks), source_type="confluence", source_ref="1", user="ba")
        search = Search(app.state.db, FakeEmbedder())
        search.index_missing()
        assistant = Assistant(app.state.db, llm, search, load_settings())
        _, refs = assistant.retrieve(["các bước hệ thống xử lý hồ sơ là gì"])
        with app.state.db.connect() as con:
            rows = con.execute("SELECT id, ord, heading FROM chunks ORDER BY ord").fetchall()
        table = [r["id"] for r in rows if r["heading"] == "BRD > Quy trình duyệt đơn"]
        assert len(table) > 3 and [i["id"] for i in refs if i["id"] in table] == table
        _, refs = assistant.retrieve(["bước 4.4.b khác gì bước 4.4"])
        headings = [i["heading"].split(" > ")[-1] for i in refs]
        assert {"4.4 .Gọi khách", "4.4.b Phê duyệt"} <= set(headings) and len(refs) == 3


def test_section_numbers_and_listing_questions_are_recognised():
    assert len(heading_patterns("so sánh 4.4 và 4.4.b, 2.1.3?")) == 3
    assert not heading_patterns("phí 1.500 đồng, 4,8% hay 5.5% hoặc 2.000.000")
    assert all(LISTING.search(fold(q)) for q in ("các step trong UW process là gì ?", "Liệt kê điều kiện", "quy trình có mấy bước"))
    assert not LISTING.search(fold("bước 4.4 làm gì"))
