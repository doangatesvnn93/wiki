---
name: run-portal
description: Chạy portal wiki trên máy để xem hoặc kiểm tra thay đổi, với LLM giả hoặc với model thật (Ollama, Claude).
---

# Chạy portal

## LLM giả (mặc định khi kiểm tra code)

Không cần Ollama hay API key, có sẵn hai tài liệu mẫu:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # lần đầu
(cd web && npm ci && npm run build)                                      # lần đầu và sau khi sửa web/
docker compose up -d db keycloak
.venv/bin/python -m tests.dev_server
```

Chạy nền, đợi `curl -s http://localhost:8000/healthz` trả về `{"ok":true}`. Mở bằng `localhost`, không dùng `127.0.0.1`, vì Keycloak chỉ cho quay về `localhost`. Đăng nhập `ba`, `nhanvien` hoặc `quantri`, mật khẩu `wiki-local`. LLM giả chép lại nguyên văn đoạn nguồn, nên không dùng nó để đánh giá chất lượng câu trả lời.

## Model thật

```bash
docker compose up --build -d
docker compose logs -f wiki
```

Với `LLM_PROVIDER=ollama`: kiểm tra `ollama list` có đúng model trong `.env`. Với `claude`: tốn tiền và gửi nội dung tài liệu ra ngoài, nên chỉ chạy khi người dùng yêu cầu; kiểm tra key đã được điền mà không in giá trị bằng `grep -c '^ANTHROPIC_API_KEY=.' .env`.

Dữ liệu ở volume `db-data` và `wiki-files`; `docker compose down -v` xoá sạch chúng, không chạy khi chưa được đồng ý. Tắt tiến trình bạn đã bật khi xong.
