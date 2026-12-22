"""API và giao diện web."""
import hashlib
import json
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .auth import TokenVerifier, current_user, require
from .config import load_settings
from .db import Database
from .ingest import delete_document, parse_file, save_document
from .jobs import Worker
from .llm import LLM, create_llm
from .parsers import ParseError
from .qa import Assistant
from .search import Embedder, OllamaEmbedder, Search, index_page

WEB = Path(__file__).resolve().parent.parent / "web" / "dist"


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


def create_app(llm: LLM | None = None, embedder: Embedder | None = None, start_worker: bool = True,
               confluence_transport=None) -> FastAPI:
    settings = load_settings()
    db = Database(settings.database_url)
    llm = llm or create_llm(settings)
    if embedder is None and settings.embedding_model:
        embedder = OllamaEmbedder(settings.embedding_model, settings.ollama_base_url)
    search = Search(db, embedder)
    worker = Worker(db, llm, search, settings, confluence_transport)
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

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; connect-src 'self' {settings.keycloak_url}; img-src 'self' data:; object-src 'none'; "
            f"base-uri 'none'; form-action 'self' {settings.keycloak_url}; frame-ancestors 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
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
                     file_path IS NOT NULL AS has_file FROM documents WHERE id=%s""", doc_id)
        doc["chunks"] = rows("""SELECT id, heading, page, text, state, skip_reason FROM chunks
                                WHERE document_id=%s ORDER BY ord""", doc_id)
        return doc

    @app.get("/api/documents/{doc_id}/file")
    def document_file(doc_id: int, _=viewer):
        doc = one("SELECT source_ref, file_path FROM documents WHERE id=%s", doc_id)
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
            for event in assistant.ask(data.question.strip(), data.conversation, user["id"], user["username"]):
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
