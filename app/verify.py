"""Kiểm tra trang wiki bằng code, không dựa vào model tự đánh giá.

Trang chỉ được xuất bản khi: mọi trích dẫn trỏ đúng nguồn của trang, mỗi khối nội dung
có trích dẫn, mọi con số có mặt trong đúng đoạn được trích, và mọi liên kết đều tồn tại.
"""
import html
import re

from .search import fold

CITE = re.compile(r"\[#(\d+)\]")
LINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
NUMBER = re.compile(r"\d+(?:[.,:/]\d+)*")


def _numbers(text: str) -> set[str]:
    """Chuẩn hoá để 5.000.000 = 5,000,000 = 5000000 và 05/2024 = 5/2024."""
    found = set()
    for token in NUMBER.findall(text):
        if re.fullmatch(r"\d{1,3}([.,]\d{3})+", token):
            found.add(re.sub(r"[.,]", "", token))
        else:
            found.add("".join(p if p in ".:/" else p.lstrip("0") or "0"
                              for p in re.split(r"([.:/])", token.replace(",", "."))))
    return found


def _blocks(body: str) -> list[str]:
    """Đoạn văn, từng dòng bảng (trừ tiêu đề cột) và từng nhóm gạch đầu dòng."""
    blocks = []
    for part in re.split(r"\n\s*\n", body):
        lines = [l for l in part.splitlines() if l.strip() and not re.match(r"\s*#{1,6}\s", l)]
        if not lines:
            continue
        if lines[0].lstrip().startswith("|"):
            blocks += [l for l in lines[2:] if l.lstrip().startswith("|")]
            blocks += [l for l in lines if not l.lstrip().startswith("|")]
        else:
            blocks.append("\n".join(lines))
    return blocks


CITES_AFTER_ROW = re.compile(r"(?m)^(\s*\|.*?)\s*\|\s*((?:\[#\d+\][ ,;]*)+)\.?[ \t]*$")
# Chỉ khớp câu nói thẳng là không có mâu thuẫn; mục có nội dung thật phải được giữ.
NO_CONFLICT = re.compile(r"""(?mix)^\#{2,6}[^\n]*chưa\ thống\ nhất[^\n]*\n\s*(?:[-*]\ )?
    không\ (?:có|phát\ hiện)\ (?:điểm\ |nội\ dung\ |thông\ tin\ )?(?:nào\ )?(?:chưa\ thống\ nhất|mâu\ thuẫn)
    (?:\ (?:nào|trong|giữa)[^\n\d,:;]*?)?(?:[ .]|\[\#\d+\])*(?=\n|\Z)""")


def _drop_source_list(body: str, headings: set[str]) -> str:
    """Bỏ mục cuối trang nếu nó chỉ liệt kê lại tên nguồn, dù model đặt tên mục và viết liên kết kiểu gì.

    Dòng có trích dẫn [#id] thật, hoặc có chữ nào ngoài tên nguồn, thì cả mục được giữ để bộ kiểm tra xử lý."""
    start = max((m.start() for m in re.finditer(r"(?m)^#{2,6}\s", body)), default=None)
    lines = [l for l in body[start:].splitlines()[1:] if l.strip()] if start is not None else []
    if not lines:
        return body
    names = {fold(part) for h in headings for part in (h, *h.split(" > "))}
    names |= {re.sub(r"^[\d ]+", "", n) for n in names}
    for line in lines:
        numbered = re.match(r"\s*(?:[-*]\s+)?\[\d+\]", line)
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", re.sub(r"^\s*(?:[-*]|\d+[.)])\s+", "", html.unescape(line)))
        if CITE.search(line) or not (numbered or fold(text) in names):
            return body
    return body[:start]


def tidy(body: str, slugs: set[str], headings: set[str] = frozenset()) -> str:
    """Sửa lỗi trình bày hay gặp ở model nhỏ trước khi kiểm tra. Chỉ đụng tới cách trình bày, không đụng nội dung."""
    body = CITES_AFTER_ROW.sub(lambda m: f"{m[1]} {m[2].strip(' ,;')} |", body)  # trích dẫn nằm ngoài bảng
    body = NO_CONFLICT.sub("", body)  # mục chỉ để nói là không có gì
    body = _drop_source_list(body, headings)
    lines = []
    for line in body.splitlines():
        if LINK.search(line) and not re.search(r"\w", CITE.sub("", LINK.sub("", line))):
            continue  # dòng chỉ gồm liên kết, không có thông tin
        lines.append(LINK.sub(lambda m: m[0] if m[1] in slugs else m[2] or m[1], line))
    kept = []
    for line in reversed(lines):  # bỏ tiêu đề không còn nội dung bên dưới
        level = re.match(r"(#{1,6})\s", line)
        below = next((l for l in reversed(kept) if l.strip()), None)
        next_level = re.match(r"(#{1,6})\s", below) if below else None
        if level and (below is None or next_level and len(next_level[1]) <= len(level[1])):
            continue
        kept.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(reversed(kept))).strip()


