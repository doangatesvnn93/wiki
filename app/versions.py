"""So sánh hai bản tài liệu và gộp file chỉ chứa phần sửa đổi vào bản đang dùng.

Gộp theo mục (tiêu đề), bằng code chứ không bằng AI: chữ trong bản gộp luôn là chữ của một trong hai file.
Mục nào không khớp chắc chắn thì trả về trong `unresolved` để BA chọn, không tự đoán.
"""
import difflib
import io
import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Literal

import docx
from docx.oxml.ns import qn
from pydantic import BaseModel

from .parsers import Block, ParseError

NUMBER = re.compile(r"^(?:(?i:phần|chương|mục|điều|khoản|phụ lục)\s+(?P<a>\d+(?:\.\d+)*|[IVXLC]+)\b\s*[.:)–-]?\s*"
                    r"|(?P<b>\d{1,2}(?:\.\d{1,2})*)(?:[.):](?!\d)\s*|\s+)|(?P<c>[IVXLC]+|[A-Za-z])[.)]\s+)")
OPENING = "Phần mở đầu (trước mục đầu tiên)"
CONTEXT_LINES = 2


class Choice(BaseModel):
    """BA chọn làm gì với một mục trong file sửa đổi."""
    action: Literal["replace", "append", "add", "skip"]
    target: int | None = None  # số thứ tự mục trong bản đang dùng, cho replace và append; None là chưa chọn

    @property
    def complete(self) -> bool:
        return self.action in ("add", "skip") or self.target is not None


@dataclass(eq=False)
class Section:
    heading: str
    level: int
    blocks: list[Block] = field(default_factory=list)  # nội dung riêng, không gồm mục con
    parent: "Section | None" = None
    children: list["Section"] = field(default_factory=list)
    index: int = -1  # thứ tự đọc trong tài liệu; -1 là mục vừa được thêm khi gộp

    def __post_init__(self):
        self.name = unicodedata.normalize("NFC", self.heading)  # để so khớp và hiển thị; `heading` giữ nguyên bản gốc
        m = NUMBER.match(self.name)
        self.number = (m["a"] or m["b"] or m["c"]) if m else ""
        self.key = " ".join(self.name[m.end() if m else 0:].casefold().split()).strip(" .:;") or self.name.casefold()

    @property
    def path(self) -> str:
        names, node = [], self
        while node.parent:
            names.append(node.name)
            node = node.parent
        return " › ".join(reversed(names)) or OPENING

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def lines(self) -> list[str]:
        result = []
        for block in self.blocks:
            rows = [" | ".join(" ".join(c.split()) for c in r) for r in block.rows] if block.kind == "table" else block.text.split("\n")
            rows = [block.caption] + rows if block.caption else rows
            result += [unicodedata.normalize("NFC", " ".join(r.split())) for r in rows if r.strip()]
        return result


def outline(blocks: list[Block]) -> Section:
    """Cây mục. Gốc giữ phần nằm trước tiêu đề đầu tiên."""
    root = node = Section("", 0)
    for block in blocks:
        if block.kind != "heading":
            node.blocks.append(block)
            continue
        while node.parent and node.level >= block.level:
            node = node.parent
        child = Section(block.text, block.level, parent=node)
        node.children.append(child)
        node = child
    for index, section in enumerate(root.walk()):
        section.index = index
    return root


def flatten(root: Section) -> list[Block]:
    blocks = []
    for section in root.walk():
        if section.parent:
            blocks.append(Block("heading", section.heading, level=section.level))
        blocks += section.blocks
    return blocks


# --- So sánh ---

def _pairs(old: list[Section], new: list[Section]) -> dict[Section, Section]:
    """Mục mới -> mục cũ: khớp theo cả đường dẫn trước, rồi theo tiêu đề nếu chỉ có một."""
    def keys(section):
        return (*keys(section.parent), section.key) if section.parent else ()

    pairs, left = {}, list(old)
    for by in (lambda s: (keys(s), s.number), keys):
        for section in new:
            if section not in pairs and (found := next((o for o in left if by(o) == by(section)), None)):
                pairs[section] = found
                left.remove(found)
    for section in new:
        if section not in pairs:
            same = [o for o in left if o.key == section.key]
            if len(same) == 1 and sum(s.key == section.key for s in new if s not in pairs) == 1:
                pairs[section] = same[0]
                left.remove(same[0])
    return pairs


def _line_diff(old: list[str], new: list[str]) -> list[tuple[str, str]]:
    """(" " | "-" | "+" | "…", dòng); đoạn dài không đổi được rút gọn."""
    result = []
    for op, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op != "equal":
            result += [("-", l) for l in old[a:b]] + [("+", l) for l in new[c:d]]
        elif b - a <= 2 * CONTEXT_LINES + 1:
            result += [(" ", l) for l in old[a:b]]
        else:
            result += [(" ", l) for l in old[a:a + CONTEXT_LINES]]
            result.append(("…", f"{b - a - 2 * CONTEXT_LINES} dòng không đổi"))
            result += [(" ", l) for l in old[b - CONTEXT_LINES:b]]
    return result


