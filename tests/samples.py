"""Sinh tài liệu mẫu (nội dung hư cấu)."""
from pathlib import Path

import docx
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls


def make_docx(path: Path, limit: str = "500.000.000") -> Path:
    d = docx.Document()
    d.add_paragraph("Tài liệu mẫu, nội dung hư cấu")
    d.add_heading("1. Hạn mức chuyển khoản", 1)
    d.add_paragraph("Khách hàng cá nhân được chuyển khoản theo hạn mức dưới đây.")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Gói", "Hạn mức/ngày (VND)"
    for name, value in (("Cơ bản", "100.000.000"), ("Nâng cao", limit)):
        cells = t.add_row().cells
        cells[0].text, cells[1].text = name, value
    d.add_heading("2. Quy trình nâng hạn mức", 1)
    for step in ("Khách hàng gửi yêu cầu trên ứng dụng.", "Giao dịch viên đối chiếu giấy tờ.",
                 "Kiểm soát viên phê duyệt trong 2 ngày làm việc."):
        d.add_paragraph(step, style="List Number")
    p = d.add_paragraph("Yêu cầu bị từ chối được thông báo qua SMS")
    ns = nsdecls("w")
    p._p.append(parse_xml(f'<w:ins {ns} w:id="1" w:author="BA"><w:r><w:t xml:space="preserve"> và email</w:t></w:r></w:ins>'))
    p._p.append(parse_xml(f'<w:del {ns} w:id="2" w:author="BA"><w:r><w:delText> và gọi điện</w:delText></w:r></w:del>'))
    d.element.body.insert(len(d.element.body) - 1, parse_xml(
        f"<w:sdt {ns}><w:sdtContent><w:p><w:r><w:t>Áp dụng từ 01/03/2026.</w:t></w:r></w:p></w:sdtContent></w:sdt>"))
    d.save(path)
    return path


def make_pdf(path: Path, scanned: bool = False) -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Table

    pdfmetrics.registerFont(TTFont("DejaVu", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
    c = canvas.Canvas(str(path), pagesize=A4)
    pages = [["Điều 1. Điều kiện mở sổ tiết kiệm", "Khách hàng từ đủ 18 tuổi, có tài khoản thanh toán."],
             ["Điều 2. Tất toán trước hạn", "Lãi suất áp dụng là lãi suất không kỳ hạn."],
             ["Điều 3. Biểu phí", "Phí được thu theo bảng sau."]]
    for number, lines in enumerate(pages, 1):
        if scanned:
            c.rect(100, 100, 200, 200, fill=1)
        else:
            c.setFont("DejaVu", 11)
            c.drawString(60, 800, "QUY ĐỊNH TIỀN GỬI")
            for i, line in enumerate(lines):
                c.drawString(60, 760 - 24 * i, line)
            if number == 3:
                t = Table([["Dịch vụ", "Phí"], ["Sao kê", "20.000"]], style=[("GRID", (0, 0), (-1, -1), 1, "black"), ("FONT", (0, 0), (-1, -1), "DejaVu")])
                t.wrapOn(c, 300, 200)
                t.drawOn(c, 60, 650)
            c.drawString(60, 40, f"Trang {number}")
        c.showPage()
    c.save()
    return path
