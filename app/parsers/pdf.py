"""Đọc PDF có lớp chữ: tách bảng, đoán heading theo cách đánh số thường gặp."""
import re
from collections import Counter
from pathlib import Path

import pdfplumber

from . import Block, Parsed, ParseError

NUMBERED = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,4})\.?\s+(\S.{0,110})$")
LEGAL = [(re.compile(r"^(Phần|Chương)\s+[\dIVXLC]+\b.{0,120}$", re.I), 1),
         (re.compile(r"^Mục\s+[\dIVXLC]+\b.{0,120}$", re.I), 2),
         (re.compile(r"^Điều\s+\d+\s*[.:].{0,120}$", re.I), 3)]


def _heading_level(line: str) -> int:
    for pattern, level in LEGAL:
        if pattern.match(line):
            return level
    m = NUMBERED.match(line)
    # Dòng kết thúc bằng dấu câu là một ý trong danh sách, không phải tiêu đề.
    if m and m.group(2)[0].isupper() and line[-1] not in ".;,:":
        return m.group(1).count(".") + 1
    return 0


def _repeated_lines(pages: list[list[str]]) -> set[str]:
    """Header/footer: dòng đầu/cuối trang lặp lại ở hơn nửa số trang."""
    if len(pages) < 3:
        return set()
    counts = Counter()
    for lines in pages:
        counts.update({re.sub(r"\d+", "#", l) for l in lines[:2] + lines[-2:]})
    return {l for l, n in counts.items() if n > len(pages) / 2}


def parse_pdf(path: Path, filename: str) -> Parsed:
    pages: list[tuple[list[str], list[list[list[str]]]]] = []
    empty: list[int] = []
    try:
        with pdfplumber.open(path) as pdf:
            for number, page in enumerate(pdf.pages, 1):
                tables = [t for t in page.find_tables() if len(t.rows) > 1]
                boxes = [t.bbox for t in tables]

                def outside(obj, boxes=boxes):
                    x, y = (obj["x0"] + obj["x1"]) / 2, (obj["top"] + obj["bottom"]) / 2
                    return not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in boxes)

                text = page.filter(outside).extract_text() or ""
                lines = [l.strip() for l in text.splitlines() if l.strip()]
                rows = [[[(c or "").strip() for c in r] for r in t.extract()] for t in tables]
                pages.append((lines, rows))
                if not lines and not rows:
                    empty.append(number)
                page.close()
    except Exception as exc:
        raise ParseError("Không mở được file PDF. File có thể bị hỏng hoặc đang đặt mật khẩu.") from exc

    if len(empty) == len(pages):
        raise ParseError("PDF này là bản scan (không có lớp chữ). Hãy OCR trước rồi tải lên lại.")

    repeated = _repeated_lines([p[0] for p in pages])
    blocks: list[Block] = []
    for number, (lines, tables) in enumerate(pages, 1):
        buffer: list[str] = []

        def flush():
            if buffer:
                blocks.append(Block("text", "\n".join(buffer), page=number))
                buffer.clear()

        for i, line in enumerate(lines):
            edge = i < 2 or i >= len(lines) - 2
            if edge and re.sub(r"\d+", "#", line) in repeated:
                continue
            level = _heading_level(line)
            if level:
                flush()
                blocks.append(Block("heading", line, level=level, page=number))
            else:
                buffer.append(line)
        flush()
        for rows in tables:
            blocks.append(Block("table", rows=[r for r in rows if any(r)], page=number))

    warnings = []
    if empty:
        shown = ", ".join(map(str, empty[:20])) + ("..." if len(empty) > 20 else "")
        warnings.append(f"{len(empty)} trang không có chữ (scan hoặc hình), chưa vào wiki: trang {shown}.")
    return Parsed(Path(filename).stem, blocks, warnings)
