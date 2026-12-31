# Wiki nghiệp vụ

Portal cho BA và nghiệp vụ tải tài liệu lên (DOCX, PDF, Confluence). Hệ thống tự dựng thành wiki, và người dùng hỏi đáp trên đó. Mọi trang wiki và câu trả lời đều dẫn về đúng đoạn trong tài liệu gốc.

## Chạy

Cần Docker và [Ollama](https://ollama.com) với hai model: Qwen3 8B để viết và trả lời, bge-m3 để tìm theo ngữ nghĩa (`ollama pull qwen3:8b && ollama pull bge-m3`).

```bash
cp .env.example .env
docker compose up --build
```

Mở http://localhost:8000. Lần đầu Keycloak cần khoảng một phút để khởi động. Ba tài khoản mẫu, cùng mật khẩu `wiki-local`:

| Tài khoản | Vai trò |
| --- | --- |
| `quantri` | Quản trị |
| `ba` | BA / Nghiệp vụ |
| `nhanvien` | Người dùng |

Thêm người dùng tại http://localhost:8180 (tài khoản `admin`, mật khẩu `admin`): chọn realm `wiki`, tạo user, rồi gán một trong các vai trò `viewer`, `editor`, `admin`. Đổi các mật khẩu này trong `.env` trước lần chạy đầu tiên.

Cấu hình này dành cho máy cá nhân: mọi cổng chỉ mở cho localhost và Keycloak chạy chế độ dev.

### Chuyển sang Claude

Đặt `LLM_PROVIDER=claude` và `ANTHROPIC_API_KEY` ([tạo tại đây](https://platform.claude.com)) trong `.env`, rồi `docker compose up -d`. Trang đã có không tự viết lại. Muốn Claude viết lại toàn bộ (trừ trang BA đã sửa):

```bash
docker compose exec wiki python -m app.cli rebuild
```

## Vai trò

| Vai trò | Làm được gì |
| --- | --- |
| Người dùng | Hỏi đáp, đọc wiki và tài liệu gốc |
| BA / Nghiệp vụ | Thêm: tải và xoá tài liệu, sửa và duyệt trang, xem câu hỏi còn thiếu |
| Quản trị | Như BA. Tài khoản được quản lý trong Keycloak |

Mọi người đã đăng nhập đều xem được mọi tài liệu. Chưa có phân quyền theo từng tài liệu.

## Harness dựng wiki

```
tài liệu -> đoạn -> phân trang -> viết trang -> kiểm tra -> xuất bản
                    (LLM)        (LLM)        (code)  \-> sửa 1 lần -> cần BA duyệt
```

1. **Đọc**: tách tài liệu thành các đoạn, giữ mục và số trang. DOCX đọc cả bảng, tracked changes và content control.
2. **Phân trang**: model xếp từng đoạn vào trang theo chủ đề, dùng lại trang đã có. Đoạn bị bỏ sót được hỏi lại một lần, sau đó hiện ở mục Tài liệu. Với model Ollama, mỗi lần chỉ phân trang một tài liệu, và code chỉ cho gộp vào trang có sẵn khi tên trang trùng chủ đề; không trùng thì tài liệu thành trang riêng.
3. **Viết**: mỗi trang được viết chỉ từ các đoạn của nó, có thể gộp nhiều tài liệu. Chỗ các nguồn mâu thuẫn được nêu rõ. Bản viết bị cắt vì quá dài thì chia đôi nguồn và viết lại. Đoạn nào model không trích dẫn thì được chép nguyên văn vào cuối trang và ghi trong tiến trình.
4. **Kiểm tra** (`app/verify.py`, không dùng model): trích dẫn phải đúng nguồn, khối nội dung nào cũng có trích dẫn, mọi con số phải có trong đoạn được trích, liên kết phải tồn tại. Model Ollama không được đặt liên kết giữa các trang, vì Qwen 8B hay bịa thêm câu để có chỗ đặt. Kiểm tra này bắt số sai và nguồn sai, nhưng không bắt được câu diễn giải sai ý.
5. **Xuất bản**: trang đạt thì hiện ngay. Trang không đạt chờ BA duyệt, và chưa được dùng để trả lời.

Tài liệu có bản mới thì dùng nút “Cập nhật phiên bản”, tên file khác cũng được. Ghi đè dùng khi file mới là tài liệu đầy đủ; gộp dùng khi file mới chỉ có các mục được sửa, mục không nhắc tới giữ nguyên. Cả hai đều cho xem trước phần thêm, sửa, xoá. Gộp do code làm theo tiêu đề mục (`app/versions.py`), không dùng AI; mục không khớp chắc chắn thì BA chọn. Khi file mới mô tả hiện trạng và nội dung sẽ sửa, dùng “Áp dụng thay đổi” (`app/changes.py`): AI chỉ ra dòng nào là hiện trạng, dòng nào là nội dung mới, code lấy nguyên văn từ file và tìm chỗ tương ứng trong tài liệu gốc, BA duyệt từng thay đổi. Dòng không nằm trong thay đổi nào được liệt kê để tránh sót. Có ngày hiệu lực ở tương lai thì tài liệu chỉ đổi khi tới ngày (portal phải đang chạy). Đo model thật bằng `python -m tests.eval_changes`.

Mọi bản được giữ lại để so sánh, tải về và khôi phục. Bản gộp tải về dạng DOCX chỉ có chữ và bảng, không có hình và định dạng riêng.

Tải lại file cùng tên ở trang Tài liệu cũng là ghi đè, trừ khi tài liệu đang là bản đã gộp. Chỉ trang có đoạn thay đổi mới được viết lại. Trang BA đã sửa tay không bị ghi đè. Trong lúc nguồn đã đổi mà trang chưa viết lại, hỏi đáp chỉ dùng đoạn gốc, không dùng trang đó. Build bị ngắt sẽ chạy tiếp từ chỗ dừng.

Luồng dựng wiki (`app/harness.py`) và hỏi đáp (`app/qa.py`) là đồ thị LangGraph; model được gọi qua LangChain (`app/llm.py`).

Chạy từ dòng lệnh:

```bash
python -m app.cli ingest thu-muc-tai-lieu/
python -m app.cli build
python -m app.cli check    # kiểm tra lại mọi trang, không tốn token
```

## Confluence

- **Cloud**: `CONFLUENCE_TYPE=cloud`, `CONFLUENCE_BASE_URL=https://ten-cong-ty.atlassian.net`, kèm email và API token.
- **Server / Data Center**: `CONFLUENCE_TYPE=server`, URL gốc của Confluence (gồm cả phần đường dẫn nếu có, ví dụ `/confluence`), và personal access token. Bản trước 7.9 chưa có token thì để trống token, điền `CONFLUENCE_USERNAME` và `CONFLUENCE_PASSWORD`. Dán được link trang, link rút gọn `/x/...` và link không gian.
- Nội dung macro lấy từ nơi khác (sơ đồ draw.io, trang nhúng, danh sách Jira) chưa đọc được; portal ghi tên macro vào cảnh báo của tài liệu.
- Nhật ký ghi cả nội dung tài liệu. Với tài liệu thật, đặt `TRACE=off` để không ghi, hoặc `TRACE_PROMPTS=off` để chỉ không in ra terminal (vẫn còn trong `logs/`).

Token này quyết định trang nào lấy được, và nội dung lấy về thì mọi người dùng portal đều đọc được. Nên dùng tài khoản chỉ xem được đúng các không gian cần thiết.

## Nhật ký chạy

Mỗi câu hỏi, việc nền và lệnh ghi dữ liệu được ghi từng bước: API, node LangGraph, tìm kiếm, SQL, embedding, LLM.

```bash
docker compose logs -f wiki      # từng bước, thời gian, số token, prompt và câu trả lời của model
ls logs/$(date +%F)              # mỗi lượt chạy một file, có thêm SQL đầy đủ, tham số và kết quả từng bước
```

Tên file có dạng `giờ-loại-mã.log`; loại là `ask` (hỏi đáp), `job` (dựng wiki, đọc yêu cầu thay đổi) hoặc `api`. Cuối file có bảng tóm tắt thời gian từng bước. Thời gian của LLM được tách thành nạp model, đọc prompt và sinh chữ. Kết quả SQL chỉ ghi 5 dòng đầu.

File có nội dung tài liệu và câu hỏi, nằm trong `logs/` trên máy chạy portal và không gửi đi đâu; LangSmith bị tắt trong code. Tự xoá sau 7 ngày (`TRACE_DAYS`), tắt bằng `TRACE=off`. Log container cũng có prompt và câu trả lời, giữ tối đa 30 MB; đặt `TRACE_PROMPTS=off` để chỉ in tóm tắt. Xoá tài liệu không xoá nội dung đã nằm trong nhật ký.

## Dữ liệu đi đâu

Wiki, câu hỏi và tài khoản nằm trong PostgreSQL (volume `db-data`), file gốc trong volume `wiki-files`. Với Ollama, nội dung không ra khỏi máy. Với Claude, nội dung tài liệu và câu hỏi được gửi tới Claude API khi dựng wiki và trả lời. Model mặc định `claude-opus-5-6` yêu cầu Anthropic lưu dữ liệu 30 ngày; tổ chức cần zero data retention đặt `CLAUDE_MODEL=claude-opus-5-5`. App luôn chặn LangSmith, kể cả khi biến môi trường bật nó. Hãy xác nhận với bộ phận bảo mật trước khi tải tài liệu nội bộ lên.

## Giới hạn hiện tại

- PDF scan và chữ trong hình, sơ đồ chưa được đọc; hệ thống báo rõ khi gặp.
- Hai file khác nhau nhưng trùng tên được coi là hai bản của cùng một tài liệu.
- Link trong Confluence giữ được địa chỉ; link trong DOCX và PDF chỉ còn phần chữ. Ô gộp được trải ra và bảng nằm trong ô được tách riêng với Confluence, chưa làm với DOCX.
- Trang con nằm trong thư mục (folder) của Confluence Cloud chưa được lấy; hãy dán link từng trang.

## Kiểm thử

```bash
python3 -m venv .venv && . .venv/bin/activate      # Python 3.12 trở lên
pip install -r requirements-dev.txt
docker compose up -d db
pytest
```

Xem giao diện với dữ liệu mẫu và LLM giả (Node 22 trở lên):

```bash
(cd web && npm ci && npm run build)
docker compose up -d db keycloak
python -m tests.dev_server
```

Đo chất lượng tìm kiếm với model thật: xem hướng dẫn đầu file `tests/eval_search.py`.

Test dùng LLM giả và máy chủ giả. Test PDF cần font DejaVu (`fonts-dejavu-core`).

## Phát triển với Claude Code

`CLAUDE.md` có bản đồ code và các quy tắc của dự án. Trong `.claude/`:

- Subagent: `harness-reviewer` (review phần AI), `parser-tester` (so tài liệu gốc với bản đọc được), `ui-tester` (thử giao diện).
- Skill: `/run-portal`, `/add-source`, `/debug-build`.
