"""Đưa mọi loại tài liệu về cùng một dạng: danh sách Block theo thứ tự đọc."""
from dataclasses import dataclass, field


class ParseError(Exception):
    """Lỗi hiển thị được cho người dùng."""


@dataclass
class Block:
    kind: str  # "heading" | "text" | "table"
    text: str = ""
    level: int = 0  # chỉ dùng cho heading, từ 1
    rows: list[list[str]] = field(default_factory=list)  # chỉ dùng cho table
    page: int | None = None
    caption: str = ""  # bảng nằm trong ô của bảng khác: tên hàng chứa nó, ví dụ "4.4 Duyệt hồ sơ"


@dataclass
class Parsed:
    title: str
    blocks: list[Block]
    warnings: list[str] = field(default_factory=list)
