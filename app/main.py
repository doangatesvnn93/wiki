"""API và giao diện web."""
import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from .auth import LoginLimiter, authenticate, current_user, ensure_admin, hash_password, require
from .config import load_settings, session_secret
from .db import Database, index_page
from .ingest import delete_document, parse_file, save_document
from .jobs import Worker
from .llm import LLM, ClaudeLLM
from .parsers import ParseError
from .qa import Assistant, search

WEB = Path(__file__).resolve().parent.parent / "web"


class Login(BaseModel):
    username: str
    password: str


class NewUser(BaseModel):
    username: str = Field(min_length=2, max_length=60, pattern=r"^[\w.@-]+$")
    password: str = Field(min_length=8, max_length=200)
    role: Literal["viewer", "editor", "admin"]


class NewPassword(BaseModel):
    password: str = Field(min_length=8, max_length=200)


class ConfluenceImport(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    children: bool = False


class PageEdit(BaseModel):
    body: str = Field(min_length=1, max_length=500_000)


class PageAction(BaseModel):
    action: Literal["approve", "unlock"]


class Ask(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    conversation: str = Field(min_length=8, max_length=64)


class Feedback(BaseModel):
    value: Literal[-1, 1]


def create_app(llm: LLM | None = None, start_worker: bool = True, confluence_transport=None) -> FastAPI:
    settings = load_settings()
    db = Database(settings.db_path)
    llm = llm or ClaudeLLM(settings.model)
    worker = Worker(db, llm, settings, confluence_transport)
    assistant = Assistant(db, llm, settings)
    limiter = LoginLimiter()
    ensure_admin(db)

    @asynccontextmanager
    async def lifespan(app):
        if start_worker:
            worker.start()
        yield
        worker.stop()

    app = FastAPI(title="Wiki nghiệp vụ", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.worker = db, worker
    app.add_middleware(SessionMiddleware, secret_key=session_secret(settings), session_cookie="wiki_session",
                       max_age=12 * 3600, same_site="strict", https_only=settings.cookie_secure)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    viewer, editor, admin = Depends(current_user), Depends(require("editor")), Depends(require("admin"))

    def rows(sql: str, *args) -> list[dict]:
        with db.connect() as con:
            return [dict(r) for r in con.execute(sql, args)]

    def one(sql: str, *args) -> dict:
        found = rows(sql, *args)
        if not found:
            raise HTTPException(404, "Không tìm thấy.")
        return found[0]

    # --- Tài khoản ---

    @app.post("/api/login")
    def login(data: Login, request: Request):
        keys = (f"u:{data.username}", f"ip:{request.client.host if request.client else ''}")
        if limiter.blocked(*keys):
            raise HTTPException(429, "Sai quá nhiều lần. Hãy thử lại sau 5 phút.")
        user = authenticate(db, data.username, data.password)
        if not user:
            limiter.fail(*keys)
            raise HTTPException(401, "Sai tên đăng nhập hoặc mật khẩu.")
        request.session.clear()
        request.session.update(uid=user["id"], pw=user["password_hash"][:16])
        return {"id": user["id"], "username": user["username"], "role": user["role"]}

    @app.post("/api/logout")
    def logout(request: Request):
        request.session.clear()
        return {}

    @app.get("/api/me")
    def me(user=viewer):
        return user

    @app.post("/api/me/password")
    def change_password(data: NewPassword, request: Request, user=viewer):
        hashed = hash_password(data.password)
        with db.connect() as con:
            con.execute("UPDATE users SET password_hash=? WHERE id=?", (hashed, user["id"]))
        request.session["pw"] = hashed[:16]
        return {}

    @app.get("/api/users")
    def users(_=admin):
        return rows("SELECT id, username, role, created_at FROM users ORDER BY username")

    @app.post("/api/users")
    def add_user(data: NewUser, _=admin):
        try:
            with db.connect() as con:
                con.execute("INSERT INTO users (username, password_hash, role) VALUES (?,?,?)",
                            (data.username, hash_password(data.password), data.role))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Tên đăng nhập đã tồn tại.")
        return {}

    @app.delete("/api/users/{user_id}")
    def delete_user(user_id: int, user=admin):
        if user_id == user["id"]:
            raise HTTPException(400, "Không thể tự xoá tài khoản của mình.")
        with db.connect() as con:
            con.execute("DELETE FROM users WHERE id=?", (user_id,))
        return {}

    # --- Tài liệu ---

    @app.get("/api/documents")
    def documents(_=viewer):
        found = rows("""SELECT d.id, d.title, d.source_type, d.source_ref, d.source_url, d.version, d.warnings,
                        d.uploaded_by, d.updated_at, count(c.id) AS chunks,
                        coalesce(sum(c.state='assigned'),0) AS assigned, coalesce(sum(c.state='skipped'),0) AS skipped,
                        coalesce(sum(c.state='uncovered'),0) AS uncovered, coalesce(sum(c.state='new'),0) AS new
                        FROM documents d LEFT JOIN chunks c ON c.document_id=d.id
                        GROUP BY d.id ORDER BY d.updated_at DESC, d.id DESC""")
        for d in found:
            d["warnings"] = json.loads(d["warnings"])
        return found

    @app.post("/api/documents")
    def upload(file: UploadFile, user=editor):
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
            try:
                source_type, parsed = parse_file(path, filename)
                stored = settings.upload_dir / f"{digest.hexdigest()}.{source_type}"
                path.replace(stored)
                result = save_document(db, parsed, source_type=source_type, source_ref=filename,
                                       file_path=str(stored), user=user["username"])
            except ParseError as exc:
                raise HTTPException(422, str(exc))
        finally:
            path.unlink(missing_ok=True)
        changed = result["added"] or result["removed"]
        return {**result, "warnings": parsed.warnings,
                "job": worker.enqueue("build", user["username"]) if changed else None}

    @app.post("/api/confluence")
    def confluence(data: ConfluenceImport, user=editor):
        if not (settings.confluence_base_url and settings.confluence_token):
            raise HTTPException(422, "Chưa cấu hình Confluence. Quản trị viên cần đặt CONFLUENCE_BASE_URL và "
                                     "CONFLUENCE_TOKEN.")
        return {"job": worker.enqueue("confluence", user["username"], data.model_dump())}

    @app.get("/api/documents/{doc_id}")
    def document(doc_id: int, _=viewer):
        doc = one("""SELECT id, title, source_type, source_ref, source_url, version, updated_at, warnings,
                     file_path IS NOT NULL AS has_file FROM documents WHERE id=?""", doc_id)
        doc["warnings"] = json.loads(doc["warnings"])
        doc["chunks"] = rows("""SELECT id, heading, page, text, state, skip_reason FROM chunks
                                WHERE document_id=? ORDER BY ord""", doc_id)
        return doc

    @app.get("/api/documents/{doc_id}/file")
    def document_file(doc_id: int, _=viewer):
        doc = one("SELECT source_ref, file_path FROM documents WHERE id=?", doc_id)
        if not doc["file_path"] or not Path(doc["file_path"]).exists():
            raise HTTPException(404, "Tài liệu này không có file gốc.")
        return FileResponse(doc["file_path"], filename=doc["source_ref"])  # luôn tải về, không mở trong trang

    @app.delete("/api/documents/{doc_id}")
    def remove_document(doc_id: int, user=editor):
        if not delete_document(db, doc_id):
            raise HTTPException(404, "Không tìm thấy.")
        return {"job": worker.enqueue("build", user["username"])}

    # --- Wiki ---

    @app.get("/api/pages")
    def pages(q: str = "", user=viewer):
        visible = "1" if user["role"] != "viewer" else "status='published'"
        columns = "id, slug, title, category, summary, status, dirty, locked, updated_at"
        if not q.strip():
            return rows(f"SELECT {columns} FROM pages WHERE {visible} ORDER BY category, title")
        with db.connect() as con:
            ids = search(con, "page_fts", [q], 30)
            found = [con.execute(f"SELECT {columns} FROM pages WHERE id=? AND {visible}", (i,)).fetchone() for i in ids]
        return [dict(p) for p in found if p]

    @app.get("/api/pages/{slug}")
    def page(slug: str, user=viewer):
        p = one("SELECT * FROM pages WHERE slug=?", slug)
        if user["role"] == "viewer" and p["status"] != "published":
            raise HTTPException(404, "Không tìm thấy.")
        p["issues"] = json.loads(p["issues"])
        p["sources"] = rows("""SELECT c.id, c.heading, c.page, c.document_id, d.title FROM page_sources s
                               JOIN chunks c ON c.id=s.chunk_id JOIN documents d ON d.id=c.document_id
                               WHERE s.page_id=? ORDER BY d.title, c.ord""", p["id"])
        p["slugs"] = [r["slug"] for r in rows("SELECT slug FROM pages")]
        return p

    @app.put("/api/pages/{slug}")
    def edit_page(slug: str, data: PageEdit, user=editor):
        p = one("SELECT id FROM pages WHERE slug=?", slug)
        with db.connect() as con:
            con.execute("""UPDATE pages SET body=?, status='published', issues='[]', dirty=0, locked=1,
                           updated_at=datetime('now') WHERE id=?""", (data.body, p["id"]))
            con.execute("INSERT INTO revisions (page_id, body, author) VALUES (?,?,?)",
                        (p["id"], data.body, user["username"]))
            index_page(con, p["id"])
        return {}

    @app.post("/api/pages/{slug}/action")
    def page_action(slug: str, data: PageAction, user=editor):
        p = one("SELECT id, body FROM pages WHERE slug=?", slug)
        if data.action == "approve":
            if not p["body"]:
                raise HTTPException(400, "Trang chưa có nội dung.")
            with db.connect() as con:
                con.execute("UPDATE pages SET status='published', issues='[]' WHERE id=?", (p["id"],))
                index_page(con, p["id"])
            return {}
        with db.connect() as con:
            con.execute("UPDATE pages SET locked=0, dirty=1 WHERE id=?", (p["id"],))
        return {"job": worker.enqueue("build", user["username"])}

    @app.get("/api/pages/{slug}/revisions")
    def revisions(slug: str, _=editor):
        p = one("SELECT id FROM pages WHERE slug=?", slug)
        return rows("SELECT id, body, author, created_at FROM revisions WHERE page_id=? ORDER BY id DESC LIMIT 30", p["id"])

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
            for event in assistant.ask(data.question.strip(), data.conversation, user["id"]):
                yield json.dumps(event, ensure_ascii=False) + "\n"
        return StreamingResponse(stream(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/questions/{qid}/feedback")
    def feedback(qid: int, data: Feedback, user=viewer):
        with db.connect() as con:
            con.execute("UPDATE questions SET feedback=? WHERE id=? AND user_id=?", (data.value, qid, user["id"]))
        return {}

    @app.get("/api/gaps")
    def gaps(_=editor):
        return rows("""SELECT q.id, q.question, q.answer, q.answered, q.feedback, q.created_at, u.username
                       FROM questions q JOIN users u ON u.id=q.user_id
                       WHERE q.answered=0 OR q.feedback=-1 ORDER BY q.id DESC LIMIT 200""")

    @app.get("/healthz")
    def health():
        rows("SELECT 1")
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app
