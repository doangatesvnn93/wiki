from app.verify import check_page, tidy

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
