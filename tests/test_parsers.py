import httpx
import pytest

from app.chunking import MAX_CHARS, make_chunks
from app.config import load_settings
from app.ingest import parse_file
from app.parsers import Block, ParseError
from app.parsers.confluence import ConfluenceClient, ConfluencePage, parse_storage
from tests.samples import make_docx, make_pdf


def test_docx_reads_tables_tracked_changes_and_content_controls(tmp_path):
    kind, parsed = parse_file(make_docx(tmp_path / "a.docx"), "Quy định.docx")
    text = "\n".join(b.text for b in parsed.blocks)
    assert kind == "docx" and parsed.title == "Quy định"
    assert [b.text for b in parsed.blocks if b.kind == "heading"] == ["1. Hạn mức chuyển khoản", "2. Quy trình nâng hạn mức"]
    assert ["Nâng cao", "500.000.000"] in next(b.rows for b in parsed.blocks if b.kind == "table")
    assert "qua SMS và email" in text and "gọi điện" not in text
    assert "Áp dụng từ 01/03/2026." in text


def test_pdf_reads_headings_tables_and_drops_headers(tmp_path):
    _, parsed = parse_file(make_pdf(tmp_path / "a.pdf"), "a.pdf")
    headings = [(b.text, b.page) for b in parsed.blocks if b.kind == "heading"]
    assert headings[1] == ("Điều 2. Tất toán trước hạn", 2)
    assert [b.rows for b in parsed.blocks if b.kind == "table"] == [[["Dịch vụ", "Phí"], ["Sao kê", "20.000"]]]
    text = "\n".join(b.text for b in parsed.blocks)
    assert "QUY ĐỊNH TIỀN GỬI" not in text and "Trang 1" not in text and "Sao kê" not in text


@pytest.mark.parametrize("name,content,message", [
    ("a.doc", b"\xd0\xcf\x11\xe0", "đời cũ"), ("a.pdf", b"khong phai pdf", "Chỉ nhận"),
    ("a.docx", b"PK\x03\x04hong", "Không mở được"), ("a.exe", b"MZ", "Chỉ nhận")])
def test_bad_files_get_readable_errors(tmp_path, name, content, message):
    (tmp_path / name).write_bytes(content)
    with pytest.raises(ParseError, match=message):
        parse_file(tmp_path / name, name)


def test_scanned_pdf_is_rejected(tmp_path):
    with pytest.raises(ParseError, match="scan"):
        parse_file(make_pdf(tmp_path / "s.pdf", scanned=True), "s.pdf")


def test_long_tables_repeat_header_and_no_text_is_lost():
    rows = [["Mã", "Mô tả"]] + [[f"M{i}", "x" * 60] for i in range(200)]
    chunks = make_chunks("T", [Block("heading", "H", level=1), Block("table", rows=rows), Block("text", "từ " * 3000)])
    tables = [c for c in chunks if c.text.startswith("|")]
    assert len(tables) > 1 and all(c.text.startswith("| Mã | Mô tả |") for c in tables)
    assert all(any(f"| M{i} |" in c.text for c in tables) for i in range(200))
    assert sum(c.text.count("từ") for c in chunks) == 3000
    assert all(len(c.text) <= MAX_CHARS + 10 and c.heading == "T > H" for c in chunks)


def storage_blocks(html, find_page=lambda title, space: None):
    return parse_storage(ConfluencePage("1", "Trang", "", html), find_page).blocks


STORAGE = """<h1>Tra soát</h1><p>Thời hạn <strong>45</strong> ngày&nbsp;làm việc.</p>
<ul><li>Bước 1<ul><li>Chi tiết</li></ul></li><li>Bước 2</li></ul>
<ac:structured-macro ac:name="info"><ac:parameter ac:name="title">ẩn</ac:parameter><ac:rich-text-body><p>Lưu ý quan trọng</p></ac:rich-text-body></ac:structured-macro>
<table><tbody><tr><th>Loại</th><th>Hạn</th></tr><tr><td><p>Thẻ</p></td><td>60</td></tr></tbody></table><ac:image><ri:attachment ri:filename="a.png"/></ac:image>"""


