from pydantic_settings import BaseSettings
from typing import Literal, List


class Settings(BaseSettings):
    # App
    APP_NAME: str = "Complaye Instant Screening"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = True

    # Database
    DATABASE_URL: str = "postgresql://cis_user:cis_password@localhost:5432/cis_db"

    # Security
    SECRET_KEY: str = "CHANGE-ME-IN-PRODUCTION-use-openssl-rand-hex-32"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 8  # 8 hours

    # 2FA
    TOTP_ISSUER: str = "Complaye CIS"

    # Email (Resend — preferred)
    RESEND_API_KEY: str = ""
    EMAIL_FROM: str = "noreply@complayeconsulting.com"

    # Email (SMTP fallback — used when RESEND_API_KEY is empty)
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_USE_TLS: bool = True

    # CORS
    CORS_ORIGINS: List[str] = ["http://localhost:5173", "http://localhost:3000", "https://frontend-production-d475.up.railway.app"]

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()
