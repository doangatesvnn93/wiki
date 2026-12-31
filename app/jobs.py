"""Hàng đợi việc nền trong PostgreSQL, một luồng xử lý. Việc dở dang được chạy lại khi khởi động."""
import json
import logging
import threading

from . import change_requests
from .config import Settings
from .db import Database
from .harness import WikiBuilder
from .ingest import save_document
from .llm import LLM, TURNS, LLMError
from .parsers import ParseError
from .parsers.confluence import ConfluenceClient, parse_storage
from .search import Search
from .trace import Tracer, failed

logger = logging.getLogger(__name__)
JOB_NAMES = {"build": "Dựng wiki", "confluence": "Lấy từ Confluence", "changes": "Đọc yêu cầu thay đổi"}


class Worker:
    def __init__(self, db: Database, llm: LLM, search: Search, settings: Settings, confluence_transport=None,
                 tracer: Tracer | None = None):
        self.db, self.llm, self.search, self.settings = db, llm, search, settings
        self.confluence_transport = confluence_transport
        self.tracer = tracer or Tracer(None)
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self.db.connect() as con:
            con.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        self._thread = threading.Thread(target=self._loop, name="worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def enqueue(self, kind: str, user: str, payload: dict | None = None) -> int:
        with self.db.connect() as con:
            con.execute("SELECT pg_advisory_xact_lock(724003)")
            waiting = con.execute("SELECT id FROM jobs WHERE kind='build' AND status='queued'").fetchone()
            if kind == "build" and waiting:  # một lần build xử lý mọi thay đổi đang chờ
                return waiting["id"]
            job_id = con.execute("INSERT INTO jobs (kind, payload, created_by) VALUES (%s,%s,%s) RETURNING id",
                                 (kind, json.dumps(payload or {}), user)).fetchone()["id"]
        self._wake.set()
        return job_id

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self.run_next():
                self._wake.wait(5)
                self._wake.clear()

    def run_next(self) -> bool:
        if change_requests.apply_due(self.db, self.settings.timezone):
            self.enqueue("build", "tới ngày hiệu lực")
        with self.db.connect() as con:
            job = con.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED").fetchone()
            if not job:
                return False
            con.execute("UPDATE jobs SET status='running' WHERE id=%s", (job["id"],))

        def log(line: str) -> None:
            with self.db.connect() as con:
                con.execute("UPDATE jobs SET log = log || %s WHERE id=%s", (line + "\n", job["id"]))

        status = "done"
        with TURNS.background(), self.tracer.record("job", JOB_NAMES[job["kind"]], job["created_by"]):
            try:
                if job["kind"] == "build":
                    report = WikiBuilder(self.db, self.llm, self.search, self.settings, log).build()
                    if report.failed:
                        status = "failed"
                elif job["kind"] == "changes":
                    change_requests.analyse(self.db, self.llm, self.search.embedder, job["payload"]["id"],
                                            self.settings.build_effort, log)
                else:
                    self._confluence(job["payload"], job["created_by"], log)
            except (ParseError, LLMError) as exc:
                status = "failed"
                log(str(exc))
            except Exception:
                status = "failed"
                logger.exception("Job %s lỗi", job["id"])
                log("Lỗi không mong muốn, xem log máy chủ.")
            if status == "failed":
                failed("Việc nền bị lỗi, xem trang Tiến trình.")
        with self.db.connect() as con:
            con.execute("UPDATE jobs SET status=%s, finished_at=now() WHERE id=%s", (status, job["id"]))
        return True

    def _confluence(self, payload: dict, user: str, log) -> None:
        client = ConfluenceClient(self.settings, self.confluence_transport)
        saved = 0
        try:
            for page in client.tree(client.resolve(payload["url"]), payload.get("children", False)):
                try:
                    parsed = parse_storage(page, lambda title, space: client.find_page(title, space, page))
                    save_document(self.db, parsed, source_type="confluence", source_ref=page.id,
                                  source_url=page.url, user=user)
                    saved += 1
                    log(f"Đã lấy: {page.title}")
                except ParseError as exc:  # trang mục lục trống không được làm hỏng cả cây
                    log(f"Bỏ qua “{page.title}”: {exc}")
        finally:
            if saved:
                self.enqueue("build", user)
