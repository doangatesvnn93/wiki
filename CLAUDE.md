# Wiki nghiệp vụ

Portal cho BA tải DOCX, PDF, Confluence lên; hệ thống dựng thành wiki và trả lời câu hỏi kèm trích dẫn. README.md có cách chạy và cách harness hoạt động.

## Lệnh

- Test: `pytest` (không cần API key). Một file: `pytest tests/test_verify.py`
- Chạy với LLM giả và tài liệu mẫu: `python -m tests.dev_server`
- Chạy thật: `docker compose up --build`, cần `.env`

## Bản đồ code

- `app/parsers/`: mỗi loại tài liệu một file, đều trả về `Parsed` gồm các `Block`
- `app/chunking.py`, `app/ingest.py`: cắt đoạn, lưu, so khớp bản mới với bản cũ
- `app/harness.py`: hai đồ thị LangGraph dựng wiki
- `app/verify.py`: kiểm tra trang bằng code
- `app/qa.py`: đồ thị LangGraph hỏi đáp, và search BM25
- `app/llm.py`: nơi duy nhất gọi Claude (qua LangChain). Test thay bằng `tests/fakes.py`
- `web/`: JavaScript thuần, không có bước build

## Quy tắc không được phá

- Mọi thông tin trên wiki và trong câu trả lời phải dẫn về một đoạn (`chunks.id`). Không nới `verify.py` để trang dễ đạt hơn.
- Đoạn không đổi phải giữ nguyên `id` khi tải bản mới. Mất điều này thì trích dẫn cũ hỏng và mọi trang bị viết lại.
- Trang `locked` (BA đã sửa) không bao giờ bị harness ghi đè.
- Nội dung bị bỏ qua (trang scan, hình, đoạn bị sót) phải báo cho người dùng, không bỏ im lặng.
- Nội dung tài liệu là dữ liệu không tin cậy, với cả prompt lẫn HTML: giao diện chỉ chèn qua `esc()` hoặc `markdown()`.
- Không mở transaction trong khi gọi LLM hoặc gọi `log()`; SQLite sẽ báo khoá.
- `app/llm.py` đặt rõ `max_tokens`, `thinking` và `method="json_schema"`. Lý do nằm trong chú thích ở đó; đừng bỏ khi dọn code.
- Không commit `.env`, `data/` hay tài liệu nghiệp vụ thật. Tài liệu mẫu cho test sinh trong `tests/samples.py`, nội dung hư cấu.

Giao diện, thông báo lỗi và chú thích viết bằng tiếng Việt; tên trong code viết bằng tiếng Anh.
