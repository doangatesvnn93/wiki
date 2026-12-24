"""BRD dạng yêu cầu thay đổi: tách nguyên văn, tìm chỗ, duyệt, áp dụng, hẹn ngày."""
from datetime import date

import docx
import pytest

from app.changes import (Decision, Found, FoundChanges, apply_changes, effective_date, extract, fit, locate, looks_like_changes,
                         places, read_lines)
from app.llm import LLMError
from app.parsers import Block, ParseError
from app.versions import flatten, outline
from tests.test_versions import chunks, doc, update, write  # noqa: F401 (update là fixture)

BASE = doc("# 1. Mở tài khoản", "Bước 1: Khách chụp giấy tờ.", "Bước 2: Khách nhập OTP, hệ thống ghi log.", "Bước 3: Duyệt trong 3 ngày.",
           "# 2. Đóng tài khoản", "Bước 1: Khách gửi yêu cầu.", "Bước 2: Giao dịch viên gọi điện xác nhận.") + [
    Block("table", rows=[["Bước", "Nội dung", "Vai trò"], ["1", "Kiểm tra số dư", "GDV"], ["2", "In giấy xác nhận", "GDV"]])]


class Model:
    max_chars = 200_000

    def __init__(self, *found):
        self.found = found

    def structured(self, system, prompt, schema, effort):
        self.prompt = prompt
        return FoundChanges(changes=[Found(**{"step": "", "kind": "replace", "current": [], "new": [], "current_part": "",
                                              "new_part": "", **f}) for f in self.found])


def change(current, text, step="", kind="replace", context=""):
    return {"id": 1, "step": step, "kind": kind, "current": current, "text": text, "context": context}


def test_text_is_always_taken_from_the_file():
    blocks = doc("Bước 2 hiện trạng: Khách nhập OTP.", "Sẽ sửa thành: Xác thực khuôn mặt.", "Đổi thời hạn từ 3 ngày thành 1 ngày.", "Người ký: An")
    changes, unused = extract(Model({"step": "Bước 2", "current": [1], "new": [2], "current_part": "Khách nhập OTP."},
                                    {"current": [3], "new": [3], "current_part": "3 ngày", "new_part": "1  ngày"}), blocks, "low")
    assert [(c["current"], c["text"]) for c in changes] == [("Khách nhập OTP.", "Xác thực khuôn mặt."), ("3 ngày", "1 ngày")]
    assert unused == ["Người ký: An"]


def test_invented_words_and_line_numbers_are_dropped():
    blocks = doc("Hiện trạng: nhập OTP.", "Sửa thành: quét khuôn mặt.", "Bước 3 cũng đổi thành 5 ngày.")
    changes, unused = extract(Model({"current": [1], "new": [2], "new_part": "quét vân tay"}, {"current": [1], "new": [99]}), blocks, "low")
    assert [c["text"] for c in changes] == ["quét khuôn mặt."]  # không khớp nguyên văn thì lấy cả dòng
    assert unused == ["Bước 3 cũng đổi thành 5 ngày."]          # thay đổi bị sót phải hiện ra cho BA


def test_effective_date_is_not_a_change():
    blocks = doc("# Mở thẻ", "Áp dụng từ 01/03/2027.", "Đổi ngày chốt phí, áp dụng từ 05/01/2026 sửa thành áp dụng từ 01/03/2027.")
    model = Model({"new": [2], "new_part": "01/03/2027"}, {"new": [2]}, {"current": [1], "new": [2]},
                  {"current": [2], "new": [2], "current_part": "01/03/2027", "new_part": "01/03/2027"},  # Qwen thật trả về như vậy
                  {"current": [3], "new": [3], "current_part": "05/01/2026", "new_part": "01/03/2027"})
    changes, unused = extract(model, blocks, "low")
    assert [(c["current"], c["text"]) for c in changes] == [("05/01/2026", "01/03/2027")]
    assert unused == ["Áp dụng từ 01/03/2027."]  # vẫn báo cho BA


