"""Mọi lời gọi tới LLM nằm ở đây, qua LangChain. Phần còn lại của app chỉ dùng giao diện LLM.

Chọn nhà cung cấp bằng LLM_PROVIDER: "ollama" (chạy trên máy) hoặc "claude".
"""
import os
import re
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, TypeVar

import anthropic
import httpx
import ollama
import pydantic
from langchain_anthropic import ChatAnthropic
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_ollama import ChatOllama

from .config import Settings
from .search import fold
from .trace import LLMRecorder

T = TypeVar("T", bound=pydantic.BaseModel)

# Khi bộ lọc an toàn từ chối nhầm, API tự chạy lại bằng model dự phòng.
FALLBACK = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


class LLMError(Exception):
    """Lỗi hiển thị được cho người dùng."""


class Truncated(LLMError):
    """Model viết chạm giới hạn độ dài nên kết quả bị cụt."""


@dataclass
class Source:
    """Một nguồn đưa cho model khi trả lời; index trong danh sách là document_index."""
    title: str
    text: str


@dataclass
class Text:
    text: str


@dataclass
class Citation:
    source_index: int
    quote: str


class LLM(Protocol):
    max_chars: int  # lượng chữ nguồn tối đa cho một lần gọi
    small: bool     # model nhỏ: chia việc nhỏ hơn và để code kiểm soát việc chia trang
    links: bool     # có cho model đặt liên kết giữa các trang không
    max_chunks: int # số đoạn tài liệu đưa vào khi trả lời; model nhỏ dễ trả lời sai khi có nhiều đoạn không liên quan

    def structured(self, system: str, prompt: str, schema: type[T], effort: str) -> T: ...

    def answer(self, system: str, history: list[tuple[str, str]], sources: list[Source],
               question: str, effort: str) -> Iterator[Text | Citation]: ...


def _readable(exc: anthropic.APIError) -> LLMError:
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return LLMError("API key của Claude không hợp lệ hoặc không có quyền.")
    if isinstance(exc, anthropic.RateLimitError):
        return LLMError("Claude đang giới hạn lượt gọi. Hãy thử lại sau ít phút.")
    if isinstance(exc, anthropic.APIConnectionError):
        return LLMError("Không kết nối được tới Claude API.")
    return LLMError(f"Claude API báo lỗi: {exc.message}")


class ClaudeLLM:
    max_chars = 200_000
    small = False
    links = True
    max_chunks = 12

    def __init__(self, model: str):
        self.model = model

    def _chat(self, max_tokens: int, effort: str) -> ChatAnthropic:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            raise LLMError("Chưa cấu hình ANTHROPIC_API_KEY.")
        # max_tokens và thinking phải đặt rõ: langchain-anthropic 1.9 chưa có hồ sơ của Opus 5.6, nếu để trống nó tự
        # hạ max_tokens xuống 4096. streaming tránh hết thời gian chờ khi kết quả dài.
        return ChatAnthropic(model=self.model, max_tokens=max_tokens, streaming=True, thinking={"type": "adaptive"},
                             output_config={"effort": effort}, betas=FALLBACK["betas"],
                             model_kwargs={"fallbacks": FALLBACK["fallbacks"]},
                             callbacks=[LLMRecorder(self.model, max_tokens=max_tokens, effort=effort)])

    def structured(self, system: str, prompt: str, schema: type[T], effort: str) -> T:
        # json_schema: Opus 5.5 trở lên không cho ép gọi tool, cách mặc định của LangChain.
        runnable = self._chat(64000, effort).with_structured_output(schema, method="json_schema", include_raw=True)
        reason = ""
        for _ in range(2):  # lỗi schema thường hết khi gửi lại
            try:
                result = runnable.invoke([SystemMessage(system), HumanMessage(prompt)])
            except anthropic.APIError as exc:
                raise _readable(exc) from exc
            stop = result["raw"].response_metadata.get("stop_reason")
            if stop == "refusal":
                raise LLMError("Claude từ chối xử lý nội dung này.")
            if stop == "max_tokens":
                raise Truncated("Claude viết quá dài nên kết quả bị cắt.")
            if stop == "end_turn" and result["parsed"] is not None:
                return result["parsed"]
            reason = "kết quả không đúng cấu trúc" if stop == "end_turn" else stop or "không rõ"
        raise LLMError(f"Claude không trả về kết quả dùng được ({reason}).")

    def answer(self, system, history, sources, question, effort):
        documents = [{
            "type": "document",
            "source": {"type": "text", "media_type": "text/plain", "data": s.text},
            "title": s.title[:250],
            "citations": {"enabled": True},
        } for s in sources]
        messages = [SystemMessage(system)]
        for asked, answered in history:
            messages += [HumanMessage(asked), AIMessage(answered)]
        messages.append(HumanMessage([*documents, {"type": "text", "text": question}]))
        stop = None
        try:
            for chunk in self._chat(16000, effort).stream(messages):
                stop = chunk.response_metadata.get("stop_reason") or stop
                blocks = chunk.content if isinstance(chunk.content, list) else [{"type": "text", "text": chunk.content}]
                for block in blocks:
                    if block.get("type") != "text":
                        continue
                    if block.get("text"):
                        yield Text(block["text"])
                    for cite in block.get("citations") or []:
                        if cite.get("type") == "char_location":
                            yield Citation(cite["document_index"], cite["cited_text"])
        except anthropic.APIError as exc:
            raise _readable(exc) from exc
        if stop == "refusal":
            raise LLMError("Claude từ chối trả lời câu hỏi này.")
        if stop == "max_tokens":
            yield Text("\n\n_(Câu trả lời bị cắt vì quá dài.)_")


