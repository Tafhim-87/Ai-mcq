from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # MongoDB Atlas (production) or local MongoDB (development)
    MONGO_URI: str = "mongodb://localhost:27017"
    DB_NAME: str = "omr_system"

    # Storage - use /tmp on Render free tier (ephemeral filesystem)
    STORAGE_DIR: str = "/tmp"

    # CORS - allow local development frontend origins (override via CORS_ORIGINS env var)
    CORS_ORIGINS: list[str] = ["http://localhost:8000", "http://127.0.0.1:8000"]

    # Upload limits (keep low for Render free tier 512MB RAM)
    MAX_UPLOAD_SIZE_MB: int = 10

    # OMR thresholds
    EMPTY_THRESHOLD: float = 0.15
    FILLED_THRESHOLD: float = 0.45

    # Cloudflare R2 / AWS S3 compatible object storage (for PDF/PNG files)
    # Free tier: Cloudflare R2 gives 10 GB storage
    S3_ENDPOINT_URL: str = ""
    S3_ACCESS_KEY_ID: str = ""
    S3_SECRET_ACCESS_KEY: str = ""
    S3_BUCKET_NAME: str = ""


settings = Settings()