def test_table_cells_keep_their_column_and_long_files_are_split():
    table = [Block("table", rows=[["Bước", "Hiện trạng", "Sửa thành"], ["2", "Nhập OTP", "Quét mặt"]])]
    model = Model({"current": [5], "new": [6]})
    changes, _ = extract(model, table, "low")
    assert "(cột Hiện trạng) Nhập OTP" in model.prompt and (changes[0]["current"], changes[0]["text"]) == ("Nhập OTP", "Quét mặt")
    model = Model()
    model.max_chars = 400
    _, unused = extract(model, doc(*[f"Dòng số {i} có nội dung" for i in range(40)]), "low")
    assert len(unused) == 40 and "chia làm" in model.prompt and len(model.prompt) < 600


@pytest.mark.parametrize("old, current, new, expected", [
    ("Bước 2: Khách nhập OTP, hệ thống ghi log.", "nhập OTP", "quét khuôn mặt.", "Bước 2: Khách quét khuôn mặt, hệ thống ghi log."),
    ("Bước 2: Khách nhập OTP, hệ thống ghi log.", "Khách nhập OTP.", "Bước 2: Khách quét khuôn mặt.", "Bước 2: Khách quét khuôn mặt, hệ thống ghi log."),
    ("Bước 2: Khách nhập OTP.", "nhập OTP", "Khách quét khuôn mặt.", "Bước 2: Khách quét khuôn mặt."),
    ("- Duyệt trong 3 ngày", "3 ngày", "1 ngày", "- Duyệt trong 1 ngày"),
    ("- Duyệt trong 13 ngày", "3 ngày", "1 ngày", "- 1 ngày"),
    ("Bước 3: Duyệt trong ba ngày làm việc", "Duyệt 3 ngày", "Duyệt tự động", "Bước 3: Duyệt tự động"),
])
def test_fit_keeps_what_the_file_does_not_mention(old, current, new, expected):
    assert fit(change(current, new), old) == expected


def find(c):
    spots = places(outline(BASE))
    found = locate(c, spots)
    return [spots[t["start"]].text for t in found["targets"]], found["sure"]


def test_locate_uses_current_state_step_and_section():
    assert find(change("Khách nhập OTP", "x", "Bước 2")) == (find(change("Khách nhập OTP", "x", "Bước 2"))[0], True)
    assert find(change("Khách nhập OTP", "x", "Bước 2"))[0][0].startswith("Bước 2: Khách nhập OTP")
    assert find(change("In giấy xác nhận", "x"))[0][0] == "In giấy xác nhận"
    texts, sure = find(change("", "x", "Bước 2", context="Đóng tài khoản"))  # file không nêu hiện trạng
    assert texts[0].startswith("Bước 2: Giao dịch viên") or texts[0] == "2" or not sure
    assert not sure
    assert not find(change("Khách ký hợp đồng giấy tại quầy", "x", "Bước 2"))[1]  # hiện trạng không có trong BRD gốc
    texts, _ = find(change("", "Bước 4: Gửi thông báo.", "Bước 4", "add", "Mở tài khoản"))
    assert texts[0].startswith("Bước 3")


def run(*decisions):
    spots = places(outline(BASE))
    index = {p.text: p.index for p in spots}
    made = [Decision(id=i, status="approve", kind=k, start=index[t], end=index[t], text=x) for i, (k, t, x) in enumerate(decisions)]
    return flatten(apply_changes(BASE, made))


def test_apply_touches_only_approved_places():
    out = run(("replace", "Bước 3: Duyệt trong 3 ngày.", "Bước 3: Duyệt tự động."), ("add", "Bước 3: Duyệt trong 3 ngày.", "Bước 4: Gửi SMS."),
              ("replace", "In giấy xác nhận", "Gửi email"), ("remove", "Kiểm tra số dư", None))
    assert [b.text for b in out[:6]] == [b.text for b in BASE[:3]] + ["Bước 3: Duyệt tự động.", "Bước 4: Gửi SMS.", "2. Đóng tài khoản"]
    assert out[-1].rows == [["Bước", "Nội dung", "Vai trò"], ["2", "Gửi email", "GDV"]]
    assert flatten(apply_changes(BASE, [Decision(id=1, kind="remove", start=1, end=1)])) == BASE  # chưa duyệt thì không đổi gì


