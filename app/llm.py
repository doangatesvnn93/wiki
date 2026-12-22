"""Mọi lời gọi tới Claude nằm ở đây, qua LangChain. Phần còn lại của app chỉ dùng giao diện LLM."""
import os
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol, TypeVar

import anthropic
import pydantic
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

T = TypeVar("T", bound=pydantic.BaseModel)

# Khi bộ lọc an toàn từ chối nhầm, API tự chạy lại bằng model dự phòng.
FALLBACK = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


class LLMError(Exception):
    """Lỗi hiển thị được cho người dùng."""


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
    def __init__(self, model: str):
        self.model = model

    def _chat(self, max_tokens: int, effort: str) -> ChatAnthropic:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            raise LLMError("Chưa cấu hình ANTHROPIC_API_KEY.")
        # max_tokens và thinking phải đặt rõ: langchain-anthropic 1.9 chưa có hồ sơ của Opus 5.6, nếu để trống nó tự
        # hạ max_tokens xuống 4096. streaming tránh hết thời gian chờ khi kết quả dài.
        return ChatAnthropic(model=self.model, max_tokens=max_tokens, streaming=True, thinking={"type": "adaptive"},
                             output_config={"effort": effort}, betas=FALLBACK["betas"],
                             model_kwargs={"fallbacks": FALLBACK["fallbacks"]})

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
