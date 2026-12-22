"""Kiểm tra trang wiki bằng code, không dựa vào model tự đánh giá.

Trang chỉ được xuất bản khi: mọi trích dẫn trỏ đúng nguồn của trang, mỗi khối nội dung
có trích dẫn, mọi con số có mặt trong đúng đoạn được trích, và mọi liên kết đều tồn tại.
"""
import re

CITE = re.compile(r"\[#(\d+)\]")
LINK = re.compile(r"\[\[([a-z0-9-]+)(?:\|([^\]]+))?\]\]")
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
