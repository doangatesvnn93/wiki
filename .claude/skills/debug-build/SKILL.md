---
name: debug-build
description: Tìm nguyên nhân khi dựng wiki lỗi, trang bị giữ ở "Cần duyệt", đoạn chưa vào wiki, hoặc câu trả lời thiếu hay sai nguồn.
---

# Tìm lỗi dựng wiki và hỏi đáp

Dữ liệu nằm trong PostgreSQL. Chỉ đọc khi tìm lỗi:

```bash
docker compose exec -e PGOPTIONS='-c default_transaction_read_only=on' db psql -U wiki wiki
```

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
docker compose exec -T wiki python - <<'PY'
from app.config import load_settings; from app.db import Database; from app.search import Search
db = Database(load_settings().database_url)
ids = Search(db, None).chunks(["CÂU HỎI"], 12)
with db.connect() as con:
    for i in ids: print(i, con.execute("SELECT heading FROM chunks WHERE id=%s", (i,)).fetchone()["heading"])
PY
```

`python -m app.cli check` chạy lại bộ kiểm tra trên mọi trang, không tốn tiền.

Khi trang bị giữ vì số không khớp, xem model bịa số hay `verify.py` hiểu sai cách viết số. Nếu là trường hợp sau, thêm đúng ca đó vào `tests/test_verify.py` rồi sửa cách chuẩn hoá, không nới quy tắc. Với `LLM_PROVIDER=claude`, build lại tốn tiền, nên hỏi người dùng trước.
