# Wiki nghiệp vụ

Portal cho BA tải DOCX, PDF, Confluence lên; hệ thống dựng thành wiki và trả lời câu hỏi kèm trích dẫn. README.md có cách chạy và cách harness hoạt động.

## Lệnh

- Test: `docker compose up -d db` rồi `pytest` (không cần LLM hay Keycloak). Test xoá sạch database `wiki_test`, không đụng `wiki`.
- Giao diện: `cd web && npm ci && npm run build` (kiểm tra kiểu rồi build vào `web/dist`); `npm run dev` để sửa trực tiếp ở cổng 5173
- Chạy với LLM giả và tài liệu mẫu: `docker compose up -d db keycloak` rồi `python -m tests.dev_server`
- Chạy thật: `docker compose up --build`, cần `.env` và Ollama hoặc API key Claude

## Bản đồ code

- `app/parsers/`: mỗi loại tài liệu một file, đều trả về `Parsed` gồm các `Block`
- `app/chunking.py`, `app/ingest.py`: cắt đoạn, lưu, so khớp bản mới với bản cũ
- `app/versions.py`: so sánh hai bản và gộp file sửa đổi theo mục; `app/ingest.py` ghi kết quả và lịch sử (`document_versions`)
- `app/changes.py`, `app/change_requests.py`: BRD dạng hiện trạng/sửa thành; AI tách, BA duyệt, áp dụng ngay hoặc tới ngày hiệu lực. Sửa prompt hay cách tìm chỗ thì đo lại bằng `tests/eval_changes.py`
- `app/harness.py`: hai đồ thị LangGraph dựng wiki
- `app/verify.py`: kiểm tra trang bằng code
- `app/qa.py`: đồ thị LangGraph hỏi đáp
- `app/search.py`: tìm từ khoá trong PostgreSQL và ngữ nghĩa bằng pgvector (`EMBEDDING_MODEL`, để trống là tắt), rồi gộp thứ hạng. Sửa phần này thì đo lại bằng `tests/eval_search.py`
- `app/llm.py`: nơi duy nhất gọi model (qua LangChain), Ollama hoặc Claude theo `LLM_PROVIDER`. Test thay bằng `tests/fakes.py`
- `app/trace.py`: nhật ký từng bước ra terminal và `logs/`. Node LangGraph mới phải bọc bằng `node(...)`; không ghi token đăng nhập
- `app/auth.py`: kiểm tra token Keycloak và vai trò
- `app/db.py`, `app/migrations/`: đổi schema bằng cách thêm file SQL mới, không sửa file đã chạy
- `web/`: React + TypeScript (Vite). `web/src/api.ts` giữ đăng nhập và mọi lệnh gọi API
- `deploy/`: realm Keycloak và script tạo database, chỉ được nạp khi volume còn trống

## Quy tắc không được phá

- Mọi thông tin trên wiki và trong câu trả lời phải dẫn về một đoạn (`chunks.id`). Không nới `verify.py` để trang dễ đạt hơn.
- Đoạn không đổi phải giữ nguyên `id` khi tải bản mới. Mất điều này thì trích dẫn cũ hỏng và mọi trang bị viết lại.
- Gộp phiên bản không dùng AI và không tự đoán: mục không khớp chắc chắn phải vào `unresolved` cho BA chọn. Bản xem trước và bản ghi dùng chung `plan_update`.
- Yêu cầu thay đổi: AI chỉ trả về số dòng, chữ đưa vào tài liệu gốc lấy từ file hoặc do BA gõ. Không có thay đổi nào được áp dụng khi BA chưa đồng ý, và dòng không dùng tới phải hiện ra.
- Trang `locked` (BA đã sửa) không bao giờ bị harness ghi đè.
- Nội dung bị bỏ qua (trang scan, hình, đoạn bị sót) phải báo cho người dùng, không bỏ im lặng.
- Nội dung tài liệu là dữ liệu không tin cậy, với cả prompt lẫn HTML: giao diện chỉ hiển thị qua `Prose` (react-markdown), không dùng `dangerouslySetInnerHTML` hay `rehype-raw`.
- Không giữ transaction trong khi gọi LLM: một lần gọi có thể mất nhiều phút.
- `app/llm.py` đặt rõ `max_tokens`, `thinking` và `method="json_schema"`. Lý do nằm trong chú thích ở đó; đừng bỏ khi dọn code. Ollama cắt im lặng phần prompt vượt `num_ctx`, nên mọi prompt phải chia theo `max_chars`.
- Không commit `.env`, `data/`, `logs/` hay tài liệu nghiệp vụ thật. Tài liệu mẫu cho test sinh trong `tests/samples.py`, nội dung hư cấu.

Giao diện, thông báo lỗi và chú thích viết bằng tiếng Việt; tên trong code viết bằng tiếng Anh.
