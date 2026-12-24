"""Nhật ký chạy: ghi từng bước API, LangGraph, tìm kiếm, SQL, embedding, LLM để xem luồng chạy và tìm chỗ chậm.

Terminal có một dòng cho mỗi bước. Mỗi lượt chạy có một file trong TRACE_DIR với đủ prompt, câu trả lời thô, SQL và tham
số. Không gửi đi đâu; file có nội dung tài liệu và câu hỏi nên chỉ người giữ máy được xem, và tự xoá sau TRACE_DAYS ngày.
Bước hiện tại nằm trong ContextVar; LangGraph và FastAPI tự chép nó sang luồng khác.
"""
import contextvars
import json
import logging
import os
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
from langchain_core.callbacks import BaseCallbackHandler

# LangChain tự gửi nội dung sang LangSmith nếu máy có các biến này. Tài liệu nội bộ không được rời máy theo đường đó.
for name in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ.pop(name, None)

logger = logging.getLogger(__name__)
MAX_TEXT, SAMPLE_ROWS = 4000, 5
KINDS = {"api": "API", "job": "VIỆC NỀN", "ask": "HỎI ĐÁP", "node": "NODE", "search": "TÌM", "sql": "SQL", "embed": "EMBED", "llm": "LLM"}

_current: contextvars.ContextVar["Span | None"] = contextvars.ContextVar("trace_span", default=None)


@dataclass(eq=False)
class Span:
    trace: "Trace"
    id: int
    parent: "Span | None"
    kind: str
    name: str
    began: float
    seconds: float | None = None
    input: Any = None
    output: Any = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    error: str = ""

    @property
    def depth(self) -> int:
        return self.parent.depth + 1 if self.parent else 0

    def finish(self, error: BaseException | None = None) -> None:
        if self.seconds is None:
            self.seconds = time.monotonic() - self.began
            self.error = f"{type(error).__name__}: {error}"[:MAX_TEXT] if error else self.error
            self.trace.finished(self)


def shorten(value: Any, limit: int = MAX_TEXT) -> Any:
    """Bản rút gọn ghi được thành JSON; phần bị cắt được nói rõ."""
    if isinstance(value, str):
        value = value.replace("\0", "")
        return value if len(value) <= limit else f"{value[:limit]}… (còn {len(value) - limit} ký tự)"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        return {str(k): shorten(v, limit) for k, v in list(value.items())[:100]}
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        return [shorten(v, limit) for v in items[:50]] + ([f"… (còn {len(items) - 50} mục)"] if len(items) > 50 else [])
    if hasattr(value, "model_dump"):
        return shorten(value.model_dump(), limit)
    if hasattr(value, "__dataclass_fields__"):
        return shorten({k: getattr(value, k) for k in value.__dataclass_fields__}, limit)
    return shorten(str(value), limit)


def _text(value: Any) -> str:
    """Dễ đọc bằng mắt: mỗi trường một dòng, danh sách các bản ghi thì mỗi bản ghi một dòng, chữ nhiều dòng giữ nguyên."""
    def compact(v):
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)

    if isinstance(value, dict):
        lines = []
        for k, v in value.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                lines += [f"{k}:"] + [f"  {compact(item)}" for item in v]
            else:
                lines.append(f"{k}:\n{v}" if isinstance(v, str) and "\n" in v else f"{k}: {compact(v)}")
        return "\n".join(lines)
    return compact(value)


