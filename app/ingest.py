"""Lưu tài liệu vào DB. Tải lại bản mới chỉ làm đổi những đoạn thực sự khác."""
import hashlib
import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .changes import looks_like_changes
from .chunking import make_chunks
from .db import Database
from .parsers import Block, Parsed, ParseError
from .parsers.docx import parse_docx
from .parsers.pdf import parse_pdf
from .search import fold, without_urls
from .versions import Choice, compare, flatten, looks_partial, merge, outline

# Mọi file đang được giữ, để không xoá nhầm file còn nơi khác dùng.
FILES = """SELECT document_id, file_path FROM document_versions WHERE file_path IS NOT NULL
           UNION SELECT document_id, file_path FROM change_requests"""


class DocumentMissing(Exception):
    """Tài liệu hoặc phiên bản không còn."""


def parse_file(path: Path, filename: str) -> tuple[str, Parsed]:
    with path.open("rb") as f:
        magic = f.read(8)
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf" and magic.startswith(b"%PDF"):
        return "pdf", parse_pdf(path, filename)
    if suffix == ".docx" and magic.startswith(b"PK"):
        return "docx", parse_docx(path, filename)
    if suffix == ".doc":
        raise ParseError("File .doc đời cũ chưa được hỗ trợ. Hãy lưu lại thành .docx.")
    raise ParseError("Chỉ nhận file .docx hoặc .pdf hợp lệ.")


def mark_pages_dirty(con, chunk_ids: list[int]) -> None:
    con.execute("UPDATE pages SET dirty=true WHERE id IN (SELECT page_id FROM page_sources WHERE chunk_id=ANY(%s))",
                (chunk_ids,))


def _drop_chunks(con, chunk_ids: list[int]) -> None:
    mark_pages_dirty(con, chunk_ids)
    con.execute("DELETE FROM chunks WHERE id=ANY(%s)", (chunk_ids,))


def _lock(con, source_type: str, source_ref: str) -> None:
    """Hai người cập nhật cùng một tài liệu cùng lúc phải xếp hàng."""
    con.execute("SELECT pg_advisory_xact_lock(724002, hashtext(%s))", (f"{source_type}:{source_ref}",))


def save_document(db: Database, parsed: Parsed, *, source_type: str, source_ref: str, user: str,
                  source_url: str | None = None, store: Callable[[], str] | None = None) -> dict:
    """Thêm mới, hoặc ghi đè tài liệu cùng nguồn. Trả về id và số đoạn thêm/bớt.

    `store` cất file gốc và trả về đường dẫn; chỉ được gọi khi tài liệu được nhận."""
    is_file = source_type != "confluence"
    with db.connect() as con:
        _lock(con, source_type, source_ref)
        old = con.execute("SELECT * FROM documents WHERE source_type=%s AND source_ref=%s",
                          (source_type, source_ref)).fetchone()
        if is_file:
            _refuse_silent_overwrite(con, old, source_ref)
        if not old:
            old = con.execute("""INSERT INTO documents (title, source_type, source_ref, content_hash, uploaded_by, version)
                VALUES (%s,%s,%s,'',%s,0) RETURNING *""", (parsed.title, source_type, source_ref, user)).fetchone()
        con.execute("UPDATE documents SET title=%s, source_url=%s WHERE id=%s", (parsed.title, source_url, old["id"]))
        return _write_version(con, {**old, "title": parsed.title}, parsed.blocks, parsed.warnings, user=user,
                              action="overwrite" if old["version"] else "upload",
                              filename=source_ref if is_file else None, file_path=store() if store else None)


def _refuse_silent_overwrite(con, old: dict | None, filename: str) -> None:
    """Tải file theo cách thường không được làm mất phần đã gộp, cũng không tạo bản thứ hai của cùng tài liệu."""
    if old:
        if con.execute("SELECT 1 FROM document_versions WHERE document_id=%s AND version=%s AND merged",
                       (old["id"], old["version"])).fetchone():
            raise ParseError(f"“{old['title']}” đang là bản đã gộp, tải đè sẽ mất phần gộp. Hãy mở tài liệu đó và dùng "
                             "“Cập nhật phiên bản”.")
        return
    used = con.execute("""SELECT d.title, v.version FROM document_versions v JOIN documents d ON d.id=v.document_id
                          WHERE v.filename=%s ORDER BY v.created_at DESC LIMIT 1""", (filename,)).fetchone()
    if used:
        raise ParseError(f"File này đã được dùng cho bản {used['version']} của “{used['title']}”. Hãy mở tài liệu đó và dùng "
                         "“Cập nhật phiên bản”, hoặc đổi tên file nếu đây là tài liệu khác.")


