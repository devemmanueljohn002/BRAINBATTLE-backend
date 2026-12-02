from functools import lru_cache
from pathlib import Path
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "BRAINBATTLE API"
    app_env: str = "development"
    api_v1_prefix: str = "/api/v1"
    database_url: str = "sqlite:///./brainbattle.db"
    session_cookie_name: str = "sid"
    session_days: int = 7
    cookie_secure: bool = False
    cookie_samesite: str = "lax"
    cors_origins: str = (
        "http://localhost:3000,"
        "https://brainbattle-beige.vercel.app,"
        "https://brainbattle-chap12.vercel.app,"
        "https://brainbattle-git-main-chap12.vercel.app"
    )
    admin_login: str | None = None
    admin_password: str | None = None
    legacy_database_url: str | None = None

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @model_validator(mode="after")
    def require_postgresql_in_production(self):
        if self.app_env.lower() == "production" and not self.database_url.startswith(
            ("postgres://", "postgresql://", "postgresql+psycopg://")
        ):
            raise ValueError("DATABASE_URL must point to PostgreSQL in production")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
