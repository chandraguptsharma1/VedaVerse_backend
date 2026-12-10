"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATABASE_URL: str = ""
    MONGO_URI: str = ""
    MONGO_DB_NAME: str = "virtual_ai_office"
    GEMINI_API_KEY: str = ""
    WEBHOOK_SECRET: str = "dev-webhook-secret"
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = ""
    WHATSAPP_PHONE: str = ""
    CALLMEBOT_API_KEY: str = ""
    WHATSAPP_CLOUD_TOKEN: str = ""
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_TO_NUMBER: str = ""
    MOVIE_SOFTWARE_URL: str = ""
    MOVIE_SOFTWARE_API_KEY: str = ""
    TMDB_API_KEY: str = ""
    YOUTUBE_WEBHOOK_URL: str = ""
    TWELVELABS_API_KEY: str = ""
    TWELVELABS_INDEX_ID: str = ""
    FRONTEND_URL: str = "http://localhost:5173"
    OFFICE_ADMIN_TOKEN: str = ""
    COMMERCE_DB_PATH: str = "./data/office-commerce.sqlite3"
    COMMERCE_PERSISTENT_DISK: bool = False
    PAYMENT_MODE: str = "test"
    RAZORPAY_KEY_ID: str = ""
    RAZORPAY_KEY_SECRET: str = ""
    RAZORPAY_WEBHOOK_SECRET: str = ""
    ENABLE_BACKGROUND_AGENTS: bool = False
    ENABLE_ORDER_WORKERS: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
