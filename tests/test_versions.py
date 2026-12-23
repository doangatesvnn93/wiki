"""Cập nhật phiên bản: ghi đè, gộp, xem trước, khôi phục."""
import io
import json
import unicodedata

import docx
import psycopg
import pytest

from app.db import MIGRATIONS, Database
from app.ingest import get_version, parse_file
from app.parsers import Block, ParseError
from app.versions import Choice, compare, flatten, looks_partial, merge, outline, to_docx
from tests.conftest import auth
from tests.samples import make_docx, make_pdf


def doc(*items) -> list[Block]:
    """("# Tiêu đề", "chữ", ...) -> Block."""
    return [Block("heading", i.lstrip("# "), level=len(i) - len(i.lstrip("#"))) if i.startswith("#") else Block("text", i)
            for i in items]


BASE = doc("Bìa BRD", "# 1. Hạn mức", "Tối đa 500 triệu.", "# 2. Chuyển khoản", "## 2.1 Mô tả", "Khách nhập số tiền.",
           "## 2.2 Biểu phí", "Phí 5.000.", "# 3. Tra soát", "## 3.1 Mô tả", "Khách gửi yêu cầu.", "# 4. Phụ trách", "Phòng thẻ.")


def run(patch, choices=None, remove=()):
    base = outline(BASE)
    merged = merge(base, outline(patch), {k: Choice(**v) for k, v in (choices or {}).items()}, list(remove))
    text = [b.text for b in flatten(merged["root"])]
    return merged, text, compare(base, merged["root"], by_index=True)


def test_merge_replaces_mentioned_sections_and_keeps_the_rest():
    merged, text, diff = run(doc("# 1. Hạn mức", "Tối đa 700 triệu.", "# 2. Chuyển khoản", "## 2.2 Biểu phí", "Miễn phí."))
    assert merged["unresolved"] == []
    assert text == [b.text.replace("Tối đa 500", "Tối đa 700").replace("Phí 5.000", "Miễn phí") for b in BASE]
    assert (diff["changed"], diff["added"], diff["removed"]) == (2, 0, 0)


def test_merge_ignores_renumbering_and_keeps_old_number():
    _, text, diff = run(doc("# 9. Phụ trách", "Phòng số."))
    assert text[-2:] == ["4. Phụ trách", "Phòng số."] and diff["changed"] == 1


def test_merge_never_guesses_a_common_name_under_another_parent():
    """"Mô tả" của chức năng mới không được đè lên "Mô tả" của chức năng cũ."""
    patch = doc("# 5. Hoàn tiền", "Chức năng mới.", "## 5.1 Mô tả", "Hoàn trong 3 ngày.")
    merged, text, _ = run(patch)
    assert merged["unresolved"] == [2] and "Hoàn trong 3 ngày." not in text
    merged, text, diff = run(patch, {2: {"action": "add"}})
    assert text == [b.text for b in BASE] + ["5. Hoàn tiền", "Chức năng mới.", "5.1 Mô tả", "Hoàn trong 3 ngày."]
    assert diff["added"] == 2 and diff["changed"] == 0


def test_merge_asks_when_heading_was_reworded():
    patch = doc("# 2. Chuyển khoản", "## 2.2 Biểu phí mới", "Miễn phí.")
    merged, _, _ = run(patch)
    item = merged["items"][0]
    assert merged["unresolved"] == [2] and item["candidates"][0] == 4
    _, text, diff = run(patch, {2: {"action": "replace", "target": 4}})
    assert "Miễn phí." in text and "Phí 5.000." not in text and diff["changed"] == 1
    _, text, _ = run(patch, {2: {"action": "append", "target": 4}})
    assert text[text.index("Phí 5.000.") + 1] == "Miễn phí."
    assert run(patch, {2: {"action": "replace"}})[0]["unresolved"] == [2]  # chưa chọn thay mục nào
    _, text, diff = run(patch, {2: {"action": "skip"}})
    assert text == [b.text for b in BASE] and not diff["changes"]


def test_merge_places_new_section_next_to_its_sibling():
    merged, text, _ = run(doc("# 2. Chuyển khoản", "## 2.1 Mô tả", "Khách nhập số tiền.", "## 2.1a Xác thực giao dịch OTP", "Dùng OTP."),
                          {3: {"action": "add"}})
    assert text[text.index("Khách nhập số tiền.") + 1] == "2.1a Xác thực giao dịch OTP"
    assert merged["items"][0]["location"] == "Sau mục “2.1 Mô tả”"


def test_merge_orders_new_sections_by_number_when_patch_is_out_of_order():
    _, text, _ = run(doc("# 4. Phụ trách", "Phòng số.", "# 1. Hạn mức", "Mới.", "# 5. Hoàn tiền", "3 ngày."))
    assert text[-2:] == ["5. Hoàn tiền", "3 ngày."]