def test_confluence_storage():
    parsed = parse_storage(ConfluencePage("1", "Trang", "", STORAGE))
    assert [b.kind for b in parsed.blocks] == ["heading", "text", "text", "text", "table"]
    assert parsed.blocks[1].text == "Thời hạn 45 ngày làm việc."
    assert parsed.blocks[2].text == "- Bước 1\n  - Chi tiết\n- Bước 2"
    assert parsed.blocks[3].text == "Lưu ý quan trọng"
    assert parsed.blocks[4].rows == [["Loại", "Hạn"], ["Thẻ", "60"]]
    assert "hình" in parsed.warnings[0]


def _client(monkeypatch, tmp_path, kind, base, handler, token="t"):
    for key, value in dict(DATA_DIR=tmp_path, CONFLUENCE_TYPE=kind, CONFLUENCE_BASE_URL=base,
                           CONFLUENCE_EMAIL="a@b.c", CONFLUENCE_TOKEN=token).items():
        monkeypatch.setenv(key, str(value))
    return ConfluenceClient(load_settings(), httpx.MockTransport(handler))


def test_confluence_cloud_tree_with_paging(monkeypatch, tmp_path):
    def handler(request):
        path, query = request.url.path, dict(request.url.params)
        assert request.headers["authorization"].startswith("Basic ")
        if path == "/wiki/api/v2/pages/1/children":
            if "cursor" in query:
                return httpx.Response(200, json={"results": [{"id": "3"}], "_links": {}})
            return httpx.Response(200, json={"results": [{"id": "2"}], "_links": {"next": "/wiki/api/v2/pages/1/children?cursor=x"}})
        if path.endswith("/children"):
            return httpx.Response(200, json={"results": [], "_links": {}})
        pid = path.rsplit("/", 1)[1]
        assert query == {"body-format": "storage"}
        return httpx.Response(200, json={"id": pid, "title": f"T{pid}", "body": {"storage": {"value": "<p>x</p>"}},
                                         "_links": {"webui": f"/spaces/A/pages/{pid}"}})
    client = _client(monkeypatch, tmp_path, "cloud", "https://x.atlassian.net", handler)
    pages = list(client.tree(client.resolve("https://x.atlassian.net/wiki/spaces/A/pages/1/Ten"), True))
    assert [p.id for p in pages] == ["1", "2", "3"]
    assert pages[0].url == "https://x.atlassian.net/wiki/spaces/A/pages/1"
    with pytest.raises(ParseError, match="phải thuộc"):
        client.resolve("https://evil.example/wiki/spaces/A/pages/1")


def test_confluence_server(monkeypatch, tmp_path):
    def handler(request):
        assert request.headers["authorization"] == "Bearer t"
        if request.url.path == "/ctx/rest/api/content":
            assert dict(request.url.params) == {"spaceKey": "NV", "title": "Tra soát"}
            return httpx.Response(200, json={"results": [{"id": "9"}]})
        return httpx.Response(200, json={"id": "9", "title": "Tra soát", "body": {"storage": {"value": "<p>x</p>"}}, "_links": {"webui": "/display/NV/x"}})
    client = _client(monkeypatch, tmp_path, "server", "https://wiki.local/ctx", handler)
    assert client.resolve("https://wiki.local/ctx/pages/viewpage.action?pageId=7") == "7"
    page_id = client.resolve("https://wiki.local/ctx/display/NV/Tra+so%C3%A1t")
    assert client.page(page_id).title == "Tra soát"