def _words(text: str) -> str:
    """Giữ dấu tiếng Việt: chỉ bỏ qua khác biệt về dấu câu và cách trình bày."""
    return f" {' '.join(re.findall(r'[^\W_]+', text.lower()))} "


def cite_verbatim(body: str, sources: dict[int, str]) -> str:
    """Thêm trích dẫn cho khối chép nguyên văn từ đúng một đoạn nguồn mà model quên ghi.

    Không nới bộ kiểm tra: mọi dòng của khối phải có nguyên văn trong đoạn đó, nếu không thì để nguyên."""
    texts = {i: _words(s.split("\n", 1)[-1]) for i, s in sources.items()}

    def source(lines: list[str]) -> int | None:
        wanted = [_words(re.sub(r"^\s*(?:[-*]|\d+[.)])\s+", "", l)) for l in lines]
        if not wanted or any(len(w.split()) < 3 for w in wanted):
            return None
        found = [i for i, text in texts.items() if all(w in text for w in wanted)]
        return found[0] if len(found) == 1 else None

    parts = re.split(r"(\n\s*\n)", body)
    for n, part in enumerate(parts):
        lines = part.splitlines()
        content = [l for l in lines if l.strip() and not re.match(r"\s*#{1,6}\s", l)]
        if not content:
            continue
        if content[0].lstrip().startswith("|"):
            start = lines.index(content[0]) + 2
            for k in range(start, len(lines)):
                line = lines[k].rstrip()
                if line.startswith("|") and line.endswith("|") and not CITE.search(line) and (i := source([line])):
                    lines[k] = f"{line[:-1].rstrip()} [#{i}] |"
            parts[n] = "\n".join(lines)
        elif not CITE.search(part) and (i := source(content)):
            parts[n] = f"{part.rstrip()} [#{i}]"
    return "".join(parts)


def unused_sources(body: str, sources: dict[int, str]) -> list[int]:
    return sorted(sources.keys() - {int(i) for i in CITE.findall(body)})


def quote_sources(ids: list[int], sources: dict[int, str]) -> str:
    """Chép nguyên văn các đoạn nguồn kèm trích dẫn, cho phần model không đưa vào trang."""
    out, previous = [], None
    for i in ids:
        heading, text = sources[i].split("\n", 1)
        if heading != previous:
            out.append(f"## {heading.split(' > ')[-1]}")
            previous = heading
        # Chữ trong tài liệu không được trở thành trích dẫn hay liên kết của wiki.
        for part in text.replace("[#", "[ #").replace("[[", "[ [").split("\n\n"):
            if part.startswith("|"):
                lines = part.split("\n")
                out.append("\n".join(lines[:2] + [f"{l.rstrip()[:-1].rstrip()} [#{i}] |" for l in lines[2:]]))
            elif part.strip():
                out.append(f"{part.rstrip()} [#{i}]")
    return "\n\n".join(out)


def check_page(body: str, sources: dict[int, str], slugs: set[str]) -> list[str]:
    """Trả về danh sách lỗi; rỗng nghĩa là đạt. `sources`: chunk_id -> nội dung."""
    issues = []
    blocks = _blocks(body)
    if not blocks:
        return ["Trang không có nội dung."]
    unknown = {int(i) for i in CITE.findall(body)} - sources.keys()
    if unknown:
        issues.append(f"Trích dẫn không thuộc nguồn của trang: {', '.join(f'[#{i}]' for i in sorted(unknown))}.")
    for slug in {m[0] for m in LINK.findall(body)} - slugs:
        issues.append(f"Liên kết tới trang không tồn tại: [[{slug}]].")
    for i, block in enumerate(blocks):
        cited = [int(c) for c in CITE.findall(block)]
        preview = " ".join(CITE.sub("", block).split())[:90]
        if not cited:
            # Câu dẫn kết thúc bằng ':' được bảo chứng bởi danh sách hoặc bảng ngay sau nó.
            if block.rstrip().endswith(":") and i + 1 < len(blocks) and not _numbers(block):
                continue
            issues.append(f"Thiếu trích dẫn: “{preview}”")
            continue
        plain = re.sub(r"(?m)^\s*\d+[.)]\s", "", LINK.sub(lambda m: m[2] or "", CITE.sub("", block)))
        known = set().union(*(_numbers(sources[c]) for c in cited if c in sources))
        missing = _numbers(plain) - known
        if missing:
            issues.append(f"Số không có trong đoạn được trích ({', '.join(sorted(missing))}): “{preview}”")
    return issues
