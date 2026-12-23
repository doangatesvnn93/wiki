"""Lưu và xử lý yêu cầu thay đổi: AI đọc ở việc nền, BA duyệt, áp dụng ngay hoặc tới ngày hiệu lực."""
import json
import logging
import math
from collections.abc import Callable
from dataclasses import asdict
from datetime import date

from pydantic import BaseModel, Field

from .changes import Decision, apply_changes, effective_date, extract, locate, places, settle
from .db import Database
from .ingest import DocumentMissing, get_version, replace_content
from .llm import LLM, LLMError
from .parsers import Block, Parsed, ParseError
from .search import Embedder
from .versions import compare, flatten, outline

logger = logging.getLogger(__name__)
OPEN = ("queued", "ready", "failed", "scheduled")


class Review(BaseModel):
    decisions: list[Decision] = Field(max_length=1000)
    effective_date: date | None = None


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def create(db: Database, doc_id: int, parsed: Parsed, *, filename: str, store: Callable[[], str], user: str) -> int:
    base = get_version(db, doc_id)
    if base["source_type"] == "confluence":
        raise ParseError("Tài liệu Confluence được cập nhật bằng cách lấy lại link ở trang Tài liệu.")
    with db.connect() as con:
        return con.execute("""INSERT INTO change_requests (document_id, base_version, filename, file_path, blocks, warnings,
                              effective_date, created_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                           (doc_id, base["version"], filename, store(), _json([asdict(b) for b in parsed.blocks]),
                            _json(parsed.warnings), effective_date(parsed.blocks), user)).fetchone()["id"]


def _get(db: Database, request_id: int) -> dict:
    with db.connect() as con:
        row = con.execute("""SELECT r.*, d.title, d.version AS current FROM change_requests r JOIN documents d ON d.id=r.document_id
                             WHERE r.id=%s""", (request_id,)).fetchone()
    if not row:
        raise DocumentMissing
    return row


def analyse(db: Database, llm: LLM, embedder: Embedder | None, request_id: int, effort: str, log: Callable[[str], None]) -> None:
    """Việc nền: đọc file bằng AI rồi tìm vị trí. Lỗi thì ghi lại để BA thấy và bấm thử lại."""
    try:
        row = _get(db, request_id)
    except DocumentMissing:
        return log("Tài liệu đã bị xoá.")
    if row["status"] != "queued":
        return
    try:
        changes, unused = extract(llm, [Block(**b) for b in row["blocks"]], effort)
        log(f"Tách được {len(changes)} thay đổi từ {row['filename']}")
        _place(db, embedder, request_id, changes, unused)
    except Exception as exc:
        message = str(exc) if isinstance(exc, (ParseError, LLMError)) else "Lỗi không mong muốn, xem log máy chủ."
        with db.connect() as con:
            con.execute("UPDATE change_requests SET status='failed', error=%s WHERE id=%s AND status='queued'", (message, request_id))
        raise


def _place(db: Database, embedder: Embedder | None, request_id: int, changes: list[dict], unused: list[str]) -> None:
    """Tìm chỗ cho từng thay đổi trong bản mới nhất, và đặt lại các quyết định về chờ duyệt."""
    row = _get(db, request_id)
    base = get_version(db, row["document_id"])
    spots = places(outline(base["parsed"].blocks))
    similarity = _similarity(embedder, [p.text for p in spots])
    decisions = []
    for change in changes:
        change |= locate(change, spots, similarity)
        target = change["targets"][0] if change["targets"] else {}
        decisions.append(settle(Decision(id=change["id"], kind=change["kind"], **target), change, spots).model_dump())
    with db.connect() as con:
        con.execute("""UPDATE change_requests SET status='ready', error='', base_version=%s, changes=%s, unused=%s, decisions=%s
                       WHERE id=%s AND status IN ('queued','ready')""",
                    (base["version"], _json(changes), _json(unused), _json(decisions), request_id))


def _similarity(embedder: Embedder | None, texts: list[str]) -> Callable[[str], list[float]] | None:
    if not embedder:
        return None
    try:
        vectors = [v for i in range(0, len(texts), 32) for v in embedder.documents(texts[i:i + 32])]
    except Exception as exc:  # embedding hỏng thì vẫn tìm được bằng chữ
        logger.warning("Không tính được embedding để tìm vị trí: %s", exc)
        return None
    lengths = [math.hypot(*v) or 1 for v in vectors]

    def similarity(query: str) -> list[float]:
        q = embedder.query(query)
        size = math.hypot(*q) or 1
        return [math.sumprod(q, v) / size / n for v, n in zip(vectors, lengths)]
    return similarity


def relocate(db: Database, embedder: Embedder | None, request_id: int) -> None:
    """Tài liệu gốc đã có bản khác: tìm lại vị trí, không cần gọi AI đọc lại file."""
    row = _get(db, request_id)
    if row["status"] != "ready":
        raise ParseError("Yêu cầu thay đổi này không còn ở bước duyệt.")
    _place(db, embedder, request_id, row["changes"], row["unused"])


def view(db: Database, request_id: int) -> dict:
    row = _get(db, request_id)
    result = {k: row[k] for k in ("id", "document_id", "title", "filename", "warnings", "status", "error", "changes", "unused",
                                  "decisions", "effective_date", "base_version", "current", "applied_version", "created_by",
                                  "created_at")}
    result |= {"stale": row["status"] in ("ready", "scheduled") and row["current"] != row["base_version"], "places": [],
               "preview": None, "problem": ""}
    if row["status"] in ("ready", "scheduled") and not result["stale"]:
        base = outline(get_version(db, row["document_id"], row["base_version"])["parsed"].blocks)
        result["places"] = [{"index": p.index, "kind": p.kind, "section": p.section.path, "text": p.text,
                             "beside": p.beside if p.kind == "cell" else ""} for p in places(base)]
        try:
            result["preview"] = compare(base, _apply(db, row), by_index=True)
        except ParseError as exc:
            result["problem"] = str(exc)
    return result


def _apply(db: Database, row: dict):
    blocks = get_version(db, row["document_id"], row["base_version"])["parsed"].blocks
    return apply_changes(blocks, [Decision(**d) for d in row["decisions"]])


def review(db: Database, request_id: int, data: Review) -> None:
    row = _get(db, request_id)
    if row["status"] != "ready":
        raise ParseError("Yêu cầu thay đổi này không còn ở bước duyệt.")
    if row["current"] != row["base_version"]:
        raise ParseError("Tài liệu gốc vừa có bản mới. Hãy tìm lại vị trí trước khi duyệt tiếp.")
    spots = places(outline(get_version(db, row["document_id"], row["base_version"])["parsed"].blocks))
    changes = {c["id"]: c for c in row["changes"]}
    if len({d.id for d in data.decisions}) != len(data.decisions) or not changes.keys() <= {d.id for d in data.decisions}:
        raise ParseError("Danh sách thay đổi không còn khớp. Hãy tải lại trang.")
    decisions = [settle(d, changes.get(d.id), spots).model_dump() for d in data.decisions]
    with db.connect() as con:
        con.execute("UPDATE change_requests SET decisions=%s, effective_date=%s WHERE id=%s AND status='ready'",
                    (_json(decisions), data.effective_date, request_id))


def approve(db: Database, request_id: int, user: str, timezone: str) -> dict:
    """Áp dụng các thay đổi đã duyệt, hoặc hẹn tới ngày hiệu lực."""
    row = _get(db, request_id)
    if row["status"] != "ready":
        raise ParseError("Yêu cầu thay đổi này không còn ở bước duyệt.")
    if row["current"] != row["base_version"]:
        raise ParseError("Tài liệu gốc vừa có bản mới. Hãy tìm lại vị trí trước khi áp dụng.")
    waiting = sum(d["status"] == "pending" for d in row["decisions"])
    if waiting:
        raise ParseError(f"Còn {waiting} thay đổi chưa duyệt.")
    if not any(d["status"] == "approve" for d in row["decisions"]):
        raise ParseError("Chưa có thay đổi nào được đồng ý.")
    _apply(db, row)  # lỗi thì báo ngay lúc BA còn ở đây, không để tới ngày hiệu lực
    with db.connect() as con:
        later = con.execute("""UPDATE change_requests SET status='scheduled', approved_by=%s WHERE id=%s AND status='ready'
                               AND effective_date > (now() AT TIME ZONE %s)::date RETURNING id""",
                            (user, request_id, timezone)).fetchone()
    return {"scheduled": True} if later else {"scheduled": False, **_write(db, row, user)}


def _write(db: Database, row: dict, user: str) -> dict:
    blocks = flatten(_apply(db, row))
    base = get_version(db, row["document_id"], row["base_version"])
    count = sum(d["status"] == "approve" for d in row["decisions"])
    result = replace_content(db, base, row["base_version"], blocks, list(dict.fromkeys(base["warnings"] + row["warnings"])),
                             user=user, action="change", filename=row["filename"], file_path=row["file_path"], merged=True,
                             note=f"Áp dụng {count} thay đổi")
    with db.connect() as con:
        con.execute("UPDATE change_requests SET status='applied', approved_by=%s, applied_version=%s WHERE id=%s",
                    (user, result["version"], row["id"]))
    return result


def apply_due(db: Database, timezone: str) -> bool:
    """Áp dụng các yêu cầu đã tới ngày. Tài liệu gốc đã đổi thì trả về cho BA duyệt lại, không tự đoán vị trí."""
    with db.connect() as con:
        due = con.execute("""SELECT id FROM change_requests WHERE status='scheduled'
                             AND effective_date <= (now() AT TIME ZONE %s)::date ORDER BY effective_date, id""", (timezone,)).fetchall()
    changed = False
    for item in due:
        try:
            row = _get(db, item["id"])
            result = _write(db, row, row["approved_by"])
            changed |= bool(result["added"] or result["removed"])
        except DocumentMissing:
            continue
        except Exception as exc:  # một yêu cầu lỗi không được làm dừng việc nền
            if not isinstance(exc, ParseError):
                logger.exception("Không áp dụng được yêu cầu thay đổi %s", item["id"])
                exc = "lỗi không mong muốn, xem log máy chủ."
            with db.connect() as con:
                con.execute("UPDATE change_requests SET status='ready', error=%s WHERE id=%s",
                            (f"Tới ngày hiệu lực nhưng chưa áp dụng được: {exc}", item["id"]))
    return changed


def step_back(db: Database, request_id: int) -> str:
    """Đã hẹn ngày thì quay về bước duyệt; chưa hẹn thì huỷ hẳn."""
    with db.connect() as con:
        row = con.execute("""UPDATE change_requests SET status=CASE status WHEN 'scheduled' THEN 'ready' ELSE 'cancelled' END
                             WHERE id=%s AND status=ANY(%s) RETURNING status""", (request_id, list(OPEN))).fetchone()
    if not row:
        raise ParseError("Yêu cầu thay đổi này đã kết thúc.")
    return row["status"]


def retry(db: Database, request_id: int) -> None:
    with db.connect() as con:
        if not con.execute("UPDATE change_requests SET status='queued', error='' WHERE id=%s AND status='failed' RETURNING id",
                           (request_id,)).fetchone():
            raise ParseError("Chỉ đọc lại được khi lần đọc trước bị lỗi.")