def test_confluence_dates_links_and_panels_are_kept():
    html = """<p>Hiệu lực: <time datetime="2027-02-01" />.</p>
    <p>Theo <a href="https://x.vn/a (1)">quy [định]</a>, <a href="javascript:alert(1)">bấm</a>.</p>
    <p><ac:link><ri:page ri:space-key="BRD" ri:content-title="QD-02 Hạn mức" /><ac:link-body>hạn mức</ac:link-body></ac:link></p>
    <p><ac:link><ri:page ri:content-title="Trang đã xoá" /><ac:link-body>xem đây</ac:link-body></ac:link></p>
    <p><ac:link><ri:page ri:content-title="Chỉ có tên" /></ac:link></p>
    <ac:adf-extension><ac:adf-node type="panel"><ac:adf-attribute key="panel-type">note</ac:adf-attribute>
    <ac:adf-content><p>Lưu ý</p></ac:adf-content></ac:adf-node><ac:adf-fallback><p>Lưu ý</p></ac:adf-fallback></ac:adf-extension>"""
    pages = {("QD-02 Hạn mức", "BRD"): "https://x.vn/wiki/spaces/BRD/pages/7"}
    assert [b.text for b in storage_blocks(html, lambda title, space: pages.get((title, space)))] == [
        "Hiệu lực: 01/02/2027.", "Theo [quy (định)](https://x.vn/a%20%281%29), bấm.", "[hạn mức](https://x.vn/wiki/spaces/BRD/pages/7)",
        "xem đây (trang “Trang đã xoá”)", "Chỉ có tên", "Lưu ý"]


def test_confluence_merged_cells_keep_their_columns():
    body = """<table><tbody><tr><th>Dịch vụ</th><th>Mức</th><th>Từ</th><th>Đến</th></tr>
    <tr><td rowspan="2">QR</td><td>1</td><td colspan="2">Không được</td></tr><tr><td>2</td><td>50</td><td>100</td></tr></tbody></table>"""
    assert storage_blocks(body)[0].rows == [["Dịch vụ", "Mức", "Từ", "Đến"], ["QR", "1", "Không được", "Không được"], ["QR", "2", "50", "100"]]
    header = """<table><tr><th rowspan="2">Sự kiện</th><th colspan="2">Kênh</th></tr><tr><th>SMS</th><th>Email</th></tr>
    <tr><td>OTP</td><td>Có</td><td>Không</td></tr></table>"""
    assert storage_blocks(header)[0].rows == [["Sự kiện", "Kênh - SMS", "Kênh - Email"], ["OTP", "Có", "Không"]]
    huge = '<table><tr><td rowspan="999999999" colspan="999999999">x</td></tr><tr><td colspan="abc">y</td></tr></table>'
    assert len(storage_blocks(huge)[0].rows) == 2