def test_apply_removes_whole_section_and_rejects_conflicts():
    assert [b.text for b in run(("remove", "2. Đóng tài khoản", None))] == [b.text for b in BASE[:4]]
    with pytest.raises(ParseError, match="cùng sửa một chỗ"):
        run(("replace", "Kiểm tra số dư", "a"), ("replace", "Kiểm tra số dư", "b"))
    with pytest.raises(ParseError, match="vừa bị xoá"):
        run(("remove", "2. Đóng tài khoản", None), ("replace", "Kiểm tra số dư", "b"))
    with pytest.raises(ParseError, match="đang trống"):
        run(("replace", "Kiểm tra số dư", " "))


def test_multiline_pdf_block_keeps_its_other_lines():
    base = [Block("text", "Dòng một\nDòng hai\nDòng ba", page=3)]
    out = flatten(apply_changes(base, [Decision(id=1, status="approve", kind="replace", start=1, end=1, text="Mới"),
                                       Decision(id=2, status="approve", kind="add", start=2, end=2, text="Thêm")]))
    assert [b.text for b in out] == ["Dòng một\nMới\nDòng ba\nThêm"]


def test_dates_and_kind_of_file_are_recognised():
    assert effective_date(doc("Ngày hiệu lực dự kiến: 01/02/2027")) == date(2027, 2, 1)
    assert effective_date(doc("Ngày lập 01/02/2027. Áp dụng từ ngày 31/02/2027")) is None
    assert looks_like_changes(doc("Bước 2 hiện trạng như này", "Sẽ sửa thành như kia")) and not looks_like_changes(BASE)
    assert [l.text for l in read_lines(doc("Hiện trạng: A. Sửa thành: B."))] == ["Hiện trạng: A.", "Sửa thành: B."]


# --- Qua API ---

@pytest.fixture
def request_(client, upload, update, tmp_path):  # noqa: F811
    """BRD gốc và file yêu cầu thay đổi đã được đọc xong."""
    doc_id = upload(write(tmp_path / "BRD.docx", "# 1. Mở thẻ", "Bước 1: Khách chọn thẻ.", "Bước 2: Khách nhập OTP.",
                          "# 2. Khoá thẻ", "Bước 1: Khách gọi tổng đài.")).json()["id"]
    client.work()

    def make(*lines):
        cr = write(tmp_path / "CR.docx", *(lines or ("Bước 2", "Hiện trạng: Khách nhập OTP.", "Sửa thành: Khách quét khuôn mặt.", "Liên hệ: phòng thẻ")))
        assert update(doc_id, cr, "preview").json()["suggested"] == "changes"
        cid = update(doc_id, cr, "changes").json()["id"]
        client.work()
        return doc_id, f"/api/changes/{cid}"
    return make


def decide(client, url, status="approve", day=None, **fields):
    seen = client.get(url).json()
    return client.put(url, json={"effective_date": day, "decisions": [{**d, "status": status, **fields} for d in seen["decisions"]]})


def test_review_then_apply(client, request_):
    doc_id, url = request_()
    seen = client.get(url).json()
    assert seen["status"] == "ready" and seen["changes"][0]["sure"] and seen["unused"] == ["Bước 2", "Liên hệ: phòng thẻ"]
    assert seen["decisions"][0]["text"] == "Bước 2: Khách quét khuôn mặt." and seen["preview"]["changes"] == []
    assert "chưa duyệt" in client.post(f"{url}/apply").json()["detail"]
    assert "Chưa có thay đổi" in (decide(client, url, "skip"), client.post(f"{url}/apply"))[1].json()["detail"]
    before = chunks(client, doc_id)
    assert decide(client, url).json()["preview"]["changed"] == 1
    assert chunks(client, doc_id) == before
    r = client.post(f"{url}/apply").json()
    after = chunks(client, doc_id)
    assert r["version"] == 2 and r["job"] and not r["scheduled"]
    assert after["Bước 1: Khách gọi tổng đài."] == before["Bước 1: Khách gọi tổng đài."]
    assert "OTP" not in " ".join(after) and any("quét khuôn mặt" in t for t in after)
    assert client.get(f"/api/documents/{doc_id}/versions").json()[0]["action"] == "change"
    assert client.get(f"/api/documents/{doc_id}/changes").json() == []
    assert client.post(f"{url}/apply").status_code == 422


