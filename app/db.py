"""PostgreSQL: kết nối và migration."""
from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .trace import TracedCursor

MIGRATIONS = Path(__file__).parent / "migrations"


class Database:
    def __init__(self, url: str):
        self.pool = ConnectionPool(url, min_size=1, max_size=20, kwargs={"row_factory": dict_row, "cursor_factory": TracedCursor}, open=True)
        self.migrate()

    @contextmanager
    def connect(self):
        """Mỗi khối `with` là một transaction."""
        with self.pool.connection() as con:
            yield con

    def close(self) -> None:
        self.pool.close()

    def migrate(self) -> None:
        """Chạy các file migrations/NNN_*.sql chưa chạy, theo thứ tự. Không sửa file đã phát hành, chỉ thêm file mới."""
        with self.connect() as con:
            con.execute("SELECT pg_advisory_xact_lock(724001)")
            con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
            done = {r["name"] for r in con.execute("SELECT name FROM schema_migrations")}
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name not in done:
                    con.execute(path.read_text())
                    con.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))
