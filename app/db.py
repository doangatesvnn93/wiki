"""SQLite: schema, kết nối và chỉ mục tìm kiếm không phân biệt dấu tiếng Việt."""
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','editor','viewer')),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  source_type TEXT NOT NULL CHECK (source_type IN ('docx','pdf','confluence')),
  source_ref TEXT NOT NULL,          -- tên file hoặc id trang Confluence
  source_url TEXT,
  file_path TEXT,
  content_hash TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  warnings TEXT NOT NULL DEFAULT '[]',
  uploaded_by TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (source_type, source_ref)
);
-- Một đoạn của tài liệu gốc; mọi trích dẫn đều trỏ về đây.
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  ord INTEGER NOT NULL,
  heading TEXT NOT NULL,
  page INTEGER,
  text TEXT NOT NULL,
  hash TEXT NOT NULL,
  -- new: chưa phân trang; assigned: đã vào wiki; skipped: mục lục, bìa...;
  -- uncovered: model bỏ sót cả sau khi hỏi lại
  state TEXT NOT NULL DEFAULT 'new',
  skip_reason TEXT
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(document_id, ord);
CREATE TABLE IF NOT EXISTS pages (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  category TEXT NOT NULL,
  summary TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  -- pending: chưa viết; published: đạt kiểm tra; review: cần BA duyệt
  status TEXT NOT NULL DEFAULT 'pending',
  issues TEXT NOT NULL DEFAULT '[]',
  dirty INTEGER NOT NULL DEFAULT 1,  -- nguồn đã đổi, cần viết lại
  locked INTEGER NOT NULL DEFAULT 0, -- BA đã sửa tay, harness không ghi đè
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS page_sources (
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  chunk_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
  PRIMARY KEY (page_id, chunk_id)
);
CREATE INDEX IF NOT EXISTS page_sources_chunk ON page_sources(chunk_id);
CREATE TABLE IF NOT EXISTS revisions (
  id INTEGER PRIMARY KEY,
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  body TEXT NOT NULL,
  author TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('confluence','build')),
  payload TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'queued',
  log TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  finished_at TEXT
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY,
  conversation TEXT NOT NULL,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  question TEXT NOT NULL,
  answer TEXT NOT NULL,
  citations TEXT NOT NULL,
  answered INTEGER NOT NULL,
  feedback INTEGER,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS questions_conv ON questions(conversation, id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(body);
CREATE VIRTUAL TABLE IF NOT EXISTS page_fts USING fts5(body);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        with self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        """Mỗi khối `with` là một transaction."""
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        try:
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()


def fold(text: str) -> str:
    """Bỏ dấu và viết thường: 'Hạn mức Đỏ' -> 'han muc do'."""
    text = unicodedata.normalize("NFD", text.lower()).replace("đ", "d")
    return "".join(c for c in text if not unicodedata.combining(c))


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")[:80] or "trang"


def index_chunk(con, chunk_id: int, heading: str, text: str) -> None:
    con.execute("DELETE FROM chunk_fts WHERE rowid=?", (chunk_id,))
    con.execute("INSERT INTO chunk_fts(rowid, body) VALUES (?,?)", (chunk_id, fold(f"{heading}\n{text}")))


def index_page(con, page_id: int) -> None:
    con.execute("DELETE FROM page_fts WHERE rowid=?", (page_id,))
    row = con.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    if row and row["status"] == "published":
        body = fold(f"{row['title']}\n{row['summary']}\n{row['body']}")
        con.execute("INSERT INTO page_fts(rowid, body) VALUES (?,?)", (page_id, body))