@pytest.mark.parametrize("kind, base", [("cloud", "https://x.atlassian.net"), ("server", "https://x.vn")])
def test_confluence_finds_linked_page_once(monkeypatch, tmp_path, kind, base):
    calls = []

    def handler(request):
        calls.append((request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/spaces"):
            return httpx.Response(200, json={"results": [{"id": 88}]})
        if request.url.params.get("title") != "Có":
            return httpx.Response(500)
        return httpx.Response(200, json={"results": [{"_links": {"webui": "/spaces/A/pages/7/Ten+dai"}}]})
    client = _client(monkeypatch, tmp_path, kind, base, handler)
    page = ConfluencePage("1", "T", "", "", "42")
    wanted = client.base + "/spaces/A/pages/7"
    assert [client.find_page("Có", "", page), client.find_page("Có", "", page), client.find_page("Hỏng", "", page)] == [wanted, wanted, None]
    assert len(calls) == 2 and "42" in calls[0][1].values()
    assert client.find_page("Có", "A", page) == wanted


def test_confluence_old_server_uses_password_and_every_kind_of_link(monkeypatch, tmp_path):
    def handler(request):
        assert request.headers["authorization"].startswith("Basic ")
        path, query = request.url.path, dict(request.url.params)
        if path == "/ctx/rest/api/space/NV":
            return httpx.Response(200, json={"homepage": {"id": 5}})
        if path == "/ctx/rest/api/content/5/child/page":
            if "start" in query:
                return httpx.Response(200, json={"results": [{"id": 7}], "_links": {}})
            return httpx.Response(200, json={"results": [{"id": 6}], "_links": {"next": "/ctx/rest/api/content/5/child/page?limit=100&start=100"}})
        return httpx.Response(200, json={"results": []})
    monkeypatch.setenv("CONFLUENCE_USERNAME", "u")
    monkeypatch.setenv("CONFLUENCE_PASSWORD", "p")
    client = _client(monkeypatch, tmp_path, "server", "https://wiki.local/ctx", handler, token="")
    for link in ("/display/NV", "/display/NV/", "/spaces/viewspace.action?key=NV", "/spaces/NV/overview"):
        assert client.resolve("https://wiki.local/ctx" + link) == "5", link
    assert client.resolve("https://wiki.local/ctx/x/FgGU") == str(int.from_bytes(bytes.fromhex("160194"), "little"))
    assert client.children("5") == ["6", "7"]
    with pytest.raises(ParseError, match="Không tìm thấy trang"):
        client.resolve("https://wiki.local/ctx/display/NV/Khong+co")


@pytest.mark.parametrize("response, message", [
    (httpx.Response(302, headers={"location": "https://sso.local"}), "SSO"), (httpx.Response(200, text="<html>"), "không trả về dữ liệu"),
    (httpx.Response(403, headers={"X-Seraph-LoginReason": "AUTHENTICATION_DENIED"}), "CAPTCHA"), (httpx.Response(401), "từ chối")])
def test_confluence_server_problems_are_explained(monkeypatch, tmp_path, response, message):
    client = _client(monkeypatch, tmp_path, "server", "https://wiki.local", lambda request: response)
    with pytest.raises(ParseError, match=message):
        client.page("1")


def test_confluence_macros_keep_text_or_are_reported():
    html = """<p>Trạng thái: <ac:structured-macro ac:name="status"><ac:parameter ac:name="title">Đã duyệt</ac:parameter></ac:structured-macro></p>
    <p>Xem <ac:link><ri:page ri:content-title="A" /><ac:plain-text-link-body><![CDATA[trang A]]></ac:plain-text-link-body></ac:link></p>
    <ac:structured-macro ac:name="toc" /><ac:structured-macro ac:name="drawio"><ac:parameter ac:name="diagramName">x</ac:parameter></ac:structured-macro>
    <ac:task-list><ac:task><ac:task-id>9</ac:task-id><ac:task-status>complete</ac:task-status><ac:task-body>Gửi hồ sơ</ac:task-body></ac:task></ac:task-list>"""
    parsed = parse_storage(ConfluencePage("1", "T", "", html))
    assert [b.text for b in parsed.blocks] == ["Trạng thái: Đã duyệt", "Xem trang A (trang “A”)", "[x] Gửi hồ sơ"]
    assert parsed.warnings == ["Có 1 macro chưa được đọc (drawio); nội dung trong đó không vào wiki."]


# Hư cấu, cùng cấu trúc với BRD thật: mục lục chép tay, tên cột bị mất, bảng quyết định nằm trong ô, phần III đặt nhầm cỡ chữ.
BRD_LIKE = """<ul><li><p><a href="https://x/y#I.CHUNG">I. CHUNG</a></p><ul><li><a href="https://x/y#1.Luong">1. Luồng</a></li></ul></li>
<li><a href="https://x/y#III.UUTIEN">III. ƯU TIÊN</a></li></ul>
<h1>I. CHUNG</h1><table><tbody><tr><td><p/></td><td><p/></td></tr><tr><td><p>v1.0</p></td><td><p>Khởi tạo</p></td></tr></tbody></table>
<h2>1.Luồng</h2><ac:image><ri:attachment ri:filename="a.png"/></ac:image><table><tbody>
<tr><td><p><strong>STT</strong></p></td><td><p><strong>Bước</strong></p></td><td><p><strong>Mô tả</strong></p></td></tr>
<tr><td><p>1</p></td><td><p>1.1 Nhận đơn</p></td><td><p>Hệ thống <em>tự động</em> nhận</p><ul><li><p>Từ app</p><ul><li>Có OTP</li></ul></li></ul><p>+ Từ web</p></td></tr>
<tr><td><p>2</p></td><td><p>2.1 Duyệt đơn</p></td><td><ul><li><p>Kết quả:</p></li></ul>
<table><tbody><tr><td><p/></td><td><p/></td><td><p/></td></tr><tr><td><p>1</p></td><td><p>Duyệt</p></td><td><p>Bỏ</p></td></tr>
<tr><td><p>2</p></td><td><p>Trả lại</p></td><td><p>Không đổi</p></td></tr></tbody></table><ul><li><p>Ghi nhật ký</p></li></ul></td></tr></tbody></table>
<p>Ghi chú chung.</p><h3>III. ƯU TIÊN</h3><p>Cao</p>"""


def test_confluence_nested_and_untitled_tables():
    parsed = parse_storage(ConfluencePage("1", "T", "", BRD_LIKE))
    history, steps, decisions = [b for b in parsed.blocks if b.kind == "table"]
    assert history.rows == [["", ""], ["v1.0", "Khởi tạo"]]
    assert steps.rows[1][2] == "Hệ thống tự động nhận\n• Từ app\n◦ Có OTP\n+ Từ web"
    assert steps.rows[2][2] == "• Kết quả:\n(xem bảng của “2.1 Duyệt đơn”)\n• Ghi nhật ký"
    assert decisions.caption == "2.1 Duyệt đơn" and decisions.rows[1:] == [["1", "Duyệt", "Bỏ"], ["2", "Trả lại", "Không đổi"]]
    chunks = make_chunks("T", parsed.blocks)
    assert [c.heading for c in chunks] == ["T > I. CHUNG", "T > I. CHUNG > 1.Luồng", "T > I. CHUNG > 1.Luồng > 2.1 Duyệt đơn",
                                           "T > I. CHUNG > 1.Luồng", "T > III. ƯU TIÊN"]
    assert "| 1 | Duyệt | Bỏ |\n| 2 | Trả lại | Không đổi |" in chunks[2].text
    assert parsed.warnings == [
        "Đã bỏ mục lục chép tay (3 dòng) vì trùng với tiêu đề của trang.",
        "Có 1 hình chưa được đọc; nội dung trong hình không vào wiki. Hình nằm ở mục “1.Luồng”.",
        "Có 2 bảng bị trống hàng tên cột, ở “I. CHUNG”, “2.1 Duyệt đơn”. Hãy điền lại trên Confluence rồi lấy lại trang."]


def test_confluence_lists_that_are_not_a_table_of_contents_stay():
    lists = """<h1>A</h1><h1>B</h1><h1>C</h1><ul><li><a href="#A">A</a></li><li><a href="#B">B</a></li><li><a href="#C">C</a> bắt buộc</li></ul>
    <ul><li>A</li><li>B</li><li>C</li></ul>"""
    assert len([b for b in storage_blocks(lists) if b.kind == "text"]) == 2
    framed = "<table><tr><td><table><tr><td><p/></td><td/></tr><tr><td><b>Mã</b></td><td><b>Phí</b></td></tr><tr><td>A</td><td>5</td></tr></table></td></tr></table>"
    assert [(b.caption, b.rows) for b in storage_blocks(framed)] == [("", [["Mã", "Phí"], ["A", "5"]])]


def test_long_row_is_split_without_losing_its_step():
    words = [f"ý{i} của bước." for i in range(400)]
    chunks = make_chunks("T", [Block("table", rows=[["STT", "Bước", "Mô tả"], ["9", "Duyệt", "\n".join(words)], ["10", "Xong", "x"]])])
    assert len(chunks) > 2 and all(len(c.text) <= MAX_CHARS + 10 for c in chunks)
    assert all("| 9 | Duyệt | " in c.text for c in chunks[:-1])
    assert all(sum(f"{w}" in c.text for c in chunks) >= 1 for w in words)
