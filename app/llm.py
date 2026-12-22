"""Mọi lời gọi tới Claude nằm ở đây. Phần còn lại của app chỉ dùng giao diện LLM."""
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol, TypeVar

import anthropic
import pydantic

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
    def __init__(self, model: str, client: anthropic.Anthropic | None = None):
        self.model = model
        self._client = client

    @property
    def client(self) -> anthropic.Anthropic:
        if self._client is None:
            self._client = anthropic.Anthropic()
        return self._client

    def structured(self, system: str, prompt: str, schema: type[T], effort: str) -> T:
        reason = ""
        for _ in range(2):  # lỗi schema thường hết khi gửi lại
            try:
                with self.client.beta.messages.stream(
                    model=self.model,
                    max_tokens=64000,
                    system=system,
                    messages=[{"role": "user", "content": prompt}],
                    output_config={"effort": effort},
                    output_format=schema,
                    **FALLBACK,
                ) as stream:
                    message = stream.get_final_message()
            except pydantic.ValidationError:
                reason = "kết quả không đúng cấu trúc"
                continue
            except anthropic.APIError as exc:
                raise _readable(exc) from exc
            except TypeError as exc:  # SDK báo thiếu thông tin đăng nhập
                raise LLMError("Chưa cấu hình ANTHROPIC_API_KEY.") from exc
            if message.stop_reason == "end_turn" and message.parsed_output is not None:
                return message.parsed_output
            if message.stop_reason == "refusal":
                raise LLMError("Claude từ chối xử lý nội dung này.")
            reason = message.stop_reason or "không rõ"
        raise LLMError(f"Claude không trả về kết quả dùng được ({reason}).")

    def answer(self, system, history, sources, question, effort):
        documents = [{
            "type": "document",
            "source": {"type": "text", "media_type": "text/plain", "data": s.text},
            "title": s.title[:250],
            "citations": {"enabled": True},
        } for s in sources]
        messages = []
        for asked, answered in history:
            messages += [{"role": "user", "content": asked}, {"role": "assistant", "content": answered}]
        messages.append({"role": "user", "content": [*documents, {"type": "text", "text": question}]})
        try:
            with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=messages,
                output_config={"effort": effort},
                **FALLBACK,
            ) as stream:
                for event in stream:
                    if event.type == "text":
                        yield Text(event.text)
                    elif event.type == "citation" and event.citation.type == "char_location":
                        yield Citation(event.citation.document_index, event.citation.cited_text)
                stop = stream.get_final_message().stop_reason
        except anthropic.APIError as exc:
            raise _readable(exc) from exc
        except TypeError as exc:
            raise LLMError("Chưa cấu hình ANTHROPIC_API_KEY.") from exc
        if stop == "refusal":
            raise LLMError("Claude từ chối trả lời câu hỏi này.")
        if stop == "max_tokens":
            yield Text("\n\n_(Câu trả lời bị cắt vì quá dài.)_")
