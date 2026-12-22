"""Chạy LangChain và SDK thật với một máy chủ giả, để bắt lỗi tham số và cách đọc luồng sự kiện."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.harness import Draft
from app.llm import Citation, ClaudeLLM, LLMError, Source, Text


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