class Trace:
    """Một lượt chạy. Chưa biết người gọi (`username` None) thì giữ lại, và bỏ nếu không xác thực được."""

    def __init__(self, folder: Path, kind: str, name: str, username: str | None, show_prompts: bool = True):
        self.show_prompts = show_prompts
        self.kind, self.name, self.username = kind, name, username
        self.key, self.began, self.count = uuid4().hex[:6], time.monotonic(), 0
        self.file = folder / f"{datetime.now():%Y-%m-%d}" / f"{datetime.now():%H%M%S}-{kind}-{self.key}.log"
        self.open: dict[int, Span] = {}
        self.done: list[Span] = []
        self.held: list[tuple[str, str]] = []  # (phần ra terminal, phần ra file)
        self.lock, self.broken = threading.Lock(), False

    def start(self, kind: str, name: str, parent: Span | None) -> Span:
        with self.lock:
            self.count += 1
            made = Span(self, self.count, parent, kind, name, time.monotonic())
            self.open[made.id] = made
        return made

    def write(self, line: str, detail: str) -> None:
        with self.lock:
            self.held.append((line, detail))
            if not self.username:
                return
            held, self.held = self.held, []
            for text, _ in held:
                if text:
                    # Chữ trong tài liệu không được điều khiển terminal (đổi màu, xoá màn hình, ghi đè dòng).
                    clean = "".join(c if c in "\n\t" or c.isprintable() else " " for c in text)
                    print("\n".join(f"[{self.key}] {row}" for row in clean.split("\n")), file=sys.stderr, flush=True)
            if self.broken:
                return
            try:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                with self.file.open("a", encoding="utf-8") as out:
                    out.write("".join(text for _, text in held))
            except OSError as exc:  # hỏng nhật ký không được làm hỏng việc chính
                self.broken = True
                logger.warning("Không ghi được nhật ký chạy vào %s: %s", self.file, exc)

    def _title(self, made: Span) -> str:
        inside = f", trong {made.parent.name}" if made.parent and made.parent.parent else ""
        return f"\n===== #{made.id} {KINDS[made.kind]} {made.name} (bắt đầu +{made.began - self.began:.2f}s{inside})\n"

    def asked(self, made: Span) -> None:
        """Ghi prompt ngay khi gửi, để xem được trong lúc model còn đang chạy."""
        messages = "".join(f"--- {m['role']}\n{m['content']}\n" for m in made.input["messages"])
        params = json.dumps(made.input["params"], ensure_ascii=False)
        self.write(f"{self._indent(made)}LLM {made.name} đang chạy…" + self._quoted(f"--- tham số {params}\n{messages}"),
                   f"{self._title(made)}--- tham số\n{params}\n{messages}")

    def _quoted(self, text: str) -> str:
        """Prompt và câu trả lời in kèm ra terminal, thụt vào để phân biệt với các dòng tóm tắt."""
        return "".join(f"\n    | {row}" for row in text.rstrip().split("\n")) if self.show_prompts else ""

    def _indent(self, made: Span) -> str:
        return f"+{time.monotonic() - self.began:7.2f}s {'  ' * made.depth}"

    def finished(self, made: Span) -> None:
        with self.lock:
            self.open.pop(made.id, None)
            self.done.append(made)
        cost = _cost(made)
        line = f"{self._indent(made)}{KINDS[made.kind]} {made.name}  {cost}" + (f"  LỖI {made.error}" if made.error else "")
        if made.kind == "llm":
            answer = _text((made.output or {}).get("text", ""))
            line += self._quoted(f"--- trả lời\n{answer}") if answer else ""
            detail = f"\n===== #{made.id} LLM {made.name} trả lời xong: {cost}\n{answer}\n"
        elif made.parent is None:
            detail = ""
        else:
            detail = f"{self._title(made)}{cost}\n" + "".join(
                f"--- {label}\n{_text(value)}\n" for label, value in (("vào", made.input), ("ra", made.output)) if value is not None)
        self.write(line, detail + (f"--- LỖI\n{made.error}\n" if made.error else ""))
        made.input = made.output = None

    def finish(self) -> None:
        for made in sorted(self.open.values(), key=lambda s: -s.id):  # ví dụ người dùng đóng trình duyệt giữa câu trả lời
            made.error = made.error or "Bị ngắt giữa chừng"
            made.finish()
        # Chỉ cộng các bước lá, để thời gian không bị tính hai lần. Việc chạy song song thì tổng có thể lớn hơn thời gian thật.
        totals, counts = defaultdict(float), defaultdict(int)
        for made in self.done:
            if made.kind in ("llm", "embed", "sql"):
                totals[made.kind] += made.seconds
                counts[made.kind] += 1
        tokens = [sum(getattr(s, side) or 0 for s in self.done) for side in ("tokens_in", "tokens_out")]
        whole = time.monotonic() - self.began
        summary = f"TỔNG {whole:.2f}s: " + ", ".join(f"{KINDS[k]} {counts[k]} lần {totals[k]:.2f}s" for k in ("llm", "embed", "sql"))
        if tokens[0]:
            summary += f"; token vào {tokens[0]}, ra {tokens[1]}"
        steps = "".join(f"{s.began - self.began:8.2f}s {s.seconds:8.2f}s  {'  ' * s.depth}#{s.id} {KINDS[s.kind]} {s.name}\n"
                        for s in sorted(self.done, key=lambda s: s.id))
        self.write(f"{summary}  → {self.file}", f"\n===== TÓM TẮT\n{summary}\n bắt đầu   kéo dài  bước\n{steps}")


