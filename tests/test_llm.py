"""Chạy LangChain và SDK thật với một máy chủ giả, để bắt lỗi tham số và cách đọc luồng sự kiện."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

import pytest

from app.harness import Draft
from app.llm import TURNS, Citation, ClaudeLLM, LLMError, OllamaLLM, Source, Text, Truncated, better_source, closest_passage, parse_markers


def sse(blocks, stop="end_turn"):
    events = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
               "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}]
    for i, (text, cite) in enumerate(blocks):
        events.append({"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": "", "citations": [] if cite else None}})
        events.append({"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": text}})
        if cite:
            events.append({"type": "content_block_delta", "index": i, "delta": {"type": "citations_delta", "citation": cite}})
        events.append({"type": "content_block_stop", "index": i})
    events += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}, {"type": "message_stop"}]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


@pytest.fixture
def server(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            srv = self.server
            srv.path = self.path
            srv.requests.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers["content-length"])))))
            body = srv.replies.pop(0)
            self.send_response(srv.status)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    srv.requests, srv.replies, srv.status = [], [], 200
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    srv.llm = ClaudeLLM("claude-opus-5-6")
    yield srv
    srv.shutdown()


def test_structured_retries_bad_json_and_parses(server):
    server.replies = [sse([('{"body": ', None)], "schema_enforcement_failed"), sse([('{"body": "xin chào"}', None)])]
    assert server.llm.structured("hệ thống", "nội dung", Draft, "medium").body == "xin chào"
    headers, body = server.requests[1]
    assert body["output_config"]["effort"] == "medium" and body["output_config"]["format"]["type"] == "json_schema"
    assert body["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in headers["anthropic-beta"]
    assert "temperature" not in body and "tool_choice" not in body and body["max_tokens"] == 64000


def test_answer_streams_text_and_citations(server):
    cite = {"type": "char_location", "cited_text": "2 ngày", "document_index": 1, "document_title": "B", "start_char_index": 0, "end_char_index": 6}
    server.replies = [sse([("Duyệt trong ", None), ("2 ngày", cite)])]
    out = list(server.llm.answer("s", [("hỏi", "đáp")], [Source("A", "a"), Source("B", "2 ngày")], "bao lâu?", "medium"))
    assert out == [Text("Duyệt trong "), Text("2 ngày"), Citation(1, "2 ngày")]
    messages = server.requests[0][1]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert [b["type"] for b in messages[-1]["content"]] == ["document", "document", "text"]


def test_refusal_is_reported(server):
    server.replies = [sse([("", None)], "refusal")]
    with pytest.raises(LLMError, match="từ chối"):
        list(server.llm.answer("s", [], [Source("A", "a")], "?", "low"))


def test_bad_key_is_reported(server):
    server.status = 401
    server.replies = [b'{"type":"error","error":{"type":"authentication_error","message":"x"}}'] * 2
    with pytest.raises(LLMError, match="API key"):
        server.llm.structured("s", "p", Draft, "low")
    with pytest.raises(LLMError, match="API key"):
        list(server.llm.answer("s", [], [Source("A", "a")], "?", "low"))


def test_missing_key_is_reported(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        ClaudeLLM("claude-opus-5-6").structured("s", "p", Draft, "low")


# --- Ollama ---

def ndjson(*parts):
    lines = [{"model": "qwen3:8b", "created_at": "2026-01-01T00:00:00Z", "message": {"role": "assistant", "content": p}, "done": False} for p in parts]
    lines.append({"model": "qwen3:8b", "created_at": "2026-01-01T00:00:00Z", "message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"})
    return "\n".join(map(json.dumps, lines)).encode() + b"\n"


@pytest.fixture
def qwen(server):
    server.qwen = OllamaLLM("qwen3:8b", f"http://127.0.0.1:{server.server_port}", 8192)
    return server


def test_ollama_structured(qwen):
    qwen.replies = [ndjson("khong phai json"), ndjson('{"body": ', '"xin chào"}')]
    assert qwen.qwen.structured("s", "p", Draft, "medium").body == "xin chào"
    body = qwen.requests[0][1]
    assert qwen.path == "/api/chat" and body["think"] is False and body["options"]["num_ctx"] == 8192
    assert body["keep_alive"] == 1800  # nạp lại model mất nhiều giây
    assert body["format"]["properties"]["body"]["type"] == "string"


def test_ollama_answer_turns_markers_into_citations(qwen):
    qwen.replies = [ndjson("Duyệt trong 2 ngày [", "2", "]. Xem [ghi chú] [9].")]
    out = list(qwen.qwen.answer("s", [], [Source("A", "Phí 5.000"), Source("B", "Nộp đơn.\nDuyệt trong 2 ngày làm việc.")], "?", "low"))
    assert "".join(e.text for e in out if isinstance(e, Text)) == "Duyệt trong 2 ngày. Xem [ghi chú]."
    assert [e for e in out if isinstance(e, Citation)] == [Citation(1, "Duyệt trong 2 ngày làm việc.")]


def test_markers_do_not_depend_on_how_the_stream_is_cut():
    text = "Ý một [1, 2].\n- Ý hai [2]\n[3"
    sources = [Source("A", "Ý một"), Source("B", "Ý hai")]
    results = {tuple((type(e).__name__, getattr(e, "source_index", None)) for e in parse_markers(cut, sources) if isinstance(e, Citation))
               for cut in ([text], list(text), [text[:8], text[8:]])}
    texts = {"".join(e.text for e in parse_markers(cut, sources) if isinstance(e, Text)) for cut in ([text], list(text))}
    assert results == {(("Citation", 0), ("Citation", 1), ("Citation", 1))} and texts == {"Ý một.\n- Ý hai\n[3"}


def test_ollama_errors_say_what_to_do(qwen):
    qwen.status, qwen.replies = 404, [b'{"error":"model not found"}']
    with pytest.raises(LLMError, match="ollama pull qwen3:8b"):
        qwen.qwen.structured("s", "p", Draft, "low")
    with pytest.raises(LLMError, match="Không kết nối được Ollama"):
        list(OllamaLLM("qwen3:8b", "http://127.0.0.1:9", 8192).answer("s", [], [], "?", "low"))


def test_quote_picks_the_table_row_not_the_header():
    table = "| Gói | Mỗi giao dịch (VND) | Mỗi ngày (VND) |\n| --- | --- | --- |\n| Nâng cao | 300.000.000 | 500.000.000 |\n| Ưu tiên | 1.000.000.000 | 3.000.000.000 |"
    assert closest_passage("Hạn mức mỗi giao dịch của gói Ưu tiên là 1.000.000.000 VND", table).startswith("| Ưu tiên")


def test_cut_off_output_is_not_accepted(qwen):
    """LangChain đọc được cả JSON bị cắt giữa chừng, nên bản cụt từng được lưu như bản đủ."""
    qwen.replies = [ndjson('{"body": "Một nửa').replace(b'"stop"', b'"length"')]
    with pytest.raises(Truncated):
        qwen.qwen.structured("s", "p", Draft, "low")
    qwen.replies = [sse([('{"body": "Một nửa', None)], "max_tokens")]
    with pytest.raises(Truncated):
        qwen.llm.structured("s", "p", Draft, "low")


def test_bare_source_line_quotes_what_the_answer_said():
    source = "| 14 | Tính lại lãi | • Áp dụng cho kênh trực tiếp; • Cập nhật lịch trả nợ theo lãi mới |\n| 15 | Kiểm tra | • Người duyệt sửa (nếu có) |"
    answer = "Bước 14:\n• Áp dụng cho kênh trực tiếp;\n• Cập nhật lịch trả nợ theo lãi mới.\n(Trích dẫn tài liệu"
    assert "Người duyệt" not in closest_passage(answer, source) and "nếu có" not in closest_passage(answer, source)


def test_wrong_number_is_moved_to_the_source_that_says_it():
    """Qwen ghi [1] cho cả 21 bước dù bảng nằm ở bốn tài liệu."""
    sources = [Source("Phạm vi", "Áp dụng cho quy trình duyệt"), Source("Bảng", "| 1 | Kiểm tra trùng | Hệ thống |\n| 2 | Lấy thông tin | Hệ thống |"),
               Source("Bảng", "| 12 | Xác định cấp duyệt | Hệ thống |"), Source("Bảng mới", "| 1 | Kiểm tra trùng | Không đổi |")]
    assert better_source("1. Kiểm tra trùng", sources, 0) == 1 and better_source("12. Xác định cấp duyệt", sources, 1) == 2
    assert better_source("1. Kiểm tra trùng", sources, 3) == 3  # số model ghi đúng thì giữ
    assert better_source("Câu tóm lại không khớp nguồn nào", sources, 2) == 2


def test_background_work_stops_for_a_question_and_starts_over():
    """Ngắt phải đóng được kết nối tới Ollama, không thì model vẫn viết tiếp và câu hỏi vẫn phải chờ."""
    calls, first_closed, writing = [], threading.Event(), threading.Event()

    class Ollama(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(self.path)
            self.send_response(200)
            self.end_headers()
            if len(calls) > 1:
                self.wfile.write(ndjson('{"body": ', '"xong"}'))
                return
            try:
                for _ in range(1000):
                    self.wfile.write(ndjson("chữ ").splitlines()[0] + b"\n")
                    writing.set()
                    time.sleep(0.01)
            except OSError:
                first_closed.set()

        def log_message(self, *args):
            pass

    srv, out = ThreadingHTTPServer(("127.0.0.1", 0), Ollama), []
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def work():
        with TURNS.background():
            out.append(OllamaLLM("q", f"http://127.0.0.1:{srv.server_port}", 8192).structured("s", "p", Draft, "low"))

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    assert writing.wait(10)
    with TURNS.question():
        assert not TURNS.must_yield()  # chính câu hỏi thì không phải nhường
        assert first_closed.wait(5)
        thread.join(0.3)
        assert thread.is_alive() and len(calls) == 1  # việc nền đứng chờ tới khi trả lời xong
    thread.join(10)
    srv.shutdown()
    assert out[0].body == "xong" and len(calls) == 2


def test_quote_keeps_the_whole_row_and_the_exact_step_number():
    table = """| STT | Bước | Nơi xử lý |
