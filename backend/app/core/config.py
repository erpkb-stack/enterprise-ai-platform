from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ROOT.parent / ".env", ROOT / ".env"), extra="ignore", env_ignore_empty=True
    )

    eiaop_env: str = "local"
    log_level: str = "INFO"

    postgres_user: str = "eiaop"
    postgres_password: str = ""
    postgres_db: str = "eiaop"
    postgres_port: int = 5450
    app_db_password: str = ""
    analytics_db_password: str = ""
    redis_password: str = ""
    redis_port: int = 6391

    system_database_url: str = ""
    database_url: str = ""
    analytics_admin_url: str = ""
    analytics_ro_url: str = ""
    redis_url: str = ""

    jwt_secret: str = ""
    encryption_key: str = ""
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    allow_registration: bool = True
    seed_admin_password: str = ""
    # A shared sign-in shown on the login page. Off unless DEMO_PASSWORD is set; the password is public by design,
    # so the account gets a read-only role and cannot change its own security settings.
    demo_email: str = "demo@halden.example.com"
    demo_password: str = ""
    demo_role: str = "Viewer"

    ollama_base_url: str = "http://localhost:11434"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    huggingface_api_key: str = ""
    default_chat_model: str = "llama3.2:3b"
    embedding_model: str = "nomic-embed-text"
    embedding_dim: int = 768

    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = ""
    oidc_default_org: str = ""

    # Blank host = email not configured: invitations and resets hand an administrator a link to pass on.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_tls: str = "starttls"  # starttls | tls | none (local development only)
    mail_from: str = ""

    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    object_dir: Path = ROOT / "var" / "objects"

    mcp_demo_url: str = "http://localhost:8412/mcp"
    mcp_demo_token: str = ""

    otel_exporter_otlp_endpoint: str = ""
    public_web_url: str = "http://localhost:5410"
    cors_origins: str = "http://localhost:5410,http://localhost:8411"
    eiaop_plugins: str = ""
    # Hosts outbound HTTP tools/connectors may reach even though they resolve to private addresses.
    egress_allow_hosts: str = "localhost,127.0.0.1,mcp-projects,host.docker.internal"

    max_upload_mb: int = 20
    rate_limit_per_minute: int = 300

    @model_validator(mode="after")
    def _derive(self) -> "Settings":
        base = f"localhost:{self.postgres_port}"
        self.system_database_url = self.system_database_url or (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}@{base}/{self.postgres_db}"
        )
        self.database_url = self.database_url or (
            f"postgresql+asyncpg://eiaop_app:{self.app_db_password}@{base}/{self.postgres_db}"
        )
        self.analytics_admin_url = self.analytics_admin_url or (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}@{base}/analytics_demo"
        )
        self.analytics_ro_url = self.analytics_ro_url or (
            f"postgresql+asyncpg://analytics_ro:{self.analytics_db_password}@{base}/analytics_demo"
        )
        self.redis_url = self.redis_url or f"redis://:{self.redis_password}@localhost:{self.redis_port}/0"
        if not self.jwt_secret or len(self.jwt_secret) < 32 or not self.encryption_key:
            raise ValueError("JWT_SECRET (32+ chars) and ENCRYPTION_KEY are required. Run scripts/bootstrap.sh.")
        if self.smtp_tls not in ("starttls", "tls", "none") or (self.smtp_tls == "none" and self.eiaop_env != "local"):
            raise ValueError("SMTP_TLS must be starttls or tls. Unencrypted mail is allowed only when EIAOP_ENV=local.")
        return self

    @property
    def mail_configured(self) -> bool:
        return bool(self.smtp_host and self.mail_from)

    @property
    def oidc_configured(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id and self.oidc_redirect_uri)

    @property
    def s3_configured(self) -> bool:
        return bool(self.s3_bucket and self.s3_access_key and self.s3_secret_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