def test_merge_does_not_touch_the_characters_of_old_headings():
    """Tiêu đề gõ bằng dấu tổ hợp phải giữ nguyên, nếu không mọi đoạn bên dưới bị tính là mới."""
    old = unicodedata.normalize("NFD", "1. Hạn mức")
    merged = merge(outline([Block("heading", old, level=1), Block("text", "a")]), outline(doc("# 1. Hạn mức", "b")), {}, [])
    assert [b.text for b in flatten(merged["root"])] == [old, "b"]


def test_merge_cover_text_and_files_without_headings_are_asked():
    merged, text, _ = run(doc("Phiếu sửa đổi số 1"))
    assert merged["unresolved"] == [0] and text == [b.text for b in BASE]
    _, text, _ = run(doc("Phòng thẻ và phòng số."), {0: {"action": "replace", "target": 7}})
    assert text[-2:] == ["4. Phụ trách", "Phòng thẻ và phòng số."]


def test_merge_removes_only_chosen_sections_and_rejects_conflicts():
    _, text, diff = run(doc("# 1. Hạn mức", "Mới."), remove=[5])
    assert "3. Tra soát" not in text and "Khách gửi yêu cầu." not in text and diff["removed"] == 2
    with pytest.raises(ParseError, match="vừa được chọn để xoá"):
        run(doc("# 1. Hạn mức", "Mới."), remove=[1])
    with pytest.raises(ParseError, match="vừa được chọn để xoá"):
        run(doc("# 1. Hạn mức", "Mới."), {1: {"action": "append", "target": 1}}, remove=[1])
    with pytest.raises(ParseError, match="hai mục cùng thay"):
        run(doc("# 1. Hạn mức", "A", "# 8. Khác hẳn", "B"), {2: {"action": "replace", "target": 1}})
    with pytest.raises(ParseError, match="không có trong bản đang dùng"):
        run(doc("# 8. Khác hẳn", "B"), {1: {"action": "replace", "target": 99}})


def test_empty_heading_in_patch_does_not_clear_old_text():
    merged, text, diff = run(doc("# 1. Hạn mức", "# 4. Phụ trách", "Phòng số."))
    assert "Tối đa 500 triệu." in text and diff["changed"] == 1
    assert "giữ nguyên" in merged["items"][0]["fixed"]


def test_partial_file_is_recognised():
    assert looks_partial(outline(BASE), outline(doc("# 1. Hạn mức", "x")))
    assert not looks_partial(outline(BASE), outline(BASE[:-2]))


def test_exported_docx_reads_back_the_same(tmp_path):
    _, parsed = parse_file(make_docx(tmp_path / "a.docx"), "a.docx")
    out = tmp_path / "b.docx"
    out.write_bytes(to_docx("a", parsed.blocks + doc("ký tự lạ \x0b")))
    again = parse_file(out, "a.docx")[1].blocks
    assert again[:-1] == parsed.blocks and again[-1].text == "ký tự lạ"


# --- Qua API ---

def write(path, *items):
    d = docx.Document()
    for b in doc(*items):
        d.add_heading(b.text, b.level) if b.kind == "heading" else d.add_paragraph(b.text)
    d.save(path)
    return path


@pytest.fixture
def update(client):
    def post(doc_id, path, action="versions", **options):
        with open(path, "rb") as f:
            return client.post(f"/api/documents/{doc_id}/{action}", files={"file": (path.name, f)}, data={"options": json.dumps(options)})
    return post


def chunks(client, doc_id):
    return {c["text"]: c["id"] for c in client.get(f"/api/documents/{doc_id}").json()["chunks"]}


def test_overwrite_with_another_file_name(client, upload, update, tmp_path):
    doc_id = upload(make_docx(tmp_path / "BRD_v1.docx")).json()["id"]
    client.work()
    before = chunks(client, doc_id)
    new = make_docx(tmp_path / "BRD_v2.docx", limit="700.000.000")
    seen = update(doc_id, new, "preview").json()
    assert (seen["mode"], seen["changed"], seen["added"], seen["removed"]) == ("overwrite", 1, 0, 0)
    assert not seen["identical"] and update(doc_id, tmp_path / "BRD_v1.docx", "preview").json()["identical"]
    assert chunks(client, doc_id) == before  # xem trước không ghi gì
    assert client.get(f"/api/documents/{doc_id}").json()["version"] == 1

    r = update(doc_id, new, mode="overwrite", base_version=1).json()
    assert (r["version"], r["added"], r["removed"]) == (2, 1, 1) and r["job"]
    after = chunks(client, doc_id)
    assert len(set(before.values()) & set(after.values())) == len(before) - 1  # đoạn không đổi giữ id
    assert len(client.get("/api/documents").json()) == 1
    assert client.get(f"/api/documents/{doc_id}/file").content == new.read_bytes()
    assert "bản 2 của “BRD_v1”" in upload(new).json()["detail"]  # không tạo tài liệu thứ hai
    assert update(doc_id, new, mode="overwrite", base_version=1).status_code == 422  # người khác đã cập nhật


