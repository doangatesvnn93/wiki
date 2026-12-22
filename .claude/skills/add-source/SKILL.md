---
name: add-source
description: Thêm một loại tài liệu nguồn mới cho wiki, ví dụ XLSX, PPTX, HTML, Google Docs hoặc PDF scan.
---

# Thêm loại tài liệu nguồn

1. **Parser**: tạo `app/parsers/<loai>.py` trả về `Parsed`. Chỉ dùng ba loại `Block`: heading (có `level`), text, table (có `rows`). Đặt `page` nếu tài liệu có số trang, để trích dẫn chỉ đúng chỗ.
   - Lỗi người dùng sửa được thì ném `ParseError` với câu tiếng Việt nói cần làm gì.
   - Phần không đọc được thì thêm vào `warnings`, không bỏ im lặng.
   - File tải lên là dữ liệu không tin cậy: giới hạn kích thước sau giải nén, không chạy macro, không tải link bên trong.
2. **Nối vào**: với file, thêm nhánh trong `parse_file` ở `app/ingest.py`, kiểm tra cả đuôi file lẫn byte đầu. Với nguồn lấy qua API, theo mẫu `confluence.py` và thêm loại việc trong `app/jobs.py`.
3. **Schema**: `documents.source_type` và `jobs.kind` có ràng buộc CHECK trong `app/db.py`. Thêm giá trị ở đó chỉ có tác dụng với DB mới; DB đang có dữ liệu cần bước chuyển đổi bảng. Nói với người dùng trước khi làm.
4. **Giao diện**: `accept` của ô chọn file và nhãn loại tài liệu trong `web/app.js`, danh sách đuôi file trong `app/cli.py`.
5. **Test**: hàm sinh file mẫu trong `tests/samples.py`, rồi test nội dung, bảng, mục và file hỏng trong `tests/test_parsers.py`.
6. Dùng agent `parser-tester` với một file thật nếu người dùng có, rồi cập nhật mục Giới hạn trong README.
