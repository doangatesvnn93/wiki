"""Chạy portal với LLM giả và hai tài liệu mẫu, để thử giao diện mà không cần API key.

  python -m tests.dev_server        # http://127.0.0.1:8123, đăng nhập admin / matkhau-admin

Dữ liệu nằm trong thư mục tạm và mất khi tắt.
"""
import os
import tempfile
from pathlib import Path

import uvicorn

from tests.fakes import FakeLLM
from tests.samples import make_docx, make_pdf


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(DATA_DIR=f"{tmp}/data", ADMIN_PASSWORD="matkhau-admin")
        from app.ingest import parse_file, save_document
        from app.main import create_app

        app = create_app(FakeLLM())
        for path in (make_docx(Path(tmp) / "Quy định chuyển khoản.docx"), make_pdf(Path(tmp) / "Quy định tiền gửi.pdf")):
            kind, parsed = parse_file(path, path.name)
            save_document(app.state.db, parsed, source_type=kind, source_ref=path.name, user="mẫu")
        app.state.worker.enqueue("build", "mẫu")
        uvicorn.run(app, host="127.0.0.1", port=8123)


if __name__ == "__main__":
    main()