# Bị ngắt quá số lần này thì việc nền viết nốt, không thì hỏi dồn dập sẽ làm wiki không bao giờ dựng xong.
MAX_INTERRUPTS = 5
STEP = re.compile(r"\b\d+(?:\.\d+)+(?:\.[a-z]\b)?|\b\d+\.[a-z]\b")


class Turns:
    """Ollama chạy từng lượt một, mà một lượt viết trang mất tới vài phút. Có người hỏi thì việc nền ngắt lượt đang chạy,
    nhường máy, rồi làm lại lượt đó từ đầu."""

    def __init__(self):
        self._free = threading.Condition()
        self._asking = 0
        self._background = ContextVar("background", default=False)

    @contextmanager
    def question(self) -> Iterator[None]:
        with self._free:
            self._asking += 1
        try:
            yield
        finally:
            with self._free:
                self._asking -= 1
                self._free.notify_all()

    @contextmanager
    def background(self) -> Iterator[None]:
        token = self._background.set(True)
        try:
            yield
        finally:
            self._background.reset(token)

    def must_yield(self) -> bool:
        return self._background.get() and self._asking > 0

    def wait(self) -> None:
        if self._background.get():
            with self._free:
                self._free.wait_for(lambda: not self._asking)


TURNS = Turns()


class Interrupted(Exception):
    """Lượt của việc nền bị ngắt để nhường câu hỏi."""


class YieldToQuestion(BaseCallbackHandler):
    raise_error = True  # mặc định LangChain nuốt lỗi trong callback; ném ra được thì kết nối đóng và Ollama dừng ngay

    def on_llm_new_token(self, token, **kwargs) -> None:
        if TURNS.must_yield():
            raise Interrupted("Nhường máy cho câu hỏi")


OLLAMA_CITE_RULE = """

Mỗi tài liệu có một số thứ tự. Sau mỗi ý, ghi số của tài liệu chứa ý đó trong ngoặc vuông, ví dụ: Duyệt trong 2 ngày \
[3]. Chỉ dùng số có trong danh sách tài liệu. Không tự lập mục lục nguồn ở cuối, không viết \
"trích dẫn tài liệu"."""


