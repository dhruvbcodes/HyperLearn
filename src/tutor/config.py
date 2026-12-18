from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TUTOR_", env_file=".env", extra="ignore")

    debug: bool = False
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]
    fixtures_dir: Path = PROJECT_ROOT / "fixtures"
    max_body_bytes: int = Field(32_768, gt=0)
    grader_timeout_s: float = Field(3.0, gt=0, le=30)
    grader_concurrency: int = Field(2, ge=1, le=16)
