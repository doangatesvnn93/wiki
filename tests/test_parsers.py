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


def _client(monkeypatch, tmp_path, kind, base, handler):
    for key, value in dict(DATA_DIR=tmp_path, CONFLUENCE_TYPE=kind, CONFLUENCE_BASE_URL=base,
                           CONFLUENCE_EMAIL="a@b.c", CONFLUENCE_TOKEN="t").items():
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
