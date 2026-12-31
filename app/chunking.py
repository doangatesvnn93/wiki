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
    return re.sub(r"\s*\n\s*", "; ", text).replace("|", r"\|")  # giữ nguyên "||" trong điều kiện


def _split_row(cells: list[str], room: int) -> list[list[str]]:
    """Hàng quá dài: cắt các ô dài theo ý, lặp lại các ô ngắn (số bước, tên bước) để mỗi phần vẫn tự đủ nghĩa."""
    if sum(len(c) + 3 for c in cells) + 1 <= room:
        return [cells]
    short = [c if len(c) <= 200 else "" for c in cells]
    size = max(room - sum(len(c) + 3 for c in short) - 1, 300)
    return [short[:i] + [piece] + short[i + 1:] for i, cell in enumerate(cells) if len(cell) > 200
            for piece in _text_parts(cell, size)] or [cells]


def _table_parts(rows: list[list[str]]) -> list[str]:
    """Bảng markdown; bảng dài được tách và lặp lại dòng tiêu đề cột."""
    width = max(map(len, rows))
    cells = [[_cell(c) for c in r + [""] * (width - len(r))] for r in rows]
    header = ["| " + " | ".join(cells[0]) + " |", "|" + " --- |" * width]
    room = MAX_CHARS - sum(len(h) + 1 for h in header)
    lines = ["| " + " | ".join(r) + " |" for row in cells[1:] for r in _split_row(row, room)]
    parts, current = [], []
    for line in lines:
        if current and sum(len(l) + 1 for l in header + current) + len(line) > MAX_CHARS:
            parts.append("\n".join(header + current))
            current = []
        current.append(line)
    parts.append("\n".join(header + current))
    return parts


def _text_parts(text: str, limit: int = MAX_CHARS) -> list[str]:
    parts = [text]
    for sep in (r"\n", r"(?<=[.;!?])\s", r"\s"):  # ưu tiên cắt ở chỗ tự nhiên nhất
        result = []
        for part in parts:
            if len(part) <= limit:
                result.append(part)
                continue
            current = ""
            joiner = "\n" if sep == r"\n" else " "
            for piece in re.split(sep, part):
                if current and len(current) + len(piece) + 1 > limit:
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

    def flush(caption: str = ""):
        if buffer:
            heading = " > ".join([title] + [h for _, h in path] + ([caption] if caption else []))
            chunks.append(Chunk(heading, page, "\n\n".join(buffer)))
            buffer.clear()

    for block in blocks:
        if block.kind == "heading":
            flush()
            while path and path[-1][0] >= block.level:
                path.pop()
            path.append((block.level, block.text))
            continue
        if block.caption:
            flush()
        for part in _table_parts(block.rows) if block.kind == "table" else _text_parts(block.text):
            if buffer and sum(len(b) + 2 for b in buffer) + len(part) > MAX_CHARS:
                flush(block.caption)
            if not buffer:
                page = block.page
            buffer.append(part)
        if block.caption:
            flush(block.caption)
    flush()
    return chunks