def compare(old: Section, new: Section, by_index: bool = False) -> dict:
    """Các mục thêm, sửa, xoá. `by_index`: `new` do `merge` tạo ra nên đã biết mục nào là mục nào."""
    before, after = list(old.walk()), list(new.walk())
    if by_index:
        pairs = {s: before[s.index] for s in after if s.index >= 0}
    else:
        pairs = {new: old, **_pairs(before[1:], after[1:])}
    changes, same = [], 0
    for section in after:
        source = pairs.get(section)
        if source is None:
            changes.append({"status": "added", "path": section.path, "lines": [("+", l) for l in section.lines()]})
            continue
        a, b = source.lines(), section.lines()
        if source.name != section.name:
            a, b = [source.name, *a], [section.name, *b]
        if a == b:
            same += 1
        else:
            changes.append({"status": "changed", "path": section.path, "lines": _line_diff(a, b)})
    kept = set(pairs.values())
    changes += [{"status": "removed", "path": s.path, "lines": [("-", l) for l in s.lines()]}
                for s in before if s not in kept]
    return {"changes": changes, "same": same, **{k: sum(c["status"] == k for c in changes) for k in ("added", "changed", "removed")}}


def looks_partial(old: Section, new: Section) -> bool:
    """File mới thiếu hơn nửa số mục của bản đang dùng: nhiều khả năng chỉ chứa phần sửa đổi."""
    before, after = list(old.walk())[1:], list(new.walk())[1:]
    return len(before) >= 3 and len(_pairs(before, after)) < len(before) / 2


# --- Gộp ---

def _match(base: list[Section], patch: Section) -> tuple[dict[Section, Section], dict[Section, list[Section]]]:
    """(mục khớp chắc chắn, các mục gần giống để BA chọn)."""
    sure: dict[Section, Section] = {}
    maybe: dict[Section, list[Section]] = {}
    for section in patch.walk():
        if not section.parent:
            if section.lines() == base[0].lines():
                sure[section] = base[0]
            else:  # phần mở đầu của file sửa đổi thường là bìa hoặc ghi chú, không chắc thuộc về BRD
                maybe[section] = [base[0]]
            continue
        same = [b for b in base[1:] if b.key == section.key]
        # Tên chung như "Mô tả" chỉ tính là khớp khi mục cha cũng khớp.
        near = same if section.parent is patch else [b for b in same if b.parent is sure.get(section.parent)]
        if len(near) > 1:
            near = [b for b in near if b.number == section.number]
        if len(near) == 1 and near[0] not in sure.values():
            sure[section] = near[0]
            continue
        scored = [(b.key == section.key, bool(section.number) and b.number == section.number,
                   difflib.SequenceMatcher(None, section.key, b.key).ratio(), b) for b in base[1:]]
        scored = sorted((s for s in scored if s[0] or s[1] or s[2] >= 0.6), key=lambda s: s[:3], reverse=True)
        maybe[section] = [s[3] for s in scored[:5]]
    return sure, maybe


def merge(base: Section, patch: Section, choices: dict[int, Choice], remove: list[int]) -> dict:
    """Đưa các mục của `patch` vào bản sao của `base`; mục không được nhắc tới giữ nguyên.

    Trả về cây mới, quyết định cho từng mục của file sửa đổi, và số thứ tự các mục còn chờ BA chọn."""
    result = outline(flatten(base))  # cùng thứ tự nên cùng index với base
    nodes = list(result.walk())
    sure, maybe = _match(nodes, patch)
    placed: dict[Section, Section] = dict(sure)
    items, adding, unresolved, replaced, touched = [], [], [], set(), set()

    for section in patch.walk():
        if not section.blocks:
            if section.parent and section not in sure and not section.children:
                adding.append(section)  # mục mới chỉ có tiêu đề
            elif section in sure and not section.children and section.parent and sure[section].blocks:
                items.append({"index": section.index, "path": section.path, "action": "skip", "target": sure[section].index,
                              "candidates": [], "fixed": "Mục này trong file mới không có nội dung, nên nội dung cũ được giữ nguyên."})
            continue
        if section in sure and section.lines() == sure[section].lines():
            continue
        if section.index in choices:
            choice = choices[section.index]
        elif section in sure:
            choice = Choice(action="replace", target=sure[section].index)
        elif maybe[section]:
            choice = None
        else:
            choice = Choice(action="add")
        if not choice or not choice.complete:
            unresolved.append(section.index)
        items.append({"index": section.index, "path": section.path, "action": choice and choice.action,
                      "target": choice and choice.target, "candidates": [b.index for b in maybe.get(section, [])],
                      "lines": section.lines()[:6]})
        if section in sure and (not choice or choice.target != sure[section].index):
            del placed[section]
        if not choice or not choice.complete or choice.action == "skip":
            continue
        if choice.action == "add":
            adding.append(section)
            continue
        if not 0 <= choice.target < len(nodes):
            raise ParseError("Mục được chọn để thay không có trong bản đang dùng.")
        node = placed[section] = nodes[choice.target]
        touched.add(node)
        if choice.action == "append":
            node.blocks = node.blocks + section.blocks
        elif node in replaced:
            raise ParseError(f"Có hai mục cùng thay cho “{node.path}”. Hãy chọn lại một trong hai.")
        else:
            replaced.add(node)
            node.blocks = list(section.blocks)

    for section in adding:
        _add(section, patch, result, placed)
    for item in items:
        if item["action"] == "add":
            node = next(placed[s] for s in patch.walk() if s.index == item["index"])
            siblings = node.parent.children
            at = siblings.index(node)
            item["location"] = f"Sau mục “{siblings[at - 1].name}”" if at else f"Ở đầu “{node.parent.path}”"

    for index in set(remove):
        if not 0 < index < len(nodes):
            raise ParseError("Mục được chọn để xoá không có trong bản đang dùng.")
        node = nodes[index]
        if any(s in touched or s.index < 0 for s in node.walk()):
            raise ParseError(f"Mục “{node.path}” vừa được chọn để xoá, vừa nhận nội dung mới. Hãy bỏ một trong hai.")
        if node in node.parent.children:
            node.parent.children.remove(node)
    # Số trang của hai file khác nhau nên không còn ý nghĩa trong bản gộp.
    for section in result.walk():
        section.blocks = [replace(b, page=None) for b in section.blocks]
    return {"root": result, "items": items, "unresolved": unresolved}


