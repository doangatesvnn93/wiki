from app.verify import check_page, cite_verbatim, quote_sources, tidy, unused_sources

SRC = {1: "Hạn mức\n5.000.000 đồng từ 05/2024, phí 0,5%", 2: "Duyệt trong 2 ngày"}


def check(body):
    return check_page(body, SRC, {"phi"})


def test_good_page_passes():
    assert check("## A\n\nHạn mức 5,000,000 đồng từ 5/2024, phí 0.5% [#1].\n\nCác bước:\n\n1. Duyệt trong 2 ngày [#2]\n"
                 "2. Xem [[phi|biểu phí]] [#2]\n\n| Mục | Giá trị |\n|---|---|\n| Phí | 0,5% [#1] |") == []


def test_each_failure_is_reported():
    assert "không thuộc nguồn" in check("A [#9]")[0]
    assert "không tồn tại" in check("Xem [[abc]] [#1]")[0]
    assert "Thiếu trích dẫn" in check("Không nguồn.")[0]
    assert "không có nội dung" in check("## Chỉ tiêu đề")[0]
    assert "3" in check("Duyệt trong 3 ngày [#2]")[0]
    # Số có thật nhưng nằm ở đoạn khác với đoạn được trích
    assert "5000000" in check("Hạn mức 5.000.000 [#2]")[0]
    assert "Thiếu trích dẫn" in check("| A | B |\n|---|---|\n| x | y [#1] |\n| z | t |")[0]


def test_tidy_fixes_layout_only():
    body = """## Hạn mức

| Gói | Mỗi ngày |
| --- | --- |
| Cơ bản | 100 |[#3]
| Nâng cao | 500 | [#3], [#4].

Xem [[phi|Biểu phí]] và [[Tên tài liệu|quy định cũ]] [#3].

## Điểm chưa thống nhất
Không có điểm chưa thống nhất [#3].

## Liên kết

- [[Mẫu - Quy định|Quy định]] [#1]
[[phi|Biểu phí]]"""
    assert tidy(body, {"phi"}) == """## Hạn mức

| Gói | Mỗi ngày |
| --- | --- |
| Cơ bản | 100 [#3] |
| Nâng cao | 500 [#3], [#4] |

Xem [[phi|Biểu phí]] và quy định cũ [#3]."""


def test_tidy_keeps_real_conflicts_and_normal_pages():
    body = "## Điểm chưa thống nhất\n\nKhông có quy định thống nhất: mâu thuẫn về phí [#1].\n\n## Phí\n\n### Chuyển khoản\n\nPhí 5 đồng [#1].\n\n## Điểm chưa thống nhất\n\nKhông rõ phí là 5 hay 7 đồng [#1] [#2]."
    assert tidy(body, set()) == body


def test_link_that_is_not_a_slug_is_reported():
    assert check_page("Xem [[Tên tài liệu]] [#1].", {1: "Xem"}, {"phi"})


def test_tidy_drops_only_self_numbered_source_list():
    page = "## Phí\n\nPhí 5 đồng [#1]."
    assert tidy(page + "\n\n## Tài liệu tham khảo\n- [1] Quy định phí\n- [2] Phạm vi", set()) == page
    real = page + "\n\n## Tài liệu tham khảo\n\n- Thông tư 39 [#1]\n- [2] Phạm vi"
    assert tidy(real, set()) == real


def test_tidy_drops_source_list_whatever_it_is_called():
    page = "## Phí\n\nPhí 5 đồng [#1]."
    headings = {"Mẫu - Quy định", "Mẫu - Quy định > 1. Phạm vi áp dụng"}
    links = "\n\n### Tài liệu liên quan\n- [Mẫu - Quy định](#1)\n- [Mẫu - Quy định &gt; 1. Phạm vi áp dụng](#2)"
    assert tidy(page + links, set(), headings) == page
    assert tidy(page + "\n\n## Nguồn\n1. Phạm vi áp dụng\n2. Mẫu - Quy định", set(), headings) == page
    extra = page + "\n\n## Nguồn\n- Mẫu - Quy định\n- Thông tư 39"  # có tên lạ: giữ lại để bộ kiểm tra báo
    assert tidy(extra, set(), headings) == extra


def test_verbatim_text_gets_its_missing_citation_and_nothing_else_does():
    sources = {1: "Lịch\n| Giờ | Việc |\n| --- | --- |\n| 02:30 | Nhận file đối soát |\n| 03:00 | So khớp tự động |",
               2: "Phí\nRút tiền thu 3.300 đồng mỗi lần.\n\nÁp dụng cho mọi khách hàng.", 3: "Khác\nÁp dụng cho mọi khách hàng."}
    body = "## A\n\n| Giờ | Việc |\n|---|---|\n| 02:30 | Nhận file đối soát |\n| 04:00 | So khớp tự động |\n\n- Rút tiền thu 3.300 đồng mỗi lần"
    fixed = cite_verbatim(body, sources)
    assert "Nhận file đối soát [#1] |" in fixed and "mỗi lần [#2]" in fixed and "| 04:00 | So khớp tự động |" in fixed
    for unsure in ("Áp dụng cho mọi khách hàng.",                                    # có ở hai đoạn
                   "- Rút tiền thu 3.300 đồng mỗi lần\n- Hoàn phí trong ngày làm việc",  # một dòng không có nguồn
                   "Rút tiền không thu 3.300 đồng mỗi lần."):
        assert cite_verbatim(unsure, sources) == unsure


def test_quoted_sources_pass_the_check_and_cannot_forge_citations():
    sources = {1: "T > Lịch\n| Giờ | Việc |\n| --- | --- |\n| 02:30 | Nhận file |\n\nXem [#2] và [[phi]]", 2: "T > B\nMột\n\nHai"}
    assert unused_sources("Ý [#2]", sources) == [1]
    body = quote_sources([1, 2], sources)
    assert check_page(body, sources, set()) == [] and "[#2] và" not in body and body.startswith("## Lịch")
