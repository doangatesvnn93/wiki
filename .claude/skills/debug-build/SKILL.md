---
name: debug-build
description: Tìm nguyên nhân khi dựng wiki lỗi, trang bị giữ ở "Cần duyệt", đoạn chưa vào wiki, hoặc câu trả lời thiếu hay sai nguồn.
---

# Tìm lỗi dựng wiki và hỏi đáp

Dữ liệu nằm ở `$DATA_DIR/wiki.db` (mặc định `data/`, trong Docker là `/data`). Chỉ đọc khi tìm lỗi: `sqlite3 -readonly data/wiki.db`. Trong Docker: `docker compose exec wiki python -c "..."` với module `sqlite3`.

Bắt đầu từ đúng tầng:

| Dấu hiệu | Xem |
| --- | --- |
| Việc bị lỗi | `SELECT id, kind, status, log FROM jobs ORDER BY id DESC LIMIT 5`; lỗi không mong muốn nằm trong log máy chủ |
| Trang "Cần duyệt" | `SELECT slug, issues FROM pages WHERE status='review'`, rồi so với đoạn nguồn qua `page_sources` |
| Đoạn chưa vào wiki | `SELECT id, heading, state, skip_reason FROM chunks WHERE state<>'assigned'` |
| Trang không cập nhật | `dirty`, `locked` của trang; `locked=1` là BA đã sửa tay, đúng thiết kế |
| Câu trả lời thiếu ý | kiểm tra theo thứ tự: đoạn có trong `chunks` không, search có tìm ra không, rồi mới tới model |

Kiểm tra riêng search, không gọi model:

```bash
python -c "
from app.config import load_settings; from app.db import Database; from app.qa import search
with Database(load_settings().db_path).connect() as c:
    for i in search(c, 'chunk_fts', ['CÂU HỎI'], 12): print(i, c.execute('SELECT heading FROM chunks WHERE id=?', (i,)).fetchone()[0])"
```

`python -m app.cli check` chạy lại bộ kiểm tra trên mọi trang, không tốn tiền.

Khi trang bị giữ vì số không khớp, xem model bịa số hay `verify.py` hiểu sai cách viết số. Nếu là trường hợp sau, thêm đúng ca đó vào `tests/test_verify.py` rồi sửa cách chuẩn hoá, không nới quy tắc. Build lại gọi Claude và tốn tiền, nên hỏi người dùng trước.
