from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    secret_key: str = "dev-secret-change-me"
    base_url: str = "http://localhost:8000"
    database_url: str = f"sqlite:///{ROOT / 'data' / 'commongood.db'}"
    upload_dir: Path = ROOT / "data" / "uploads"
    https_only_cookies: bool = False

    # Address verification
    clubhouse_lat: float = 33.726161
    clubhouse_lon: float = -116.262078
    radius_miles: float = 1.0
    streets_file: Path = ROOT / "config" / "hp_streets.yaml"
    categories_file: Path = ROOT / "config" / "categories.yaml"

    # Email
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = "Common Good <noreply@example.com>"

    # SMS
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""

    # Loans and flagging
    default_loan_days: int = 14
    max_loan_days: int = 60
    overdue_grace_days: int = 3
    flag_condition_drop: int = 2   # return rating this many points below pickup rating
    flag_condition_floor: int = 2  # return rating at or below this

    max_photo_bytes: int = 10 * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