def _cost(made: Span) -> str:
    text = f"{made.seconds:.2f}s"
    if made.tokens_in is not None:
        text += f", token vào {made.tokens_in}, ra {made.tokens_out}"
    if made.kind == "llm" and made.output:
        text += "".join(f", {label} {made.output[key]:.2f}s" for label, key in
                        (("nạp model", "load"), ("đọc prompt", "prompt"), ("sinh chữ", "generate")) if key in made.output)
        if made.output.get("stop") not in (None, "stop", "end_turn"):
            text += f", dừng vì {made.output['stop']}"
    if made.kind == "sql" and made.output:
        text += f", {made.output['rows']} dòng"
    return text


class Tracer:
    def __init__(self, folder: Path | None, days: int = 7, show_prompts: bool = True):
        self.folder, self.days, self.show_prompts = folder, days, show_prompts

    def _clean(self) -> None:
        limit = time.time() - self.days * 86400
        for file in self.folder.glob("*/*.log"):
            try:
                if file.stat().st_mtime < limit:
                    file.unlink()
            except OSError:
                continue

    @contextmanager
    def record(self, kind: str, name: str, username: str | None) -> Iterator[None]:
        """Ghi một lượt chạy. `username` None: chỉ ghi nếu sau đó xác thực được người gọi (xem `identify`)."""
        if not self.folder:
            yield
            return
        self._clean()
        trace = Trace(self.folder, kind, name, username, self.show_prompts)
        root = trace.start(kind, " ".join(name.split())[:200], None)
        trace.write(f"{KINDS[kind]} {root.name}", f"{KINDS[kind]}: {name}\nLúc {datetime.now():%d/%m/%Y %H:%M:%S}\n")
        token = _current.set(root)
        failure = None
        try:
            yield
        except BaseException as exc:
            failure = exc
            raise
        finally:
            _current.reset(token)
            for made in [s for s in list(trace.open.values()) if s is not root][::-1]:
                made.error = "Bị ngắt giữa chừng"
                made.finish()
            root.finish(failure)
            trace.finish()

    def stream(self, name: str, username: str, events: Callable[[], Iterator[dict]]) -> Iterator[dict]:
        """Ghi một generator. FastAPI chạy mỗi lần `next` ở một luồng khác, nên phải giữ context riêng."""
        context = contextvars.copy_context()

        def run():
            with self.record("ask", name, username):
                for event in events():
                    if event["type"] == "error":
                        failed(event["message"])
                    yield event
        source = run()
        try:
            while (event := context.run(next, source, None)) is not None:
                yield event
        finally:
            context.run(source.close)


def failed(message: str) -> None:
    """Đánh dấu lượt chạy có lỗi đã được xử lý, không ném ngoại lệ."""
    if made := _current.get():
        made.error = message[:MAX_TEXT]


