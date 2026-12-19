from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

APP_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    # Module settings: one field per line, tagged `# module:<name>`.
    auth_jwt_secret: str  # module:auth
    auth_public_url: str  # module:auth
    auth_access_minutes: int = 15  # module:auth
    auth_refresh_days: int = 30  # module:auth
    auth_session_days: int = 14  # module:auth
    auth_cookie_secure: bool = True  # module:auth
    github_client_id: str | None = None  # module:auth
    github_client_secret: str | None = None  # module:auth
    google_client_id: str | None = None  # module:auth
    google_client_secret: str | None = None  # module:auth
    smtp_host: str | None = None  # module:auth
    smtp_port: int = 25  # module:auth
    smtp_from: str | None = None  # module:auth
    telegram_bot_token: str | None = None  # module:auth
    telegram_bot_username: str | None = None  # module:auth
    finance_fx_url: str = "https://api.frankfurter.dev/v1"  # module:finance


settings = Settings()
