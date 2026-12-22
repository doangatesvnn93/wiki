"""Chạy portal với LLM giả và hai tài liệu mẫu, để thử giao diện mà không cần Ollama hay API key.

  docker compose up -d db keycloak
  python -m tests.dev_server        # http://localhost:8000

Dùng database wiki_test và XOÁ SẠCH nó mỗi lần chạy.
"""
import os
import tempfile
from pathlib import Path

import psycopg
import uvicorn

from tests.conftest import DATABASE_URL
from tests.fakes import FakeLLM
from tests.samples import make_docx, make_pdf


def main() -> None:
    assert psycopg.conninfo.conninfo_to_dict(DATABASE_URL)["dbname"].endswith("_test")
    with psycopg.connect(DATABASE_URL, autocommit=True) as con:
        con.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(DATA_DIR=f"{tmp}/data", DATABASE_URL=DATABASE_URL)
        from app.ingest import parse_file, save_document
        from app.main import create_app

        app = create_app(FakeLLM())
        for path in (make_docx(Path(tmp) / "Quy định chuyển khoản.docx"), make_pdf(Path(tmp) / "Quy định tiền gửi.pdf")):
            kind, parsed = parse_file(path, path.name)
            save_document(app.state.db, parsed, source_type=kind, source_ref=path.name, user="mẫu")
        app.state.worker.enqueue("build", "mẫu")
        uvicorn.run(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