def test_merge_export_guard_and_restore(client, upload, update, tmp_path):
    brd = make_docx(tmp_path / "BRD.docx")
    doc_id = upload(brd).json()["id"]
    before = chunks(client, doc_id)
    patch = write(tmp_path / "CR.docx", "Phiếu sửa đổi", "# 2. Quy trình nâng hạn mức", "Duyệt tự động.", "# 3. Tra soát", "Trong 5 ngày.")
    seen = update(doc_id, patch, "preview", mode="merge").json()
    assert seen["unresolved"] == [0]
    assert update(doc_id, patch, mode="merge", base_version=1).status_code == 422  # còn mục chưa chọn
    r = update(doc_id, patch, mode="merge", base_version=1, choices={0: {"action": "skip"}}).json()
    after = chunks(client, doc_id)
    assert r["version"] == 2 and "Duyệt tự động." in after and "Trong 5 ngày." in after
    assert set(before.items()) & set(after.items())  # mục không nhắc tới giữ nguyên đoạn

    merged = client.get(f"/api/documents/{doc_id}/file").content
    text = [p.text for p in docx.Document(io.BytesIO(merged)).paragraphs]
    assert "Duyệt tự động." in text and "1. Hạn mức chuyển khoản" in text
    assert client.get(f"/api/documents/{doc_id}/versions/2/file?uploaded=true").content == patch.read_bytes()
    assert "đã gộp" in upload(brd).json()["detail"]  # tải lại file gốc không được xoá mất phần gộp

    assert client.get(f"/api/documents/{doc_id}/versions/1/changes").json()["changed"] == 1
    assert client.post(f"/api/documents/{doc_id}/versions/1/restore", json={"base_version": 2}).json()["version"] == 3
    assert set(chunks(client, doc_id)) == set(before)
    assert [(v["version"], v["action"]) for v in client.get(f"/api/documents/{doc_id}/versions").json()] == [
        (3, "restore"), (2, "merge"), (1, "upload")]


def test_changed_source_is_not_answered_from_old_page(client, upload, update, app, tmp_path):
    doc_id = upload(make_docx(tmp_path / "BRD.docx")).json()["id"]
    client.work()

    def kinds():
        lines = client.post("/api/ask", json={"question": "hạn mức gói nâng cao", "conversation": "12345678"}).text.splitlines()
        return {e["source"] for e in map(json.loads, lines) if e["type"] == "cite"}, "\n".join(lines)
    update(doc_id, make_docx(tmp_path / "v2.docx", limit="700.000.000"), mode="overwrite", base_version=1)
    with app.state.db.connect() as con:
        assert con.execute("SELECT count(*) AS n FROM pages WHERE dirty").fetchone()["n"]
    sources, text = kinds()
    assert "chunk" in sources and "500.000.000" not in text


def test_versions_saved_before_history_are_read_from_the_file(client, upload, update, app, tmp_path):
    doc_id = upload(make_docx(tmp_path / "BRD.docx")).json()["id"]
    with app.state.db.connect() as con:
        con.execute("UPDATE document_versions SET blocks=NULL")
    seen = update(doc_id, make_pdf(tmp_path / "khac.pdf"), "preview", mode="overwrite").json()
    assert seen["removed"] and seen["added"]


def test_delete_removes_files_of_every_version(client, upload, update, app, tmp_path):
    doc_id = upload(make_docx(tmp_path / "BRD.docx")).json()["id"]
    update(doc_id, make_docx(tmp_path / "v2.docx", limit="7"), mode="overwrite", base_version=1)
    files = tmp_path / "data" / "uploads"
    assert len(list(files.iterdir())) == 2
    client.delete(f"/api/documents/{doc_id}")
    assert not list(files.iterdir())


def test_viewer_cannot_update_or_see_history(client, upload, tmp_path):
    url = f"/api/documents/{upload(make_docx(tmp_path / 'BRD.docx')).json()['id']}"
    viewer = auth("viewer")
    assert client.get(f"{url}/versions", headers=viewer).status_code == 403
    assert client.get(f"{url}/versions/1/file", headers=viewer).status_code == 403
    assert client.post(f"{url}/versions/1/restore", json={"base_version": 1}, headers=viewer).status_code == 403
    for action in ("preview", "versions"):
        assert client.post(f"{url}/{action}", files={"file": ("a.docx", b"x")}, headers=viewer).status_code == 403
    assert client.get("/api/documents/999/versions").status_code == 404


def test_migration_keeps_documents_that_already_exist(database, tmp_path):
    """Máy đang chạy đã có tài liệu từ trước khi có lịch sử phiên bản."""
    first = (MIGRATIONS / "001_init.sql").read_text()
    with psycopg.connect(database, autocommit=True) as con:
        con.execute(first)
        con.execute("CREATE TABLE schema_migrations (name text PRIMARY KEY); INSERT INTO schema_migrations VALUES ('001_init.sql')")
        con.execute("""INSERT INTO documents (title, source_type, source_ref, file_path, content_hash, version, uploaded_by)
                       VALUES ('BRD','docx','BRD.docx',%s,'x',3,'ba')""", (str(make_docx(tmp_path / "BRD.docx")),))
    db = Database(database)
    try:
        old = get_version(db, 1)
        assert old["version"] == 3 and old["parsed"].blocks
    finally:
        db.close()
