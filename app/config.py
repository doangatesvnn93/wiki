"""Cấu hình đọc từ biến môi trường (xem .env.example)."""
import os
import secrets
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    model: str
    build_effort: str
    answer_effort: str
    write_workers: int
    max_upload_mb: int
    cookie_secure: bool
    confluence_type: str  # "cloud" hoặc "server"
    confluence_base_url: str
    confluence_email: str
    confluence_token: str
    confluence_max_pages: int

    @property
    def db_path(self) -> Path:
        return self.data_dir / "wiki.db"

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"


def load_settings() -> Settings:
    env = os.environ.get
    settings = Settings(
        data_dir=Path(env("DATA_DIR", "data")),
        model=env("CLAUDE_MODEL", "claude-opus-5-6"),
        build_effort=env("BUILD_EFFORT", "medium"),
        answer_effort=env("ANSWER_EFFORT", "medium"),
        write_workers=int(env("WRITE_WORKERS", "4")),
        max_upload_mb=int(env("MAX_UPLOAD_MB", "50")),
        cookie_secure=env("COOKIE_SECURE", "0") == "1",
        confluence_type=env("CONFLUENCE_TYPE", "cloud").lower(),
        confluence_base_url=env("CONFLUENCE_BASE_URL", "").rstrip("/"),
        confluence_email=env("CONFLUENCE_EMAIL", ""),
        confluence_token=env("CONFLUENCE_TOKEN", ""),
        confluence_max_pages=int(env("CONFLUENCE_MAX_PAGES", "200")),
    )
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    return settings


def session_secret(settings: Settings) -> str:
    """Khoá ký cookie. Sinh một lần và giữ trong thư mục dữ liệu."""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = settings.data_dir / "secret_key"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip()