def identify(username: str) -> None:
    if made := _current.get():
        made.trace.username = made.trace.username or username


@contextmanager
def span(kind: str, name: str, input: Any = None) -> Iterator[Span | None]:
    parent = _current.get()
    made = parent and parent.trace.start(kind, name, parent)
    if not made:
        yield None
        return
    made.input = shorten(input)
    token = _current.set(made)
    failure = None
    try:
        yield made
    except BaseException as exc:
        failure = exc
        raise
    finally:
        _current.reset(token)
        made.output = shorten(made.output)
        made.finish(failure)


def node(name: str, run: Callable[[dict], Any]) -> Callable[[dict], Any]:
    """Bọc một node LangGraph: ghi state đi vào và phần state nó trả về."""
    def traced(state):
        with span("node", name, state) as step:
            result = run(state)
            if step:
                step.output = result
        return result
    return traced


# --- SQL ---

class TracedCursor(psycopg.Cursor):
    """Ghi câu lệnh, tham số, số dòng và vài dòng đầu của kết quả."""

    def execute(self, query, params=None, **kwargs):
        if not _current.get():
            return super().execute(query, params, **kwargs)
        with span("sql", _sql_name(query)) as step:
            if step:
                step.input = {"sql": _tidy(query), "params": shorten(params, 300)}
            super().execute(query, params, **kwargs)
            if step:
                step.output = {"rows": self.rowcount}
                if self.description and self.rowcount > 0:
                    step.output["sample"] = shorten([dict(r) if isinstance(r, dict) else r for r in self.fetchmany(SAMPLE_ROWS)], 300)
                    self.scroll(0, mode="absolute")
        return self

    def executemany(self, query, params_seq, **kwargs):
        if not _current.get():
            return super().executemany(query, params_seq, **kwargs)
        params_seq = list(params_seq)
        with span("sql", _sql_name(query)) as step:
            if step:
                step.input = {"sql": _tidy(query), "params": shorten(params_seq[:2], 300), "runs": len(params_seq)}
            super().executemany(query, params_seq, **kwargs)
            if step:
                step.output = {"rows": self.rowcount}


def _tidy(query) -> str:
    lines = [l.strip() for l in str(query).strip().split("\n")]
    return "\n".join(l for l in lines if l)


def _sql_name(query) -> str:
    return " ".join(str(query).split())[:90]


# --- LLM qua LangChain ---

class LLMRecorder(BaseCallbackHandler):
    """Prompt đúng như gửi đi, câu trả lời thô, số token và thời gian do model báo."""
    def __init__(self, model: str, **settings):
        self.model, self.settings = model, settings
        self.running: dict[Any, Span] = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        parent = _current.get()
        made = parent and parent.trace.start("llm", self.model, parent)
        if not made:
            return
        made.input = {"messages": [{"role": m.type, "content": _text(m.content)} for m in messages[0]], "params": self.settings}
        self.running[run_id] = made
        made.trace.asked(made)

    def on_llm_end(self, response, *, run_id, **kwargs):
        made = self.running.pop(run_id, None)
        if not made:
            return
        message = getattr(response.generations[0][0], "message", None)
        usage = getattr(message, "usage_metadata", None) or {}
        meta = getattr(message, "response_metadata", None) or {}
        made.tokens_in, made.tokens_out = usage.get("input_tokens"), usage.get("output_tokens")
        made.output = {"text": message.content if message else response.generations[0][0].text,
                       "stop": meta.get("done_reason") or meta.get("stop_reason")}
        # Ollama báo thời gian bằng nano giây: nạp model, đọc prompt, sinh chữ
        for label, key in (("load", "load_duration"), ("prompt", "prompt_eval_duration"), ("generate", "eval_duration")):
            if meta.get(key) is not None:
                made.output[label] = meta[key] / 1e9
        made.finish()

    def on_llm_error(self, error, *, run_id, **kwargs):
        if made := self.running.pop(run_id, None):
            made.finish(error)
