---
name: run-portal
description: Chạy portal wiki trên máy để xem hoặc kiểm tra thay đổi, với LLM giả hoặc với Claude thật.
---

# Chạy portal

Lần đầu: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`

## LLM giả (mặc định khi kiểm tra code)

Không cần API key, không tốn tiền, có sẵn hai tài liệu mẫu:

```bash
.venv/bin/python -m tests.dev_server
```

Chạy nền, đợi `curl -s http://127.0.0.1:8123/healthz` trả về `{"ok":true}`. Đăng nhập `admin` / `matkhau-admin`. LLM giả chép lại nguyên văn đoạn nguồn, nên không dùng nó để đánh giá chất lượng câu trả lời.

## Claude thật

Tốn tiền và gửi nội dung tài liệu ra ngoài, nên chỉ chạy khi người dùng yêu cầu. Cần `.env` có `ANTHROPIC_API_KEY`. Kiểm tra biến đã được điền mà không in giá trị: `grep -c '^ANTHROPIC_API_KEY=.' .env`

```bash
docker compose up --build -d
docker compose logs -f wiki
```

Portal ở http://localhost:8000. Nếu `ADMIN_PASSWORD` để trống, mật khẩu nằm trong log lần chạy đầu. Dữ liệu ở volume `wiki-data`; `docker compose down -v` xoá sạch nó, không chạy khi chưa được đồng ý.

Tắt tiến trình bạn đã bật khi xong.