| --- | --- | --- |
| 4 | 4.1. Kiểm tra hạn mức. Ghi kết quả | Hệ thống |
| 9 | 4.4. Kiểm tra lần cuối. Ghi kết quả | Hệ thống |
| 10 | 5.0. Xác định cấp duyệt | Hệ thống |
| 11 | 6.0. Lấy danh sách cấp duyệt | Hệ thống |"""
    assert closest_passage("- 4.4. Kiểm tra lần cuối", table).startswith("| 9 |")
    assert closest_passage("11. 6.0. Lấy danh sách cấp duyệt", table) == "| 11 | 6.0. Lấy danh sách cấp duyệt | Hệ thống |"
    other = Source("Bảng", "| 20 | 4.1.4. Kiểm tra lần cuối | Hệ thống |")
    assert better_source("4.4. Kiểm tra lần cuối", [other, Source("Bảng", table)], 0) == 1


def test_common_words_do_not_move_a_correct_citation():
    scope = Source("Phạm vi", "Áp dụng cho hồ sơ vay mới tại quầy.")
    row = "| 1 | Kiểm tra trùng | " + "Hệ thống tìm các hồ sơ của khách hàng có áp dụng cho sản phẩm vay và là hồ sơ mới. " * 3 + "|"
    assert better_source("Quy trình này áp dụng cho các hồ sơ vay mới của khách hàng tại chi nhánh", [scope, Source("Bảng", row)], 0) == 0


def test_step_is_cited_from_its_own_long_row():
    detail = " ".join(f"điều kiện {w}" for w in "một hai ba bốn năm sáu bảy tám chín mười đỏ xanh vàng tím nâu đen trắng cam hồng xám".split())
    table = f"""| STT | Bước | Mô tả |
| 3 | 3.0. Lấy hạn mức tạm tính | {detail} |
| 4 | 4.0. Lấy hạn mức cuối | Ngắn |"""
    sources = [Source("Phạm vi", "Sửa bước 3.0. Lấy hạn mức tạm tính"), Source("Khác", "| 9 | Đóng hồ sơ | |"), Source("Bảng", table)]
    assert closest_passage("3. 3.0. Lấy hạn mức tạm tính", table).startswith("| 3 |")
    assert better_source("3. 3.0. Lấy hạn mức tạm tính", sources, 1) == 2  # hàng của bước, không phải câu chỉ nhắc tên bước
    assert better_source("18. Lấy hạn mức cuối", sources, 1) == 2