def _order(section: Section) -> tuple[int, ...]:
    return tuple(map(int, section.number.split("."))) if re.fullmatch(r"\d+(\.\d+)*", section.number) else ()


def _add(section: Section, patch: Section, result: Section, placed: dict[Section, Section]) -> None:
    """Đặt mục mới theo số mục, không có số thì cạnh mục anh em gần nhất đã có chỗ, cuối cùng là cuối mục cha."""
    if section in placed:
        return
    if section is patch:  # phần mở đầu: nối vào phần mở đầu đang có
        result.blocks = result.blocks + section.blocks
        placed[section] = result
        return
    siblings = section.parent.children
    at = siblings.index(section)
    home = placed.get(section.parent) if section.parent is not patch else None
    for sibling, step in [(s, 1) for s in reversed(siblings[:at])] + [(s, 0) for s in siblings[at + 1:]]:
        near = placed.get(sibling)
        if near and near.parent and (home is None or near.parent is home):
            parent, position, level = near.parent, near.parent.children.index(near) + step, near.level
            break
    else:
        if section.parent is patch:
            parent = result
        elif home is None:
            _add(section.parent, patch, result, placed)  # mục cha chỉ có tiêu đề hoặc bị bỏ qua: vẫn cần để giữ ngữ cảnh
            parent = placed[section.parent]
        else:
            parent = home
        position = len(parent.children)
        level = parent.children[0].level if parent.children else parent.level + 1
    # File sửa đổi có thể viết các mục không theo thứ tự; khi các mục đang có được đánh số tăng dần thì xếp theo số.
    order = [(_order(s), i) for i, s in enumerate(parent.children) if _order(s)]
    if _order(section) and order and order == sorted(order):
        position = max((i + 1 for number, i in order if number <= _order(section)), default=order[0][1])
    placed[section] = node = Section(section.heading, level, list(section.blocks) if section.blocks else [], parent)
    parent.children.insert(position, node)


# --- Xuất DOCX ---

def to_docx(title: str, blocks: list[Block]) -> bytes:
    """File Word từ nội dung đã đọc: tiêu đề, chữ, danh sách và bảng. Hình và định dạng riêng không có trong đó."""
    def clean(text: str) -> str:
        return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)

    d = docx.Document()
    d.core_properties.title = clean(title)[:255]
    for block in blocks:
        if block.kind == "heading":
            d.add_heading(clean(block.text), min(block.level, 9))
        elif block.kind == "table":
            if block.caption:
                d.add_paragraph(clean(block.caption))
            table = d.add_table(rows=0, cols=max(map(len, block.rows)), style="Table Grid")
            for row in block.rows:
                for cell, text in zip(table.add_row().cells, row):
                    cell.text = clean(text)
        elif block.text.startswith("- "):
            p = d.add_paragraph(clean(block.text[2:]), style="List Bullet")
            # numPr đặt ngay trên đoạn, để parsers/docx.py đọc lại vẫn nhận ra danh sách
            number = p.style.element.find(f"{qn('w:pPr')}/{qn('w:numPr')}/{qn('w:numId')}").get(qn("w:val"))
            numbering = p._p.get_or_add_pPr().get_or_add_numPr()
            numbering.get_or_add_ilvl().val, numbering.get_or_add_numId().val = 0, int(number)
        else:
            d.add_paragraph(clean(block.text))
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()
