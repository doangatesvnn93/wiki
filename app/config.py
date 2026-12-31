"""Cấu hình đọc từ biến môi trường (xem .env.example)."""
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    max_upload_mb: int
    # LLM
    llm_provider: str  # "ollama" hoặc "claude"
    ollama_base_url: str
    ollama_model: str
    ollama_num_ctx: int
    ollama_keep_alive: int  # số giây giữ model trong RAM sau lần dùng cuối
    claude_model: str
    expand_questions: str  # "followup": chỉ viết lại câu hỏi tiếp trong hội thoại; "always": mọi câu
    build_effort: str
    answer_effort: str
    write_workers: int
    trace_dir: Path | None  # None: tắt nhật ký chạy
    trace_days: int
    trace_prompts: bool  # in cả prompt và câu trả lời ra terminal; file thì luôn có
    timezone: str  # để biết đã tới ngày hiệu lực hay chưa
    embedding_model: str  # rỗng: tắt tìm theo ngữ nghĩa
    # Keycloak
    keycloak_url: str
    keycloak_internal_url: str
    keycloak_realm: str
    keycloak_client_id: str
    # Confluence
    confluence_type: str  # "cloud" hoặc "server"
    confluence_base_url: str
    confluence_email: str
    confluence_token: str
    confluence_username: str  # chỉ dùng với Server đời cũ chưa có personal access token
    confluence_password: str
    confluence_max_pages: int

    @property
    def confluence_ready(self) -> bool:
        password = self.confluence_type == "server" and self.confluence_username and self.confluence_password
        return bool(self.confluence_base_url and (self.confluence_token or password))

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def keycloak_issuer(self) -> str:
        return f"{self.keycloak_url}/realms/{self.keycloak_realm}"

    @property
    def keycloak_jwks_url(self) -> str:
        return f"{self.keycloak_internal_url}/realms/{self.keycloak_realm}/protocol/openid-connect/certs"


def load_settings() -> Settings:
    def env(name: str, default: str = "") -> str:
        return os.environ.get(name) or default  # dòng để trống trong .env được coi như không đặt

    provider = env("LLM_PROVIDER", "ollama").lower()
    if provider not in ("ollama", "claude"):
        raise ValueError(f"LLM_PROVIDER phải là ollama hoặc claude, đang là {provider!r}.")
    keycloak_url = env("KEYCLOAK_URL", "http://localhost:8180").rstrip("/")
    settings = Settings(
        database_url=env("DATABASE_URL", "postgresql://wiki:wiki@localhost:5433/wiki"),
        data_dir=Path(env("DATA_DIR", "data")),
        max_upload_mb=int(env("MAX_UPLOAD_MB", "50")),
        llm_provider=provider,
        ollama_base_url=env("OLLAMA_BASE_URL", "http://localhost:11434"),
        ollama_model=env("OLLAMA_MODEL", "qwen3:8b"),
        ollama_num_ctx=int(env("OLLAMA_NUM_CTX", "16384")),
        ollama_keep_alive=int(env("OLLAMA_KEEP_MINUTES", "30")) * 60,
        claude_model=env("CLAUDE_MODEL", "claude-opus-5-6"),
        expand_questions=env("EXPAND_QUESTIONS", "followup").lower(),
        build_effort=env("BUILD_EFFORT", "medium"),
        answer_effort=env("ANSWER_EFFORT", "medium"),
        # Ollama trên một máy xử lý lần lượt; chạy song song chỉ làm mỗi trang chậm đi.
        write_workers=int(env("WRITE_WORKERS", "1" if provider == "ollama" else "4")),
        trace_dir=Path(env("TRACE_DIR", "logs")) if env("TRACE", "on").lower() not in ("off", "0", "false", "no") else None,
        trace_days=int(env("TRACE_DAYS", "7")),
        trace_prompts=env("TRACE_PROMPTS", "on").lower() not in ("off", "0", "false", "no"),
        timezone=env("TIMEZONE", "Asia/Ho_Chi_Minh"),
        embedding_model=env("EMBEDDING_MODEL"),
        keycloak_url=keycloak_url,
        keycloak_internal_url=env("KEYCLOAK_INTERNAL_URL", keycloak_url).rstrip("/"),
        keycloak_realm=env("KEYCLOAK_REALM", "wiki"),
        keycloak_client_id=env("KEYCLOAK_CLIENT_ID", "wiki-web"),
        confluence_type=env("CONFLUENCE_TYPE", "cloud").lower(),
        confluence_base_url=env("CONFLUENCE_BASE_URL").rstrip("/"),
        confluence_email=env("CONFLUENCE_EMAIL"),
        confluence_token=env("CONFLUENCE_TOKEN"),
        confluence_username=env("CONFLUENCE_USERNAME"),
        confluence_password=env("CONFLUENCE_PASSWORD"),
        confluence_max_pages=int(env("CONFLUENCE_MAX_PAGES", "200")),
    )
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    return settings