class OllamaLLM:
    small = True
    links = False  # Qwen 8B bịa thêm câu không có trong nguồn để có chỗ đặt liên kết, và verify.py không bắt được
    max_chunks = 6

    def __init__(self, model: str, base_url: str, num_ctx: int, keep_alive: int = 1800):
        self.model, self.base_url, self.num_ctx, self.keep_alive = model, base_url, num_ctx, keep_alive
        # Ollama tự cắt bỏ phần đầu của prompt dài quá num_ctx mà không báo lỗi, nên phải chặn từ trước.
        # Tiếng Việt tốn khoảng 1 token cho 2 ký tự; một nửa cửa sổ dành cho chỉ dẫn, danh sách trang và câu trả lời.
        self.max_chars = num_ctx

    def _chat(self) -> ChatOllama:
        return ChatOllama(model=self.model, base_url=self.base_url, num_ctx=self.num_ctx, num_predict=self.num_ctx // 3,
                          temperature=0.1, reasoning=False, keep_alive=self.keep_alive, client_kwargs={"timeout": 900},
                          callbacks=[LLMRecorder(self.model, num_ctx=self.num_ctx, num_predict=self.num_ctx // 3, temperature=0.1)])

    def _readable(self, exc: Exception) -> LLMError:
        if isinstance(exc, ollama.ResponseError):
            if exc.status_code == 404:
                return LLMError(f"Ollama chưa có model {self.model}. Chạy: ollama pull {self.model}")
            return LLMError(f"Ollama báo lỗi: {exc.error}")
        if isinstance(exc, httpx.TimeoutException):
            return LLMError("Ollama trả lời quá lâu. Hãy thử lại, hoặc dùng model nhỏ hơn.")
        return LLMError(f"Không kết nối được Ollama tại {self.base_url}. Kiểm tra Ollama đã chạy chưa.")

    def structured(self, system, prompt, schema, effort):
        runnable = self._chat().with_structured_output(schema, method="json_schema", include_raw=True)
        for _ in range(2):
            try:
                result = self._run(runnable, [SystemMessage(system), HumanMessage(prompt)])
            except (ollama.ResponseError, httpx.HTTPError, ConnectionError) as exc:
                raise self._readable(exc) from exc
            # JSON bị cắt giữa chừng vẫn được LangChain đọc thành kết quả "hợp lệ", nên phải xem lý do dừng trước.
            if result["raw"].response_metadata.get("done_reason") == "length":
                raise Truncated(f"{self.model} viết quá dài nên kết quả bị cắt.")
            if result["parsed"] is not None:
                return result["parsed"]
        raise LLMError(f"{self.model} không trả về kết quả đúng cấu trúc.")

    @staticmethod
    def _run(runnable, messages) -> dict:
        for _ in range(MAX_INTERRUPTS):
            TURNS.wait()
            try:
                return runnable.invoke(messages, {"callbacks": [YieldToQuestion()]})
            except Interrupted:
                continue
        return runnable.invoke(messages)

    def answer(self, system, history, sources, question, effort):
        documents = "\n\n".join(f"[{i}] {s.title}\n{s.text}" for i, s in enumerate(sources, 1))
        messages = [SystemMessage(system + OLLAMA_CITE_RULE)]
        for asked, answered in history[-2:]:  # cửa sổ ngữ cảnh nhỏ
            messages += [HumanMessage(asked), AIMessage(answered[:1500])]
        messages.append(HumanMessage(f"<tai_lieu>\n{documents}\n</tai_lieu>\n\nCâu hỏi: {question}"))
        try:
            yield from parse_markers((str(chunk.content) for chunk in self._chat().stream(messages)), sources)
        except (ollama.ResponseError, httpx.HTTPError, ConnectionError) as exc:
            raise self._readable(exc) from exc


MARKER = re.compile(r"\s*\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]")
PARTIAL = re.compile(r"\s*(\[[\d\s,]*)?$")  # đuôi có thể là phần đầu của một dấu [3]


def parse_markers(pieces: Iterable[str], sources: list[Source]) -> Iterator[Text | Citation]:
    """Đổi dấu [3] trong luồng chữ thành Citation. Số không có trong danh sách nguồn bị bỏ."""
    pending, sentence = "", ""

    def release(text: str) -> Iterator[Text]:
        nonlocal sentence
        if text:
            sentence = (sentence + text)[-600:]
            yield Text(text)

    def consume(final: bool) -> Iterator[Text | Citation]:
        nonlocal pending
        while match := MARKER.search(pending):
            yield from release(pending[:match.start()])
            pending = pending[match.end():]
            cited = [int(n) for n in match[1].split(",")]
            for number in cited:
                if 1 <= number <= len(sources):
                    index = better_source(sentence, sources, number - 1) if len(cited) == 1 else number - 1
                    yield Citation(index, closest_passage(sentence, sources[index].text))
        cut = len(pending) if final else PARTIAL.search(pending).start()
        yield from release(pending[:cut])
        pending = pending[cut:]

    for piece in pieces:
        pending += piece
        yield from consume(final=False)
    yield from consume(final=True)


def _words(text: str) -> set[str]:
    """Số bước "4.4", "6.1.2", "4.4.b" là một từ: tách ra thì "4.4" khớp ngang với "4.1"."""
    text = text.lower()
    return set(fold(STEP.sub(" ", text)).split()) | {m.strip(".") for m in STEP.findall(text)}


def _name(text: str) -> str:
    """Tên bước hay tên mục, bỏ dấu đầu dòng và số thứ tự của danh sách để so với ô trong bảng."""
    return fold(re.sub(r"^[\s*-]*(?:\d+[.)]\s*(?!\d))?", "", text))


@dataclass
class Claim:
    """Câu vừa viết trong câu trả lời, dùng để tìm chỗ nói điều đó trong nguồn."""
    weight: dict[str, int]
    name: str

    def match(self, passage: str) -> float:
        """Phần của ý có trong đoạn, thêm điểm khi ý chính là tên ghi trong một ô của bảng."""
        found = sum(self.weight[w] for w in self.weight.keys() & _words(passage)) / (sum(self.weight.values()) or 1)
        cells = passage.strip("| ").split("|") if passage.startswith("|") else []
        return found + 0.2 * (len(self.name) > 3 and any(_name(cell) == self.name for cell in cells))


def _claim(text: str) -> Claim:
    # "4.4. Kiểm tra" là một câu, không cắt ở dấu chấm của số bước.
    said = re.split(r"(?<=[.!?])(?<!\d\.)(?<!\.[a-z]\.)\s|\n", text.strip())
    words = [_words(part) - {"trich", "dan", "nguon", "tai", "lieu", "theo", "xem"} for part in said]
    # "(Trích dẫn tài liệu [1])" đứng riêng một dòng không nói gì: khi đó tính theo cả phần trả lời phía trên.
    chosen = words[-1] if len(words[-1]) > 1 or len(said) == 1 else set().union(*words)
    # Con số nhận ra đúng dòng của bảng nên nặng hơn chữ, trừ số thứ tự do model tự đánh.
    marker = re.match(r"\s*(\d+)[.)]\s", said[-1])
    return Claim({w: 3 if w[0].isdigit() and not (marker and w == marker[1]) else 1 for w in chosen}, _name(said[-1]))


def _passages(text: str) -> list[str]:
    parts = []
    for line in text.splitlines():  # một hàng của bảng luôn giữ nguyên, kể cả khi có dấu chấm ở giữa
        parts += [line] if line.lstrip().startswith("|") else re.split(r"(?<=[.!?;])\s+", line)
    return [p.strip() for p in parts if len(p.strip()) > 3] or [text]


def better_source(text: str, sources: list[Source], cited: int) -> int:
    """Model nhỏ hay ghi một số cho cả danh sách. Chỉ đổi khi một nguồn khác có câu hoặc hàng chứa gần trọn ý vừa viết mà
    nguồn được ghi thì không; trùng vài từ phổ biến không đủ để đổi."""
    claim = _claim(text)
    scores = [max(map(claim.match, _passages(s.text))) for s in sources]
    best = max(scores)
    return cited if best < 0.8 or scores[cited] >= best - 0.12 else scores.index(best)


def closest_passage(text: str, source: str) -> str:
    """Câu hoặc dòng trong nguồn chứa nhiều nhất ý vừa viết. Claude tự trả về đoạn trích, Ollama thì không."""
    claim = _claim(text)
    # Độ dài chỉ để phân định khi khớp gần bằng nhau: hàng dài vẫn phải thắng nếu chứa trọn ý.
    return max(_passages(source), key=lambda p: claim.match(p) - 0.002 * len(_words(p)))


def create_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "claude":
        return ClaudeLLM(settings.claude_model)
    return OllamaLLM(settings.ollama_model, settings.ollama_base_url, settings.ollama_num_ctx, settings.ollama_keep_alive)