def _write_version(con, doc: dict, blocks: list[Block], warnings: list[str], *, user: str, action: str,
                   filename: str | None, file_path: str | None, merged: bool = False, note: str = "") -> dict:
    """Ghi nội dung mới cho tài liệu, giữ id của đoạn không đổi. Gọi khi đang giữ khoá của tài liệu."""
    chunks = make_chunks(doc["title"], blocks)
    if not chunks:
        raise ParseError("Tài liệu không có nội dung chữ.")
    doc_id = doc["id"]
    content_hash = hashlib.sha256("".join(c.hash for c in chunks).encode()).hexdigest()
    version = doc["version"] + int(doc["content_hash"] != content_hash)
    warnings_json = json.dumps(warnings, ensure_ascii=False)
    con.execute("""UPDATE documents SET file_path=%s, content_hash=%s, warnings=%s, uploaded_by=%s, version=%s,
                   updated_at=now() WHERE id=%s""", (file_path, content_hash, warnings_json, user, version, doc_id))
    # Nội dung không đổi thì không sinh bản mới, chỉ ghi nhận file vừa tải.
    con.execute("""INSERT INTO document_versions (document_id, version, action, filename, file_path, merged, blocks, warnings,
                   note, created_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (document_id, version) DO UPDATE SET filename=excluded.filename, file_path=excluded.file_path,
                   merged=excluded.merged, blocks=excluded.blocks, warnings=excluded.warnings""",
                (doc_id, version, action, filename, file_path, merged,
                 json.dumps([asdict(b) for b in blocks], ensure_ascii=False), warnings_json, note, user))

    existing = defaultdict(list)
    for row in con.execute("SELECT id, hash FROM chunks WHERE document_id=%s ORDER BY ord", (doc_id,)):
        existing[row["hash"]].append(row["id"])
    added = 0
    for ord_, chunk in enumerate(chunks):
        if existing[chunk.hash]:  # giữ nguyên id nên trang wiki liên quan không phải viết lại
            con.execute("UPDATE chunks SET ord=%s, page=%s WHERE id=%s",
                        (ord_, chunk.page, existing[chunk.hash].pop(0)))
            continue
        con.execute(
            """INSERT INTO chunks (document_id, ord, heading, page, text, hash, fts)
               VALUES (%s,%s,%s,%s,%s,%s,to_tsvector('simple', %s))""",
            (doc_id, ord_, chunk.heading, chunk.page, chunk.text, chunk.hash, fold(f"{chunk.heading}\n{without_urls(chunk.text)}")))
        added += 1
    gone = [i for ids in existing.values() for i in ids]
    _drop_chunks(con, gone)
    return {"id": doc_id, "version": version, "added": added, "removed": len(gone), "updated": doc["version"] > 0}


# --- Phiên bản ---

class Update(BaseModel):
    """Cách đưa file mới vào một tài liệu đang có."""
    mode: Literal["overwrite", "merge"] | None = None  # None: để hệ thống gợi ý
    base_version: int | None = None                    # bản mà BA đang nhìn khi chọn
    choices: dict[int, Choice] = {}
    remove: list[int] = []


def get_version(db: Database, doc_id: int, version: int | None = None) -> dict:
    """Một bản của tài liệu, mặc định là bản đang dùng, kèm `parsed` là nội dung của bản đó."""
    with db.connect() as con:
        row = con.execute("""SELECT v.*, d.title, d.source_type, d.source_ref, d.version AS current FROM document_versions v
                             JOIN documents d ON d.id=v.document_id WHERE d.id=%s AND v.version=coalesce(%s, d.version)""",
                          (doc_id, version)).fetchone()
    if not row:
        raise DocumentMissing
    if row["blocks"] is not None:
        blocks = [Block(**b) for b in row["blocks"]]
    elif row["file_path"] and Path(row["file_path"]).exists():
        blocks = parse_file(Path(row["file_path"]), row["filename"])[1].blocks
    else:
        raise ParseError(f"Bản {row['version']} được lưu trước khi có lịch sử phiên bản nên không xem lại được nội dung.")
    return {**row, "parsed": Parsed(row["title"], blocks, row["warnings"])}


