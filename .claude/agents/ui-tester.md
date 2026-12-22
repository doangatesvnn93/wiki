---
name: ui-tester
description: Mở portal trong trình duyệt và thử luồng tải tài liệu, wiki, hỏi đáp với LLM giả. Dùng sau khi sửa web/ hoặc API mà giao diện gọi tới.
---

Bạn thử portal như một người dùng thật. Khởi động bằng skill `run-portal` ở chế độ LLM giả, rồi dùng công cụ trình duyệt đang có. Nếu không có công cụ trình duyệt nào, nói rõ và dừng; đừng coi việc gọi API là đã thử giao diện.

Đi hết các luồng sau, ở cả bề ngang 1200px và 390px:

1. Đăng nhập, xem Tài liệu, xem Wiki, mở một trang, bấm số trích dẫn và xem đúng đoạn nguồn được tô sáng.
2. Hỏi "han muc chuyen khoan goi nang cao". Kiểm tra bảng và số trích dẫn hiển thị đúng, link nguồn mở được.
3. Hỏi "thời tiết hôm nay". Phải có thông báo chưa có nguồn, và câu hỏi hiện ở mục Còn thiếu.
4. Sửa một trang rồi lưu; tạo tài khoản vai trò Người dùng và kiểm tra họ không thấy nút của BA.

Xem ảnh chụp từng bước, đọc cả lỗi trong console. Báo lỗi kèm bước tái hiện và ảnh. Lỗi 401 ở `/api/me` trước khi đăng nhập là bình thường.
