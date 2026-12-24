"""Nhật ký chạy: đủ prompt, SQL, thời gian; không ghi lượt chưa đăng nhập; hỏng thì không ảnh hưởng việc chính."""
import os
import time

import pytest

from app.harness import Draft
from app.llm import Source
from app.trace import Tracer, failed, span
from tests.samples import make_docx
from tests.test_llm import ndjson, qwen, server  # noqa: F401


def logs(folder, kind=""):
    return [f.read_text() for f in sorted(folder.glob(f"*/*-{kind}*.log"))]


def test_question_is_logged_from_api_to_database(client, upload, tmp_path, capfd):
    upload(make_docx(tmp_path / "a.docx"))
    client.work()
    client.post("/api/ask", json={"question": "hạn mức gói nâng cao", "conversation": "12345678"})
    text, = logs(tmp_path / "logs", "ask")
    for part in ("HỎI ĐÁP: hạn mức gói nâng cao", "NODE expand", "NODE retrieve", "NODE answer", "TÌM Tìm đoạn tài liệu", '"by": "từ khoá"',
                 "WITH hits AS MATERIALIZED", "sample:\n", "TÓM TẮT"):
        assert part in text, part
    assert "Bị ngắt" not in text
    assert "HỎI ĐÁP hạn mức gói nâng cao" in capfd.readouterr().err
    job, = logs(tmp_path / "logs", "job")
    assert all(f"NODE {n}" in job for n in ("load", "plan", "page", "write", "check", "save"))
    assert "POST /api/documents" in logs(tmp_path / "logs", "api")[0]


def test_unauthenticated_calls_and_tokens_are_not_logged(client, tmp_path):
    assert client.post("/api/build", headers={"Authorization": "Bearer hong"}).status_code == 401
    assert not logs(tmp_path / "logs")
    client.post("/api/build")
    text, = logs(tmp_path / "logs", "api")
    assert "INSERT INTO jobs" in text and "Bearer" not in text and "eyJ" not in text


def test_llm_prompt_answer_and_cost(qwen, tmp_path, capfd):  # noqa: F811
    done = ndjson('{"body": "xin chào"}').replace(b'"done_reason": "stop"', b'"done_reason": "stop", "prompt_eval_count": 812, '
                                                 b'"eval_count": 45, "load_duration": 1500000000, "eval_duration": 2000000000')
    qwen.replies = [done, ndjson("Có ", "[1]")]
    tracer = Tracer(tmp_path)
    with tracer.record("ask", "thử", "an"):
        qwen.qwen.structured("chỉ dẫn hệ thống", "câu hỏi", Draft, "low")
        list(qwen.qwen.answer("s", [], [Source("Tài liệu A", "nội dung nguồn")], "sao?", "low"))
    text, = logs(tmp_path)
    for part in ("--- system\nchỉ dẫn hệ thống", "--- human\ncâu hỏi", '{"body": "xin chào"}', "token vào 812, ra 45", "nạp model 1.50s",
                 "sinh chữ 2.00s", "nội dung nguồn", "LLM 2 lần", '"num_ctx": 8192'):
        assert part in text, part
    shown = capfd.readouterr().err
    assert all(p in shown for p in ("| chỉ dẫn hệ thống", "| nội dung nguồn", '| {"body": "xin chào"}', '"num_ctx": 8192'))
    qwen.replies = [ndjson("\x1b[2J", "xong")]
    with Tracer(tmp_path).record("ask", "thử", "an"):
        list(qwen.qwen.answer("s", [], [], "?", "low"))
    shown = capfd.readouterr().err
    assert "xong" in shown and "\x1b" not in shown  # tài liệu không điều khiển được terminal
    qwen.replies = [ndjson("bí mật")]
    with Tracer(tmp_path, show_prompts=False).record("ask", "thử", "an"):
        list(qwen.qwen.answer("chỉ dẫn hệ thống", [], [], "?", "low"))
    shown = capfd.readouterr().err
    assert "LLM qwen3:8b" in shown and "chỉ dẫn" not in shown and "bí mật" not in shown


def test_abandoned_and_failed_runs_are_closed(tmp_path):
    tracer = Tracer(tmp_path)

    def events():
        with span("node", "answer"):
            yield {"type": "text", "text": "a"}
            yield {"type": "text", "text": "b"}
    stream = tracer.stream("đóng giữa chừng", "an", events)
    next(stream)
    stream.close()
    assert "GeneratorExit" in logs(tmp_path)[0] and "TÓM TẮT" in logs(tmp_path)[0]
    with pytest.raises(ZeroDivisionError), tracer.record("job", "lỗi", "an"):
        1 / 0
    with tracer.record("job", "lỗi nhẹ", "an"):
        failed("không xong")
    assert "ZeroDivisionError" in "".join(logs(tmp_path)) and "không xong" in "".join(logs(tmp_path))


def test_off_unwritable_and_old_files(tmp_path):
    with Tracer(None).record("ask", "tắt", "an"), span("node", "x") as step:
        assert step is None
    (tmp_path / "file").write_text("")
    with Tracer(tmp_path / "file").record("ask", "không ghi được", "an"):
        pass
    old = tmp_path / "logs" / "2020-01-01" / "1.log"
    old.parent.mkdir(parents=True)
    old.write_text("cũ")
    os.utime(old, (time.time() - 8 * 86400,) * 2)
    with Tracer(tmp_path / "logs").record("ask", "mới", "an"):
        pass
    assert not old.exists() and len(logs(tmp_path / "logs")) == 1
