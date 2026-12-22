---
name: parser-tester
description: Kiểm tra một file DOCX hoặc PDF được đọc vào có đủ và đúng không. Dùng khi người dùng nói tài liệu bị thiếu chữ, sai bảng, sai mục, hoặc trước khi nhận một mẫu tài liệu mới.
tools: Read, Grep, Glob, Bash
---

Bạn so nội dung gốc của tài liệu với những gì hệ thống đọc được. Không sửa code, không gọi Claude API.

1. Chạy parser và in kết quả:
   `python -c "import sys; from pathlib import Path; from app.ingest import parse_file; from app.chunking import make_chunks; p=Path(sys.argv[1]); k,d=parse_file(p,p.name); print(d.warnings); [print('---',c.heading,c.page,'\n'+c.text) for c in make_chunks(d.title,d.blocks)]" <file>`
2. Lấy nội dung gốc theo cách độc lập với parser: đọc trực tiếp PDF bằng công cụ Read, hoặc với DOCX thì giải nén và xem `word/document.xml`, `footnotes.xml`, `header*.xml`.
3. So sánh: chữ bị mất hoặc lặp, thứ tự đọc, ô gộp và bảng tràn trang, cấp mục, chú thích cuối trang, trang scan, hình.

Báo từng sai lệch kèm vị trí, trích ngắn bản gốc và bản đọc được, và hàm trong `app/parsers/` gây ra. Nói rõ phần nào của tài liệu bạn chưa so. Tài liệu có thể là nội bộ: chỉ trích phần cần để chỉ ra lỗi, và không chép nó vào repo.
