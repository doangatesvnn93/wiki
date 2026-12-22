"""Cắt Block thành đoạn vừa phải, giữ đường dẫn tiêu đề và số trang."""
import hashlib
import re
from dataclasses import dataclass

from .parsers import Block

MAX_CHARS = 2000


@dataclass
class Chunk:
    heading: str
    page: int | None
    text: str

    @property
    def hash(self) -> str:
        return hashlib.sha256(f"{self.heading}\0{self.text}".encode()).hexdigest()


def _cell(text: str) -> str:
    return re.sub(r"\s*\n\s*", "; ", text).replace("|", "/")


def _table_parts(rows: list[list[str]]) -> list[str]:
    """Bảng markdown; bảng dài được tách và lặp lại dòng tiêu đề cột."""
    width = max(map(len, rows))
    lines = ["| " + " | ".join(_cell(c) for c in r + [""] * (width - len(r))) + " |" for r in rows]
    header = [lines[0], "|" + " --- |" * width]
    parts, current = [], []
    for line in lines[1:]:
        if current and sum(len(l) + 1 for l in header + current) + len(line) > MAX_CHARS:
            parts.append("\n".join(header + current))
            current = []
        current.append(line)
    parts.append("\n".join(header + current))
    return parts


def _text_parts(text: str) -> list[str]:
    parts = [text]
    for sep in (r"\n", r"(?<=[.;!?])\s", r"\s"):  # ưu tiên cắt ở chỗ tự nhiên nhất
        result = []
        for part in parts:
            if len(part) <= MAX_CHARS:
                result.append(part)
                continue
            current = ""
            joiner = "\n" if sep == r"\n" else " "
            for piece in re.split(sep, part):
                if current and len(current) + len(piece) + 1 > MAX_CHARS:
                    result.append(current)
                    current = piece
                else:
                    current = f"{current}{joiner}{piece}" if current else piece
            result.append(current)
        parts = result
    return parts


def make_chunks(title: str, blocks: list[Block]) -> list[Chunk]:
    chunks: list[Chunk] = []
    path: list[tuple[int, str]] = []
    buffer: list[str] = []
    page: int | None = None

    def flush():
        if buffer:
            heading = " > ".join([title] + [h for _, h in path])
            chunks.append(Chunk(heading, page, "\n\n".join(buffer)))
            buffer.clear()

    for block in blocks:
        if block.kind == "heading":
            flush()
            while path and path[-1][0] >= block.level:
                path.pop()
            path.append((block.level, block.text))
            continue
        for part in _table_parts(block.rows) if block.kind == "table" else _text_parts(block.text):
            if buffer and sum(len(b) + 2 for b in buffer) + len(part) > MAX_CHARS:
                flush()
            if not buffer:
                page = block.page
            buffer.append(part)
    flush()
    return chunks
