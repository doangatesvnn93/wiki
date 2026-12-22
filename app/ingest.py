"""Lưu tài liệu vào DB. Tải lại bản mới chỉ làm đổi những đoạn thực sự khác."""
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from .chunking import make_chunks
from .db import Database
from .parsers import Parsed, ParseError
from .parsers.docx import parse_docx
from .parsers.pdf import parse_pdf
from .search import fold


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


def save_document(db: Database, parsed: Parsed, *, source_type: str, source_ref: str, user: str,
                  source_url: str | None = None, file_path: str | None = None) -> dict:
    """Thêm mới, hoặc cập nhật tài liệu cùng nguồn. Trả về id và số đoạn thêm/bớt."""
    chunks = make_chunks(parsed.title, parsed.blocks)
    if not chunks:
        raise ParseError("Tài liệu không có nội dung chữ.")
    content_hash = hashlib.sha256("".join(c.hash for c in chunks).encode()).hexdigest()
    warnings = json.dumps(parsed.warnings, ensure_ascii=False)

    with db.connect() as con:
        # Hai người tải cùng một tài liệu cùng lúc phải xếp hàng.
        con.execute("SELECT pg_advisory_xact_lock(724002, hashtext(%s))", (f"{source_type}:{source_ref}",))
        old = con.execute("SELECT * FROM documents WHERE source_type=%s AND source_ref=%s",
                          (source_type, source_ref)).fetchone()
        if old:
            doc_id = old["id"]
            changed = old["content_hash"] != content_hash
            con.execute("""UPDATE documents SET title=%s, source_url=%s, file_path=%s, content_hash=%s, warnings=%s,
                           uploaded_by=%s, version=version+%s, updated_at=now() WHERE id=%s""",
                        (parsed.title, source_url, file_path, content_hash, warnings, user, int(changed), doc_id))
        else:
            doc_id = con.execute("""INSERT INTO documents
                (title, source_type, source_ref, source_url, file_path, content_hash, warnings, uploaded_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (parsed.title, source_type, source_ref, source_url, file_path, content_hash, warnings, user)).fetchone()["id"]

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
                (doc_id, ord_, chunk.heading, chunk.page, chunk.text, chunk.hash, fold(f"{chunk.heading}\n{chunk.text}")))
            added += 1
        gone = [i for ids in existing.values() for i in ids]
        _drop_chunks(con, gone)
    return {"id": doc_id, "added": added, "removed": len(gone), "updated": old is not None}


def delete_document(db: Database, doc_id: int) -> bool:
    with db.connect() as con:
        doc = con.execute("SELECT file_path FROM documents WHERE id=%s", (doc_id,)).fetchone()
        if not doc:
            return False
        _drop_chunks(con, [r["id"] for r in con.execute("SELECT id FROM chunks WHERE document_id=%s", (doc_id,))])
        con.execute("DELETE FROM documents WHERE id=%s", (doc_id,))
        shared = doc["file_path"] and con.execute(
            "SELECT 1 FROM documents WHERE file_path=%s", (doc["file_path"],)).fetchone()
    if doc["file_path"] and not shared:
        Path(doc["file_path"]).unlink(missing_ok=True)
    return True
