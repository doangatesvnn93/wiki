"""Đọc DOCX trực tiếp trên XML.

python-docx bỏ qua chữ trong tracked changes (w:ins) và content control (w:sdt),
hai thứ rất hay gặp trong tài liệu nghiệp vụ, nên ở đây tự duyệt cây XML.
"""
import re
import zipfile
from pathlib import Path

import docx
from docx.oxml.ns import qn

from . import Block, Parsed, ParseError

MAX_UNPACKED = 500 * 1024 * 1024
W_P, W_TBL, W_TR, W_TC = qn("w:p"), qn("w:tbl"), qn("w:tr"), qn("w:tc")
# Nhánh không mang nội dung hiện hành: chữ đã xoá, và bản sao VML của textbox.
SKIP = {qn("w:del"), qn("w:moveFrom"), "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"}


def _text(el) -> str:
    parts: list[str] = []

    def walk(node):
        for child in node:
            if child.tag in SKIP:
                continue
            if child.tag == qn("w:t"):
                parts.append(child.text or "")
            elif child.tag == qn("w:tab"):
                parts.append(" ")
            elif child.tag in (qn("w:br"), qn("w:cr")):
                parts.append("\n")
            else:
                walk(child)
                if child.tag == W_P:  # đoạn lồng trong ô bảng hoặc textbox
                    parts.append("\n")

    walk(el)
    return "".join(parts).strip()


def _children(parent, tag):
    """Con trực tiếp có tag cho trước, kể cả khi bị bọc trong w:sdt hoặc w:ins."""
    for child in parent:
        if child.tag == tag:
            yield child
        elif child.tag in (qn("w:sdt"), qn("w:sdtContent"), qn("w:ins"), qn("w:customXml")):
            yield from _children(child, tag)


def _heading_levels(document) -> dict[str, int]:
    """style_id -> cấp heading, theo outline level, tên style và style cha."""
    levels = {}
    for style in document.styles:
        current, seen = style, 0
        while current is not None and seen < 10:
            outline = current.element.find(f"{qn('w:pPr')}/{qn('w:outlineLvl')}")
            name = re.match(r"heading (\d)", current.name or "", re.I)
            if outline is not None and int(outline.get(qn("w:val"))) < 9:
                levels[style.style_id] = int(outline.get(qn("w:val"))) + 1
                break
            if name:
                levels[style.style_id] = int(name.group(1))
                break
            current, seen = getattr(current, "base_style", None), seen + 1
    return levels


def parse_docx(path: Path, filename: str) -> Parsed:
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise ParseError("File DOCX quá lớn sau khi giải nén.")
        document = docx.Document(str(path))
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError("Không mở được file DOCX. File có thể bị hỏng hoặc đang đặt mật khẩu.") from exc

    levels = _heading_levels(document)
    blocks: list[Block] = []

    def walk(parent):
        for el in parent:
            if el.tag == W_P:
                text = _text(el)
                if not text:
                    continue
                ppr = el.find(qn("w:pPr"))
                style = ppr.find(qn("w:pStyle")) if ppr is not None else None
                outline = ppr.find(qn("w:outlineLvl")) if ppr is not None else None
                level = levels.get(style.get(qn("w:val")), 0) if style is not None else 0
                if outline is not None:
                    value = int(outline.get(qn("w:val")))
                    level = value + 1 if value < 9 else 0
                if level:
                    blocks.append(Block("heading", " ".join(text.split()), level=level))
                else:
                    is_list = ppr is not None and ppr.find(qn("w:numPr")) is not None
                    blocks.append(Block("text", f"- {text}" if is_list else text))
            elif el.tag == W_TBL:
                rows = [[_text(tc) for tc in _children(tr, W_TC)] for tr in _children(el, W_TR)]
                rows = [r for r in rows if any(r)]
                if rows:
                    blocks.append(Block("table", rows=rows))
            elif el.tag not in SKIP:
                walk(el)

    walk(document.element.body)
    if not blocks:
        raise ParseError("File DOCX không có nội dung chữ.")

    warnings = []
    images = sum(1 for _ in document.element.body.iter(qn("w:drawing")))
    if images:
        warnings.append(f"Có {images} hình/sơ đồ chưa được đọc; nội dung trong hình không vào wiki.")
    return Parsed(Path(filename).stem, blocks, warnings)
