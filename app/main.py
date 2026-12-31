"""API và giao diện web."""
import hashlib
import json
import os
import tempfile
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import change_requests
from .auth import TokenVerifier, current_user, require
from .config import load_settings
from .db import Database
from .ingest import (DocumentMissing, Update, apply_update, delete_document, get_version, parse_file, plan_update,
                     restore_version, save_document)
from .jobs import Worker
from .llm import LLM, create_llm
from .parsers import ParseError
from .qa import Assistant
from .search import Embedder, OllamaEmbedder, Search, index_page
from .trace import Tracer, failed
from .versions import compare, outline, to_docx

WEB = Path(__file__).resolve().parent.parent / "web" / "dist"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class ConfluenceImport(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    children: bool = False


class Restore(BaseModel):
    base_version: int  # bản mới nhất mà BA đang nhìn thấy


class PageEdit(BaseModel):
    body: str = Field(min_length=1, max_length=500_000)


class PageAction(BaseModel):
    action: Literal["approve", "unlock"]


class Ask(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    conversation: str = Field(min_length=8, max_length=64)


class Feedback(BaseModel):
    value: Literal[-1, 1]


def create_app(llm: LLM | None = None, embedder: Embedder | None = None, start_worker: bool = True,
               confluence_transport=None) -> FastAPI:
    settings = load_settings()
    db = Database(settings.database_url)
    llm = llm or create_llm(settings)
    if embedder is None and settings.embedding_model:
        embedder = OllamaEmbedder(settings.embedding_model, settings.ollama_base_url, settings.ollama_keep_alive)
    search = Search(db, embedder)
    tracer = Tracer(settings.trace_dir, settings.trace_days, settings.trace_prompts)
    worker = Worker(db, llm, search, settings, confluence_transport, tracer)
    assistant = Assistant(db, llm, search, settings)

    @asynccontextmanager
    async def lifespan(app):
        if start_worker:
            worker.start()
        yield
        worker.stop()
        db.close()

    app = FastAPI(title="Wiki nghiệp vụ", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.worker, app.state.verifier = db, worker, TokenVerifier(settings)

    @app.exception_handler(ParseError)
    def unreadable(_, exc: ParseError):
        return JSONResponse({"detail": str(exc)}, 422)

    @app.exception_handler(DocumentMissing)
    def missing(_, exc: DocumentMissing):
        return JSONResponse({"detail": "Không tìm thấy."}, 404)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; connect-src 'self' {settings.keycloak_url}; img-src 'self' data:; object-src 'none'; "
            f"base-uri 'none'; form-action 'self' {settings.keycloak_url}; frame-ancestors 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.middleware("http")
    async def record_writes(request: Request, call_next):
        """Ghi nhật ký các lệnh thay đổi dữ liệu. Lệnh xem thì bỏ qua cho đỡ nhiễu; hỏi đáp tự ghi vì trả lời dần."""
        if request.method in ("GET", "HEAD", "OPTIONS") or request.url.path == "/api/ask":
            return await call_next(request)
        with tracer.record("api", f"{request.method} {request.url.path}", None):
            response = await call_next(request)
            if response.status_code >= 400:
                failed(f"HTTP {response.status_code}")
            return response

    viewer, editor = Depends(current_user), Depends(require("editor"))

    def rows(sql: str, *args) -> list[dict]:
        with db.connect() as con:
            return con.execute(sql, args or None).fetchall()

    def one(sql: str, *args) -> dict:
        found = rows(sql, *args)
        if not found:
            raise HTTPException(404, "Không tìm thấy.")
        return found[0]

    # --- Đăng nhập: do Keycloak lo, ở đây chỉ cho giao diện biết phải tới đâu ---

    @app.get("/api/config")
    def config():
        return {"url": settings.keycloak_url, "realm": settings.keycloak_realm, "clientId": settings.keycloak_client_id}

    @app.get("/api/me")
    def me(user=viewer):
        return user

    # --- Tài liệu ---

    @app.get("/api/documents")
    def documents(_=viewer):
        return rows("""SELECT d.id, d.title, d.source_type, d.source_ref, d.source_url, d.version, d.warnings,
                        d.uploaded_by, d.updated_at, count(c.id) AS chunks,
                        count(*) FILTER (WHERE c.state='assigned') AS assigned, count(*) FILTER (WHERE c.state='skipped') AS skipped,
                        count(*) FILTER (WHERE c.state='uncovered') AS uncovered, count(*) FILTER (WHERE c.state='new') AS new
                        FROM documents d LEFT JOIN chunks c ON c.document_id=d.id
                        GROUP BY d.id ORDER BY d.updated_at DESC, d.id DESC""")

    @contextmanager
    def received(file: UploadFile):
        """Đọc file tải lên. Cho (tên, loại, nội dung, hàm giữ file lại); không gọi hàm đó thì file bị xoá."""
        filename = Path((file.filename or "").replace("\\", "/")).name
        limit, size, digest = settings.max_upload_mb * 1024 * 1024, 0, hashlib.sha256()
        fd, tmp = tempfile.mkstemp(dir=settings.upload_dir)
        path = Path(tmp)
        try:
            with os.fdopen(fd, "wb") as out:
                while block := file.file.read(1024 * 1024):
                    size += len(block)
                    if size > limit:
                        raise HTTPException(413, f"File vượt quá {settings.max_upload_mb} MB.")
                    digest.update(block)
                    out.write(block)
            source_type, parsed = parse_file(path, filename)

            def keep() -> str:
                stored = settings.upload_dir / f"{digest.hexdigest()}.{source_type}"
                path.replace(stored)
                return str(stored)
            yield filename, source_type, parsed, keep
        finally:
            path.unlink(missing_ok=True)

    def rebuild_if_changed(result: dict, user: dict) -> dict:
        changed = result["added"] or result["removed"]
        return {**result, "job": worker.enqueue("build", user["username"]) if changed else None}

    @app.post("/api/documents")
    def upload(file: UploadFile, user=editor):
        with received(file) as (filename, source_type, parsed, keep):
            result = save_document(db, parsed, source_type=source_type, source_ref=filename, store=keep,
                                   user=user["username"])
        return {**rebuild_if_changed(result, user), "warnings": parsed.warnings}

    # --- Phiên bản của một tài liệu ---

    def update_options(options: str = Form("{}", max_length=200_000)) -> Update:
        try:
            return Update.model_validate_json(options)
        except ValidationError:
            raise HTTPException(422, "Lựa chọn cập nhật không hợp lệ.")

    @app.post("/api/documents/{doc_id}/preview")
    def preview_update(doc_id: int, file: UploadFile, options: Update = Depends(update_options), _=editor):
        with received(file) as (_name, _type, parsed, _keep):
            return plan_update(db, doc_id, parsed, options)[1]

    @app.post("/api/documents/{doc_id}/versions")
    def update_document(doc_id: int, file: UploadFile, options: Update = Depends(update_options), user=editor):
        with received(file) as (filename, _type, parsed, keep):
            result = apply_update(db, doc_id, parsed, options, filename=filename, store=keep, user=user["username"])
        return rebuild_if_changed(result, user)

    @app.get("/api/documents/{doc_id}/versions")
    def versions(doc_id: int, _=editor):
        one("SELECT id FROM documents WHERE id=%s", doc_id)
        return rows("""SELECT version, action, filename, merged, note, created_by, created_at,
                       merged OR file_path IS NOT NULL AS has_file, blocks IS NOT NULL OR file_path IS NOT NULL AS readable
                       FROM document_versions WHERE document_id=%s ORDER BY version DESC""", doc_id)

    @app.get("/api/documents/{doc_id}/versions/{version}/changes")
    def version_changes(doc_id: int, version: int, _=editor):
        """Từ bản này tới bản đang dùng đã đổi những gì."""
        old, now = get_version(db, doc_id, version), get_version(db, doc_id)
        return compare(outline(old["parsed"].blocks), outline(now["parsed"].blocks))

    @app.post("/api/documents/{doc_id}/versions/{version}/restore")
    def restore(doc_id: int, version: int, data: Restore, user=editor):
        return rebuild_if_changed(restore_version(db, doc_id, version, data.base_version, user["username"]), user)

    # --- Yêu cầu thay đổi: hiện trạng, sửa thành ---

    @app.post("/api/documents/{doc_id}/changes")
    def request_changes(doc_id: int, file: UploadFile, user=editor):
        with received(file) as (filename, _type, parsed, keep):
            request_id = change_requests.create(db, doc_id, parsed, filename=filename, store=keep, user=user["username"])
        worker.enqueue("changes", user["username"], {"id": request_id})
        return {"id": request_id}

    @app.get("/api/documents/{doc_id}/changes")
    def open_changes(doc_id: int, _=editor):
        """Các yêu cầu chưa kết thúc của một tài liệu."""
        return rows("""SELECT id, filename, status, effective_date, created_by, created_at FROM change_requests
                       WHERE document_id=%s AND status=ANY(%s) ORDER BY id DESC""", doc_id, list(change_requests.OPEN))

    @app.get("/api/changes/{request_id}")
    def change_request(request_id: int, _=editor):
        return change_requests.view(db, request_id)

    @app.put("/api/changes/{request_id}")
    def review_changes(request_id: int, data: change_requests.Review, _=editor):
        change_requests.review(db, request_id, data)
        return change_requests.view(db, request_id)

    @app.post("/api/changes/{request_id}/{action}")
    def act_on_changes(request_id: int, action: Literal["apply", "relocate", "retry", "back"], user=editor):
        if action == "apply":
            result = change_requests.approve(db, request_id, user["username"], settings.timezone)
            return result if result["scheduled"] else rebuild_if_changed(result, user)
        if action == "relocate":
            change_requests.relocate(db, search.embedder, request_id)
        elif action == "retry":
            change_requests.retry(db, request_id)
            worker.enqueue("changes", user["username"], {"id": request_id})
        else:
            change_requests.step_back(db, request_id)
        return change_requests.view(db, request_id)

    def version_file(doc_id: int, version: int | None, uploaded: bool = False):
        """File của một bản. Bản gộp được xuất ra DOCX; `uploaded`: lấy file sửa đổi đã tải lên cho bản đó."""
        v = one("""SELECT v.*, d.title FROM document_versions v JOIN documents d ON d.id=v.document_id
                   WHERE d.id=%s AND v.version=coalesce(%s, d.version)""", doc_id, version)
        if v["merged"] and not uploaded:
            return Response(to_docx(v["title"], get_version(db, doc_id, v["version"])["parsed"].blocks), media_type=DOCX_TYPE,
                            headers={"Content-Disposition": "attachment"})
        if not v["file_path"] or not Path(v["file_path"]).exists():
            raise HTTPException(404, "Bản này không có file gốc.")
        return FileResponse(v["file_path"], filename=v["filename"])  # luôn tải về, không mở trong trang

    @app.get("/api/documents/{doc_id}/versions/{version}/file")
    def old_file(doc_id: int, version: int, uploaded: bool = False, _=editor):
        return version_file(doc_id, version, uploaded)

    @app.post("/api/confluence")
    def confluence(data: ConfluenceImport, user=editor):
        if not settings.confluence_ready:
            raise HTTPException(422, "Chưa cấu hình Confluence. Quản trị viên cần đặt CONFLUENCE_BASE_URL và "
                                     "CONFLUENCE_TOKEN (hoặc CONFLUENCE_USERNAME và CONFLUENCE_PASSWORD với Confluence Server cũ).")
        return {"job": worker.enqueue("confluence", user["username"], data.model_dump())}

    @app.get("/api/documents/{doc_id}")
    def document(doc_id: int, _=viewer):
        doc = one("""SELECT d.id, d.title, d.source_type, d.source_ref, d.source_url, d.version, d.updated_at, d.warnings,
                     v.filename, v.merged, v.merged OR v.file_path IS NOT NULL AS has_file FROM documents d
                     JOIN document_versions v ON v.document_id=d.id AND v.version=d.version WHERE d.id=%s""", doc_id)
        doc["chunks"] = rows("""SELECT id, heading, page, text, state, skip_reason FROM chunks
                                WHERE document_id=%s ORDER BY ord""", doc_id)
        return doc

    @app.get("/api/documents/{doc_id}/file")
    def document_file(doc_id: int, _=viewer):
        return version_file(doc_id, None)

    @app.delete("/api/documents/{doc_id}")
    def remove_document(doc_id: int, user=editor):
        if not delete_document(db, doc_id):
            raise HTTPException(404, "Không tìm thấy.")
        return {"job": worker.enqueue("build", user["username"])}

    # --- Wiki ---

    @app.get("/api/pages")
    def pages(q: str = "", user=viewer):
        visible = "true" if user["role"] != "viewer" else "status='published'"
        columns = "id, slug, title, category, summary, status, dirty, locked, updated_at"
        if not q.strip():
            return rows(f"SELECT {columns} FROM pages WHERE {visible} ORDER BY category, title")
        ids = search.pages([q], 30)
        found = {p["id"]: p for p in rows(f"SELECT {columns} FROM pages WHERE id=ANY(%s) AND {visible}", ids)}
        return [found[i] for i in ids if i in found]

    @app.get("/api/pages/{slug}")
    def page(slug: str, user=viewer):
        p = one("SELECT id, slug, title, category, summary, body, status, issues, dirty, locked, updated_at FROM pages "
                "WHERE slug=%s", slug)
        if user["role"] == "viewer" and p["status"] != "published":
            raise HTTPException(404, "Không tìm thấy.")
        p["sources"] = rows("""SELECT c.id, c.heading, c.page, c.document_id, d.title FROM page_sources s
                               JOIN chunks c ON c.id=s.chunk_id JOIN documents d ON d.id=c.document_id
                               WHERE s.page_id=%s ORDER BY d.title, c.ord""", p["id"])
        p["slugs"] = [r["slug"] for r in rows("SELECT slug FROM pages")]
        return p

    @app.put("/api/pages/{slug}")
    def edit_page(slug: str, data: PageEdit, user=editor):
        p = one("SELECT id FROM pages WHERE slug=%s", slug)
        with db.connect() as con:
            con.execute("""UPDATE pages SET body=%s, status='published', issues='[]', dirty=false, locked=true,
                           updated_at=now() WHERE id=%s""", (data.body, p["id"]))
            con.execute("INSERT INTO revisions (page_id, body, author) VALUES (%s,%s,%s)",
                        (p["id"], data.body, user["username"]))
            index_page(con, p["id"])
        return {}

    @app.post("/api/pages/{slug}/action")
    def page_action(slug: str, data: PageAction, user=editor):
        p = one("SELECT id, body FROM pages WHERE slug=%s", slug)
        if data.action == "approve":
            if not p["body"]:
                raise HTTPException(400, "Trang chưa có nội dung.")
            with db.connect() as con:
                con.execute("UPDATE pages SET status='published', issues='[]' WHERE id=%s", (p["id"],))
                index_page(con, p["id"])
            return {}
        with db.connect() as con:
            con.execute("UPDATE pages SET locked=false, dirty=true WHERE id=%s", (p["id"],))
        return {"job": worker.enqueue("build", user["username"])}

    @app.get("/api/pages/{slug}/revisions")
    def revisions(slug: str, _=editor):
        p = one("SELECT id FROM pages WHERE slug=%s", slug)
        return rows("SELECT id, body, author, created_at FROM revisions WHERE page_id=%s ORDER BY id DESC LIMIT 30", p["id"])

    # --- Tiến trình build ---

    @app.get("/api/jobs")
    def jobs(_=editor):
        return rows("""SELECT id, kind, status, log, created_by, created_at, finished_at FROM jobs
                       ORDER BY id DESC LIMIT 30""")

    @app.post("/api/build")
    def build(user=editor):
        return {"job": worker.enqueue("build", user["username"])}

    # --- Hỏi đáp ---

    @app.post("/api/ask")
    def ask(data: Ask, user=viewer):
        def stream():
            events = tracer.stream(data.question.strip(), user["username"], lambda: assistant.ask(
                data.question.strip(), data.conversation, user["id"], user["username"]))
            for event in events:
                yield json.dumps(event, ensure_ascii=False) + "\n"
        return StreamingResponse(stream(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/questions/{qid}/feedback")
    def feedback(qid: int, data: Feedback, user=viewer):
        with db.connect() as con:
            con.execute("UPDATE questions SET feedback=%s WHERE id=%s AND user_id=%s", (data.value, qid, user["id"]))
        return {}

    @app.get("/api/gaps")
    def gaps(_=editor):
        return rows("""SELECT q.id, q.question, q.answer, q.answered, q.feedback, q.created_at, q.username
                       FROM questions q
                       WHERE NOT q.answered OR q.feedback=-1 ORDER BY q.id DESC LIMIT 200""")

    @app.get("/healthz")
    def health():
        rows("SELECT 1")
        return {"ok": True}

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    def unknown_api(path: str):
        raise HTTPException(404, "Không tìm thấy.")

    if WEB.exists():  # chưa build giao diện thì chỉ có API; lúc phát triển dùng `npm run dev`
        app.mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets")

        @app.get("/{path:path}")
        def index(path: str):
            return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    return app
