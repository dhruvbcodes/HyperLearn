import base64
import binascii
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TUTOR_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,  # a bad secret must not be printed at startup
    )

    debug: bool = False
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]
    fixtures_dir: Path = PROJECT_ROOT / "fixtures"
    max_body_bytes: int = Field(32_768, gt=0)
    grader_timeout_s: float = Field(3.0, gt=0, le=30)
    grader_concurrency: int = Field(2, ge=1, le=16)
    answers_per_minute: int = Field(10, ge=1)
    explain_per_minute: int = Field(10, ge=1)
    sessions_per_minute: int = Field(30, ge=1)
    sync_per_minute: int = Field(30, ge=1)
    # Shared across every user and instance: the free LLM tier is one pool.
    # Groq allows 100 free calls a day per model; the gap leaves room for client retries.
    llm_daily_calls: int = Field(90, ge=1)
    # One user's share of those calls, so a single learner cannot use up the pool.
    llm_user_daily_calls: int = Field(20, ge=1)
    generate_per_minute: int = Field(5, ge=1)
    # Serverless instances each hold their own pool; keep this times the instance count modest.
    db_pool_max: int = Field(8, ge=1, le=32)
    # Required in the X-Demo-Key header to read the demo question page. Unset hides the page.
    demo_key: SecretStr | None = None

    # Storage. No database URL means the in-memory repository.
    database_url: str | None = Field(
        None, validation_alias=AliasChoices("TUTOR_DATABASE_URL", "DATABASE_URL")
    )
    database_url_unpooled: str | None = Field(
        None, validation_alias=AliasChoices("TUTOR_DATABASE_URL_UNPOOLED", "DATABASE_URL_UNPOOLED")
    )

    # LLM (hints, explanations). Without a key, explain returns the retrieved notes only.
    groq_api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("TUTOR_GROQ_API_KEY", "GROQ_API_KEY")
    )
    groq_model: str = "openai/gpt-oss-120b"
    llm_timeout_s: float = Field(20.0, gt=0, le=60)

    # Encrypts users' own model keys: 32 random bytes, base64. Unset turns that feature off.
    key_encryption_key: SecretStr | None = None

    # Question lookup through the MCP server. Without a URL the app reads its catalog directly.
    mcp_url: str | None = None
    mcp_token: SecretStr | None = None
    mcp_timeout_s: float = Field(3.0, gt=0, le=30)

    # Auth.
    secret_key: SecretStr | None = None
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = None
    public_url: str | None = None
    dev_login: bool = False

    @field_validator("key_encryption_key")
    @classmethod
    def valid_encryption_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value():
            return None
        try:
            size = len(base64.b64decode(value.get_secret_value(), validate=True))
        except (binascii.Error, ValueError):
            size = 0
        if size != 32:
            raise ValueError("TUTOR_KEY_ENCRYPTION_KEY must be 32 bytes, base64 encoded")
        return value

    @property
    def key_encryption_bytes(self) -> bytes | None:
        value = self.key_encryption_key
        return base64.b64decode(value.get_secret_value()) if value else None

    @property
    def migration_url(self) -> str | None:
        """Migrations want a direct connection, not the pooler."""
        return self.database_url_unpooled or self.database_url
