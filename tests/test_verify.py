from app.verify import check_page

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
