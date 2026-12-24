"""Chạy harness ngoài giao diện web.

  python -m app.cli ingest <file hoặc thư mục>...
  python -m app.cli build
  python -m app.cli rebuild        # viết lại mọi trang, trừ trang BA đã sửa; dùng khi đổi model
  python -m app.cli check          # chạy lại bộ kiểm tra trên mọi trang, không gọi model
"""
import argparse
import atexit
import hashlib
import shutil
import sys
from pathlib import Path

from .config import load_settings
from .db import Database
from .harness import WikiBuilder
from .ingest import parse_file, save_document
from .llm import LLMError, create_llm
from .parsers import ParseError
from .search import OllamaEmbedder, Search
from .verify import check_page


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ingest").add_argument("paths", nargs="+", type=Path)
    commands.add_parser("build")
    commands.add_parser("rebuild")
    commands.add_parser("check")
    args = parser.parse_args()
    settings = load_settings()
    db = Database(settings.database_url)
    atexit.register(db.close)

    if args.command == "ingest":
        files = [f for p in args.paths for f in (sorted(p.rglob("*")) if p.is_dir() else [p])
                 if f.suffix.lower() in (".docx", ".pdf") and not f.name.startswith("~$")]
        failed = not files
        for f in files:
            try:
                source_type, parsed = parse_file(f, f.name)
                stored = settings.upload_dir / f"{hashlib.sha256(f.read_bytes()).hexdigest()}.{source_type}"
                r = save_document(db, parsed, source_type=source_type, source_ref=f.name, user="cli",
                                  store=lambda: str(shutil.copyfile(f, stored)))
                print(f"{f.name}: thêm {r['added']} đoạn, bỏ {r['removed']} đoạn", *parsed.warnings, sep="\n  ")
            except ParseError as exc:
                failed = True
                print(f"{f.name}: {exc}", file=sys.stderr)
        return int(failed)

    if args.command in ("build", "rebuild"):
        try:
            embedder = OllamaEmbedder(settings.embedding_model, settings.ollama_base_url, settings.ollama_keep_alive) if settings.embedding_model else None
            builder = WikiBuilder(db, create_llm(settings), Search(db, embedder), settings)
            if args.command == "rebuild":
                print(f"Bỏ {builder.reset()} trang cũ để viết lại.")
            return int(builder.build().failed > 0)
        except LLMError as exc:
            print(exc, file=sys.stderr)
            return 1

    bad = 0
    with db.connect() as con:
        slugs = {r["slug"] for r in con.execute("SELECT slug FROM pages")}
        for page in con.execute("SELECT * FROM pages WHERE body<>'' ORDER BY slug").fetchall():
            sources = {c["id"]: f"{c['heading']}\n{c['text']}" for c in con.execute(
                "SELECT c.* FROM chunks c JOIN page_sources s ON s.chunk_id=c.id WHERE s.page_id=%s", (page["id"],))}
            for issue in check_page(page["body"], sources, slugs):
                bad += 1
                print(f"{page['slug']}: {issue}")
    print(f"{bad} lỗi")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
