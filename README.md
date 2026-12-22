# Wiki nghiệp vụ

Portal cho BA và nghiệp vụ tải tài liệu lên (DOCX, PDF, Confluence). Hệ thống tự dựng thành wiki, và người dùng hỏi đáp trên đó. Mọi trang wiki và câu trả lời đều dẫn về đúng đoạn trong tài liệu gốc.

## Chạy

Cần Docker và một API key của Claude ([tạo tại đây](https://platform.claude.com)).

```bash
cp .env.example .env      # điền ANTHROPIC_API_KEY và ADMIN_PASSWORD
docker compose up --build
```

Mở http://localhost:8000 và đăng nhập bằng `admin`. Nếu để trống `ADMIN_PASSWORD`, mật khẩu được sinh ngẫu nhiên và in ra log ở lần chạy đầu.

Chạy không cần Docker (Python 3.11 trở lên):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
set -a; . ./.env; set +a
uvicorn app.main:create_app --factory --port 8000
```

Chỉ chạy **một** tiến trình uvicorn, vì luồng dựng wiki nằm trong ứng dụng.

## Vai trò

| Vai trò | Làm được gì |
| --- | --- |
| Người dùng | Hỏi đáp, đọc wiki và tài liệu gốc |
| BA / Nghiệp vụ | Thêm: tải và xoá tài liệu, sửa và duyệt trang, xem câu hỏi còn thiếu |
| Quản trị | Thêm: quản lý tài khoản |

Mọi người đã đăng nhập đều xem được mọi tài liệu. Chưa có phân quyền theo từng tài liệu.

## Harness dựng wiki

```
tài liệu -> đoạn -> phân trang -> viết trang -> kiểm tra -> xuất bản
                    (Claude)     (Claude)      (code)  \-> sửa 1 lần -> cần BA duyệt
```

1. **Đọc**: tách tài liệu thành các đoạn, giữ mục và số trang. DOCX đọc cả bảng, tracked changes và content control.
2. **Phân trang**: Claude xếp từng đoạn vào trang theo chủ đề, dùng lại trang đã có. Đoạn bị bỏ sót được hỏi lại một lần, sau đó hiện ở mục Tài liệu.
3. **Viết**: mỗi trang được viết chỉ từ các đoạn của nó, có thể gộp nhiều tài liệu. Chỗ các nguồn mâu thuẫn được nêu rõ.
4. **Kiểm tra** (`app/verify.py`, không dùng model): trích dẫn phải đúng nguồn, khối nội dung nào cũng có trích dẫn, mọi con số phải có trong đoạn được trích, liên kết phải tồn tại. Kiểm tra này bắt số sai và nguồn sai, nhưng không bắt được câu diễn giải sai ý.
5. **Xuất bản**: trang đạt thì hiện ngay. Trang không đạt chờ BA duyệt, và chưa được dùng để trả lời.

Tải lại file cùng tên là cập nhật: chỉ trang có đoạn thay đổi mới được viết lại. Trang BA đã sửa tay không bị ghi đè. Build bị ngắt sẽ chạy tiếp từ chỗ dừng.

Luồng dựng wiki (`app/harness.py`) và hỏi đáp (`app/qa.py`) là đồ thị LangGraph; Claude được gọi qua LangChain (`app/llm.py`).

Chạy từ dòng lệnh:

```bash
python -m app.cli ingest thu-muc-tai-lieu/
python -m app.cli build
python -m app.cli check    # kiểm tra lại mọi trang, không tốn token
```

## Confluence

- **Cloud**: `CONFLUENCE_TYPE=cloud`, `CONFLUENCE_BASE_URL=https://ten-cong-ty.atlassian.net`, kèm email và API token.
- **Server / Data Center**: `CONFLUENCE_TYPE=server`, URL gốc của Confluence, và personal access token.

Token này quyết định trang nào lấy được, và nội dung lấy về thì mọi người dùng portal đều đọc được. Nên dùng tài khoản chỉ xem được đúng các không gian cần thiết.

## Dữ liệu đi đâu

File, wiki và câu hỏi nằm trong `DATA_DIR` (volume `wiki-data`). Nội dung tài liệu và câu hỏi được gửi tới Claude API khi dựng wiki và trả lời. Model mặc định `claude-opus-5-6` yêu cầu Anthropic lưu dữ liệu 30 ngày; tổ chức cần zero data retention đặt `CLAUDE_MODEL=claude-opus-5-5`. LangSmith tắt theo mặc định; đặt `LANGSMITH_TRACING=true` sẽ gửi cả nội dung tài liệu tới LangSmith. Hãy xác nhận với bộ phận bảo mật trước khi tải tài liệu nội bộ lên.

## Giới hạn hiện tại

- PDF scan và chữ trong hình, sơ đồ chưa được đọc; hệ thống báo rõ khi gặp.
- Hai file khác nhau nhưng trùng tên được coi là hai bản của cùng một tài liệu.
- Tìm kiếm theo từ khoá (không phân biệt dấu) kết hợp Claude mở rộng câu hỏi, chưa dùng embedding.
- Trang con nằm trong thư mục (folder) của Confluence Cloud chưa được lấy; hãy dán link từng trang.

## Kiểm thử

```bash
pytest
```

Xem giao diện với dữ liệu mẫu, không cần API key: `python -m tests.dev_server`.

Test dùng LLM giả và máy chủ giả, không cần API key. Test PDF cần font DejaVu (`fonts-dejavu-core`).

## Phát triển với Claude Code

`CLAUDE.md` có bản đồ code và các quy tắc của dự án. Trong `.claude/`:

- Subagent: `harness-reviewer` (review phần AI), `parser-tester` (so tài liệu gốc với bản đọc được), `ui-tester` (thử giao diện).
- Skill: `/run-portal`, `/add-source`, `/debug-build`.