def plan_update(db: Database, doc_id: int, new: Parsed, update: Update) -> tuple[dict, dict, list[Block]]:
    """Tính trước kết quả cập nhật, chưa ghi gì. Trả về (bản đang dùng, bản xem trước, nội dung sẽ ghi)."""
    base = get_version(db, doc_id)
    if base["source_type"] == "confluence":
        raise ParseError("Tài liệu Confluence được cập nhật bằng cách lấy lại link ở trang Tài liệu.")
    old_root, new_root = outline(base["parsed"].blocks), outline(new.blocks)
    suggested = "merge" if looks_partial(old_root, new_root) else "overwrite"
    mode = update.mode or suggested
    preview = {"mode": mode, "suggested": "changes" if looks_like_changes(new.blocks) else suggested, "base_version": base["version"], "warnings": new.warnings,
               "sections": [{"index": s.index, "path": s.path} for s in old_root.walk()], "items": [], "unresolved": []}
    if mode == "merge":
        merged = merge(old_root, new_root, update.choices, update.remove)
        preview |= {"items": merged["items"], "unresolved": merged["unresolved"],
                    **compare(old_root, merged["root"], by_index=True)}
        blocks = flatten(merged["root"])
    else:
        preview |= compare(old_root, new_root)
        blocks = new.blocks
    title = base["title"]
    preview["identical"] = [c.hash for c in make_chunks(title, blocks)] == [c.hash for c in make_chunks(title, base["parsed"].blocks)]
    return base, preview, blocks


def apply_update(db: Database, doc_id: int, new: Parsed, update: Update, *, filename: str, store: Callable[[], str],
                 user: str) -> dict:
    base, preview, blocks = plan_update(db, doc_id, new, update)
    if preview["unresolved"]:
        raise ParseError(f"Còn {len(preview['unresolved'])} mục chưa chọn cách xử lý.")
    merged = preview["mode"] == "merge"
    warnings = list(dict.fromkeys(base["warnings"] + new.warnings)) if merged else new.warnings
    note = f"Sửa {preview['changed']}, thêm {preview['added']}, xoá {preview['removed']} mục"
    return replace_content(db, base, update.base_version, blocks, warnings, user=user, action=preview["mode"], filename=filename,
                    file_path=store(), merged=merged, note=note)


def restore_version(db: Database, doc_id: int, version: int, base_version: int, user: str) -> dict:
    """Lấy lại nội dung một bản cũ thành bản mới nhất; các bản ở giữa vẫn còn trong lịch sử."""
    old = get_version(db, doc_id, version)
    return replace_content(db, old, base_version, old["parsed"].blocks, old["warnings"], user=user, action="restore",
                    filename=old["filename"], file_path=old["file_path"], merged=old["merged"], note=f"Khôi phục từ bản {version}")


def replace_content(db: Database, seen: dict, base_version: int | None, blocks: list[Block], warnings: list[str],
                    **details) -> dict:
    """Ghi bản mới nếu tài liệu vẫn đang ở `base_version`."""
    with db.connect() as con:
        _lock(con, seen["source_type"], seen["source_ref"])
        doc = con.execute("SELECT * FROM documents WHERE id=%s", (seen["document_id"],)).fetchone()
        if not doc:
            raise DocumentMissing
        if doc["version"] != base_version:
            raise ParseError("Tài liệu vừa được người khác cập nhật. Hãy mở lại để xem bản mới nhất.")
        return _write_version(con, doc, blocks, warnings, **details)


def delete_document(db: Database, doc_id: int) -> bool:
    with db.connect() as con:
        paths = {r["file_path"] for r in con.execute(f"SELECT file_path FROM ({FILES}) f WHERE document_id=%s", (doc_id,))}
        _drop_chunks(con, [r["id"] for r in con.execute("SELECT id FROM chunks WHERE document_id=%s", (doc_id,))])
        if not con.execute("DELETE FROM documents WHERE id=%s", (doc_id,)).rowcount:
            return False
        shared = {r["file_path"] for r in con.execute(f"SELECT file_path FROM ({FILES}) f WHERE file_path=ANY(%s)", (list(paths),))}
    for path in paths - shared:
        Path(path).unlink(missing_ok=True)
    return True