def test_future_change_waits_for_its_day(client, request_, app):
    doc_id, url = request_()
    decide(client, url, day="2999-01-01")
    assert client.post(f"{url}/apply").json() == {"scheduled": True}
    client.work()
    assert client.get(f"/api/documents/{doc_id}").json()["version"] == 1
    assert client.get(f"/api/documents/{doc_id}/changes").json()[0]["status"] == "scheduled"
    with app.state.db.connect() as con:
        con.execute("UPDATE change_requests SET effective_date='2020-01-01'")
    client.work()
    assert client.get(f"/api/documents/{doc_id}").json()["version"] == 2
    assert client.get(url).json()["status"] == "applied"


def test_due_change_is_not_forced_onto_a_newer_document(client, request_, update, app, tmp_path):  # noqa: F811
    doc_id, url = request_()
    decide(client, url, day="2999-01-01")
    client.post(f"{url}/apply")
    update(doc_id, write(tmp_path / "v2.docx", "# 1. Mở thẻ", "Bước 1: Mới.", "Bước 1b: Mới.", "Bước 2: Khách nhập OTP."), mode="overwrite", base_version=1)
    with app.state.db.connect() as con:
        con.execute("UPDATE change_requests SET effective_date='2020-01-01'")
    client.work()
    seen = client.get(url).json()
    assert seen["status"] == "ready" and seen["stale"] and "Tới ngày hiệu lực" in seen["error"]
    assert client.get(f"/api/documents/{doc_id}").json()["version"] == 2
    assert client.post(f"{url}/apply").status_code == 422
    seen = client.post(f"{url}/relocate").json()
    assert not seen["stale"] and seen["decisions"][0]["status"] == "pending"
    decide(client, url)
    assert client.post(f"{url}/apply").json()["version"] == 3


def test_ba_can_move_edit_and_add_changes(client, request_):
    _, url = request_()
    seen = client.get(url).json()
    other = next(p["index"] for p in seen["places"] if "tổng đài" in p["text"])
    moved = decide(client, url, start=other, end=other, text=None).json()
    assert moved["decisions"][0]["text"] == "Bước 1: Khách quét khuôn mặt."
    extra = {"id": 1000, "status": "approve", "kind": "add", "start": other, "end": other, "text": "Bước 2: Khoá ngay."}
    added = client.put(url, json={"decisions": [*seen["decisions"], extra]}).json()
    assert ["+", "Bước 2: Khoá ngay."] in added["preview"]["changes"][0]["lines"]
    assert client.put(url, json={"decisions": []}).status_code == 422
    assert client.put(url, json={"decisions": [{**seen["decisions"][0], "start": 0, "end": 999}]}).status_code == 422


def test_llm_failure_is_shown_and_can_be_retried(client, request_, llm, monkeypatch):
    def broken(*_):
        raise LLMError("Ollama chưa chạy.")
    monkeypatch.setattr(llm, "_changes", broken)
    _, url = request_()
    assert (client.get(url).json()["status"], client.get(url).json()["error"]) == ("failed", "Ollama chưa chạy.")
    monkeypatch.undo()
    client.post(f"{url}/retry")
    client.work()
    assert client.get(url).json()["status"] == "ready"


def test_cancel_and_permissions(client, request_):
    from tests.conftest import auth
    doc_id, url = request_()
    decide(client, url, day="2999-01-01")
    client.post(f"{url}/apply")
    assert client.post(f"{url}/back").json()["status"] == "ready"
    assert client.post(f"{url}/back").json()["status"] == "cancelled"
    assert client.post(f"{url}/back").status_code == 422
    for method, path in (("GET", url), ("PUT", url), ("POST", f"{url}/apply"), ("GET", f"/api/documents/{doc_id}/changes")):
        assert client.request(method, path, json={"decisions": []}, headers=auth("viewer")).status_code == 403
    assert client.delete(f"/api/documents/{doc_id}").status_code == 200
    assert client.get(url).status_code == 404
